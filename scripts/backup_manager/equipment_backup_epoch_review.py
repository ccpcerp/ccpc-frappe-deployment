"""Review a recovered data epoch without changing historical enrollment.

No maintenance, NAS mount, receipt creation, or service operations.
The old approved backup launcher is loaded only as a pinned library.
"""
import copy
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import sys

PIN="b088ce599f3291879292b3d5b1e7bf042681bbda"
DATA=("db","redis-cache","redis-queue")
RUN="dec28028e9c44743b33d44aef21a1180"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def timestamp(value):
    need(isinstance(value,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z",value),
         "Invalid Docker start timestamp")
    return datetime.fromisoformat(value.replace("Z","+00:00"))

def verify_transition(old,fresh):
    normalized=copy.deepcopy(fresh)
    now=datetime.now(timezone.utc)
    print("PRODUCTION UTC CLOCK:",now.isoformat(),flush=True)
    for name in DATA:
        before=old["services"][name]["started_at"]
        after=fresh["services"][name]["started_at"]
        print("DATA START UTC:",name,"historical="+before,"current="+after,flush=True)
        need(timestamp(before)<timestamp(after)<=now,"Unexpected data startup chronology: "+name)
        # Calendar dates are evidence for owner review, not an assumed date pin.
        # Never use this normalization as a live identity check.
        normalized["services"][name]["started_at"]=before
    need(normalized==old,"Non-epoch identity change")
    return True

def boot_id():
    value=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    need(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",value),
         "Invalid kernel boot identity")
    return value

def load_launcher(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=65536,"Invalid launcher")
        raw=f.read(65537)
    need(hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==PIN,
         "Launcher source mismatch")
    env={"__name__":"epoch_review_library","__file__":str(path)}
    exec(compile(raw,str(path),"exec"),env)
    env["host_guard"]()
    return env,env["load"]()

def review(env,m):
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    old=env["exact_record"](m)
    start=boot_id()
    fresh=t.probe()
    verify_transition(old,fresh)
    need(env["NEW_RUN"]==RUN,"Wrong reviewed run")
    env["history"](m,RUN)
    root=t.RUN/("equipment-backup-epoch-"+RUN)
    need(not os.path.lexists(root),"New epoch attempt already exists")
    for name in t.APPS:
        m["verified_lifecycle"].snapshot(fresh["services"][name]["id"],name,fresh)
    need(t.probe()==fresh and env["exact_record"](m)==old and boot_id()==start,
         "Identity changed during review")
    # Bind the historical record, new record, exact boot, and one planned run.
    binding={"schema":1,"scope":"equipment-pre-release-recovered-data-epoch",
             "historical_record":sc.record_id(old),"current_record":sc.record_id(fresh),
             "boot_id":start,"maintenance_run":RUN}
    digest=hashlib.sha256(m["capture_local"].encode(binding)).hexdigest()
    return old,fresh,binding,digest

def main():
    need(len(sys.argv)==2,"Supply exact reviewed launcher path")
    env,m=load_launcher(sys.argv[1])
    sc=m["service_control"]
    with sc.exclusive_lock(sc.LOCK):
        old,fresh,binding,digest=review(env,m)
        print("RECOVERED EPOCH AND ALL OTHER ENROLLED FIELDS: PASS",flush=True)
        print("ALL THREE APPLICATION RUNTIME PROFILES: PASS",flush=True)
        print("HISTORICAL BACKUP AND NEW RUN ABSENCE: PASS",flush=True)
        print("CURRENT RECORD SHA256:",binding["current_record"],flush=True)
        print("RECOVERY EPOCH BINDING SHA256:",digest,flush=True)
        print("HOLD: Review reported chronology and exact digests before any new epoch authorization; no enrollment, maintenance, backup or NAS operation",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        raise SystemExit(1)
