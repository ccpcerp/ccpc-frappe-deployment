#!/usr/bin/env python3
"""Candidate app startup only, on candidate network, maintenance remains ON.
No original endpoint attachment, public ingress, workers or scheduler.
Requires migration and accounting/permission acceptance, separately authorized.
Preserve partial state on failure.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

MIGRATE_BLOB = "6b0441ce124b241b3f21fd816949427e9aa6b410"
ORDER = ("backend", "websocket", "frontend")
PREFIX = "ccpc_phase1_20261203"
NET = PREFIX + "_data"
FRONTEND_IP = "172.22.0.7"
BENCH = "/home/frappe/frappe-bench"
IMAGE = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
CONFIG_ID = "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def load():
    p = Path(__file__).resolve().with_name("ccpc_phase1_migrate.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==MIGRATE_BLOB,
            "Migration helper identity mismatch")
    ns={"__name__":"verified_migration", "__file__": str(p)}
    exec(compile(b,str(p),"exec"),ns)
    return ns


def plan(run_name):
    require(run_name=="run-1d8bed4df5d4e30f","Wrong candidate run")
    envs={
        "backend":("GUNICORN_WORKERS=2","GUNICORN_THREADS=4"),
        "websocket":(),
        "frontend":("BACKEND=phase1-backend:8000","SOCKETIO=phase1-websocket:9000",
                    "FRAPPE_SITE_NAME_HEADER=ccpcerp.local"),
    }
    cmds={"backend":("start.sh",),"websocket":("node",BENCH+"/apps/frappe/socketio.js"),
          "frontend":("nginx-entrypoint.sh",)}
    out=[]
    for service in ORDER:
        args=["create","--pull=never","--restart","no","--name",PREFIX+"-"+service,
              "--network",NET,"--network-alias","phase1-"+service,
              "--label","ccpc.run="+run_name,"--label","ccpc.release=phase1-20261203",
              "--user","1000:1000","--workdir",BENCH,
              "--mount",f"type=volume,src={PREFIX}_sites,dst={BENCH}/sites,volume-nocopy",
              "--mount",f"type=volume,src={PREFIX}_logs,dst={BENCH}/logs,volume-nocopy",
              "--entrypoint","/usr/local/bin/entrypoint.sh"]
        if service == "frontend":
            args.extend(("--ip", FRONTEND_IP))
        for env in envs[service]:
            args.extend(("--env",env))
        out.append(tuple(args+[IMAGE,*cmds[service]]))
    return tuple(out)


def check_app(obj, service, run_name):
    require(obj["Name"]=="/"+PREFIX+"-"+service and obj["Image"] in (IMAGE,CONFIG_ID),
            "Candidate app identity mismatch")
    require(obj["Config"]["Labels"].get("ccpc.run")==run_name,"Candidate app label mismatch")
    require(set(obj["NetworkSettings"]["Networks"])=={NET},"Unexpected app network")
    if service == "frontend":
        n = obj["NetworkSettings"]["Networks"][NET]
        require((n.get("IPAMConfig") or {}).get("IPv4Address") == FRONTEND_IP,
                "Frontend static address missing")
        if obj["State"]["Running"]:
            require(n["IPAddress"] == FRONTEND_IP, "Frontend runtime IP mismatch")
    require(not obj["HostConfig"].get("PortBindings") and not obj["HostConfig"]["Privileged"]
            and obj["HostConfig"]["RestartPolicy"]["Name"]=="no","Unexpected app access/lifecycle")
    require({(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in obj["Mounts"]}==
            {(PREFIX+"_sites",BENCH+"/sites",True,"volume"),(PREFIX+"_logs",BENCH+"/logs",True,"volume")},
            "Unexpected app mounts")
    require(obj["Config"]["User"]=="1000:1000" and obj["Config"]["WorkingDir"]==BENCH,
            "Unexpected app user/workdir")
    require(not any(e.startswith(("FRAPPE_DB_","FRAPPE_REDIS_")) for e in obj["Config"]["Env"]),
            "Connection environment override")


def run():
    mg=load()
    cl=mg["load"]()
    c=cl["load"]("ccpc_phase1_capture_backup.py")
    c["check_quiet"]()
    run=cl["RUN"]
    require((run/"migration-attempt"/"MIGRATION_PASS").is_file(),"Migration receipt missing")
    require((run/"migration-attempt"/"ACCOUNTING_PERMISSION_ACCEPTED").is_file(),
            "Detailed accounting and permission acceptance missing")
    cid=cl["candidate"](c)
    db,expected=mg["archive_expectations"](cl)
    require(cl["query"](cid,"SELECT @@event_scheduler; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")=="OFF\n"+db,"Wrong candidate data target")
    docker,inspect=c["docker"],c["inspect"]
    require(docker("image","inspect","--format","{{.Id}}",IMAGE)==IMAGE,"Pinned image missing")
    require(not any(PREFIX+"-"+s in docker("ps","-a","--format","{{.Names}}").splitlines() for s in ORDER),
            "Existing candidate app; do not reuse")
    net=json.loads(docker("network","inspect",NET))[0]
    require(net["Internal"] and len(net["IPAM"]["Config"]) == 1
            and net["IPAM"]["Config"][0]["Subnet"] == "172.22.0.0/16", "Candidate network changed")
    require(FRONTEND_IP not in {v["IPv4Address"].split("/")[0] for v in net["Containers"].values()},
            "Frontend IP already occupied")
    attempt=run/"startup-attempt"
    attempt.mkdir(mode=0o700)
    log=attempt/"startup.log"
    # Verify actual config and key, attachment bytes, decryption and original endpoint denial again.
    expected["encrypted_count"]=int((cl["WORK"]/"baseline.csv").read_text().strip().split(",")[16])
    with log.open("ab") as err:
        p=subprocess.run((*cl["D"],"run","--rm","-i","--pull=never","--network",NET,"--user","1000:1000",
                          "--workdir",BENCH+"/sites",
                          "--mount",f"type=volume,src={PREFIX}_sites,dst={BENCH}/sites,volume-nocopy",
                          "--mount",f"type=volume,src={PREFIX}_logs,dst={BENCH}/logs,volume-nocopy",
                          "--entrypoint",BENCH+"/env/bin/python",IMAGE,"-c",mg["PROBE"]),
                         input=json.dumps(expected).encode(),stdout=err,stderr=err,timeout=120)
    require(p.returncode==0,"Candidate recovery/config probe failed")
    ids={}
    for service,args in zip(ORDER,plan(run.name)):
        if service == "frontend":
            net=json.loads(docker("network","inspect",NET))[0]
            require(FRONTEND_IP not in {v["IPv4Address"].split("/")[0] for v in net["Containers"].values()},
                    "Frontend IP occupied during startup; HOLD")
        ident=docker(*args)
        obj=inspect(ident)
        check_app(obj,service,run.name)
        ids[service]=obj["Id"]
        with (attempt/(service+".id")).open("x") as f:
            f.write(obj["Id"]+"\n")
            f.flush()
            os.fsync(f.fileno())
        docker("start",obj["Id"])
        port={"backend":8000,"websocket":9000,"frontend":8080}[service]
        probe="import socket,sys; s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),2); s.close()"
        ready=False
        for _ in range(60):
            require(inspect(obj["Id"])["State"]["Running"],"Candidate app exited: "+service)
            p=subprocess.run((*cl["D"],"exec",obj["Id"],BENCH+"/env/bin/python","-c",probe,str(port)),
                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
            if p.returncode==0:
                ready=True
                break
            time.sleep(2)
        require(ready,"Listener unavailable: "+service)
        print("PASS: Candidate listener "+service,flush=True)
    # All six candidate services remain on their own network, including after cutover.
    for service,ident in ids.items():
        check_app(inspect(ident),service,run.name)
    expected_data=json.loads((run/"candidate-ids.json").read_text())
    net=json.loads(docker("network","inspect",NET))[0]
    require(set(net["Containers"])==set(ids.values())|set(expected_data.values()),"Unexpected candidate endpoints")
    probe=r"""
