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
assert phase in ("drafted","posted","submit","fractional-posted")
fractional=phase=="fractional-posted"
initial_status="Posted" if phase in ("posted","fractional-posted") else "Drafted"
total_cents=57500 if fractional else 25000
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
        batch=frappe.get_doc("Intercompany Material Billing Batch",frappe.db.get_value(
            "Intercompany Material Billing Batch",dict(issuing_company=issuer,requesting_company=requester),"name"))
        correction=frappe.get_doc("CCPC Billing Correction Request",
            "ci-multi-source-correction-001" if fractional else "ci-full-correction-001")
        assert batch.status=="Invoiced" and batch.total_amount==total_cents/100
        assert correction.status==initial_status and correction.amount_cents==total_cents
        assert len(batch.items)==(3 if fractional else 1)
        from ccpcerp.ccpc_erp.linked_return_source import _integer,_billing_quantity_token
        expected_lines=[]
        for row in batch.items:
            line={field:row.get(field) for field in ("idx","stock_entry","stock_entry_detail","withdrawal_slip",
                "withdrawal_slip_item","posting_date","item_code","item_name","stock_uom","requesting_department",
                "requesting_section","work_for_department","work_for_section","equipment")}
            line["posting_date"]=str(line["posting_date"])
            line.update(quantity=_billing_quantity_token(row.quantity),unit_cost_cents=_integer(row.frozen_basic_rate,100),
                amount_cents=_integer(row.frozen_basic_amount,100),valuation_rate_cents=_integer(row.valuation_rate_snapshot,100),
                valuation_amount_cents=_integer(row.amount_snapshot,100))
            expected_lines.append(line)
        if fractional:
            assert sorted((str(row["quantity"]),row["unit_cost_cents"],row["amount_cents"]) for row in expected_lines)==[
                ("1",12500,12500),("2",12500,25000),("2.5",8000,20000)]
            assert len({row["item_code"] for row in expected_lines})==2
            assert len({row["requesting_department"] for row in expected_lines})==2
            assert len({row["stock_uom"] for row in expected_lines})==2
            assert [row["stock_uom"] for row in expected_lines if row["quantity"]=="2.5"]==["Kg"]
            recharge_mapping={frappe.db.get_value("Item","CI-MATERIAL-RECHARGE","stock_uom"):"CI-MATERIAL-RECHARGE",
                              "Kg":"CI-MATERIAL-RECHARGE-KG"}
            assert set(recharge_mapping)=={row["stock_uom"] for row in expected_lines}
        month=str(batch.billing_month)[:7]
        period_end=batch.period_end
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
    if fractional:
        assert not config.get("ccpc_intercompany_recharge_review_item") and not config.get("ccpc_intercompany_recharge_review_items_by_uom")
        config["ccpc_intercompany_recharge_review_items_by_uom"]=recharge_mapping
    else:
        config["ccpc_intercompany_recharge_review_item"]="CI-MATERIAL-RECHARGE"
    config_path.write_text(json.dumps(config))
    if phase=="submit":
        # Same synthetic month-end clock as the accepted native posting test.
        # Only service date helpers are patched; no authentication, validation,
        # transaction, ledger or browser behavior is replaced.
        from datetime import datetime,timedelta
        from unittest.mock import patch
        from frappe.utils import getdate
        from ccpcerp.ccpc_erp import intercompany_invoice_drafts as invoices
        from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
        day=getdate(period_end)
        clock=datetime.combine(day+timedelta(days=1),datetime.min.time()).replace(hour=13)
        clock_patches=[patch.object(invoices,"now_datetime",return_value=clock),
                       patch.object(posting,"nowdate",return_value=str(day)),
                       patch.object(posting,"now_datetime",return_value=clock)]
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
        assert data["batch"]["name"]==expected["batch"] and data["batch"]["total_cents"]==total_cents
        assert data["correction"]["name"]==expected["correction"]
        assert data["correction"]["status"]==initial_status
        assert data["lines"]==expected_lines
        assert data["correction"]["amount_cents"]==total_cents
        table=page.locator("table").filter(has=page.get_by_role("columnheader",name="Frozen issue rate",exact=True))
        expect(table).to_be_visible()
        expect(table.locator("thead th")).to_have_count(18)
        expect(table.locator("tbody tr")).to_have_count(len(expected_lines))
        if fractional:
            # Check actual rendered cell text against the independently read DB
            # values, not just the successful HTTP response.
            columns=("idx","posting_date","withdrawal_slip","stock_entry","stock_entry_detail","item_code","item_name",
                "quantity","stock_uom","unit_cost_cents","amount_cents","valuation_rate_cents","valuation_amount_cents",
                "requesting_department","requesting_section","work_for_department","work_for_section","equipment")
            money_fields={"unit_cost_cents","amount_cents","valuation_rate_cents","valuation_amount_cents"}
            def display(field,value):
                if field in money_fields:
                    return page.evaluate("(c)=>new Intl.NumberFormat('en-PH',{style:'currency',currency:'PHP'}).format(c/100)",value)
                return "—" if value is None else str(value)
            for index,line in enumerate(expected_lines):
                cells=table.locator("tbody tr").nth(index).locator("td")
                expect(cells).to_have_count(18)
                for col,field in enumerate(columns):
                    expect(cells.nth(col)).to_have_text(display(field,line[field]))
            total=display("amount_cents",total_cents)
            expect(page.locator("dt").filter(has_text="Billing amount").locator("xpath=following-sibling::dd[1]")).to_have_text(total)
            expect(page.locator("dt").filter(has_text="Correction amount").locator("xpath=following-sibling::dd[1]")).to_have_text(total)
            print("CCPC_BILLING_FRACTIONAL_BROWSER_TABLE_PASS:"+str(page.evaluate("window.innerWidth"))+
                  ": 54 cells, exact 2.5 Kg, PHP575 total and two Department dimensions",flush=True)
        else:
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
        if initial_status!="Posted":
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
        if initial_status=="Posted":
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
        if phase=="submit":
            stage="actual checker browser correction submission"
            expect(action).to_be_enabled()
            action.click()
            confirm=cpage.locator(".modal:visible").filter(has=cpage.locator(".frappe-confirm-message")).last
            expect(confirm).to_be_visible()
            with cpage.expect_response(lambda r: prefix+"post_correction" in r.url and r.request.method=="POST") as submitted:
                confirm.get_by_role("button",name="Yes",exact=True).click()
            response=submitted.value
            assert response.status==200
            assert response.json()["message"]==dict(credit_note=expected["credit"],debit_note=expected["debit"])
            expect(cpage.get_by_text("Posted",exact=True)).to_be_visible(timeout=90000)
            expect(action).to_have_count(0)
            assert len(sent)==1
            stage="native HTTP duplicate after browser commit"
            replay=post(cctx,"post_correction",payload,ctoken)
            assert replay.status in (403,417)
            print("CCPC_BILLING_BROWSER_SUBMIT_PASS: native mobile confirmation, successful authenticated POST, reloaded Posted state and replay denied",flush=True)
        cctx.close()
        mctx.close()
        browser.close()
    stage="independent protected database comparison"
    connect()
    try:
        after=snapshot()
        if phase!="submit":
            assert after==before
        else:
            from decimal import Decimal
            request_dt="CCPC Billing Correction Request"
            correction=frappe.get_doc(request_dt,expected["correction"])
            assert correction.status=="Posted" and correction.posted_by==checker and correction.posted_at
            assert correction.posted_at>=correction.approved_at
            assert correction.credit_note==expected["credit"] and correction.debit_note==expected["debit"]
            for table in tables:
                if table not in (request_dt,"Sales Invoice","Purchase Invoice","Sales Invoice Item",
                                 "Purchase Invoice Item","GL Entry","Payment Ledger Entry"):
                    assert after[table]==before[table],table
            old_request=next(row for row in before[request_dt] if row["name"]==correction.name)
            new_request=next(row for row in after[request_dt] if row["name"]==correction.name)
            for field in old_request:
                if field not in ("status","posted_by","posted_at","modified","modified_by"):
                    assert new_request[field]==old_request[field],field
            assert len(after[request_dt])==len(before[request_dt])
            note_names={expected["credit"],expected["debit"]}
            for table,count in (("GL Entry",4),("Payment Ledger Entry",2)):
                prior={row["name"]:row for row in before[table]}
                current={row["name"]:row for row in after[table]}
                assert all(current.get(name)==row for name,row in prior.items()),table
                new=[row for name,row in current.items() if name not in prior]
                assert len(new)==count and all(row["voucher_no"] in note_names for row in new),table
            for dt,original,note in (("Sales Invoice",expected["sales"],expected["credit"]),
                                     ("Purchase Invoice",expected["purchase"],expected["debit"])):
                assert frappe.db.get_value(dt,original,"docstatus")==1
                assert frappe.db.get_value(dt,original,"outstanding_amount")==0
                assert frappe.db.get_value(dt,note,"docstatus")==1
                for table in (dt,dt+" Item"):
                    old_rows={row["name"]:row for row in before[table]}
                    new_rows={row["name"]:row for row in after[table]}
                    assert old_rows.keys()==new_rows.keys()
                    for name,row in old_rows.items():
                        if (table==dt and name not in (original,note)) or (table!=dt and row["parent"] not in (original,note)):
                            assert new_rows[name]==row,table
                def gl(voucher):
                    rows=frappe.get_all("GL Entry",filters={"voucher_type":dt,"voucher_no":voucher},fields=["*"])
                    assert len(rows)==2 and all(not row.is_cancelled for row in rows)
                    totals={}
                    for row in rows:
                        key=tuple(row.get(field) for field in ("account","company","party_type","party",
                            "cost_center","department","project","finance_book"))
                        assert key not in totals
                        totals[key]=(Decimal(str(row.debit)),Decimal(str(row.credit)))
                    return totals
                assert gl(note)=={key:(credit,debit) for key,(debit,credit) in gl(original).items()}
                ple=frappe.get_all("Payment Ledger Entry",filters={"voucher_type":dt,"voucher_no":note},fields=["*"])
                assert len(ple)==1 and ple[0].amount==ple[0].amount_in_account_currency==-250
                assert ple[0].against_voucher_type==dt and ple[0].against_voucher_no==original and not ple[0].delinked
                assert not frappe.db.count("Stock Ledger Entry",{"voucher_type":dt,"voucher_no":note})
            print("CCPC_BILLING_BROWSER_LEDGER_PASS: committed paired notes, four exact reversing GL, two negative PLE, zero balances and unchanged stock",flush=True)
        frappe.db.rollback()
    finally:
        frappe.destroy()
    print("CCPC_BILLING_BROWSER_PASS:"+phase+": actual desktop/mobile Desk, exact source data and verified database state",flush=True)
except Exception as exc:
    frames=traceback.extract_tb(exc.__traceback__)[-5:]
    print("CCPC_BILLING_BROWSER_FAILED:"+phase+":"+stage+":"+type(exc).__name__+":"+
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
            print("CCPC_BILLING_BROWSER_CONFIG_RESTORED:"+phase,flush=True)
