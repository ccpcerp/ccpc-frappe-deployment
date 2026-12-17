#!/usr/bin/env python3
"""Preservation-first recovery before any public admission or business writes.
Separate owner recovery approval required. Original app restart only; no ingress
opening, database restore, deletion, retries or automatic reversal.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket

PROXY_BLOB="ff9dbaaa526eb99e1510d034f0c5ead8eada23a1"
ORDER=("backend","websocket","frontend")
PORTS=(8000,9000,8080)
IPS=("172.20.0.5","172.20.0.6","172.20.0.7")

def require(ok,msg):
    if not ok: raise RuntimeError(msg)

def load():
    p=Path(__file__).resolve().with_name("ccpc_phase1_proxy.py")
    b=p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==PROXY_BLOB,
            "Proxy helper mismatch")
    ns={"__name__":"verified_proxy", "__file__": str(p)}
    exec(compile(b,str(p),"exec"),ns)
    return ns

def originals(before):
    result={}
    for name in ORDER:
        matches=[cid for cid,s in before.items() if s[0]=="/ccpc_prod_erpnext-"+name+"-1"]
        require(len(matches)==1 and re.fullmatch(r"[0-9a-f]{64}",matches[0]),
                "Original identity missing or ambiguous")
        result[name]=matches[0]
    return result

def recovery(p,ns,cl,c):
    run=p["RUN"]
    c["check_quiet"]()
    require(not p["ADMISSION"].exists(),"Public admission attempted; HOLD and reconcile")
    # Do not silently undo an uncertain/foreign systemd change.
    p["proxy_state"](c,p["OLD"],False)
    require(not p["DROP"].exists() and not p["DROP"].is_symlink(),"Restore exact proxy first")
    before=json.loads((run/"before.json").read_text())
    old=originals(before)
    data=json.loads((run/"candidate-ids.json").read_text())
    require(set(data)=={"db","redis-cache","redis-queue"},"Missing data identities")
    known={}
    docker,inspect=c["docker"],c["inspect"]
    all_names=set(docker("ps","-a","--format","{{.Names}}").splitlines())
    for name in ORDER:
        record=run/"startup-attempt"/(name+".id")
        actual_name=ns["PREFIX"]+"-"+name
        if not record.exists():
            require(actual_name not in all_names,"Unrecorded candidate app; HOLD")
            continue
        cid=record.read_text().strip()
        require(re.fullmatch(r"[0-9a-f]{64}",cid),"Invalid candidate app ID")
        obj=inspect(cid)
        ns["check_app"](obj,name,run.name)
        known[name]=cid
    allowed=set(known.values())
    for suffix in ("sites","logs"):
        attached=set(docker("ps","-aq","--no-trunc","--filter","volume="+ns["PREFIX"]+"_"+suffix).splitlines())
        require(attached<=allowed,"Unexpected candidate volume consumer")
    net=json.loads(docker("network","inspect",ns["NET"]))[0]
    require(set(net["Containers"])<=allowed|set(data.values()),"Unexpected candidate network consumer")
    # Fresh checkpoint baseline: counts only, not proof of complete row parity.
    mg=ns["load"]()
    db,_=mg["archive_expectations"](cl)
    require(c["baseline"](db)==(cl["WORK"]/"baseline.csv").read_text().strip(),"Original baseline changed")
    attempt=run/"original-recovery-attempt"
    attempt.mkdir(mode=0o700)
    p["syncdir"](run)
    p["save"](attempt/"NO_NEW_BUSINESS_WRITES_ATTESTED",
              b"Owner confirms no candidate business writes, no public admission, all writers held.\n")
    for name in reversed(ORDER):
        if name in known and inspect(known[name])["State"]["Running"]:
            docker("stop","--time","45",known[name])
            obj=inspect(known[name])
            require(not obj["State"]["Running"] and obj["State"]["ExitCode"]!=137,
                    "Candidate stop failed; HOLD")
    c["check_quiet"]()
    require(all(not inspect(cid)["State"]["Running"] for cid in known.values()),
            "Candidate app still running")
    for name,ip,port in zip(ORDER,IPS,PORTS):
        cid=old[name]
        docker("start",cid)
        obj=inspect(cid)
        require(obj["State"]["Running"] and obj["Name"]==before[cid][0] and obj["Image"]==before[cid][1]
                and set(obj["NetworkSettings"]["Networks"])=={c["NET"]}
                and obj["NetworkSettings"]["Networks"][c["NET"]]["IPAddress"]==ip
                and {m["Name"] for m in obj["Mounts"] if m["Type"]=="volume"}
                =={"ccpc_prod_erpnext_sites","ccpc_prod_erpnext_logs"},"Original app binding changed")
        import time
        ready=False
        for _ in range(60):
            require(inspect(cid)["State"]["Running"],"Original app exited")
            try:
                with socket.create_connection((ip,port),2): pass
                ready=True
                break
            except OSError:
                time.sleep(2)
        require(ready,"Original listener unavailable")
        print("PASS: Original "+name+" listener",flush=True)
    p["ping"](IPS[-1],PORTS[-1])
    probe="""import frappe
frappe.init(site='ccpcerp.local',sites_path='/home/frappe/frappe-bench/sites')
try:
 c=frappe.conf
 assert c.db_host=='db' and c.db_port==3306
 assert c.maintenance_mode==0 and c.pause_scheduler==1 and c.disable_scheduler==1
finally:
 frappe.destroy()
"""
    docker("exec",old["backend"],c["BENCH"]+"/env/bin/python","-c",probe)
    require(c["baseline"](db)==(cl["WORK"]/"baseline.csv").read_text().strip(),"Original counts changed")
    for cid,state in before.items():
        if cid not in old.values():
            obj=inspect(cid)
            require([obj["Name"],obj["Image"],obj["State"]["StartedAt"],obj["State"]["Running"]]==state,
                    "Other original/recovery service changed")
    require(all(p["prop"](c,u,"ActiveState")=="inactive" for u in (p["SOCKET"],p["SERVICE"])),
            "Ingress unexpectedly active")
    p["save"](attempt/"ORIGINAL_LOCAL_READY",b"Original listeners and local HTTP verified; ingress still held.\n")
    print("PASS: Original local application ready; separate owner acceptance before opening original socket")

def self_test():
    p=load()
    _,cl,_=p["load"]()
    cl["load"]("ccpc_phase1_config.py")
    fake={str(i)*64:["/ccpc_prod_erpnext-"+name+"-1","image","time",True]
          for i,name in enumerate(ORDER,1)}
    require(list(originals(fake))==list(ORDER),"Wrong original order")
    try: originals({})
    except RuntimeError: pass
    else: raise RuntimeError("Missing identities accepted")
    print("PASS: Exact helper chain and original identity selection; no Docker operations")

if __name__=="__main__":
    os.umask(0o077)
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument("mode",choices=("self-test","recover-original"))
    a.add_argument("--approval")
    args=a.parse_args()
    try:
        if args.mode=="self-test": self_test()
        else:
            require(args.approval=="RECOVER-ORIGINAL-CONFIRM-NO-BUSINESS-WRITES",
                    "Separate owner recovery approval required")
            p=load()
            ns,cl,c=p["load"]()
            c["check_quiet"]()
            fd=os.open(p["RUN"]/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                recovery(p,ns,cl,c)
            finally: os.close(fd)
    except Exception as exc:
        if args.mode=="self-test":
            raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,
              "; preserve partial state and keep ingress held; no retry")
        raise SystemExit(1)
