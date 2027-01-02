#!/usr/bin/env python3
"""Scoped equipment production cutover, pending review and validation.
No import, broad migrate, scheduler, worker, billing or database restoration.
The conditional new checkpoint requires explicit local approval before hold.
"""
import argparse
from datetime import datetime, timezone, timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

PINS={"admission":"5106dfdf8c4009177c96c17df0dd6c726c2fb14c",
      "successor":"c524acd017f294fb925aa69e2cb0d633fcf8c10c",
      "runtime":"db37c9ae00afc119d031f157c0640a0852ef4ce2",
      "native":"5e41ccb4f890650ece9a1d5126491ecaa05f73d2"}
RECOVERY_PIN="f335b1a4c3a2a25fa337e9e9a0feda721051ee9b"
# The historical embedded hold_resume yields None; pin the reviewed
# descriptor-returning helper separately without replacing historical modules.
RECOVERY_LOCK_PIN="bab7bbe40068a20744371a812e24b818f34cb6ac"
RECOVERY_MODES=("review-prewrite","recover-prewrite-held","review-recovered-original","resume-recovered-public")
BASELINE="a3df13c68fcea944cfb4841d18ed2c15455ea541e55a8f1e3e98388a8265b1bb"
ACTIVATION="a9f2c30d6b0847e3a1c54e729d8b6f10"
SCOPE="Equipment Registry scoped activation 2026-12-29; owner approval and local exclusive maintenance confirmation"
CONFIRM="APPROVE EQUIPMENT ACTIVATION "+ACTIVATION+"; ONE WEBSOCKET KILL; FRESH NAS BACKUP IF NEEDED; NO OTHER USERS OR WRITERS; NO IMPORT"
CHANGED=("tabDocType","tabDocPerm","tabCustom DocPerm","tabPatch Log")

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def pinned(path,blob):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=1024*1024,"Unsafe reviewed source")
        data=f.read(1024*1024+1)
    need(len(data)==st.st_size and hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==blob,"Source pin mismatch")
    env={"__name__":"activation_library","__file__":str(path)}
    exec(compile(data,str(path),"exec"),env)
    return env

def select_maintenance_lock(mode, source, modules):
    """Recovery needs the actual descriptor from the same existing lock.

    Keep the historical backup bundle, its imported modules, and all other
    activation modes unchanged. The separate exact helper imports private_dir
    from the already authenticated embedded capture_local module.
    """
    sc=modules["service_control"]
    if mode not in RECOVERY_MODES:
        need(source is None,"Recovery lock source requires explicit recovery mode")
        return sc.exclusive_lock
    need(source is not None,"Supply exact reviewed descriptor-returning lock source")
    need(sc.LOCK==modules["active_target"].RUN/"maintenance.lock"
         and sc.exclusive_lock is modules["hold_resume"].exclusive_lock
         and sys.modules.get("capture_local") is modules["capture_local"],
         "Unexpected historical maintenance lock binding")
    helper=pinned(source,RECOVERY_LOCK_PIN)
    need(helper["private_dir"] is modules["capture_local"].private_dir,
         "Recovery lock private directory guard not bound to authenticated module")
    return helper["exclusive_lock"]


def comparison_dump_command(local,cid,schema,exclude=(),schema_only=False):
    """Exact native dump with only reviewed static exclusions or all-table DDL.

    Schema-only is a separate comparison, never a replacement for the full
    checkpoint. Excluding metadata tables from data comparison also excludes
    their DDL, so the independent all-table schema digest is essential.
    """
    need(type(schema_only) is bool and not(schema_only and exclude)
         and type(exclude) is tuple and len(set(exclude))==len(exclude)
         and set(exclude)<=set(CHANGED),"Unexpected SQL comparison scope")
    cmd=list(local.dump_command(cid,schema))
    if schema_only or exclude:
        need(re.fullmatch("[A-Za-z0-9_]{1,64}",schema),"Wrong schema")
        i=cmd.index("sh")+2
        opts="--no-data" if schema_only else " ".join(
            "--ignore-table='"+schema+"."+name+"'" for name in exclude)
        need(cmd[i].count('--databases "$1"')==1,"Unexpected native dump command")
        cmd[i]=cmd[i].replace('--databases "$1"',opts+' --databases "$1"')
    return tuple(cmd)


def compare_recovery_sql(*, a, protected, schema, expected_protected, expected_schema):
    """Read-only evidence comparison; matching bytes do not authorize recovery."""
    need(all(type(v) is str and re.fullmatch("[0-9a-f]{64}",v)
             for v in (expected_protected,expected_schema)),"Missing prewrite SQL fingerprints")
    need(hashlib.sha256(a["normalized"](protected)).hexdigest()==expected_protected,
         "Protected SQL differs")
    need(hashlib.sha256(a["normalized"](schema)).hexdigest()==expected_schema,
         "Complete database schema differs")
    return {"protected_sql":"MATCH","schema":"MATCH","recovery_authorized":False}


