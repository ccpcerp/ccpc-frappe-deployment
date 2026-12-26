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
    # Native boot.load_print passes raw tabSingles data into model.sync.
    # The client indexes by name and can_print_doc expects "Print Settings".
    # Reconstructed singleton fields may lack the native document identity.
    # Repair only the synthetic fixture through the ordinary native save.
    frappe.set_user("Administrator")
    before_print = frappe.db.get_singles_dict("Print Settings")
    identity_missing = before_print.get("name") != "Print Settings"
    print("CCPC_BROWSER_DIAGNOSTIC:print_settings_identity_missing=" + str(identity_missing), flush=True)
    assert before_print.get("name") in (None, "", "Print Settings")
    if identity_missing:
        settings = frappe.get_single("Print Settings")
        assert settings.name == "Print Settings"
        settings.save()
    after_print = frappe.db.get_singles_dict("Print Settings")
    assert after_print.get("name") == "Print Settings"
    for field in ("allow_print_for_draft", "allow_print_for_cancelled"):
        if field in before_print:
            from frappe.utils import cint
            assert cint(after_print.get(field)) == cint(before_print[field])
    from frappe.boot import load_print
    print_docs = []
    load_print(frappe._dict(), print_docs)
    assert len(print_docs) == 1 and print_docs[0].doctype == ":Print Settings"
    assert print_docs[0].name == "Print Settings"
    print("CCPC_BROWSER_DIAGNOSTIC:native_print_settings_boot_identity_valid=True", flush=True)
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


# Observe native exception handling without changing its response or rollback.
# Never emit exception messages, source text, locals, request URLs or cookies.
import traceback
from pathlib import Path
from urllib.parse import urlsplit
import frappe.website.serve as website_serve


def diagnostic(message):
    print("CCPC_BROWSER_DIAGNOSTIC:" + message, flush=True)


def observe_exception(handler, label):
    def observed(exc, *args, **kwargs):
        chain = exc
        seen = set()
        while chain is not None and id(chain) not in seen and len(seen) < 5:
            seen.add(id(chain))
            frames = traceback.extract_tb(chain.__traceback__)[-10:]
            locations = ",".join(
                Path(frame.filename).name + ":" + str(frame.lineno) + ":" + frame.name
                for frame in frames
            )
            diagnostic(label + ":" + type(chain).__name__ + ":" + locations)
            chain = chain.__cause__ or (None if chain.__suppress_context__ else chain.__context__)
        return handler(exc, *args, **kwargs)
    return observed


