"""Stage B1: one synthetic native issue and monthly Draft in the accepted private lab.
Never changes live permissions, signed Finance evidence, clocks or persistent opt-ins.
One explicitly reviewed retry after the first Item identity failure, only if
no partial fixture persists. Preserve original attempt and log. No invoice posting.
"""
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
    # Re-admit exactly the observed first failure; never delete its evidence.
    for f in ("STAGE_B1_ATTEMPT","stage-b1-private.log"):
        x=ROOT/f
        need(x.is_file() and not x.is_symlink() and x.stat().st_uid==os.getuid()
             and not x.stat().st_mode&0o077,"Missing original attempt evidence")
    prior=(ROOT/"stage-b1-private.log").read_text(errors="replace").splitlines()
    need("STAGE B1 STOP AT: SYNTHETIC_MASTERS" in prior and
         "STOP: Synthetic Item identity mismatch" in prior and
         "ISOLATED TEST ACTORS AND MATCHING RECHARGE: PASS" not in prior and
         not (ROOT/"STAGE_B1_PASS").exists(),"Original attempt not eligible for reviewed retry")
    os.umask(0o077)
    with (ROOT/"STAGE_B1_NAMING_RETRY_ATTEMPT").open("x") as marker:
        marker.write("One reviewed naming-compatible retry. Preserve on failure.\n")
        marker.flush()
        os.fsync(marker.fileno())
    cmd=D+("exec","-i","--user","frappe","-e","FRAPPE_STREAM_LOGGING=1",
           "-e","CCPC_STAGE_B_APP="+ids["app"][:12],"-e","CCPC_STAGE_B_DB="+ids["db"][:12],
           "-w",BENCH+"/sites",ids["app"],BENCH+"/env/bin/python","-B","-","inside")
    with (ROOT/"stage-b1-naming-retry-private.log").open("xb") as log:
        q=subprocess.run(cmd,input=Path(__file__).read_bytes(),stdout=log,stderr=log,timeout=240)
    guard()
    report=(ROOT/"stage-b1-naming-retry-private.log").read_text(errors="replace")
    for line in report.splitlines():
        if re.fullmatch(r"[A-Z][A-Z /_-]+: (?:[0-9]+|PASS|HOLD|TRUE|FALSE)",line) or re.fullmatch(r"STAGE B1 STOP AT: [A-Z_]+",line):
            print(line,flush=True)
    need(q.returncode==0 and "STAGE B1: PASS" in report.splitlines(),"Stage B1 stopped; preserve private log and partial fixture")
    (ROOT/"STAGE_B1_PASS").write_text("Synthetic issue and monthly Draft accepted; invoices not posted.\n")
    print("PRIVATE STAGE B1: PASS",flush=True)

def validate_inserted_item(row, *, label, group, uom, is_stock, original_names):
    """Accept native assigned Item code, never an old identity or wrong UOM."""
    need(bool(row) and isinstance(row.get("name"),str) and bool(row["name"].strip())
         and row["name"]==row.get("item_code") and row["name"] not in original_names,
         "Native Item identity mismatch")
    need(row.get("item_name")==label and row.get("item_group")==group and row.get("stock_uom")==uom
         and row.get("is_stock_item")==int(is_stock) and not any(row.get(k) for k in
         ("disabled","is_fixed_asset","has_serial_no","has_batch_no")),"Native Item attributes mismatch")
    if is_stock:
        need(row.get("valuation_method")=="Moving Average","Native Item valuation mismatch")
    else:
        need(row.get("is_sales_item")==1 and row.get("is_purchase_item")==1,
             "Native recharge sales/purchase eligibility mismatch")
    return row["name"]


