"""Pure classification of the Equipment activation journal.

No host access, permissions, service actions or database operations.
A result is a review category, never a restart or import authorization.
"""
import re

APPS=("backend","websocket","frontend")
START=("PREFLIGHT_PASS","HOLD_ATTEMPTED","INGRESS_HELD")
STOP=tuple("STOP_"+n.upper()+"_"+suffix for n in reversed(APPS)
           for suffix in ("ATTEMPTED","PASS"))
CREATE=tuple(verb+"_"+n.upper()+"_"+suffix for n in APPS
             for verb in ("CREATE","START") for suffix in ("ATTEMPTED","PASS"))
END=("METADATA_APPLY_ATTEMPTED","METADATA_APPLY_PASS","PATCH_ATTEMPTED",
     "PATCH_PASS","CANDIDATE_READY","SUCCESSOR_RECORDED",
     "REOPEN_ATTEMPTED","PUBLIC_RESUMED")
CHECKPOINTS=(("EXISTING_CHECKPOINT_MATCH",),
             ("CONDITIONAL_CHECKPOINT_ATTEMPTED","CONDITIONAL_CHECKPOINT_NAS_PASS"))
SEQUENCES=tuple(START+STOP+c+CREATE+END for c in CHECKPOINTS)
RECEIPTS={"predecessor.json","baseline.json","cutover-checkpoint.json",
          "protected-sha256","successor.json","successor-binding.json","PASS"}

def classify(journal_names, receipts):
    """Accept only a contiguous prefix of the reviewed executor journal.
    Check evidence presence, not authenticity; independent readback required.
    """
    def hold(reason):
        return {"category":"HOLD_UNRECONCILED","reason":reason}
    if type(journal_names) not in (list,tuple) or type(receipts) not in (list,tuple,set):
        return hold("Malformed evidence")
    if any(type(x) is not str for x in journal_names) or any(type(x) is not str for x in receipts):
        return hold("Malformed evidence")
    ordered=sorted(journal_names)
    if len(ordered)!=len(set(ordered)):
        return hold("Duplicate journal entries")
    phases=[]
    for index,name in enumerate(ordered,1):
        match=re.fullmatch(r"([0-9]{3})-([A-Z0-9_-]+)",name)
        if not match or int(match.group(1))!=index:
            return hold("Invalid journal sequence")
        phases.append(match.group(2))
    phases=tuple(phases)
    if not phases or not any(seq[:len(phases)]==phases for seq in SEQUENCES):
        return hold("Unknown or incomplete journal ordering")
    files=set(receipts)
    if not {"predecessor.json","baseline.json"}<=files:
        return hold("Missing predecessor evidence")
    attempted={n for n in APPS if "CREATE_"+n.upper()+"_ATTEMPTED" in phases}
    created={n for n in APPS if n+".id" in files}
    if not created<=attempted:
        return hold("Unexpected candidate receipt")
    if attempted and not attempted<=created:
        return hold("Candidate create attempt without durable ID; inventory reconciliation required")
    if any(n+".id" not in files for n in APPS if "CREATE_"+n.upper()+"_PASS" in phases):
        return hold("Missing created candidate receipt")
    if attempted and "cutover-checkpoint.json" not in files:
        return hold("Missing cutover checkpoint")
    if "METADATA_APPLY_ATTEMPTED" in phases and "protected-sha256" not in files:
        return hold("Missing prewrite protected SQL evidence")
    if "PASS" in files and "PUBLIC_RESUMED" not in phases:
        return hold("Unexpected completion receipt")
    if {"successor.json","successor-binding.json"} & files and "CANDIDATE_READY" not in phases:
        return hold("Unexpected successor evidence")
    if "SUCCESSOR_RECORDED" in phases and not {"successor.json","successor-binding.json"}<=files:
        return hold("Missing successor evidence")
    if "REOPEN_ATTEMPTED" in phases:
        return {"category":"PUBLIC_ADMISSION_REVIEW","reason":"Reconcile actual ingress, successor identity and public health; do not assume rollback is safe"}
    if "SUCCESSOR_RECORDED" in phases:
        return {"category":"SUCCESSOR_HELD_REVIEW","reason":"Authenticate successor and SQL evidence before any decision on reopening"}
    if "PATCH_ATTEMPTED" in phases:
        return {"category":"PATCH_OUTCOME_REVIEW","reason":"Inspect authentic Patch Log and protected SQL; no repeated patch or database restore"}
    if "METADATA_APPLY_ATTEMPTED" in phases:
        return {"category":"METADATA_OUTCOME_REVIEW","reason":"Inspect actual three permission flags and protected SQL; commit outcome may be ambiguous"}
    if attempted:
        return {"category":"PREWRITE_REPLACEMENT_REVIEW","reason":"Reconcile every candidate ID, held ingress and exact current checkpoint before separately approved original-image recovery"}
    if "HOLD_ATTEMPTED" in phases:
        return {"category":"PRE_REPLACEMENT_REVIEW","reason":"Existing original-resume mode may be considered only after all its own admission and approval checks"}
    return {"category":"PREFLIGHT_ONLY_REVIEW","reason":"No recorded ingress hold attempt; verify current live state"}



