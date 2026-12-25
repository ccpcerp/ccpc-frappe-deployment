"""Hosted-only direct migration from last historically recorded DEVELOPMENT source.

Uses only the reconstructed synthetic seed. No real plant records or local overlays.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import frappe

OLD="8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"
NEW="cf03e734be2b307249a0a15bd85a088f3d7b9777"
SITE="ci-cross.localhost"
DB="ci_ccpc_cross_run_a"
PATCH="ccpcerp.patches.v1_0.create_department_accounting_dimension"
TABLES=("Company","Department","Equipment Registry","Item","Warehouse","Account",
        "Stock Entry","Stock Entry Detail","Stock Ledger Entry","GL Entry","Bin")
def connect():
    frappe.init(SITE,sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==DB
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler

def normalize(v):
    return json.loads(json.dumps(v,default=str,sort_keys=True))

def columns(dt):
    return [row[0] for row in frappe.db.sql("SHOW COLUMNS FROM "+chr(96)+"tab"+dt+chr(96))]

def capture(inventory):
    return normalize({dt:frappe.get_all(dt,fields=fields,order_by="name") for dt,fields in inventory.items()})

def patch_rows():
    return normalize(frappe.get_all("Patch Log",fields=["*"],order_by="name"))

def config_digest():
    return hashlib.sha256((Path(SITE)/"site_config.json").read_bytes()).hexdigest()

def seed(path):
    from frappe.installer import install_app
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    from frappe.utils import getdate,flt
    assert set(frappe.get_installed_apps())=={"frappe","erpnext"}
    assert not path.exists()
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    assert not frappe.db.exists("Patch Log",{"patch":PATCH})
    assert not frappe.db.exists("Accounting Dimension",{"document_type":"Department"})
    assert not frappe.db.table_exists("CCPC Material Return")
    for preset in get_preset_records("Philippines"):
        if preset.get("doctype") in ("Warehouse Type","Stock Entry Type") and not frappe.db.exists(preset["doctype"],preset["name"]):
            frappe.get_doc(preset).insert()
    company=frappe.get_doc(dict(doctype="Company",company_name="CI Historical Plant",abbr="CIH",
        default_currency="PHP",country="Philippines",create_chart_of_accounts_based_on="Standard Template",
        chart_of_accounts="Standard")).insert()
    department=frappe.get_doc(dict(doctype="Department",department_name="CI Historical Maintenance",
        company=company.name,is_group=0)).insert()
    equipment=frappe.get_doc(dict(doctype="Equipment Registry",equipment_number="CI-HIST-001",
        equipment_description="Synthetic historical pump",company=company.name,department=department.name,status="Active")).insert()
    today=getdate()
    year="CI-"+str(today.year)
    if not frappe.db.exists("Fiscal Year",year):
        frappe.get_doc(dict(doctype="Fiscal Year",year=year,year_start_date=str(today.year)+"-01-01",
            year_end_date=str(today.year)+"-12-31",companies=[dict(company=company.name)])).insert()
    for dt,name,fields in [("UOM","Nos",dict(uom_name="Nos",must_be_whole_number=1)),
                           ("Item Group","CI Historical Materials",dict(item_group_name="CI Historical Materials",is_group=0))]:
        if not frappe.db.exists(dt,name):
            frappe.get_doc(dict(doctype=dt,**fields)).insert()
    warehouse=frappe.db.get_value("Warehouse",{"company":company.name,"warehouse_name":"Stores","is_group":0},"name")
    assert warehouse
    item=frappe.get_doc(dict(doctype="Item",item_code="CI-HIST-BEARING",item_name="Synthetic bearing",
        item_group="CI Historical Materials",stock_uom="Nos",is_stock_item=1,valuation_method="Moving Average")).insert()
    receipt=frappe.get_doc(dict(doctype="Stock Entry",stock_entry_type="Material Receipt",purpose="Material Receipt",
        company=company.name,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=10,basic_rate=125,allow_zero_valuation_rate=0)])).insert()
    receipt.submit()
    frappe.db.commit()
    assert flt(frappe.db.get_value("Bin",{"item_code":item.name,"warehouse":warehouse},"stock_value"),2)==1250
    gl=frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":receipt.name,"is_cancelled":0},fields=["debit","credit"])
    assert gl and flt(sum(row.debit for row in gl),2)==flt(sum(row.credit for row in gl),2)==1250
    # Model a reviewed historical custom permission override without widening
    # any existing rights; new migration may add only manager import.
    meta=frappe.get_meta("Equipment Registry",cached=False)
    assert not meta.allow_import
    perms=frappe.get_all("Custom DocPerm",filters={"parent":"Equipment Registry"},fields=["*"])
    if not perms:
        from frappe.permissions import setup_custom_perms
        setup_custom_perms("Equipment Registry")
    manager=frappe.get_all("Custom DocPerm",filters={"parent":"Equipment Registry","role":"System Manager","permlevel":0,"if_owner":0},fields=["name","read","write","create","import"])
    assert len(manager)==1 and all(manager[0].get(k) for k in ("read","write","create")) and not manager[0].get("import")
    assert not frappe.db.count("Custom DocPerm",{"parent":"Equipment Registry","import":1})
    frappe.db.commit()
    inventory={dt:columns(dt) for dt in TABLES}
    data=dict(inventory=inventory,records=capture(inventory),patches=patch_rows(),
              manager=manager[0].name,config=config_digest())
    frappe.db.rollback()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as stream:
        json.dump(data,stream,sort_keys=True)
    print("CCPC_HISTORICAL_DEV_BASELINE_PASS: actual PHP1250 receipt, equipment, masters and pending Department patch",flush=True)

def migrate(path):
    from frappe.migrate import SiteMigration
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as repair
    state=json.loads(path.read_text())
    assert capture(state["inventory"])==state["records"]
    assert patch_rows()==state["patches"] and config_digest()==state["config"]
    assert not frappe.db.exists("Patch Log",{"patch":PATCH})
    frappe.db.rollback()
    for attempt in (1,2):
        SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
        connect()
        assert config_digest()==state["config"]
        after=capture(state["inventory"])
        for dt,rows in state["records"].items():
            assert after[dt]==rows,"Protected historical table changed: "+dt
        current=patch_rows()
        indexed={row["name"]:row for row in current}
        assert all(indexed.get(row["name"])==row for row in state["patches"])
        assert not any(row.get("skipped") for row in current if row["name"] not in {x["name"] for x in state["patches"]})
        logs=frappe.get_all("Patch Log",filters={"patch":PATCH},fields=["name","skipped"])
        assert len(logs)==1 and not logs[0].skipped
        targets=sorted(set(repair.get_doctypes_with_dimensions()))
        assert repair.REQUIRED.issubset(targets) and not repair._missing_fields(targets)
        assert repair._existing_dimension() and repair._budget_options().count("Department")==1
        assert "department" in repair.get_accounting_dimensions()
        assert frappe.get_meta("Equipment Registry",cached=False).allow_import
        assert frappe.get_all("Custom DocPerm",filters={"parent":"Equipment Registry","import":1},pluck="name")==[state["manager"]]
        assert frappe.db.table_exists("CCPC Material Return") and frappe.db.table_exists("CCPC Billing Correction Request")
        assert not any(v for k,v in frappe.conf.items() if k.startswith("ccpc_intercompany_") and "_review_" in k)
        if attempt==1:
            first=current
        else:
            assert current==first,"Repeat migration added patch rows"
        frappe.db.rollback()
        print("CCPC_HISTORICAL_DEV_MIGRATION_PASS:"+str(attempt)+": old business columns preserved, Department patch and Equipment import verified",flush=True)
    print("CCPC_HISTORICAL_DEV_DIRECT_PASS: exact old source to frozen candidate and repeat migration",flush=True)

if __name__=="__main__":
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
    assert os.environ.get("CCPC_HISTORICAL_DEV_REVIEW")=="1"
    mode,filename=sys.argv[1:]
    assert mode in ("seed","migrate")
    path=Path(filename)
    assert path.parent.resolve()==Path(os.environ["RUNNER_TEMP"]).resolve()
    assert subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()==(OLD if mode=="seed" else NEW)
    connect()
    try:
        assert not frappe.in_test
        {"seed":seed,"migrate":migrate}[mode](path)
    finally:
        frappe.db.rollback()
        frappe.destroy()