website_serve.handle_exception = observe_exception(website_serve.handle_exception, "website")
app.handle_exception = observe_exception(app.handle_exception, "request")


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
    # Frappe AltShortcutGroup constructs Intl.Locale(navigator.language).
    # An implicit runner/browser locale can be malformed (e.g. underscore).
    # Configure a real BCP 47 locale through Playwright, not a JS override.
    context = browser.new_context(viewport={"width": 1920, "height": 1080},
                                  locale="en-PH", timezone_id="Asia/Manila")
    page = context.new_page()
    page.set_default_timeout(45000)
    stage = "native browser locale preflight"
    locale_ok = page.evaluate("""() => {
        try {
            return navigator.language === "en-PH" &&
                new Intl.Locale(navigator.language).baseName === "en-PH";
        } catch (_) { return false; }
    }""")
    diagnostic("native_browser_locale_valid=" + str(locale_ok))
    assert locale_ok, "Browser must provide a valid configured locale"
    stage = "native login"
    # Actual network login; no API token or injected Desk/CSRF state.
    login = context.request.post(base + "/api/method/login",
                                 form={"usr": user, "pwd": passwords[user]})
    assert login.status == 200 and login.json()["message"] == "Logged In"
    stage = "native session preflight"
    identity = context.request.get(base + "/api/method/frappe.auth.get_logged_user")
    diagnostic("session_status=" + str(identity.status))
    assert identity.status == 200 and identity.json()["message"] == user
    # Native setup can stop in a rejected promise or a jQuery callback without
    # reaching the browser pageerror listener. Capture only bounded categories
    # and source locations; never log raw console text or document data.
    import re
    def browser_error(label, value):
        value = str(value)
        kinds = ("TypeError", "ReferenceError", "SyntaxError", "EvalError",
                 "RangeError", "SecurityError", "Error")
        kind = next((k for k in kinds if k in value), "unknown")
        hints = {"layout": "layout", "permissions": "rights_without_if_owner",
                 "read_only": "set_read_only", "setup": "setup_std_layout",
                 "script_manager": "ScriptManager", "frappe_missing": "frappe is not defined",
                 "csp": "Content Security Policy", "eval_blocked": "unsafe-eval",
                 "undefined": "undefined", "null": "null",
                 "stack_overflow": "Maximum call stack size exceeded",
                 "invalid_time": "Invalid time value", "invalid_timezone": "Invalid time zone",
                 "invalid_language": "Incorrect locale information",
                 "invalid_array_length": "Invalid array length",
                 "invalid_precision": "toFixed() digits argument",
                 "refresh": "refresh", "fetch_permissions": "fetch_permissions",
                 "workflow_roles": "get_document_state_roles", "workflow_read_only": "is_read_only",
                 "setup_form": "FrappeForm.setup", "make_app_page": "make_app_page",
                 "filter_dict": "filter_dict", "jquery_extend": "extend",
                 "native_callback": "Unable to handle success response"}
        flags = ",".join(k for k, marker in hints.items() if marker in value)
        frames = re.findall(r"([A-Za-z0-9_.-]+\\.js):(\\d{1,7}):(\\d{1,7})", value)[:8]
        locations = ",".join(":".join(frame) for frame in frames)
        diagnostic(label + ":" + kind + ":" + flags + ":" + locations)

    page.on("pageerror", lambda error: browser_error("browser_script_error", error))
    def observe_console(message):
        if message.type in ("error", "warning"):
            browser_error("console_" + message.type, message.text)
            # Frappe request.js catches errors in successful AJAX callbacks and
            # logs the Error object itself. ConsoleMessage.text omits its stack.
            for argument in message.args[:8]:
                try:
                    evidence = argument.evaluate("""value => {
                        if (!(value instanceof Error)) return null;
                        return [value.name, value.message, value.stack]
                            .filter(v => typeof v === "string").join("\\n").slice(0, 16000);
                    }""")
                    if evidence:
                        browser_error("console_error_object", evidence)
                except Exception:
                    diagnostic("console_error_object_unavailable")
            # Source location is emitted only as a JS basename plus numbers.
            location = message.location
            url = urlsplit(location.get("url", "")).path
            filename = url.rsplit("/", 1)[-1]
            if re.fullmatch(r"[A-Za-z0-9_.-]+\\.js", filename):
                diagnostic("console_origin:" + filename + ":" + str(location.get("lineNumber", 0))
                           + ":" + str(location.get("columnNumber", 0)))
    page.on("console", observe_console)
    page.add_init_script("""() => {
        // Observation only; no preventDefault, no replacement of handlers.
        window.addEventListener("unhandledrejection", event => {
            const reason = event.reason;
            console.error("CCPC_NATIVE_REJECTION", reason?.name || "Error",
                reason?.stack || "");
        });
    }""")
    def observe_response(response):
        if response.status >= 400 and response.url.startswith(base + "/"):
            path = urlsplit(response.url).path
            category = "asset" if path.startswith("/assets/") else "api" if path.startswith("/api/") else "socket" if path.startswith("/socket.io") else "file" if path.startswith("/files/") else "page"
            diagnostic("browser_response:" + category + ":" + str(response.status))
    page.on("response", observe_response)
    # Capture the actual throw location even when Frappe catches the error.
    # Resume every pause, without inspecting scopes or changing native code.
    debugger = context.new_cdp_session(page)
    scripts = {}
    reported = 0
    safe_functions = {
        "setup", "refresh", "constructor", "make", "make_menu", "make_menu_items",
        "set_title", "set_indicator", "is_title_editable", "set_primary_action",
        "refresh_follow", "get_follow_text", "make_navigation", "add_print",
        "add_duplicate", "add_open_sidebar", "add_follow", "add_auto_repeat",
        "make_customize_buttons", "setup_events", "setup_std_layout",
        "add_form_keyboard_shortcuts", "get_indicator", "can_print_doc",
        "can_create", "can_read", "get_docfield", "get_meta",
        "get_shortcut_group", "make_app_page", "add_menu_item", "add_shortcut",
        "get_docinfo", "get_doc", "get_role_permissions", "is_read_only",
        "fetch_permissions", "trigger_onload", "render_form", "FormViewers",
        "Toolbar", "Form", "Page", "AltShortcutGroup", "ScriptManager",
        "Layout", "extend", "each", "dispatch", "resolve", "callback", "success",
    }
    safe_properties = {
        "read", "write", "print", "email", "submit", "includes", "indexOf",
        "length", "fieldtype", "read_only", "set_only_once", "title_field",
        "form_navigation_buttons", "form_sidebar", "document_follow_notify",
        "can_create", "can_read", "can_print", "can_email", "can_delete",
        "permissions", "states", "style", "doctype", "name", "docstatus",
        "followed", "user", "user_info", "defaults", "sysdefaults",
        "desk_settings", "print_settings", "page", "wrapper", "sidebar",
        "parent", "get", "on", "off", "refresh", "classList", "dataset",
    }

    def script_parsed(event):
        name = urlsplit(event.get("url", "")).path.rsplit("/", 1)[-1]
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,150}\.js", name):
            scripts[event["scriptId"]] = name

    def exception_paused(event):
        nonlocal reported
        try:
            description = str((event.get("data") or {}).get("description", ""))
            if reported >= 12 or not any(kind in description for kind in ("TypeError", "RangeError", "ReferenceError", "SyntaxError")):
                return
            reported += 1
            browser_error("debugger_throw", description)
            for prop in re.findall(r"reading '([A-Za-z_][A-Za-z0-9_]{0,79})'", description):
                if prop in safe_properties:
                    diagnostic("debugger_property:" + prop)
            for frame in event.get("callFrames", [])[:10]:
                location = frame.get("location", {})
                script = scripts.get(location.get("scriptId"), "unknown")
                function = frame.get("functionName", "").rsplit(".", 1)[-1]
                if function not in safe_functions:
                    function = "other"
                diagnostic("debugger_frame:" + function + ":" + script + ":" +
                           str(int(location.get("lineNumber", 0)) + 1) + ":" +
                           str(int(location.get("columnNumber", 0)) + 1))
        finally:
            debugger.send("Debugger.resume")

    debugger.on("Debugger.scriptParsed", script_parsed)
    debugger.on("Debugger.paused", exception_paused)
    debugger.send("Debugger.enable")
    debugger.send("Debugger.setPauseOnExceptions", {"state": "all"})
    stage = "native Desk HTTP response"
    response = page.goto(base + "/desk/withdrawal-slip/" + quote(slip, safe=""),
                         wait_until="domcontentloaded")
    diagnostic("desk_status=" + str(response.status if response else "none"))
    diagnostic("desk_route=" + ("desk" if urlsplit(page.url).path.startswith("/desk") else "login" if urlsplit(page.url).path.startswith("/login") else "other"))
    assert response and response.status == 200
    stage = "native Desk form initialization"
    page.wait_for_function("""() => window.cur_frm &&
        cur_frm.doctype === 'Withdrawal Slip' &&
        cur_frm.doc && Boolean(window.frappe?.csrf_token)""", timeout=90000)
    stage = "native Desk form identity"
    print_identity = page.evaluate("""() => {
        const doc = frappe.model.get_doc(":Print Settings", "Print Settings");
        return Boolean(doc && doc.name === "Print Settings");
    }""")
    diagnostic("client_print_settings_identity_valid=" + str(print_identity))
    assert print_identity
    assert page.evaluate("cur_frm.doc.name") == slip
    assert page.evaluate("frappe.session.user") == user
    stage = "native Desk Stockroom actions"
    try:
        expect(stockroom_group(page).locator("button:visible")).to_be_visible(timeout=45000)
    except AssertionError:
        # Inspect only bounded booleans and counts, not document or user data.
        state = page.evaluate("""() => {
            const f = cur_frm, d = f.doc;
            const roles = frappe.user_roles || [];
            const group = document.querySelector('.inner-group-button[data-label="' + encodeURIComponent(__("Stockroom")) + '"]');
            const handlers = frappe.ui.form.handlers["Withdrawal Slip"] || {};
            return {
                standard_script_present: String(f.meta.__js || "").includes("add_material_return_buttons"),
                refresh_handlers: (handlers.refresh || []).length,
                setup_done: Boolean(f.setup_done),
                page_present: Boolean(f.page),
                layout_present: Boolean(f.layout),
                script_manager_present: Boolean(f.script_manager),
                client_read_permission: Boolean(f.perm?.[0]?.read),
                client_write_permission: Boolean(f.perm?.[0]?.write),
                docinfo_read_permission: Boolean(frappe.model.get_docinfo(f.doctype,d.name)?.permissions?.read),
                boot_doctype_read_permission: Boolean(frappe.boot.user.can_read?.includes(f.doctype)),
                meta_stockroom_read_permission: Boolean((f.meta.permissions || []).some(p => p.role === "Stockroom Personnel" && p.read && !p.if_owner)),
                workflow_read_only: Boolean(f.read_only),
                layout_override: Boolean(f.doctype_layout),
                issued_status: ["Fully Issued", "Issued with Shortage"].includes(d.status),
                same_company: Boolean(d.company && d.company === d.requesting_company),
                single_row: (d.items || []).length === 1,
                named_independent_actor: !["Guest", "Administrator", d.owner].includes(frappe.session.user),
                stockroom_role: roles.includes("Stockroom Personnel"),
                existing_document: !f.is_new(),
                dirty: f.is_dirty(),
                registered_return_button: Boolean(f.custom_buttons?.[__("Return Materials")]),
                registered_history_button: Boolean(f.custom_buttons?.[__("View Return History")]),
                registered_reversal_button: Boolean(f.custom_buttons?.[__("Reverse Material Return")]),
                group_present: Boolean(group),
                group_visible: Boolean(group?.getClientRects().length),
                groups_count: document.querySelectorAll(".inner-group-button").length
            };
        }""")
        for key, value in state.items():
            diagnostic("form_" + key + "=" + str(value))
        raise
    finally:
        debugger.send("Debugger.setPauseOnExceptions", {"state": "none"})
        debugger.send("Debugger.disable")
        debugger.detach()
    return context, page


def stockroom_group(page):
    # Native Frappe translates and URI-encodes group labels.
    encoded = page.evaluate('encodeURIComponent(__("Stockroom"))')
    return page.locator('.inner-group-button[data-label="' + encoded + '"]:visible')


def action(page, label, title):
    group = stockroom_group(page)
    group.locator("button").click()
    encoded = page.evaluate("(label) => encodeURIComponent(__(label))", label)
    with page.expect_response(lambda r: prefix + "get_return_context" in r.url and r.request.method == "POST") as info:
        group.locator('.dropdown-item[data-label="' + encoded + '"]').click()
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
        expect(dialog.locator('[data-fieldname="remaining"] .control-value:visible')).to_have_text("1")
        expect(dialog.locator('[data-fieldname="cost"] .control-value:visible')).to_have_text("PHP 125.00")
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
