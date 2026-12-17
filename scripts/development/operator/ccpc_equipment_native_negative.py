"""Synthetic native importer acceptance, only in a fresh isolated negative-test lab.

Host orchestration must independently verify the disposable image, network,
mounts and database. Never run against persistent DEVELOPMENT, PRODUCTION or
the retained positive rehearsal. No private business data is required.
"""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path

SITE = "ccpc-equipment-negative.localhost"
DB = "ccpc_equipment_negative"
BENCH = Path("/home/frappe/frappe-bench")
DT = "Equipment Registry"
HEADERS = ("Equipment Number", "Equipment Description", "Company",
           "Department", "Status", "Section")
PINS = {
    "apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":
        "b9ff26b8de5f665b97db552f58f0e72e2dee6ce8",
    "apps/ccpcerp/ccpcerp/setup.py":
        "98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b",
    "apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.py":
        "a44f94a54f8f5db3d170df5f3c6870d231acf6f6",
    "apps/ccpcerp/ccpcerp/ccpc_erp/equipment_costing.py":
        "be1201e880874135e1be3527beb7c1b24253d673",
    "apps/frappe/frappe/core/doctype/data_import/importer.py":
        "93732b01bed701d8cfc6b4d549b3bb73f98532d3",
    "apps/frappe/frappe/core/doctype/data_import/data_import.py":
        "d898c54e472e330b319c688b8dd1e21d63e79cb7",
}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def blob(path):
    b = path.read_bytes()
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def run():
    import frappe
    from frappe.utils.file_manager import save_file
    from ccpcerp.setup import ensure_equipment_import_permission

    frappe.init(site=SITE, sites_path=str(BENCH / "sites"))
    connected = False
    try:
        need(frappe.local.site == SITE and frappe.conf.db_name == DB,
             "Wrong disposable site/database")
        need(frappe.conf.db_host == "127.0.0.1" and int(frappe.conf.db_port or 3306) == 3306,
             "Wrong database endpoint")
        need(frappe.conf.redis_cache == "redis://127.0.0.1:13000"
             and frappe.conf.redis_queue == "redis://127.0.0.1:11000"
             and frappe.conf.redis_socketio == "redis://127.0.0.1:11000",
             "Wrong Redis endpoints")
        need(int(frappe.conf.pause_scheduler or 0) == 1
             and int(frappe.conf.disable_scheduler or 0) == 1, "Scheduler not held")
        frappe.connect()
        connected = True
        frappe.set_user("Administrator")
        need(frappe.db.sql("SELECT DATABASE()")[0][0] == DB, "Wrong connected database")
        need({"frappe", "erpnext", "ccpcerp"}.issubset(set(frappe.get_installed_apps())),
             "Required apps absent")
        for dt in (DT, "Company", "Department", "CCPC Section"):
            need(frappe.db.count(dt) == 0, "Nonempty synthetic baseline: " + dt)
        need(frappe.db.count("Data Import", {"reference_doctype": DT}) == 0,
             "Prior import exists; no replay")
        ensure_equipment_import_permission()
        need(frappe.get_meta(DT).allow_import and frappe.has_permission(DT, "import"),
             "Import permission absent")
        # Minimal synthetic organizational fixtures, not accounting setup.
        a, b = "CCPC Synthetic Negative A", "CCPC Synthetic Negative B"
        da, db = "Synthetic Dept A - SNA", "Synthetic Dept B - SNB"
        for company, abbr, department in ((a, "SNA", da), (b, "SNB", db)):
            c = frappe.new_doc("Company")
            c.update({"name": company, "company_name": company, "abbr": abbr,
                      "country": "Philippines", "default_currency": "PHP", "is_group": 0})
            c.db_insert()
            d = frappe.new_doc("Department")
            d.update({"name": department, "department_name": department.rsplit(" - ", 1)[0],
                      "company": company, "is_group": 0, "disabled": 0})
            d.db_insert()

        def section(label, department, company, disabled=0):
            return frappe.get_doc({"doctype": "CCPC Section", "section_name": label,
                                   "department": department, "company": company,
                                   "disabled": disabled}).insert().name

        sa = section("Synthetic Valid", da, a)
        sb = section("Synthetic Other", db, b)
        sd = section("Synthetic Retry", da, a, 1)
        frappe.db.commit()

        def snapshot():
            return {r["name"]: dict(r) for r in
                    frappe.get_all(DT, fields=["*"], order_by="name asc")}

        def row(tag, description="Synthetic fixture", company=a, department=da, sec=sa):
            return (tag, description, company, department, "Active", sec)

        def prepare(label, rows):
            buf = io.StringIO(newline="")
            writer = csv.writer(buf)
            writer.writerow(HEADERS)
            writer.writerows(rows)
            raw = buf.getvalue().encode("utf-8")
            di = frappe.get_doc({"doctype": "Data Import", "reference_doctype": DT,
                                 "import_type": "Insert New Records", "mute_emails": 1,
                                 "submit_after_import": 0, "delimiter_options": ",",
                                 "use_csv_sniffer": 0}).insert()
            f = save_file("synthetic-negative-" + label + ".csv", raw,
                          "Data Import", di.name, is_private=1, df="import_file")
            p = Path(f.get_full_path()).resolve(strict=True)
            root = (BENCH / "sites" / SITE / "private" / "files").resolve()
            need(f.is_private and p.is_relative_to(root) and p.read_bytes() == raw,
                 "Synthetic attachment mismatch")
            di.import_file = f.file_url
            di.save()
            need(di.payload_count == len(rows), "Payload count mismatch")
            frappe.db.commit()
            return di.name, p, raw

        def execute(name, p, raw, count, blocked=False):
            need(p.read_bytes() == raw, "Attachment bytes changed")
            di = frappe.get_doc("Data Import", name)
            need(di.import_type == "Insert New Records" and di.payload_count == count,
                 "Import type/count changed")
            di.set_delimiters_flag()
            importer = di.get_importer()
            payloads = importer.import_file.get_payloads_for_import()
            warnings = [w for w in importer.import_file.get_warnings() if w.get("type") != "info"]
            need(len(payloads) == count and bool(warnings) == blocked,
                 "Unexpected native preview outcome")
            if blocked:
                need(any(w.get("row") == 3 for w in warnings), "Expected warning row absent")
            importer.import_data()
            frappe.db.commit()
            # Native warning early-return does not call after_import.
            frappe.flags.in_import = False
            frappe.flags.mute_emails = False
            di.reload()
            logs = [dict(x) for x in frappe.get_all(
                "Data Import Log", filters={"data_import": name},
                fields=["name", "success", "docname", "row_indexes", "exception"],
                order_by="name asc")]
            return di, logs

        def outcome(logs):
            result = {}
            for log in logs:
                indexes = json.loads(log["row_indexes"])
                need(len(indexes) == 1 and indexes[0] not in result,
                     "Duplicate or malformed native log indexes")
                result[indexes[0]] = bool(log["success"])
            return result

        def assert_success_doc(logs, index, tag):
            need(any(json.loads(l["row_indexes"]) == [index] and l["success"]
                     and l["docname"] == tag for l in logs), "Success log identity mismatch")

        # 1: existing seed inserted through native importer.
        seed = prepare("seed", [row("SYN-NEG-BASE")])
        di, logs = execute(*seed, 1)
        need(di.status == "Success" and outcome(logs) == {2: True}, "Seed import failed")
        assert_success_doc(logs, 2, "SYN-NEG-BASE")
        base = snapshot()
        need(set(base) == {"SYN-NEG-BASE"}, "Seed baseline mismatch")

        # 2: a missing link blocks the entire import, even a valid first row.
        missing = prepare("missing", [row("SYN-NEG-BLOCKED-VALID"),
                                     row("SYN-NEG-MISSING", sec="SYN-NONEXISTENT-SECTION")])
        di, logs = execute(*missing, 2, blocked=True)
        need(not logs and bool(di.template_warnings) and snapshot() == base,
             "Blocking warning allowed a write")
        print("PASS: missing link blocked entire native import", flush=True)

        # 3: a duplicate existing tag must not update its description.
        dup = prepare("duplicate", [row("SYN-NEG-BASE", "Attempted overwrite")])
        di, logs = execute(*dup, 1)
        need(di.status == "Error" and outcome(logs) == {2: False}
             and snapshot() == base, "Duplicate changed existing equipment")
        need(any(x in (logs[0]["exception"] or "") for x in
                 ("DuplicateEntryError", "UniqueValidationError")), "Duplicate error not established")
        print("PASS: duplicate native insert rejected; existing full row unchanged", flush=True)

        # 4: both organizational links exist but are inconsistent.
        mismatch = prepare("mismatch", [row("SYN-NEG-COMPANY", company=b),
                                        row("SYN-NEG-SECTION", sec=sb)])
        di, logs = execute(*mismatch, 2)
        need(di.status == "Error" and outcome(logs) == {2: False, 3: False}
             and snapshot() == base, "Invalid organizational assignment imported")
        errors = {json.loads(l["row_indexes"])[0]: l["exception"] or "" for l in logs}
        need("does not belong to Company" in errors[2]
             and "Section must belong to the selected Department and Company" in errors[3],
             "Expected controller rejection not established")
        print("PASS: existing mismatched Company/Department/Section rejected", flush=True)

        # 5: valid rows surround a row referencing an existing disabled section.
        mixed = prepare("mixed", [row("SYN-NEG-FIRST"),
                                 row("SYN-NEG-RETRY", sec=sd),
                                 row("SYN-NEG-LAST")])
        di, logs = execute(*mixed, 3)
        need(di.status == "Partial Success" and outcome(logs) == {2: True, 3: False, 4: True},
             "Unexpected partial import result")
        for i, tag in ((2, "SYN-NEG-FIRST"), (4, "SYN-NEG-LAST")):
            assert_success_doc(logs, i, tag)
        need(any(json.loads(l["row_indexes"]) == [3]
                 and "Section must be an active CCPC Section" in (l["exception"] or "")
                 for l in logs), "Expected disabled section rejection absent")
        partial = snapshot()
        need(set(partial) == set(base) | {"SYN-NEG-FIRST", "SYN-NEG-LAST"}
             and partial["SYN-NEG-BASE"] == base["SYN-NEG-BASE"],
             "Partial import record mismatch")
        successes = {l["name"]: l for l in logs if l["success"]}
        print("PASS: native partial success committed only valid rows", flush=True)

        # 6: fix the synthetic prerequisite, not the attachment or row order.
        s = frappe.get_doc("CCPC Section", sd)
        need(s.disabled and s.department == da and s.company == a, "Retry prerequisite drift")
        s.disabled = 0
        s.save()
        frappe.db.commit()
        di, logs = execute(*mixed, 3)
        need(di.status == "Success" and outcome(logs) == {2: True, 3: True, 4: True},
             "Native retry failed")
        assert_success_doc(logs, 3, "SYN-NEG-RETRY")
        need(all(successes.get(l["name"]) == l for l in logs
                 if json.loads(l["row_indexes"])[0] in (2, 4)),
             "Previously successful logs changed")
        final = snapshot()
        need(set(final) == set(partial) | {"SYN-NEG-RETRY"}
             and all(final[k] == v for k, v in partial.items()),
             "Retry changed previously committed rows")
        need(final["SYN-NEG-RETRY"]["section"] == sd, "Retry row section mismatch")
        print("PASS: same native import retried only failed row; prior rows/logs unchanged", flush=True)

        # 7: replay successful import without changing file or status.
        completed = logs
        di, logs = execute(*mixed, 3)
        need(di.status == "Success" and logs == completed and snapshot() == final,
             "Successful import replay changed records/logs")
        print("PASS: successful native import replay did not duplicate or update rows", flush=True)
        need(frappe.db.count(DT) == 4, "Unexpected final synthetic equipment count")
        print("PASS: SYNTHETIC NATIVE NEGATIVE IMPORT ACCEPTANCE", flush=True)
    finally:
        if connected:
            frappe.db.rollback()
        frappe.destroy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--approval", required=True)
    args = ap.parse_args()
    need(args.approval == "SYNTHETIC-NATIVE-EQUIPMENT-NEGATIVE-ONLY", "Wrong scope")
    need(os.getuid() == 1000 and Path.cwd() == BENCH / "sites", "Wrong execution context")
    need({p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "Non-loopback interface")
    for p, expected in PINS.items():
        need(blob(BENCH / p) == expected, "Pinned source mismatch")
    run()


if __name__ == "__main__":
    main()
