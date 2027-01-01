"""Hosted-only real Frappe/MariaDB PM service probe on synthetic masters."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import frappe

SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
PIN = "d8fb168d0cea5f48e7deb1eb0d947f14bc040487"
PLANNER = "ci-pm-planner@example.invalid"
WORKER = "ci-pm-worker@example.invalid"
WORKER2 = "ci-pm-worker-two@example.invalid"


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
                                  (WORKER, roles[1], departments[:1]),
                                  (WORKER2, roles[1], departments[:1])):
        frappe.get_doc(dict(doctype="User", email=actor, first_name="Synthetic PM user",
                        enabled=1, user_type="System User", send_welcome_email=0,
                        roles=[dict(role=role)])).insert()
        for kind, values in (("Company", [company]), ("Department", allowed)):
            for value in values:
                frappe.get_doc(dict(doctype="User Permission", user=actor, allow=kind,
                                for_value=value, apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    frappe.clear_cache(doctype="Equipment Registry")
    for actor in (PLANNER, WORKER, WORKER2):
        frappe.clear_cache(user=actor)
    frappe.db.rollback()
    return company, departments, equipment


def concurrent_completion(company, department, winner_rows, contender_rows, commit_first):
    """Hold real uncommitted writes; observe the competitor's DB locking SQL."""
    from ccpcerp.ccpc_erp import pm_service as service, pm_api as api

    ready = threading.Event()
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    identities = {}

    def attempt(actor, rows, first):
        try:
            connect()
            frappe.db.sql("SET SESSION innodb_lock_wait_timeout=20")
            identities[actor] = int(frappe.db.sql("SELECT CONNECTION_ID()")[0][0])
            frappe.conf.ccpc_pm_review_enabled = True
            frappe.conf.ccpc_pm_ui_review_scopes = [[company, department]]
            frappe.set_user(actor)
            if not first:
                started.set()
            try:
                result = api.save_completions(company=company, department=department,
                             category="Greasing", rows=json.dumps(rows))
            except frappe.ValidationError as exc:
                frappe.db.rollback()
                if first:
                    raise
                require("Inactive or stale maintenance occurrence" in str(exc),
                        "Competitor failed for a reason other than stale occurrence")
                return ("stale", None)
            if first:
                ready.set()
                require(release.wait(30), "Winner hold exceeded bounded timeout")
                if not commit_first:
                    frappe.db.rollback()
                    return ("rolled_back", result)
            frappe.db.commit()
            return ("committed", result)
        finally:
            if not first:
                finished.set()
            if getattr(frappe.local, "db", None):
                frappe.db.rollback()
            frappe.destroy()

    # The parent has no outstanding locks and the fixture is already committed.
    frappe.db.rollback()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempt, WORKER, winner_rows, True)
        try:
            require(ready.wait(20), "First request did not reach uncommitted write")
            second = pool.submit(attempt, WORKER2, contender_rows, False)
            require(started.wait(10), "Second request did not start")
            require(identities[WORKER] != identities[WORKER2],
                    "Concurrent requests reused a database connection")
            deadline = time.monotonic() + 10
            observed = False
            while time.monotonic() < deadline and not finished.is_set():
                processes = frappe.db.sql("SHOW FULL PROCESSLIST", as_dict=True)
                for process in processes:
                    if int(process.Id) == identities[WORKER2]:
                        query = str(process.Info or "").upper()
                        if "FOR UPDATE" in query and int(process.Time or 0) >= 1:
                            observed = True
                            break
                if observed:
                    break
                time.sleep(0.1)
            require(observed and not finished.is_set(),
                    "No overlapping competing database locking statement observed")
        finally:
            release.set()
        a = first.result(timeout=35)
        b = second.result(timeout=35)
    frappe.db.rollback()
    return a, b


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
            and "<strong>12.5 " + uom + "</strong>" in html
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

    # Additional independent due task on the same synthetic equipment.
    # This also verifies the grouped print against actual MariaDB records.
    frappe.set_user(PLANNER)
    extra = create(equipment[2], departments[0], point="Independent tail bearing")
    frappe.db.commit()
    frappe.set_user(WORKER)
    grouped = report()
    require({r["schedule"] for r in grouped["rows"]} == {keys[2],keys[3],extra},
            "Unexpected race fixture worklist")
    html = render_worklist(grouped)
    require(html.split("<tbody>")[1].count("<tr>") == 2
            and "Equipment: 2" in html and "Outstanding activities: 3" in html,
            "Actual grouped print count mismatch")
    print("CCPC_PM_NATIVE_GROUPED_PRINT_PASS", flush=True)

    old_count = frappe.db.count("CCPC PM Occurrence")
    # First actor commits; competing batch must reject all selected rows.
    winner, loser = concurrent_completion(company, departments[0],
        [row(keys[2],today)], [row(keys[2],today),row(keys[3],today)], True)
    require(winner[0] == "committed" and loser[0] == "stale",
            "Concurrent duplicate admission failed")
    require(frappe.db.count("CCPC PM Occurrence") == old_count+1,
            "Concurrent completion count mismatch")
    require(frappe.db.get_value("CCPC PM Schedule",keys[2],"occurrence_sequence")==2
            and frappe.db.get_value("CCPC PM Schedule",keys[2],"next_due")==today+timedelta(days=30)
            and frappe.db.get_value("CCPC PM Occurrence",{"schedule":keys[2]},"recorded_by")==WORKER,
            "Winner did not advance exactly once")
    require(frappe.db.get_value("CCPC PM Schedule",keys[3],"occurrence_sequence")==1
            and not frappe.db.exists("CCPC PM Occurrence",{"schedule":keys[3]}),
            "Losing batch changed another activity")
    require({r["schedule"] for r in report()["rows"]}=={keys[3],extra},
            "Grouped partial completion did not preserve remaining tasks")
    print("CCPC_PM_NATIVE_CONCURRENT_COMMIT_AND_STALE_PASS", flush=True)

    # First actor rolls back its successful uncommitted service operation.
    # The second actor can then complete that same original occurrence once.
    rolled, accepted = concurrent_completion(company, departments[0],
        [row(keys[3],today)], [row(keys[3],today)], False)
    require(rolled[0]=="rolled_back" and accepted[0]=="committed",
            "Rollback did not allow the waiting request")
    require(frappe.db.count("CCPC PM Occurrence")==old_count+2
            and frappe.db.get_value("CCPC PM Schedule",keys[3],"occurrence_sequence")==2
            and frappe.db.get_value("CCPC PM Schedule",keys[3],"next_due")==today+timedelta(days=30)
            and frappe.db.get_value("CCPC PM Occurrence",{"schedule":keys[3]},"recorded_by")==WORKER2,
            "Rolled-back request left duplicate history or wrong actor")
    require({r["schedule"] for r in report()["rows"]}=={extra},
            "Unfinished independent task lost")
    require(protected()==before_business,"Concurrent PM changed protected business records")
    print("CCPC_PM_NATIVE_CONCURRENT_ROLLBACK_AND_RETRY_PASS", flush=True)

    from frappe.model.rename_doc import rename_doc
    from ccpcerp.ccpc_erp.doctype.equipment_registry.equipment_registry import has_protected_pm_records

    frappe.db.rollback()
    frappe.set_user("Administrator")
    identity_baseline = snapshot()
    business_baseline = protected()

    def blocked(action, message, expected=frappe.ValidationError):
        try:
            action()
        except expected as exc:
            require(message in str(exc), "Unexpected equipment identity denial")
        else:
            raise AssertionError("Protected equipment identity change accepted")
        finally:
            frappe.db.rollback()
        require(snapshot() == identity_baseline and protected() == business_baseline,
                "Rejected identity change altered records")
        frappe.db.rollback()

    # Both equipment with completed history and equipment with only an open
    # schedule must be protected, independently of PM review enablement.
    frappe.conf.ccpc_pm_review_enabled = False
    for eq in (equipment[0], equipment[4]):
        def move_department():
            doc = frappe.get_doc("Equipment Registry", eq)
            doc.department = departments[1] if doc.department == departments[0] else departments[0]
            doc.save(ignore_permissions=True)
        blocked(move_department, "requires a reviewed transfer procedure")
        blocked(lambda: rename_doc("Equipment Registry", eq, eq+"-RENAMED",
                                   ignore_permissions=True, rebuild_search=False),
                "cannot be renamed after maintenance")
        blocked(lambda: frappe.delete_doc("Equipment Registry", eq, ignore_permissions=True),
                "cannot be deleted")

    # Section change within the same department also requires an explicit
    # transfer procedure. The synthetic section is never committed.
    def move_section():
        section = frappe.get_doc(dict(doctype="CCPC Section", section_name="CI PM Section",
                                     department=departments[0], company=company)).insert().name
        doc = frappe.get_doc("Equipment Registry", equipment[0])
        doc.section = section
        doc.save(ignore_permissions=True)
    blocked(move_section, "requires a reviewed transfer procedure")

    # Even privileged native rename cannot change canonical PM names.
    for dt, key in (("CCPC PM Schedule", keys[0]),
                    ("CCPC PM Occurrence", result[0]["occurrence"])):
        blocked(lambda: rename_doc(dt, key, key+"-RENAMED", force=True,
                                   ignore_permissions=True, rebuild_search=False),
                "Maintenance record identities cannot be renamed", frappe.PermissionError)

    # Ordinary descriptive corrections remain possible without changing PM.
    doc = frappe.get_doc("Equipment Registry", equipment[0])
    doc.equipment_description = "Synthetic corrected description"
    doc.save(ignore_permissions=True)
    require(frappe.db.get_value("Equipment Registry",doc.name,"equipment_description")
            == "Synthetic corrected description", "Ordinary equipment edit blocked")
    require(snapshot() == identity_baseline, "Descriptive edit changed PM history")
    frappe.db.rollback()

    # No blanket freeze of equipment that has never been scheduled.
    spare = frappe.get_doc(dict(doctype="Equipment Registry",equipment_number="CI-PM-SPARE",
                               equipment_description="Synthetic unscheduled equipment",
                               company=company,department=departments[0],status="Active")).insert()
    require(not has_protected_pm_records(spare.name), "Unscheduled equipment falsely protected")
    spare.department=departments[1]
    spare.save(ignore_permissions=True)
    require(frappe.db.get_value("Equipment Registry",spare.name,"department")==departments[1],
            "Unscheduled department reassignment blocked")
    frappe.db.rollback()
    require(snapshot()==identity_baseline and protected()==business_baseline,
            "Identity probe failed to preserve records")
    print("CCPC_PM_NATIVE_EQUIPMENT_IDENTITY_GUARD_PASS", flush=True)

    # Extend the same synthetic fixture for a real authenticated Desk review.
    # Keep two independent due tasks on one equipment and one on another.
    from test_pm_browser import review as browser_review
    frappe.conf.ccpc_pm_review_enabled = True
    frappe.conf.ccpc_pm_ui_review_scopes = [[company, departments[0]]]
    frappe.set_user(PLANNER)
    browser_key = setup(dict(details, equipment=equipment[2], maintenance_point="Browser bearing",
                             planned_quantity=12.5))
    browser_other = setup(dict(details, equipment=equipment[3],
                               maintenance_point="Browser separate bearing", planned_quantity=5))
    frappe.db.commit()
    frappe.set_user("Administrator")
    frappe.conf.ccpc_pm_review_enabled = False
    frappe.conf.pop("ccpc_pm_ui_review_scopes", None)
    browser_business = protected()
    before_other = frappe.db.sql(
        "SELECT * FROM `tabCCPC PM Schedule` WHERE name<>%s ORDER BY name", (browser_key,))
    before_history = frappe.db.sql("SELECT * FROM `tabCCPC PM Occurrence` ORDER BY name")
    before_count = frappe.db.count("CCPC PM Schedule")
    saved = browser_review(company=company, departments=departments, equipment=equipment,
                           worker_user=WORKER, planner_user=PLANNER,
                           selected_schedule=browser_key, untouched_schedules=[extra,browser_other],
                           today=today, reconnect=connect)
    require(len(saved)==1 and saved[0]["schedule"]==browser_key,
            "Native browser saved unexpected activities")
    occurrence = saved[0]["occurrence"]
    require(frappe.db.count("CCPC PM Schedule")==before_count
            and frappe.db.count("CCPC PM Occurrence")==len(before_history)+1
            and frappe.db.sql("SELECT * FROM `tabCCPC PM Schedule` WHERE name<>%s ORDER BY name",
                              (browser_key,))==before_other
            and frappe.db.sql("SELECT * FROM `tabCCPC PM Occurrence` WHERE name<>%s ORDER BY name",
                              (occurrence,))==before_history,
            "Browser completion altered unselected schedules or existing history")
    require(frappe.db.get_value("CCPC PM Schedule",browser_key,"occurrence_sequence")==2
            and frappe.db.get_value("CCPC PM Schedule",browser_key,"next_due")==today+timedelta(days=30)
            and frappe.db.get_value("CCPC PM Occurrence",occurrence,"recorded_by")==WORKER
            and frappe.db.get_value("CCPC PM Occurrence",occurrence,"schedule")==browser_key
            and protected()==browser_business,
            "Browser completion failed exact schedule/history/business preservation")
    print("CCPC_PM_NATIVE_BROWSER_DATABASE_PASS", flush=True)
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
