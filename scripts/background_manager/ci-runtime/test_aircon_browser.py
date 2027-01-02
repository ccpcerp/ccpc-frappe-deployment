"""Hosted-only Aircon Desk browser review, called by the admitted synthetic fixture.

Real Frappe login, cookies, CSRF, Desk assets, Chromium controls and HTTP saves.
No network interception, mocked browser API responses or injected login state.
"""
import json
import os
from pathlib import Path
import secrets
import threading

import frappe
import frappe.app as app
from frappe.utils.password import update_password
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler

SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
PREFIX = "/api/method/ccpcerp.ccpc_erp.aircon_api."


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def review(*, company, locations, worker_user, planner_user, units, today, reconnect):
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
    assert os.environ.get("CCPC_AIRCON_NATIVE_REVIEW") == "1"
    assert Path.cwd() == Path(os.environ["BENCH_DIR"]).resolve() / "sites"
    assert frappe.db.sql("SELECT DATABASE()")[0][0] == DB
    assert frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    config_path = Path(SITE) / "site_config.json"
    original = config_path.read_bytes()
    config = json.loads(original)
    assert config["db_name"] == DB
    assert not config.get("ignore_csrf") and not config.get("allowed_referrers")
    assert not any(v for k,v in config.items() if k.startswith(("ccpc_pm_","ccpc_aircon_","ccpc_operational_asset_")))
    assert not any(v for k, v in config.items() if k.startswith("ccpc_intercompany_"))

    passwords = {u: secrets.token_hex(24) for u in (worker_user, planner_user)}
    server = None
    thread = None
    stage = "prepare native Desk"
    saved = None
    try:
        frappe.set_user("Administrator")
        from frappe.desk.page.setup_wizard.setup_wizard import enable_setup_wizard_complete
        for name in ("frappe", "erpnext"):
            assert frappe.db.exists("Installed Application", {"app_name": name})
            enable_setup_wizard_complete(name)
        if frappe.db.get_singles_dict("Print Settings").get("name") != "Print Settings":
            frappe.get_single("Print Settings").save()
        for user, password in passwords.items():
            update_password(user, password)
        frappe.db.commit()
        frappe.clear_cache()
        frappe.db.rollback()
        frappe.destroy()
        config["ccpc_aircon_review_enabled"] = True
        config["ccpc_aircon_review_scopes"] = [[u,company,loc] for u in passwords for loc in locations]
        config["ccpc_aircon_ui_review_scopes"] = [[company,loc] for loc in locations]
        config_path.write_text(json.dumps(config))
        app._site = SITE
        app._sites_path = "."
        server = make_server("127.0.0.1", 0, app.application_with_statics(),
                             threaded=True, request_handler=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:" + str(server.server_port)

        def open_desk(browser,user,viewport):
            ctx=browser.new_context(viewport=viewport,locale="en-PH",timezone_id="Asia/Manila")
            login=ctx.request.post(base+"/api/method/login",form={"usr":user,"pwd":passwords[user]})
            assert login.status==200 and login.json()["message"]=="Logged In"
            who=ctx.request.get(base+"/api/method/frappe.auth.get_logged_user")
            assert who.status==200 and who.json()["message"]==user
            page=ctx.new_page()
            page.set_default_timeout(45000)
            response=page.goto(base+"/desk/ccpc-aircon",wait_until="domcontentloaded")
            assert response and response.status==200
            expect(page.get_by_role("button",name="Load due list",exact=True)).to_be_visible(timeout=90000)
            expect(page.get_by_text("Select authorized physical locations.",exact=True)).to_be_visible()
            assert page.evaluate("frappe.session.user")==user
            page.wait_for_function("() => Boolean(window.frappe?.csrf_token)")
            return ctx,page,page.evaluate("frappe.csrf_token")

        def load(page):
            from datetime import timedelta
            page.locator('label:text-is("Company")').locator("..").locator("select").select_option(company)
            page.locator('select[multiple]').select_option(locations)
            page.locator('label:text-is("Due through")').locator("..").locator("input").fill((today+timedelta(days=5)).isoformat())
            with page.expect_response(lambda r: PREFIX+"get_worklist" in r.url and r.request.method=="POST") as info:
                page.get_by_role("button",name="Load due list",exact=True).click()
            assert info.value.status==200
            expect(page.get_by_text("Due list loaded.",exact=True)).to_be_visible()
            return info.value.json()["message"]

        def select(page,unit):
            check=page.get_by_label("Completed "+unit,exact=True)
            expect(check).not_to_be_checked()
            row=page.locator("tr").filter(has=check)
            row.locator('input[type=date]').fill(today.isoformat())
            check.check()
            return page.locator("div.border.rounded").filter(has=check)

        def save(page,group,expected):
            with page.expect_response(lambda r: PREFIX+"save_completions" in r.url and r.request.method=="POST") as info:
                group.get_by_role("button",name="Save selected completions — this building",exact=True).click()
            assert info.value.status==200
            rows=info.value.json()["message"]
            assert len(rows)==1 and rows[0]["schedule"]==expected
            expect(page.get_by_text("1 completions saved.",exact=False)).to_be_visible()
            return rows[0]

        with sync_playwright() as pw:
            chromium=pw.chromium.launch(headless=True)
            stage="technician login and actual Desk"
            ctx,page,token=open_desk(chromium,worker_user,{"width":1280,"height":800})
            expect(page.get_by_role("button",name="New cleaning schedule",exact=True)).to_be_hidden()
            data=load(page)
            indexed={r["operational_asset"]:r for r in data["rows"]}
            assert set(indexed)==set(units) and len(indexed)==2
            headers={"X-Frappe-CSRF-Token":token,"X-Requested-With":"XMLHttpRequest"}
            stage="HTTP method, role, scope and CSRF"
            args=dict(company=company,locations=json.dumps(locations),through=today.isoformat())
            wrong=ctx.request.post(base+PREFIX+"get_worklist",form=dict(args,locations=json.dumps(["Unapproved location"])),headers=headers)
            assert wrong.status>=400 and wrong.json().get("exc_type")=="PermissionError"
            method=ctx.request.get(base+PREFIX+"get_worklist",params=args,headers=headers)
            assert method.status>=400
            denied=ctx.request.post(base+PREFIX+"list_setup_candidates",
                form=dict(company=company,physical_location=locations[0]),headers=headers)
            assert denied.status>=400 and denied.json().get("exc_type")=="PermissionError"
            item=indexed[units[0]]
            payload=dict(schedule=item["schedule"],assignment=item["equipment_asset_assignment"],
                equipment=item["equipment"],sequence=item["occurrence_sequence"],revision=item["revision"],
                due=item["next_due"],completed_on=today.isoformat())
            bad=ctx.request.post(base+PREFIX+"save_completions",form=dict(company=company,
                physical_location=item["physical_location"],rows=json.dumps([payload])),
                headers={"X-Frappe-CSRF-Token":"invalid-synthetic-token","X-Requested-With":"XMLHttpRequest"})
            assert bad.status>=400 and bad.json().get("exc_type")=="CSRFTokenError"
            print("CCPC_AC_NATIVE_BROWSER_HTTP_PASS",flush=True)
            stage="F004 print popup and Chromium PDF"
            with ctx.expect_page() as popup_info:
                page.get_by_role("button",name="Print checklist",exact=True).click()
            popup=popup_info.value
            expect(popup.locator("h1")).to_have_text("EQUIPMENT SERVICING CHECKLIST")
            expect(popup.locator(".work tbody tr")).to_have_count(2)
            expect(popup.locator(".checks tbody tr")).to_have_count(6)
            assert popup.get_by_text("Area Incharge",exact=True).count()==2
            assert "CCPC EMD F004" in popup.locator("body").inner_text()
            popup.emulate_media(media="print")
            pdf=popup.pdf(prefer_css_page_size=True,print_background=True)
            assert pdf.startswith(b"%PDF") and len(pdf)>1000
            popup.close()
            print("CCPC_AC_NATIVE_BROWSER_PRINT_PASS",flush=True)
            stage="technician selected completion and other building retention"
            first=select(page,units[0])
            select(page,units[1])
            saved=[save(page,first,indexed[units[0]]["schedule"])]
            expect(page.get_by_label("Completed "+units[0],exact=True)).to_have_count(0)
            expect(page.get_by_label("Completed "+units[1],exact=True)).to_be_checked()
            ctx.close()
            print("CCPC_AC_NATIVE_BROWSER_SELECTION_PASS",flush=True)
            stage="supervisor mobile completion"
            ctx,page,_=open_desk(chromium,planner_user,{"width":390,"height":844})
            expect(page.get_by_role("button",name="New cleaning schedule",exact=True)).to_be_visible()
            remaining=load(page)
            assert {r["operational_asset"] for r in remaining["rows"]}=={units[1]}
            group=select(page,units[1])
            saved.append(save(page,group,indexed[units[1]]["schedule"]))
            ctx.close()
            chromium.close()
            print("CCPC_AC_NATIVE_BROWSER_SUPERVISOR_PASS",flush=True)
    except Exception as exc:
        raise RuntimeError("Aircon browser stage failed: "+stage+" ("+type(exc).__name__+")") from None
    finally:
        try:
            if server is not None:
                server.shutdown()
                thread.join(timeout=10)
                server.server_close()
                assert not thread.is_alive()
        finally:
            config_path.write_bytes(original)
            assert config_path.read_bytes() == original
            if getattr(frappe.local,"db",None):
                frappe.db.rollback()
            frappe.destroy()
            reconnect()
            print("CCPC_AC_NATIVE_BROWSER_CONFIG_RESTORED_PASS", flush=True)
    return saved