def recover_prewrite_held(*, journal_names, receipts, originals, candidates, running,
                          adapter, mark):
    """Bounded application-only recovery transition; ingress stays held.

    No host adapter, CLI, authorization issuer, SQL write, restore, removal,
    creation or reopen. The caller must authenticate durable receipts and
    current exclusive maintenance, prove the exact unchanged cutover SQL and
    files, separately obtain recovery approval, and retain a fresh durable
    recovery journal. Adapter methods must fail closed on drift, enforce
    per-service stop/start policy, and verify exact IDs, configuration,
    endpoints, retained objects and writer boundary at every transition.

    Do not invoke again following any attempted transition without separate
    reconciliation. The adapter's admit method must reject prior recovery.
    """
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    category=classify(journal_names,receipts)["category"]
    need(category=="PREWRITE_REPLACEMENT_REVIEW","Not a prewrite replacement recovery")
    need(type(originals) is dict and set(originals)==set(APPS)
         and type(candidates) is dict and set(candidates)<={n for n in APPS if n+".id" in receipts}
         and set(candidates)=={n for n in APPS if n+".id" in receipts}
         and bool(candidates),"Wrong recovery service inventory")
    ids=list(originals.values())+list(candidates.values())
    need(all(type(cid) is str and re.fullmatch("[0-9a-f]{64}",cid) for cid in ids)
         and len(ids)==len(set(ids)),"Invalid or aliased recovery IDs")
    need(type(running) is set and running<=set(candidates.values()),
         "Unexpected running application during prewrite recovery")
    # All original apps must have stopped before any create attempt. A
    # resumed original or unexpected ID therefore requires separate review.
    originals=dict(originals); candidates=dict(candidates); current=set(running)
    adapter.admit(dict(originals),dict(candidates),set(current))
    adapter.assert_held(set(current))
    mark("PREWRITE_RECOVERY_ATTEMPTED")
    for name in reversed(APPS):
        if name not in candidates or candidates[name] not in current:
            continue
        cid=candidates[name]
        adapter.assert_held(set(current))
        mark("STOP_CANDIDATE_"+name.upper()+"_ATTEMPTED")
        adapter.stop_candidate(name,cid)
        current.remove(cid)
        adapter.assert_held(set(current))
        mark("STOP_CANDIDATE_"+name.upper()+"_PASS")
    need(not current,"Candidate still active")
    for name in APPS:
        cid=originals[name]
        adapter.assert_held(set(current))
        mark("START_ORIGINAL_"+name.upper()+"_ATTEMPTED")
        adapter.start_original(name,cid)
        current.add(cid)
        adapter.assert_held(set(current))
        mark("START_ORIGINAL_"+name.upper()+"_PASS")
    adapter.verify_original_held(dict(originals),dict(candidates))
    adapter.assert_held(set(originals.values()))
    mark("ORIGINAL_READY_HELD")
    return {"state":"ORIGINAL_READY_HELD","public_reopen_authorized":False,
            "database_restore_authorized":False}



def reconcile_prewrite_inventory(*, originals, candidates, fixed, observed, endpoints, data):
    """Exact ID/state reconciliation; no inferred or guessed candidate."""
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    need(type(originals) is dict and set(originals)==set(APPS)
         and type(candidates) is dict and 0<len(candidates)<=3 and set(candidates)<=set(APPS)
         and type(fixed) is set and type(data) is set and len(data)==3 and data<=fixed,
         "Invalid recovery identity scope")
    old=set(originals.values()); new=set(candidates.values())
    need(len(old)==3 and len(new)==len(candidates)
         and not(old&new or old&fixed or new&fixed)
         and all(type(x) is str and re.fullmatch("[0-9a-f]{64}",x) for x in old|new|fixed),
         "Aliased or invalid recovery identity")
    need(type(observed) is dict and set(observed)==old|new|fixed
         and all(type(v) is bool for v in observed.values()),
         "Unexpected recovery container inventory")
    running={cid for cid,state in observed.items() if state}
    need(data<=running and running<=data|new and type(endpoints) is set and endpoints==running,
         "Unexpected running or attached recovery object")
    return running-data


