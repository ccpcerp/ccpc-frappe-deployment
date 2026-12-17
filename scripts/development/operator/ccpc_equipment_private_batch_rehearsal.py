"""Native Equipment Registry rehearsal ONLY inside an enrolled loopback-only disposable lab.

No real business data or credentials belong in this source. The host launcher
must independently verify image identity, network namespace, mounts and fresh
database/services; this script is not a host isolation boundary.
"""
import argparse
import csv
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import re

SITE = "ccpc-equipment-rehearsal.localhost"
DB = "ccpc_equipment_rehearsal"
BENCH = Path("/home/frappe/frappe-bench")
DT = "Equipment Registry"
HEADERS = (
    "Equipment Number", "Equipment Description", "Company", "Department",
    "Status", "Section", "Manufacturer ", "Model", "Serial Number",
    "Criticality", "Motor Power (KW)", "Motor FLA", "Motor RPM",
    "Voltage", "Equipment RPM", "Capacity", "Capacity Unit",
    "Physical Location",
)
FIELDS = (
    "equipment_number", "equipment_description", "company", "department",
    "status", "section", "manufacturer", "model", "serial_number",
    "criticality", "motor_power", "motor_fla", "motor_rpm", "voltage",
    "equipment_rpm", "capacity", "capacity_unit", "physical_location",
)
NUMERIC = {"motor_power", "motor_fla", "motor_rpm", "equipment_rpm", "capacity"}
INTEGER = {"motor_rpm", "equipment_rpm"}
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
}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def blob(path):
    b = path.read_bytes()
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def rows_from_bytes(raw):
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True))
    need(rows and tuple(rows[0]) == HEADERS, "Wrong native CSV headers")
    need(len(rows) == 112, "Expected exactly 111 rows")
    need(all(len(r) == len(FIELDS) for r in rows[1:]), "Invalid row width")
    records = [dict(zip(FIELDS, r)) for r in rows[1:]]
    identities = [r["equipment_number"] for r in records]
    need(all(v and v == v.strip() for v in identities), "Invalid identity")
    need(len({v.casefold() for v in identities}) == 111, "Duplicate candidate identities")
    need(len({(r["company"], r["department"]) for r in records}) == 1,
         "Unexpected company/department scope")
    need(len({r["section"] for r in records}) == 10, "Unexpected section count")
    for r in records:
        need(all(r[k].strip() for k in FIELDS[:6]), "Missing mandatory value or section")
        need(r["status"] == "Active", "Unexpected equipment status")
        for k in NUMERIC:
            if r[k]:
                n = Decimal(r[k])
                need(n.is_finite() and n >= 0, "Invalid numeric value")
                if k in INTEGER:
                    need(n == n.to_integral_value(), "Nonintegral RPM")
    return records


def reconcile(expected, actual):
    need(len(actual) == len(expected), "Unexpected actual equipment count")
    by_name = {r["name"]: r for r in actual}
    need(set(by_name) == {r["equipment_number"] for r in expected},
         "Equipment identity mismatch")
    blanks = 0
    for index, r in enumerate(expected, 1):
        got = by_name[r["equipment_number"]]
        for k in FIELDS:
            x, y = r[k], got[k]
            if k in NUMERIC:
                if not x:
                    need(y is None or y == "" or Decimal(str(y)) == 0,
                         "Unexpected numeric default at row %d" % index)
                    blanks += int(y is not None and y != "")
                else:
                    need(y is not None and y != "" and Decimal(x) == Decimal(str(y)),
                         "Numeric mismatch at row %d" % index)
            else:
                need(x == ("" if y is None else str(y)),
                     "Text mismatch at row %d" % index)
    return blanks