def verify_held_cutover_files(*, a, bs, record, target, backup, cutover):
    """Read-only predecessor artifact and current file comparison.

    Not current SQL equality after metadata, not a physical NAS readback,
    not proof of a continuous writer boundary or recovery authority.
    """
    need(type(cutover) is dict and set(cutover)=={"receipt","normalized_sql"}
         and type(cutover["normalized_sql"]) is str
         and re.fullmatch("[0-9a-f]{64}",cutover["normalized_sql"]),
         "Invalid cutover SQL evidence")
    receipt=cutover["receipt"]
    need(type(receipt) is dict and set(receipt)=={"manifest","target","run_id","class","captured_at"}
         and receipt["target"]==target
         and type(receipt["manifest"]) is str and re.fullmatch("[0-9a-f]{64}",receipt["manifest"])
         and type(receipt["run_id"]) is str and re.fullmatch("[0-9a-f]{32}",receipt["run_id"])
         and receipt["class"] in ("daily","pre-upgrade")
         and backup.name==receipt["run_id"],"Invalid cutover backup binding")
    need(bs.verify(backup,target,receipt["manifest"])==receipt,"Cutover backup differs")
    with gzip.open(backup/"database.sql.gz","rb") as f:
        normalized=a["normalized"](f.read(a["MAX_SQL"]+1))
    need(hashlib.sha256(normalized).hexdigest()==cutover["normalized_sql"],
         "Retained cutover SQL fingerprint differs")
    files=a["files_match"](record,backup)
    need(files=={"configuration":True,"public":True,"private":True},
         "Current configuration or attachments differ from cutover")
    need(bs.verify(backup,target,receipt["manifest"])==receipt,"Cutover backup changed during readback")
    return {"retained_checkpoint":"MATCH","current_files":"MATCH","recovery_authorized":False}


def held_metadata_phase(markers):
    """Read-only inspection accepts only an exact held post-write prefix."""
    start=("PREFLIGHT_PASS","HOLD_ATTEMPTED","INGRESS_HELD")
    stop=tuple("STOP_"+n.upper()+"_"+v for n in ("frontend","websocket","backend")
               for v in ("ATTEMPTED","PASS"))
    create=tuple(verb+"_"+n.upper()+"_"+v for n in ("backend","websocket","frontend")
                 for verb in ("CREATE","START") for v in ("ATTEMPTED","PASS"))
    end=("METADATA_APPLY_ATTEMPTED","METADATA_APPLY_PASS","PATCH_ATTEMPTED",
         "PATCH_PASS","CANDIDATE_READY","SUCCESSOR_RECORDED")
    for checkpoint in (("EXISTING_CHECKPOINT_MATCH",),
                       ("CONDITIONAL_CHECKPOINT_ATTEMPTED","CONDITIONAL_CHECKPOINT_NAS_PASS")):
        prefix=start+stop+checkpoint+create
        for count in range(1,len(end)+1):
            phases=prefix+end[:count]
            if markers==["%03d-%s"%(i,n) for i,n in enumerate(phases,1)]:
                return end[count-1]
    raise RuntimeError("No exact held post-metadata journal prefix")


def held_metadata_outcome(phase, observed):
    """Compare journal and native observation without granting recovery rights."""
    allowed={
        "METADATA_APPLY_ATTEMPTED":("ORIGINAL_METADATA","METADATA_COMMITTED_PATCH_ABSENT"),
        "METADATA_APPLY_PASS":("METADATA_COMMITTED_PATCH_ABSENT",),
        "PATCH_ATTEMPTED":("METADATA_COMMITTED_PATCH_ABSENT","METADATA_COMMITTED_PATCH_PRESENT"),
        "PATCH_PASS":("METADATA_COMMITTED_PATCH_PRESENT",),
        "CANDIDATE_READY":("METADATA_COMMITTED_PATCH_PRESENT",),
        "SUCCESSOR_RECORDED":("METADATA_COMMITTED_PATCH_PRESENT",),
    }
    need(phase in allowed and observed in allowed[phase],
         "Native metadata observation contradicts held journal")
    return observed


def guarded_metadata_evidence(*, guard, observe, compare_sql, classify, phase):
    """No reconciled outcome until native and protected SQL observations agree."""
    guard()
    before=observe()
    guard()
    outcome=held_metadata_outcome(phase,classify(before))
    compare_sql()
    guard()
    after=observe()
    guard()
    need(before==after and held_metadata_outcome(phase,classify(after))==outcome,
         "Native metadata changed during read-only review")
    return outcome


def recovery_route(mode,category,files,completed):
    """No implicit state conversion, post-write recovery, or replay."""
    need(mode in RECOVERY_MODES and category=="PREWRITE_REPLACEMENT_REVIEW",
         "Only authenticated prewrite replacement recovery is supported")
    need(not ({"metadata-recovery.json","protected-sha256","schema-sha256",
               "original-recovery","ORIGINAL_RESUMED","successor.json",
               "successor-binding.json","PASS","recovered-public-admission"}&files),
         "Metadata, previous public admission or incompatible recovery evidence exists")
    if mode in ("review-prewrite","recover-prewrite-held"):
        need("prewrite-recovery" not in files and not completed,
             "Existing prewrite recovery attempt; do not repeat")
    else:
        need("prewrite-recovery" in files and completed,
             "Completed held original recovery required")
    return {"review-prewrite":"admit_prewrite_recovery",
            "recover-prewrite-held":"execute_prewrite_recovery_held",
            "review-recovered-original":"review_recovered_original",
            "resume-recovered-public":"resume_recovered_original_public"}[mode]


