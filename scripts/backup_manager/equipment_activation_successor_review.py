"""Read-only successor receipt and import admission review.

Library only; no import execution, maintenance operations, backup capture,
automatic recovery, or permission changes. The caller must authenticate
the pinned source chain, hold the shared maintenance lock, and provide
the actual root-private activation work directory.
"""
import gzip
import json
import re
import sys
from datetime import datetime

HEX=re.compile("[0-9a-f]{64}")
RUN=re.compile("[0-9a-f]{32}")
ACTIVATION="a9f2c30d6b0847e3a1c54e729d8b6f10"
BASELINE="a3df13c68fcea944cfb4841d18ed2c15455ea541e55a8f1e3e98388a8265b1bb"
SUCCESS_MARK=b"scoped equipment activation complete; no import\n"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def hex64(value):
    return type(value) is str and HEX.fullmatch(value) is not None

def validate_binding(s,record,base,successor,binding,cutover,phases,original_receipt):
    """Check exact internal relationships, not live state or freshness."""
    need(s["digest"](base)==BASELINE and base["predecessor"]==s["OLD_RECORD"],
         "Wrong predecessor baseline")
    need(set(binding)=={"predecessor","baseline","successor","cutover_checkpoint","post_metadata_sql"}
         and binding["predecessor"]==s["OLD_RECORD"] and binding["baseline"]==BASELINE
         and binding["successor"]==s["digest"](successor) and hex64(binding["post_metadata_sql"]),
         "Invalid successor binding")
    need(successor["predecessor"]==s["OLD_RECORD"] and successor["baseline_sha256"]==BASELINE
         and successor["release"]==s["RELEASE"] and successor["backup"]==s["BACKUP"]
         and successor["manifest"]==s["MANIFEST"],"Unexpected successor release")
    for name in ("database","site","network_id","config_sha256","proxy_unit_sha256","proxy_override_sha256","volumes"):
        need(successor[name]==record[name],"Successor changed retained binding")
    need(set(successor["services"])==set(s["APPS"]+s["DATA"]),"Wrong successor services")
    for name in s["DATA"]:
        need(successor["services"][name]==record["services"][name],"Retained data identity changed")
    need(set(cutover)=={"receipt","normalized_sql"} and hex64(cutover["normalized_sql"])
         and cutover["receipt"]==binding["cutover_checkpoint"],"Cutover checkpoint mismatch")
    receipt=cutover["receipt"]
    need(type(receipt) is dict and set(receipt)=={"manifest","target","run_id","class","captured_at"}
         and hex64(receipt["manifest"]) and receipt["target"]==s["OLD_RECORD"]
         and type(receipt["run_id"]) is str and RUN.fullmatch(receipt["run_id"])
         and receipt["class"] in ("daily","pre-upgrade"),"Wrong checkpoint receipt")
    need(datetime.fromisoformat(receipt["captured_at"]).utcoffset() is not None,"Checkpoint timezone missing")
    need("PUBLIC_RESUMED" in phases and "SUCCESSOR_RECORDED" in phases,"Incomplete activation")
    if "EXISTING_CHECKPOINT_MATCH" in phases:
        need("CONDITIONAL_CHECKPOINT_NAS_PASS" not in phases and receipt==original_receipt,
             "Wrong reused checkpoint")
        return "EXISTING"
    need("CONDITIONAL_CHECKPOINT_ATTEMPTED" in phases and "CONDITIONAL_CHECKPOINT_NAS_PASS" in phases
         and receipt["class"]=="pre-upgrade" and receipt["run_id"]!=original_receipt["run_id"],
         "Conditional checkpoint not independently published")
    need(datetime.fromisoformat(receipt["captured_at"])>=datetime.fromisoformat(original_receipt["captured_at"]),
         "Conditional checkpoint predates original")
    return "CONDITIONAL"


