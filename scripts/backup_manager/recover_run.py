"""Reviewed same-target recovery execution library; no CLI or approval issuer.

Only a fresh, separately owner-approved exact recovery scope may call this.
Never stop an app, repeat capture, publish NAS, or start the original target.
"""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import subprocess
import active_target as target
import service_control as sc
from bound_run import inspect_recovery_locked
from hold_resume import APPS, Journal, exclusive_lock, start_plan
from manual_gates import ManualGates, SCOPE
from verified_lifecycle import VerifiedLifecycle, snapshot

RECOVERY_SCOPE="RESUME-EXACT-FAILED-RUN-NO-CAPTURE"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def ready_listener(cid,name,record):
    snapshot(cid,name,record)
    code="import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()"
    p=subprocess.run(target.D+("exec",cid,target.BENCH+"/env/bin/python","-c",code,str(sc.PORTS[name])),
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
    need(p.returncode==0,"Running service not ready: "+name)

def recover(record,authorization,host,expected_start,scope,approval_ref,deadline):
    """Fresh owner approval must explicitly name run and expected ordered starts.

    Only a reviewed confirmed-stopped state is executable. Ambiguous pending
    start/stop/ingress requires additional diagnosis, not this helper.
    """
    need(scope==RECOVERY_SCOPE and isinstance(approval_ref,str) and approval_ref.strip(),
         "Separate recovery approval required")
    need(deadline.tzinfo is not None and deadline.utcoffset() is not None
         and datetime.now(timezone.utc)<deadline,"Recovery window expired")
    with exclusive_lock(sc.LOCK):
        plan=inspect_recovery_locked(record,authorization)
        need(plan["action"]=="REVIEW_SAME_ID_RESUME"
             and tuple(expected_start)==plan["start"],"Recovery state not approved")
        directory=authorization.directory/"recovery-attempt"
        need(not os.path.lexists(directory),"Recovery already attempted; preserve evidence")
        gates=ManualGates(record,authorization,host,SCOPE,approval_ref,deadline)
        ctrl=VerifiedLifecycle(record,gates)
        ctrl.stopped=tuple(n for n in reversed(APPS) if n in plan["start"])
        ctrl.assert_held(ctrl.ids,ctrl.stopped)
        for n in APPS:
            if n not in ctrl.stopped:
                ready_listener(ctrl.ids[n],n,record)
        ctrl.assert_held(ctrl.ids,ctrl.stopped)
        journal=Journal(directory)
        journal.mark("RECOVERY_PREFLIGHT_PASS")
        try:
            for n in plan["start"]:
                journal.mark("START_"+n.upper()+"_ATTEMPTED")
                ctrl.start_app(start_plan(ctrl.ids,n),ctrl.ids[n])
                ctrl.assert_held(ctrl.ids,ctrl.stopped)
                journal.mark("START_"+n.upper()+"_PASS")
            ctrl.assert_ready(ctrl.ids)
            journal.mark("CANDIDATE_READY")
            journal.mark("REOPEN_ATTEMPTED")
            ctrl.open_ingress()
            ctrl.assert_public(ctrl.ids)
            journal.mark("PUBLIC_RESUMED")
        except BaseException:
            try:
                ctrl.hold_on_failure()
                journal.mark("FAILURE_INGRESS_HELD")
            except BaseException:
                journal.mark("FAILURE_INGRESS_UNVERIFIED")
            raise
        return "HTTPS_RESUMED_NAMED_LOGIN_PENDING"
