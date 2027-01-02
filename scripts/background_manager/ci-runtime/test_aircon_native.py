"""Hosted disposable native aircon schedule/completion and transfer review."""
from datetime import timedelta
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime
from test_operational_assignment_native import (
    connect, fixture, activate, capture, reject, need, install, USERS, UNIT, LEDGER, PROTECTED,
)

PIN = "10ac886bc375fd53687420777686ea0b7e89da37"
SCHEDULE = "CCPC Aircon Schedule"
OCCURRENCE = "CCPC Aircon Occurrence"
PERFORMER = "ci-aircon-performer@example.invalid"
SUPERVISOR = "ci-pmg-supervisor@example.invalid"
LOCATION = "Synthetic building"
DESTINATION = "Synthetic staff house"


def run():
    from ccpcerp.ccpc_erp import aircon_service as service, aircon_asset_state as state
    from ccpcerp.ccpc_erp import operational_assignment_service as movement
    from ccpcerp.ccpc_erp import aircon_api as api
    import json

    company,eq=fixture()
    dept=frappe.db.get_value("Equipment Registry",eq[0],"department")
    other_dept=frappe.db.get_value("Equipment Registry",eq[1],"department")
    destination=frappe.get_doc("Equipment Registry",eq[2])
    destination.physical_location=DESTINATION
    destination.aircon_room="Bedroom"
    destination.save()
    for position,room in ((eq[0],"Conference Room"),(eq[1],"Office")):
        doc=frappe.get_doc("Equipment Registry",position)
        doc.aircon_room=room
        doc.save()
    need(frappe.db.exists("Role",service.PERFORMER),"Install hook did not create aircon role")
    need(not frappe.db.exists("Has Role",{"parenttype":"User","role":service.PERFORMER}),"Automatic user-role assignment")
    # Dedicated performer only, without supervisor or general DocType grants.
    frappe.get_doc(dict(doctype="User",email=PERFORMER,first_name="Synthetic aircon reviewer",
        enabled=1,user_type="System User",send_welcome_email=0,
        roles=[dict(role=service.PERFORMER)])).insert()
    frappe.get_doc(dict(doctype="User",email=SUPERVISOR,first_name="Synthetic PMG supervisor",
        enabled=1,user_type="System User",send_welcome_email=0,
        roles=[dict(role=service.PLANNER)])).insert()
    frappe.get_doc("User",USERS[0]).add_roles(service.PLANNER)
    for kind,values in (("Company",[company]),("Department",[dept,other_dept])):
        for value in values:
            for actor in (PERFORMER,SUPERVISOR):
                frappe.get_doc(dict(doctype="User Permission",user=actor,allow=kind,
                    for_value=value,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    for actor in (PERFORMER,SUPERVISOR,USERS[0]):
        frappe.clear_cache(user=actor)
    activate(company)
    units=["CI-AIRCON-UNIT-A","CI-AIRCON-UNIT-B"]
    for unit in units:
        need(movement.create_operational_asset(dict(asset_id=unit,company=company,
             equipment_type="Aircon"))==unit,"Wrong physical unit identity")
    motor=movement.create_operational_asset(dict(asset_id="CI-AIRCON-MOTOR",company=company,
        equipment_type="Motor"))
    now=now_datetime()
    day=now.date()
    # Only synthetic fixture clock shifted; genuine admission, locks and writes.
    with patch.object(movement,"now_datetime",return_value=now-timedelta(days=20)):
        result=movement.apply_movement(company=company,close=[],install=[
            install(eq[0],units[0],"Aircon"),install(eq[1],units[1],"Aircon"),
            install(eq[3],motor,"Motor")],reason="Synthetic initial installation")
    assignments={row.operational_asset:row.name for row in frappe.get_all(LEDGER,
        filters={"name":["in",result["installed"]]},fields=["name","operational_asset"])}
    frappe.db.commit()
    protected=tuple(t for t in PROTECTED if t not in (SCHEDULE,OCCURRENCE))
    before=capture(protected)
    tracked=(SCHEDULE,OCCURRENCE,UNIT,LEDGER)
    def rejected(action,error,message):
        frappe.db.savepoint("ac_reject")
        prior=capture(tracked)
        reject(action,error,message)
        frappe.db.rollback(save_point="ac_reject")
        need(capture(tracked)==prior,"Rejected aircon operation changed persisted rows")
    def configure(unit,position,assignment,location=LOCATION,interval=7):
        return service.create_schedule(company=company,physical_location=location,
            equipment=position,operational_asset=unit,assignment=assignment,
            first_due=(day-timedelta(days=12)).isoformat(),
            earliest_completion=(day-timedelta(days=15)).isoformat(),
            interval_count=interval,interval_unit="Days",recurrence_mode="Completion Based")
    rejected(lambda:configure(units[0],eq[0],assignments[units[0]]),
             frappe.PermissionError,"review is disabled")
    frappe.conf.ccpc_aircon_review_enabled=True
    frappe.conf.ccpc_aircon_review_scopes=[[u,company,loc] for u in (USERS[0],PERFORMER,SUPERVISOR)
                                          for loc in (LOCATION,DESTINATION)]
    rejected(lambda:configure(units[0],eq[0],assignments[units[0]],DESTINATION),
             frappe.PermissionError,"outside selected physical location")
    rejected(lambda:configure(motor,eq[3],assignments[motor]),frappe.ValidationError,"Select an Aircon")
    rejected(lambda:api.list_scopes(),frappe.PermissionError,"interface is disabled")
    frappe.conf.ccpc_aircon_ui_review_scopes=[[company,LOCATION],[company,DESTINATION]]
    details=dict(equipment=eq[0],operational_asset=units[0],assignment=assignments[units[0]],
        first_due=(day-timedelta(days=12)).isoformat(),
        earliest_completion=(day-timedelta(days=15)).isoformat(),
        interval_count=7,interval_unit="Days",recurrence_mode="Completion Based")
    need(frappe.db.exists("Page","ccpc-aircon"),"Aircon Desk Page missing after schema sync")
    page=frappe.get_doc("Page","ccpc-aircon")
    need({r.role for r in page.roles}=={service.PLANNER,service.PERFORMER},"Incorrect Desk Page roles")
    stable=capture(tracked)
    candidates=api.list_setup_candidates(company,LOCATION)
    need({r["operational_asset"] for r in candidates}==set(units)
         and all(r["assignment"]==assignments[r["operational_asset"]] for r in candidates)
         and {r["room"] for r in candidates}=={"Conference Room","Office"},
         "Incorrect initial setup candidates")
    need(not api.list_setup_candidates(company,DESTINATION),"Unexpected destination candidates")
    frappe.set_user(PERFORMER)
    rejected(lambda:api.list_setup_candidates(company,LOCATION),frappe.PermissionError,"Missing explicit aircon role")
    frappe.set_user(SUPERVISOR)
    rejected(lambda:api.list_setup_candidates(company,"Unapproved location"),frappe.PermissionError,"interface location is disabled")
    need(capture(tracked)==stable,"Candidate listing changed maintenance records")
    first=api.setup_schedule(company,LOCATION,json.dumps(details))
    remaining=api.list_setup_candidates(company,LOCATION)
    need(len(remaining)==1 and remaining[0]["operational_asset"]==units[1],"Configured unit remained a candidate")
    second=configure(units[1],eq[1],assignments[units[1]],interval=14)
    need(not api.list_setup_candidates(company,LOCATION),"Scheduled units remain selectable")
    frappe.set_user(USERS[0])
    print("CCPC_AC_NATIVE_DESK_SETUP_PASS",flush=True)
    need(first==state.schedule_key(units[0]) and second==state.schedule_key(units[1]),
         "Schedule not keyed to unit")
    rejected(lambda:configure(units[0],eq[0],assignments[units[0]]),
             frappe.ValidationError,"already has a cleaning schedule")
    frappe.db.commit()
    print("CCPC_AC_NATIVE_SETUP_PASS",flush=True)
    from ccpcerp.ccpc_erp.aircon_print import render_worklist
    def report(location=LOCATION,through=day):
        return service.due_worklist(company=company,physical_location=location,through=through.isoformat())
    def printed(report):
        return render_worklist(report["rows"],company=company,through=report["through"],
            locations=[report["physical_location"]],printed_at=report["printed_at"])
    before_read=capture(tracked)
    rows=report()["rows"]
    need({r["operational_asset"] for r in rows}==set(units)
         and {r["department"] for r in rows}=={dept,other_dept},
         "Building worklist lost units across departments")
    need(all(r["equipment_asset_assignment"]==assignments[r["operational_asset"]]
             for r in rows),"Wrong worklist installation evidence")
    html=printed(report())
    need(all(u in html and assignments[u] in html for u in units)
         and "Area Incharge" in html and "J.O. ACCEPTANCE CHECKLIST" in html and "CCPC EMD F004" in html and "Cycle: 1" in html
         and "Outstanding aircon units: 2" in html,"Printed evidence missing")
    need(not report(DESTINATION)["rows"] and not report(through=day-timedelta(days=13))["rows"],
         "Location or due cutoff leaked units")
    rejected(lambda:report("Unapproved location"),frappe.PermissionError,"location is not enabled")
    frappe.set_user(USERS[1])
    rejected(lambda:report(),frappe.PermissionError,"location is not enabled")
    frappe.set_user(USERS[0])
    need({r["room"] for r in rows}=={"Conference Room","Office"}, "Room details missing")
    need("Conference Room" in html and "Office" in html,"Room details missing from checklist")
    combined=service.combined_worklist(company=company,locations=[LOCATION,DESTINATION],through=day.isoformat(),room="Conference Room")
    need(len(combined["rows"])==1 and combined["rows"][0]["operational_asset"]==units[0], "Combined room filter incorrect")
    rejected(lambda:service.combined_worklist(company=company,locations=[LOCATION,"Unapproved location"],through=day.isoformat()),frappe.PermissionError,"location is not enabled")
    rejected(lambda:service.combined_worklist(company=company,locations=[LOCATION,LOCATION],through=day.isoformat()),ValueError,"Duplicate physical location")
    need(capture(tracked)==before_read,"Worklist generated persisted records")
    frappe.db.rollback()
    # Verify an omitted administrative department grant restricts membership,
    # without persisting the fixture permission change.
    frappe.set_user("Administrator")
    grant=frappe.db.get_value("User Permission",{"user":PERFORMER,"allow":"Department",
        "for_value":other_dept,"apply_to_all_doctypes":1},"name")
    need(grant,"Missing synthetic department grant")
    frappe.db.savepoint("ac_scope")
    frappe.delete_doc("User Permission",grant)
    frappe.clear_cache(user=PERFORMER)
    frappe.set_user(PERFORMER)
    scoped=report()["rows"]
    need(len(scoped)==1 and scoped[0]["operational_asset"]==units[0],
         "Worklist exposed unit outside exact department grant")
    frappe.db.rollback(save_point="ac_scope")
    frappe.clear_cache(user=PERFORMER)
    frappe.set_user(USERS[0])
    need(capture(protected)==before,"Worklist changed business records or grants")
    frappe.db.rollback()
    frappe.set_user(PERFORMER)
    need(service.PLANNER not in frappe.get_roles() and "System Manager" not in frappe.get_roles(),
         "Synthetic performer has elevated role")
    for dt in ("Equipment Registry",UNIT,LEDGER,SCHEDULE,OCCURRENCE,"Work Request","Job Order","GL Entry"):
        need(not frappe.has_permission(dt,ptype="read",user=PERFORMER,throw=False),
             "Unexpected generic performer read: "+dt)
        need(not frappe.has_permission(dt,ptype="write",user=PERFORMER,throw=False),
             "Unexpected generic performer write: "+dt)
    scopes=api.list_scopes()
    need({(s["company"],s["physical_location"]) for s in scopes}
         =={(company,LOCATION),(company,DESTINATION)},"Incorrect API scope list")
    api_report=api.get_worklist(company,json.dumps([LOCATION]),day.isoformat())
    need({row["operational_asset"] for row in api_report["rows"]}==set(units),"Performer API projection failed")
    need("J.O. ACCEPTANCE CHECKLIST" in api.print_worklist(company,[LOCATION],day.isoformat()),
         "Performer API printing failed")
    rejected(lambda:api.get_worklist(company,["Unapproved location"],day.isoformat()),
             frappe.PermissionError,"interface location is disabled")
    rejected(lambda:api.setup_schedule(company,LOCATION,details),frappe.PermissionError,"Missing explicit aircon role")
    frappe.set_user(USERS[0])
    frappe.db.rollback()
    print("CCPC_AC_NATIVE_WORKLIST_PASS",flush=True)
    print("CCPC_AC_NATIVE_API_ROLE_PASS",flush=True)
    def selection(schedule,position,assignment,completed):
        doc=frappe.get_doc(SCHEDULE,schedule)
        return dict(schedule=schedule,equipment=position,assignment=assignment,
            sequence=doc.occurrence_sequence,revision=doc.revision,due=str(doc.next_due),
            completed_on=completed.isoformat(),remarks="Synthetic cleaning")
    def complete(rows,location=LOCATION):
        return service.complete_selected(company=company,physical_location=location,
                                         rows=rows,paper_reference="CI-PAPER")
    a=selection(first,eq[0],assignments[units[0]],day-timedelta(days=10))
    b=selection(second,eq[1],assignments[units[1]],day-timedelta(days=10))
    frappe.set_user(USERS[1])
    rejected(lambda:complete([a]),frappe.PermissionError,"location is not enabled")
    frappe.set_user(PERFORMER)
    rejected(lambda:complete([a],DESTINATION),frappe.PermissionError,"outside selected physical location")
    rejected(lambda:complete([a,dict(b,sequence=2)]),ValueError,"Inactive or stale")
    real_write=service._write
    counter=[0]
    def fail_second(doc,insert):
        if doc.doctype==OCCURRENCE:
            counter[0]+=1
            if counter[0]==2:
                raise RuntimeError("Synthetic second completion failure")
        return real_write(doc,insert)
    with patch.object(service,"_write",side_effect=fail_second):
        rejected(lambda:complete([a,b]),RuntimeError,"second completion failure")
    need(counter[0]==2,"Failure did not reach second occurrence")
    print("CCPC_AC_NATIVE_ROLLBACK_PASS",flush=True)
    results=api.save_completions(company,LOCATION,json.dumps([a,b]),"CI-PAPER")
    need(len(results)==2 and frappe.db.count(OCCURRENCE)==2,"Wrong completion count")
    first_doc=frappe.get_doc(SCHEDULE,first)
    second_doc=frappe.get_doc(SCHEDULE,second)
    need(str(first_doc.next_due)==(day-timedelta(days=3)).isoformat()
         and str(second_doc.next_due)==(day+timedelta(days=4)).isoformat(),"Wrong independent recurrence")
    historical=frappe.get_doc(OCCURRENCE,frappe.db.get_value(OCCURRENCE,{"schedule":first},"name"))
    need(historical.operational_asset==units[0] and historical.equipment_asset_assignment==assignments[units[0]]
         and historical.equipment==eq[0] and historical.physical_location==LOCATION
         and historical.department==dept and historical.room=="Conference Room" and historical.recorded_by==PERFORMER,
         "Historical completion context mismatch")
    frappe.db.commit()
    rejected(lambda:complete([a]),ValueError,"Inactive or stale")
    need(capture(protected)==before,"Cleaning altered protected business records")
    print("CCPC_AC_NATIVE_COMPLETION_PASS",flush=True)
    old_evidence=capture((OCCURRENCE,))
    old_schedule=capture((SCHEDULE,))
    stale=selection(first,eq[0],assignments[units[0]],day-timedelta(days=2))
    activate(company)
    with patch.object(movement,"now_datetime",return_value=now-timedelta(days=5)):
        new=movement.apply_movement(company=company,close=[assignments[units[0]]],
            install=[install(eq[2],units[0],"Aircon")],reason="Synthetic unit transfer")["installed"][0]
    frappe.db.commit()
    need(capture((SCHEDULE,))==old_schedule and capture((OCCURRENCE,))==old_evidence,
         "Movement rewrote aircon recurrence or history")
    frappe.set_user(PERFORMER)
    rejected(lambda:complete([stale]),frappe.ValidationError,"installation changed")
    before_read=capture(tracked)
    moved=report(DESTINATION)["rows"]
    need(len(moved)==1 and moved[0]["operational_asset"]==units[0]
         and moved[0]["equipment_asset_assignment"]==new and moved[0]["equipment"]==eq[2]
         and moved[0]["next_due"]==(day-timedelta(days=3)).isoformat() and moved[0]["room"]=="Bedroom",
         "Transferred worklist identity or due date incorrect")
    need(not report()["rows"],"Old building still lists moved or not-due unit")
    combined=service.combined_worklist(company=company,locations=[LOCATION,DESTINATION],through=(day+timedelta(days=4)).isoformat())
    need(len(combined["rows"])==2 and {r["physical_location"] for r in combined["rows"]}=={LOCATION,DESTINATION}, "Combined building membership incorrect")
    need({r["room"] for r in combined["rows"]}=={"Office","Bedroom"},"Combined room details incorrect")
    html=printed(report(DESTINATION))
    need(new in html and assignments[units[0]] not in html and "Cycle: 2" in html,
         "Transferred printout retained stale evidence")
    need(capture(tracked)==before_read,"Transferred worklist changed persisted rows")
    print("CCPC_AC_NATIVE_WORKLIST_TRANSFER_PASS",flush=True)
    current=selection(first,eq[2],new,day-timedelta(days=2))
    rejected(lambda:complete([current]),frappe.PermissionError,"outside selected physical location")
    rejected(lambda:complete([dict(current,completed_on=(day-timedelta(days=5)).isoformat())],DESTINATION),
             ValueError,"ambiguous")
    frappe.set_user(SUPERVISOR)
    need(service.PLANNER in frappe.get_roles() and service.PERFORMER not in frappe.get_roles()
         and "System Manager" not in frappe.get_roles(),"Supervisor must have no technician or manager role")
    need(len(api.get_worklist(company,[DESTINATION],day.isoformat())["rows"])==1,"Supervisor cannot read worklist")
    done=api.save_completions(company,DESTINATION,json.dumps([current]),"CI-PAPER")[0]
    latest=frappe.get_doc(OCCURRENCE,done["occurrence"])
    need(latest.operational_asset==units[0] and latest.equipment==eq[2]
         and latest.equipment_asset_assignment==new and latest.physical_location==DESTINATION and latest.room=="Bedroom"
         and latest.performed_by==SUPERVISOR and latest.recorded_by==SUPERVISOR,
         "Transferred unit history incorrect")
    need(str(frappe.get_doc(SCHEDULE,first).next_due)==(day+timedelta(days=5)).isoformat()
         and frappe.db.count(SCHEDULE)==2 and frappe.db.count(OCCURRENCE)==3,"Transfer reset schedule")
    need(frappe.db.sql("SELECT * FROM `tabCCPC Aircon Occurrence` WHERE name=%s",(historical.name,))[0]
         in old_evidence[OCCURRENCE],"Previous completion changed")
    frappe.db.commit()
    print("CCPC_AC_NATIVE_TRANSFER_PASS",flush=True)
    print("CCPC_AC_NATIVE_ROOM_COMBINED_PASS",flush=True)
    def alter():
        doc=frappe.get_doc(OCCURRENCE,historical.name)
        doc.remarks="Changed"
        doc.save(ignore_permissions=True)
    rejected(alter,frappe.PermissionError,"authorized service")
    rejected(lambda:frappe.delete_doc(OCCURRENCE,historical.name,ignore_permissions=True),
             frappe.PermissionError,"cannot be deleted")
    need(capture(protected)==before and frappe.db.count("Asset")==0,
         "Aircon maintenance changed protected records or invented financial Asset")
    print("CCPC_AC_NATIVE_PROTECTED_PASS",flush=True)
    # Exercise the actual existing lubrication API with the same supervisor-only user.
    from ccpcerp.ccpc_erp import pm_service as pm, pm_api
    frappe.conf.ccpc_pm_review_enabled=True
    frappe.conf.ccpc_pm_ui_review_scopes=[[company,dept]]
    need(pm.PERFORMER not in frappe.get_roles(),"Supervisor must not inherit technician role assignment")
    stable=capture(tuple(t for t in protected if t not in ("CCPC PM Schedule","CCPC PM Occurrence")))
    pm_day=pm._today()
    key=pm.create_schedule(company=company,department=dept,equipment=eq[0],category="Greasing",
        maintenance_point="Synthetic bearing",task_description="Synthetic lubrication",
        instruction_reference="Synthetic instruction",first_due=pm_day.isoformat(),
        earliest_completion=pm_day.isoformat(),recurrence_mode="Completion Based",
        interval_count=30,interval_unit="Days",lubricant_specification="Synthetic specification")
    rows=pm_api.get_worklist(company,dept,"Greasing",pm_day.isoformat())["rows"]
    need(len(rows)==1 and rows[0]["schedule"]==key,"Supervisor lubrication worklist missing")
    row=dict(schedule=key,sequence=1,revision=1,due=pm_day.isoformat(),completed_on=pm_day.isoformat())
    completed=pm_api.save_completions(company,dept,"Greasing",json.dumps([row]))[0]
    event=frappe.get_doc("CCPC PM Occurrence",completed["occurrence"])
    need(event.performed_by==SUPERVISOR and event.recorded_by==SUPERVISOR
         and str(event.next_due_at_completion)==(pm_day+timedelta(days=30)).isoformat(),
         "Supervisor lubrication completion audit or next date incorrect")
    need(capture(tuple(t for t in protected if t not in ("CCPC PM Schedule","CCPC PM Occurrence")))==stable,
         "Supervisor completion modified protected business records")
    frappe.db.commit()
    print("CCPC_AC_NATIVE_SUPERVISOR_PASS",flush=True)
    from test_aircon_browser import review as browser_review
    browser_protected=capture(protected)
    old_events=capture((OCCURRENCE,))[OCCURRENCE]
    frappe.db.rollback()
    saved=browser_review(company=company,locations=[LOCATION,DESTINATION],worker_user=PERFORMER,
        planner_user=SUPERVISOR,units=units,today=day,reconnect=connect)
    need(len(saved)==2 and {r["schedule"] for r in saved}=={first,second},"Unexpected browser save results")
    for result,actor,interval in zip(saved,(PERFORMER,SUPERVISOR),(7,14)):
        event=frappe.get_doc(OCCURRENCE,result["occurrence"])
        need(event.recorded_by==actor and str(event.completed_on)==day.isoformat()
             and str(event.next_due_at_completion)==(day+timedelta(days=interval)).isoformat(),
             "Browser audit or recurrence incorrect")
    need(frappe.db.count(SCHEDULE)==2 and frappe.db.count(OCCURRENCE)==len(old_events)+2
         and set(old_events)<=set(capture((OCCURRENCE,))[OCCURRENCE])
         and capture(protected)==browser_protected,"Browser changed protected records")
    print("CCPC_AC_NATIVE_BROWSER_PERSISTENCE_PASS",flush=True)
    print("CCPC_AC_NATIVE_PASS",flush=True)


if __name__=="__main__":
    need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
         and os.environ.get("CCPC_AIRCON_NATIVE_REVIEW")=="1","Hosted review only")
    need(Path.cwd()==Path(os.environ["BENCH_DIR"]).resolve()/"sites","Wrong working path")
    need(subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()==PIN,
         "Wrong application pin")
    connect()
    try:
        run()
    finally:
        frappe.db.rollback()
        frappe.destroy()
