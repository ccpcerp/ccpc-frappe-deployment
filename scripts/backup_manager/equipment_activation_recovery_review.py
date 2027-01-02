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


def admit_prewrite_recovery(*, a,s,m,lib,old,epoch,env,work,assert_coordination):
    """Concrete read-only admission for the exact held prewrite release.

    Caller must authenticate pinned modules and acquire the existing shared
    maintenance lock and root/operator trust scope. assert_coordination must
    check a separately approved current exclusive maintenance window, not
    issue authorization. No signal, start, stop, mount, capture, SQL mutation,
    restore, public reopen or recovery journal creation is performed here.
    The caller must recheck after each later transition; a snapshot is not
    continuous writer enforcement.
    """
    import gzip
    import hashlib
    import json
    import os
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
    def snapshot():
        assert_coordination()
        s["proxy"](t,record,"inactive")
        need(mg.caddy_guard()==caddy,"Caddy identity changed")
        objects={cid:s["container"](t,cid) for cid in t.docker("ps","-aq","--no-trunc").splitlines()}
        need(all(obj["Id"]==cid for cid,obj in objects.items()),"Container identity mismatch")
        net=s["network"](t)
        active=reconcile_prewrite_inventory(originals=original,candidates=candidate,
            fixed=set(base["fixed"]),observed={cid:o["State"]["Running"] for cid,o in objects.items()},
            endpoints=set(net["Containers"]),data=data)
        need(net["Id"]==record["network_id"] and s["digest"](s["stable_network"](net))==base["network"]
             and all(net["Containers"].get(cid)==v for cid,v in base["data_endpoints"].items())
             and s["volume_inventory"](t)==base["volumes"],"Recovery network or volume changed")
        need(all(s["fixed"](objects[cid])==v for cid,v in base["fixed"].items()),"Retained service changed")
        for n,cid in original.items():
            o=objects[cid];p=base["old_apps"][n]
            need(o["Name"]==p["name"] and o["Image"]==p["image"]
                 and o["State"]["StartedAt"]==p["started"]
                 and s["profile"](o,t.NET)==p["profile"],"Original container drift")
        for n,cid in candidate.items():
            o=objects[cid]
            s["replacement"](t,n,o,base,cid,cid in active)
            # Exact predecessor HostConfig, except the already accepted
            # Docker default null/false OOM representation.
            h=dict(o["HostConfig"]);prior=dict(objects[original[n]]["HostConfig"])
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

    active=snapshot()
    q=subprocess.run(m["capture_local"].dump_command(record["services"]["db"]["id"],record["database"]),
                     capture_output=True,timeout=900)
    need(q.returncode==0 and a["normalized"](q.stdout)==sql
         and all(a["files_match"](record,backup).values()),"Held SQL or files differ from cutover")
    need(snapshot()==active,"Recovery runtime changed during comparison")
    need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Backup changed during comparison")
    # Private return to a later reviewed caller, not a public receipt or
    # execution permission. No actual NAS mount/re-read is done here.
    return {"originals":original,"candidates":candidate,"running":active,
            "checkpoint":receipt,"checkpoint_state":"MATCH","recovery_authorized":False}