def admit_prewrite_recovery(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    """Concrete read-only admission for the exact held prewrite release.

    Caller must authenticate pinned modules and acquire the existing shared
    maintenance lock and root/operator trust scope. assert_coordination must
    check a separately approved current exclusive maintenance window, not
    issue authorization. No signal, start, stop, mount, capture, SQL mutation,
    restore, public reopen or recovery journal creation is performed here.
    The caller must recheck after each later transition; a snapshot is not
    continuous writer enforcement.
    """
    admitted,_,_,_,_,_=_prepare_prewrite_recovery(a=a,s=s,m=m,lib=lib,old=old,
        epoch=epoch,env=env,work=work,receipt_sha256=receipt_sha256,assert_coordination=assert_coordination)
    return admitted


def _prepare_prewrite_recovery(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    import gzip
    import hashlib
    import json
    from pathlib import Path
    import subprocess

    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    t=m["active_target"];sc=m["service_control"];mg=m["manual_gates"];bs=m["backup_set"]
    activation="a9f2c30d6b0847e3a1c54e729d8b6f10"
    baseline="a3df13c68fcea944cfb4841d18ed2c15455ea541e55a8f1e3e98388a8265b1bb"
    need(work==t.RUN/activation,"Wrong recovery work directory")
    m["bound_run"].private(work)
    m["bound_run"].private(work/"journal")
    def read(name):
        return json.loads(t.trusted_file(work/name))
    names=sorted(p.name for p in (work/"journal").iterdir())
    for name in names:
        need(t.trusted_file(work/"journal"/name)==b"\n","Invalid journal marker")
    files={p.name for p in work.iterdir()}
    need(classify(names,files)["category"]=="PREWRITE_REPLACEMENT_REVIEW"
         and not ({"metadata-recovery.json","protected-sha256","original-recovery",
                   "prewrite-recovery","ORIGINAL_RESUMED","successor.json","PASS"}&files),
         "Recovery is not a fresh prewrite attempt")
    record=read("predecessor.json");base=read("baseline.json")
    need(record==old["configure"](epoch,env,m) and sc.record_id(record)==s["OLD_RECORD"]
         and s["digest"](base)==baseline and base["predecessor"]==s["OLD_RECORD"],
         "Predecessor recovery binding differs")
    original={n:base["old_apps"][n]["id"] for n in APPS}
    need(all(original[n]==record["services"][n]["id"] for n in APPS),"Original IDs differ")
    auth_binding=authenticate_activation_receipt(m=m,work=work,record=record,
        target_id=s["OLD_RECORD"],receipt_sha256=receipt_sha256)
    candidate={n:t.trusted_file(work/(n+".id")).decode().strip() for n in APPS if n+".id" in files}
    data={record["services"][n]["id"] for n in s["DATA"]}
    cutover=read("cutover-checkpoint.json")
    need(type(cutover) is dict and set(cutover)=={"receipt","normalized_sql"}
         and type(cutover["normalized_sql"]) is str and re.fullmatch("[0-9a-f]{64}",cutover["normalized_sql"]),
         "Invalid cutover evidence")
    receipt=cutover["receipt"]
    need(type(receipt) is dict and set(receipt)=={"manifest","target","run_id","class","captured_at"}
         and receipt["target"]==s["OLD_RECORD"] and receipt["class"] in ("daily","pre-upgrade")
         and type(receipt["run_id"]) is str and re.fullmatch("[0-9a-f]{32}",receipt["run_id"])
         and type(receipt["manifest"]) is str and re.fullmatch("[0-9a-f]{64}",receipt["manifest"]),
         "Invalid recovery checkpoint receipt")
    historical=a["history"](lib,m,record)
    historic_receipt=bs.verify(historical,s["OLD_RECORD"],a["MANIFEST"])
    if any(n.endswith("-EXISTING_CHECKPOINT_MATCH") for n in names):
        need(receipt==historic_receipt,"Historical checkpoint mismatch")
        backup=historical
    else:
        need(any(n.endswith("-CONDITIONAL_CHECKPOINT_NAS_PASS") for n in names)
             and receipt["class"]=="pre-upgrade" and receipt["run_id"]!=historic_receipt["run_id"]
             and read("new-local-receipt.json")==read("new-nas-receipt.json")==receipt,
             "Conditional checkpoint evidence mismatch")
        backup=work/"sets"/receipt["run_id"]
        m["bound_run"].private(work/"sets")
        m["bound_run"].private(backup)
    need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Backup receipt differs")
    with gzip.open(backup/"database.sql.gz","rb") as f:
        sql=a["normalized"](f.read(a["MAX_SQL"]+1))
    need(hashlib.sha256(sql).hexdigest()==cutover["normalized_sql"],"Cutover SQL digest differs")

    caddy=mg.caddy_guard()
    candidate_epochs={}
    original_hosts={}
    other_networks=None
    def snapshot(expected=None,resumed=None):
        nonlocal other_networks
        resumed={} if resumed is None else resumed
        assert_coordination()
        need(authenticate_activation_receipt(m=m,work=work,record=record,
            target_id=s["OLD_RECORD"],receipt_sha256=receipt_sha256)==auth_binding,
             "Historical activation authorization changed")
        need(sorted(p.name for p in (work/"journal").iterdir())==names
             and all(t.trusted_file(work/"journal"/n)==b"\n" for n in names)
             and read("predecessor.json")==record and read("baseline.json")==base
             and read("cutover-checkpoint.json")==cutover
             and all(t.trusted_file(work/(n+".id")).decode().strip()==cid for n,cid in candidate.items())
             and not any((work/n).exists() for n in ("metadata-recovery.json","protected-sha256","successor.json","PASS")),
             "Activation evidence changed during recovery")
        s["proxy"](t,record,"inactive")
        need(mg.caddy_guard()==caddy,"Caddy identity changed")
        objects={cid:s["container"](t,cid) for cid in t.docker("ps","-aq","--no-trunc").splitlines()}
        need(all(obj["Id"]==cid for cid,obj in objects.items()),"Container identity mismatch")
        net=s["network"](t)
        states={cid:o["State"]["Running"] for cid,o in objects.items()}
        if expected is None:
            active=reconcile_prewrite_inventory(originals=original,candidates=candidate,
                fixed=set(base["fixed"]),observed=states,endpoints=set(net["Containers"]),data=data)
        else:
            need(type(expected) is set and expected<=set(original.values())|set(candidate.values())
                 and not (expected&set(original.values()) and expected&set(candidate.values()))
                 and set(states)==set(original.values())|set(candidate.values())|set(base["fixed"])
                 and all(type(v) is bool for v in states.values())
                 and {cid for cid,v in states.items() if v}==data|expected
                 and set(net["Containers"])==data|expected,
                 "Unexpected recovery transition inventory")
            need(set(resumed)=={n for n,cid in original.items() if cid in expected},
                 "Original restart epochs not reconciled")
            active=expected
        others={n:s["digest"](json.loads(t.docker("network","inspect",n))[0])
                for n in t.docker("network","ls","-q").splitlines() if n!=record["network_id"]}
        if other_networks is None:
            other_networks=others
        need(others==other_networks,"Historical network changed")
        need(net["Id"]==record["network_id"] and s["digest"](s["stable_network"](net))==base["network"]
             and all(net["Containers"].get(cid)==v for cid,v in base["data_endpoints"].items())
             and s["volume_inventory"](t)==base["volumes"],"Recovery network or volume changed")
        need(all(s["fixed"](objects[cid])==v for cid,v in base["fixed"].items()),"Retained service changed")
        for n,cid in original.items():
            o=objects[cid];p=base["old_apps"][n]
            need(o["Name"]==p["name"] and o["Image"]==p["image"]
                 and not o["State"]["OOMKilled"]
                 and o["State"]["StartedAt"]==resumed.get(n,p["started"]),
                 "Original container drift")
            got=s["profile"](o,t.NET)
            if n not in resumed:
                need(got==p["profile"],"Stopped original profile differs")
                original_hosts.setdefault(n,dict(o["HostConfig"]))
            else:
                h=dict(o["HostConfig"]); prior=dict(original_hosts[n])
                need(set(h)==set(prior) and "OomKillDisable" in h
                     and all(v is None or v is False for v in (h["OomKillDisable"],prior["OomKillDisable"])),
                     "Restarted original HostConfig scope differs")
                h["OomKillDisable"]=prior["OomKillDisable"]=False
                need(h==prior and {k:v for k,v in got.items() if k!="host_sha256"}==
                     {k:v for k,v in p["profile"].items() if k!="host_sha256"},
                     "Restarted original launch profile differs")
                need(t.identity(o,n,cid)==record["services"][n],"Original active identity differs")
                m["verified_lifecycle"].snapshot(cid,n,record)
                ep=o["NetworkSettings"]["Networks"][t.NET]; e=net["Containers"][cid]
                need(e["Name"]==o["Name"][1:] and e["IPv4Address"]==ep["IPAddress"]+"/16"
                     and not e["IPv6Address"] and e["EndpointID"]==ep["EndpointID"]
                     and e["MacAddress"]==ep["MacAddress"],"Original endpoint differs")
        for n,cid in candidate.items():
            o=objects[cid]
            s["replacement"](t,n,o,base,cid,cid in active)
            epoch_key=(o["State"]["StartedAt"],o["RestartCount"])
            candidate_epochs.setdefault(n,epoch_key)
            need(candidate_epochs[n]==epoch_key,"Candidate unexpectedly restarted")
            # Exact predecessor HostConfig, except the already accepted
            # Docker default null/false OOM representation.
            h=dict(o["HostConfig"]);prior=dict(original_hosts[n])
            need(set(h)==set(prior) and "OomKillDisable" in h
                 and all(v is None or v is False for v in (h["OomKillDisable"],prior["OomKillDisable"])),
                 "Candidate HostConfig scope differs")
            h["OomKillDisable"]=prior["OomKillDisable"]=False
            need(h==prior,"Candidate HostConfig differs")
            if cid in active:
                ep=o["NetworkSettings"]["Networks"][t.NET];e=net["Containers"][cid]
                need(e["Name"]==o["Name"][1:] and e["IPv4Address"]==base["addresses"][n]+"/16"
                     and not e["IPv6Address"] and e["EndpointID"]==ep["EndpointID"]
                     and e["MacAddress"]==ep["MacAddress"],"Candidate endpoint differs")
        running={n:record["services"][n]["id"] for n in s["DATA"]}
        running.update({n:cid for n,cid in candidate.items() if cid in active})
        running.update({n:cid for n,cid in original.items() if cid in active})
        allowed=set();addresses=set()
        for cid in running.values():
            addresses.add(objects[cid]["NetworkSettings"]["Networks"][t.NET]["IPAddress"])
            lines=t.docker("top",cid,"-eo","pid").splitlines()
            need(lines and lines[0].strip()=="PID","Unexpected PID inventory")
            allowed.update(int(x.strip()) for x in lines[1:])
        mg.host_quiet(addresses)
        mg.app_quiet(running)
        mg.writer_snapshot([Path(p) for p in record["volumes"].values()],allowed)
        query=("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; "
               "SELECT COUNT(*) FROM information_schema.INNODB_TRX; "
               "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');")
        out=t.command(t.D+("exec","-i",record["services"]["db"]["id"],"sh","-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot --binary-mode -N'),query.encode())
        need(out=="OFF\n0\n0\n0","Unexpected database activity")
        assert_coordination()
        return active

    def verify(expected=None,resumed=None):
        active=snapshot(expected,resumed)
        q=subprocess.run(m["capture_local"].dump_command(record["services"]["db"]["id"],record["database"]),
                         capture_output=True,timeout=900)
        need(q.returncode==0 and a["normalized"](q.stdout)==sql
             and all(a["files_match"](record,backup).values()),"Held SQL or files differ from cutover")
        need(snapshot(expected,resumed)==active,"Recovery runtime changed during comparison")
        need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Backup changed during comparison")
        return active
    active=verify()
    admitted={"originals":original,"candidates":candidate,"running":active,
              "checkpoint":receipt,"checkpoint_state":"MATCH","activation_authorization":auth_binding,
              "recovery_authorized":False}
    # Private in-memory context, not execution permission or NAS readback.
    return admitted,verify,record,base,names,files


def bounded_candidate_stop(*, docker, name, cid, candidates, running, inspect, run, guard, attempted):
    """One approved 20-second Docker stop, exact candidate application only.

    Possible forced fallback is deliberately bounded by the owner-approved
    policy. No retry, extra signal or action on data services. Caller records
    a durable attempt first, authenticates image/identity and writer hold in
    guard, and independently verifies SQL/files before any later transition.
    """
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    need(docker==("docker","--host","unix:///var/run/docker.sock")
         and name in APPS and candidates.get(name)==cid
         and re.fullmatch("[0-9a-f]{64}",cid) and cid in running and cid not in attempted,
         "Unexpected or repeated candidate stop")
    guard()
    first=inspect(cid)
    need(first["Id"]==cid and first["State"]["Running"] is True
         and not first["State"]["OOMKilled"],"Candidate stop state differs")
    attempted.add(cid)
    run(docker+("stop","--time","20",cid),timeout=45)
    final=inspect(cid)
    need(final["Id"]==cid and final["Image"]==first["Image"]
         and final["State"]["StartedAt"]==first["State"]["StartedAt"]
         and final["RestartCount"]==first["RestartCount"]
         and final["State"]["Running"] is False and final["State"]["OOMKilled"] is False
         and final["State"]["ExitCode"] in (0,137,143),
         "Unexpected candidate stop outcome; preserve evidence")
    return final["State"]["ExitCode"]


def execute_prewrite_recovery_held(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    """Review-library adapter for approved emergency prewrite recovery only.

    No CLI, public reopen, activation, backup creation, import, database
    restore or repeat. Caller must authenticate the pinned modules, acquire
    the existing shared lock/trust scope, and maintain truthful exclusive
    operator coordination. The separately approved policy is not current
    host/maintenance authorization. Any failure leaves ingress held and
    durable attempt evidence; no automatic escalation or restart.
    """
    import subprocess
    from pathlib import Path
    t=m["active_target"];sc=m["service_control"]
    admitted,verify,record,base,names,files=_prepare_prewrite_recovery(
        a=a,s=s,m=m,lib=lib,old=old,epoch=epoch,env=env,work=work,
        receipt_sha256=receipt_sha256,assert_coordination=assert_coordination)
    original=admitted["originals"];candidate=admitted["candidates"]
    current=set(admitted["running"]);initial_running=set(current)
    resumed={};attempted=set()
    journal_path=work/"prewrite-recovery"
    env["confirm"]("APPROVE HELD PREWRITE RECOVERY "+work.name+
        "; EXACT CANDIDATE STOP 20 SECONDS POSSIBLE FORCED FALLBACK; "+
        "NO OTHER USERS OR WRITERS; NO DB RESTORE OR REOPEN")
    verify(current,resumed)
    journal=None
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    def mark(phase):
        nonlocal journal
        if journal is None:
            need(phase=="PREWRITE_RECOVERY_ATTEMPTED" and not journal_path.exists(),
                 "Recovery journal already exists")
            journal=m["hold_resume"].Journal(journal_path)
        journal.mark(phase)

    class Adapter:
        def admit(self,old_ids,new_ids,active):
            need(old_ids==original and new_ids==candidate and active==current
                 and not journal_path.exists(),"Recovery admission changed or replayed")
            verify(current,resumed)
        def assert_held(self,active):
            need(active==current,"Recovery transition state differs")
            verify(current,resumed)
        def stop_candidate(self,n,cid):
            code=bounded_candidate_stop(docker=t.D,name=n,cid=cid,candidates=candidate,
                running=current,inspect=lambda v:s["container"](t,v),run=sc.run,
                guard=lambda:verify(current,resumed),attempted=attempted)
            current.remove(cid)
            # Exit code recorded privately; 137 is allowed by the specific
            # policy, not described as graceful. Never stop again.
            local=m["capture_local"]
            local.write(journal_path/(n+".exit"),(str(code)+"\n").encode())
            local.syncdir(journal_path)
        def start_original(self,n,cid):
            need(cid==original.get(n) and cid not in current
                 and not current&set(candidate.values()),"Unexpected original start")
            verify(current,resumed)
            before=s["container"](t,cid)
            need(before["State"]["Running"] is False,"Original already running")
            sc.run(t.D+("start",cid),timeout=60)
            after=s["container"](t,cid)
            need(after["State"]["Running"] is True and after["Id"]==cid
                 and after["State"]["StartedAt"]!=before["State"]["StartedAt"],
                 "Original restart not established")
            resumed[n]=after["State"]["StartedAt"]
            current.add(cid)
            port={"backend":8000,"websocket":9000,"frontend":8080}[n]
            probe="import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()"
            def ready():
                assert_coordination()
                o=s["container"](t,cid)
                need(o["State"]["Running"] and o["State"]["StartedAt"]==resumed[n],
                     "Original restart epoch changed")
                q=subprocess.run(t.D+("exec",cid,t.BENCH+"/env/bin/python","-B","-c",probe,str(port)),
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
                return q.returncode==0
            sc.await_check(ready,timeout=90)
        def verify_original_held(self,old_ids,new_ids):
            need(old_ids==original and new_ids==candidate and current==set(original.values()),
                 "Original runtime not fully recovered")
            verify(current,resumed)
            # Do not reopen public ingress. TCP readiness plus exact original
            # process identity and whole-SQL parity is held-state evidence.
            # Native/HTTPS/named-user public admission is a separate step.
    result=recover_prewrite_held(journal_names=names,receipts=files,originals=original,
        candidates=candidate,running=current,adapter=Adapter(),mark=mark)
    verify(current,resumed)
    need(t.probe((),"inactive")==record,"Recovered original native identity differs")
    binding=completed_recovery_binding(s=s,t=t,record=record,base=base,original=original,
        candidate=candidate,initial_running=initial_running,
        activation_names=names,cutover=admitted["checkpoint"],
        authorization=admitted["activation_authorization"])
    verify(current,resumed)
    local=m["capture_local"]
    local.write(journal_path/"recovered-binding.json",local.encode(binding))
    local.syncdir(journal_path)
    need(t.trusted_file(journal_path/"recovered-binding.json")==local.encode(binding),
         "Recovered binding readback differs")
    return result


def completed_recovery_sequence(candidate, initial_running):
    """Exact terminal recovery journal; no incomplete sequence is accepted."""
    if (type(candidate) is not dict or not 0<len(candidate)<=3
        or not set(candidate)<=set(APPS)
        or len(set(candidate.values()))!=len(candidate)
        or not all(type(v) is str and re.fullmatch("[0-9a-f]{64}",v) for v in candidate.values())
        or type(initial_running) is not set or not initial_running<=set(candidate.values())):
        raise RuntimeError("Invalid completed recovery scope")
    stopped=[n for n in reversed(APPS) if candidate.get(n) in initial_running]
    phases=["PREWRITE_RECOVERY_ATTEMPTED"]
    for n in stopped:
        phases+=["STOP_CANDIDATE_"+n.upper()+"_ATTEMPTED","STOP_CANDIDATE_"+n.upper()+"_PASS"]
    for n in APPS:
        phases+=["START_ORIGINAL_"+n.upper()+"_ATTEMPTED","START_ORIGINAL_"+n.upper()+"_PASS"]
    phases+=["ORIGINAL_READY_HELD"]
    return ["%03d-%s"%(i,p) for i,p in enumerate(phases,1)],set(stopped)


def completed_recovery_binding(*, s,t,record,base,original,candidate,initial_running,activation_names,cutover,authorization):
    """Read-only final identity snapshot. The caller verifies held integrity."""
    import json
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    completed_recovery_sequence(candidate,initial_running)
    data={record["services"][n]["id"] for n in s["DATA"]}
    old=set(original.values()); new=set(candidate.values()); fixed=set(base["fixed"])
    need(set(original)==set(APPS) and len(old)==3 and data<=fixed
         and not(old&new or old&fixed or new&fixed),"Wrong recovered identity scope")
    objects={cid:s["container"](t,cid) for cid in t.docker("ps","-aq","--no-trunc").splitlines()}
    net=s["network"](t)
    need(set(objects)==old|new|fixed and all(o["Id"]==cid for cid,o in objects.items())
         and {cid for cid,o in objects.items() if o["State"]["Running"]}==old|data
         and set(net["Containers"])==old|data,"Recovered runtime inventory differs")
    need(all(s["fixed"](objects[cid])==v for cid,v in base["fixed"].items())
         and net["Id"]==record["network_id"]
         and s["digest"](s["stable_network"](net))==base["network"]
         and all(net["Containers"].get(cid)==v for cid,v in base["data_endpoints"].items())
         and s["volume_inventory"](t)==base["volumes"],"Recovered retained objects differ")
    for n,cid in candidate.items():
        s["replacement"](t,n,objects[cid],base,cid,False)
    for n,cid in original.items():
        need(t.identity(objects[cid],n,cid)==record["services"][n],"Recovered original identity differs")
    return {"schema":1,"predecessor":s["OLD_RECORD"],"baseline":s["digest"](base),
            "activation_journal":s["digest"](activation_names),"cutover":cutover,
            "activation_authorization":authorization,
            "originals":original,"candidates":candidate,"initial_running":sorted(initial_running),
            "container_fingerprints":{cid:s["fixed"](o) for cid,o in objects.items()},
            "candidate_exits":{n:objects[cid]["State"]["ExitCode"] for n,cid in candidate.items()},
            "endpoints":s["digest"](net["Containers"]),
            "other_networks":{n:s["digest"](json.loads(t.docker("network","inspect",n))[0])
                for n in t.docker("network","ls","-q").splitlines() if n!=record["network_id"]}}


def validate_completed_recovery_files(candidate, initial_running, markers, exits):
    expected,stopped=completed_recovery_sequence(candidate,initial_running)
    if (markers!=expected or type(exits) is not dict or set(exits)!=stopped
        or any(type(v) is not int or v not in (0,137,143) for v in exits.values())):
        raise RuntimeError("Incomplete or inconsistent recovery journal")
    return True


def review_recovered_original(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    """Read-only held admission after successful prewrite recovery.

    Caller authenticates pinned modules, shared maintenance lock and current
    operator coordination. No reopen, restart, import or restoration.
    A missing receipt after an interruption is an explicit HOLD.
    """
    result,_,_,_=_prepare_recovered_original(a=a,s=s,m=m,lib=lib,old=old,
        epoch=epoch,env=env,work=work,receipt_sha256=receipt_sha256,
        assert_coordination=assert_coordination)
    return result


def _prepare_recovered_original(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    import gzip
    import hashlib
    import json
    import subprocess
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    t=m["active_target"];sc=m["service_control"];mg=m["manual_gates"];bs=m["backup_set"]
    need(work==t.RUN/"a9f2c30d6b0847e3a1c54e729d8b6f10","Wrong activation directory")
    for p in (work,work/"journal",work/"prewrite-recovery"):
        m["bound_run"].private(p)
    def read(p):
        return json.loads(t.trusted_file(p))
    names=sorted(p.name for p in (work/"journal").iterdir())
    files={p.name for p in work.iterdir()}
    need(classify(names,files)["category"]=="PREWRITE_REPLACEMENT_REVIEW"
         and not ({"metadata-recovery.json","protected-sha256","original-recovery",
                   "ORIGINAL_RESUMED","successor.json","PASS"}&files),
         "Not a recovered prewrite release")
    need(all(t.trusted_file(work/"journal"/n)==b"\n" for n in names),"Activation marker differs")
    record=read(work/"predecessor.json");base=read(work/"baseline.json")
    need(record==old["configure"](epoch,env,m) and sc.record_id(record)==s["OLD_RECORD"]
         and s["digest"](base)=="a3df13c68fcea944cfb4841d18ed2c15455ea541e55a8f1e3e98388a8265b1bb",
         "Wrong original enrollment")
    auth_binding=authenticate_activation_receipt(m=m,work=work,record=record,
        target_id=s["OLD_RECORD"],receipt_sha256=receipt_sha256)
    original={n:base["old_apps"][n]["id"] for n in APPS}
    need(all(original[n]==record["services"][n]["id"] for n in APPS),"Original IDs differ")
    candidate={n:t.trusted_file(work/(n+".id")).decode().strip() for n in APPS if n+".id" in files}
    cutover=read(work/"cutover-checkpoint.json")
    need(type(cutover) is dict and set(cutover)=={"receipt","normalized_sql"},"Invalid cutover evidence")
    receipt=cutover["receipt"]
    historical=a["history"](lib,m,record)
    old_receipt=bs.verify(historical,s["OLD_RECORD"],a["MANIFEST"])
    if any(n.endswith("-EXISTING_CHECKPOINT_MATCH") for n in names):
        need(receipt==old_receipt,"Historical checkpoint differs")
        backup=historical
    else:
        need(receipt["class"]=="pre-upgrade" and receipt["target"]==s["OLD_RECORD"]
             and type(receipt["run_id"]) is str and re.fullmatch("[0-9a-f]{32}",receipt["run_id"])
             and receipt["run_id"]!=old_receipt["run_id"]
             and read(work/"new-local-receipt.json")==read(work/"new-nas-receipt.json")==receipt,
             "Conditional checkpoint differs")
        backup=work/"sets"/receipt["run_id"]
        m["bound_run"].private(work/"sets")
        m["bound_run"].private(backup)
    need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Cutover backup differs")
    with gzip.open(backup/"database.sql.gz","rb") as f:
        sql=a["normalized"](f.read(a["MAX_SQL"]+1))
    need(hashlib.sha256(sql).hexdigest()==cutover["normalized_sql"],"Cutover SQL digest differs")
    directory=work/"prewrite-recovery"
    saved=read(directory/"recovered-binding.json")
    need(type(saved.get("initial_running")) is list
         and all(type(v) is str for v in saved["initial_running"])
         and len(set(saved["initial_running"]))==len(saved["initial_running"]),"Invalid recovery running set")
    initial=set(saved["initial_running"])
    expected,stopped=completed_recovery_sequence(candidate,initial)
    expected_files=set(expected)|{n+".exit" for n in stopped}|{"recovered-binding.json"}
    caddy=mg.caddy_guard()
    def guard(ingress="inactive",quiet=True):
        need(ingress in ("inactive","active"),"Invalid recovered ingress state")
        assert_coordination()
        need(authenticate_activation_receipt(m=m,work=work,record=record,
            target_id=s["OLD_RECORD"],receipt_sha256=receipt_sha256)==auth_binding,
             "Historical activation authorization changed")
        need({p.name for p in directory.iterdir()}==expected_files
             and sorted(p.name for p in (work/"journal").iterdir())==names
             and all(t.trusted_file(work/"journal"/n)==b"\n" for n in names)
             and read(work/"predecessor.json")==record and read(work/"baseline.json")==base
             and read(work/"cutover-checkpoint.json")==cutover
             and read(directory/"recovered-binding.json")==saved
             and all(t.trusted_file(work/(n+".id")).decode().strip()==cid for n,cid in candidate.items()),
             "Recovery evidence changed")
        need(all(t.trusted_file(directory/n)==b"\n" for n in expected),"Recovery marker differs")
        exits={}
        for n in stopped:
            raw=t.trusted_file(directory/(n+".exit"))
            need(raw in (b"0\n",b"137\n",b"143\n"),"Recovery exit evidence differs")
            exits[n]=int(raw)
        validate_completed_recovery_files(candidate,initial,expected,exits)
        need(mg.caddy_guard()==caddy and t.probe((),ingress)==record,"Recovered target changed")
        actual=completed_recovery_binding(s=s,t=t,record=record,base=base,original=original,
            candidate=candidate,initial_running=initial,activation_names=names,cutover=receipt,
            authorization=auth_binding)
        need(actual==saved and all(actual["candidate_exits"][n]==v for n,v in exits.items()),
             "Recovered identity or stop receipt changed")
        for n in APPS:
            m["verified_lifecycle"].snapshot(original[n],n,record)
        if not quiet:
            assert_coordination()
            return
        mg.quiet_snapshot(record)
        query=("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; "
               "SELECT COUNT(*) FROM information_schema.INNODB_TRX; "
               "SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');")
        out=t.command(t.D+("exec","-i",record["services"]["db"]["id"],"sh","-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot --binary-mode -N'),query.encode())
        need(out=="OFF\n0\n0\n0","Unexpected database activity")
        assert_coordination()
    def verify_held():
        guard()
        q=subprocess.run(m["capture_local"].dump_command(record["services"]["db"]["id"],record["database"]),
                         capture_output=True,timeout=900)
        need(q.returncode==0 and a["normalized"](q.stdout)==sql
             and all(a["files_match"](record,backup).values()),"Recovered database or files differ")
        guard()
        need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Cutover backup changed")
    verify_held()
    result={"state":"ORIGINAL_READY_HELD","checkpoint":"MATCH","public_reopen_authorized":False,
            "database_restore_authorized":False}
    return result,record,guard,verify_held


def validate_consumed_activation(receipt, consumed, *, receipt_sha256, run_id, container_id):
    """Check exact consumed marker against independently authenticated receipt."""
    from datetime import datetime
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    need(type(receipt) is dict and type(consumed) is dict
         and set(consumed)=={"receipt_sha256","run_id","container_id","attempted_at"}
         and consumed["receipt_sha256"]==receipt_sha256
         and consumed["run_id"]==receipt["run_id"]==run_id
         and consumed["container_id"]==receipt["container_id"]==container_id,
         "Activation consumption marker differs")
    try:
        start,end,attempt=(datetime.fromisoformat(v) for v in
                           (receipt["approved_at"],receipt["expires_at"],consumed["attempted_at"]))
    except (TypeError,ValueError,KeyError):
        raise RuntimeError("Invalid activation consumption time") from None
    need(all(v.utcoffset() is not None for v in (start,end,attempt))
         and start<=attempt<end,"Activation consumption outside authorized interval")
    return True


def authenticate_activation_receipt(*, m,work,record,target_id,receipt_sha256):
    """Historical proof only. Never creates or consumes an authorization.

    receipt_sha256 must be supplied from independently retained operator
    output, never calculated from the receipt to establish its own trust.
    A prewrite replacement necessarily followed the completed original
    websocket stop, so the historical consumption marker must exist.
    """
    import hashlib
    import json
    import os
    import stat
    wa=m["websocket_authorization"]
    t=m["active_target"]
    cid=record["services"]["websocket"]["id"]
    auth=wa.WebsocketAuthorization(work,work.name,target_id,cid,receipt_sha256)
    auth.verify_historical(target_id,cid)
    def private_bytes(name):
        p=work/name
        with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
            st=os.fstat(f.fileno())
            if not (stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid()
                    and stat.S_IMODE(st.st_mode)==0o600 and st.st_nlink==1
                    and 0<st.st_size<=8192):
                raise RuntimeError("Untrusted activation evidence")
            raw=f.read(8193)
            if len(raw)!=st.st_size:
                raise RuntimeError("Activation evidence changed during read")
            return raw
    raw=private_bytes(wa.RECEIPT)
    if hashlib.sha256(raw).hexdigest()!=receipt_sha256:
        raise RuntimeError("Historical authorization digest differs")
    marker=private_bytes(wa.USED)
    receipt=json.loads(raw,object_pairs_hook=wa.unique_object)
    consumed=json.loads(marker,object_pairs_hook=wa.unique_object)
    validate_consumed_activation(receipt,consumed,receipt_sha256=receipt_sha256,
        run_id=work.name,container_id=cid)
    return {"receipt_sha256":receipt_sha256,
            "consumed_sha256":hashlib.sha256(marker).hexdigest()}


def recovered_public_sequence(*, verify_held, confirm, open_ingress, verify_public,
                              confirm_login, verify_identity, hold_on_failure, mark):
    """Reviewed public-admission sequence; no implicit authorization or retry.

    This coordinator is tested with synthetic callbacks. Its production
    adapter must authenticate every receipt and current writer coordination.
    A failed open or login returns to verified ingress hold if possible.
    """
    verify_held()
    confirm()
    verify_held()
    mark("RECOVERED_PUBLIC_ADMISSION_ATTEMPTED")
    mark("REOPEN_ATTEMPTED")
    try:
        open_ingress()
        verify_public()
        mark("HTTPS_PASS")
        confirm_login()
        verify_identity()
        mark("NAMED_LOGIN_CONFIRMED")
        mark("RECOVERED_PUBLIC_RESUMED")
    except BaseException:
        # Once reopening is attempted, including a partial/uncertain open,
        # re-establish the existing verified route hold. Never restart apps.
        try:
            hold_on_failure()
        except Exception as exc:
            raise RuntimeError("Recovered public admission failed; ingress hold unverified") from exc
        raise
    return {"state":"RECOVERED_PUBLIC_RESUMED","database_restore_authorized":False,
            "import_authorized":False}


def resume_recovered_original_public(*, a,s,m,lib,old,epoch,env,work,receipt_sha256,assert_coordination):
    """Separately confirmed prewrite original recovery public admission.

    Review library, no CLI. Caller must hold the shared maintenance lock,
    authenticate pinned modules and supply genuine current coordination.
    The owner-approved candidate stop policy is not public reopen approval.
    No candidate activation, data import, database restore or automatic
    retry. A completed prewrite recovery and exact held checkpoint are
    prerequisites; no post-metadata recovery is admitted here.
    """
    import os
    import json
    t=m["active_target"];sc=m["service_control"];mg=m["manual_gates"]
    directory=work/"recovered-public-admission"
    def need(ok,msg):
        if not ok:
            raise RuntimeError(msg)
    need(not os.path.lexists(directory),"Prior public admission attempt; reconcile instead")
    _,record,guard,verify_held=_prepare_recovered_original(a=a,s=s,m=m,lib=lib,old=old,
        epoch=epoch,env=env,work=work,receipt_sha256=receipt_sha256,
        assert_coordination=assert_coordination)
    class Gates:
        def writers_held(self,observed):
            need(observed==record,"Recovered gate target differs")
            guard()
        def public_verified(self,observed):
            need(observed==record,"Recovered public gate target differs")
            guard("active",False)
            mg.public_ping(env["HOST"])
            guard("active",False)
    adapter=sc.ServiceControl(record,Gates())
    journal=None
    def mark(phase):
        nonlocal journal
        if journal is None:
            need(phase=="RECOVERED_PUBLIC_ADMISSION_ATTEMPTED"
                 and not os.path.lexists(directory),"Prior public admission attempt")
            journal=m["hold_resume"].Journal(directory)
        journal.mark(phase)
    def check_held_ready():
        verify_held()
        adapter.assert_ready(adapter.ids)
        # An internal health ping is not a named-user acceptance and must
        # not alter the prewrite checkpoint.
        verify_held()
    def confirm():
        env["confirm"]("APPROVE RECOVERED ORIGINAL PUBLIC RESUME "+work.name+
            "; EXACT ORIGINAL APPLICATION ONLY; NO IMPORT OR DB RESTORE; "+
            "NO OTHER USERS OR WRITERS UNTIL NAMED LOGIN ACCEPTED")
    def open_ingress():
        guard()
        adapter.open_ingress()
    def verify_public():
        adapter.assert_public(adapter.ids)
        _,_,addresses=mg.live_inventory(record)
        mg.settle_proxy(addresses,lambda:guard("active",False))
        guard("active")
    def confirm_login():
        env["confirm"]("CONFIRM NAMED USER LOGIN PASSED ON RECOVERED ORIGINAL "+
            work.name+"; ORIGINAL EQUIPMENT READ VERIFIED; CLOSE TEST BROWSER TABS")
    def verify_identity():
        # The intentional login can legitimately change session rows.
        # Do not claim continued full SQL parity after opening or login.
        guard("active",False)
    result=recovered_public_sequence(verify_held=check_held_ready,confirm=confirm,
        open_ingress=open_ingress,verify_public=verify_public,confirm_login=confirm_login,
        verify_identity=verify_identity,hold_on_failure=adapter.hold_on_failure,mark=mark)
    return result
