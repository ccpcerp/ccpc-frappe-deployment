"""Disposable real Desk browser integration; never use against a live site."""
import os
import secrets
import sys
import threading
from urllib.parse import quote

import frappe
import frappe.app as app
from frappe.utils.password import update_password
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server, WSGIRequestHandler

db, slip, actor, peer = sys.argv[1:]
assert os.environ.get("GITHUB_ACTIONS") == "true"
assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
assert db == "ci_ccpc_cross_run_a"
assert os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
assert os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
frappe.init("ci-cross.localhost", sites_path=".")
frappe.connect()
try:
    assert frappe.db.sql("SELECT DATABASE()")[0][0] == db
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    assert not frappe.conf.ignore_csrf
    # The synthetic baseline is reconstructed directly, not through the
    # onboarding wizard. Mark only this disposable fixture ready for Desk
    # using the native helper; this is NOT setup-wizard acceptance.
    from frappe.desk.page.setup_wizard.setup_wizard import enable_setup_wizard_complete
    assert frappe.db.count("Company") >= 2
    assert frappe.db.exists("Withdrawal Slip", slip)
    for name in ("frappe", "erpnext"):
        assert frappe.db.exists("Installed Application", {"app_name": name})
        enable_setup_wizard_complete(name)
    frappe.clear_cache()
    passwords = {user: secrets.token_hex(24) for user in (actor, peer)}
    for user, password in passwords.items():
        update_password(user, password)
    frappe.db.commit()
finally:
    frappe.destroy()


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass


app._site = "ci-cross.localhost"
app._sites_path = "."
server = make_server("127.0.0.1", 0, app.application_with_statics(),
                     threaded=True, request_handler=QuietHandler)
worker = threading.Thread(target=server.serve_forever, daemon=True)
worker.start()
base = "http://127.0.0.1:" + str(server.server_port)
prefix = "/api/method/ccpcerp.ccpc_erp.linked_return_api."
stage = "server ready"


def open_slip(browser, user):
    global stage
    stage = "native login"
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    page = context.new_page()
    page.set_default_timeout(45000)
    # Actual network login; no API token or injected Desk/CSRF state.
    login = context.request.post(base + "/api/method/login",
                                 form={"usr": user, "pwd": passwords[user]})
    assert login.status == 200 and login.json()["message"] == "Logged In"
    stage = "native Desk boot"
    response = page.goto(base + "/desk/withdrawal-slip/" + quote(slip, safe=""),
                         wait_until="domcontentloaded")
    assert response and response.status == 200
    page.wait_for_function("""() => window.cur_frm &&
        cur_frm.doctype === 'Withdrawal Slip' &&
        cur_frm.doc && Boolean(window.frappe?.csrf_token)""", timeout=90000)
    assert page.evaluate("cur_frm.doc.name") == slip
    assert page.evaluate("frappe.session.user") == user
    expect(page.locator('.inner-group-button[data-label="Stockroom"] button:visible')).to_be_visible(timeout=45000)
    return context, page


def action(page, label, title):
    group = page.locator('.inner-group-button[data-label="Stockroom"]:visible')
    group.locator("button").click()
    with page.expect_response(lambda r: prefix + "get_return_context" in r.url and r.request.method == "POST") as info:
        group.get_by_text(label, exact=True).click()
    assert info.value.status == 200
    dialog = page.locator(".modal:visible").filter(has=page.get_by_text(title, exact=True)).last
    expect(dialog).to_be_visible()
    return dialog


def submit(page, dialog, label, method):
    dialog.get_by_role("button", name=label, exact=True).click()
    confirm = page.locator(".modal:visible").filter(has=page.locator(".frappe-confirm-message")).last
    expect(confirm).to_be_visible()
    with page.expect_response(lambda r: prefix + method in r.url and r.request.method == "POST") as posted:
        confirm.get_by_role("button", name="Yes", exact=True).click()
    response = posted.value
    assert response.status == 200, (method, response.status)
    result = response.json()["message"]
    assert result["submitted"] == 1 and result["name"].startswith("return-")
    expect(dialog).not_to_be_visible()
    return result["name"]


try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        first, page = open_slip(browser, actor)
        stage = "real return dialog"
        dialog = action(page, "Return Materials", "Return Materials")
        expect(dialog.locator('[data-fieldname="remaining"] input')).to_have_value("1")
        expect(dialog.locator('[data-fieldname="cost"] input')).to_have_value("PHP 125.00")
        dialog.locator('[data-fieldname="requested_qty"] input').fill("1")
        receipt = submit(page, dialog, "Confirm return", "submit_return")
        page.wait_for_function("() => cur_frm.doc.items[0].returned_qty == 1")
        stage = "real return history"
        dialog = action(page, "View Return History", "Material Return History")
        expect(dialog.get_by_text(receipt, exact=False)).to_be_visible()
        first.close()
        second, page = open_slip(browser, peer)
        stage = "real reversal dialog"
        dialog = action(page, "Reverse Material Return", "Reverse Material Return")
        dialog.locator('[data-fieldname="material_return"] select').select_option(receipt)
        dialog.locator('[data-fieldname="reason"] textarea').fill("Synthetic browser reversal")
        reversal = submit(page, dialog, "Confirm reversal", "submit_reversal")
        page.wait_for_function("() => cur_frm.doc.items[0].returned_qty == 0")
        stage = "real reversed history"
        dialog = action(page, "View Return History", "Material Return History")
        expect(dialog.get_by_text(receipt, exact=False)).to_contain_text("Reversed")
        second.close()
        browser.close()
    # Print only generated audit identifiers, never login/session/CSRF values.
    print("CCPC_BROWSER_RETURN_ID:" + receipt, flush=True)
    print("CCPC_BROWSER_REVERSAL_ID:" + reversal, flush=True)
    print("CCPC_REAL_DESK_BROWSER_PASS", flush=True)
except Exception as exc:
    print("CCPC_BROWSER_FAILED_STAGE:" + stage + ":" + type(exc).__name__, flush=True)
    raise SystemExit(1) from None
finally:
    server.shutdown()
    worker.join(timeout=10)
    server.server_close()
