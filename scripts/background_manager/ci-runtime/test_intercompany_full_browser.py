"""Hosted-only native browser and HTTP rehearsal of the populated billing Desk.

No intercepted requests, injected login state or CSRF bypass. The disposable
site configuration is restored byte-for-byte, even on failure.
"""
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import traceback

import frappe
import frappe.app as app
from frappe.utils.password import update_password
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler

SITE="ci-upgrade.localhost"
DB="ci_ccpc_cross_run_upgrade"
assert os.environ.get("GITHUB_ACTIONS")=="true"
assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
state_path,=sys.argv[1:]
assert Path(state_path).resolve().parent==Path(os.environ["RUNNER_TEMP"]).resolve()
state=json.loads(Path(state_path).read_text())
issuer,requester=state["company"],"CI Synthetic Beta"
maker="ci-billing-maker@example.invalid"
checker="ci-billing-checker@example.invalid"
limited="ci-billing-only_issuer@example.invalid"
keys=("ccpc_intercompany_ui_review_pairs","ccpc_intercompany_batch_review_pairs",
      "ccpc_intercompany_approval_review_pairs","ccpc_intercompany_invoice_post_review_pairs",
      "ccpc_intercompany_invoice_draft_review_pairs","ccpc_intercompany_correction_review_pairs",
      "ccpc_intercompany_correction_draft_review_pairs","ccpc_intercompany_correction_post_review_pairs")
config_path=Path(SITE)/"site_config.json"
original_config_bytes=config_path.read_bytes()
config=json.loads(original_config_bytes)
assert config["db_name"]==DB and config["pause_scheduler"] and config["disable_scheduler"]
assert not config.get("ignore_csrf") and not config.get("allowed_referrers")
assert not any(config.get(k) for k in keys)
tables=("Intercompany Material Billing Batch","Intercompany Material Billing Item",
        "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item",
        "Purchase Invoice","Purchase Invoice Item","GL Entry","Payment Ledger Entry",
        "Stock Ledger Entry","Payment Entry","Payment Entry Reference","Journal Entry","Journal Entry Account",
        "Stock Entry","Stock Entry Detail","Bin","Withdrawal Slip","Withdrawal Slip Item",
        "CCPC Material Return","CCPC Material Return Reversal")

