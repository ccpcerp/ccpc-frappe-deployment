"""Read-only persisted posting state after B2 stopped at NATIVE_POSTING."""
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

    for f in ("STAGE_B2_ATTEMPT","STAGE_B2_RETRY_ATTEMPT","stage-b2-retry-private.log"):
        x=ROOT/f
        need(x.is_file() and not x.is_symlink() and x.stat().st_uid==os.getuid()
             and not x.stat().st_mode&0o077,"Unsafe prior receipt")
    lines=(ROOT/"stage-b2-retry-private.log").read_text(errors="replace").splitlines()
    need("SECOND INVOICE FAILURE ATOMIC ROLLBACK: PASS" in lines and
         "STAGE B2 STOP AT: NATIVE_POSTING" in lines and
         not (ROOT/"STAGE_B2_PASS").exists(),"Unexpected stop state")
    allowed={"Posting response mismatch","Reciprocal links mismatch","Invoice amount or scope mismatch",
             "Invoice line mismatch","Posted approval evidence changed","Invoice GL reconciliation mismatch",
             "Invoice Payment Ledger reconciliation mismatch","Held contact queue changed",
             "Unexpected pending queue inventory","Unexpected protected table change",
             "Historical records changed","Unexpected total ledger additions","Background workers not held"}
    for line in lines:
        if line.startswith("STOP: "):
            reason=line[6:]
            print("FAILURE REASON:",reason if reason in allowed or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",reason) else "UNCLASSIFIED",flush=True)
    cmd=D+("exec","-i","--user","frappe","-e","CCPC_STAGE_B_APP="+ids["app"][:12],
           "-e","CCPC_STAGE_B_DB="+ids["db"][:12],"-w",BENCH+"/sites",ids["app"],
           BENCH+"/env/bin/python","-B","-","inside")
    q=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=90)
    guard()
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 _-]+: (?:PASS|FAIL|HOLD|APPROVED|INVOICED|OTHER|[0-9]+|-?[0-9]+\.[0-9]{2})",line):
            print(line,flush=True)
    need(q.returncode==0 and b"POSTING DIAGNOSTIC: PASS" in q.stdout.splitlines(),"Read-only posting diagnostic stopped")

def inside():
    import frappe
    from rq import Queue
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
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
             {"ccpc_intercompany_ui_review_pairs":PAIR},"Financial scope changed")
        frappe.connect()
        db=frappe.db
        need(tuple(db.sql("SELECT DATABASE(), @@hostname")[0])==(conf.db_name,os.environ["CCPC_STAGE_B_DB"])
             and os.environ["CCPC_STAGE_B_DB"]!="f361205a1cd6","Wrong DB")
        conn=get_redis_conn()
        need(conn.ping(),"Redis unavailable")
        print("REGISTERED WORKERS:",conn.scard("rq:workers"),flush=True)
        print("QUEUED JOBS:",sum(q.count for q in Queue.all(connection=conn)),flush=True)
        p=Path("../.ccpc-stage-b1.json")
        need(p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077,"Unsafe B1 state")
        state=json.loads(p.read_text())
        need(set(state)=={"batch","month","voucher","slip","material","recharge","uom","amount_cents","maker"} and state["amount_cents"]==25000,"B1 state mismatch")
        print("B2 COMPLETION STATE ABSENT:", "PASS" if not Path("../.ccpc-stage-b2.json").exists() else "FAIL",flush=True)
        batch=frappe.get_doc("Intercompany Material Billing Batch",state["batch"])
        need(batch.owner==state["maker"] and (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER)
             and len(batch.items)==1 and _integer(batch.total_amount,100)==25000,"B1 batch identity mismatch")
        print("BATCH STATUS:",batch.status.upper() if batch.status in ("Approved","Invoiced") else "OTHER",flush=True)
        print("APPROVAL EVIDENCE:", "PASS" if batch.approved_by and batch.approved_by!=batch.owner and re.fullmatch("[0-9a-f]{64}",batch.review_approval_digest or "") else "FAIL",flush=True)
        need(batch.sales_invoice and batch.purchase_invoice,"Missing invoice pair")
        sales=frappe.get_doc("Sales Invoice",batch.sales_invoice)
        purchase=frappe.get_doc("Purchase Invoice",batch.purchase_invoice)
        print("RECIPROCAL LINKS:", "PASS" if sales.inter_company_invoice_reference==purchase.name and purchase.inter_company_invoice_reference==sales.name else "FAIL",flush=True)
        for label,inv,company in (("SALES",sales,ISSUER),("PURCHASE",purchase,BUYER)):
            need(inv.company==company and inv.currency=="PHP" and not inv.update_stock and
                 len(inv.items)==1 and inv.items[0].item_code==state["recharge"] and _integer(inv.grand_total,100)==25000,"Invoice identity mismatch")
            print(label+" DOCSTATUS:",inv.docstatus,flush=True)
            print(label+" OUTSTANDING:",format(float(inv.outstanding_amount or 0),".2f"),flush=True)
            gl=db.sql("SELECT debit,credit,is_cancelled FROM `tabGL Entry` WHERE voucher_type=%s AND voucher_no=%s",(inv.doctype,inv.name),as_dict=True)
            ple=db.sql("SELECT amount,delinked FROM `tabPayment Ledger Entry` WHERE voucher_type=%s AND voucher_no=%s",(inv.doctype,inv.name),as_dict=True)
            print(label+" GL ROWS:",len(gl),flush=True)
            print(label+" ACTIVE GL DEBIT:",format(sum(_integer(g.debit,100) for g in gl if not g.is_cancelled)/100,".2f"),flush=True)
            print(label+" ACTIVE GL CREDIT:",format(sum(_integer(g.credit,100) for g in gl if not g.is_cancelled)/100,".2f"),flush=True)
            print(label+" PAYMENT LEDGER ROWS:",len(ple),flush=True)
            print(label+" ACTIVE PAYMENT LEDGER:",format(sum(_integer(g.amount,100) for g in ple if not g.delinked)/100,".2f"),flush=True)
            print(label+" STOCK LEDGER ROWS:",db.count("Stock Ledger Entry",{"voucher_type":inv.doctype,"voucher_no":inv.name}),flush=True)
        print("POSTING DIAGNOSTIC: PASS",flush=True)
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
