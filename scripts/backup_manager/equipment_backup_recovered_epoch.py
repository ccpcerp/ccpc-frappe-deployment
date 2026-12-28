"""One manually approved backup of the exact recovered production epoch.

The original enrollment, journals and backup sets remain immutable.
Only the in-process enrollment path and capture namespace are selected.
The original exact live identity checks, maintenance lock, lifecycle, native
capture, independent NAS publication and recovery inspector are reused.
No migration, import, scheduling, pruning or automatic recovery.
"""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

REVIEW_BLOB="f75f9ac9724236afaba12b872ca342d0daed287f"
OLD_RECORD="e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"
CURRENT_RECORD="4e5ca17e4bf1860a5da12435526a683ba24318e04af83f6d07af46ff3d593472"
BINDING="ab991095d4c68732793705ee67cf1c218f8c0597588d8a9e17284fffa86bee18"
RUN="dec28028e9c44743b33d44aef21a1180"
APPROVAL="Owner-approved equipment backup 2026-12-28; exact recovered epoch binding"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def load_review(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=65536,"Invalid review source")
        raw=f.read(65537)
    need(hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==REVIEW_BLOB,
         "Review source mismatch")
    env={"__name__":"recovered_epoch_review","__file__":str(path)}
    exec(compile(raw,str(path),"exec"),env)
    return env

def root_path(m):
    return m["active_target"].RUN/("equipment-backup-epoch-"+RUN)

def verify_pins(review,m,old,current,binding):
    sc=m["service_control"];local=m["capture_local"]
    need(sc.record_id(old)==OLD_RECORD and sc.record_id(current)==CURRENT_RECORD,
         "Exact recovered record pin mismatch")
    need(binding=={"schema":1,"scope":"equipment-pre-release-recovered-data-epoch",
                   "historical_record":OLD_RECORD,"current_record":CURRENT_RECORD,
                   "boot_id":review["boot_id"](),"maintenance_run":RUN},
         "Recovered boot or binding changed")
    need(hashlib.sha256(local.encode(binding)).hexdigest()==BINDING,
         "Exact reviewed binding digest mismatch")

def configure(review,env,m):
    """Select the new durable record only in this process; never overwrite old."""
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    root=root_path(m)
    need(sc.RECORD==t.RUN/"active-target.json" and sc.LOCK==t.RUN/"maintenance.lock"
         and fc.RUNS==t.RUN/"managed-backup-runs" and fc.SETS==t.RUN/"managed-backup-sets"
         and fc.EXPECTED_RECORD==OLD_RECORD,"Unexpected original namespace")
    old=env["exact_record"](m)
    for p in (root,root/"runs",root/"sets",root/"runs"/RUN):
        m["bound_run"].private(p)
    current=json.loads(t.trusted_file(root/"active-target.json"))
    binding=json.loads(t.trusted_file(root/"epoch-binding.json"))
    verify_pins(review,m,old,current,binding)
    review["verify_transition"](old,current)
    sc.RECORD=root/"active-target.json"
    fc.RUNS=root/"runs"
    fc.SETS=root/"sets"
    fc.EXPECTED_RECORD=CURRENT_RECORD
    need(sc.load_record()==current,"New durable enrollment not exact")
    return current

