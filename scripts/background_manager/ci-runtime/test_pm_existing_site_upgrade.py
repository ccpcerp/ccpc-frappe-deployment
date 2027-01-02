"""Hosted-only migration from accepted billing base to PM candidate.

Synthetic populated site, exact old business columns, existing grants,
configuration and patch inventory. No production target or release switch.
"""
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import frappe

OLD = "502e017371ac51e924649388861c3fc6cf15e94c"
NEW = "d8fb168d0cea5f48e7deb1eb0d947f14bc040487"
SITE = "ci-cross.localhost"
DB = "ci_ccpc_cross_run_a"
ACTOR = "ci-pm-existing-planner@example.invalid"
ROLE = "Lubrication Personnel"
PM_TABLES = ("CCPC PM Schedule", "CCPC PM Occurrence")
PROTECTED = ("Company", "Department", "Equipment Registry", "CCPC Section",
             "Item", "UOM", "Warehouse", "Account", "Job Order", "Stock Entry",
             "Stock Entry Detail", "Stock Ledger Entry", "GL Entry", "Bin",
             "Sales Invoice", "Purchase Invoice", "Payment Ledger Entry",
             "Withdrawal Slip", "Withdrawal Slip Item", "Intercompany Material Billing Batch",
             "Intercompany Material Billing Item", "CCPC Material Return",
             "CCPC Material Return Reversal", "CCPC Billing Correction Request",
             "User Permission", "Has Role", "Custom DocPerm", "Patch Log")


def need(ok, message):
    if not ok:
        raise AssertionError(message)


