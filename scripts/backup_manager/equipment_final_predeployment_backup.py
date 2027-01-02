#!/usr/bin/env python3
"""One owner-approved fresh coordinated backup on the already enrolled epoch.
No image activation, import, scheduling, pruning, or re-enrollment.
"""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

RECOVERED_BLOB="c55c4c505be1b846c948c54d3abed1fd3b091569"
PRIOR="dec28028e9c44743b33d44aef21a1180"
PRIOR_SET="4a049a62e9424365bd3103e6f43c3ff7"
PRIOR_MANIFEST="eda1129592bb50e26265f7a54cd69040f81253d78f1690c5cb902a5458ef16f6"
PRIOR_AUTH="8e448076b0cbceedc0bab25e6bc9862ea924ffa55941f6b0fcdd040ea5608b53"
RECORD="4e5ca17e4bf1860a5da12435526a683ba24318e04af83f6d07af46ff3d593472"
RUN="4df1b2a30cd74e9c95be7f88d6c1a290"
APPROVAL="Owner-approved fresh equipment pre-deployment backup 2026-12-29; backup maintenance only"
TAG="ccpcerp:equipment-e7882b2-candidate"
IMAGE="sha256:8289c303dfab2363ae0a7fe3e9b47601a0c8ead4d9ce849a5088326194b48def"
CONFIG="sha256:0ca5ecc1d1c5f9aabe7f4d9985d5f8224440d06ae181a9967e61fa9d620663e9"
SOURCE="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
ARCHIVE="sha256:aaba6ee4dfb505df2b0064af74a26f71eb2b05c7749e90fccbaea298cc6422dd"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def load(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=65536,"Invalid recovered source")
        data=f.read(65537)
    need(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==RECOVERED_BLOB,
         "Recovered backup source mismatch")
    lib={"__name__":"recovered_backup_library","__file__":str(path)}
    exec(compile(data,str(path),"exec"),lib)
    return lib

