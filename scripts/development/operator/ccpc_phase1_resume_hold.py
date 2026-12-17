#!/usr/bin/env python3
"""One-shot continuation of the observed 2026-12-03 partial maintenance hold.
Not a generic retry. Preserve the original failure. TERM only, never escalate.
No backup, import, proxy restart or data-service mutation.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import time

RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
HOLD_BLOB = "74085dd65ff1d99d2f2ccff13b513d840fdbecca"
PROXY_BLOB = "ff9dbaaa526eb99e1510d034f0c5ead8eada23a1"
FRONTEND_FINISHED = "2026-12-03T05:34:54.390626845Z"
APPROVAL = "ACCEPT-FRONTEND-137-RESUME-TERM-ONLY"

def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def load(name, expected):
    p = Path(__file__).resolve().with_name(name)
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==expected,
            "Helper identity mismatch")
    ns={"__name__":"verified_helper","__file__":str(p)}
    exec(compile(b,str(p),"exec"),ns)
    return ns

def frontend_observed(obj):
    s=obj["State"]
    return (not s["Running"] and s["ExitCode"]==137 and not s["OOMKilled"]
            and s["Pid"]==0 and s["FinishedAt"]==FRONTEND_FINISHED)

def graceful(obj):
    s=obj["State"]
    return not s["Running"] and s["Pid"]==0 and not s["OOMKilled"] and s["ExitCode"] in (0,143)

def receipt(path, value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w") as f:
        json.dump(value,f)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    d=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(d)
    finally: os.close(d)

def idle(c):
    require(c["sql"]("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon'; SELECT COUNT(*) FROM information_schema.INNODB_TRX;").splitlines()==["OFF","0","0","0"],
            "Original database not quiet")
    docker=c["docker"]
    redis=c["OLD"]+"redis-queue-1"
    for pattern in ("rq:queue:*","rq:wip:*","rq:deferred:*","rq:scheduled:*"):
        for key in docker("exec",redis,"redis-cli","--scan","--pattern",pattern).splitlines():
            kind=docker("exec",redis,"redis-cli","TYPE",key)
            require(kind in ("none","list","zset","set"),"Unexpected queue key type")
            if kind!="none":
                require(docker("exec",redis,"redis-cli",{"list":"LLEN","zset":"ZCARD","set":"SCARD"}[kind],key)=="0","Queue not empty")

def guard(h,p,c,stopped):
    docker,inspect,output=c["docker"],c["inspect"],c["output"]
    require(c["socket"].gethostname().split(".")[0]=="ccpcerp-prod" and os.geteuid()==0
            and os.environ.get("SUDO_USER")=="ccpcadmin","Wrong host/operator")
    require(docker("info","--format","{{.Name}}").split(".")[0]=="ccpcerp-prod","Wrong daemon")
    for path in (RUN.parent,RUN):
        s=path.lstat()
        require(stat.S_ISDIR(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o700,"Invalid private directory")
    require((RUN/"empty-stage.pass").is_file(),"Empty stage missing")
    require(not any((RUN/n).exists() for n in ("maintenance-held.pass","fresh-backup","clone-attempt","migration-attempt","startup-attempt","proxy-attempt")),"Unexpected later checkpoint")
    before=json.loads((RUN/"before.json").read_text())
    new=json.loads((RUN/"candidate-ids.json").read_text())
    apps=h["select_apps"](before)
    attempt=json.loads((RUN/"maintenance-attempt.json").read_text())
    require(attempt["app_stop_order"]==apps and attempt["proxy_states"][h["UNITS"][0]]=="active","Attempt identity mismatch")
    require(len(before)==18 and set(new)=={"db","redis-cache","redis-queue"} and len(set(new.values()))==3 and not set(before)&set(new.values()),"Wrong inventory")
    require(set(docker("ps","-q","--no-trunc").splitlines())==(set(before)|set(new.values()))-set(apps[:stopped]),"Running inventory changed")
    for cid,state in before.items():
        obj=inspect(cid)
        name,image,started,was_running=state
        require(was_running and obj["Id"]==cid and (obj["Name"],obj["Image"],obj["State"]["StartedAt"])==(name,image,started),"Original identity changed")
        require(obj["State"]["Running"]==(cid not in apps[:stopped]),"Original running state changed")
        if cid in apps:
            require(image==c["IMAGE"] and not obj["HostConfig"].get("PortBindings") and not obj["HostConfig"]["Privileged"] and obj["HostConfig"]["RestartPolicy"]["Name"]=="no","Original app access changed")
            require({m["Name"] for m in obj["Mounts"] if m["Type"]=="volume"}=={"ccpc_prod_erpnext_sites","ccpc_prod_erpnext_logs"},"Original app mounts changed")
            require(set(obj["NetworkSettings"]["Networks"])=={h["NET"]},"Original app network changed")
    require(frontend_observed(inspect(apps[0])),"Frontend incident differs from recorded observation")
    for cid in apps[1:stopped]:
        require(graceful(inspect(cid)),"Remaining app did not exit cleanly")
    for name,cid in new.items():
        obj=inspect(cid)
        require(obj["Id"]==cid and obj["Name"]=="/ccpc_phase1_20261203-"+name and obj["State"]["Running"]
                and set(obj["NetworkSettings"]["Networks"])=={"ccpc_phase1_20261203_data"}
                and obj["Config"]["Labels"].get("ccpc.run")==RUN.name and not obj["HostConfig"].get("PortBindings"),"Candidate data identity changed")
    net=json.loads(docker("network","inspect",h["NET"]))[0]
    expected={cid for cid,state in before.items() if state[0].startswith("/"+h["OLD"])}-set(apps[:stopped])
    require(net["Internal"] and set(net["Containers"])==expected,"Original network membership changed")
    net=json.loads(docker("network","inspect","ccpc_phase1_20261203_data"))[0]
    require(net["Internal"] and set(net["Containers"])==set(new.values()),"Candidate network membership changed")
    for unit in h["UNITS"]:
        require(output(("systemctl","show","-p","ActiveState","--value",unit))=="inactive","Ingress not held")
    p["proxy_state"](c,p["OLD"],False)
    idle(c)
    return apps

def term_only(c,cid):
    # docker kill with explicit TERM sends only that signal; no SIGKILL timeout.
    c["docker"]("kill","--signal=TERM",cid)
    deadline=time.monotonic()+90
    while True:
        obj=c["inspect"](cid)
        if not obj["State"]["Running"]:
            require(graceful(obj),"Application exit not clean; HOLD")
            return obj["State"]["ExitCode"]
        require(time.monotonic()<deadline,"TERM did not exit within wait; HOLD without escalation")
        time.sleep(2)

def resume(h,p,c):
    lock=os.open(RUN/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not (RUN/"maintenance-resume-attempt.json").exists(),"Prior continuation attempt; HOLD")
        apps=guard(h,p,c,1)
        receipt(RUN/"maintenance-resume-attempt.json",{"frontend":apps[0],"exit":137,"oom":False,"finished":FRONTEND_FINISHED,"remaining":apps[1:],"policy":"TERM only","owner_approval":APPROVAL})
        for i,name in enumerate(("websocket","backend"),1):
            require(guard(h,p,c,i)==apps,"App identities changed")
            code=term_only(c,apps[i])
            print("PASS: Original "+name+" exited with "+str(code),flush=True)
        guard(h,p,c,3)
        c["check_quiet"]()
        receipt(RUN/"maintenance-held.pass",{"result":"quiet hold after incident continuation","frontend_exit":137,"frontend_cause":"unconfirmed","remaining_exit_policy":"0 or 143; no OOM","incident":"maintenance-resume-attempt.json"})
        print("PASS: Original quiet hold verified; all data and recovery services preserved")
        print("HOLD: No backup or migration executed")
    finally:
        os.close(lock)

def self_test(h,p,c):
    require(h["RUN"]==RUN and p["RUN"]==RUN and c["RUN"]==RUN,"Wrong helper run")
    s={"Running":False,"ExitCode":137,"OOMKilled":False,"Pid":0,"FinishedAt":FRONTEND_FINISHED}
    require(frontend_observed({"State":s}) and not graceful({"State":s}),"Frontend incident guard wrong")
    require(not frontend_observed({"State":dict(s,OOMKilled=True)}),"OOM accepted")
    require(not frontend_observed({"State":dict(s,FinishedAt="other")}),"Other stop accepted")
    require(graceful({"State":dict(s,ExitCode=0)}) and graceful({"State":dict(s,ExitCode=143)}),"Graceful exit rejected")
    require(not graceful({"State":dict(s,ExitCode=137)}) and not graceful({"State":dict(s,Running=True)}),"Unsafe exit accepted")
    sent=[]
    fake={"docker":lambda *a:sent.append(a),"inspect":lambda _:{"State":dict(s,ExitCode=0)}}
    require(term_only(fake,"synthetic")==0 and sent==[("kill","--signal=TERM","synthetic")],"Unexpected signal plan")
    print("PASS: Pinned helper chain, exact incident and graceful exit guards, TERM-only synthetic signal plan")

if __name__=="__main__":
    os.umask(0o077)
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("mode",choices=("self-test","resume"))
    a.add_argument("--approval")
    args=a.parse_args()
    try:
        h=load("ccpc_phase1_hold_ingress.py",HOLD_BLOB)
        p=load("ccpc_phase1_proxy.py",PROXY_BLOB)
        c=h["load"]()
        p["load"]()
        if args.mode=="self-test": self_test(h,p,c)
        else:
            require(args.approval==APPROVAL,"Explicit incident continuation approval required")
            resume(h,p,c)
    except Exception as exc:
        if args.mode=="self-test": raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve evidence, do not retry or escalate")
        raise SystemExit(1)
