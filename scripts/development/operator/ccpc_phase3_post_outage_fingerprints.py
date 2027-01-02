"""Read-only actual DEVELOPMENT comparison against the accepted private clone baseline.

Exact original DEV container and DB hostname required. Host-side mount/network
and recovery guards are separate prerequisites. No mutation or approval implied.
"""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from urllib.parse import urlsplit

import frappe

BENCH = Path("/workspace/development/frappe-bench")
SITES = ("development.localhost", "ccpc-integration2.localhost")
OLD = "e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
NEW = "cf03e734be2b307249a0a15bd85a088f3d7b9777"
PATCH = "ccpcerp.patches.v1_0.create_department_accounting_dimension"
RECEIPT = BENCH / ".ccpc-phase3-private-baseline.json"
UI_KEY = "ccpc_intercompany_ui_review_pairs"
PAIR = [["Cagayan Corn Products Corporation", "Ricor Mills Corporation"]]
BEFORE_UI = BENCH / ".ccpc-billing-config-before-xeozkkou/site_config.json"
TABLES = (
    "Company", "Department", "Equipment Registry", "Item", "Warehouse",
    "Account", "Stock Entry", "Stock Entry Detail", "Stock Ledger Entry",
    "GL Entry", "Bin", "Withdrawal Slip", "Payment Ledger Entry",
    "Sales Invoice", "Sales Invoice Item", "Purchase Invoice",
    "Purchase Invoice Item", "Payment Entry", "Payment Entry Reference",
    "Journal Entry", "Journal Entry Account", "Intercompany Material Billing Batch",
    "Intercompany Material Billing Item",
)


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, default=str, ensure_ascii=False,
                                     sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def quote(value):
    return chr(96) + value.replace(chr(96), chr(96) * 2) + chr(96)


def columns(dt):
    return [r[0] for r in frappe.db.sql("SHOW COLUMNS FROM " + quote("tab" + dt))]


def rows(dt, fields):
    require("name" in fields, "No stable record identity: " + dt)
    return frappe.db.sql("SELECT " + ", ".join(map(quote, fields)) +
                         " FROM " + quote("tab" + dt) + " ORDER BY name")


def fingerprint(dt, fields):
    data = rows(dt, fields)
    return {"columns": fields, "count": len(data), "digest": digest(data),
            "field_digests": {f: digest([r[i] for r in data])
                              for i, f in enumerate(fields)}}


def patch_snapshot(fields):
    index = fields.index("name")
    return {r[index]: digest(r) for r in rows("Patch Log", fields)}


def config_snapshot(site):
    current = BENCH / "sites" / site / "site_config.json"
    common = BENCH / "sites" / "common_site_config.json"
    require(all(p.is_file() and not p.is_symlink() for p in (current, common)), "Unsafe config path")
    if site == "development.localhost":
        require(BEFORE_UI.is_file() and not BEFORE_UI.is_symlink() and not BEFORE_UI.stat().st_mode & 0o077, "Unsafe pre-UI backup")
        original = BEFORE_UI.read_bytes()
        expected = json.loads(original)
        require(UI_KEY not in expected and not any(k.startswith("ccpc_intercompany") for k in json.loads(common.read_bytes())), "Unexpected pre-UI configuration")
        expected[UI_KEY] = PAIR
        require(json.loads(current.read_bytes()) == expected, "Unexpected billing configuration change")
        print(site, "ONLY APPROVED UI CONFIG DELTA: PASS", flush=True)
        return {"site_config.json": hashlib.sha256(original).hexdigest(), "common_site_config.json": hashlib.sha256(common.read_bytes()).hexdigest()}
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (current, common)}


def ips(host, port):
    return {r[4][0] for r in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}


def open_site(site):
    frappe.init(site=site, sites_path=".")
    require(frappe.conf.db_host == "mariadb" and not frappe.conf.db_socket
            and int(frappe.conf.db_port or 3306) == 3306, "Unexpected DB endpoint")
    for key, alias in (("redis_cache", "redis-cache"), ("redis_queue", "redis-queue")):
        url = urlsplit(frappe.conf.get(key) or "")
        require(url.scheme == "redis" and url.hostname and (url.port or 6379) == 6379
                and ips(url.hostname, 6379) == ips(alias, 6379),
                "Unexpected isolated Redis endpoint: " + key)
    keys = {k: v for k, v in frappe.conf.items() if k.startswith("ccpc_intercompany")}
    require(keys == ({UI_KEY: PAIR} if site == "development.localhost" else {}), "Unexpected intercompany opt-in configuration")
    frappe.connect()
    frappe.db.sql("START TRANSACTION READ ONLY")


def table_inventory():
    available = set(frappe.db.get_tables())
    require(all("tab" + dt in available for dt in TABLES), "Protected table missing")
    result = set(TABLES)
    # Include actual Withdrawal Slip child tables rather than guessing their names.
    for field in frappe.get_meta("Withdrawal Slip", cached=False).fields:
        if field.fieldtype in ("Table", "Table MultiSelect") and field.options:
            require("tab" + field.options in available, "Withdrawal child table missing")
            result.add(field.options)
    return sorted(result)


