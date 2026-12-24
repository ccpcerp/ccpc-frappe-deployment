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
state_path,phase=sys.argv[1:]
assert phase in ("drafted","posted")
assert Path(state_path).resolve().parent==Path(os.environ["RUNNER_TEMP"]).resolve()
state=json.loads(Path(state_path).read_text())
issuer,requester=state["company"],"CI Synthetic Beta"
maker="ci-billing-maker@example.invalid"
checker="ci-billing-checker@example.invalid"
limited="ci-billing-only_issuer@example.invalid"
keys=("ccpc_intercompany_ui_review_pairs","ccpc_intercompany_batch_review_pairs",
      "ccpc_intercompany_invoice_draft_review_pairs","ccpc_intercompany_correction_review_pairs",
      "ccpc_intercompany_correction_draft_review_pairs","ccpc_intercompany_correction_post_review_pairs")
config_path=Path(SITE)/"site_config.json"
original=config_path.read_bytes()
config=json.loads(original)
assert config["db_name"]==DB and config["pause_scheduler"] and config["disable_scheduler"]
assert not config.get("ignore_csrf") and not config.get("allowed_referrers")
assert not any(config.get(k) for k in keys)
tables=("Intercompany Material Billing Batch","Intercompany Material Billing Item",
        "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item",
        "Purchase Invoice","Purchase Invoice Item","GL Entry","Payment Ledger Entry",
        "Stock Ledger Entry","Payment Entry","Payment Entry Reference","Journal Entry","Journal Entry Account")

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
        batch=frappe.get_doc("Intercompany Material Billing Batch",frappe.db.get_value(
            "Intercompany Material Billing Batch",dict(issuing_company=issuer,requesting_company=requester),"name"))
        correction=frappe.get_doc("CCPC Billing Correction Request","ci-full-correction-001")
        assert batch.status=="Invoiced" and batch.total_amount==250
        assert correction.status==("Drafted" if phase=="drafted" else "Posted")
        assert len(batch.items)==1
        month=str(batch.billing_month)[:7]
        source=batch.items[0]
        expected=dict(batch=batch.name,sales=batch.sales_invoice,purchase=batch.purchase_invoice,
            correction=correction.name,credit=correction.credit_note,debit=correction.debit_note,
            source=source.stock_entry,slip=source.withdrawal_slip,item=source.item_code,
            qty=source.quantity)
        before=snapshot()
        frappe.db.rollback()
    finally:
        frappe.destroy()
    for key in keys:
        config[key]=[[issuer,requester]]
    config["ccpc_intercompany_recharge_review_item"]="CI-MATERIAL-RECHARGE"
    config_path.write_text(json.dumps(config))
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
        global stage
        stage="authorized pair dropdown"
        expect(page.locator("#ccpc-billing-pair option")).to_have_count(2)
        expect(page.locator("#ccpc-billing-pair option").nth(1)).to_have_text(issuer+" → "+requester)
        page.locator("#ccpc-billing-pair").select_option("0")
        page.locator("#ccpc-billing-month").fill(month)
        stage="actual context HTTP and source table"
        with page.expect_response(lambda r: prefix+"get_billing_context" in r.url and r.request.method=="POST") as info:
            page.get_by_role("button",name="Load billing status",exact=True).click()
        response=info.value
        assert response.status==200
        data=response.json()["message"]
        assert data["batch"]["name"]==expected["batch"] and data["batch"]["total_cents"]==25000
        assert data["correction"]["name"]==expected["correction"]
        assert data["correction"]["status"]==("Drafted" if phase=="drafted" else "Posted")
        assert data["lines"][0]["stock_entry"]==expected["source"]
        assert data["lines"][0]["amount_cents"]==25000
        table=page.locator("table").filter(has=page.get_by_role("columnheader",name="Frozen issue rate",exact=True))
        expect(table).to_be_visible()
        expect(table.locator("thead th")).to_have_count(18)
        expect(table.locator("tbody tr")).to_have_count(1)
        expect(table.get_by_text(expected["slip"],exact=True)).to_have_count(1)
        expect(table.get_by_text(expected["item"],exact=True)).to_have_count(1)
        return table

    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True)
        mctx,mpage,mtoken=open_page(browser,maker,{"width":1440,"height":900})
        load(mpage)
        expect(mpage.get_by_role("button",name="Post both correction notes",exact=True)).to_have_count(0)
        cctx,cpage,ctoken=open_page(browser,checker,{"width":390,"height":844})
        table=load(cpage)
        stage="mobile evidence table"
        assert cpage.evaluate("window.innerWidth")==390
        assert table.evaluate("(t) => {const p=t.parentElement;return p.scrollWidth>p.clientWidth && ['auto','scroll'].includes(getComputedStyle(p).overflowX);}")
        action=cpage.get_by_role("button",name="Post both correction notes",exact=True)
        if phase=="drafted":
            stage="native financial confirmation cancellation"
            expect(action).to_be_visible()
            sent=[]
            cpage.on("request",lambda req:sent.append(True) if prefix+"post_correction" in req.url else None)
            action.click()
            confirm=cpage.locator(".modal:visible").filter(has=cpage.locator(".frappe-confirm-message")).last
            expect(confirm).to_be_visible()
            confirm.get_by_role("button",name="No",exact=True).click()
            expect(confirm).not_to_be_visible()
            expect(action).to_be_enabled()
            assert not sent
            print("CCPC_BILLING_BROWSER_DRAFT_CONFIRM_PASS: checker mobile confirmation canceled without financial POST",flush=True)
        else:
            expect(action).to_have_count(0)
        assert mtoken!=ctoken
        stage="native HTTP authorization and CSRF"
        payload={"name":expected["correction"]}
        def post(ctx,method,data,token=None):
            headers={"X-Requested-With":"XMLHttpRequest"}
            if token is not None:
                headers["X-Frappe-CSRF-Token"]=token
            return ctx.request.post(base+prefix+method,form=data,headers=headers)
        for token in (None,"invalid-token",mtoken):
            response=post(cctx,"post_correction",payload,token)
            assert response.status==400 and response.json().get("exc_type")=="CSRFTokenError"
        response=post(mctx,"post_correction",payload,mtoken)
        assert response.status==403
        response=cctx.request.get(base+prefix+"post_correction",params=payload)
        assert response.status==403
        # Only the posted phase attempts a valid checker mutation; it must reject.
        if phase=="posted":
            response=post(cctx,"post_correction",payload,ctoken)
            assert response.status in (403,417)
            response=post(cctx,"post_invoices",{"name":expected["batch"]},ctoken)
            assert response.status in (403,417)
        lctx,lpage,ltoken=open_page(browser,limited,{"width":390,"height":844})
        stage="limited Company session"
        expect(lpage.get_by_text("No enabled Company pair. Ask your Finance administrator to verify review access.",exact=True)).to_be_visible()
        expect(lpage.locator("#ccpc-billing-pair option")).to_have_count(1)
        response=post(lctx,"get_billing_context",dict(issuing=issuer,requesting=requester,
            month=month+"-01",actor_role="preparer"),ltoken)
        assert response.status==403
        print("CCPC_BILLING_BROWSER_HTTP_PASS:"+phase+": native sessions, three CSRF denials, wrong role/GET/incomplete grant denials",flush=True)
        lctx.close()
        cctx.close()
        mctx.close()
        browser.close()
    stage="independent protected database comparison"
    connect()
    try:
        assert snapshot()==before
        frappe.db.rollback()
    finally:
        frappe.destroy()
    print("CCPC_BILLING_BROWSER_PASS:"+phase+": actual desktop/mobile Desk, exact source data, unchanged financial records",flush=True)
except Exception as exc:
    frames=traceback.extract_tb(exc.__traceback__)[-5:]
    print("CCPC_BILLING_BROWSER_FAILED:"+phase+":"+stage+":"+type(exc).__name__+":"+
          ",".join(Path(f.filename).name+":"+str(f.lineno)+":"+f.name for f in frames),flush=True)
    raise SystemExit(1) from None
finally:
    if server:
        server.shutdown()
        worker.join(timeout=10)
        server.server_close()
    config_path.write_bytes(original)
