#!/usr/bin/env python3
"""One-shot continuation of the recorded frontend 137 and websocket TERM timeout.
SIGINT for observed websocket PID1; SIGTERM for observed gunicorn PID1.
Never force-kill, restart, modify data or reopen ingress.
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
RESUME_BLOB="1bba601d0a15f8e2ba656b2b21af5b1b2d6be010"
APPROVAL="RESUME-OBSERVED-SIGNAL-HANDLERS-ONLY"
PLAN=(("websocket",1383884,signal.SIGINT),("backend",1383764,signal.SIGTERM))

def require(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def load():
    p=Path(__file__).resolve().with_name("ccpc_phase1_resume_hold.py")
    b=p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==RESUME_BLOB,"Incident helper identity mismatch")
    r={"__name__":"verified_resume","__file__":str(p)}
    exec(compile(b,str(p),"exec"),r)
    h=r["load"]("ccpc_phase1_hold_ingress.py",r["HOLD_BLOB"])
    p=r["load"]("ccpc_phase1_proxy.py",r["PROXY_BLOB"])
    c=h["load"]()
    p["load"]()
    require(r["RUN"]==h["RUN"]==p["RUN"]==c["RUN"]==RUN,"Wrong helper run")
    # Extend only the observed websocket's accepted exit status for SIGINT.
    r["graceful"]=accepted
    return r,h,p,c

def accepted(obj):
    s=obj["State"]
    name=obj["Name"]
    codes={"/ccpc_prod_erpnext-websocket-1":(0,130),"/ccpc_prod_erpnext-backend-1":(0,143)}
    return (name in codes and not s["Running"] and s["Pid"]==0 and not s["OOMKilled"]
            and s["ExitCode"] in codes[name])

def handler(status,sig):
    bit=1<<(sig.value-1)
    return (bool(int(status["SigCgt"],16)&bit) and not int(status["SigIgn"],16)&bit
            and not int(status["SigBlk"],16)&bit)

def observed(c,cid,name,pid,sig):
    obj=c["inspect"](cid)
    s=obj["State"]
    require(obj["Id"]==cid and obj["Name"]=="/ccpc_prod_erpnext-"+name+"-1"
            and s["Running"] and s["Pid"]==pid and not s["OOMKilled"],"Observed application PID changed")
    status=dict(line.split(":",1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
    require(status["NSpid"].split()[-1]=="1" and handler(status,sig),"Expected unblocked PID1 handler absent")
    if name=="websocket":
        require(not handler(status,signal.SIGTERM),"Websocket TERM disposition changed")
    return obj

def stop_with(c,cid,sig):
    # Explicit single signal; Docker does not escalate this command.
    c["docker"]("kill","--signal="+sig.name,cid)
    deadline=time.monotonic()+90
    while True:
        obj=c["inspect"](cid)
        if not obj["State"]["Running"]:
            require(accepted(obj),"Unexpected exit; HOLD")
            return obj["State"]["ExitCode"]
        require(time.monotonic()<deadline,"Handler did not exit; HOLD without escalation")
        time.sleep(2)

def resume(r,h,p,c):
    lock=os.open(RUN/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not (RUN/"maintenance-signal-attempt.json").exists(),"Prior signal attempt; HOLD")
        apps=r["guard"](h,p,c,1)
        old=json.loads((RUN/"maintenance-resume-attempt.json").read_text())
        require(old=={"frontend":apps[0],"exit":137,"oom":False,"finished":r["FRONTEND_FINISHED"],
                      "remaining":apps[1:],"policy":"TERM only","owner_approval":r["APPROVAL"]},
                "Prior TERM attempt identity mismatch")
        for i,(name,pid,sig) in enumerate(PLAN,1):
            observed(c,apps[i],name,pid,sig)
        r["receipt"](RUN/"maintenance-signal-attempt.json",
                     {"previous":"maintenance-resume-attempt.json","apps":apps[1:],
                      "signals":[s.name for _,_,s in PLAN],"approval":APPROVAL})
        for i,(name,pid,sig) in enumerate(PLAN,1):
            require(r["guard"](h,p,c,i)==apps,"App identities changed")
            observed(c,apps[i],name,pid,sig)
            code=stop_with(c,apps[i],sig)
            print(f"PASS: Original {name} {sig.name} exit {code}",flush=True)
        r["guard"](h,p,c,3)
        c["check_quiet"]()
        r["receipt"](RUN/"maintenance-held.pass",
                     {"result":"quiet hold after signal-specific continuation","frontend_exit":137,
                      "frontend_cause":"unconfirmed","websocket_prior_term_timeout":True,
                      "incident":"maintenance-signal-attempt.json"})
        print("PASS: Original quiet hold verified; data and recovery services preserved")
        print("HOLD: No backup or migration executed")
    finally:
        os.close(lock)

def self_test():
    require(handler({"SigCgt":"2","SigIgn":"0","SigBlk":"0"},signal.SIGINT),"INT handler rejected")
    require(not handler({"SigCgt":"2","SigIgn":"0","SigBlk":"2"},signal.SIGINT),"Blocked signal accepted")
    require(not handler({"SigCgt":"0","SigIgn":"0","SigBlk":"0"},signal.SIGTERM),"Missing handler accepted")
    s={"Running":False,"Pid":0,"OOMKilled":False,"ExitCode":130}
    ws={"Name":"/ccpc_prod_erpnext-websocket-1","State":s}
    be={"Name":"/ccpc_prod_erpnext-backend-1","State":s}
    require(accepted(ws) and not accepted(be),"Exit scope wrong")
    require(not accepted(dict(ws,State=dict(s,ExitCode=137))),"Forced exit accepted")
    require(accepted(dict(be,State=dict(s,ExitCode=143))),"Backend TERM exit rejected")
    sent=[]
    c={"docker":lambda *a:sent.append(a),"inspect":lambda _:ws}
    require(stop_with(c,"test",signal.SIGINT)==130 and sent==[("kill","--signal=SIGINT","test")],"INT plan wrong")
    print("PASS: Pinned incident chain, handler/exit guards and single-signal synthetic plan")

if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("self-test","resume"))
    parser.add_argument("--approval")
    args=parser.parse_args()
    try:
        r,h,p,c=load()
        if args.mode=="self-test": self_test()
        else:
            require(args.approval==APPROVAL,"Explicit incident approval required")
            resume(r,h,p,c)
    except Exception as exc:
        if args.mode=="self-test": raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve evidence; no retry or escalation")
        raise SystemExit(1)