def connect():
    frappe.init(SITE,sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==DB
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    assert not frappe.conf.ignore_csrf and not frappe.conf.get("allowed_referrers")

def snapshot():
    return json.loads(json.dumps({dt:frappe.get_all(dt,fields=["*"],order_by="name") for dt in tables},
                                 default=str,sort_keys=True))

class QuietHandler(WSGIRequestHandler):
    def log_request(self,*args,**kwargs):
        pass

stage="fixture"
server=None
worker=None
clock_patches=[]
try:
    connect()
    try:
        from frappe.desk.page.setup_wizard.setup_wizard import enable_setup_wizard_complete
        for name in ("frappe","erpnext"):
            assert frappe.db.exists("Installed Application",{"app_name":name})
            enable_setup_wizard_complete(name)
        before_print=frappe.db.get_singles_dict("Print Settings")
        assert before_print.get("name") in (None,"","Print Settings")
        if before_print.get("name")!="Print Settings":
            frappe.get_single("Print Settings").save()
        assert frappe.db.get_singles_dict("Print Settings").get("name")=="Print Settings"
        passwords={user:secrets.token_hex(24) for user in (maker,checker,limited)}
        for user,password in passwords.items():
            update_password(user,password)
        frappe.db.commit()
        frappe.clear_cache()
        from test_existing_site_upgrade import setup_billing_invoice_masters,billing_desk
        from frappe.permissions import add_permission
        from frappe.utils import getdate,get_last_day
        frappe.reload_doc("ccpc_erp","doctype","ccpc_billing_correction_request",force=True)
        frappe.db.commit()
        frappe.clear_cache()
        assert not frappe.db.count("Intercompany Material Billing Batch")
        assert not frappe.db.count("CCPC Billing Correction Request")
        slips=frappe.get_all("Withdrawal Slip",filters={"company":issuer,"requesting_company":requester,
            "status":"Fully Issued"},pluck="name")
        assert len(slips)==1
        voucher=frappe.get_doc("Stock Entry",frappe.db.get_value("Stock Entry",
            {"withdrawal_slip":slips[0],"docstatus":1},"name"))
        assert len(voucher.items)==1 and voucher.items[0].transfer_qty==2
        source=voucher.items[0]
        month=str(voucher.posting_date)[:7]
        period_end=get_last_day(getdate(voucher.posting_date))
        expected=dict(source=voucher.name,slip=slips[0],item=source.item_code,qty=2)
        _,recharge,_,accounts,_,_=setup_billing_invoice_masters(state,issuer,requester,checker)
        role="CCPC CI Billing Master Read Only"
        for invoice in ("Sales Invoice","Purchase Invoice"):
            if not frappe.db.exists("Custom DocPerm",{"parent":invoice,"role":role,"permlevel":0}):
                add_permission(invoice,role,0)
            perm=frappe.db.get_value("Custom DocPerm",{"parent":invoice,"role":role,"permlevel":0},"name")
            frappe.db.set_value("Custom DocPerm",perm,"create",1)
            rights=frappe.db.get_value("Custom DocPerm",perm,["read","create","write","submit","cancel","delete"],as_dict=True)
            assert rights.read and rights.create and not any(rights[k] for k in ("write","submit","cancel","delete"))
            frappe.clear_cache(doctype=invoice)
        frappe.db.commit()
        frappe.clear_cache(user=checker)
        billing_desk(Path(state_path))
        before=snapshot()
        frappe.db.rollback()
    finally:
        frappe.destroy()
    for key in keys:
        config[key]=[[issuer,requester]]
    config["ccpc_intercompany_recharge_review_item"]="CI-MATERIAL-RECHARGE"
    config_path.write_text(json.dumps(config))
    # Same controlled synthetic close date as the accepted API rehearsals.
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_batch_approval as approval
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices
    from ccpcerp.ccpc_erp import intercompany_correction_request as requests
    from ccpcerp.ccpc_erp import intercompany_correction_drafts as corrections
    from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
    day=getdate(period_end)
    clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
    clock_patches=[patch.object(module,field,return_value=value) for module,field,value in
        ((approval,"now_datetime",clock),(invoices,"now_datetime",clock),
         (requests,"now_datetime",clock),(corrections,"nowdate",str(day)),
         (posting,"nowdate",str(day)),(posting,"now_datetime",clock))]
    for patcher in clock_patches:
        patcher.start()
    app._site=SITE
    app._sites_path="."
    server=make_server("127.0.0.1",0,app.application_with_statics(),threaded=True,request_handler=QuietHandler)
    worker=threading.Thread(target=server.serve_forever,daemon=True)
    worker.start()
    base="http://127.0.0.1:"+str(server.server_port)
    prefix="/api/method/ccpcerp.ccpc_erp.intercompany_billing_api."

    def open_page(browser,user,viewport):
        global stage
        stage="native login"
        ctx=browser.new_context(viewport=viewport,locale="en-PH",timezone_id="Asia/Manila")
        login=ctx.request.post(base+"/api/method/login",form={"usr":user,"pwd":passwords[user]})
        assert login.status==200 and login.json()["message"]=="Logged In"
        identity=ctx.request.get(base+"/api/method/frappe.auth.get_logged_user")
        assert identity.status==200 and identity.json()["message"]==user
        page=ctx.new_page()
        page.set_default_timeout(45000)
        stage="native Desk route"
        response=page.goto(base+"/desk/ccpc-intercompany-billing",wait_until="domcontentloaded")
        assert response and response.status==200
        expect(page.locator("#ccpc-billing-pair")).to_be_visible(timeout=90000)
        assert page.evaluate("frappe.session.user")==user
        page.wait_for_function("() => Boolean(window.frappe?.csrf_token)")
        token=page.evaluate("frappe.csrf_token")
        assert token
        return ctx,page,token

    def load(page):
        expect(page.locator("#ccpc-billing-pair option")).to_have_count(2)
        expect(page.locator("#ccpc-billing-pair option").nth(1)).to_have_text(issuer+" → "+requester)
        pair=page.locator("#ccpc-billing-pair")
        expect(pair).to_be_enabled()
        pair.select_option("0")
        page.locator("#ccpc-billing-month").fill(month)
        with page.expect_response(lambda r: prefix+"get_billing_context" in r.url and r.request.method=="POST") as info:
            page.get_by_role("button",name="Load billing status",exact=True).click()
        assert info.value.status==200
        expect(page.get_by_text("Authorized billing status loaded.",exact=True)).to_be_visible()
        return info.value.json()["message"]

    def action(page,method,label):
        global stage
        stage=method
        button=page.get_by_role("button",name=label,exact=True)
        expect(button).to_be_visible()
        expect(button).to_be_enabled()
        button.click()
        confirm=page.locator(".modal:visible").filter(has=page.locator(".frappe-confirm-message")).last
        expect(confirm).to_be_visible()
        with page.expect_response(lambda r: prefix+method in r.url and r.request.method=="POST") as info:
            confirm.get_by_role("button",name="Yes",exact=True).click()
        assert info.value.status==200
        result=info.value.json()["message"]
        # Wait for the native UI's refresh to complete, not merely HTTP success.
        expect(page.get_by_role("button",name="Load billing status",exact=True)).to_be_enabled(timeout=90000)
        assert not page.get_by_text("Action not confirmed.",exact=False).count()
        return result

    def db_read(fn):
        connect()
        try:
            return fn()
        finally:
            frappe.db.rollback()
            frappe.destroy()

    def verify_stage(method,batch_name=None,request_name=None):
        def check():
            data=snapshot()
            for dt in ("Stock Entry","Stock Entry Detail","Stock Ledger Entry","Bin","Withdrawal Slip",
                       "Withdrawal Slip Item","CCPC Material Return","CCPC Material Return Reversal",
                       "Payment Entry","Payment Entry Reference","Journal Entry","Journal Entry Account"):
                assert data[dt]==before[dt],dt
            batch=frappe.get_doc("Intercompany Material Billing Batch",batch_name)
            assert batch.owner==maker and batch.total_amount==250 and len(batch.items)==1
            assert batch.items[0].stock_entry==expected["source"]
            assert batch.items[0].withdrawal_slip==expected["slip"]
            assert batch.items[0].quantity==2 and batch.items[0].frozen_basic_amount==250
            assert batch.status==("Draft" if method=="prepare_batch" else
                "Approved" if method in ("approve_batch","create_invoice_drafts") else "Invoiced")
            if method!="prepare_batch":
                assert batch.approved_by==batch.finalized_by==checker
                assert len(batch.review_approval_digest)==64
            if method in ("prepare_batch","approve_batch"):
                assert not batch.sales_invoice and not batch.purchase_invoice
            else:
                assert batch.sales_invoice and batch.purchase_invoice
                for dt,name in (("Sales Invoice",batch.sales_invoice),("Purchase Invoice",batch.purchase_invoice)):
                    invoice=frappe.get_doc(dt,name)
                    assert invoice.grand_total==250 and len(invoice.items)==1
                    assert not invoice.update_stock
                    assert invoice.docstatus==(0 if method=="create_invoice_drafts" else 1)
                    if method!="create_invoice_drafts":
                        assert invoice.outstanding_amount==(0 if method=="post_correction" else 250)
            if request_name:
                req=frappe.get_doc("CCPC Billing Correction Request",request_name)
                assert req.billing_batch==batch_name and req.requested_by==maker and req.amount_cents==25000
                status={"request_correction":"Requested","approve_correction":"Approved",
                        "create_correction_drafts":"Drafted","post_correction":"Posted"}[method]
                assert req.status==status
                if method!="request_correction":
                    assert req.approved_by==checker and len(req.approval_digest)==64
                if method in ("create_correction_drafts","post_correction"):
                    for dt,note in (("Sales Invoice",req.credit_note),("Purchase Invoice",req.debit_note)):
                        doc=frappe.get_doc(dt,note)
                        assert doc.grand_total==-250 and doc.is_return and not doc.update_stock
                        assert doc.docstatus==(1 if method=="post_correction" else 0)
                if method=="post_correction":
                    assert req.posted_by==checker and req.posted_at
            else:
                assert not data["CCPC Billing Correction Request"]
            counts=(0,0) if method in ("prepare_batch","approve_batch","create_invoice_drafts") else (
                (8,4) if method=="post_correction" else (4,2))
            for dt,n in zip(("GL Entry","Payment Ledger Entry"),counts):
                old={row["name"]:row for row in before[dt]}
                new={row["name"]:row for row in data[dt]}
                assert all(new.get(name)==row for name,row in old.items()),dt
                assert len(new)-len(old)==n,dt
            return data
        result=db_read(check)
        print("CCPC_BILLING_FULL_BROWSER_ACTION_PASS:"+method,flush=True)
        return result

    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True)
        mctx,mpage,mtoken=open_page(browser,maker,{"width":1440,"height":900})
        cctx,cpage,ctoken=open_page(browser,checker,{"width":390,"height":844})
        assert mtoken!=ctoken
        assert load(mpage)["batch"] is None
        assert load(cpage)["batch"] is None
        expect(cpage.get_by_role("button",name="Prepare monthly batch",exact=True)).to_have_count(0)
        batch_name=action(mpage,"prepare_batch","Prepare monthly batch")["name"]
        verify_stage("prepare_batch",batch_name)
        assert load(cpage)["batch"]["name"]==batch_name
        action(cpage,"approve_batch","Approve billing batch")
        verify_stage("approve_batch",batch_name)
        pair=action(cpage,"create_invoice_drafts","Create paired invoice drafts")
        verify_stage("create_invoice_drafts",batch_name)
        assert action(cpage,"post_invoices","Post both invoices")==pair
        posted=verify_stage("post_invoices",batch_name)
        assert load(mpage)["batch"]["status"]=="Invoiced"
        mpage.locator("#ccpc-billing-reason").fill("Synthetic full browser lifecycle correction")
        req=action(mpage,"request_correction","Request full billing correction")["name"]
        import re
        assert re.fullmatch(r"[0-9a-f]{32}",req)
        verify_stage("request_correction",batch_name,req)
        assert load(cpage)["correction"]["name"]==req
        action(cpage,"approve_correction","Approve correction")
        verify_stage("approve_correction",batch_name,req)
        cpage.locator("#ccpc-billing-post-date").fill(str(day))
        notes=action(cpage,"create_correction_drafts","Create Credit/Debit Note drafts")
        verify_stage("create_correction_drafts",batch_name,req)
        assert action(cpage,"post_correction","Post both correction notes")==notes
        final=verify_stage("post_correction",batch_name,req)
        expect(cpage.get_by_text("Posted",exact=True)).to_be_visible()
        expect(cpage.get_by_role("button",name="Post both correction notes",exact=True)).to_have_count(0)
        # Replay through real HTTP with valid native session and CSRF token.
        headers={"X-Frappe-CSRF-Token":ctoken,"X-Requested-With":"XMLHttpRequest"}
        for method,name in (("post_invoices",batch_name),("post_correction",req)):
            response=cctx.request.post(base+prefix+method,form={"name":name},headers=headers)
            assert response.status in (403,417)
        cctx.close()
        mctx.close()
        browser.close()
    stage="independent ledger comparison"
    def ledger_check():
        from decimal import Decimal
        assert snapshot()==final
        for dt,original,note in (("Sales Invoice",pair["sales_invoice"],notes["credit_note"]),
                                  ("Purchase Invoice",pair["purchase_invoice"],notes["debit_note"])):
            def gl(voucher):
                rows=frappe.get_all("GL Entry",filters={"voucher_type":dt,"voucher_no":voucher},fields=["*"])
                assert len(rows)==2 and all(not row.is_cancelled for row in rows)
                return {tuple(row.get(field) for field in ("account","company","party_type","party","cost_center",
                    "department","project","finance_book")):(Decimal(str(row.debit)),Decimal(str(row.credit))) for row in rows}
            original_gl=gl(original)
            assert sum(debit for debit,credit in original_gl.values())==250
            assert sum(credit for debit,credit in original_gl.values())==250
            assert gl(note)=={key:(credit,debit) for key,(debit,credit) in original_gl.items()}
            for voucher,amount in ((original,250),(note,-250)):
                rows=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":dt,"voucher_no":voucher},fields=["*"])
                assert len(rows)==1 and rows[0].amount==rows[0].amount_in_account_currency==amount
                assert rows[0].against_voucher_type==dt and rows[0].against_voucher_no==original and not rows[0].delinked
        for dt in ("GL Entry","Payment Ledger Entry"):
            final_rows={row["name"]:row for row in final[dt]}
            assert all(final_rows.get(row["name"])==row for row in posted[dt])
    db_read(ledger_check)
    print("CCPC_BILLING_FULL_BROWSER_LEDGER_PASS: exact original and reversing GL/PLE, zero balances, unchanged stock and duplicate denial",flush=True)
except Exception as exc:
    frames=traceback.extract_tb(exc.__traceback__)[-5:]
    print("CCPC_BILLING_FULL_BROWSER_FAILED:"+stage+":"+type(exc).__name__+":"+
          ",".join(Path(f.filename).name+":"+str(f.lineno)+":"+f.name for f in frames),flush=True)
    raise SystemExit(1) from None
finally:
    # Configuration restoration must run even if server/clock cleanup fails.
    try:
        if server:
            server.shutdown()
            worker.join(timeout=10)
            server.server_close()
            assert not worker.is_alive()
    finally:
        try:
            for patcher in reversed(clock_patches):
                patcher.stop()
        finally:
            config_path.write_bytes(original_config_bytes)
            assert config_path.read_bytes()==original_config_bytes
            print("CCPC_BILLING_FULL_BROWSER_CONFIG_RESTORED",flush=True)
