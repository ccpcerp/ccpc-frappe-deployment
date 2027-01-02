"""Private billing acceptance stage A: real named-user API authorization.

Run only on a freshly recovered, isolated DEVELOPMENT copy under reviewed host
launcher guards. Does not create users, grant permissions, change flags, post
documents, call external services, or commit database writes. The application
authorization code uses FOR UPDATE; use ordinary transactions and roll back
after every API call instead of a READ ONLY transaction. This is service-level
testing with real user context, not browser login, HTTP or CSRF testing.
"""
import hashlib
import json
import os
import socket
import subprocess

PIN = "cf03e734be2b307249a0a15bd85a088f3d7b9777"
SITE = "development.localhost"
ISSUER = "Cagayan Corn Products Corporation"
REQUESTER = "Ricor Mills Corporation"
PAIR = [ISSUER, REQUESTER]
ROLES = {"preparer": "CCPC Billing Preparer", "checker": "Finance Controller"}
KEYS = tuple("ccpc_intercompany_" + suffix + "_review_pairs" for suffix in (
    "issue", "batch", "approval", "invoice_draft", "invoice_post",
    "correction", "correction_draft", "correction_post"))
PROTECTED = (
    "User", "Has Role", "User Permission", "Company", "Account", "Cost Center",
    "Item", "Customer", "Supplier", "Party Account", "Allowed To Transact With",
    "Withdrawal Slip", "Withdrawal Slip Item", "Stock Entry", "Stock Entry Detail",
    "Stock Ledger Entry", "Bin", "Intercompany Material Billing Batch",
    "Intercompany Material Billing Item", "CCPC Billing Correction Request",
    "Sales Invoice", "Sales Invoice Item", "Purchase Invoice", "Purchase Invoice Item",
    "GL Entry", "Payment Ledger Entry", "Payment Entry", "Journal Entry",
)

def need(ok, label):
    if not ok:
        raise RuntimeError(label)

def expected_role(actor, roles, grants, requested):
    if actor.casefold() in {"administrator", "guest"}:
        return "denied"
    if requested not in roles or "Stockroom Personnel" in roles:
        return "denied"
    return "pair" if set(PAIR).issubset(grants) else "empty"

def distinct_pairs(makers, checkers):
    return sum(m.casefold() != c.casefold() for m in makers for c in checkers)

def fingerprint(db):
    # Never output private rows or hashes; selected tables only, not whole DB.
    result = {}
    for dt in PROTECTED:
        need(db.table_exists(dt), "Protected table missing: " + dt)
        rows = db.sql("SELECT * FROM `tab" + dt + "` ORDER BY name", as_dict=True)
        data = json.dumps(rows, default=str, sort_keys=True, separators=(",", ":"))
        result[dt] = (len(rows), hashlib.sha256(data.encode()).hexdigest())
    return result

def inventory(db):
    roles = {}
    for user, role in db.sql("""
        SELECT u.name,r.role FROM `tabUser` u JOIN `tabHas Role` r ON r.parent=u.name
        WHERE u.enabled=1 AND r.parenttype='User' AND r.parentfield='roles'
        ORDER BY u.name,r.role
    """):
        roles.setdefault(user, set()).add(role)
    actors = {u: r for u, r in roles.items()
              if set(ROLES.values()).intersection(r) or "Stockroom Personnel" in r}
    grants = {}
    for user, company in db.sql("""
        SELECT user,for_value FROM `tabUser Permission`
        WHERE allow='Company' AND apply_to_all_doctypes=1
          AND IFNULL(applicable_for,'')=''
    """):
        grants.setdefault(user, set()).add(company)
    return actors, grants