def run(mode):
    require(socket.gethostname() == "48a951912597", "Wrong original DEVELOPMENT Frappe container")
    require(os.environ.get("CCPC_DEV_DB_HOSTNAME"), "Original DB hostname required")
    require(Path.cwd() == BENCH / "sites", "Wrong rehearsal working directory")
    expected = OLD if mode == "before" else NEW
    head = subprocess.check_output(["git", "-C", str(BENCH / "apps/ccpcerp"),
                                    "rev-parse", "HEAD"], text=True).strip()
    require(head == expected, "Unexpected application revision")
    prior = None
    if mode in ("before", "compare"):
        require(RECEIPT.is_file() and not RECEIPT.is_symlink()
                and not RECEIPT.stat().st_mode & 0o077, "Untrusted private baseline")
        prior = json.loads(RECEIPT.read_text())
        require(prior["source"] == OLD, "Unexpected baseline source")
    else:
        require(not RECEIPT.exists(), "Preserve existing baseline receipt")
    output = {"source": OLD, "sites": {}}
    failed = False
    for site in SITES:
        begun = False
        try:
            open_site(site)
            begun = True
            db, host = frappe.db.sql("SELECT DATABASE(), @@hostname")[0]
            require(db == frappe.conf.db_name and host == os.environ["CCPC_DEV_DB_HOSTNAME"],
                    "Unexpected restored database identity")
            if mode == "capture":
                inventory = {dt: fingerprint(dt, columns(dt)) for dt in table_inventory()}
                patch_fields = columns("Patch Log")
                output["sites"][site] = {
                    "tables": inventory, "patch_columns": patch_fields,
                    "patch_rows": patch_snapshot(patch_fields),
                    "config": config_snapshot(site),
                }
                print(site, "protected tables:", len(inventory),
                      "rows:", sum(x["count"] for x in inventory.values()), flush=True)
            else:
                state = prior["sites"][site]
                changes = []
                for dt, old in state["tables"].items():
                    if not set(old["columns"]).issubset(columns(dt)):
                        changes.append(dt + ": missing old columns")
                        continue
                    current = fingerprint(dt, old["columns"])
                    if current != old:
                        fields = [k for k in old["columns"]
                                  if old["field_digests"][k] != current["field_digests"][k]]
                        changes.append(dt + ": count " + str(old["count"]) + " -> " +
                                       str(current["count"]) + "; fields " + ", ".join(fields))
                current_patches = patch_snapshot(state["patch_columns"])
                if any(current_patches.get(k) != v for k, v in state["patch_rows"].items()):
                    changes.append("Historical Patch Log rows changed")
                if config_snapshot(site) != state["config"]:
                    changes.append("Site/shared configuration changed")
                if mode == "before":
                    if set(current_patches) != set(state["patch_rows"]):
                        changes.append("Historical Patch Log inventory changed")
                    if changes:
                        failed = True
                        for line in changes:
                            print(site, "REVIEW:", line, flush=True)
                    else:
                        print(site, "ORIGINAL BASELINE RECORDS AND CONFIG: PASS", flush=True)
                    continue
                from ccpcerp.patches.v1_0 import create_department_accounting_dimension as repair
                require(repair._existing_dimension() is not None
                        and not repair._missing_fields(sorted(set(repair.get_doctypes_with_dimensions())))
                        and repair._budget_options().count("Department") == 1,
                        "Department schema not accepted")
                logs = frappe.get_all("Patch Log", filters={"patch": PATCH}, fields=["skipped"])
                require(len(logs) == 1 and not logs[0].skipped, "Department patch log invalid")
                require(frappe.get_meta("Equipment Registry", cached=False).allow_import,
                        "Equipment import metadata missing")
                grants = frappe.get_all("Custom DocPerm", filters={"parent": "Equipment Registry"},
                                       fields=["role", "permlevel", "if_owner", "read", "create", "write", "import"])
                managers = [r for r in grants if r.role == "System Manager"
                            and not r.permlevel and not r.if_owner]
                require(len(managers) == 1 and all(managers[0].get(k)
                        for k in ("read", "create", "write", "import"))
                        and sum(bool(r.get("import")) for r in grants) == 1,
                        "Unexpected Equipment import permissions")
                require(all(frappe.db.table_exists(dt) for dt in
                            ("CCPC Material Return", "CCPC Material Return Reversal",
                             "CCPC Billing Correction Request")), "New schema missing")
                if changes:
                    failed = True
                    for line in changes:
                        print(site, "REVIEW:", line, flush=True)
                else:
                    print(site, "OLD COLUMN RECORD FINGERPRINTS: PASS", flush=True)
                print(site, "Department / Equipment / new schema: PASS", flush=True)
        finally:
            if begun:
                frappe.db.rollback()
            frappe.destroy()
    if mode == "capture":
        fd = os.open(RECEIPT, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(output, f, sort_keys=True)
        print("PRIVATE PRE-MIGRATION BASELINE: PASS", flush=True)
    else:
        require(not failed, "Historical changes require review")
        print("BOTH SITES PROTECTED RECORD COMPARISON: PASS", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        require(len(sys.argv) == 2 and sys.argv[1] == "compare", "Invalid mode")
        run(sys.argv[1])
    except Exception as exc:
        print("STOP:", type(exc).__name__ + (": " + str(exc) if type(exc) is RuntimeError else ""),
              file=sys.stderr)
        sys.exit(1)
