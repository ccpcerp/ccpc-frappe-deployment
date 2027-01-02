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
         and receipt["class"]=="pre-upgrade","Wrong checkpoint receipt")
    need(datetime.fromisoformat(receipt["captured_at"]).utcoffset() is not None,"Checkpoint timezone missing")
    need("PUBLIC_RESUMED" in phases and "SUCCESSOR_RECORDED" in phases,"Incomplete activation")
    if "EXISTING_CHECKPOINT_MATCH" in phases:
        need("CONDITIONAL_CHECKPOINT_NAS_PASS" not in phases and receipt==original_receipt,
             "Wrong reused checkpoint")
        return "EXISTING"
    need("CONDITIONAL_CHECKPOINT_ATTEMPTED" in phases and "CONDITIONAL_CHECKPOINT_NAS_PASS" in phases
         and receipt["run_id"]!=original_receipt["run_id"],"Conditional checkpoint not independently published")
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
