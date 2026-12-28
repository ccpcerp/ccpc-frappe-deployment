"""Read-only identity comparison after controlled power recovery; no enrollment."""
import copy
import hashlib
import os
from pathlib import Path
import stat
import sys
from datetime import datetime

PIN="b088ce599f3291879292b3d5b1e7bf042681bbda"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def main():
    need(len(sys.argv)==2,"Supply exact reviewed launcher path")
    with os.fdopen(os.open(sys.argv[1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=65536,"Invalid launcher")
        raw=f.read(65537)
    need(hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==PIN,"Launcher source mismatch")
    env={"__name__":"identity_diagnostic_library","__file__":sys.argv[1]}
    exec(compile(raw,sys.argv[1],"exec"),env)
    env["host_guard"]()
    m=env["load"]()
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    with sc.exclusive_lock(sc.LOCK):
        old=env["exact_record"](m)
        fresh=t.probe()
        need(t.probe()==fresh and env["exact_record"](m)==old,"Identity unstable")
        print("ACTIVE READ-ONLY PROBE AND ENROLLED RECORD: PASS",flush=True)
        print("NEW BACKUP RUN EXISTS:",os.path.lexists(fc.RUNS/env["NEW_RUN"]),flush=True)
        normalized=copy.deepcopy(fresh)
        changed=[]
        for name in t.DATA:
            before=old["services"][name]["started_at"]
            after=fresh["services"][name]["started_at"]
            if before!=after:
                changed.append(name)
                print("DATA START TIMESTAMP CHANGED:",name,flush=True)
                # Docker RFC3339 nanoseconds are accepted by fromisoformat.
                need(datetime.fromisoformat(after.replace("Z","+00:00"))>
                     datetime.fromisoformat(before.replace("Z","+00:00")),"Unexpected startup chronology")
            normalized["services"][name]["started_at"]=before
        for k in sorted(set(old)|set(fresh)):
            if k!="services" and old.get(k)!=fresh.get(k):
                print("OTHER TOP LEVEL DIFFERENCE:",k,flush=True)
        for name in sorted(set(old["services"])|set(fresh["services"])):
            a=old["services"].get(name,{})
            b=normalized["services"].get(name,{})
            for k in sorted(set(a)|set(b)):
                if a.get(k)!=b.get(k):
                    print("OTHER SERVICE DIFFERENCE:",name,k,flush=True)
        print("ONLY DATA START TIMESTAMPS CHANGED:", "YES" if changed and normalized==old else "NO",flush=True)
        print("ALL OTHER ENROLLED FIELDS MATCH:", "YES" if normalized==old else "NO",flush=True)
        print("HOLD: Read-only comparison; no re-enrollment, backup, NAS mount or service action",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        raise SystemExit(1)