def review(*, a,s,lib,old,epoch,env,m,work,manifest,csv,import_native,recovery):
    """Read-only after successful activation, before a distinct import approval.

    Caller already holds sc.LOCK and has authenticated all source blobs.
    No exclusive writer hold is claimed for this observational check.
    """
    import subprocess
    from pathlib import Path
    t=m["active_target"];sc=m["service_control"];bs=m["backup_set"]
    need(work==t.RUN/ACTIVATION,"Wrong activation directory")
    m["bound_run"].private(work)
    m["bound_run"].private(work/"journal")
    def read(name):
        return json.loads(t.trusted_file(work/name))
    record=read("predecessor.json");base=read("baseline.json")
    need(record==old["configure"](epoch,env,m) and sc.record_id(record)==s["OLD_RECORD"],
         "Predecessor enrollment differs")
    names=sorted(p.name for p in (work/"journal").iterdir())
    for name in names:
        need(t.trusted_file(work/"journal"/name)==b"\n","Invalid journal marker")
    files={p.name for p in work.iterdir()}
    need(recovery["classify"](names,files)["category"]=="PUBLIC_ADMISSION_REVIEW"
         and t.trusted_file(work/"PASS")==SUCCESS_MARK,"Activation completion evidence missing")
    phases=tuple(name[4:] for name in names)
    need(phases in recovery["SEQUENCES"],"Activation journal not complete")
    saved=read("successor.json");binding=read("successor-binding.json");cutover=read("cutover-checkpoint.json")
    old_backup=a["history"](lib,m,record)
    original_receipt=bs.verify(old_backup,s["OLD_RECORD"],a["MANIFEST"])
    kind=validate_binding(s,record,base,saved,binding,cutover,phases,original_receipt)
    receipt=cutover["receipt"]
    if kind=="CONDITIONAL":
        backup=work/"sets"/receipt["run_id"]
        m["bound_run"].private(work/"sets")
        m["bound_run"].private(backup)
        need(read("new-local-receipt.json")==read("new-nas-receipt.json")==receipt,
             "Conditional local/NAS receipts differ")
    else:
        backup=old_backup
    need(bs.verify(backup,s["OLD_RECORD"],receipt["manifest"])==receipt,"Cutover backup differs")
    with gzip.open(backup/"database.sql.gz","rb") as f:
        import hashlib
        need(hashlib.sha256(a["normalized"](f.read(a["MAX_SQL"]+1))).hexdigest()==cutover["normalized_sql"],
             "Cutover SQL digest mismatch")
    new={name:t.trusted_file(work/(name+".id")).decode().strip() for name in s["APPS"]}
    need(all(hex64(cid) for cid in new.values()),"Invalid candidate ID")
    need(s["probe"](t,sc,record,base,new,"active")==saved,"Current successor differs")
    # Manifest parser only. The old-release live comparison is deliberately
    # not invoked after activation.
    ml=a["pinned"](manifest,a["REVIEW_BLOB"])
    original=sys.argv
    try:
        sys.argv=[str(manifest),str(csv)]
        rows=ml["manifest"]()
    finally:
        sys.argv=original
    need(len(rows)==111,"Wrong manifest count")
    # The native probe is pinned by the caller and invoked ONLY in check mode.
    dbip=s["container"](t,record["services"]["db"]["id"])["NetworkSettings"]["Networks"][t.NET]["IPAddress"]
    q=subprocess.run(t.D+("exec","-i","--user","1000:1000","--workdir",t.BENCH+"/sites",
        new["backend"],t.BENCH+"/env/bin/python","-B","-c",import_native["PROBE"],
        record["database"],"check",dbip),
        input=json.dumps({"rows":rows,"baseline":None},ensure_ascii=False).encode(),
        capture_output=True,timeout=120)
    need(q.returncode==0 and b"PASS: check complete" in q.stdout.splitlines(),
         "Native read-only import admission failed")
    evidence=[line for line in q.stdout.splitlines() if line.startswith(b"PRIVATE BASELINE: ")]
    need(len(evidence)==1,"Missing native admission evidence")
    baseline=json.loads(evidence[0].split(b": ",1)[1])
    need(type(baseline) is dict and set(baseline)=={"equipment","follows","schema","queues"}
         and type(baseline["equipment"]) is list and len(baseline["equipment"])==2
         and type(baseline["follows"]) is list
         and all(hex64(x) for x in baseline["equipment"]+baseline["follows"]+[baseline["schema"],baseline["queues"]]),
         "Invalid native baseline")
    need(s["probe"](t,sc,record,base,new,"active")==saved,"Successor changed during read-only review")
    # Do not expose business records or native baseline. Do not claim the
    # cutover checkpoint is current after metadata or public activity.
    return {"successor":"MATCH","cutover_checkpoint":"VERIFIED_LOCAL_AND_RECORDED_NAS_RECEIPT",
            "native_manifest_check":"PASS","existing_equipment":2,"new_equipment":111,
            "current_backup_freshness":"NOT_ESTABLISHED","import_authorized":False}