def stage(m):
    t=m["active_target"]
    p=t.RUN/"equipment-image-stage-e7882b2-resume"
    m["bound_run"].private(p)
    receipt=json.loads(t.trusted_file(p/"PASS"))
    need(set(receipt)=={"archive","source","image","config","tag","layers"}
         and all(receipt[k]==v for k,v in {"archive":ARCHIVE,"source":SOURCE,"image":IMAGE,
                   "config":CONFIG,"tag":TAG}.items()),"Wrong staged image receipt")
    o=json.loads(t.docker("image","inspect",TAG))[0]
    need(o["Id"]==IMAGE and o["Os"]=="linux" and o["Architecture"]=="amd64"
         and o["RootFS"]["Layers"]==receipt["layers"] and len(receipt["layers"])==16
         and o["Config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Staged image changed")

def prior(m,record):
    fc=m["first_capture"];t=m["active_target"];sc=m["service_control"]
    need(sc.record_id(record)==RECORD==fc.EXPECTED_RECORD,"Wrong recovered target")
    need({p.name for p in fc.RUNS.iterdir()}=={PRIOR}
         and {p.name for p in fc.SETS.iterdir()}=={PRIOR_SET},"Unexpected recovered backup history; preserve")
    fc.prior_runs(fc.RUNS/RUN)
    auth=m["websocket_authorization"].WebsocketAuthorization(
        fc.RUNS/PRIOR,PRIOR,RECORD,record["services"]["websocket"]["id"],PRIOR_AUTH)
    auth.verify_historical(RECORD,auth.cid)
    a=json.loads(t.trusted_file(fc.RUNS/PRIOR/"local-receipt.json"))
    z=json.loads(t.trusted_file(fc.RUNS/PRIOR/"nas-receipt.json"))
    need(a==z and a["run_id"]==PRIOR_SET and a["manifest"]==PRIOR_MANIFEST and a["target"]==RECORD
         and m["backup_set"].verify(fc.SETS/PRIOR_SET,RECORD,PRIOR_MANIFEST)==a,
         "Previous backup receipt changed")
    need(not os.path.lexists(fc.RUNS/RUN),"New run already exists; preserve")
    stage(m)

def active(m,record):
    need(m["service_control"].load_record()==record and m["active_target"].probe()==record,
         "Active recovered identity changed")
    for n in m["active_target"].APPS:
        m["verified_lifecycle"].snapshot(record["services"][n]["id"],n,record)

def issue(env,m,record):
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    mg=m["manual_gates"];local=m["capture_local"];wa=m["websocket_authorization"]
    with sc.exclusive_lock(sc.LOCK):
        active(m,record)
        prior(m,record)
        fc.capacity(t.RUN,fc.allowance(record))
        mg.admission_ping(record,env["HOST"],mg.caddy_guard)
        mg.quiet_snapshot(record)
        active(m,record)
        prior(m,record)
        directory=fc.RUNS/RUN
        directory.mkdir(mode=0o700)
        local.syncdir(fc.RUNS)
        start=datetime.now(timezone.utc)
        end=start+timedelta(minutes=env["WINDOW"])
        data=local.encode({"schema":1,"scope":wa.SCOPE,"run_id":RUN,"record_id":RECORD,
                           "container_id":record["services"]["websocket"]["id"],
                           "approved_at":start.isoformat(),"expires_at":end.isoformat(),
                           "owner_approval_ref":APPROVAL})
        local.write(directory/wa.RECEIPT,data)
        local.syncdir(directory)
        digest=hashlib.sha256(data).hexdigest()
        auth=wa.WebsocketAuthorization(directory,RUN,RECORD,record["services"]["websocket"]["id"],digest)
        auth.require(RECORD,auth.cid)
        print("ISSUED RECEIPT SHA256:",digest,flush=True)
        print("MAINTENANCE RUN:",RUN,flush=True)
        return auth,end

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("check","execute","inspect"))
    p.add_argument("recovered")
    p.add_argument("review")
    p.add_argument("launcher")
    p.add_argument("--receipt-sha256")
    a=p.parse_args()
    need((a.mode=="inspect")==bool(a.receipt_sha256),"Wrong receipt argument")
    lib=load(a.recovered)
    review=lib["load_review"](a.review)
    env,m=review["load_launcher"](a.launcher)
    sc=m["service_control"]
    with sc.exclusive_lock(sc.LOCK):
        record=lib["configure"](review,env,m)
        need(sc.record_id(record)==RECORD,"Wrong enrolled record")
        if a.mode=="inspect":
            auth=m["websocket_authorization"].WebsocketAuthorization(
                m["first_capture"].RUNS/RUN,RUN,RECORD,record["services"]["websocket"]["id"],a.receipt_sha256)
            plan=m["bound_run"].inspect_recovery_locked(record,auth)
            print("RECOVERY PLAN:",json.dumps(plan,sort_keys=True),flush=True)
            print("HOLD: Inspection only; separate recovery approval required",flush=True)
            return
        active(m,record)
        prior(m,record)
    with env["trust"]():
        if a.mode=="check":
            print("PASS: Exact recovered enrollment, previous backup and staged candidate verified",flush=True)
            print("HOLD: Check only; no maintenance, capture or NAS operation",flush=True)
            return
        m["nas_mount"].NasMount.preflight()
        env["confirm"]("APPROVE EQUIPMENT BACKUP "+RUN+"; ONE WEBSOCKET KILL; NAS COPY; NO USERS OR OTHER WRITERS; NAMED LOGIN VERIFIED")
        auth,end=issue(env,m,record)
        result=m["first_capture"].execute_first(record,auth,env["HOST"],m["manual_gates"].SCOPE,APPROVAL,end)
        stage(m)
        print("PASS: Fresh coordinated backup, original application resumed and independent NAS readback",flush=True)
        print("RECEIPT:",json.dumps(result,sort_keys=True),flush=True)
        print("REQUIRED: Verify named-user browser login; no activation or import",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve receipts and partial state; no blind retry",flush=True)
        sys.exit(1)
