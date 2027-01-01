"""Hosted-only PM Desk browser review, called by the admitted synthetic fixture.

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
PREFIX = "/api/method/ccpcerp.ccpc_erp.pm_api."


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


def review(*, company, departments, equipment, worker_user, planner_user,
           selected_schedule, untouched_schedules, today, reconnect):
    assert os.environ.get("GITHUB_ACTIONS") == "true"
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
    assert os.environ.get("CCPC_PM_NATIVE_REVIEW") == "1"
    assert Path.cwd() == Path(os.environ["BENCH_DIR"]).resolve() / "sites"
    assert frappe.db.sql("SELECT DATABASE()")[0][0] == DB
    assert frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    config_path = Path(SITE) / "site_config.json"
    original = config_path.read_bytes()
    config = json.loads(original)
    assert config["db_name"] == DB
    assert not config.get("ignore_csrf") and not config.get("allowed_referrers")
    assert not config.get("ccpc_pm_review_enabled") and not config.get("ccpc_pm_ui_review_scopes")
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
        config["ccpc_pm_review_enabled"] = True
        config["ccpc_pm_ui_review_scopes"] = [[company, dept] for dept in departments]
        config_path.write_text(json.dumps(config))
        app._site = SITE
        app._sites_path = "."
        server = make_server("127.0.0.1", 0, app.application_with_statics(),
                             threaded=True, request_handler=QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:" + str(server.server_port)

        def open_desk(browser, user, viewport):
            ctx = browser.new_context(viewport=viewport, locale="en-PH", timezone_id="Asia/Manila")
            login = ctx.request.post(base + "/api/method/login",
                                     form={"usr":user, "pwd":passwords[user]})
            assert login.status == 200 and login.json()["message"] == "Logged In"
            identity = ctx.request.get(base + "/api/method/frappe.auth.get_logged_user")
            assert identity.status == 200 and identity.json()["message"] == user
            page = ctx.new_page()
            page.set_default_timeout(45000)
            response = page.goto(base + "/desk/ccpc-lubrication", wait_until="domcontentloaded")
            assert response and response.status == 200
            expect(page.get_by_role("button", name="Load due list", exact=True)).to_be_visible(timeout=90000)
            expect(page.get_by_text("Select an authorized department.", exact=True)).to_be_visible()
            assert page.evaluate("frappe.session.user") == user
            page.wait_for_function("() => Boolean(window.frappe?.csrf_token)")
            token = page.evaluate("frappe.csrf_token")
            assert token
            return ctx, page, token

        def load(page, category="Greasing"):
            scope = page.locator('select:has(option:text-is("Select department"))')
            expect(scope).to_be_enabled()
            scope.select_option(label=company + " / " + departments[0])
            page.locator('select:has(option[value="Motor Greasing"])').select_option(category)
            page.locator('label:text-is("Due through")').locator("..").locator("input").fill(today.isoformat())
            with page.expect_response(lambda r: PREFIX+"get_worklist" in r.url and r.request.method=="POST") as info:
                page.get_by_role("button", name="Load due list", exact=True).click()
            assert info.value.status == 200
            expect(page.get_by_text("Due list loaded.", exact=True)).to_be_visible()
            return info.value.json()["message"]

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            stage = "worker native login and scope"
            ctx, page, token = open_desk(browser, worker_user, {"width":1280, "height":800})
            scope = page.locator('select:has(option:text-is("Select department"))')
            expect(scope.locator("option")).to_have_count(2)
            assert departments[1] not in scope.inner_text()
            report = load(page)
            assert {r["schedule"] for r in report["rows"]} == {selected_schedule, *untouched_schedules}
            assert len(report["rows"]) == 3
            headers = {"X-Frappe-CSRF-Token":token, "X-Requested-With":"XMLHttpRequest"}
            stage = "HTTP method scope and CSRF"
            args = dict(company=company, department=departments[0], category="Greasing",
                        through=today.isoformat(), include_overdue="true")
            other = ctx.request.post(base+PREFIX+"get_worklist",
                                    form=dict(args,department=departments[1]), headers=headers)
            assert other.status >= 400 and other.json().get("exc_type") == "PermissionError"
            bad_method = ctx.request.get(base+PREFIX+"get_worklist", params=args, headers=headers)
            assert bad_method.status >= 400
            task = next(r for r in report["rows"] if r["schedule"] == selected_schedule)
            payload = dict(schedule=task["schedule"], sequence=task["sequence"], revision=task["revision"],
                           due=task["due"], completed_on=today.isoformat())
            bad = ctx.request.post(base+PREFIX+"save_completions",
                    form=dict(company=company,department=departments[0],category="Greasing",rows=json.dumps([payload])),
                    headers={"X-Frappe-CSRF-Token":"invalid-synthetic-token","X-Requested-With":"XMLHttpRequest"})
            assert bad.status >= 400 and bad.json().get("exc_type") == "CSRFTokenError"
            print("CCPC_PM_NATIVE_BROWSER_HTTP_CSRF_PASS", flush=True)

            stage = "actual print popup and Chromium print media"
            with ctx.expect_page() as popup_info:
                page.get_by_role("button", name="Print due list", exact=True).click()
            popup = popup_info.value
            expect(popup.locator("h1")).to_have_text("DUE FOR GREASING")
            expect(popup.locator("tbody tr")).to_have_count(2)
            expect(popup.get_by_text("Supervisor / Date", exact=True)).to_be_visible()
            expect(popup.get_by_text("Known subtotal: 12.5 CI PM Gram", exact=True)).to_be_visible()
            assert "Quantity not configured" in popup.locator("body").inner_text()
            popup.emulate_media(media="print")
            pdf = popup.pdf(prefer_css_page_size=True, print_background=True)
            assert pdf.startswith(b"%PDF") and len(pdf)>1000
            popup.close()
            expect(page.get_by_role("button",name="Save selected completions",exact=True)).to_be_enabled()
            print("CCPC_PM_NATIVE_BROWSER_PRINT_PASS", flush=True)

            stage = "equipment group partial completion"
            header = page.get_by_label("Select all due activities for "+equipment[2],exact=True)
            panel = page.locator("div.border.rounded").filter(has=header)
            expect(header).not_to_be_checked()
            expect(page.get_by_label("Select all due activities for "+equipment[3],exact=True)).not_to_be_checked()
            panel.get_by_label("Equipment actual completion date "+equipment[2],exact=True).fill(today.isoformat())
            header.check()
            panel.locator("summary").click()
            expect(panel.get_by_label("Select: Independent tail bearing",exact=True)).to_be_checked()
            expect(panel.get_by_label("Select: Browser bearing",exact=True)).to_be_checked()
            panel.get_by_label("Select: Independent tail bearing",exact=True).uncheck()
            assert header.evaluate("(el)=>el.indeterminate")
            expect(panel.get_by_label("Actual completion date: Browser bearing",exact=True)).to_have_value(today.isoformat())
            page.get_by_role("button",name="Save selected completions",exact=True).click()
            confirm = page.locator(".modal:visible").filter(has=page.locator(".frappe-confirm-message")).last
            expect(confirm).to_be_visible()
            with page.expect_response(lambda r: PREFIX+"save_completions" in r.url and r.request.method=="POST") as info:
                confirm.get_by_role("button",name="Yes",exact=True).click()
            assert info.value.status == 200
            saved = info.value.json()["message"]
            assert len(saved)==1 and saved[0]["schedule"]==selected_schedule
            expect(page.get_by_text("Due list loaded.",exact=True)).to_be_visible()
            expect(page.get_by_text("Greasing — 2 outstanding activities",exact=True)).to_be_visible()
            expect(page.get_by_label("Select: Browser bearing",exact=True)).to_have_count(0)
            print("CCPC_PM_NATIVE_BROWSER_GROUP_SAVE_PASS", flush=True)
            ctx.close()

            stage = "supervisor mobile read-only Desk"
            ctx, page, _ = open_desk(browser, planner_user, {"width":390,"height":844})
            result = load(page)
            assert {r["schedule"] for r in result["rows"]} == set(untouched_schedules)
            expect(page.get_by_role("button",name="Save selected completions",exact=True)).to_have_count(0)
            expect(page.get_by_label("Select all due activities for "+equipment[2],exact=True)).to_be_disabled()
            expect(page.get_by_role("button",name="Print due list",exact=True)).to_be_enabled()
            ctx.close()
            browser.close()
            print("CCPC_PM_NATIVE_BROWSER_SUPERVISOR_READ_ONLY_PASS", flush=True)
    except Exception as exc:
        raise RuntimeError("PM browser stage failed: "+stage+" ("+type(exc).__name__+")") from None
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
            print("CCPC_PM_NATIVE_BROWSER_CONFIG_RESTORED_PASS", flush=True)
    return saved