import socket
for host,port in (("phase1-backend",8000),("phase1-websocket",9000)):
    with socket.create_connection((host,port),3): pass
for host,port in (("172.20.0.2",3306),("172.20.0.3",6379),("172.20.0.4",6379)):
    try:
        with socket.create_connection((host,port),2): pass
    except OSError: pass
    else: raise RuntimeError("Original data endpoint reachable")
"""
    for ident in ids.values():
        docker("exec",ident,BENCH+"/env/bin/python","-c",probe)
    docker("exec",ids["frontend"],"nginx","-t")
    c["check_quiet"]()
    (attempt/"APPS_STARTED_PASS").touch(exist_ok=False)
    print("PASS: Three candidate-only listeners and upstream connectivity; old data endpoints blocked")
    print("HOLD: Maintenance remains ON; local HTTP/WebSocket/assets and owner UAT pending; no ingress attachment")


def self_test():
    mg=load()
    cl=mg["load"]()
    cl["load"]("ccpc_phase1_capture_backup.py")
    cl["load"]("ccpc_phase1_config.py")
    commands=plan("run-1d8bed4df5d4e30f")
    require(len(commands)==3,"Wrong service count")
    for service,args in zip(ORDER,commands):
        require(args[0]=="create" and args[args.index("--name")+1]==PREFIX+"-"+service,"Wrong create identity")
        require(args[args.index("--network")+1]==NET and "--publish" not in args and
                not any("ccpc_prod_erpnext" in x for x in args),"Original network/mount or published port")
        require(args.count("--mount")==2 and IMAGE in args,"Wrong mounts/image")
    require("--ip" not in commands[0] and "--ip" not in commands[1]
            and commands[2][commands[2].index("--ip")+1]==FRONTEND_IP,"Wrong static IP plan")
    require("BACKEND=phase1-backend:8000" in commands[2] and "SOCKETIO=phase1-websocket:9000" in commands[2],"Wrong frontend upstream")
    try:
        plan("other")
    except RuntimeError:
        pass
    else:
        raise RuntimeError("Wrong run accepted")
    print("PASS: Three candidate-only startup plans, static frontend IP and wrong-run rejection; no Docker operations")


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("self-test","start-apps"))
    p.add_argument("--approval")
    a=p.parse_args()
    try:
        if a.mode=="self-test":
            self_test()
        else:
            require(a.approval=="START-CANDIDATE-APPS-ONLY","Separate approval required")
            run()
    except Exception as exc:
        if a.mode=="self-test":
            raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state; no retry")
        raise SystemExit(1)