def guarded_run(raw, records):
    import frappe
    from frappe.utils.file_manager import save_file

    frappe.init(site=SITE, sites_path=str(BENCH / "sites"))
    connected = False
    try:
        need(frappe.local.site == SITE and frappe.conf.db_name == DB,
             "Wrong disposable site/database")
        need(frappe.conf.db_host == "127.0.0.1" and int(frappe.conf.db_port or 3306) == 3306,
             "Non-loopback database")
        need(frappe.conf.redis_cache == "redis://127.0.0.1:13000"
             and frappe.conf.redis_queue == "redis://127.0.0.1:11000"
             and frappe.conf.redis_socketio == "redis://127.0.0.1:11000",
             "Wrong disposable Redis configuration")
        need(int(frappe.conf.pause_scheduler or 0) == 1
             and int(frappe.conf.disable_scheduler or 0) == 1,
             "Scheduler not held")
        frappe.connect()
        connected = True
        frappe.set_user("Administrator")
        need(frappe.db.sql("SELECT DATABASE()")[0][0] == DB, "Wrong connected database")
        need({"frappe", "erpnext", "ccpcerp"}.issubset(set(frappe.get_installed_apps())),
             "Required apps absent")
        need(frappe.get_meta(DT).allow_import, "Import metadata absent")
        need(frappe.db.count(DT) == 0, "Equipment baseline not empty")
        need(frappe.db.count("Data Import", {"reference_doctype": DT}) == 0,
             "Existing equipment import; never blindly retry")
        for company, department, section in sorted({
            (r["company"], r["department"], r["section"]) for r in records
        }):
            need(frappe.db.exists("Company", company), "Company prerequisite absent")
            d = frappe.db.get_value("Department", department,
                                    ["company", "disabled", "is_group"], as_dict=True)
            s = frappe.db.get_value("CCPC Section", section,
                                    ["company", "department", "disabled"], as_dict=True)
            need(d and d.company == company and not d.disabled and not d.is_group,
                 "Department prerequisite mismatch")
            need(s and s.company == company and s.department == department and not s.disabled,
                 "Section prerequisite mismatch")
        print("PASS: empty equipment baseline and all ten organizational links", flush=True)

        # Actual private File and Data Import documents on the disposable site.
        di = frappe.get_doc({
            "doctype": "Data Import", "reference_doctype": DT,
            "import_type": "Insert New Records", "mute_emails": 1,
            "submit_after_import": 0, "delimiter_options": ",",
            "use_csv_sniffer": 0,
        }).insert()
        attached = save_file("ccpc-private-equipment-candidate.csv", raw,
                             "Data Import", di.name, is_private=1, df="import_file")
        # File.get_content() decodes UTF-8 CSVs; verify exact on-disk bytes
        # instead of comparing a decoded string to the source bytes.
        private_root = (BENCH / "sites" / SITE / "private" / "files").resolve()
        attached_path = Path(attached.get_full_path()).resolve(strict=True)
        need(attached.is_private and attached_path.is_relative_to(private_root)
             and attached_path.is_file() and attached_path.read_bytes() == raw,
             "Private attachment readback mismatch")
        di.import_file = attached.file_url
        di.save()
        di.set_delimiters_flag()
        importer = di.get_importer()
        payloads = importer.import_file.get_payloads_for_import()
        warnings = [w for w in importer.import_file.get_warnings() if w.get("type") != "info"]
        need(not warnings and len(payloads) == 111 and di.payload_count == 111,
             "Native import preview rejected or payload count mismatch")
        need({p.doc.get("equipment_number") for p in payloads} ==
             {r["equipment_number"] for r in records}, "Native payload identities mismatch")
        print("PASS: 111 native payloads, no blocking warnings", flush=True)
        frappe.db.commit()
        # Native importer intentionally commits each successful row. A failed
        # rehearsal is retained for diagnosis, not automatically rolled back/retried.
        importer.import_data()
        frappe.db.commit()
        di.reload()
        logs = frappe.get_all("Data Import Log", filters={"data_import": di.name},
                              fields=["success", "docname", "row_indexes"])
        need(di.status == "Success" and len(logs) == 111 and all(l.success for l in logs),
             "Native import did not fully succeed; retain private lab evidence")
        need({l.docname for l in logs} == {r["equipment_number"] for r in records},
             "Native log identity mismatch")
        need(sorted(i for l in logs for i in json.loads(l.row_indexes)) == list(range(2, 113)),
             "Native import row-index mismatch")
        actual = frappe.get_all(DT, fields=["name", *FIELDS])
        blanks = reconcile(records, actual)
        print("PASS: 111 native success logs and 111 stored equipment records", flush=True)
        print("PASS: 1998 imported fields reconciled; blank numeric defaults:", blanks, flush=True)
        print("PASS: PRIVATE FULL-BATCH REHEARSAL", flush=True)
    finally:
        try:
            if connected:
                frappe.db.rollback()
        finally:
            frappe.destroy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--approval", required=True)
    ap.add_argument("--sha256", required=True)
    ap.add_argument("--csv", type=Path, required=True)
    args = ap.parse_args()
    need(args.approval == "PRIVATE-DISPOSABLE-EQUIPMENT-111-ONLY", "Wrong approval scope")
    need(os.getuid() == 1000 and Path.cwd() == BENCH / "sites", "Wrong execution context")
    need({p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}, "Non-loopback interface")
    need(re.fullmatch("[0-9a-f]{64}", args.sha256), "Invalid private input receipt")
    for p, expected in PINS.items():
        need(blob(BENCH / p) == expected, "Pinned source mismatch")
    need(args.csv == Path("/tmp/ccpc-equipment-rehearsal.csv")
         and args.csv.is_file() and not args.csv.is_symlink(), "Wrong private input path")
    raw = args.csv.read_bytes()
    need(0 < len(raw) <= 1024 * 1024 and hashlib.sha256(raw).hexdigest() == args.sha256,
         "Private input receipt mismatch")
    records = rows_from_bytes(raw)
    guarded_run(raw, records)


if __name__ == "__main__":
    main()
