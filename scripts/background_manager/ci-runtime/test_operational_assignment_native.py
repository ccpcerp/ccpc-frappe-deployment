"""Hosted synthetic Operational Asset registration and movement acceptance."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import threading
import time
from unittest.mock import patch

import frappe

SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
PIN = "9cec31d744b58062dbba2d6695d8754bd318eaec"
USERS = ("ci-operational-a@example.invalid", "ci-operational-b@example.invalid")
UNIT = "CCPC Operational Asset"
LEDGER = "Equipment Asset Assignment"
PROTECTED = ("Asset", "Company", "Department", "Equipment Registry", "Work Request",
             "Job Order", "Stock Entry", "Stock Entry Detail", "Stock Ledger Entry",
             "GL Entry", "Bin", "Sales Invoice", "Purchase Invoice",
             "CCPC PM Schedule", "CCPC PM Occurrence", "CCPC Aircon Schedule",
             "CCPC Aircon Occurrence", "User Permission", "Has Role", "Custom DocPerm")


def need(ok, message):
    if not ok:
        raise AssertionError(message)


def connect():
    frappe.init(SITE, sites_path=".")
    frappe.connect()
    need(frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
         and frappe.db.sql("SELECT DATABASE()")[0][0] == DB, "Wrong synthetic site")
    need(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler, "Scheduler not held")
    need(not any(v for k,v in frappe.conf.items() if k.startswith(
        ("ccpc_pm_", "ccpc_aircon_", "ccpc_intercompany_", "ccpc_operational_asset_"))),
        "Unexpected persistent opt-in")
    frappe.set_user("Administrator")


def activate(company, actor=USERS[0]):
    frappe.conf.ccpc_operational_asset_review_enabled = True
    frappe.conf.ccpc_operational_asset_review_scopes = [[u, company] for u in USERS]
    frappe.set_user(actor)


def capture(tables):
    return {dt: frappe.db.sql("SELECT * FROM `tab" + dt + "` ORDER BY name") for dt in tables}


def reject(action, expected, message):
    try:
        action()
    except expected as exc:
        need(message in str(exc), "Unexpected rejection: "+str(exc))
    else:
        raise AssertionError("Unexpected successful operation")


def fixture():
    from frappe.installer import install_app
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    need(set(frappe.get_installed_apps()) == {"frappe","erpnext"}, "Fresh seed required")
    need(frappe.db.count("Company")==0 and frappe.db.count("Item")==0, "Nonempty business seed")
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    for preset in get_preset_records("Philippines"):
        if preset.get("doctype") in ("Warehouse Type","Stock Entry Type") and not frappe.db.exists(preset["doctype"],preset["name"]):
            frappe.get_doc(preset).insert()
    company=frappe.get_doc(dict(doctype="Company",company_name="CI Operational Plant",abbr="CIOP",
        default_currency="PHP",country="Philippines",create_chart_of_accounts_based_on="Standard Template",
        chart_of_accounts="Standard")).insert().name
    depts=[frappe.get_doc(dict(doctype="Department",department_name="CI OP Area "+suffix,
           company=company,is_group=0)).insert().name for suffix in ("A","B")]
    eq=[frappe.get_doc(dict(doctype="Equipment Registry",equipment_number="CI-OP-"+str(i),
        equipment_description="Synthetic operational position",company=company,department=depts[i%2],
        physical_location="Synthetic building",status="Active")).insert().name for i in range(4)]
    for actor in USERS:
        frappe.get_doc(dict(doctype="User",email=actor,first_name="Synthetic assignment reviewer",
             enabled=1,user_type="System User",send_welcome_email=0,
             roles=[dict(role="System Manager")])).insert()
        for kind,values in (("Company",[company]),("Department",depts)):
            for value in values:
                frappe.get_doc(dict(doctype="User Permission",user=actor,allow=kind,for_value=value,
                                    apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    for actor in USERS:
        frappe.clear_cache(user=actor)
    frappe.db.rollback()
    return company,eq


def install(eq, unit, slot):
    return dict(equipment=eq,operational_asset=unit,component_position=slot)


def concurrent(company, eq, unit, commit_first):
    """Observe a competing locking statement before releasing the first request."""
    from ccpcerp.ccpc_erp import operational_assignment_service as service
    ready,started,release,finished=[threading.Event() for _ in range(4)]
    ids={}
    def worker(index):
        try:
            connect()
            activate(company, USERS[index])
            frappe.db.sql("SET SESSION innodb_lock_wait_timeout=25")
            ids[index]=int(frappe.db.sql("SELECT CONNECTION_ID()")[0][0])
            if index:
                started.set()
            try:
                result=service.apply_movement(company=company,close=[],
                    install=[install(eq[index],unit,"Race motor")],reason="Synthetic concurrent install")
            except ValueError as exc:
                need(index==1 and "Physical asset has an overlapping assignment" in str(exc),
                     "Unexpected concurrency denial")
                frappe.db.rollback()
                return "duplicate",None
            if index==0:
                ready.set()
                need(release.wait(35),"Hold timed out")
                if not commit_first:
                    frappe.db.rollback()
                    return "rollback",None
            frappe.db.commit()
            return "commit",result["installed"][0]
        finally:
            if index:
                finished.set()
            if getattr(frappe.local,"db",None):
                frappe.db.rollback()
            frappe.destroy()
    frappe.db.rollback()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(worker,0)
        try:
            need(ready.wait(25),"First installation did not reach hold")
            b=pool.submit(worker,1)
            need(started.wait(10) and ids[0]!=ids[1],"Independent connection missing")
            deadline=time.monotonic()+12
            seen=False
            while time.monotonic()<deadline and not finished.is_set():
                for proc in frappe.db.sql("SHOW FULL PROCESSLIST",as_dict=True):
                    if int(proc.Id)==ids[1] and "FOR UPDATE" in str(proc.Info or "").upper() and int(proc.Time or 0)>=1:
                        seen=True
                        break
                if seen:
                    break
                time.sleep(.1)
            need(seen and not finished.is_set(),"No overlapping locking SQL observed")
        finally:
            release.set()
        first,second=a.result(timeout=40),b.result(timeout=40)
    frappe.db.rollback()
    need(first[0]==("commit" if commit_first else "rollback")
         and second[0]==("duplicate" if commit_first else "commit"),"Wrong concurrent result")
    rows=frappe.get_all(LEDGER,filters={"operational_asset":unit},fields=["name","equipment","removed_on"])
    need(len(rows)==1 and not rows[0].removed_on and rows[0].equipment==eq[0 if commit_first else 1],
         "Concurrent movement produced unexpected history")



def repair_history(company, eq, ids):
    """Persist actual Work Request and Job Order snapshots across movement."""
    from ccpcerp.ccpc_erp import operational_assignment_service as service
    from ccpcerp.ccpc_erp.doctype.work_request.work_request import make_job_order
    from ccpcerp.ccpc_erp.operational_repair_snapshot import historical_snapshot
    protected = tuple(t for t in PROTECTED if t not in ("Work Request", "Job Order"))
    before = capture(protected)
    pump = frappe.db.get_value(LEDGER, {"operational_asset": ids[1], "equipment": eq[0]}, "name")
    motor = frappe.db.get_value(LEDGER, {"operational_asset": ids[3], "equipment": eq[0]}, "name")
    need(pump and motor, "Repair component fixture missing")
    def request(equipment, selection=None):
        return frappe.get_doc(dict(doctype="Work Request", naming_series="WR-.##",
            company=company, equipment=equipment, request_type="Equipment",
            priority="2", maintenance_section="Mechanical", status="Open",
            problem_description="Synthetic repair", affected_component_assignment=selection))
    def standalone(equipment, selection=None):
        return frappe.get_doc(dict(doctype="Job Order", company=company,
            equipment=equipment, priority="2", status="Open",
            problem_description="Synthetic repair", affected_component_assignment=selection))
    def rejected(action, expected, message):
        frappe.db.savepoint("repair_reject")
        state=capture(("Work Request","Job Order",UNIT,LEDGER))
        reject(action, expected, message)
        frappe.db.rollback(save_point="repair_reject")
        need(capture(("Work Request","Job Order",UNIT,LEDGER))==state,
             "Rejected repair changed persisted records")
    frappe.conf.ccpc_operational_asset_review_enabled=False
    rejected(lambda:request(eq[0],pump).insert(),frappe.PermissionError,"review is disabled")
    activate(company)
    rejected(lambda:request(eq[1],pump).insert(),frappe.ValidationError,"not currently assigned")
    general=request(eq[0]).insert()
    general_job=standalone(eq[0]).insert()
    need(not any(historical_snapshot(general).values()) and
         not any(historical_snapshot(general_job).values()),"General repair inferred a component")
    source=request(eq[0],pump)
    source.operational_asset=ids[3]
    source.component_position="Forged position"
    source.insert()
    direct=standalone(eq[0],motor).insert()
    expected=dict(affected_component_assignment=pump,operational_asset=ids[1],
                  component_position="Oil Pump")
    need(historical_snapshot(frappe.get_doc("Work Request",source.name))==expected,
         "Work Request snapshot was not derived from assignment")
    need(historical_snapshot(frappe.get_doc("Job Order",direct.name))==dict(
         affected_component_assignment=motor,operational_asset=ids[3],
         component_position="Drive Motor"),"Standalone Job Order snapshot missing")
    need(not source.asset and not direct.asset, "Operational repair invented financial Asset")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_REPAIR_SELECTION_PASS",flush=True)
    movement=service.apply_movement(company=company,close=[pump],
         install=[install(eq[1],ids[1],"Oil Pump")],reason="Synthetic repair transfer")
    new_assignment=movement["installed"][0]
    frappe.db.commit()
    rejected(lambda:request(eq[0],pump).insert(),frappe.ValidationError,"not currently assigned")
    rejected(lambda:standalone(eq[0],new_assignment).insert(),frappe.ValidationError,"not currently assigned")
    mapped=make_job_order(source.name)
    mapped.status="Open"
    mapped.insert()
    frappe.db.commit()
    source=frappe.get_doc("Work Request",source.name)
    mapped=frappe.get_doc("Job Order",mapped.name)
    need(historical_snapshot(source)==historical_snapshot(mapped)==expected,
         "Mapped Job Order lost historical component identity")
    # Job Order uses Frappe's integer autoincrement primary key, whereas the
    # Work Request backlink is a Link (varchar). Compare exact identities
    # across these native representations, with independent field diagnostics.
    need(source.job_order is not None and str(source.job_order)==str(mapped.name),
         "Work Request backlink mismatch: "+repr((source.job_order,mapped.name)))
    need(mapped.work_request==source.name,
         "Job Order forward link mismatch: "+repr((mapped.work_request,source.name)))
    need(mapped.equipment==eq[0],
         "Job Order equipment mismatch: "+repr((mapped.equipment,eq[0])))
    need(source.status=="Converted to Job Order",
         "Work Request conversion status mismatch: "+repr(source.status))
    mapped.corrective_action="Synthetic repair completed"
    mapped.save()
    source.reload()
    need(historical_snapshot(source)==historical_snapshot(mapped)==expected,
         "Ordinary update changed historical snapshot")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_REPAIR_HISTORY_PASS",flush=True)
    def rewrite(dt,name,field,value):
        doc=frappe.get_doc(dt,name)
        doc.set(field,value)
        doc.save()
    rejected(lambda:rewrite("Work Request",source.name,"affected_component_assignment",new_assignment),
             frappe.ValidationError,"snapshot cannot change")
    rejected(lambda:rewrite("Job Order",mapped.name,"component_position","Other position"),
             frappe.ValidationError,"snapshot cannot change")
    rejected(lambda:rewrite("Job Order",general_job.name,"operational_asset",ids[1]),
             frappe.ValidationError,"Incomplete historical component snapshot")
    need(capture(protected)==before,"Repair fixture changed protected master or financial records")
    need(frappe.db.count("Asset")==0,"Unexpected financial Asset created by repair")
    print("CCPC_OP_NATIVE_REPAIR_IMMUTABLE_PASS",flush=True)



def legacy_alias(company, eq, spare_unit):
    """Compatibility with actual native submitted Assets and legacy singleton history."""
    from ccpcerp.ccpc_erp import operational_assignment_service as service
    from ccpcerp.ccpc_erp.equipment_asset import get_current_equipment_asset
    from frappe.utils import now_datetime, add_days, today
    frappe.set_user("Administrator")
    # Isolated synthetic financial fixture only: never infer a plant valuation.
    account=frappe.db.get_value("Account",{"company":company,"account_type":"Fixed Asset","is_group":0},"name")
    need(account,"Synthetic chart lacks fixed asset account")
    category=frappe.get_doc(dict(doctype="Asset Category",asset_category_name="CI Legacy Motors",
        non_depreciable_category=1,enable_cwip_accounting=0,
        accounts=[dict(company_name=company,fixed_asset_account=account)])).insert().name
    # Reuse the accepted populated PM/stock fixture pattern: the cross-run
    # baseline deliberately lacks a complete setup-wizard business dataset.
    for dt,name,values in (("UOM","Nos",dict(uom_name="Nos",must_be_whole_number=1)),
                           ("Item Group","CI Legacy Materials",dict(item_group_name="CI Legacy Materials",is_group=0))):
        if not frappe.db.exists(dt,name):
            frappe.get_doc(dict(doctype=dt,**values)).insert()
    group="CI Legacy Materials"
    need(frappe.db.exists("Item Group",group) and frappe.db.exists("UOM","Nos"),
         "Synthetic item reference initialization failed")
    item=frappe.get_doc(dict(doctype="Item",item_code="CI-LEGACY-MOTOR",item_name="Synthetic legacy motor",
        item_group=group,stock_uom="Nos",is_stock_item=0,is_fixed_asset=1,asset_category=category)).insert()
    location=frappe.get_doc(dict(doctype="Location",location_name="CI Legacy Location",is_group=0)).insert().name
    asset=frappe.get_doc(dict(doctype="Asset",asset_name="Synthetic legacy motor",item_code=item.name,
        asset_category=category,company=company,location=location,asset_owner="Company",
        asset_type="Existing Asset",purchase_date=add_days(today(),-30),available_for_use_date=add_days(today(),-30),
        calculate_depreciation=0,net_purchase_amount=100,purchase_amount=100,asset_quantity=1)).insert()
    asset.submit()
    need(asset.docstatus==1,"Native Asset fixture not submitted")
    dept=frappe.db.get_value("Equipment Registry",eq[0],"department")
    positions=[frappe.get_doc(dict(doctype="Equipment Registry",equipment_number="CI-LEGACY-"+str(i),
        equipment_description="Synthetic legacy position",company=company,department=dept,
        physical_location="Synthetic building",status="Active")).insert().name for i in range(2)]
    legacy=frappe.get_doc(dict(doctype=LEDGER,equipment=positions[0],asset=asset.name,
        installed_on=now_datetime(),remarks="Original native singleton")).insert()
    old=frappe.get_doc(dict(doctype="Work Request",naming_series="WR-.##",company=company,
        equipment=positions[0],request_type="Equipment",priority="2",maintenance_section="Mechanical",
        status="Open",problem_description="Synthetic legacy repair")).insert()
    need(old.asset==asset.name and old.equipment_asset_assignment==legacy.name,
         "Existing native snapshot missing")
    # Native Asset read is not implied by review authority. Supply its normal
    # accounting role only to the synthetic reviewer, never change DocPerms.
    user=frappe.get_doc("User",USERS[0])
    user.add_roles("Accounts User")
    frappe.db.commit()
    frappe.clear_cache(user=USERS[0])
    activate(company)
    protected=PROTECTED+("Asset Movement","Asset Movement Item","Item","Asset Category","Asset Category Account")
    before=capture(protected)
    def create(n):
        return service.create_operational_asset(dict(asset_id=n,company=company,
            equipment_type="Motor",native_asset=asset.name))
    alias=create("CI-OP-LEGACY-ALIAS")
    reject(lambda:create("CI-OP-LEGACY-DUPLICATE"),frappe.ValidationError,"already linked")
    def move(close,rows):
        return service.apply_movement(company=company,close=close,install=rows,reason="Synthetic alias review")
    stable=capture((UNIT,LEDGER))
    reject(lambda:move([], [install(positions[1],alias,"Drive Motor")]),ValueError,"Physical asset")
    reject(lambda:move([], [install(positions[0],spare_unit,"Auxiliary Motor")]),ValueError,"legacy mapping")
    need(capture((UNIT,LEDGER))==stable,"Blocked alias operation changed records")
    need(get_current_equipment_asset(positions[0])==(legacy.name,asset.name),"Legacy singleton lookup changed")
    print("CCPC_OP_NATIVE_LEGACY_BLOCK_PASS",flush=True)
    # Explicit normal legacy closure, not a rewrite or inferred migration.
    legacy=frappe.get_doc(LEDGER,legacy.name)
    legacy.removed_on=now_datetime()
    legacy.removal_reason="Synthetic explicit legacy closure"
    legacy.save()
    movement=move([], [install(positions[1],alias,"Drive Motor"),install(positions[0],spare_unit,"Auxiliary Motor")])
    rows=frappe.get_all(LEDGER,filters={"operational_asset":alias},fields=["name","asset","equipment","removed_on"])
    need(len(rows)==1 and rows[0].asset==asset.name and rows[0].equipment==positions[1]
         and not rows[0].removed_on,"Native alias installation identity mismatch")
    need(get_current_equipment_asset(positions[1])==(None,None),"Operational alias inferred as legacy snapshot")
    state=capture((UNIT,LEDGER))
    frappe.db.savepoint("alias_reverse")
    reject(lambda:frappe.get_doc(dict(doctype=LEDGER,equipment=eq[2],asset=asset.name,
          installed_on=now_datetime())).insert(),frappe.ValidationError,"overlaps")
    frappe.db.rollback(save_point="alias_reverse")
    need(capture((UNIT,LEDGER))==state,"Rejected reverse legacy installation changed history")
    saved=frappe.get_doc("Work Request",old.name)
    need(saved.asset==asset.name and saved.equipment_asset_assignment==legacy.name
         and not saved.operational_asset,"Original legacy repair snapshot rewritten")
    need(capture(protected)==before,"Legacy alias operation changed protected records")
    need(frappe.db.count("Asset")==1,"Alias created a duplicate financial Asset")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_LEGACY_ALIAS_PASS",flush=True)


def run():
    from ccpcerp.ccpc_erp import operational_assignment_service as service
    from ccpcerp.ccpc_erp.equipment_asset import get_current_equipment_asset
    company,eq=fixture()
    before=capture(PROTECTED)
    def create(n):
        return service.create_operational_asset(dict(asset_id=n,company=company,equipment_type="Motor"))
    frappe.set_user(USERS[0])
    reject(lambda:create("CI-OP-DENIED"),frappe.PermissionError,"review is disabled")
    activate(company)
    ids=["CI-OP-U"+str(i) for i in range(7)]
    for n in ids:
        need(create(n)==n,"Identity mismatch")
    need(frappe.db.count(UNIT)==len(ids),"Wrong operational master count")
    need(all(not r.native_asset and not r.serial_number for r in frappe.get_all(
        UNIT,fields=["native_asset","serial_number"])),"Invented optional identity information")
    reject(lambda:create(ids[0]),frappe.ValidationError,"ID already exists")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_VALUATION_FREE_PASS",flush=True)
    def move(close, rows):
        return service.apply_movement(company=company,close=close,install=rows,reason="Synthetic movement")
    result=move([], [install(eq[0],ids[0],"Drive Motor"),install(eq[0],ids[1],"Oil Pump"),
                     install(eq[1],ids[2],"Drive Motor")])
    first,pump,other=[frappe.db.get_value(LEDGER,{"operational_asset":n},"name") for n in ids[:3]]
    need(len(result["installed"])==3 and frappe.db.count(LEDGER)==3,"Wrong initial occupancy")
    need(get_current_equipment_asset(eq[0])==(None,None),"Legacy helper chose arbitrary component")
    frappe.db.commit()
    state=capture((UNIT,LEDGER))
    reject(lambda:move([], [install(eq[2],ids[0],"Spare motor")]),ValueError,"Physical asset")
    reject(lambda:move([], [install(eq[0],ids[3],"DRIVE MOTOR")]),ValueError,"Component position")
    need(capture((UNIT,LEDGER))==state,"Rejected operation changed history")
    print("CCPC_OP_NATIVE_MULTIPLE_COMPONENTS_PASS",flush=True)
    # Actual first closure and first insert succeed before injected second insert fails.
    original=service.write
    inserts=[]
    def fail_second(doc,**kwargs):
        if doc.doctype==LEDGER and kwargs["insert"]:
            inserts.append(doc.operational_asset)
            if len(inserts)==2:
                raise RuntimeError("Synthetic second installation fault")
        return original(doc,**kwargs)
    time.sleep(.05)
    with patch.object(service,"write",side_effect=fail_second):
        reject(lambda:move([first,other],[install(eq[0],ids[2],"Drive Motor"),
            install(eq[1],ids[0],"Drive Motor")]),RuntimeError,"second installation fault")
    need(len(inserts)==2 and capture((UNIT,LEDGER))==state,"Failed swap left partial state")
    print("CCPC_OP_NATIVE_SWAP_ROLLBACK_PASS",flush=True)
    swapped=move([first,other],[install(eq[0],ids[2],"Drive Motor"),install(eq[1],ids[0],"Drive Motor")])
    need(len(swapped["closed"])==len(swapped["installed"])==2,"Incomplete swap")
    need(frappe.db.count(LEDGER)==5 and not frappe.db.get_value(LEDGER,pump,"removed_on"),
         "Unrelated pump changed")
    for old,new in ((first,ids[0]),(other,ids[2])):
        successor=frappe.db.get_value(LEDGER,{"operational_asset":new,"name":["in",swapped["installed"]]},
                                     ["installed_on","equipment"],as_dict=True)
        need(frappe.db.get_value(LEDGER,old,"removed_on")==successor.installed_on,"Movement interval gap")
    stable=capture((UNIT,LEDGER))
    reject(lambda:move([first],[]),frappe.ValidationError,"already closed")
    need(capture((UNIT,LEDGER))==stable,"Stale closure changed history")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_ATOMIC_SWAP_PASS",flush=True)
    time.sleep(.05)
    current=frappe.db.get_value(LEDGER,{"operational_asset":ids[2],"name":["in",swapped["installed"]]},"name")
    replacement=move([current],[install(eq[0],ids[3],"Drive Motor")])
    need(frappe.db.count(LEDGER)==6 and len(replacement["installed"])==1
         and not frappe.db.get_value(LEDGER,pump,"removed_on"),"Replacement changed unrelated components")
    frappe.db.commit()
    print("CCPC_OP_NATIVE_REPLACEMENT_PASS",flush=True)
    concurrent(company,eq[2:4],ids[4],True)
    print("CCPC_OP_NATIVE_CONCURRENT_DUPLICATE_PASS",flush=True)
    # Separate slot name for second independent race; remove first committed
    # assignment through the genuine service before reusing its destination.
    race=frappe.db.get_value(LEDGER,{"operational_asset":ids[4]},"name")
    move([race],[])
    frappe.db.commit()
    concurrent(company,eq[2:4],ids[5],False)
    print("CCPC_OP_NATIVE_CONCURRENT_ROLLBACK_PASS",flush=True)
    need(capture(PROTECTED)==before,"Protected records changed")
    need(frappe.db.count("Asset")==0,"Unexpected financial Asset created")
    print("CCPC_OP_NATIVE_PROTECTED_PASS",flush=True)
    repair_history(company,eq,ids)
    legacy_alias(company,eq,ids[6])
    print("CCPC_OP_NATIVE_PASS",flush=True)


if __name__=="__main__":
    need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
         and os.environ.get("CCPC_OPERATIONAL_NATIVE_REVIEW")=="1","Hosted review only")
    need(Path.cwd()==Path(os.environ["BENCH_DIR"]).resolve()/"sites","Wrong working path")
    need(subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()==PIN,
         "Wrong application pin")
    connect()
    try:
        run()
    finally:
        frappe.db.rollback()
        frappe.destroy()
