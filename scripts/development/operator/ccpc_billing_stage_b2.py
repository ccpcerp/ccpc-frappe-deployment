"""Stage B2: private synthetic monthly approval and atomic paired native invoices.
Reuse accepted B1 only. No persistent configuration or real clock changes.
Zero-tax test only, no business tax authorization. One guarded retry after known admission stop.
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
    # Preserve the original attempt and require its exact known failure.
    for f in ("STAGE_B2_ATTEMPT","stage-b2-private.log"):
        x=ROOT/f
        need(x.is_file() and not x.is_symlink() and x.stat().st_uid==os.getuid()
             and not x.stat().st_mode&0o077,"Missing or unsafe prior B2 receipt")
    original_log=(ROOT/"stage-b2-private.log").read_text(errors="replace").splitlines()
    need("STAGE B2 STOP AT: ADMISSION" in original_log and
         "STOP: Background not held" in original_log and
         "B1 DRAFT AND FROZEN SOURCE: PASS" not in original_log and
         "STAGE B2: PASS" not in original_log,"Unexpected original B2 stop")
    need(not (ROOT/"STAGE_B2_PASS").exists(),"Stage B2 already accepted")
    os.umask(0o077)
    with (ROOT/"STAGE_B2_RETRY_ATTEMPT").open("x") as marker:
        marker.write("One guarded retry after contact-job admission stop. Preserve on failure.\n")
        marker.flush()
        os.fsync(marker.fileno())
    cmd=D+("exec","-i","--user","frappe","-e","FRAPPE_STREAM_LOGGING=1",
           "-e","CCPC_STAGE_B_APP="+ids["app"][:12],"-e","CCPC_STAGE_B_DB="+ids["db"][:12],
           "-w",BENCH+"/sites",ids["app"],BENCH+"/env/bin/python","-B","-","inside")
    with (ROOT/"stage-b2-retry-private.log").open("xb") as log:
        q=subprocess.run(cmd,input=Path(__file__).read_bytes(),stdout=log,stderr=log,timeout=240)
    guard()
    report=(ROOT/"stage-b2-retry-private.log").read_text(errors="replace")
    for line in report.splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:[0-9]+|PASS|HOLD|TRUE|FALSE)",line) or re.fullmatch(r"STAGE B2 STOP AT: [A-Z_]+",line):
            print(line,flush=True)
    need(q.returncode==0 and "STAGE B2: PASS" in report.splitlines(),"Stage B2 stopped; preserve private log and partial fixture")
    (ROOT/"STAGE_B2_PASS").write_text("Synthetic paired invoices accepted; correction not run.\n")
    print("PRIVATE STAGE B2: PASS",flush=True)

def inside():
    os.umask(0o077)
    import frappe
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from rq import Queue
    from rq.job import Job
    from frappe.utils.background_jobs import get_redis_conn
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from ccpcerp.ccpc_erp import intercompany_batch_approval as approval
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp import intercompany_invoice_posting as posting
    from ccpcerp.ccpc_erp.linked_return_source import _integer
    from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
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
        config_paths=(Path("common_site_config.json"),Path(SITE)/"site_config.json")
        saved_config=[x.read_bytes() for x in config_paths]
        path=Path("../.ccpc-stage-b1.json")
        need(path.is_file() and not path.is_symlink() and not path.stat().st_mode&0o077
             and path.stat().st_uid==os.getuid(),"Missing private B1 state")
        state=json.loads(path.read_text())
        need(set(state)=={"batch","month","voucher","slip","material","recharge","uom","amount_cents","maker"}
             and state["amount_cents"]==25000,"B1 state mismatch")
        need(not Path("../.ccpc-stage-b2.json").exists(),"Existing B2 state")
        dt="Intercompany Material Billing Batch"
        name=state["batch"]
        maker=state["maker"]
        frappe.set_user("Administrator")
        batch=frappe.get_doc(dt,name)
        need(batch.status=="Draft" and batch.docstatus==0 and batch.owner==maker
             and (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER)
             and str(batch.billing_month)==state["month"] and len(batch.items)==1
             and not any(batch.get(k) for k in ("approved_by","review_approval_digest","sales_invoice","purchase_invoice"))
             and _integer(batch.total_amount,100)==25000,"B1 draft mismatch")
        row=batch.items[0]
        need(row.stock_entry==state["voucher"] and row.withdrawal_slip==state["slip"]
             and row.item_code==state["material"] and row.stock_uom==state["uom"]
             and _integer(row.quantity,1000)==2000 and _integer(row.frozen_basic_rate,100)==12500
             and _integer(row.frozen_basic_amount,100)==25000,"B1 frozen row mismatch")
        need(db.get_value("Item",state["material"],"item_name")=="Synthetic isolated billing material"
             and db.get_value("Item",state["recharge"],"item_name")=="Synthetic isolated material recharge",
             "B1 synthetic Item labels mismatch")
        need(db.get_value("Stock Entry",state["voucher"],"docstatus")==1,"B1 voucher not submitted")
        after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),datetime.min.time()).replace(hour=9)
        need(getdate(approval.now_datetime())<=getdate(batch.period_end),"Actual open-month guard requires open period")
        need(getdate(batch.period_end)>=getdate(),"Real calendar already passed test period")
        print("B1 DRAFT AND FROZEN SOURCE: PASS",flush=True)
        stage="CHECKER_SELECTION"
        def admin():
            db.rollback()
            frappe.set_user("Administrator")
            db.rollback()
        checkers=db.sql("""SELECT DISTINCT u.name FROM tabUser u JOIN `tabHas Role` r ON r.parent=u.name
              WHERE u.enabled=1 AND u.user_type='System User' AND r.parenttype='User'
              AND r.parentfield='roles' AND r.role='Finance Controller' ORDER BY u.name""",pluck=True)
        db.rollback()
        conf["ccpc_intercompany_recharge_review_item"]=state["recharge"]
        checker=None
        for candidate in checkers:
            if candidate.casefold() in ("administrator","guest",maker.casefold()):
                continue
            frappe.set_user(candidate)
            try:
                if api.list_billing_pairs("checker")!=[dict(issuing=ISSUER,requesting=BUYER)]:
                    continue
                doc=frappe.get_doc(dt,name)
                a=drafts._defaults(doc,ISSUER)
                z=drafts._defaults(doc,BUYER)
                drafts._party(doc,"Customer",BUYER,ISSUER,a.receivable_account)
                drafts._party(doc,"Supplier",ISSUER,BUYER,z.payable_account)
                need(drafts._recharge_item(doc)=={state["uom"]:state["recharge"]},"Recharge map mismatch")
                checker=candidate
                break
            except (frappe.PermissionError,frappe.ValidationError,ReturnPolicyError):
                pass
            finally:
                admin()
        need(checker is not None,"No distinct eligible Finance checker for actual masters")
        print("DISTINCT FINANCE CHECKER AND NATIVE MASTERS: PASS",flush=True)
        tables=("User","Has Role","User Permission","Company","Department","Account","Cost Center",
            "Item","Warehouse","Customer","Supplier","Party Account","Allowed To Transact With",
            "Withdrawal Slip","Withdrawal Slip Item","Stock Entry","Stock Entry Detail","Stock Ledger Entry",
            "GL Entry","Bin",dt,"Intercompany Material Billing Item","CCPC Billing Correction Request",
            "Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item","Payment Ledger Entry",
            "Payment Entry","Journal Entry","Equipment Registry","CCPC Expense Mapping Scope",
            "CCPC Expense Mapping Revision","CCPC Center Mapping Scope","CCPC Center Mapping Revision",
            "CCPC Accounting Mapping Decision","CCPC Mapping Decision Use","CCPC Mapping Retirement Event",
            "Sales Taxes and Charges","Purchase Taxes and Charges")
        def snapshot():
            assert_queue_held()
            return {t:{row["name"]:hashlib.sha256(json.dumps(row,default=str,sort_keys=True,
                separators=(",",":")).encode()).hexdigest() for row in db.sql(
                "SELECT * FROM `tab"+t+"` ORDER BY name",as_dict=True)} for t in tables}
        before=snapshot()
        db.rollback()
        def unchanged(a,z,except_tables=()):
            need(all(a[t]==z[t] for t in tables if t not in except_tables),"Unexpected protected table change")
        def preserve(a,z,except_rows):
            need(all(z[t].get(n)==digest for t,rows in a.items() for n,digest in rows.items()
                if n not in except_rows.get(t,set())),"Historical records changed")
        def denied(fn,actor,kind,reason,baseline):
            frappe.set_user(actor)
            try:
                fn()
            except kind as exc:
                need(reason.lower() in str(exc).lower(),"Unexpected denial reason")
            else:
                raise Stop("Invalid operation accepted")
            finally:
                admin()
            need(snapshot()==baseline,"Denied operation changed records")
            db.rollback()
        prep="ccpc_intercompany_batch_review_pairs"
        approve="ccpc_intercompany_approval_review_pairs"
        draft="ccpc_intercompany_invoice_draft_review_pairs"
        post="ccpc_intercompany_invoice_post_review_pairs"
        conf[prep]=PAIR
        stage="OPEN_MONTH_DENIAL"
        denied(lambda:api.approve_batch(name),checker,frappe.PermissionError,"approval review is disabled",before)
        conf[approve]=PAIR
        denied(lambda:api.approve_batch(name),checker,frappe.ValidationError,"month must end",before)
        print("REAL OPEN MONTH AND DISABLED APPROVAL REFUSAL: PASS",flush=True)
        # Simulate service validation clock only, not OS, DB or posting dates.
        # Existing service assigns period_end as invoice posting date.
        with patch.object(approval,"now_datetime",return_value=after_close), patch.object(drafts,"now_datetime",return_value=after_close):
            stage="APPROVAL"
            frappe.set_user(checker)
            try:
                need(api.approve_batch(name)==dict(name=name,status="Approved"),"Approval response mismatch")
                db.commit()
            finally:
                admin()
            approved=frappe.get_doc(dt,name)
            need(approved.status=="Approved" and approved.owner==maker and approved.approved_by==checker
                 and approved.finalized_by==checker and getdate(approved.approved_on)==getdate(after_close)
                 and re.fullmatch("[0-9a-f]{64}",approved.review_approval_digest or "")
                 and not approved.sales_invoice and not approved.purchase_invoice,"Approval evidence mismatch")
            after_approval=snapshot()
            unchanged(before,after_approval,(dt,))
            preserve(before,after_approval,{dt:{name}})
            db.rollback()
            denied(lambda:api.approve_batch(name),checker,frappe.ValidationError,"Only a controlled Draft",after_approval)
            print("SIMULATED CLOSED MONTH INDEPENDENT APPROVAL: PASS",flush=True)
            stage="DRAFT_PAIR"
            denied(lambda:api.create_invoice_drafts(name),checker,frappe.PermissionError,"draft review is disabled",after_approval)
            conf[draft]=PAIR
            frappe.set_user(checker)
            try:
                pair=api.create_invoice_drafts(name)
                db.commit()
            finally:
                admin()
            sales_name,purchase_name=pair["sales_invoice"],pair["purchase_invoice"]
            need(sales_name not in before["Sales Invoice"] and purchase_name not in before["Purchase Invoice"],
                 "Existing invoice reused")
            def invoices(status):
                sales=frappe.get_doc("Sales Invoice",sales_name)
                purchase=frappe.get_doc("Purchase Invoice",purchase_name)
                hdr=frappe.get_doc(dt,name)
                need(hdr.sales_invoice==sales.name and hdr.purchase_invoice==purchase.name
                     and sales.inter_company_invoice_reference==purchase.name
                     and purchase.inter_company_invoice_reference==sales.name,"Reciprocal links mismatch")
                for inv,company in ((sales,ISSUER),(purchase,BUYER)):
                    need(inv.docstatus==status and inv.company==company and inv.currency=="PHP"
                         and not inv.update_stock and not inv.taxes and not inv.is_return
                         and len(inv.items)==1 and _integer(inv.grand_total,100)==25000
                         and getdate(inv.posting_date)==getdate(batch.period_end),"Invoice amount or scope mismatch")
                    line=inv.items[0]
                    need(line.item_code==state["recharge"] and line.uom==state["uom"]
                         and _integer(line.qty,1000)==2000 and _integer(line.rate,100)==12500
                         and _integer(line.net_amount,100)==25000,"Invoice line mismatch")
                return sales,purchase
            invoices(0)
            after_drafts=snapshot()
            invoice_tables=("Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item")
            unchanged(after_approval,after_drafts,(dt,)+invoice_tables)
            preserve(before,after_drafts,{dt:{name}})
            need(all(len(after_drafts[t])-len(before[t])==1 for t in invoice_tables),"Unexpected invoice row count")
            db.rollback()
            denied(lambda:api.create_invoice_drafts(name),checker,frappe.ValidationError,"Paired invoices already exist",after_drafts)
            print("EXACT NONSTOCK ZERO TAX INVOICE DRAFT PAIR: PASS",flush=True)
            stage="POSTING_ROLLBACK"
            denied(lambda:api.post_invoices(name),checker,frappe.PermissionError,"posting review is disabled",after_drafts)
            conf[post]=PAIR
            original=posting._native_submit
            def fail_second(doc,b):
                if doc.doctype=="Purchase Invoice":
                    need(db.get_value("Sales Invoice",sales_name,"docstatus")==1
                         and db.count("GL Entry",{"voucher_type":"Sales Invoice","voucher_no":sales_name,
                            "is_cancelled":0})>0,"First native submission not observed")
                    raise RuntimeError("Isolated second submission failure")
                return original(doc,b)
            frappe.set_user(checker)
            try:
                with patch.object(posting,"_native_submit",side_effect=fail_second):
                    try:
                        api.post_invoices(name)
                    except RuntimeError as exc:
                        need(str(exc)=="Isolated second submission failure","Unexpected posting failure")
                    else:
                        raise Stop("Injected second submission failure not observed")
                # Verify service savepoint before caller rollback, not just
                # transaction cleanup. Preserve all protected row values.
                need(snapshot()==after_drafts,"Native posting savepoint did not restore records")
            finally:
                admin()
            need(snapshot()==after_drafts,"Failed posting changed committed records")
            db.rollback()
            print("SECOND INVOICE FAILURE ATOMIC ROLLBACK: PASS",flush=True)
            stage="NATIVE_POSTING"
            frappe.set_user(checker)
            try:
                need(api.post_invoices(name)==pair,"Posting response mismatch")
                db.commit()
            finally:
                admin()
            sales,purchase=invoices(1)
            posted=frappe.get_doc(dt,name)
            need(posted.status=="Invoiced" and posted.review_approval_digest==approved.review_approval_digest,
                 "Posted approval evidence changed")
            for inv in (sales,purchase):
                gl=db.sql("SELECT company,debit,credit FROM `tabGL Entry` WHERE voucher_type=%s AND voucher_no=%s AND is_cancelled=0",
                    (inv.doctype,inv.name),as_dict=True)
                ple=db.sql("SELECT company,amount,delinked,account_type FROM `tabPayment Ledger Entry` WHERE voucher_type=%s AND voucher_no=%s",
                    (inv.doctype,inv.name),as_dict=True)
                need(len(gl)==2 and all(g.company==inv.company for g in gl)
                     and sum(_integer(g.debit,100) for g in gl)==sum(_integer(g.credit,100) for g in gl)==25000,
                     "Invoice GL reconciliation mismatch")
                need(len(ple)==1 and ple[0].company==inv.company and not ple[0].delinked
                     and ple[0].account_type==("Receivable" if inv.doctype=="Sales Invoice" else "Payable")
                     and _integer(ple[0].amount,100)==_integer(inv.outstanding_amount,100)==25000,
                     "Invoice Payment Ledger reconciliation mismatch")
            final=snapshot()
            unchanged(before,final,(dt,)+invoice_tables+("GL Entry","Payment Ledger Entry"))
            preserve(before,final,{dt:{name}})
            need(len(final["GL Entry"])-len(before["GL Entry"])==4
                 and len(final["Payment Ledger Entry"])-len(before["Payment Ledger Entry"])==2,
                 "Unexpected total ledger additions")
            db.rollback()
            print("PAIRED NATIVE INVOICE POSTING: PASS",flush=True)
            print("EXACT FOUR GL AND TWO PAYMENT LEDGER ENTRIES: PASS",flush=True)
            print("BILLING STOCK LEDGER AND BIN UNCHANGED: PASS",flush=True)
            stage="DUPLICATE_POST"
            denied(lambda:api.post_invoices(name),checker,frappe.ValidationError,"Approved batch",final)
            print("DUPLICATE POSTING REFUSAL: PASS",flush=True)
        for k in (prep,approve,draft,post,"ccpc_intercompany_recharge_review_item"):
            conf.pop(k,None)
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==ui
             and [x.read_bytes() for x in config_paths]==saved_config,"Billing config changed")
        assert_queue_held()
        print("ORIGINAL CONTACT JOBS AND WORKER HOLD PRESERVED: PASS",flush=True)
        db.rollback()
        state.update(checker=checker,sales_invoice=sales_name,purchase_invoice=purchase_name,
                     simulated_close=after_close.isoformat())
        with Path("../.ccpc-stage-b2.json").open("x") as out:
            json.dump(state,out)
        print("HISTORICAL RECORDS AND CONFIGURATION PRESERVED: PASS",flush=True)
        print("STAGE B2: PASS",flush=True)
    except Exception:
        print("STAGE B2 STOP AT: "+stage,flush=True)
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