def main():
    import frappe
    need(socket.gethostname() == os.environ["CCPC_LAB_APP_HOSTNAME"], "lab app identity")
    need(socket.gethostname() != "48a951912597", "persistent DEVELOPMENT refused")
    need(os.environ["CCPC_LAB_DB_HOSTNAME"] != os.environ["CCPC_LIVE_DB_HOSTNAME"],
         "distinct lab database required")
    need(subprocess.check_output(["git", "-C", "../apps/ccpcerp", "rev-parse", "HEAD"],
                                  text=True).strip() == PIN, "candidate pin")
    need(not subprocess.check_output(["git", "-C", "../apps/ccpcerp", "status",
                                      "--porcelain", "--untracked-files=all"],
                                      text=True).strip(), "candidate working tree changed")
    frappe.init(site=SITE, sites_path=".")
    connected = False
    try:
        need(frappe.conf.db_host == "mariadb", "lab DB alias")
        need(bool(frappe.conf.pause_scheduler) and bool(frappe.conf.disable_scheduler),
             "hold both lab scheduler flags before testing")
        need(not any(frappe.conf.get(k) for k in KEYS), "financial/issue gates must remain held")
        need(frappe.conf.get("ccpc_intercompany_ui_review_pairs") == [PAIR],
             "refresh private copy with actual UI configuration first")
        frappe.connect()
        db = frappe.db
        database, host = db.sql("SELECT DATABASE(), @@hostname")[0]
        connected = True
        need(host == os.environ["CCPC_LAB_DB_HOSTNAME"] and database == frappe.conf.db_name,
             "lab database identity")
        from ccpcerp.ccpc_erp import intercompany_billing_api as api
        from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
        from ccpcerp.ccpc_erp.intercompany_billing_authority import require_distinct_billing_review
        from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError
        from frappe.utils import getdate, get_first_day, get_last_day
        from rq import Queue, Worker
        from frappe.utils.background_jobs import get_redis_conn
        conn = get_redis_conn()
        need(conn.ping() and not Worker.all(connection=conn),
             "lab worker must remain held")
        need(not any(q.count for q in Queue.all(connection=conn)), "lab queue not empty")
        frappe.set_user("Administrator")
        before = fingerprint(db)
        actors, grants = inventory(db)
        db.rollback()
        month = str(get_first_day(getdate()))
        checks = 0
        eligible = {key: [] for key in ROLES}
        def act(user, fn):
            db.rollback()
            frappe.set_user(user)
            try:
                return fn()
            finally:
                db.rollback()
                frappe.set_user("Administrator")
                db.rollback()
        def expect_error(user, fn, error, label):
            try:
                act(user, fn)
            except error:
                return
            raise RuntimeError(label)
        for role_key, role in ROLES.items():
            for user in sorted(set(actors) | {"Administrator", "Guest"}):
                wanted = expected_role(user, actors.get(user, set()),
                                       grants.get(user, set()), role)
                fn = lambda: api.list_billing_pairs(role_key)
                if wanted == "denied":
                    expect_error(user, fn, frappe.PermissionError, "unauthorized actor accepted")
                else:
                    actual = act(user, fn)
                    if wanted == "empty":
                        need(actual == [], "missing Company grants not enforced")
                        expect_error(user, lambda: api.get_billing_context(
                            ISSUER, REQUESTER, month, role_key), frappe.PermissionError,
                            "unauthorized context accepted")
                    else:
                        need(actual == [{"issuing": ISSUER, "requesting": REQUESTER}],
                             "authorized pair mismatch")
                        context = act(user, lambda: api.get_billing_context(
                            ISSUER, REQUESTER, month, role_key))
                        need(context["issuing"] == ISSUER and context["requesting"] == REQUESTER
                             and context["month"] == month and context["currency"] == "PHP",
                             "authorized context mismatch")
                        eligible[role_key].append(user)
                checks += 1
        print("ACTUAL NAMED-USER API CASES: PASS", checks, flush=True)
        for key, users in eligible.items():
            print(key, "eligible:", len(users))
        pairs = distinct_pairs(eligible["preparer"], eligible["checker"])
        need(pairs > 0, "no distinct authorized maker/checker")
        maker, checker = next((m,c) for m in eligible["preparer"]
                              for c in eligible["checker"] if m.casefold() != c.casefold())
        need(require_distinct_billing_review(maker, checker) == (maker, checker),
             "distinct actor validation")
        expect_error(maker, lambda: require_distinct_billing_review(maker,maker),
                     frappe.PermissionError, "same maker/checker accepted")
        print("MAKER CHECKER SEPARATION: PASS", flush=True)
        legacy = db.sql("""
            SELECT DISTINCT billing_month FROM `tabIntercompany Material Billing Batch`
            WHERE issuing_company=%s AND requesting_company=%s
              AND IFNULL(review_scope_key,'')=''
        """, tuple(PAIR), pluck=True)
        db.rollback()
        for m in legacy:
            expect_error(maker, lambda: api.get_billing_context(ISSUER, REQUESTER,
                         str(get_first_day(m)), "preparer"), frappe.ValidationError,
                         "legacy billing context accepted")
        print("LEGACY SCOPE REFUSAL: PASS", len(legacy), flush=True)
        # This is a configuration readiness probe, not approval to create bills.
        def finance():
            doc = frappe.new_doc("Intercompany Material Billing Batch")
            a = drafts._defaults(doc, ISSUER)
            z = drafts._defaults(doc, REQUESTER)
            drafts._party(doc, "Customer", REQUESTER, ISSUER, a.receivable_account)
            drafts._party(doc, "Supplier", ISSUER, REQUESTER, z.payable_account)
        finance_ok = False
        for actor in eligible["checker"]:
            try:
                act(actor, finance)
                finance_ok = True
            except (frappe.ValidationError, frappe.PermissionError, ReturnPolicyError):
                pass
        print("ACCOUNT / COST CENTER / INTERNAL PARTY CHECK:",
              "PASS" if finance_ok else "HOLD", flush=True)
        start, end = get_first_day(getdate()), get_last_day(getdate())
        source = db.sql("""
            SELECT d.stock_uom,COUNT(*)
            FROM `tabStock Entry` s JOIN `tabWithdrawal Slip` w ON w.name=s.withdrawal_slip
            JOIN `tabStock Entry Detail` d ON d.parent=s.name AND d.parenttype='Stock Entry'
            WHERE s.docstatus=1 AND s.purpose='Material Issue' AND s.company=%s
              AND w.requesting_company=%s AND s.posting_date BETWEEN %s AND %s
              AND NOT EXISTS (SELECT 1 FROM `tabIntercompany Material Billing Item` b
                              WHERE b.stock_entry_detail=d.name)
            GROUP BY d.stock_uom
        """, (ISSUER, REQUESTER, start, end))
        print("CURRENT MONTH UNCLAIMED SOURCE ROWS:", sum(int(n) for _,n in source))
        print("CURRENT MONTH SOURCE UOM COUNT:", len(source))
        print("MONTH CLOSED:", getdate() > end)
        # All item master candidates are merely counts, never an automatic mapping.
        candidates = db.sql("""
            SELECT stock_uom,COUNT(*) FROM `tabItem`
            WHERE disabled=0 AND is_stock_item=0 AND is_fixed_asset=0
              AND is_sales_item=1 AND is_purchase_item=1
              AND has_serial_no=0 AND has_batch_no=0
            GROUP BY stock_uom
        """)
        print("RECHARGE MASTER CANDIDATE COUNT:", sum(int(n) for _,n in candidates))
        print("RECHARGE CONFIGURED:", bool(frappe.conf.get("ccpc_intercompany_recharge_review_item")
                  or frappe.conf.get("ccpc_intercompany_recharge_review_items_by_uom")))
        db.rollback()
        need(fingerprint(db) == before, "protected records changed")
        print("PROTECTED RECORD FINGERPRINTS: PASS", len(PROTECTED), flush=True)
        print("STAGE A AUTHORIZATION: PASS; FINANCIAL LIFECYCLE NOT RUN", flush=True)
    finally:
        if connected:
            frappe.db.rollback()
        frappe.destroy()

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # No business row values, private accounts or raw traceback in output.
        print("STAGE A STOP:", str(exc) if type(exc) is RuntimeError else type(exc).__name__,
              flush=True)
        raise SystemExit(1)