def inside():
    os.umask(0o077)
    import frappe
    from frappe.model.workflow import apply_workflow
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip
    from ccpcerp.ccpc_erp.linked_return_source import _integer
    from frappe.utils import get_last_day
    from frappe.utils import now_datetime, getdate, get_first_day
    from rq import Worker,Queue
    from frappe.utils.background_jobs import get_redis_conn
    from ccpcerp.ccpc_erp import bc_issue_runtime as rt
    from ccpcerp.ccpc_erp.bc_mapping_policy import MappingPolicyError,is_effective_after_approval
    need(socket.gethostname()==os.environ["CCPC_STAGE_B_APP"],"Wrong app")
    frappe.init(site=SITE,sites_path=".")
    stage="ADMISSION"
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
        stage="FIXTURE_SELECTION"
        month=get_first_day(getdate())
        end=get_last_day(month)
        need(not db.count("Intercompany Material Billing Batch",{
             "issuing_company":ISSUER,"requesting_company":BUYER,"billing_month":month}),
             "Existing monthly batch")
        need(not db.sql("""SELECT s.name FROM `tabStock Entry` s JOIN `tabWithdrawal Slip` w
            ON s.withdrawal_slip=w.name WHERE s.docstatus=1 AND s.purpose='Material Issue'
            AND s.company=%s AND w.requesting_company=%s AND s.posting_date BETWEEN %s AND %s LIMIT 1""",
            (ISSUER,BUYER,month,end)), "Existing monthly source")
        need(len(valid_groups)==1 and bool(valid_deps),"Signed mapping candidates missing or ambiguous")
        group=next(iter(valid_groups))
        dep=sorted(valid_deps)[0]
        need(db.exists("Item Group",{"name":group,"is_group":0}),"Source group is not a leaf")
        materials=db.sql("""SELECT name,stock_uom FROM tabItem
            WHERE item_group=%s AND disabled=0 AND is_stock_item=1 AND is_fixed_asset=0
            AND has_serial_no=0 AND has_batch_no=0 AND valuation_method='Moving Average'
            ORDER BY name""",(group,))
        need(bool(materials),"No eligible source UOM")
        uom=sorted({u for _,u in materials},key=lambda u:(u!="Nos",u))[0]
        buyer_deps=frappe.get_all("Department",filters={"company":BUYER,"disabled":0,"is_group":0},pluck="name",order_by="name")
        need(bool(buyer_deps),"Missing requesting Department")
        buyer_dep=buyer_deps[0]
        def section(d,c):
            rows=frappe.get_all("CCPC Section",filters={"department":d,"company":c,"disabled":0},pluck="name",order_by="name")
            return rows[0] if rows else None
        buyer_sec,iss_sec=section(buyer_dep,BUYER),section(dep,ISSUER)
        warehouses=frappe.get_all("Warehouse",filters={"company":ISSUER,"is_group":0,"disabled":0},
             fields=["name","warehouse_name"],order_by="name")
        need(bool(warehouses),"Missing source warehouse")
        wh=sorted(warehouses,key=lambda x:(x.warehouse_name!="Warehouse 1",x.name))[0].name
        center=db.get_value("Company",ISSUER,"cost_center")
        account=db.get_value("Company",ISSUER,"stock_adjustment_account")
        need(center and account,"Missing receipt defaults")
        cm=rt._master("Cost Center",center)
        am=rt._master("Account",account)
        need(cm.company==am.company==ISSUER and not any((cm.is_group,cm.disabled,am.is_group,am.disabled))
             and am.root_type=="Expense","Invalid receipt defaults")
        # Pick a real already-authorized billing preparer, not a Stockroom user.
        makers=db.sql("""SELECT DISTINCT u.name FROM tabUser u JOIN `tabHas Role` r ON r.parent=u.name
            WHERE u.enabled=1 AND u.user_type='System User' AND r.parenttype='User'
            AND r.parentfield='roles' AND r.role='CCPC Billing Preparer' ORDER BY u.name""",pluck=True)
        grants={}
        for u,c in db.sql("""SELECT user,for_value FROM `tabUser Permission` WHERE allow='Company'
            AND apply_to_all_doctypes=1 AND IFNULL(applicable_for,'')=''"""):
            grants.setdefault(u,set()).add(c)
        eligible_makers=[u for u in makers if u.casefold() not in ("administrator","guest")
            and {ISSUER,BUYER}<=grants.get(u,set()) and "Stockroom Personnel" not in frappe.get_roles(u)]
        need(bool(eligible_makers),"Missing billing preparer")
        maker=eligible_makers[0]
        requestor="ccpc-lab-3koovo9v-request@example.invalid"
        issuer="ccpc-lab-3koovo9v-issuer@example.invalid"
        material="CCPC-LAB-3KOOVO9V-MATERIAL"
        recharge="CCPC-LAB-3KOOVO9V-RECHARGE"
        material_label="Synthetic isolated billing material"
        recharge_label="Synthetic isolated material recharge"
        # Native naming can replace the requested codes. Search both exact
        # labels and requested codes, not just the primary key.
        need(not db.sql("SELECT name FROM tabItem WHERE name IN (%s,%s) OR item_code IN (%s,%s) "
            "OR item_name IN (%s,%s) LIMIT 1",(material,recharge,material,recharge,material_label,recharge_label)),
            "Prior synthetic Items retained; HOLD")
        for actor in (requestor,issuer):
            need(not db.exists("User",actor)
                 and not db.exists("User Permission",{"user":actor})
                 and not db.exists("Has Role",{"parenttype":"User","parent":actor})
                 and not db.sql("SELECT name FROM `__Auth` WHERE doctype='User' AND name=%s LIMIT 1",(actor,)),
                 "Prior synthetic actor or grants retained; HOLD")
            need(not db.exists("Withdrawal Slip",{"owner":actor}),"Prior synthetic slip retained; HOLD")
        need(not Path("../.ccpc-stage-b1.json").exists(),"Prior completion state retained; HOLD")
        print("PRIOR SYNTHETIC FIXTURE ABSENCE: PASS",flush=True)
        # Preserve original rows, allow only newly inserted records. No direct
        # edits to existing master/transaction/approval rows are authorized.
        tables=("User","Has Role","User Permission","Company","Department","Account","Cost Center",
            "Item","Warehouse","Customer","Supplier","Party Account","Allowed To Transact With",
            "Withdrawal Slip","Withdrawal Slip Item","Stock Entry","Stock Entry Detail","Stock Ledger Entry",
            "GL Entry","Bin","Intercompany Material Billing Batch","Intercompany Material Billing Item",
            "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item","Purchase Invoice",
            "Purchase Invoice Item","Payment Ledger Entry","Payment Entry","Journal Entry","Equipment Registry",
            "CCPC Expense Mapping Scope","CCPC Expense Mapping Revision","CCPC Center Mapping Scope",
            "CCPC Center Mapping Revision","CCPC Accounting Mapping Decision","CCPC Mapping Decision Use",
            "CCPC Mapping Retirement Event")
        def snapshot():
            return {dt:{row["name"]:hashlib.sha256(json.dumps(row,default=str,sort_keys=True,
                separators=(",",":")).encode()).hexdigest() for row in db.sql(
                "SELECT * FROM `tab"+dt+"` ORDER BY name",as_dict=True)} for dt in tables}
        def verify_original(before,after):
            need(all(after[dt].get(name)==digest for dt,rows in before.items()
                     for name,digest in rows.items()),"Historical records changed")
        def unchanged(before,after,dts):
            need(all(before[dt]==after[dt] for dt in dts),"Unexpected transaction side effects")
        def admin():
            db.rollback()
            frappe.set_user("Administrator")
            db.rollback()
        frappe.set_user("Administrator")
        before=snapshot()
        db.rollback()
        print("SIGNED SOURCE AND FIXTURE SELECTION: PASS",flush=True)
        stage="SYNTHETIC_MASTERS"
        # Two synthetic test identities, no grants to existing employees.
        # No password reset; no welcome email; internal network and idle app.
        for email,roles in ((requestor,("Stockroom Personnel","Withdrawal Slip Requestor")),
                            (issuer,("Stockroom Personnel",))):
            frappe.get_doc(dict(doctype="User",email=email,first_name="Synthetic isolated billing actor",
                enabled=1,user_type="System User",send_welcome_email=0,
                roles=[dict(role=x) for x in roles])).insert()
            for c in (ISSUER,BUYER):
                frappe.get_doc(dict(doctype="User Permission",user=email,allow="Company",
                    for_value=c,apply_to_all_doctypes=1)).insert()
        stock=frappe.get_doc(dict(doctype="Item",item_code=material,item_name=material_label,
            item_group=group,stock_uom=uom,is_stock_item=1,valuation_method="Moving Average")).insert()
        service=frappe.get_doc(dict(doctype="Item",item_code=recharge,item_name=recharge_label,
            item_group=group,stock_uom=uom,is_stock_item=0,is_fixed_asset=0,is_sales_item=1,is_purchase_item=1)).insert()
        # Do not change Stock Settings, metadata, naming series or Item codes.
        # Resolve the persisted native identities and verify all actual fields.
        fields=["name","item_code","item_name","item_group","stock_uom","is_stock_item",
                "disabled","is_fixed_asset","has_serial_no","has_batch_no",
                "valuation_method","is_sales_item","is_purchase_item"]
        requested=(material,recharge)
        material=validate_inserted_item(db.get_value("Item",stock.name,fields,as_dict=True),
            label=material_label,group=group,uom=uom,is_stock=True,original_names=before["Item"])
        recharge=validate_inserted_item(db.get_value("Item",service.name,fields,as_dict=True),
            label=recharge_label,group=group,uom=uom,is_stock=False,original_names=before["Item"])
        need(material!=recharge,"Synthetic Item identities overlap")
        print("NATIVE ITEM IDENTITIES AND UOM: PASS",flush=True)
        print("NATIVE GENERATED ITEM CODES: "+("TRUE" if (material,recharge)!=requested else "FALSE"),flush=True)
        db.commit()
        print("ISOLATED TEST ACTORS AND MATCHING RECHARGE: PASS",flush=True)
        stage="RECEIPT"
        receipt=frappe.get_doc(dict(doctype="Stock Entry",stock_entry_type="Material Receipt",
            purpose="Material Receipt",company=ISSUER,department=dep,
            items=[dict(item_code=material,t_warehouse=wh,qty=10,basic_rate=125,
                        allow_zero_valuation_rate=0,department=dep,cost_center=center,expense_account=account)]))
        receipt.insert()
        receipt.submit()
        db.commit()
        def balance(qty,cents):
            v=db.get_value("Bin",{"item_code":material,"warehouse":wh},
                ["actual_qty","valuation_rate","stock_value"],as_dict=True)
            need(v and _integer(v.actual_qty,1000)==qty*1000
                 and _integer(v.valuation_rate,100)==12500 and _integer(v.stock_value,100)==cents,
                 "Moving Average balance mismatch")
        balance(10,125000)
        print("SYNTHETIC RECEIPT MOVING AVERAGE: PASS",flush=True)
        stage="WITHDRAWAL_WORKFLOW"
        frappe.set_user(requestor)
        slip=frappe.get_doc(dict(doctype="Withdrawal Slip",requestor="Synthetic billing requester",
            company=ISSUER,requesting_company=BUYER,department=buyer_dep,section=buyer_sec,
            work_for_department=dep,work_for_section=iss_sec,source_warehouse=wh,
            physical_location="Synthetic test only",purpose="Synthetic private billing acceptance",
            ccpc_material_use="Routine Maintenance",items=[dict(item_code=material,requested_qty=2)])).insert()
        need(slip.owner==slip.approving_supervisor==requestor,"Requestor identity mismatch")
        slip=apply_workflow(slip.as_dict(),"Approve & Send to Stockroom")
        need(slip.status=="Approved","Approval workflow mismatch")
        db.commit()
        frappe.set_user(issuer)
        slip=apply_workflow(slip.as_dict(),"Start Review")
        need(slip.status=="Stockroom Review","Review workflow mismatch")
        slip.received_by="Synthetic private receiver"
        slip.save()
        db.commit()
        name=slip.name
        admin()
        print("NATIVE WITHDRAWAL WORKFLOW: PASS",flush=True)
        stage="ISSUE_DENIAL"
        baseline=snapshot()
        db.rollback()
        frappe.set_user(issuer)
        try:
            issue_withdrawal_slip(name)
        except frappe.PermissionError as exc:
            need("disabled for this Company pair" in str(exc),"Unexpected disabled-scope denial")
        else:
            raise Stop("Unconfigured cross-company issue accepted")
        finally:
            admin()
        need(snapshot()==baseline,"Disabled issue changed protected rows")
        db.rollback()
        print("DISABLED ISSUE SCOPE REFUSAL: PASS",flush=True)
        stage="NATIVE_ISSUE"
        conf["ccpc_intercompany_issue_review_pairs"]=PAIR
        frappe.set_user(issuer)
        try:
            result=issue_withdrawal_slip(name)
            need(result["submitted"]==1,"Issue not submitted")
            voucher=result["name"]
            db.commit()
        finally:
            admin()
            conf.pop("ccpc_intercompany_issue_review_pairs",None)
        doc=frappe.get_doc("Stock Entry",voucher)
        need(doc.docstatus==1 and doc.company==ISSUER and doc.withdrawal_slip==name
             and doc.department==dep and len(doc.items)==1,"Issue identity mismatch")
        row=doc.items[0]
        need(row.item_code==material and _integer(row.transfer_qty,1000)==2000
             and _integer(row.basic_rate,100)==12500 and row.ccpc_expense_mapping_revision
             and row.ccpc_center_mapping_revision,"Issue accounting evidence mismatch")
        sle=frappe.get_all("Stock Ledger Entry",filters={"voucher_no":voucher,"is_cancelled":0},
            fields=["actual_qty","stock_value_difference","company"])
        gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":voucher,"is_cancelled":0},
            fields=["company","debit","credit"])
        need(len(sle)==1 and sle[0].company==ISSUER and _integer(sle[0].actual_qty,1000)==-2000
             and _integer(sle[0].stock_value_difference,100)==-25000,"Issue stock ledger mismatch")
        need(bool(gl) and all(g.company==ISSUER for g in gl)
             and sum(_integer(g.debit,100) for g in gl)==sum(_integer(g.credit,100) for g in gl)==25000,
             "Issue GL mismatch")
        balance(8,100000)
        after_issue=snapshot()
        verify_original(before,after_issue)
        unchanged(before,after_issue,("Sales Invoice","Purchase Invoice","Payment Ledger Entry",
                    "Intercompany Material Billing Batch","Intercompany Material Billing Item"))
        need(not db.count("GL Entry",{"company":BUYER,"voucher_no":voucher}),"Unexpected requesting-company GL")
        db.rollback()
        print("NATIVE ISSUE AND EXACT PHP LEDGERS: PASS",flush=True)
        stage="BATCH_DRAFT"
        conf["ccpc_intercompany_batch_review_pairs"]=PAIR
        try:
            frappe.set_user(maker)
            batch=api.prepare_batch(ISSUER,BUYER,str(month))["name"]
            db.commit()
        finally:
            admin()
        batch_doc=frappe.get_doc("Intercompany Material Billing Batch",batch)
        need(batch_doc.status=="Draft" and batch_doc.docstatus==0 and len(batch_doc.items)==1
             and batch_doc.owner==maker and _integer(batch_doc.total_amount,100)==25000
             and batch_doc.items[0].stock_entry_detail==row.name,"Frozen draft mismatch")
        print("MONTHLY DRAFT AND EXACT PHP TOTAL: PASS",flush=True)
        stage="DUPLICATE_BATCH"
        after_batch=snapshot()
        db.rollback()
        frappe.set_user(maker)
        try:
            api.prepare_batch(ISSUER,BUYER,str(month))
        except frappe.ValidationError as exc:
            need("already exists" in str(exc),"Unexpected duplicate denial")
        else:
            raise Stop("Duplicate batch accepted")
        finally:
            admin()
            conf.pop("ccpc_intercompany_batch_review_pairs",None)
        final=snapshot()
        need(final==after_batch,"Duplicate retry changed protected rows")
        verify_original(before,final)
        unchanged(before,final,("CCPC Expense Mapping Scope","CCPC Expense Mapping Revision",
            "CCPC Center Mapping Scope","CCPC Center Mapping Revision","CCPC Accounting Mapping Decision",
            "CCPC Mapping Decision Use","CCPC Mapping Retirement Event"))
        unchanged(after_issue,final,("Stock Entry","Stock Entry Detail","Stock Ledger Entry","GL Entry",
                  "Bin","Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
                  "Payment Ledger Entry","CCPC Billing Correction Request"))
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
             {"ccpc_intercompany_ui_review_pairs":PAIR},"In-process switches not restored")
        db.rollback()
        # Private state for next reviewed Stage B2; no business values printed.
        state=Path("../.ccpc-stage-b1.json")
        with state.open("x") as out:
            json.dump(dict(batch=batch,month=str(month),voucher=voucher,slip=name,material=material,
                           recharge=recharge,uom=uom,amount_cents=25000,maker=maker),out)
        state.chmod(0o600)
        print("DUPLICATE BATCH REFUSAL: PASS",flush=True)
        print("HISTORICAL ROWS PRESERVED: PASS",flush=True)
        print("STAGE B1: PASS",flush=True)
    except Exception:
        print("STAGE B1 STOP AT: "+stage,flush=True)
        raise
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
