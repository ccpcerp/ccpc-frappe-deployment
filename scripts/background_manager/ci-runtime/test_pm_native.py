"""Hosted-only real Frappe/MariaDB PM service probe on synthetic masters."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys

import frappe

SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
PIN = "a1f3d5757caf31810d4d41fcbfd35eb5898c018a"
PLANNER = "ci-pm-planner@example.invalid"
WORKER = "ci-pm-worker@example.invalid"


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def connect():
    frappe.init(SITE, sites_path=".")
    frappe.connect()
    require(frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
            and frappe.db.sql("SELECT DATABASE()")[0][0] == DB, "Wrong synthetic database")
    require(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler,
            "Scheduler must stay held")
    require(not any(v for k, v in frappe.conf.items() if k.startswith("ccpc_intercompany_")),
            "Intercompany scope must remain disabled")
    require(not frappe.conf.get("ccpc_pm_review_enabled"), "Unexpected PM opt-in")
    frappe.set_user("Administrator")


def snapshot():
    return {dt: frappe.db.sql("SELECT * FROM `tab" + dt + "` ORDER BY name")
            for dt in ("CCPC PM Schedule", "CCPC PM Occurrence")}


def protected():
    return {dt: frappe.db.sql("SELECT * FROM `tab" + dt + "` ORDER BY name")
            for dt in ("Company", "Department", "Equipment Registry", "Job Order",
                       "Stock Entry", "Stock Ledger Entry", "GL Entry", "Bin",
                       "Sales Invoice", "Purchase Invoice", "Payment Ledger Entry")}


def rejects(call, exc):
    try:
        call()
    except exc:
        return
    raise AssertionError("Expected PM rejection")


def fixture():
    from frappe.installer import install_app
    from frappe.permissions import add_permission
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records

    require(set(frappe.get_installed_apps()) == {"frappe", "erpnext"}, "Fresh seed required")
    require(frappe.db.count("Company") == 0 and frappe.db.count("Item") == 0,
            "Unexpected business records")
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    require(set(frappe.get_installed_apps()) == {"frappe", "erpnext", "ccpcerp"},
            "Incomplete candidate installation")
    for preset in get_preset_records("Philippines"):
        if preset.get("doctype") in ("Warehouse Type", "Stock Entry Type"):
            if not frappe.db.exists(preset["doctype"], preset["name"]):
                frappe.get_doc(preset).insert()
    company = frappe.get_doc(dict(doctype="Company", company_name="CI PM Plant",
                    abbr="CIPM", default_currency="PHP", country="Philippines",
                    create_chart_of_accounts_based_on="Standard Template",
                    chart_of_accounts="Standard")).insert().name
    departments = [frappe.get_doc(dict(doctype="Department", department_name=name,
                        company=company, is_group=0)).insert().name
                   for name in ("CI PM Area A", "CI PM Area B")]
    equipment = [frappe.get_doc(dict(doctype="Equipment Registry",
                        equipment_number="CI-PM-" + str(i),
                        equipment_description="Synthetic PM equipment " + str(i),
                        company=company, department=departments[0 if i < 4 else 1],
                        status="Active")).insert().name for i in range(5)]
    require(frappe.db.exists("Role", "Lubrication Personnel"), "Missing PM role definition")
    page = frappe.get_doc("Page", "ccpc-lubrication")
    require(page.title == "Lubrication Management", "Wrong visible page title")
    require({r.role for r in page.roles} == {"Maintenance Supervisor", "Lubrication Personnel"},
            "Unexpected PM Page role restrictions")
    roles = ("Maintenance Supervisor", "Lubrication Personnel")
    for role in roles:
        if not frappe.db.exists("Role", role):
            frappe.get_doc(dict(doctype="Role", role_name=role, desk_access=1)).insert()
    # Synthetic-only role provision; application does not yet grant this role.
    add_permission("Equipment Registry", roles[1], 0)
    perm = frappe.db.get_value("Custom DocPerm",
            {"parent":"Equipment Registry","role":roles[1],"permlevel":0},
            ["read","write","create","delete"], as_dict=True)
    require(perm and perm.read and not any(perm[k] for k in ("write","create","delete")),
            "Unexpected synthetic equipment permissions")
    for actor, role, allowed in ((PLANNER, roles[0], departments),
                                  (WORKER, roles[1], departments[:1])):
        frappe.get_doc(dict(doctype="User", email=actor, first_name="Synthetic PM user",
                        enabled=1, user_type="System User", send_welcome_email=0,
                        roles=[dict(role=role)])).insert()
        for kind, values in (("Company", [company]), ("Department", allowed)):
            for value in values:
                frappe.get_doc(dict(doctype="User Permission", user=actor, allow=kind,
                                for_value=value, apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    frappe.clear_cache(doctype="Equipment Registry")
    for actor in (PLANNER, WORKER):
        frappe.clear_cache(user=actor)
    frappe.db.rollback()
    return company, departments, equipment


def run():
    from ccpcerp.ccpc_erp import pm_service as service, pm_api as api
    from ccpcerp.ccpc_erp.pm_worklist import due_worklist
    from ccpcerp.ccpc_erp.pm_print import render_worklist

    company, departments, equipment = fixture()
    uom = "CI PM Gram"
    if not frappe.db.exists("UOM", uom):
        frappe.get_doc(dict(doctype="UOM", uom_name=uom, enabled=1)).insert()
    frappe.db.commit()
    before_business = protected()
    today = service._today()
    first = today - timedelta(days=2)
    earliest = today - timedelta(days=10)

    def create(eq, dept, category="Greasing", point="Drive bearing"):
        return service.create_schedule(company=company, department=dept, equipment=eq,
                    category=category, maintenance_point=point, task_description="Synthetic task",
                    instruction_reference="Synthetic CI instruction", first_due=first,
                    earliest_completion=earliest, recurrence_mode="Completion Based",
                    interval_count=30, interval_unit="Days",
                    lubricant_specification="Synthetic specification")

    frappe.set_user(PLANNER)
    rejects(lambda: create(equipment[0], departments[0]), frappe.PermissionError)
    require(all(not rows for rows in snapshot().values()),
            "Disabled service wrote rows")
    # In-memory opt-in in a dedicated hosted fixture, never site configuration.
    frappe.conf.ccpc_pm_review_enabled = True
    frappe.conf.ccpc_pm_ui_review_scopes = [[company, departments[0]]]
    details = dict(equipment=equipment[0], category="Greasing", maintenance_point="Drive bearing",
                   task_description="Synthetic task", instruction_reference="Synthetic quantity record",
                   first_due=first.isoformat(), earliest_completion=earliest.isoformat(),
                   recurrence_mode="Completion Based", interval_count=30, interval_unit="Days",
                   lubricant_specification="Synthetic specification", planned_quantity=12.5,
                   quantity_uom=uom)
    def setup(data=details):
        return api.setup_schedule(company=company, department=departments[0], details=json.dumps(data))
    empty = snapshot()
    rejects(lambda: setup(dict(details, planned_quantity=None)), frappe.ValidationError)
    rejects(lambda: setup(dict(details, planned_quantity=0)), frappe.ValidationError)
    frappe.set_user(WORKER)
    rejects(setup, frappe.PermissionError)
    frappe.set_user(PLANNER)
    require(snapshot() == empty, "Rejected setup wrote records")
    key = setup()
    rejects(setup, frappe.ValidationError)
    keys = [key] + [create(eq, departments[0]) for eq in equipment[1:4]]
    frappe.conf.pop("ccpc_pm_ui_review_scopes", None)
    print("CCPC_PM_NATIVE_QUANTITY_SETUP_PASS", flush=True)
    other = [create(equipment[0], departments[0], "Change Oil", "Reservoir"),
             create(equipment[0], departments[0], "Motor Greasing", "Motor bearing"),
             create(equipment[4], departments[1])]
    rejects(lambda: create(equipment[0], departments[0], point="DRIVE  bearing"),
            frappe.ValidationError)
    frappe.db.commit()
    require(frappe.db.count("CCPC PM Schedule") == 7, "Schedule count mismatch")
    print("CCPC_PM_NATIVE_SETUP_PASS", flush=True)

    def row(key, completed):
        return dict(schedule=key, sequence=1, revision=1,
                    due=first.isoformat(), completed_on=completed.isoformat())

    selected = [row(keys[0], today-timedelta(days=1)), row(keys[1], today)]
    def complete(rows=selected, dept=departments[0], category="Greasing"):
        return service.complete_selected(company=company, department=dept, category=category, rows=rows)

    baseline = snapshot()
    rejects(complete, frappe.PermissionError)
    frappe.set_user(WORKER)
    rejects(lambda: create(equipment[0], departments[0], point="Unauthorized point"),
            frappe.PermissionError)
    rejects(lambda: complete([row(other[2], today)], dept=departments[1]), frappe.PermissionError)
    rejects(lambda: complete([row(other[0], today)]), frappe.ValidationError)
    rejects(lambda: complete([row(keys[0], today+timedelta(days=1))]), ValueError)
    require(snapshot() == baseline, "Rejected PM operation changed data")
    print("CCPC_PM_NATIVE_PERMISSION_PASS", flush=True)

    def report(category="Greasing", dept=departments[0], overdue=True):
        return due_worklist(company=company, department=dept, category=category,
                            through=today, start=today, include_overdue=overdue)

    def check_reports(expected_greasing):
        # A real read-only MariaDB transaction; native permissions may use caches.
        frappe.db.rollback()
        frappe.db.sql("START TRANSACTION READ ONLY")
        try:
            before = snapshot()
            grease = report()
            require(len(grease["rows"]) == expected_greasing
                    and all(r["category"] == "Greasing" and r["overdue"] for r in grease["rows"]),
                    "Unexpected greasing worklist")
            require(not report(overdue=False)["rows"], "Overdue filter failed")
            require(report()["rows"] == grease["rows"], "Repeat report changed rows")
            for category in ("Change Oil", "Motor Greasing"):
                data = report(category)
                require(len(data["rows"]) == 1 and data["rows"][0]["category"] == category,
                        "Category isolation failed")
                html = render_worklist(data)
                require("DUE FOR " + category.upper() in html
                        and "Supervisor / Date" in html and "Actual completion date" in html
                        and "Cycle 1 / Rev 1" in html and "@page{size:A4 landscape" in html,
                        "Printable report contract failed")
            if grease["rows"]:
                test = dict(grease, rows=[dict(grease["rows"][0], equipment_description="<script>bad</script>")])
                html = render_worklist(test)
                require("<script>" not in html and "&lt;script&gt;" in html,
                        "Print escaping failed")
            rejects(lambda: report(dept=departments[1]), frappe.PermissionError)
            require(snapshot() == before, "Report modified PM records")
            return {r["schedule"] for r in grease["rows"]}
        finally:
            frappe.db.rollback()

    # Exercise real Frappe endpoint functions and request argument transport;
    # this is not an HTTP session/CSRF or browser test.
    api_args = dict(company=company, department=departments[0], category="Greasing",
                    through=today.isoformat(), include_overdue="true")
    require(api.list_scopes() == [], "UI unexpectedly enabled")
    rejects(lambda: api.get_worklist(**api_args), frappe.PermissionError)
    frappe.conf.ccpc_pm_ui_review_scopes = [[company, departments[0]], [company, departments[1]]]
    require(api.list_scopes() == [dict(company=company, department=departments[0])],
            "Scope list leaked another Department")
    require(len(api.get_worklist(**api_args)["rows"]) == 4, "API due list mismatch")
    require("DUE FOR GREASING" in api.print_worklist(**api_args), "API print mismatch")
    rejects(lambda: api.get_worklist(**dict(api_args, department=departments[1])), frappe.PermissionError)
    write_args = dict(company=company, department=departments[0], category="Greasing",
                      rows=json.dumps(selected))
    rejects(lambda: api.save_completions(**dict(write_args, rows="not JSON")), frappe.ValidationError)
    rejects(lambda: api.save_completions(**dict(write_args, rows=json.dumps(
        [dict(selected[0], recorded_by="other")]))), frappe.ValidationError)
    frappe.set_user(PLANNER)
    rejects(lambda: api.save_completions(**write_args), frappe.PermissionError)
    frappe.set_user(WORKER)
    require(snapshot() == baseline, "API denials changed PM records")
    print("CCPC_PM_NATIVE_API_SCOPE_PASS", flush=True)

    quantity_report = api.get_worklist(**api_args)
    configured = next(r for r in quantity_report["rows"] if r["schedule"] == keys[0])
    require(float(configured["planned_quantity"]) == 12.5 and configured["quantity_uom"] == uom,
            "Required quantity not preserved in worklist")
    html = api.print_worklist(**api_args)
    require("Lubricant / required qty" in html
            and "<strong>" + str(configured["planned_quantity"]) + " " + uom + "</strong>" in html
            and "Quantity not configured" in html, "Required quantity print contract mismatch")
    print("CCPC_PM_NATIVE_QUANTITY_PRINT_PASS", flush=True)
    require(check_reports(4) == set(keys), "Initial departmental due list mismatch")
    print("CCPC_PM_NATIVE_WORKLIST_BEFORE_PASS", flush=True)

    # Exercise actual writes and rollback after a later row has been written.
    original = service._save_schedule
    calls = []
    def fail_second(doc, updates):
        original(doc, updates)
        calls.append(doc.name)
        if len(calls) == 2:
            raise RuntimeError("Synthetic second row failure")
    service._save_schedule = fail_second
    try:
        rejects(complete, RuntimeError)
    finally:
        service._save_schedule = original
    require(len(calls) == 2 and snapshot() == baseline, "Partial completion survived rollback")
    print("CCPC_PM_NATIVE_SAVEPOINT_ROLLBACK_PASS", flush=True)

    result = complete()
    require(len(result) == 2 and frappe.db.count("CCPC PM Occurrence") == 2,
            "Native completion pair missing")
    frappe.db.rollback()
    require(snapshot() == baseline, "Service committed independently")
    result = api.save_completions(**write_args)
    frappe.db.commit()
    for row_in in selected:
        key = row_in["schedule"]
        actual = service.state.day(row_in["completed_on"])
        current = frappe.db.get_value("CCPC PM Schedule", key,
                    ["next_due","last_completion","occurrence_sequence"], as_dict=True)
        event = frappe.db.get_value("CCPC PM Occurrence", {"schedule":key},
                    ["original_due","completed_on","next_due_at_completion","performed_by","recorded_by"], as_dict=True)
        require(current.next_due == actual + timedelta(days=30) and current.last_completion == actual
                and current.occurrence_sequence == 2, "Wrong next date")
        require(event.original_due == first and event.completed_on == actual
                and event.next_due_at_completion == current.next_due
                and event.performed_by == WORKER and event.recorded_by == WORKER,
                "Wrong historical completion")
    saved_quantity = frappe.db.get_value("CCPC PM Occurrence", {"schedule":keys[0]},
                                        ["planned_quantity_recorded","planned_quantity","quantity_uom"], as_dict=True)
    require(saved_quantity.planned_quantity_recorded == 1
            and float(saved_quantity.planned_quantity) == 12.5 and saved_quantity.quantity_uom == uom,
            "Historical required quantity not preserved")
    for key in keys[2:] + other:
        require(frappe.db.get_value("CCPC PM Schedule", key, "next_due") == first,
                "Unselected task changed")
    after = snapshot()
    rejects(complete, ValueError)
    rejects(lambda: api.save_completions(**write_args), frappe.ValidationError)
    print("CCPC_PM_NATIVE_API_SAVE_REPLAY_PASS", flush=True)
    require(snapshot() == after, "Replay changed history")
    print("CCPC_PM_NATIVE_COMPLETION_AND_REPLAY_PASS", flush=True)
    require(check_reports(2) == set(keys[2:]), "Completed rows did not leave the due list")
    require(snapshot() == after, "Post-completion report changed records")
    print("CCPC_PM_NATIVE_WORKLIST_AFTER_AND_PRINT_PASS", flush=True)

    from ccpcerp.ccpc_erp.pm_history import equipment_history
    # Another actual category completion on the same equipment, not a copied log.
    api.save_completions(company=company, department=departments[0], category="Change Oil",
                         rows=json.dumps([row(other[0], today)]))
    frappe.db.commit()
    after = snapshot()
    hargs = dict(equipment=equipment[0], company=company, department=departments[0])
    frappe.db.rollback()
    frappe.db.sql("START TRANSACTION READ ONLY")
    try:
        data = api.get_equipment_history(**hargs)
        require(len(data["rows"]) == 2 and len(data["schedules"]) == 3,
                "Equipment history count mismatch")
        require({x["category"] for x in data["rows"]} == {"Greasing","Change Oil"},
                "Equipment history category mismatch")
        require(data["rows"][0]["completed_on"] == today.isoformat(),
                "History chronological order mismatch")
        grease = api.get_equipment_history(**hargs, category="Greasing")
        require(len(grease["rows"]) == 1 and grease["rows"][0]["performed_by"] == WORKER
                and grease["rows"][0]["original_due"] == first.isoformat(),
                "History evidence mismatch")
        require(not api.get_equipment_history(**hargs, category="Motor Greasing")["rows"],
                "Unfinished activity leaked into history")
        require(len(api.get_equipment_history(**dict(hargs,equipment=equipment[1]))["rows"]) == 1,
                "Other equipment isolation failed")
        require(not api.get_equipment_history(**dict(hargs,equipment=equipment[2]))["rows"],
                "Unfinished equipment has false history")
        require(len(api.get_equipment_history(**hargs,start=today.isoformat())["rows"]) == 1,
                "History date filter mismatch")
        first_page = equipment_history(**hargs, page_size=1)
        require(first_page["next_cursor"] is not None, "Missing history cursor")
        second_page = equipment_history(**hargs,page_size=1,**first_page["next_cursor"])
        require(len(second_page["rows"]) == 1 and second_page["next_cursor"] is None
                and first_page["rows"] + second_page["rows"] == data["rows"],
                "History paging duplicated or lost rows")
        rejects(lambda: api.get_equipment_history(**dict(hargs,equipment=equipment[4])),
                frappe.PermissionError)
        rejects(lambda: api.get_equipment_history(**dict(hargs,department=departments[1],equipment=equipment[4])),
                frappe.PermissionError)
        require(snapshot() == after, "History view changed PM records")
        print("CCPC_PM_NATIVE_EQUIPMENT_HISTORY_PASS", flush=True)
    finally:
        frappe.db.rollback()

    frappe.set_user("Administrator")
    doc = frappe.get_doc("CCPC PM Schedule", keys[0])
    doc.status = "Inactive"
    rejects(lambda: doc.save(ignore_permissions=True), frappe.PermissionError)
    frappe.db.rollback()
    history = frappe.get_doc("CCPC PM Occurrence", result[0]["occurrence"])
    history.remarks = "Unapproved edit"
    rejects(lambda: history.save(ignore_permissions=True), frappe.PermissionError)
    frappe.db.rollback()
    require(snapshot() == after, "Direct document edit changed data")
    require(protected() == before_business, "PM altered protected business records")
    print("CCPC_PM_NATIVE_PROTECTED_HISTORY_PASS", flush=True)
    print("CCPC_PM_NATIVE_PASS", flush=True)


if __name__ == "__main__":
    require(os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
            and os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11"
            and os.environ.get("CCPC_PM_NATIVE_REVIEW") == "1", "Hosted PM review only")
    require(len(sys.argv) == 1 and Path.cwd() == Path(os.environ["BENCH_DIR"]).resolve() / "sites",
            "Unexpected working directory")
    require(subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],
                                    text=True).strip() == PIN, "Wrong application pin")
    connect()
    try:
        run()
    finally:
        frappe.db.rollback()
        frappe.destroy()
