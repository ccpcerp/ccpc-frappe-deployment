"""Hosted-only read-only Desk smoke on an independent old-release browser clone."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
from urllib.parse import quote, urlsplit

import frappe
import frappe.app as app
from frappe.utils.password import update_password
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler

from test_release_candidate_migration import OLD, connect, records, roles, patches

SITE="ci-release-browser.localhost"
DB="ci_ccpc_release_browser"
ACTOR="ci-upgrade-return@example.invalid"
stage="guard"

def compare(state):
    frappe.set_user("Administrator")
    assert records(state["inventory"])==state["records"]
    assert roles()==state["roles"] and patches()==state["patches"]
    assert not frappe.db.table_exists("CCPC Billing Correction Request")
    assert not frappe.db.exists("Page","ccpc-intercompany-billing")
    assert frappe.db.count("Intercompany Material Billing Batch")==0
    frappe.db.rollback()

class QuietHandler(WSGIRequestHandler):
    def log_request(self,*args,**kwargs):
        pass

def main():
    global stage
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
    assert os.environ.get("CCPC_OLD_ASSET_RECOVERY_REVIEW")=="1"
    bench=Path(os.environ["BENCH_DIR"]).resolve()
    assert subprocess.check_output(["git","-C",str(bench/"apps/ccpcerp"),"rev-parse","HEAD"],text=True).strip()==OLD
    state_path=Path(sys.argv[1])
    assert state_path.parent.resolve()==Path(os.environ["RUNNER_TEMP"]).resolve()
    state=json.loads(state_path.read_text())
    stage="clone preflight"
    connect(SITE,DB)
    try:
        compare(state)
        assert frappe.conf.redis_cache=="redis://127.0.0.1:13001"
        assert frappe.conf.redis_queue=="redis://127.0.0.1:11001"
        assert not frappe.conf.ignore_csrf
        receipt=frappe.get_doc("CCPC Material Return","ci-upgrade-return-001")
        slip=frappe.db.get_value("Stock Entry",receipt.original_issue,"withdrawal_slip")
        assert slip
        # Only this separate synthetic browser clone may acquire login/setup
        # state. Never write these records to the exact rollback target.
        from frappe.desk.page.setup_wizard.setup_wizard import enable_setup_wizard_complete
        for name in ("frappe","erpnext"):
            assert frappe.db.exists("Installed Application",{"app_name":name})
            enable_setup_wizard_complete(name)
        if frappe.db.get_singles_dict("Print Settings").get("name")!="Print Settings":
            frappe.get_single("Print Settings").save()
        password=secrets.token_hex(24)
        update_password(ACTOR,password)
        frappe.db.commit()
        frappe.clear_cache()
        compare(state)
    finally:
        frappe.destroy()
    stage="asset manifest"
    assets=Path("assets")
    manifest=json.loads((assets/"assets.json").read_bytes())
    keys=("desk.bundle.js","desk.bundle.css")
    bundles={}
    for key in keys:
        path=manifest[key]
        assert isinstance(path,str) and path.startswith("/assets/") and not urlsplit(path).query
        local=Path(path.lstrip("/"))
        assert local.is_file() and local.stat().st_size>0
        bundles[path]=hashlib.sha256(local.read_bytes()).hexdigest()
    app._site=SITE
    app._sites_path="."
    server=make_server("127.0.0.1",0,app.application_with_statics(),threaded=True,request_handler=QuietHandler)
    worker=threading.Thread(target=server.serve_forever,daemon=True)
    worker.start()
    base="http://127.0.0.1:"+str(server.server_port)
    try:
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch(headless=True)
            context=browser.new_context(viewport={"width":1920,"height":1080},locale="en-PH",timezone_id="Asia/Manila")
            page=context.new_page()
            page.set_default_timeout(45000)
            stage="native login"
            login=context.request.post(base+"/api/method/login",form={"usr":ACTOR,"pwd":password})
            assert login.status==200 and login.json()["message"]=="Logged In"
            identity=context.request.get(base+"/api/method/frappe.auth.get_logged_user")
            assert identity.status==200 and identity.json()["message"]==ACTOR
            for path,digest in bundles.items():
                response=context.request.get(base+path)
                assert response.status==200 and hashlib.sha256(response.body()).hexdigest()==digest
            print("CCPC_RELEASE_OLD_ASSET_HTTP_PASS: rebuilt native Desk JS and CSS bytes served exactly",flush=True)
            stage="native Desk form"
            response=page.goto(base+"/desk/withdrawal-slip/"+quote(slip,safe=""),wait_until="domcontentloaded")
            assert response and response.status==200
            page.wait_for_function("() => window.cur_frm && cur_frm.doctype === 'Withdrawal Slip' && cur_frm.doc && Boolean(window.frappe?.csrf_token)",timeout=90000)
            assert page.evaluate("cur_frm.doc.name")==slip
            assert page.evaluate("frappe.session.user")==ACTOR
            stage="native history dialog"
            encoded=page.evaluate('encodeURIComponent(__("Stockroom"))')
            group=page.locator('.inner-group-button[data-label="'+encoded+'"]:visible')
            expect(group.locator("button:visible")).to_be_visible(timeout=45000)
            group.locator("button").click()
            label=page.evaluate('encodeURIComponent(__("View Return History"))')
            with page.expect_response(lambda r:"/api/method/ccpcerp.ccpc_erp.linked_return_api.get_return_context" in r.url and r.request.method=="POST") as info:
                group.locator('.dropdown-item[data-label="'+label+'"]').click()
            result=info.value
            assert result.status==200
            history=result.json()["message"]
            assert (history["issued_qty"],history["returned_qty"],history["remaining_qty"],history["unit_cost_cents"])==(3,0,3,12500)
            assert len(history["records"])==1 and history["records"][0]["name"]=="ci-upgrade-return-001"
            assert history["records"][0]["reversed"] and not history["records"][0]["can_reverse"]
            dialog=page.locator(".modal:visible").filter(has=page.get_by_text("Material Return History",exact=True)).last
            expect(dialog).to_be_visible()
            expect(dialog.get_by_text("ci-upgrade-return-001",exact=False)).to_contain_text("Reversed")
            context.close()
            browser.close()
        print("CCPC_RELEASE_OLD_ASSET_BROWSER_PASS: named old-version Desk and reversed material history",flush=True)
    finally:
        server.shutdown()
        worker.join(timeout=10)
        server.server_close()
    stage="protected comparison"
    connect(SITE,DB)
    try:
        compare(state)
        print("CCPC_RELEASE_OLD_ASSET_PROTECTED_PASS: historical business records, roles and patches unchanged",flush=True)
    finally:
        frappe.destroy()

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("CCPC_RELEASE_OLD_ASSET_FAILED_STAGE:"+stage+":"+type(exc).__name__,flush=True)
        raise
