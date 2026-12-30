"""Hosted-only real Frappe/MariaDB readiness bridge test.

Uses the admitted reconstructed public synthetic seed; no plant records.
No billing or inventory transaction, no live-site entrypoint.
"""
import os
from pathlib import Path
import subprocess
import sys

import frappe

SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
PIN = "502e017371ac51e924649388861c3fc6cf15e94c"
PREPARER = "CCPC Billing Preparer"
CHECKER = "Finance Controller"
STOCKROOM = "Stockroom Personnel"
READER = "CCPC CI Readiness Item Reader"
ACTORS = {"stock": "ci-readiness-stock@example.invalid",
          "maker": "ci-readiness-maker@example.invalid",
          "checker": "ci-readiness-checker@example.invalid"}
MARKER = "CCPC_BILLING_READINESS_NATIVE_PASS"


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def connect():
    frappe.init(SITE, sites_path=".")
    frappe.connect()
    require(frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
            and frappe.db.sql("SELECT DATABASE()")[0][0] == DB,
            "Unexpected synthetic DB")
    require(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler,
            "Scheduler must remain held")
    require(not any(v for k, v in frappe.conf.items() if k.startswith("ccpc_intercompany_")),
            "Intercompany config must remain disabled")
    frappe.set_user("Administrator")


def protected():
    names = ("Company", "Item", "User", "Has Role", "User Permission", "Custom DocPerm",
             "Stock Entry", "Stock Ledger Entry", "GL Entry", "Bin", "Sales Invoice",
             "Purchase Invoice", "Payment Ledger Entry", "Intercompany Material Billing Batch",
             "Intercompany Material Billing Item", "CCPC Billing Correction Request")
    return {dt: frappe.db.sql("SELECT * FROM `tab" + dt + "` ORDER BY name")
            for dt in names}


