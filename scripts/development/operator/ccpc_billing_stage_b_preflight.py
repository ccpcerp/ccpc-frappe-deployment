"""Stage B candidate selection, read-only, existing private billing lab only.

Checks native signed mapping provenance and validity at current site time,
explicit dual-Company stockroom authority, workflow and UOM prerequisites.
No grants, approval creation, test posting, clock changes or config changes.
Print counts only. Candidate counts are not full transaction acceptance.
"""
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
    for f in ("ids.json","STAGE_A_PASS"):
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
    # No copied executable files into the live Bench, no credentials printed.
    cmd=D+("exec","-i","--user","frappe","-e","FRAPPE_STREAM_LOGGING=1",
           "-e","CCPC_STAGE_B_APP="+ids["app"][:12],"-e","CCPC_STAGE_B_DB="+ids["db"][:12],
           "-w",BENCH+"/sites",ids["app"],BENCH+"/env/bin/python","-B","-","inside")
    q=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=120)
    guard()
    # Print only fixed labels and integer counts. Keep unexpected errors private.
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z /_-]+: (?:[0-9]+|PASS|HOLD|TRUE|FALSE)",line):
            print(line,flush=True)
    need(q.returncode==0 and b"STAGE B PREFLIGHT: PASS" in q.stdout,"Stage B preflight stopped")

def inside():
    import frappe
    from frappe.utils import now_datetime, getdate, get_first_day
    from rq import Worker,Queue
    from frappe.utils.background_jobs import get_redis_conn
    from ccpcerp.ccpc_erp import bc_issue_runtime as rt
    from ccpcerp.ccpc_erp.bc_mapping_policy import MappingPolicyError,is_effective_after_approval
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
        need(conn.ping() and not Worker.all(connection=conn)
             and not any(q.count for q in Queue.all(connection=conn)),"Background not held")
        print("LAB DATABASE AND BACKGROUND GUARDS: PASS")
        # The application uses FOR UPDATE for signed mapping reads.
        # Do not open a read-only transaction; roll back all calls.
        roles={}
        for u,r in db.sql("""SELECT u.name,r.role FROM tabUser u JOIN `tabHas Role` r ON r.parent=u.name
              WHERE u.enabled=1 AND u.user_type='System User' AND r.parenttype='User' AND r.parentfield='roles'"""):
            if u.casefold() not in ("administrator","guest"):
                roles.setdefault(u,set()).add(r)
        grants={}
        for u,c in db.sql("""SELECT user,for_value FROM `tabUser Permission`
              WHERE allow='Company' AND apply_to_all_doctypes=1 AND IFNULL(applicable_for,'')=''"""):
            grants.setdefault(u,set()).add(c)
        both={u for u in roles if {ISSUER,BUYER}<=grants.get(u,set())}
        stock={u for u in roles if "Stockroom Personnel" in roles[u]}
        print("NAMED STOCKROOM USERS:",len(stock))
        print("DUAL COMPANY STOCKROOM USERS:",len(stock&both))
        flows=frappe.get_all("Workflow",filters={"document_type":"Withdrawal Slip","is_active":1},pluck="name")
        need(len(flows)==1,"Active Withdrawal Slip workflow mismatch")
        flow=frappe.get_doc("Workflow",flows[0])
        for action,label in (("Approve & Send to Stockroom","PREPARATION WORKFLOW ACTORS"),
                             ("Start Review","STOCKROOM REVIEW ACTORS")):
            allowed={t.allowed for t in flow.transitions if t.action==action}
            need(bool(allowed),"Expected workflow action missing")
            print(label+":",sum(bool(roles[u]&allowed) for u in both))
        posting=rt._utc(now_datetime())
        def eligible(kind,scope_field,scope_value,department_only=False):
            try:
                scope=rt._lock_scope("CCPC "+kind+" Mapping Scope",ISSUER,scope_field,scope_value,
                                     department_only=department_only)
                valid=[]
                for row in rt._lock_revisions("CCPC "+kind+" Mapping Revision",scope):
                    if row.approval_state!="Approved":
                        continue
                    end=rt._effective_mapping_end(kind,ISSUER,scope,row)
                    if not is_effective_after_approval(rt._utc(row.effective_from),end,rt._utc(row.approved_at),posting):
                        continue
                    rt._assert_approval_provenance(row,ISSUER)
                    master=rt._master("Account" if kind=="Expense" else "Cost Center",
                                      row.expense_account if kind=="Expense" else row.cost_center)
                    if master.company==ISSUER and not master.disabled and not master.is_group and (
                        kind=="Center" or master.root_type=="Expense"):
                        valid.append(row)
                return len(valid)==1
            except MappingPolicyError:
                return False
        groups=db.sql("SELECT DISTINCT item_group FROM `tabCCPC Expense Mapping Scope` WHERE company=%s",
                      (ISSUER,),pluck=True)
        deps=db.sql("SELECT DISTINCT beneficiary_department FROM `tabCCPC Center Mapping Scope` WHERE company=%s",
                    (ISSUER,),pluck=True)
        valid_groups={g for g in groups if eligible("Expense","item_group",g)}
        valid_deps={d for d in deps if eligible("Center","beneficiary_department",d,True)
                    and db.exists("Department",{"name":d,"company":ISSUER,"disabled":0,"is_group":0})}
        print("EFFECTIVE SIGNED EXPENSE GROUPS:",len(valid_groups))
        print("EFFECTIVE SIGNED CENTER DEPARTMENTS:",len(valid_deps))
        print("REQUESTING LEAF DEPARTMENTS:",db.count("Department",{"company":BUYER,"disabled":0,"is_group":0}))
        # Items with empty valuation method inherit the ERPNext stock default,
        # not the Company method. Only explicit Moving Average is counted here.
        candidates=db.sql("""SELECT item_group,stock_uom,valuation_method FROM tabItem
              WHERE disabled=0 AND is_stock_item=1 AND is_fixed_asset=0 AND has_serial_no=0 AND has_batch_no=0""")
        material=[r for r in candidates if r[0] in valid_groups and r[2]=="Moving Average"]
        recharge=db.sql("""SELECT stock_uom FROM tabItem WHERE disabled=0 AND is_stock_item=0
              AND is_fixed_asset=0 AND is_sales_item=1 AND is_purchase_item=1
              AND has_serial_no=0 AND has_batch_no=0""",pluck=True)
        matching={r[1] for r in material}&set(recharge)
        print("EXPLICIT MOVING AVERAGE SOURCE ITEMS:",len(material))
        print("MATCHING RECHARGE UOMS:",len(matching))
        print("ISSUER LEAF WAREHOUSES:",db.count("Warehouse",{"company":ISSUER,"is_group":0,"disabled":0}))
        print("CURRENT MONTH BATCHES:",db.count("Intercompany Material Billing Batch",
              {"issuing_company":ISSUER,"requesting_company":BUYER,"billing_month":get_first_day(getdate())}))
        print("STAGE B PREFLIGHT: PASS")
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