def connect():
    frappe.init(SITE, sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    need(frappe.conf.db_name == DB and frappe.conf.db_host == "127.0.0.1"
         and frappe.db.sql("SELECT DATABASE()")[0][0] == DB, "Wrong synthetic DB")
    need(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler, "Scheduler not held")
    need(not any(v for k,v in frappe.conf.items() if k.startswith(("ccpc_pm_", "ccpc_intercompany_"))),
         "Unexpected opt-in configuration")


def normalized(value):
    return json.loads(json.dumps(value, default=str, sort_keys=True))


def inventory():
    return {dt:[r[0] for r in frappe.db.sql("SHOW COLUMNS FROM `tab"+dt+"`")]
            for dt in PROTECTED}


def capture(columns):
    return normalized({dt:frappe.db.sql(
        "SELECT "+",".join("`"+field+"`" for field in fields)+" FROM `tab"+dt+"` ORDER BY name")
        for dt,fields in columns.items()})


def roles():
    return normalized(frappe.db.sql("SELECT * FROM `tabRole` WHERE name<>%s ORDER BY name", (ROLE,)))


def configuration():
    return hashlib.sha256((Path(SITE)/"site_config.json").read_bytes()).hexdigest()


# Only standard UI metadata children may be regenerated. User, Role Profile,
# custom metadata and all other parents remain exact, including audit fields.
METADATA_PARENT_TYPES = {"Page", "Report", "Workspace", "Workspace Sidebar", "Desktop Icon"}
GENERATED_FIELDS = {"name", "creation", "modified", "modified_by", "owner"}


def role_groups(rows, columns):
    groups = defaultdict(list)
    for row in rows:
        key = tuple(row[columns.index(k)] for k in ("parenttype", "parent", "parentfield"))
        groups[key].append(row)
    return groups


def role_compare(before, after, columns, *, control=False, allowed=()):
    """Compare all effective role fields and allow only proven metadata refreshes."""
    a,b = role_groups(before,columns),role_groups(after,columns)
    changed=[]
    failures=[]
    indexes=[i for i,k in enumerate(columns) if k not in GENERATED_FIELDS]
    for key in sorted(set(a)|set(b),key=str):
        old,new=a.get(key,[]),b.get(key,[])
        if old==new:
            continue
        stable = Counter(tuple(row[i] for i in indexes) for row in old)==Counter(tuple(row[i] for i in indexes) for row in new)
        # Log only synthetic fixture metadata identifiers and counts, not rows.
        print("CCPC_PM_ROLE_DIFF:",json.dumps(dict(parenttype=key[0],
              parent=key[1],parentfield=key[2],before=len(old),after=len(new),
              non_generated_fields_equal=stable,control=control)),flush=True)
        # Confirm the parent is standard, not a custom UI access definition.
        standard=False
        if key[0] in METADATA_PARENT_TYPES and key[2]=="roles":
            field = {"Page":"standard","Report":"is_standard","Workspace":"public",
                     "Workspace Sidebar":"standard","Desktop Icon":"standard"}[key[0]]
            # Only Page/Report explicitly declare source-standard via Yes/No;
            # for other parent kinds require an explicit standard flag.
            if key[0]!="Workspace" and frappe.db.has_column(key[0],field):
                standard=frappe.db.get_value(key[0],key[1],field) in ("Yes",1,True)
        if stable and standard and (control or key in allowed):
            changed.append(key)
        else:
            failures.append(key)
    need(not failures,"Unapproved existing role row difference: "+str(len(failures))+" parent group(s)")
    return changed


def seed(path):
    from frappe.installer import install_app
    from frappe.migrate import SiteMigration
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    from frappe.utils import getdate, flt
    need(set(frappe.get_installed_apps()) == {"frappe","erpnext"}, "Expected clean base")
    need(not path.exists(), "Unexpected state file")
    install_app("ccpcerp")
    frappe.db.commit()
    frappe.destroy()
    connect()
    for preset in get_preset_records("Philippines"):
        if preset.get("doctype") in ("Warehouse Type", "Stock Entry Type") and not frappe.db.exists(preset["doctype"],preset["name"]):
            frappe.get_doc(preset).insert()
    company = frappe.get_doc(dict(doctype="Company",company_name="CI PM Existing Plant",
        abbr="CIPX",default_currency="PHP",country="Philippines",
        create_chart_of_accounts_based_on="Standard Template",chart_of_accounts="Standard")).insert().name
    dept = frappe.get_doc(dict(doctype="Department",department_name="CI PM Existing Area",
        company=company,is_group=0)).insert().name
    eq = frappe.get_doc(dict(doctype="Equipment Registry",equipment_number="CI-PMX-001",
        equipment_description="Synthetic existing conveyor",company=company,department=dept,status="Active")).insert().name
    today = getdate()
    fiscal = "CI-PMX-"+str(today.year)
    if not frappe.db.exists("Fiscal Year",fiscal):
        frappe.get_doc(dict(doctype="Fiscal Year",year=fiscal,year_start_date=str(today.year)+"-01-01",
            year_end_date=str(today.year)+"-12-31",companies=[dict(company=company)])).insert()
    for dt,name,values in (("UOM","Nos",dict(uom_name="Nos",must_be_whole_number=1)),
                           ("Item Group","CI PM Existing Materials",dict(item_group_name="CI PM Existing Materials",is_group=0))):
        if not frappe.db.exists(dt,name):
            frappe.get_doc(dict(doctype=dt,**values)).insert()
    warehouse = frappe.db.get_value("Warehouse",{"company":company,"warehouse_name":"Stores","is_group":0},"name")
    need(warehouse,"Missing synthetic warehouse")
    item = frappe.get_doc(dict(doctype="Item",item_code="CI-PMX-BEARING",item_name="Synthetic bearing",
        item_group="CI PM Existing Materials",stock_uom="Nos",is_stock_item=1,valuation_method="Moving Average")).insert().name
    receipt = frappe.get_doc(dict(doctype="Stock Entry",stock_entry_type="Material Receipt",
        purpose="Material Receipt",company=company,items=[dict(item_code=item,t_warehouse=warehouse,
        qty=10,basic_rate=125,allow_zero_valuation_rate=0)])).insert()
    receipt.submit()
    frappe.get_doc(dict(doctype="User",email=ACTOR,first_name="Synthetic existing planner",
        enabled=1,user_type="System User",send_welcome_email=0,
        roles=[dict(role="Maintenance Supervisor")])).insert()
    for dt,value in (("Company",company),("Department",dept)):
        frappe.get_doc(dict(doctype="User Permission",user=ACTOR,allow=dt,
                           for_value=value,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    # Complete the old app's native migration and existing baseline hooks first.
    SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
    connect()
    need(not any(frappe.db.table_exists(dt) for dt in PM_TABLES)
         and not frappe.db.exists("Role",ROLE) and not frappe.db.exists("Page","ccpc-lubrication"),
         "PM already present before upgrade")
    gl = frappe.get_all("GL Entry",filters={"voucher_type":"Stock Entry","voucher_no":receipt.name,"is_cancelled":0},fields=["debit","credit"])
    need(gl and flt(sum(r.debit for r in gl),2)==flt(sum(r.credit for r in gl),2)==1250,
         "Synthetic receipt ledger not balanced")
    need(flt(frappe.db.get_value("Bin",{"item_code":item,"warehouse":warehouse},"stock_value"),2)==1250,
         "Synthetic stock valuation mismatch")
    columns=inventory()
    first_rows=capture(columns)
    first_roles=roles()
    first_config=configuration()
    frappe.db.rollback()
    # Same exact old version, with native sync/hooks unchanged. Do not infer
    # that a candidate-specific difference is routine just because it is metadata.
    SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
    connect()
    need(inventory()==columns,"Old-pin repeat changed protected columns")
    second_rows=capture(columns)
    allowed_refresh=role_compare(first_rows["Has Role"],second_rows["Has Role"],
                                 columns["Has Role"],control=True)
    for dt in columns:
        if dt!="Has Role":
            need(first_rows[dt]==second_rows[dt],"Old-pin repeat changed protected rows: "+dt)
    need(roles()==first_roles and configuration()==first_config,
         "Old-pin repeat changed Role or configuration")
    print("CCPC_PM_MIGRATION_OLD_REPEAT_PASS: exact user grants and source-standard role metadata refresh groups="+str(len(allowed_refresh)),flush=True)
    data=dict(columns=columns,rows=second_rows,roles=roles(),config=configuration(),
              allowed_refresh=allowed_refresh,equipment=eq,company=company,department=dept)
    frappe.db.rollback()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as stream:
        json.dump(data,stream,sort_keys=True)
    print("CCPC_PM_MIGRATION_BASELINE_PASS: populated accepted billing source and PHP1250 stock receipt",flush=True)


def migrate(path):
    from frappe.migrate import SiteMigration
    from ccpcerp.ccpc_erp import pm_service, pm_api
    data=json.loads(path.read_text())

    def preserved(after_upgrade=False):
        need(inventory()==data["columns"], "Existing protected table columns changed")
        after=capture(data["columns"])
        for dt,rows in data["rows"].items():
            if dt=="Has Role" and after_upgrade:
                # Has Role is shared by User and Page. Admit exactly the two
                # new standard Page children, preserving every historical row.
                columns=data["columns"][dt]
                def is_pm_page(row):
                    return (row[columns.index("parenttype")]=="Page"
                            and row[columns.index("parent")]=="ccpc-lubrication"
                            and row[columns.index("parentfield")]=="roles")
                need(not any(is_pm_page(row) for row in rows),
                     "Unexpected PM Page roles in pre-upgrade baseline")
                additions=[row for row in after[dt] if is_pm_page(row)]
                need(len(additions)==2 and {row[columns.index("role")] for row in additions}
                     =={"Maintenance Supervisor",ROLE},
                     "Unexpected new PM Page role definitions")
                role_compare(rows,[row for row in after[dt] if not is_pm_page(row)],columns,
                             allowed={tuple(k) for k in data["allowed_refresh"]})
                continue
            need(after[dt]==rows,"Protected existing rows changed: "+dt)
        need(roles()==data["roles"],"Existing Role records changed")
        need(configuration()==data["config"],"Site configuration changed")

    preserved()
    need(not any(frappe.db.table_exists(dt) for dt in PM_TABLES),"Unexpected PM schema before migration")
    frappe.db.rollback()
    for attempt in (1,2):
        SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
        connect()
        preserved(after_upgrade=True)
        need(all(frappe.db.table_exists(dt) and frappe.db.count(dt)==0 for dt in PM_TABLES),
             "Missing or unexpectedly populated PM schema")
        pm_service._indexes()
        need(all(not frappe.get_meta(dt,cached=False).permissions for dt in PM_TABLES),
             "Unexpected generic PM permissions")
        role=frappe.get_doc("Role",ROLE)
        need(role.desk_access==1 and not frappe.db.exists("Has Role",{"parenttype":"User","role":ROLE}),
             "Role was unexpectedly assigned")
        need(not frappe.db.exists("Custom DocPerm",{"role":ROLE}),"Unexpected role grant")
        page=frappe.get_doc("Page","ccpc-lubrication")
        need(page.title=="Lubrication Management" and {r.role for r in page.roles}==
             {"Maintenance Supervisor",ROLE},"Wrong Page title or roles")
        meta=frappe.get_meta("Equipment Registry",cached=False)
        for field in ("job_order_history_view","lubrication_history_view"):
            need(meta.get_field(field).fieldtype=="HTML" and not frappe.db.has_column("Equipment Registry",field),
                 "History field is not nonpersistent HTML")
        frappe.set_user(ACTOR)
        try:
            pm_api.get_worklist(company=data["company"],department=data["department"],
                                category="Greasing",through=pm_service._today().isoformat())
        except frappe.PermissionError as exc:
            need("Routine PM review is disabled" in str(exc),"Unexpected default-deny error")
        else:
            raise AssertionError("PM unexpectedly enabled by migration")
        frappe.set_user("Administrator")
        frappe.db.rollback()
        print("CCPC_PM_MIGRATION_REPEAT_PASS:"+str(attempt)+": existing records, columns, grants, patch log, empty PM tables and default deny",flush=True)
    print("CCPC_PM_MIGRATION_PASS",flush=True)


if __name__=="__main__":
    need(os.environ.get("GITHUB_ACTIONS")=="true"
         and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
         and os.environ.get("CCPC_PM_MIGRATION_REVIEW")=="1","Hosted migration review only")
    mode,filename=sys.argv[1:]
    need(mode in ("seed","migrate"),"Unexpected mode")
    path=Path(filename)
    need(path.resolve().parent==Path(os.environ["RUNNER_TEMP"]).resolve()
         and Path.cwd()==Path(os.environ["BENCH_DIR"]).resolve()/"sites","Unexpected paths")
    need(subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()
         == (OLD if mode=="seed" else NEW),"Wrong app pin")
    connect()
    try:
        (seed if mode=="seed" else migrate)(path)
    finally:
        frappe.db.rollback()
        frappe.destroy()