def fixture():
    from frappe.installer import install_app
    from frappe.permissions import add_permission

    require(set(frappe.get_installed_apps()) == {"frappe", "erpnext"}, "Fresh app seed required")
    require(frappe.db.count("Company") == 0 and frappe.db.count("Item") == 0,
            "Unexpected business records")
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    require(set(frappe.get_installed_apps()) == {"frappe", "erpnext", "ccpcerp"},
            "Exact candidate installation incomplete")
    # Reuse the native setup-wizard reference initialization already accepted
    # by the historical DEVELOPMENT upgrade fixture. These are synthetic
    # runner-local masters, not live Company or warehouse changes.
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    for preset in get_preset_records("Philippines"):
        if preset.get("doctype") in ("Warehouse Type", "Stock Entry Type"):
            if not frappe.db.exists(preset["doctype"], preset["name"]):
                frappe.get_doc(preset).insert()
    require(frappe.db.exists("Warehouse Type", "Transit"), "Missing native Transit preset")
    companies = []
    for name, abbr in (("CI Readiness Issuer", "CIRI"), ("CI Readiness Buyer", "CIRB")):
        companies.append(frappe.get_doc(dict(doctype="Company", company_name=name, abbr=abbr,
                         default_currency="PHP", country="Philippines",
                         create_chart_of_accounts_based_on="Standard Template",
                         chart_of_accounts="Standard")).insert().name)
    if not frappe.db.exists("UOM", "Nos"):
        frappe.get_doc(dict(doctype="UOM", uom_name="Nos", must_be_whole_number=1)).insert()
    group = frappe.get_doc(dict(doctype="Item Group", item_group_name="CI Readiness Materials",
                                is_group=0)).insert().name
    source = frappe.get_doc(dict(doctype="Item", item_code="CI-READINESS-SOURCE",
                  item_name="Synthetic readiness source", item_group=group, stock_uom="Nos",
                  is_stock_item=1, valuation_method="Moving Average")).insert()
    recharge = frappe.get_doc(dict(doctype="Item", item_code="CI-READINESS-RECHARGE",
                  item_name="Synthetic readiness recharge", item_group=group, stock_uom="Nos",
                  is_stock_item=0, is_fixed_asset=0, is_sales_item=1, is_purchase_item=1)).insert()
    for role in (STOCKROOM, PREPARER, CHECKER, READER):
        if not frappe.db.exists("Role", role):
            frappe.get_doc(dict(doctype="Role", role_name=role, desk_access=1)).insert()
    add_permission("Item", READER, 0)
    rights = frappe.db.get_value("Custom DocPerm",
             {"parent": "Item", "role": READER, "permlevel": 0},
             ["read", "write", "create", "delete"], as_dict=True)
    require(rights.read and not any(rights[k] for k in ("write", "create", "delete")),
            "Unexpected fixture Item permission")
    for label, roles in (("stock", [STOCKROOM]), ("maker", [PREPARER]),
                         ("checker", [CHECKER, READER])):
        actor = ACTORS[label]
        frappe.get_doc(dict(doctype="User", email=actor, first_name="Synthetic " + label,
                            enabled=1, user_type="System User", send_welcome_email=0,
                            roles=[dict(role=role) for role in roles])).insert()
        for company in companies:
            frappe.get_doc(dict(doctype="User Permission", user=actor, allow="Company",
                                for_value=company, apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    frappe.clear_cache(doctype="Item")
    for actor in ACTORS.values():
        frappe.clear_cache(user=actor)
    frappe.db.rollback()
    return companies, source.name, recharge.name


def review(companies, source, recharge, *, approved=True):
    from ccpc_billing_readiness_native import review_admitted_snapshot
    # All fixture writes have already been committed. The review is a
    # separate read-only snapshot on this dedicated disposable connection.
    frappe.db.rollback()
    identity = tuple(frappe.db.sql("SELECT DATABASE(), @@hostname")[0])
    frappe.db.rollback()
    require(identity[0] == DB, "Wrong database identity")
    require(frappe.db.sql("SELECT @@tx_isolation")[0][0] == "REPEATABLE-READ",
            "Unexpected transaction isolation")
    frappe.db.rollback()
    frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    try:
        before = protected()
        result = review_admitted_snapshot(frappe, expected_site=SITE, expected_identity=identity,
                    issuing=companies[0], requesting=companies[1],
                    intended_item_codes=[source],
                    approved_by_uom={"Nos": recharge} if approved else {})
        require(protected() == before, "Readiness inspection changed protected records")
        require(frappe.session.user == "Administrator"
                and result["native_permission_observation"]
                and not result["permission_freshness_verified_by_bridge"]
                and not result["live_release_authorized"], "Readiness boundary mismatch")
        require(not any(identifier in repr(result) for identifier in (*ACTORS.values(), source, recharge)),
                "Private inventory identity leaked into result")
        return result
    finally:
        frappe.db.rollback()


def run():
    companies, source, recharge = fixture()
    positive = review(companies, source, recharge)
    require(positive["inventory_gates_pass"] and positive["stockroom_count"] == 1
            and positive["distinct_readable_pair_count"] == 1, "Native positive readiness failed")
    print("CCPC_READINESS_NATIVE_ALLOWED_PASS", flush=True)
    missing = review(companies, source, recharge, approved=False)
    require(not missing["inventory_gates_pass"] and not missing["gates"]["recharge_master_coverage"]
            and missing["uom_coverage"]["Nos"]["candidate_count"] >= 1,
            "Unapproved recharge candidate accepted")
    print("CCPC_READINESS_UNAPPROVED_RECHARGE_PASS", flush=True)
    # Restrict only the synthetic checker to the source Item; native Item
    # User Permission evaluation must deny access to the recharge.
    frappe.get_doc(dict(doctype="User Permission", user=ACTORS["checker"], allow="Item",
                        for_value=source, apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    frappe.clear_cache(user=ACTORS["checker"])
    frappe.db.rollback()
    denied = review(companies, source, recharge)
    require(denied["gates"]["distinct_billing_actors"]
            and denied["gates"]["recharge_master_coverage"]
            and not denied["gates"]["distinct_checker_with_item_read"]
            and not denied["inventory_gates_pass"], "Native Item permission denial not respected")
    print("CCPC_READINESS_NATIVE_ITEM_DENIAL_PASS", flush=True)
    grant = frappe.db.get_value("User Permission",
                {"user": ACTORS["stock"], "allow": "Company", "for_value": companies[1]}, "name")
    require(bool(grant), "Synthetic Stockroom grant missing")
    frappe.delete_doc("User Permission", grant)
    frappe.db.commit()
    frappe.clear_cache(user=ACTORS["stock"])
    frappe.db.rollback()
    revoked = review(companies, source, recharge)
    require(not revoked["gates"]["stockroom"] and not revoked["inventory_gates_pass"],
            "Revoked Company grant accepted")
    print("CCPC_READINESS_STOCKROOM_REVOCATION_PASS", flush=True)
    for dt in ("Stock Entry", "Stock Ledger Entry", "GL Entry", "Sales Invoice",
               "Purchase Invoice", "Payment Ledger Entry", "Intercompany Material Billing Batch",
               "CCPC Billing Correction Request"):
        require(frappe.db.count(dt) == 0, "Unexpected synthetic business transaction")
    print(MARKER, flush=True)


if __name__ == "__main__":
    require(os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
            and os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
            and os.environ.get("CCPC_BILLING_READINESS_NATIVE_REVIEW") == "1",
            "Hosted review only")
    require(len(sys.argv) == 1 and Path.cwd() == Path(os.environ["BENCH_DIR"]).resolve() / "sites",
            "Unexpected working directory")
    require(subprocess.check_output(["git", "-C", "../apps/ccpcerp", "rev-parse", "HEAD"],
                                    text=True).strip() == PIN, "Unexpected candidate")
    operator = Path(__file__).resolve().parents[2] / "development" / "operator"
    require((operator / "ccpc_billing_readiness_native.py").is_file(), "Missing reviewed bridge")
    sys.path.insert(0, str(operator))
    connect()
    try:
        run()
    finally:
        frappe.db.rollback()
        frappe.destroy()
