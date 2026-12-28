"""Read-only B2 queue inventory after exact admission failure; no job execution or deletion."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

D=("docker","--host","unix:///var/run/docker.sock")
ROOT=Path("/home/gani/.ccpc-billing-lab-3koovo9v")
NAME="ccpc-billing-lab-3koovo9v"
NET=NAME+"-net"
BENCH="/workspace/development/frappe-bench"
SITE="development.localhost"
PIN="cf03e734be2b307249a0a15bd85a088f3d7b9777"
ISSUER="Cagayan Corn Products Corporation"
BUYER="Ricor Mills Corporation"
PAIR=[[ISSUER,BUYER]]

class Stop(RuntimeError):
    pass

def need(ok,label):
    if not ok:
        raise Stop(label)

def docker(*args):
    p=subprocess.run(D+args,capture_output=True,timeout=30)
    need(p.returncode==0,"Docker "+args[0]+" failed")
    return p.stdout.decode().strip()

def inspect(cid):
    return json.loads(docker("inspect",cid))[0]

def host():
    need(socket.gethostname().split(".")[0]=="ccpcerpserver" and os.getuid()!=0,"Wrong host/operator")
    need(ROOT.resolve()==ROOT and ROOT.stat().st_uid==os.getuid() and not ROOT.stat().st_mode&0o077,
         "Wrong private lab directory")
    for f in ("ids.json","STAGE_A_PASS","STAGE_B1_PASS"):
        x=ROOT/f
        need(x.is_file() and not x.is_symlink() and x.stat().st_uid==os.getuid()
             and not x.stat().st_mode&0o077,"Missing or unsafe lab receipt")
    ids=json.loads((ROOT/"ids.json").read_text())
    need(set(ids)=={"db","cache","queue","app"} and len(set(ids.values()))==4
         and all(re.fullmatch("[0-9a-f]{64}",x) for x in ids.values()),"Invalid lab IDs")
    live={inspect("frappe_docker_devcontainer-"+n)["Id"] for n in
          ("frappe-1","mariadb-1","redis-cache-1","redis-queue-1")}
    need(not live.intersection(ids.values()),"Live/lab ID overlap")
    def guard():
        for k,cid in ids.items():
            o=inspect(cid)
            need(o["Name"]=="/"+NAME+"-"+k and o["Id"]==cid
                 and o["State"]["Running"] and o["Config"]["Labels"].get("ccpc.billing-lab")==NAME
                 and set(o["NetworkSettings"]["Networks"])=={NET}
                 and not o["HostConfig"].get("PortBindings") and not o["HostConfig"]["Privileged"],
                 "Lab identity/network mismatch")
            m=o["Mounts"]
            if k=="app":
                need(len(m)==1 and m[0]["Type"]=="bind" and m[0]["Source"]==str(ROOT/"bench")
                     and m[0]["Destination"]==BENCH,"Wrong private Bench")
            elif k=="db":
                need(len(m)==2 and any(x["Type"]=="volume" and x["Name"]==NAME+"-dbdata"
                     and x["Destination"]=="/var/lib/mysql" for x in m)
                     and any(x["Source"]==str(ROOT/"root-password") and not x["RW"]
                     and x["Destination"]=="/run/secrets/ccpc-root" for x in m),"Wrong private DB storage")
            else:
                need(all(x["Type"]=="volume" and x["Destination"]=="/data" for x in m),
                     "Wrong private Redis storage")
        n=json.loads(docker("network","inspect",NET))[0]
        need(n["Internal"] and set(n["Containers"])==set(ids.values()),"Lab network mismatch")
        need(set(docker("ps","-q","--no-trunc").splitlines())==live|set(ids.values()),
             "Unexpected running containers")
        need(docker("exec",ids["app"],"cat","/proc/1/comm")=="sleep","Lab not idle")
        for alias,k in (("mariadb","db"),("redis-cache","cache"),("redis-queue","queue")):
            ip=inspect(ids[k])["NetworkSettings"]["Networks"][NET]["IPAddress"]
            need(ip and docker("exec",ids["app"],BENCH+"/env/bin/python","-B","-c",
                "import socket,sys; print(socket.gethostbyname(sys.argv[1]))",alias)==ip,"Wrong lab DNS")
    guard()
    need(docker("exec","--user","frappe","-w",BENCH,ids["app"],"git","-C","apps/ccpcerp",
                "rev-parse","HEAD")==PIN,"Wrong candidate")
    need(not docker("exec","--user","frappe","-w",BENCH,ids["app"],"git","-C","apps/ccpcerp",
                    "status","--porcelain","--untracked-files=all"),"Dirty candidate")
    print("EXISTING PRIVATE LAB GUARDS: PASS",flush=True)

    need((ROOT/"STAGE_B2_ATTEMPT").is_file() and not (ROOT/"STAGE_B2_PASS").exists(),
         "Unexpected B2 attempt state")
    log=ROOT/"stage-b2-private.log"
    need(log.is_file() and not log.is_symlink() and log.stat().st_uid==os.getuid()
         and not log.stat().st_mode&0o077,"Unsafe original log")
    lines=log.read_text(errors="replace").splitlines()
    need("STAGE B2 STOP AT: ADMISSION" in lines and "STOP: Background not held" in lines,
         "Unexpected original failure")
    cmd=D+("exec","-i","--user","frappe","-e","CCPC_STAGE_B_APP="+ids["app"][:12],
           "-e","CCPC_STAGE_B_DB="+ids["db"][:12],"-w",BENCH+"/sites",ids["app"],
           BENCH+"/env/bin/python","-B","-","inside")
    q=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=90)
    guard()
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"(?:REDIS PING|REGISTERED WORKERS|QUEUE COUNT|QUEUED JOBS|B1 STATE|B1 DRAFT|B2 STATE ABSENT|QUEUE DIAGNOSTIC): (?:PASS|FAIL|[0-9]+)",line) or re.fullmatch(r"JOB [0-9]+: (?:frappe|erpnext|ccpcerp)(?:\.[A-Za-z_][A-Za-z0-9_]*)+|JOB [0-9]+: (?:OTHER|UNREADABLE)",line):
            print(line,flush=True)
    need(q.returncode==0 and b"QUEUE DIAGNOSTIC: PASS" in q.stdout.splitlines(),"Diagnostic stopped; no queue operation authorized")

def inside():
    import frappe
    from rq import Queue
    from rq.job import Job
    from frappe.utils.background_jobs import get_redis_conn
    need(socket.gethostname()==os.environ["CCPC_STAGE_B_APP"],"Wrong app")
    frappe.init(site=SITE,sites_path=".")
    try:
        conf=frappe.conf
        need(conf.db_host=="mariadb" and conf.db_user=="ccpc_billing_lab"
             and conf.redis_cache=="redis://redis-cache:6379"
             and conf.redis_queue==conf.redis_socketio=="redis://redis-queue:6379"
             and conf.pause_scheduler==conf.disable_scheduler==conf.maintenance_mode==conf.mute_emails==1,
             "Lab config mismatch")
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
             {"ccpc_intercompany_ui_review_pairs":PAIR},"Financial scope changed")
        frappe.connect()
        db=frappe.db
        need(tuple(db.sql("SELECT DATABASE(), @@hostname")[0])==(conf.db_name,os.environ["CCPC_STAGE_B_DB"])
             and os.environ["CCPC_STAGE_B_DB"]!="f361205a1cd6","Wrong DB")
        conn=get_redis_conn()
        need(conn.ping(),"Redis not reachable")
        print("REDIS PING: PASS",flush=True)
        # Raw registration count: do not use Worker.all, which can prune stale keys.
        print("REGISTERED WORKERS:",conn.scard("rq:workers"),flush=True)
        queues=Queue.all(connection=conn)
        print("QUEUE COUNT:",len(queues),flush=True)
        total=sum(q.count for q in queues)
        print("QUEUED JOBS:",total,flush=True)
        need(total<=100,"Unexpected queue size")
        n=0
        for q in queues:
            for jid in q.get_job_ids():
                n+=1
                try:
                    job=Job.fetch(jid,connection=conn)
                    name=job.func_name
                    if name=="frappe.utils.background_jobs.execute_job":
                        name=job.kwargs.get("method")
                    if not isinstance(name,str) or not re.fullmatch(r"(?:frappe|erpnext|ccpcerp)(?:\.[A-Za-z_][A-Za-z0-9_]*)+",name):
                        name="OTHER"
                except Exception:
                    name="UNREADABLE"
                print("JOB "+str(n)+": "+name,flush=True)
        need(n==total and sum(q.count for q in queues)==total,"Queue changed during inspection")
        p=Path("../.ccpc-stage-b1.json")
        need(p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077,"Unsafe B1 state")
        state=json.loads(p.read_text())
        need(set(state)=={"batch","month","voucher","slip","material","recharge","uom","amount_cents","maker"} and state["amount_cents"]==25000,"B1 state mismatch")
        print("B1 STATE: PASS",flush=True)
        batch=frappe.get_doc("Intercompany Material Billing Batch",state["batch"])
        need(batch.status=="Draft" and batch.docstatus==0 and batch.owner==state["maker"]
             and (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER)
             and len(batch.items)==1 and not any(batch.get(k) for k in ("approved_by","review_approval_digest","sales_invoice","purchase_invoice"))
             and round(float(batch.total_amount)*100)==25000
             and db.get_value("Stock Entry",state["voucher"],"docstatus")==1,"B1 draft mismatch")
        print("B1 DRAFT: PASS",flush=True)
        need(not Path("../.ccpc-stage-b2.json").exists(),"Existing B2 state")
        print("B2 STATE ABSENT: PASS",flush=True)
        print("QUEUE DIAGNOSTIC: PASS",flush=True)
    finally:
        if getattr(frappe.local,"db",None):
            frappe.db.rollback()
        frappe.destroy()

if __name__=="__main__":
    try:
        if sys.argv[1:]==["inside"]:
            inside()
        else:
            need(not sys.argv[1:],"Unexpected arguments")
            host()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is Stop else type(exc).__name__,flush=True)
        raise SystemExit(1)
