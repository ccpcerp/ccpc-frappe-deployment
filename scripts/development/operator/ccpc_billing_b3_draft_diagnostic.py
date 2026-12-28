"""Read-only diagnostic of failed B3 draft pair and exact rollback baseline."""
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
    for f in ("ids.json","STAGE_A_PASS","STAGE_B1_PASS","STAGE_B2_PASS","stage-b2-finalize-private.log"):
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


    for name in ("STAGE_B3_ATTEMPT","stage-b3-private.log"):
        p=ROOT/name
        need(p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid()
             and not p.stat().st_mode&0o077,"Unsafe B3 receipt")
    lines=(ROOT/"stage-b3-private.log").read_text(errors="replace").splitlines()
    need("INDEPENDENT CORRECTION APPROVAL: PASS" in lines and
         "STAGE B3 STOP AT: DRAFT_PAIR" in lines and
         not (ROOT/"STAGE_B3_PASS").exists(),"Unexpected B3 stop")
    allowed={
        "Unexpected denial reason","Denied operation changed protected rows",
        "Invalid operation accepted","Unexpected internal commit",
        "Correction draft response mismatch",
        "Correction draft header mismatch.","Correction draft row count mismatch.",
        "Correction draft source row mismatch.",
        "Correction draft unexpectedly has ledger evidence.",
        "Correction approval fingerprint mismatch.",
        "Correction request is not in the required state.",
        "Correction date must not precede the originals or be in the future.",
        "Required unique correction note index is missing: credit_note",
        "Required unique correction note index is missing: debit_note",
        "Correction amount mismatch.",
    }
    # Only fixed messages and code locations, never raw traceback or row values.
    for line in lines:
        if line.startswith("STOP: "):
            reason=line[6:]
            print("FAILURE REASON:",reason if reason in allowed or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",reason) else "UNCLASSIFIED",flush=True)
        m=re.fullmatch(r'  File "([^"]+)", line ([0-9]+), in ([A-Za-z_][A-Za-z0-9_]*)',line)
        if m:
            path=Path(m[1])
            if path.name=="<stdin>" or any(x in path.parts for x in ("ccpcerp","erpnext","frappe")):
                if re.fullmatch(r"[A-Za-z0-9_.<>-]+",path.name):
                    print("FRAME:",path.name,m[2],m[3],flush=True)
    # Classify native failures from private text without returning document IDs.
    patterns={
        "NATIVE PERMISSION":r"PermissionError|not permitted|no permission",
        "NATIVE RETURN DATE":r"posting date.*(before|after|future|greater|less)|return date",
        "NATIVE MANDATORY":r"MandatoryError|mandatory",
        "NATIVE LINK":r"LinkValidationError|Could not find",
        "NATIVE RETURN QUANTITY":r"returned quantity|return quantity|already returned",
        "NATIVE RETURN HEADER":r"Correction draft header mismatch",
        "NATIVE RETURN ROW":r"Correction draft source row mismatch",
        "NATIVE UNIQUE INDEX":r"Required unique correction note index",
        "NATIVE PROTECTED INVOICE":r"protected|controlled.*invoice|correction.*only",
    }
    tail="\n".join(lines[ max(0, next(i for i,l in enumerate(lines) if l=="STAGE B3 STOP AT: DRAFT_PAIR")) :])
    for label,pattern in patterns.items():
        if re.search(pattern,tail,re.I):
            print("ERROR CLASSIFICATION:",label,flush=True)
    cmd=D+("exec","-i","--user","frappe","-e","CCPC_STAGE_B_APP="+ids["app"][:12],
           "-e","CCPC_STAGE_B_DB="+ids["db"][:12],"-w",BENCH+"/sites",ids["app"],
           BENCH+"/env/bin/python","-B","-","inside")
    q=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=120)
    guard()
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 _-]+: (?:PASS|FAIL|HOLD|[0-9]+|[0-9]+\.[0-9]{2})",line) or re.fullmatch(r"BASELINE DIFFERENCE: [A-Za-z0-9 ]+ added=[0-9]+ removed=[0-9]+ changed=[0-9]+",line):
            print(line,flush=True)
    need(q.returncode==0 and b"B3 ROLLBACK DIAGNOSTIC: PASS" in q.stdout.splitlines(),"Rollback diagnostic stopped; preserve evidence")