def issue(review,env,m):
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    mg=m["manual_gates"];local=m["capture_local"];wa=m["websocket_authorization"]
    with sc.exclusive_lock(sc.LOCK):
        old,current,binding,digest=review["review"](env,m)
        verify_pins(review,m,old,current,binding)
        need(digest==BINDING,"Review digest changed")
        fc.capacity(t.RUN,fc.allowance(current))
        mg.admission_ping(current,env["HOST"],mg.caddy_guard)
        mg.quiet_snapshot(current)
        need(t.probe()==current and env["exact_record"](m)==old
             and review["boot_id"]()==binding["boot_id"],"Identity changed before issue")
        verify_pins(review,m,old,current,binding)
        root=root_path(m)
        m["bound_run"].private(t.RUN)
        root.mkdir(mode=0o700)
        local.syncdir(t.RUN)
        for p in (root/"runs",root/"sets",root/"runs"/RUN):
            p.mkdir(mode=0o700)
            local.syncdir(p.parent)
        local.write(root/"active-target.json",local.encode(current))
        local.write(root/"epoch-binding.json",local.encode(binding))
        local.syncdir(root)
        start=datetime.now(timezone.utc)
        end=start+timedelta(minutes=env["WINDOW"])
        directory=root/"runs"/RUN
        receipt=local.encode({"schema":1,"scope":wa.SCOPE,"run_id":RUN,
            "record_id":CURRENT_RECORD,"container_id":current["services"]["websocket"]["id"],
            "approved_at":start.isoformat(),"expires_at":end.isoformat(),
            "owner_approval_ref":APPROVAL})
        digest=hashlib.sha256(receipt).hexdigest()
        local.write(directory/wa.RECEIPT,receipt)
        local.syncdir(directory)
        auth=wa.WebsocketAuthorization(directory,RUN,CURRENT_RECORD,
                           current["services"]["websocket"]["id"],digest)
        auth.require(CURRENT_RECORD,auth.cid)
        need(configure(review,env,m)==current,"Epoch namespace binding changed")
        print("PASS: Separate exact recovered enrollment issued; historical enrollment preserved",flush=True)
        print("ISSUED RECEIPT SHA256:",digest,flush=True)
        print("MAINTENANCE RUN:",RUN,flush=True)
        return current,auth,end

def execute(review,env,m):
    m["nas_mount"].NasMount.preflight()
    env["confirm"]("APPROVE EQUIPMENT BACKUP "+RUN+"; ONE WEBSOCKET KILL; NAS COPY; NO USERS OR OTHER WRITERS; NAMED LOGIN VERIFIED")
    with env["trust"]():
        current,auth,end=issue(review,env,m)
        fc=m["first_capture"]
        result=fc.execute_first(current,auth,env["HOST"],m["manual_gates"].SCOPE,APPROVAL,end)
        print("PASS: Fresh equipment backup, HTTPS resumed and independent NAS readback",flush=True)
        print("RECEIPT:",json.dumps(result,sort_keys=True),flush=True)
        print("REQUIRED: Verify named-user login through normal browser; independent restore pending",flush=True)

def inspect(review,env,m,digest):
    env["validate_run"](RUN)
    need(isinstance(digest,str) and len(digest)==64
         and all(c in "0123456789abcdef" for c in digest),"Exact issued receipt digest required")
    sc=m["service_control"]
    with sc.exclusive_lock(sc.LOCK):
        current=configure(review,env,m)
        auth=m["websocket_authorization"].WebsocketAuthorization(
            root_path(m)/"runs"/RUN,RUN,CURRENT_RECORD,
            current["services"]["websocket"]["id"],digest)
        result=m["bound_run"].inspect_recovery_locked(current,auth)
        print("RECOVERY PLAN:",json.dumps(result,sort_keys=True),flush=True)
        print("HOLD: Inspection only; separate exact recovery approval required",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("check","execute","inspect"))
    p.add_argument("review")
    p.add_argument("launcher")
    p.add_argument("--receipt-sha256")
    a=p.parse_args()
    need((a.mode=="inspect")==bool(a.receipt_sha256),"Unexpected receipt argument")
    review=load_review(a.review)
    env,m=review["load_launcher"](a.launcher)
    if a.mode=="check":
        with env["trust"]():
            print("PASS: Exact source chain and scoped TLS trust; no live operation",flush=True)
    elif a.mode=="execute":
        execute(review,env,m)
    else:
        inspect(review,env,m,a.receipt_sha256)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        print("HOLD: Preserve all receipts and partial state; no blind retry",flush=True)
        raise SystemExit(1)