def validate_fresh_checkpoint(*, successor_id, cutover, local, nas,
                              held_since, observed_at, backup_state, live_state):
    """Pure receipt/fingerprint gate, NOT capture or a writer-hold verifier.

    Inputs must come from independently verified local and NAS readbacks and
    canonical state observations under the same continuously held writer
    barrier. No receipt or matching digest alone establishes that barrier.
    """
    def aware(value):
        need(type(value) is str,"Invalid checkpoint time")
        try:
            result=datetime.fromisoformat(value)
        except ValueError as exc:
            raise RuntimeError("Invalid checkpoint time") from exc
        need(result.utcoffset() is not None,"Checkpoint timezone missing")
        return result

    def receipt(value,classes):
        need(type(value) is dict and set(value)=={"manifest","target","run_id","class","captured_at"}
             and hex64(value["manifest"]) and hex64(value["target"])
             and type(value["run_id"]) is str and RUN.fullmatch(value["run_id"])
             and value["class"] in classes,"Invalid checkpoint receipt")
        return aware(value["captured_at"])

    previous=receipt(cutover,("daily","pre-upgrade"))
    captured=receipt(local,("pre-upgrade",))
    receipt(nas,("pre-upgrade",))
    need(hex64(successor_id) and cutover["target"]!=successor_id
         and local["target"]==successor_id and nas==local,
         "Wrong successor checkpoint or NAS receipt")
    need(local["run_id"]!=cutover["run_id"] and local["manifest"]!=cutover["manifest"],
         "Historical checkpoint reused")
    need(previous<captured and aware(held_since)<=captured<=aware(observed_at),
         "Checkpoint outside current held interval")
    keys={"normalized_sql","configuration","public_files","private_files"}
    for value in (backup_state,live_state):
        need(type(value) is dict and set(value)==keys and all(hex64(v) for v in value.values()),
             "Incomplete checkpoint fingerprints")
    need(backup_state==live_state,"Checkpoint differs from observed held state")
    return {"checkpoint_evidence":"MATCH","import_authorized":False}


def classify_import_observation(*, before, observed, final_verified, writer_hold_verified):
    """Review an interrupted import without permitting retry or rollback.

    The original baseline must have been durably saved before any attempt.
    observed is a fresh native check-mode baseline, or None if unavailable.
    final_verified means independent native verify mode completed successfully
    with the original baseline. Probe failures are not evidence of no commit.
    """
    def valid(value):
        return (type(value) is dict and set(value)=={"equipment","follows","schema","queues"}
                and type(value["equipment"]) is list and len(value["equipment"])==2
                and type(value["follows"]) is list
                and all(hex64(x) for x in value["equipment"]+value["follows"]+
                        [value["schema"],value["queues"]]))
    if writer_hold_verified is not True or not valid(before) or type(final_verified) is not bool:
        state="HOLD_UNRECONCILED"
    elif final_verified and observed is None:
        state="FINAL_BATCH_VERIFIED"
    elif not final_verified and valid(observed) and observed==before:
        state="ORIGINAL_BASELINE_MATCH"
    else:
        state="HOLD_UNRECONCILED"
    return {"category":state,"retry_authorized":False,"restore_authorized":False}


def verify_checkpoint_artifacts(*, a, bs, successor_id, cutover, local_path, nas_path,
                                site, live_sql, held_since, observed_at, assert_held):
    """Read-only artifact comparison; caller supplies trusted paths, actual
    held SQL and independent continuous writer/identity guard. No capture,
    NAS mount, service actions, or permission to import.
    """
    import hashlib
    from pathlib import Path
    def digest(obj):
        return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False,
                                         separators=(",",":")).encode()).hexdigest()
    def sql_hash(raw):
        return hashlib.sha256(a["normalized"](raw)).hexdigest()
    local_path,nas_path,site=map(Path,(local_path,nas_path,site))
    assert_held()
    local=bs.verify_pair(local_path,nas_path,successor_id)
    def backup_state(path):
        with gzip.open(path/"database.sql.gz","rb") as f:
            sql=sql_hash(f.read(a["MAX_SQL"]+1))
        return {"normalized_sql":sql,
                "configuration":digest(json.loads((path/"site-config.json").read_bytes())),
                **{kind+"_files":digest(a["archived"](path/(kind+"-files.tar")))
                   for kind in ("public","private")}}
    saved=backup_state(local_path)
    need(backup_state(nas_path)==saved,"Independent checkpoint content differs")
    assert_held()
    live={"normalized_sql":sql_hash(live_sql),
          "configuration":digest({"common":json.loads((site.parent/"common_site_config.json").read_bytes()),
                                  "site":json.loads((site/"site_config.json").read_bytes())}),
          **{kind+"_files":digest(a["attachments"](site/kind/"files"))
             for kind in ("public","private")}}
    need(bs.verify_pair(local_path,nas_path,successor_id)==local,
         "Checkpoint receipts changed during observation")
    assert_held()
    # The independently verified pair has already been compared, not merely
    # supplied as two matching dictionaries.
    return validate_fresh_checkpoint(successor_id=successor_id,cutover=cutover,
        local=local,nas=local,held_since=held_since,observed_at=observed_at,
        backup_state=saved,live_state=live)