TABLES=tuple("tab"+t for t in ("User","Has Role","User Permission","Company","Department","Account","Cost Center",
    "Item","Warehouse","Customer","Supplier","Party Account","Allowed To Transact With",
    "Withdrawal Slip","Withdrawal Slip Item","Stock Entry","Stock Entry Detail","Stock Ledger Entry",
    "GL Entry","Bin","Intercompany Material Billing Batch","Intercompany Material Billing Item",
    "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
    "Payment Ledger Entry","Payment Entry","Journal Entry","Equipment Registry","CCPC Expense Mapping Scope",
    "CCPC Expense Mapping Revision","CCPC Center Mapping Scope","CCPC Center Mapping Revision",
    "CCPC Accounting Mapping Decision","CCPC Mapping Decision Use","CCPC Mapping Retirement Event",
    "Sales Taxes and Charges","Purchase Taxes and Charges"))


def inside():
    import frappe
    from rq import Queue
    from rq.job import Job
    from frappe.utils.background_jobs import get_redis_conn
    from ccpcerp.ccpc_erp.linked_return_source import _integer
    need(socket.gethostname()==os.environ["CCPC_STAGE_B_APP"],"Wrong app")
    frappe.init(site=SITE,sites_path=".")
    try:
        conf=frappe.conf
        need(conf.db_host=="mariadb" and conf.db_user=="ccpc_billing_lab"
             and conf.redis_cache=="redis://redis-cache:6379"
             and conf.redis_queue==conf.redis_socketio=="redis://redis-queue:6379"
             and conf.pause_scheduler==conf.disable_scheduler==conf.maintenance_mode==conf.mute_emails==1,
             "Lab config mismatch")
        ui={"ccpc_intercompany_ui_review_pairs":PAIR}
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==ui,
             "Financial scope changed")
        frappe.connect()
        db=frappe.db
        need(tuple(db.sql("SELECT DATABASE(), @@hostname")[0])==(conf.db_name,os.environ["CCPC_STAGE_B_DB"])
             and os.environ["CCPC_STAGE_B_DB"]!="f361205a1cd6","Wrong DB")
        conn=get_redis_conn()
        # B1 native User.on_update enqueues create_contact after commit.
        # Admit only the two exact synthetic identities; never execute/delete jobs.
        actors={"ccpc-lab-3koovo9v-request@example.invalid",
                "ccpc-lab-3koovo9v-issuer@example.invalid"}
        method="frappe.core.doctype.user.user.create_contact"
        def queue_snapshot():
            need(conn.ping() and not conn.scard("rq:workers")
                 and not any(conn.scard(k) for k in conn.scan_iter(match="rq:workers:*")),
                 "Background workers not held")
            queues=Queue.all(connection=conn)
            need(len(queues)==1 and queues[0].count==2,"Unexpected pending queue inventory")
            q=queues[0]
            ids=q.get_job_ids()
            need(len(ids)==2 and len(set(ids))==2,"Unexpected queued identities")
            seen=set()
            payloads=[]
            for jid in ids:
                job=Job.fetch(jid,connection=conn)
                args=job.kwargs
                need(job.func_name=="frappe.utils.background_jobs.execute_job"
                     and args.get("site")==SITE and args.get("method")==method
                     and args.get("user")=="Administrator" and args.get("is_async") is True,
                     "Unexpected queued method or execution scope")
                kw=args.get("kwargs")
                need(isinstance(kw,dict) and set(kw)=={"user","ignore_mandatory"}
                     and kw["ignore_mandatory"] is True,"Unexpected contact job arguments")
                user=kw["user"]
                actor=getattr(user,"name",None)
                need(actor in actors and actor not in seen and getattr(user,"doctype",None)=="User"
                     and getattr(user,"email",None)==actor
                     and getattr(user,"first_name",None)=="Synthetic isolated billing actor",
                     "Unexpected contact job identity")
                need(db.get_value("User",actor,"first_name")=="Synthetic isolated billing actor",
                     "Missing synthetic contact owner")
                seen.add(actor)
                raw=conn.hgetall(job.key)
                need(bool(raw),"Missing queued job payload")
                payloads.append((jid,raw))
            need(seen==actors and q.get_job_ids()==ids and q.count==2,
                 "Contact queue inventory changed")
            return (q.name,payloads)
        held_queue=queue_snapshot()
        def assert_queue_held():
            need(queue_snapshot()==held_queue,"Held contact queue changed")
        print("TWO EXACT SYNTHETIC CONTACT JOBS HELD: PASS",flush=True)


        def private_state(p):
            need(p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid()
                 and not p.stat().st_mode&0o077,"Unsafe private state")
            return json.loads(p.read_text())
        b1=private_state(Path("../.ccpc-stage-b1.json"))
        b2=private_state(Path("../.ccpc-stage-b2.json"))
        prior=private_state(Path("../.ccpc-stage-b3-baseline.json"))
        need(set(b2)==set(b1)|{"checker","sales_invoice","purchase_invoice","simulated_close"}
             and all(b2[k]==v for k,v in b1.items()) and b2["amount_cents"]==25000
             and not Path("../.ccpc-stage-b3.json").exists(),"Unexpected completion state")
        need(set(prior)==set(TABLES) and sum(len(v) for v in prior.values())==2229,
             "Baseline coverage mismatch")
        actual={t:{row["name"]:hashlib.sha256(json.dumps(dict(row),default=str,sort_keys=True,
                  separators=(",",":")).encode()).hexdigest() for row in db.sql(
                  "SELECT * FROM "+chr(96)+t+chr(96)+" ORDER BY name",as_dict=True)}
                  for t in TABLES}
        print("BASELINE ROWS:",sum(len(v) for v in prior.values()),flush=True)
        print("CURRENT ROWS:",sum(len(v) for v in actual.values()),flush=True)
        for t,rows in prior.items():
            missing=set(rows)-set(actual[t])
            added=set(actual[t])-set(rows)
            changed=sum(rows[k]!=actual[t][k] for k in rows.keys()&actual[t].keys())
            if missing or added or changed:
                print("BASELINE DIFFERENCE:",t[3:],"added="+str(len(added)),
                      "removed="+str(len(missing)),"changed="+str(changed),flush=True)
        print("EXACT B3 BASELINE ROLLBACK:","PASS" if actual==prior else "FAIL",flush=True)
        batch=frappe.get_doc("Intercompany Material Billing Batch",b2["batch"])
        need(batch.status=="Invoiced" and batch.owner==b2["maker"] and batch.approved_by==b2["checker"]
             and (batch.sales_invoice,batch.purchase_invoice)==(b2["sales_invoice"],b2["purchase_invoice"])
             and (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER),"B2 batch mismatch")
        for label,dt,key in (("SALES","Sales Invoice","sales_invoice"),("PURCHASE","Purchase Invoice","purchase_invoice")):
            inv=frappe.get_doc(dt,b2[key])
            print(label+" DOCSTATUS:",inv.docstatus,flush=True)
            print(label+" OUTSTANDING:",format(float(inv.outstanding_amount or 0),".2f"),flush=True)
            print(label+" CORRECTION NOTES:",db.count(dt,{"return_against":inv.name}),flush=True)
            need(inv.docstatus==1 and _integer(inv.outstanding_amount,100)==25000
                 and not db.count(dt,{"return_against":inv.name}),"Original invoice changed")
        count=db.count("CCPC Billing Correction Request",{"billing_batch":batch.name})
        print("PERSISTED CORRECTION REQUESTS:",count,flush=True)
        need(not count and actual==prior,"Correction rollback not exact")
        assert_queue_held()
        print("B3 ROLLBACK DIAGNOSTIC: PASS",flush=True)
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
