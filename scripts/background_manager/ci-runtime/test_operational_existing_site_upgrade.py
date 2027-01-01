"""Hosted-only populated PM to Operational Asset schema upgrade."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import frappe
from test_pm_existing_site_upgrade import normalized, role_compare
from test_operational_assignment_native import fixture, LEDGER, USERS, connect

OLD="d8fb168d0cea5f48e7deb1eb0d947f14bc040487"
NEW="9cec31d744b58062dbba2d6695d8754bd318eaec"
SITE="ci-cross.localhost"
NEW_TABLES=("CCPC Operational Asset","CCPC Aircon Schedule","CCPC Aircon Occurrence")
ADDED={LEDGER:{"operational_asset","component_position","component_position_key"},
       "Work Request":{"affected_component_assignment","operational_asset","component_position"},
       "Job Order":{"affected_component_assignment","operational_asset","component_position"}}
PROTECTED=(LEDGER,"Work Request","Job Order","Asset","Asset Movement","Asset Movement Item",
    "Asset Category","Asset Category Account","Location","Company","Department","Equipment Registry",
    "CCPC Section","Item","Item Group","UOM","Warehouse","Account","Stock Entry","Stock Entry Detail",
    "Stock Ledger Entry","GL Entry","Bin","Payment Ledger Entry","Sales Invoice","Purchase Invoice",
    "Withdrawal Slip","Withdrawal Slip Item","CCPC PM Schedule","CCPC PM Occurrence",
    "User Permission","Has Role","Custom DocPerm","Patch Log","Role")


def need(ok,message):
    if not ok:
        raise AssertionError(message)


def inventory():
    return {dt:[r[0] for r in frappe.db.sql("SHOW COLUMNS FROM `tab"+dt+"`")] for dt in PROTECTED}


def capture(cols):
    return normalized({dt:frappe.db.sql("SELECT "+",".join("`"+f+"`" for f in fields)
        +" FROM `tab"+dt+"` ORDER BY name") for dt,fields in cols.items()})


def configuration():
    return hashlib.sha256((Path(SITE)/"site_config.json").read_bytes()).hexdigest()


def seed(path):
    from frappe.migrate import SiteMigration
    from frappe.utils import now_datetime,add_days,today,getdate,flt
    from ccpcerp.ccpc_erp.doctype.work_request.work_request import make_job_order
    need(not path.exists(),"Unexpected baseline file")
    company,eq=fixture()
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
    linked=make_job_order(old.name)
    linked.status="Open"
    linked.insert()
    need(linked.asset==asset.name and linked.equipment_asset_assignment==legacy.name,
         "Legacy Job Order snapshot missing")
    plain=frappe.get_doc(dict(doctype="Work Request",naming_series="WR-.##",company=company,
        equipment=eq[0],request_type="Equipment",priority="2",maintenance_section="Mechanical",
        status="Open",problem_description="Synthetic general repair")).insert()
    general=make_job_order(plain.name)
    general.status="Open"
    general.insert()
    need(not general.asset and not general.equipment_asset_assignment,"General repair snapshot not blank")
    day=getdate()
    fiscal="CI-OP-UPGRADE-"+str(day.year)
    if not frappe.db.exists("Fiscal Year",fiscal):
        frappe.get_doc(dict(doctype="Fiscal Year",year=fiscal,year_start_date=str(day.year)+"-01-01",
            year_end_date=str(day.year)+"-12-31",companies=[dict(company=company)])).insert()
    warehouse=frappe.db.get_value("Warehouse",{"company":company,"warehouse_name":"Stores","is_group":0},"name")
    need(warehouse,"Missing warehouse")
    stock=frappe.get_doc(dict(doctype="Item",item_code="CI-OP-UPGRADE-STOCK",item_name="Synthetic bearing",
        item_group=group,stock_uom="Nos",is_stock_item=1,valuation_method="Moving Average")).insert()
    receipt=frappe.get_doc(dict(doctype="Stock Entry",stock_entry_type="Material Receipt",
        purpose="Material Receipt",company=company,items=[dict(item_code=stock.name,t_warehouse=warehouse,
        qty=10,basic_rate=125,allow_zero_valuation_rate=0)])).insert()
    receipt.submit()
    frappe.db.commit()
    for attempt in (1,2):
        SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
        connect()
        need(not any(frappe.db.table_exists(dt) for dt in NEW_TABLES),"New tables already present")
        cols=inventory()
        rows=capture(cols)
        config=configuration()
        if attempt==1:
            first=(cols,rows,config)
        else:
            need(cols==first[0] and config==first[2],"Old repeat changed columns or config")
            refresh=role_compare(first[1]["Has Role"],rows["Has Role"],cols["Has Role"],control=True)
            for dt in cols:
                if dt!="Has Role":
                    need(rows[dt]==first[1][dt],"Old repeat changed protected rows: "+dt)
        frappe.db.rollback()
    gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":receipt.name,"is_cancelled":0},
        fields=["debit","credit"])
    need(gl and flt(sum(r.debit for r in gl),2)==flt(sum(r.credit for r in gl),2)==1250,
        "Stock receipt ledger not balanced")
    need(flt(frappe.db.get_value("Bin",{"item_code":stock.name,"warehouse":warehouse},"stock_value"),2)==1250,
        "Stock valuation mismatch")
    need(len(rows[LEDGER])==1 and len(rows["Work Request"])==2 and len(rows["Job Order"])==2
         and len(rows["Asset"])==1,"Legacy fixtures incomplete")
    data=dict(columns=cols,rows=rows,config=config,refresh=refresh,company=company,
        equipment=positions[0],assignment=legacy.name,asset=asset.name,work_request=old.name,job_order=str(linked.name))
    frappe.db.rollback()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as stream:
        json.dump(data,stream,sort_keys=True)
    print("CCPC_OP_MIGRATION_BASELINE_PASS",flush=True)


def migrate(path):
    from frappe.migrate import SiteMigration
    from ccpcerp.ccpc_erp import operational_assignment_service as service
    from ccpcerp.ccpc_erp.equipment_asset import get_current_equipment_asset
    from ccpcerp.ccpc_erp.aircon_service import _authority,PLANNER,_indexes
    data=json.loads(path.read_text())
    oldcols=data["columns"]
    need(inventory()==oldcols and capture(oldcols)==data["rows"],"Pre-migration baseline changed")
    need(configuration()==data["config"],"Pre-migration config changed")
    frappe.db.rollback()
    for attempt in (1,2):
        SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
        connect()
        cols=inventory()
        for dt,fields in oldcols.items():
            need(set(cols[dt])==set(fields)|ADDED.get(dt,set()),"Unexpected column difference: "+dt)
        after=capture(oldcols)
        for dt,rows in data["rows"].items():
            if dt=="Has Role":
                role_compare(rows,after[dt],oldcols[dt],allowed={tuple(k) for k in data["refresh"]})
            else:
                need(rows==after[dt],"Existing rows changed: "+dt)
        need(configuration()==data["config"],"Site configuration changed")
        for dt,fields in ADDED.items():
            need(all(not frappe.db.get_value(dt,name,field)
                for name in frappe.get_all(dt,pluck="name") for field in fields),"Existing component field populated: "+dt)
        need(all(frappe.db.table_exists(dt) and frappe.db.count(dt)==0
                 and not frappe.get_meta(dt,cached=False).permissions for dt in NEW_TABLES),
             "New private tables missing, populated or generically granted")
        service.require_unique(service.UNIT,"asset_id")
        service.require_unique(service.UNIT,"native_asset")
        _indexes()
        need(get_current_equipment_asset(data["equipment"])==(data["assignment"],data["asset"]),
             "Existing legacy lookup changed")
        for dt,key in (("Work Request","work_request"),("Job Order","job_order")):
            doc=frappe.get_doc(dt,data[key])
            need(doc.asset==data["asset"] and doc.equipment_asset_assignment==data["assignment"],
                 "Existing legacy repair identity changed")
        frappe.set_user(USERS[0])
        for action,expected in ((lambda:service.authority(data["company"]),"review is disabled"),
                (lambda:_authority(PLANNER,data["company"],"Synthetic building"),"prototype is held")):
            try:
                action()
            except frappe.PermissionError as exc:
                need(expected in str(exc),"Unexpected default denial")
            else:
                raise AssertionError("Migration enabled private writes")
        frappe.set_user("Administrator")
        frappe.db.rollback()
        print("CCPC_OP_MIGRATION_REPEAT_PASS:"+str(attempt),flush=True)
    print("CCPC_OP_MIGRATION_PASS",flush=True)


if __name__=="__main__":
    need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
         and os.environ.get("CCPC_OPERATIONAL_MIGRATION_REVIEW")=="1","Hosted migration only")
    mode,filename=sys.argv[1:]
    path=Path(filename)
    need(mode in ("seed","migrate") and path.resolve().parent==Path(os.environ["RUNNER_TEMP"]).resolve()
         and Path.cwd()==Path(os.environ["BENCH_DIR"]).resolve()/"sites","Wrong mode or path")
    need(subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()
         ==(OLD if mode=="seed" else NEW),"Wrong application pin")
    connect()
    try:
        (seed if mode=="seed" else migrate)(path)
    finally:
        frappe.db.rollback()
        frappe.destroy()
