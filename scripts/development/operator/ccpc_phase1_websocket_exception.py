#!/usr/bin/env python3
"""Incident-only owner-approved original websocket SIGKILL exception.
Backend remains TERM-only. No power, Docker daemon, data service or proxy changes.
Preserve all earlier attempts. No retries, backup, import or migration.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import time

RUN=Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
SIGNAL_BLOB="f2acf11f4f08b46db98cf5b9bcae8d6b9abecff9"
APPROVAL="FORCE-ORIGINAL-WEBSOCKET-ONLY-TERM-BACKEND"
WS="/ccpc_prod_erpnext-websocket-1"
BE="/ccpc_prod_erpnext-backend-1"

def require(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def load():
    path=Path(__file__).resolve().with_name("ccpc_phase1_signal_hold.py")
    b=path.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==SIGNAL_BLOB,"Signal helper identity mismatch")
    s={"__name__":"verified_signal","__file__":str(path)}
    exec(compile(b,str(path),"exec"),s)
    r,h,p,c=s["load"]()
    _,cl,_=p["load"]()
    require(s["RUN"]==r["RUN"]==h["RUN"]==p["RUN"]==c["RUN"]==cl["RUN"]==RUN,"Wrong private run")
    return s,r,h,p,c,cl

def stopped(obj,name,codes):
    state=obj["State"]
    return (obj["Name"]==name and not state["Running"] and state["Pid"]==0
            and not state["OOMKilled"] and state["ExitCode"] in codes)

def websocket_identity(c,cid):
    obj=c["inspect"](cid)
    require(obj["Id"]==cid and obj["Name"]==WS and obj["State"]["Running"]
            and obj["State"]["Pid"]==1383884 and not obj["State"]["OOMKilled"],
            "Original websocket identity changed")
    status=dict(line.split(":",1) for line in Path("/proc/1383884/status").read_text().splitlines() if ":" in line)
    require(status["NSpid"].split()[-1]=="1","Original websocket is not namespace PID1")
    # Neither caught nor ignored signal masks are relevant to SIGKILL.
    return obj

def backend_handler(s,c,cid):
    try:
        return s["observed"](c,cid,"backend",1383764,signal.SIGTERM)
    except RuntimeError as exc:
        raise RuntimeError("Backend graceful TERM guard: "+str(exc)) from exc

def force_ws(c,cid):
    obj=c["inspect"](cid)
    require(obj["Id"]==cid and obj["Name"]==WS and obj["State"]["Running"]
            and obj["State"]["Pid"]==1383884 and not obj["State"]["OOMKilled"],"Exact websocket target changed")
    c["docker"]("kill","--signal=SIGKILL",cid)
    end=time.monotonic()+30
    while True:
        obj=c["inspect"](cid)
        if not obj["State"]["Running"]:
            require(obj["Id"]==cid and stopped(obj,WS,(137,)),"Unexpected websocket termination result")
            return obj["State"]["FinishedAt"]
        require(time.monotonic()<end,"Websocket did not stop; HOLD")
        time.sleep(1)

def empty_candidate(cl,c):
    cid=cl["candidate"](c)
    require(cl["query"](cid,"SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")=="OFF\n0","Candidate database not empty or event scheduler changed")

def resume(s,r,h,p,c,cl):
    lock=os.open(RUN/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not (RUN/"maintenance-websocket-force-attempt.json").exists(),"Prior exception attempt; HOLD")
        apps=r["guard"](h,p,c,1)
        require(json.loads((RUN/"maintenance-resume-attempt.json").read_text())==
                {"frontend":apps[0],"exit":137,"oom":False,"finished":r["FRONTEND_FINISHED"],
                 "remaining":apps[1:],"policy":"TERM only","owner_approval":r["APPROVAL"]},"Prior TERM attempt mismatch")
        require(json.loads((RUN/"maintenance-signal-attempt.json").read_text())==
                {"previous":"maintenance-resume-attempt.json","apps":apps[1:],
                 "signals":["SIGINT","SIGTERM"],"approval":s["APPROVAL"]},"Prior INT attempt mismatch")
        empty_candidate(cl,c)
        # SIGKILL is not catchable: do not require the websocket's old
        # SIGINT handler to persist after the failed graceful attempt.
        websocket_identity(c,apps[1])
        backend_handler(s,c,apps[2])
        r["receipt"](RUN/"maintenance-websocket-force-attempt.json",
                     {"websocket":apps[1],"backend":apps[2],"signals":["SIGKILL","SIGTERM"],
                      "previous":"maintenance-signal-attempt.json","approval":APPROVAL})
        require(r["guard"](h,p,c,1)==apps,"Inventory changed")
        websocket_identity(c,apps[1])
        backend_handler(s,c,apps[2])
        finished=force_ws(c,apps[1])
        r["receipt"](RUN/"maintenance-websocket-force-result.json",
                     {"id":apps[1],"exit":137,"oom":False,"finished":finished})
        print("PASS: Approved original websocket-only forced exit 137 recorded",flush=True)
        # Override only this incident's exact recorded websocket result in this
        # process. Existing generic guards and all earlier files stay unchanged.
        def incident_exit(obj):
            return ((obj["Id"]==apps[1] and stopped(obj,WS,(137,))
                     and obj["State"]["FinishedAt"]==finished)
                    or (obj["Id"]==apps[2] and stopped(obj,BE,(0,143))))
        r["graceful"]=incident_exit
        require(r["guard"](h,p,c,2)==apps,"Inventory changed after websocket stop")
        empty_candidate(cl,c)
        backend_handler(s,c,apps[2])
        code=r["term_only"](c,apps[2])
        print("PASS: Original backend TERM exit "+str(code),flush=True)
        require(r["guard"](h,p,c,3)==apps,"Inventory changed after backend stop")
        empty_candidate(cl,c)
        c["check_quiet"]()
        r["receipt"](RUN/"maintenance-held.pass",
                     {"result":"quiet hold after owner-approved websocket exception",
                      "frontend_exit":137,"frontend_cause":"unconfirmed",
                      "websocket_exit":137,"websocket_exception":"maintenance-websocket-force-result.json",
                      "backend_exit":code})
        print("PASS: Original quiet hold verified; data and recovery services preserved")
        print("HOLD: No backup or migration executed")
    finally:
        os.close(lock)

def self_test():
    sent=[]
    running={"Id":"ws","Name":WS,"State":{"Running":True,"Pid":1383884,"OOMKilled":False,"ExitCode":0}}
    dead={"Id":"ws","Name":WS,"State":{"Running":False,"Pid":0,"OOMKilled":False,"ExitCode":137,"FinishedAt":"test"}}
    states=iter((running,dead))
    c={"inspect":lambda _:next(states),"docker":lambda *a:sent.append(a)}
    require(force_ws(c,"ws")=="test" and sent==[("kill","--signal=SIGKILL","ws")],"Wrong forced-stop plan")
    for name,pid in ((BE,1383884),(WS,1),("/database",1383884)):
        bad=dict(running,Name=name,State=dict(running["State"],Pid=pid))
        c={"inspect":lambda _:bad,"docker":lambda *a:sent.append(a)}
        try:
            force_ws(c,"ws")
        except RuntimeError:
            pass
        else:
            raise RuntimeError("Wrong target accepted")
    require(len(sent)==1 and not stopped(dict(dead,Name=BE),BE,(0,143)),"Unexpected escalation accepted")
    require(not stopped(dict(dead,State=dict(dead["State"],OOMKilled=True)),WS,(137,)),"OOM exit accepted")
    # Verify explicit backend failure is surfaced separately. A SIGKILL
    # target does not pass through this graceful-handler check.
    def missing(*args):
        raise RuntimeError("Expected unblocked PID1 handler absent")
    try:
        backend_handler({"observed":missing},{},"be")
    except RuntimeError as exc:
        require(str(exc)=="Backend graceful TERM guard: Expected unblocked PID1 handler absent","Wrong guard message")
    else:
        raise RuntimeError("Missing backend handler accepted")
    print("PASS: Pinned chain, websocket-only SIGKILL without graceful-handler dependency, backend TERM guard and wrong-target rejection (synthetic)")

if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("self-test","resume"))
    parser.add_argument("--approval")
    args=parser.parse_args()
    try:
        helpers=load()
        if args.mode=="self-test": self_test()
        else:
            require(args.approval==APPROVAL,"Explicit websocket-only exception approval required")
            resume(*helpers)
    except Exception as exc:
        if args.mode=="self-test": raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state; no retry or escalation")
        raise SystemExit(1)