def recovery_dispatch(*, args,a,s,lib,old,epoch,env,m,work,recovery,lock_fd):
    """Attended caller for the previously reviewed prewrite-only recovery.

    The external approval reference is supplied by the operator and must
    refer to genuine owner approval; it is not an authorization issuer.
    The local confirmation and deadline are additional guards, not proof
    of a continuous exclusive writer barrier. The selected recovery library
    performs the state-specific receipt/identity/SQL/file checks.
    """
    t=m["active_target"];sc=m["service_control"];mg=m["manual_gates"]
    need(type(lock_fd) is int and lock_fd>=0,"Recovery requires actual held maintenance lock descriptor")
    need(type(args.receipt_sha256) is str and re.fullmatch("[0-9a-f]{64}",args.receipt_sha256),
         "Supply independently retained activation receipt SHA256")
    env["validate_ref"](args.recovery_approval_ref)
    need(type(args.recovery_window_minutes) is int and 5<=args.recovery_window_minutes<=env["WINDOW"],
         "Supply a bounded current recovery coordination window")
    m["bound_run"].private(work)
    m["bound_run"].private(work/"journal")
    def journal_state():
        markers=sorted(p.name for p in (work/"journal").iterdir())
        need(all(t.trusted_file(work/"journal"/p)==b"\n" for p in markers),"Invalid activation journal")
        files={p.name for p in work.iterdir()}
        completed=False
        if "prewrite-recovery" in files:
            directory=work/"prewrite-recovery"
            m["bound_run"].private(directory)
            completed=(directory/"recovered-binding.json").is_file()
        category=recovery["classify"](markers,files)["category"]
        route=recovery_route(args.mode,category,files,completed)
        return markers,files,route
    initial=journal_state()
    boot=epoch["boot_id"]()
    caddy=mg.caddy_guard()
    clock_start=time.monotonic()
    deadline=datetime.now(timezone.utc)+timedelta(minutes=args.recovery_window_minutes)
    start_lock=os.fstat(lock_fd)
    def coordinate():
        env["host_guard"]()
        now=os.fstat(lock_fd)
        path=sc.LOCK.lstat()
        need(stat.S_ISREG(now.st_mode) and now.st_uid==0 and not now.st_mode&0o077
             and now.st_nlink==1
             and (now.st_dev,now.st_ino)==(start_lock.st_dev,start_lock.st_ino)==(path.st_dev,path.st_ino),
             "Maintenance lock identity changed")
        need(datetime.now(timezone.utc)<deadline
             and time.monotonic()-clock_start<60*args.recovery_window_minutes
             and epoch["boot_id"]()==boot and mg.caddy_guard()==caddy,
             "Recovery coordination expired or boot/proxy identity changed")
    coordinate()
    env["confirm"]("CONFIRM CURRENT ATTENDED RECOVERY "+ACTIVATION+
        "; MODE "+args.mode+"; OWNER APPROVAL "+args.recovery_approval_ref+
        "; NO OTHER USERS OR WRITERS; NO DATABASE RESTORE OR IMPORT")
    coordinate()
    need(journal_state()==initial,"Recovery evidence changed during confirmation")
    result=recovery[initial[2]](a=a,s=s,m=m,lib=lib,old=old,epoch=epoch,env=env,
        work=work,receipt_sha256=args.receipt_sha256,assert_coordination=coordinate)
    # Never print private IDs, receipt contents, fingerprints or operator
    # reference from the returned context. Do not add post-success failure
    # conditions outside the public adapter's own failure-hold scope.
    if args.mode=="review-prewrite":
        print("PASS: Held prewrite recovery admission; no service action",flush=True)
    elif args.mode=="recover-prewrite-held":
        print("PASS: Original application recovered; ingress remains held",flush=True)
    elif args.mode=="review-recovered-original":
        print("PASS: Recovered original held admission; no public reopen",flush=True)
    else:
        print("PASS: Recovered original public admission and named-login confirmation",flush=True)
    print("NO IMPORT OR DATABASE RESTORE PERFORMED",flush=True)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("check","execute","inspect","resume-original")+RECOVERY_MODES)
    p.add_argument("--receipt-sha256")
    p.add_argument("--recovery-source")
    p.add_argument("--inspection-evidence-source")
    p.add_argument("--recovery-lock-source")
    p.add_argument("--recovery-approval-ref")
    p.add_argument("--recovery-window-minutes",type=int)
    for k in ("admission","successor","runtime","native","final","recovered","review","launcher","manifest","csv"):
        p.add_argument(k)
    args=p.parse_args()
    need(os.geteuid()==0 and os.environ.get("SUDO_USER")=="ccpcadmin" and sys.flags.isolated and sys.dont_write_bytecode,"Wrong operator/mode")
    os.umask(0o077)
    need(args.inspection_evidence_source is None or args.mode=="inspect",
         "Inspection evidence source is read-only inspection only")
    inspection_evidence=None
    if args.inspection_evidence_source is not None:
        inspection_evidence=pinned(args.inspection_evidence_source,RECOVERY_PIN)
    a,s,r,n=(pinned(getattr(args,k),v) for k,v in PINS.items())
    recovery=None
    if args.mode in RECOVERY_MODES:
        need(all(v is not None for v in (args.recovery_source,args.recovery_approval_ref,
                                         args.recovery_window_minutes,args.recovery_lock_source)),
             "Recovery sources and current coordination evidence required")
        recovery=pinned(args.recovery_source,RECOVERY_PIN)
    else:
        need(all(v is None for v in (args.recovery_source,args.recovery_approval_ref,
                                     args.recovery_window_minutes,args.recovery_lock_source)),
             "Recovery arguments require an explicit recovery mode")
    for probe in ("METADATA","PATCH","VERIFY","OBSERVE"):
        compile(n[probe],"<native-"+probe+">","exec")
    lib,old,epoch,env,m=a["prepare"](args.final,args.recovered,args.review,args.launcher)
    t=m["active_target"];sc=m["service_control"];local=m["capture_local"];mg=m["manual_gates"]
    work=t.RUN/ACTIVATION
    def write(name,data):
        local.write(work/name,data)
        local.syncdir(work)
    def read(name):
        return json.loads(t.trusted_file(work/name))
    maintenance_lock=select_maintenance_lock(args.mode,args.recovery_lock_source,m)
    with maintenance_lock(sc.LOCK) as lock_fd,env["trust"]():
        if args.mode in RECOVERY_MODES:
            recovery_dispatch(args=args,a=a,s=s,lib=lib,old=old,epoch=epoch,env=env,m=m,
                              work=work,recovery=recovery,lock_fd=lock_fd)
            return
        if args.mode=="resume-original":
            resume_original(args,work,a,s,lib,old,epoch,env,m,write,read)
            return
        if args.mode=="inspect":
            m["bound_run"].private(work)
            record=read("predecessor.json");base=read("baseline.json")
            need(sc.record_id(record)==s["OLD_RECORD"] and s["digest"](base)==BASELINE,"Wrong predecessor evidence")
            print("JOURNAL PHASES:",",".join(sorted(x.name for x in (work/"journal").iterdir())),flush=True)
            ids={name:v["id"] for name,v in record["services"].items()}
            for name in t.APPS:
                o=s["container"](t,ids[name])
                print("ORIGINAL",name,"RUNNING" if o["State"]["Running"] else "STOPPED",flush=True)
                if (work/(name+".id")).is_file():
                    cid=t.trusted_file(work/(name+".id")).decode().strip()
                    need(re.fullmatch("[0-9a-f]{64}",cid),"Invalid new receipt")
                    o=s["container"](t,cid)
                    s["replacement"](t,name,o,base,cid,o["State"]["Running"])
                    print("CANDIDATE",name,"RUNNING" if o["State"]["Running"] else "STOPPED",flush=True)
            ingress=t.prop(t.SOCKET,"ActiveState")
            print("INGRESS:",ingress,flush=True)
            if (work/"metadata-recovery.json").is_file() and ingress=="inactive" and (work/"backend.id").is_file():
                # Legacy receipts cannot establish the independent prewrite
                # schema baseline. Do not run an unauthenticated native probe.
                if not all((work/name).is_file() for name in ("protected-sha256","schema-sha256")):
                    print("HOLD: Missing independent prewrite evidence; metadata outcome not reconciled",flush=True)
                else:
                    need(not any((work/name).exists() for name in
                        ("prewrite-recovery","original-recovery","recovered-public-admission","PASS")),
                        "Prior recovery or public admission exists")
                    need(args.receipt_sha256 is not None
                         and re.fullmatch("[0-9a-f]{64}",args.receipt_sha256),
                         "Independently recorded activation receipt digest required")
                    need(inspection_evidence is not None,"Supply exact reviewed read-only inspection evidence source")
                    need(old["configure"](epoch,env,m)==record,"Predecessor enrollment differs")
                    def authenticate():
                        return inspection_evidence["authenticate_activation_receipt"](
                            m=m,work=work,record=record,target_id=s["OLD_RECORD"],receipt_sha256=args.receipt_sha256)
                    auth_binding=authenticate()
                    journal=work/"journal"
                    m["bound_run"].private(journal)
                    markers=sorted(p.name for p in journal.iterdir())
                    need(all(t.trusted_file(journal/name)==b"\n" for name in markers)
                         and any(name.endswith("-METADATA_APPLY_ATTEMPTED") for name in markers)
                         and not any("REOPEN_" in name or "PUBLIC_RESUMED" in name for name in markers),
                         "No authenticated held metadata attempt")
                    phase=held_metadata_phase(markers)
                    evidence={name:t.trusted_file(work/name) for name in ("predecessor.json","baseline.json","metadata-recovery.json","protected-sha256","schema-sha256","cutover-checkpoint.json")}
                    need(json.loads(evidence["predecessor.json"])==record and json.loads(evidence["baseline.json"])==base,"Baseline evidence changed")
                    cutover=json.loads(evidence["cutover-checkpoint.json"])
                    receipt=cutover["receipt"]
                    historic=a["history"](lib,m,record)
                    bs=m["backup_set"]
                    original_receipt=bs.verify(historic,s["OLD_RECORD"],a["MANIFEST"])
                    if any(name.endswith("-EXISTING_CHECKPOINT_MATCH") for name in markers):
                        need(receipt==original_receipt,"Historical cutover receipt differs")
                        backup=historic
                    else:
                        need(receipt["class"]=="pre-upgrade" and receipt["run_id"]!=original_receipt["run_id"]
                             and type(receipt["run_id"]) is str and re.fullmatch("[0-9a-f]{32}",receipt["run_id"])
                             and datetime.fromisoformat(receipt["captured_at"])>=datetime.fromisoformat(original_receipt["captured_at"]),
                             "Invalid conditional cutover receipt")
                        for name in ("new-local-receipt.json","new-nas-receipt.json"):
                            evidence[name]=t.trusted_file(work/name)
                            need(json.loads(evidence[name])==receipt,"Recorded conditional backup receipt differs")
                        backup=work/"sets"/receipt["run_id"]
                        m["bound_run"].private(work/"sets")
                    m["bound_run"].private(backup)
                    new={name:t.trusted_file(work/(name+".id")).decode().strip() for name in t.APPS}
                    pinned_runtime=s["probe"](t,sc,record,base,new,"inactive")
                    caddy=mg.caddy_guard()
                    def guard():
                        need(mg.caddy_guard()==caddy and s["probe"](t,sc,record,base,new,"inactive")==pinned_runtime
                             and sorted(p.name for p in journal.iterdir())==markers
                             and all(t.trusted_file(journal/name)==b"\n" for name in markers)
                             and all(t.trusted_file(work/name)==raw for name,raw in evidence.items())
                             and all(t.trusted_file(work/(name+".id")).decode().strip()==value for name,value in new.items())
                             and not any((work/name).exists() for name in ("prewrite-recovery","original-recovery","recovered-public-admission","PASS")),
                             "Held metadata runtime or journal changed")
                        need(authenticate()==auth_binding,"Historical activation receipt or consumed marker changed")
                        running={**{n:ids[n] for n in t.DATA},**new}
                        allowed=set();addresses=set()
                        for service,cid in running.items():
                            o=s["container"](t,cid)
                            addresses.add(o["NetworkSettings"]["Networks"][t.NET]["IPAddress"])
                            lines=t.docker("top",cid,"-eo","pid").splitlines()
                            need(lines and lines[0].strip()=="PID","Unexpected process inventory")
                            allowed.update(int(x.strip()) for x in lines[1:])
                        mg.host_quiet(addresses)
                        mg.app_quiet(running)
                        mg.writer_snapshot([Path(p) for p in record["volumes"].values()],allowed)
                        sql=("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; "
                             "SELECT COUNT(*) FROM information_schema.INNODB_TRX; "
                             "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');")
                        out=t.command(t.D+("exec","-i",ids["db"],"sh","-c",
                            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot --binary-mode -N'),sql.encode())
                        need(out=="OFF\n0\n0\n0","Unexpected database activity")
                    def verify_cutover():
                        guard()
                        result=verify_held_cutover_files(a=a,bs=bs,record=record,target=s["OLD_RECORD"],
                                                        backup=backup,cutover=cutover)
                        guard()
                        return result
                    verify_cutover()
                    protected=evidence["protected-sha256"].decode().strip()
                    schema=evidence["schema-sha256"].decode().strip()
                    metadata=json.loads(evidence["metadata-recovery.json"])
                    def observe():
                        dbip=s["container"](t,ids["db"])["NetworkSettings"]["Networks"][t.NET]["IPAddress"]
                        q=subprocess.run(t.D+("exec","-i","--user","1000:1000","--workdir",t.BENCH+"/sites",
                            "--env","FRAPPE_STREAM_LOGGING=1",new["backend"],t.BENCH+"/env/bin/python","-B","-c",
                            n["OBSERVE"],record["database"],dbip),capture_output=True,timeout=120)
                        need(q.returncode==0,"Read-only metadata observation stopped")
                        observed=[x for x in q.stdout.decode().splitlines() if x.startswith("RECOVERY_METADATA_OBSERVED: ")]
                        need(len(observed)==1,"Unexpected metadata observation evidence")
                        return json.loads(observed[0].split(": ",1)[1])
                    def snapshot(**kwargs):
                        guard()
                        q=subprocess.run(comparison_dump_command(local,ids["db"],record["database"],**kwargs),
                                         capture_output=True,timeout=900)
                        need(q.returncode==0,"Read-only metadata SQL comparison failed")
                        guard()
                        return q.stdout
                    def compare_sql():
                        compare_recovery_sql(a=a,protected=snapshot(exclude=CHANGED),
                            schema=snapshot(schema_only=True),expected_protected=protected,expected_schema=schema)
                    outcome=guarded_metadata_evidence(guard=guard,observe=observe,compare_sql=compare_sql,
                        classify=lambda observed:n["compare_metadata_evidence"](metadata,observed),phase=phase)
                    verify_cutover()
                    print("PASS: Historical consumed authorization, local cutover artifacts and current configuration/attachments",flush=True)
                    print("PASS: Protected SQL and complete schema match prewrite evidence",flush=True)
                    print("METADATA OBSERVATION:",outcome,flush=True)
                    print("NOTE: Historical NAS receipt only; current physical NAS readback not established",flush=True)
                    print("HOLD: Observation only; actual writer boundary and supported recovery require review",flush=True)
            if (work/"successor.json").is_file():
                new={name:t.trusted_file(work/(name+".id")).decode().strip() for name in t.APPS}
                successor=s["probe"](t,sc,record,base,new,t.prop(t.SOCKET,"ActiveState"))
                need(successor==read("successor.json"),"Successor differs")
                binding=read("successor-binding.json")
                need(binding["successor"]==s["digest"](successor) and binding["baseline"]==BASELINE,"Successor binding differs")
                print("PASS: Durable successor identity matches current runtime",flush=True)
            print("HOLD: Read only inspection no automatic recovery",flush=True)
            return
        need(not os.path.lexists(work),"Previous activation journal exists; inspect instead")
        record,backup,profiles=a["admit"](lib,old,epoch,env,m)
        base=s["before"](t,sc,record)
        need(s["digest"](base)==BASELINE,"Live baseline differs from accepted preflight")
        for name in t.APPS:
            r["launch_plan"](t,s,base,name)
        a["manifest_review"](args.manifest,args.csv,record)
        need(all(a["files_match"](record,backup).values()),"Backup configuration or attachments changed")
        need(s["before"](t,sc,record)==base,"Live baseline changed")
        if args.mode=="check":
            print("PASS: Exact activation inputs and current preflight baseline",flush=True)
            print("HOLD: No maintenance or activation",flush=True)
            return
        m["nas_mount"].NasMount.preflight()
        mg.admission_ping(record,env["HOST"],mg.caddy_guard)
        mg.quiet_snapshot(record)
        env["confirm"](CONFIRM)
        need(s["before"](t,sc,record)==base,"Live baseline changed after confirmation")
        mg.quiet_snapshot(record)
        work.mkdir(mode=0o700)
        local.syncdir(t.RUN)
        write("predecessor.json",local.encode(record))
        write("baseline.json",local.encode(base))
        wa=m["websocket_authorization"]
        start=datetime.now(timezone.utc)
        end=start+timedelta(minutes=env["WINDOW"])
        receipt=local.encode({"schema":1,"scope":wa.SCOPE,"run_id":ACTIVATION,"record_id":s["OLD_RECORD"],
             "container_id":record["services"]["websocket"]["id"],"approved_at":start.isoformat(),
             "expires_at":end.isoformat(),"owner_approval_ref":SCOPE})
        write(wa.RECEIPT,receipt)
        auth_digest=hashlib.sha256(receipt).hexdigest()
        auth=wa.WebsocketAuthorization(work,ACTIVATION,s["OLD_RECORD"],record["services"]["websocket"]["id"],auth_digest)
        print("ACTIVATION RECEIPT SHA256:",auth_digest,flush=True)
        # Use the proven exact-original stop adapter and its explicit receipt.
        # ManualGates is the same concrete drain/writer verifier as backup;
        # the local confirmation above is independently scoped to activation.
        ops=mg.ManualGates(record,auth,env["HOST"],mg.SCOPE,SCOPE,end)
        adapter,journal_path=m["bound_run"].build(record,auth,ops)
        adapter.preflight(adapter.ids)
        journal=m["hold_resume"].Journal(journal_path)
        mark=journal.mark
        mark("PREFLIGHT_PASS")
        mark("HOLD_ATTEMPTED")
        try:
            adapter.close_ingress()
            mark("INGRESS_HELD")
            for name in reversed(t.APPS):
                mark("STOP_"+name.upper()+"_ATTEMPTED")
                adapter.stop_app(m["hold_resume"].signal_plan(adapter.ids,name),adapter.ids[name])
                adapter.assert_held(adapter.ids,adapter.stopped)
                mark("STOP_"+name.upper()+"_PASS")
            def held():
                adapter.assert_held(adapter.ids,tuple(reversed(t.APPS)))
            held()
            # If normal login/session activity changed the previous checkpoint,
            # do not admit stale data. Under the explicit conditional approval
            # create a distinct pre-upgrade set during this SAME hold.
            try:
                sha=a["held_freshness"](m,record,backup,held)
                checkpoint=m["backup_set"].verify(backup,s["OLD_RECORD"],a["MANIFEST"])
                mark("EXISTING_CHECKPOINT_MATCH")
            except RuntimeError as exc:
                if str(exc)!="Fresh checkpoint differs; separate recapture or reconciliation required":
                    raise
                mark("CONDITIONAL_CHECKPOINT_ATTEMPTED")
                sets=work/"sets";sets.mkdir(mode=0o700);local.syncdir(work)
                m["first_capture"].capacity(sets,m["first_capture"].allowance(record))
                mount=m["nas_mount"].NasMount()
                with mount.mount("ro") as remote:
                    mount.assert_mount(remote,"ro")
                    space=os.statvfs(remote)
                    need(space.f_bavail*space.f_frsize>=m["first_capture"].allowance(record),"Insufficient NAS planning capacity")
                def native_dump(path):
                    held()
                    local.native_dump(adapter.ids["db"],record["database"],path,work/"native-dump.log")
                    held()
                metadata={"target":s["OLD_RECORD"],"maintenance_run":ACTIVATION,"enrolled_record":record,
                          "consistency":"exclusive activation hold; native global read lock; attachment hold"}
                site=Path(record["volumes"]["sites"])/t.SITE
                backup,checkpoint=local.produce(sets,site,s["OLD_RECORD"],"pre-upgrade",metadata,held,native_dump,m["backup_set"].verify)
                write("new-local-receipt.json",local.encode(checkpoint))
                held()
                result=m["publish_nas"].publish(backup,checkpoint,mount.mount,mount.assert_mount)
                need(result==checkpoint,"New NAS receipt mismatch")
                write("new-nas-receipt.json",local.encode(result))
                held()
                sha=a["held_freshness"](m,record,backup,held)
                mark("CONDITIONAL_CHECKPOINT_NAS_PASS")
            write("cutover-checkpoint.json",local.encode({"receipt":checkpoint,"normalized_sql":sha}))
            print("PASS: Current held SQL, configuration, files and recoverable checkpoint",flush=True)
            rt=r["Runtime"](t,sc,s,mg,record,base,write,mark)
            def quiet():
                need(datetime.now(timezone.utc)<end,"Maintenance authorization expired")
                rt.check()
                sql=("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; "
                     "SELECT COUNT(*) FROM information_schema.INNODB_TRX; "
                     "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');")
                out=t.command(t.D+("exec","-i",adapter.ids["db"],"sh","-c",
                    'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot --binary-mode -N'),sql.encode())
                need(out=="OFF\n0\n0\n0","Unexpected active database transaction or event")
            def dump(exclude=(),schema_only=False):
                quiet()
                cmd=comparison_dump_command(local,adapter.ids["db"],record["database"],
                                            exclude=exclude,schema_only=schema_only)
                q=subprocess.run(cmd,capture_output=True,timeout=900)
                need(q.returncode==0,"Native SQL comparison failed")
                quiet()
                return a["normalized"](q.stdout)
            initial=dump()
            need(hashlib.sha256(initial).hexdigest()==sha,"Held baseline changed")
            for name in t.APPS:
                quiet()
                rt.start(name)
            need(dump()==initial,"Candidate startup changed SQL before metadata")
            dbip=s["container"](t,adapter.ids["db"])["NetworkSettings"]["Networks"][t.NET]["IPAddress"]
            def probe(label,source,expected,mode=None):
                quiet()
                cmd=t.D+("exec","-i","--user","1000:1000","--workdir",t.BENCH+"/sites","--env","FRAPPE_STREAM_LOGGING=1",
                       rt.new["backend"],t.BENCH+"/env/bin/python","-B","-c",source,record["database"],dbip)
                if mode:
                    cmd+=(mode,)
                q=subprocess.run(cmd,capture_output=True,timeout=300)
                write(label+".log",q.stdout+b"\n"+q.stderr)
                for line in q.stdout.decode(errors="replace").splitlines():
                    if re.fullmatch(r"PASS: [A-Za-z0-9 ,/()_-]+|STOP: [A-Za-z0-9 ,/()_-]+",line):
                        print(line,flush=True)
                need(q.returncode==0 and expected.encode() in q.stdout.splitlines(),"Native phase stopped; private log retained")
                quiet()
                return q.stdout
            evidence=probe("metadata-check",n["METADATA"],"PASS: Native metadata baseline read only","check")
            lines=[x for x in evidence.decode().splitlines() if x.startswith("RECOVERY_METADATA_BASELINE: ")]
            need(len(lines)==1,"Missing prewrite recovery evidence")
            baseline=json.loads(lines[0].split(": ",1)[1])
            need(n["compare_metadata_evidence"](baseline,baseline.get("before"))=="ORIGINAL_METADATA",
                 "Malformed prewrite recovery evidence")
            write("metadata-recovery.json",local.encode(baseline))
            need(read("metadata-recovery.json")==baseline,"Recovery evidence readback differs")
            need(dump()==initial,"Read-only metadata check changed SQL")
            protected=dump(CHANGED)
            schema=dump(schema_only=True)
            write("protected-sha256",(hashlib.sha256(protected).hexdigest()+"\n").encode())
            write("schema-sha256",(hashlib.sha256(schema).hexdigest()+"\n").encode())
            need(dump()==initial and dump(schema_only=True)==schema,"Prewrite SQL or schema changed")
            mark("METADATA_APPLY_ATTEMPTED")
            probe("metadata-apply",n["METADATA"],"PASS: Scoped metadata commit accepted","apply")
            need(dump(CHANGED)==protected and dump(schema_only=True)==schema,
                 "Unrelated SQL or schema changed during metadata")
            mark("METADATA_APPLY_PASS")
            # Preserve metadata-inclusive database; patch may add only one
            # exact native Patch Log row.
            before_patch=dump(("tabPatch Log",))
            mark("PATCH_ATTEMPTED")
            probe("patch",n["PATCH"],"PASS: Scoped authentic patch accepted")
            need(dump(("tabPatch Log",))==before_patch and dump(CHANGED)==protected
                 and dump(schema_only=True)==schema,"Unrelated SQL or schema changed during patch")
            mark("PATCH_PASS")
            after=dump()
            probe("runtime-verify",n["VERIFY"],"PASS: Native candidate importer authorization smoke")
            successor=rt.smoke()
            need(dump()==after and dump(schema_only=True)==schema
                 and all(a["files_match"](record,backup).values()),"Runtime smoke changed protected state")
            mark("CANDIDATE_READY")
            write("successor.json",local.encode(successor))
            write("successor-binding.json",local.encode({"predecessor":s["OLD_RECORD"],"baseline":BASELINE,
                 "successor":s["digest"](successor),"cutover_checkpoint":checkpoint,
                 "post_metadata_sql":hashlib.sha256(after).hexdigest()}))
            mark("SUCCESSOR_RECORDED")
            quiet()
            need(s["probe"](t,sc,record,base,rt.new,"inactive")==successor,"Successor changed")
            mark("REOPEN_ATTEMPTED")
            sc.run(("systemctl","start",t.SOCKET),timeout=30)
            need(s["probe"](t,sc,record,base,rt.new,"active")==successor,"Public successor differs")
            mg.public_ping(env["HOST"])
            need(s["probe"](t,sc,record,base,rt.new,"active")==successor,"Public successor changed")
            mark("PUBLIC_RESUMED")
            write("PASS",b"scoped equipment activation complete; no import\n")
            print("PASS: Candidate activated with exact protected SQL and durable successor identity",flush=True)
            print("SUCCESSOR SHA256:",s["digest"](successor),flush=True)
            print("REQUIRED: Named-user browser login; no equipment import performed",flush=True)
        except BaseException:
            try:
                adapter.hold_on_failure()
                print("HOLD: Ingress confirmed closed; preserve all journals and containers",flush=True)
            except Exception:
                print("HOLD: Ingress status unverified; immediate operator review required",flush=True)
            raise


def resume_original(args,work,a,s,lib,old,epoch,env,m,write,read):
    """Only pre-replacement recovery; never remove containers or revert SQL."""
    t=m["active_target"];sc=m["service_control"];mg=m["manual_gates"];local=m["capture_local"]
    m["bound_run"].private(work)
    need(isinstance(args.receipt_sha256,str) and re.fullmatch("[0-9a-f]{64}",args.receipt_sha256),"Supply independently recorded activation receipt hash")
    record=read("predecessor.json");base=read("baseline.json")
    need(sc.record_id(record)==s["OLD_RECORD"] and s["digest"](base)==BASELINE and old["configure"](epoch,env,m)==record,"Predecessor recovery identity changed")
    journal=work/"journal"
    m["bound_run"].private(journal)
    phases=sorted(p.name for p in journal.iterdir())
    need(any(x.endswith("-HOLD_ATTEMPTED") for x in phases)
         and not any(any(k in x for k in ("CREATE_","METADATA_","PATCH_","REOPEN_","PUBLIC_RESUMED")) for x in phases),"Replacement or write attempt exists; separate recovery review required")
    need(not any((work/(n+".id")).exists() for n in t.APPS)
         and not (work/"successor.json").exists()
         and not os.path.lexists(work/"original-recovery"),"Prior recovery or replacement exists")
    ids={n:v["id"] for n,v in record["services"].items()}
    wa=m["websocket_authorization"]
    auth=wa.WebsocketAuthorization(work,ACTIVATION,s["OLD_RECORD"],ids["websocket"],args.receipt_sha256)
    auth.verify_historical(s["OLD_RECORD"],ids["websocket"])
    stopped=tuple(n for n in reversed(t.APPS) if not s["container"](t,ids[n])["State"]["Running"])
    need(t.probe(stopped,"inactive")==record,"Original runtime not in exact held state")
    need(set(t.docker("ps","-aq","--no-trunc").splitlines())==set(base["fixed"])|{ids[n] for n in t.APPS},"Unexpected recovery objects")
    need(all(s["fixed"](s["container"](t,cid))==v for cid,v in base["fixed"].items()),"Retained data or history changed")
    for n in t.APPS:
        o=s["container"](t,ids[n]);prior=base["old_apps"][n]
        need(o["State"]["StartedAt"]==prior["started"] and s["profile"](o,t.NET)==prior["profile"],"Original runtime profile changed")
        if n not in stopped:
            m["verified_lifecycle"].snapshot(ids[n],n,record)
    mg.quiet_snapshot(record)
    env["confirm"]("APPROVE ORIGINAL APPLICATION RESUME "+ACTIVATION+"; NO REPLACEMENT OR DB RESTORE; NO OTHER USERS OR WRITERS")
    need(t.probe(stopped,"inactive")==record,"Held identity changed")
    end=datetime.now(timezone.utc)+timedelta(minutes=30)
    ops=mg.ManualGates(record,auth,env["HOST"],mg.SCOPE,"Explicit original application resume before replacement",end)
    gates=m["bound_run"].BoundGates(record,auth,ops)
    adapter=m["verified_lifecycle"].VerifiedLifecycle(record,gates)
    adapter.stopped=stopped
    rec=m["hold_resume"].Journal(work/"original-recovery")
    rec.mark("ORIGINAL_RESUME_ATTEMPTED")
    try:
        adapter.assert_held(ids,stopped)
        for n in t.APPS:
            if n not in adapter.stopped:
                continue
            rec.mark("START_"+n.upper()+"_ATTEMPTED")
            adapter.start_app(m["hold_resume"].start_plan(ids,n),ids[n])
            adapter.assert_held(ids,adapter.stopped)
            rec.mark("START_"+n.upper()+"_PASS")
        adapter.assert_ready(ids)
        rec.mark("REOPEN_ATTEMPTED")
        adapter.open_ingress()
        adapter.assert_public(ids)
        rec.mark("PUBLIC_RESUMED")
        write("ORIGINAL_RESUMED",b"original runtime resumed before replacement; no database restoration\n")
        print("PASS: Exact original application resumed without replacement or database restore",flush=True)
    except BaseException:
        adapter.hold_on_failure()
        raise

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve state; no blind retry or automatic database rollback",flush=True)
        sys.exit(1)
