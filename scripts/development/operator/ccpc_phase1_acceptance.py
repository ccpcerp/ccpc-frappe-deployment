#!/usr/bin/env python3
"""Candidate accounting/permission metadata audit, before app startup.
Audit is read-only on both databases; acceptance marker requires explicit owner approval.
No business transactions, user changes, services or ingress operations.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess

MIGRATE_BLOB = "6b0441ce124b241b3f21fd816949427e9aa6b410"
COMPANIES = {"Cagayan Corn Products Corporation":"CCPC","Ricor Mills Corporation":"RMC",
             "GSL Realty Corporation":"GSL","Woodland Farms Corporation":"WFC"}
DELTAS = {"Account":20,"Department":4,"Supplier":4,"Customer":4}


def require(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def load():
    p=Path(__file__).resolve().with_name("ccpc_phase1_migrate.py")
    b=p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==MIGRATE_BLOB,"Migration helper mismatch")
    ns={"__name__":"verified_migration", "__file__": str(p)}
    exec(compile(b,str(p),"exec"),ns)
    return ns


PROBE=r"""
import frappe, json, sys
from ccpcerp.patches.v1_0 import create_intercompany_material_accounts as accounts
from ccpcerp.patches.v1_0 import create_intercompany_parties as parties
from ccpcerp.patches.v1_0 import add_intercompany_material_billing_indexes as indexes
from ccpcerp.ccpc_erp.finance_doctype_security import PROTECTED_FINANCE_DOCTYPES
expected=json.load(sys.stdin)
def require(ok,label):
    if not ok: raise RuntimeError(label)
frappe.init(site="ccpcerp.local",sites_path="/home/frappe/frappe-bench/sites")
try:
    c=frappe.conf
    require(c.db_host=="phase1-db" and c.db_port==3306 and c.maintenance_mode==c.pause_scheduler==1,"Wrong target/flags")
    require(c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379","Wrong Redis")
    frappe.connect()
    frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
    require(frappe.db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Wrong schema")
    require(accounts.COMPANIES==expected["companies"] and dict(parties.COMPANIES)==expected["companies"],"Company specification changed")
    require(len(frappe.get_all("Company",pluck="name"))==4,"Unexpected company inventory")
    for company,abbr in accounts.COMPANIES.items():
        require(frappe.db.get_value("Company",company,["abbr","cost_center"])==(abbr,"Main - "+abbr),"Company default")
        cc=frappe.db.get_value("Cost Center","Main - "+abbr,["company","is_group","disabled"],as_dict=True)
        require(cc and cc.company==company and not cc.is_group and not cc.disabled,"Company cost center")
        for spec in accounts._account_specs(abbr):
            name=spec["account_number"]+" - "+spec["account_name"]+" - "+abbr
            rows=frappe.get_all("Account",filters={"company":company,"account_number":spec["account_number"]},
                fields=["name","company","account_number","account_name","parent_account","root_type","account_type","is_group","disabled"])
            require(len(rows)==1,"Account uniqueness")
            accounts._validate_account(rows[0],company,name,spec)
            parent=frappe.db.get_value("Account",spec["parent_account"],["company","is_group","disabled"],as_dict=True)
            require(parent and parent.company==company and parent.is_group and not parent.disabled,"Account parent")
        other=set(accounts.COMPANIES)-{company}
        for dt,kind,code in (("Customer","customer","1312"),("Supplier","supplier","2121")):
            names=frappe.get_all(dt,filters={"represents_company":company},pluck="name")
            require(len(names)==1,"Internal party uniqueness")
            doc=frappe.get_doc(dt,names[0])
            require(doc.get(kind+"_name")==company and doc.get("is_internal_"+kind)==1 and not doc.disabled
                and doc.get(kind+"_group")=="Intercompany" and doc.get(kind+"_type")=="Company","Internal party definition")
            allowed=[row.company for row in doc.companies]
            require(len(allowed)==3 and set(allowed)==other,"Allowed-company scope")
            mapping={row.company:row.account for row in doc.accounts}
            require(len(doc.accounts)==len(mapping)==3 and set(mapping)==other,"Party account scope")
            for target in other:
                require(mapping[target]==parties._account_name(code,target),"Party account routing")
    require(len(PROTECTED_FINANCE_DOCTYPES)==9,"Protected Finance scope changed")
    for dt in PROTECTED_FINANCE_DOCTYPES:
        require(frappe.db.exists("DocType",dt),"Missing Finance DocType")
        require(not frappe.db.count("DocPerm",{"parent":dt}) and not frappe.db.count("Custom DocPerm",{"parent":dt}),"Direct Finance permission present")
    for spec in indexes.INDEX_SPECS:
        definition=indexes._get_indexes("tab"+spec["doctype"]).get(spec["index_name"])
        require(definition and indexes._is_expected_definition(spec,definition),"Billing index definition")
    field=frappe.db.get_value("Custom Field",{"dt":"Stock Entry Detail","fieldname":"ccpc_center_assignment_source"},
        ["fieldtype","options","read_only","hidden","no_copy"],as_dict=True)
    require(field and field.fieldtype=="Select" and set(field.options.splitlines())- {""}=={"Company Default","Signed Department Revision"}
        and field.read_only and field.hidden and field.no_copy,"Provenance field metadata")
    require("ccpc_center_assignment_source" in frappe.db.get_table_columns("Stock Entry Detail"),"Provenance physical column")
    frappe.db.rollback()
finally:
    frappe.destroy()
"""


def audit(accept):
    mg=load()
    cl=mg["load"]()
    c=cl["load"]("ccpc_phase1_capture_backup.py")
    c["check_quiet"]()
    run,work=cl["RUN"],cl["WORK"]
    marker=run/"migration-attempt"/"ACCOUNTING_PERMISSION_ACCEPTED"
    require((run/"migration-attempt"/"MIGRATION_PASS").is_file(),"Migration receipt missing")
    require(not marker.exists(),"Acceptance already recorded")
    cid=cl["candidate"](c)
    db,_=mg["archive_expectations"](cl)
    import re
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}",db),"Invalid schema identifier")
    q=cl["query"]
    require(q(cid,"SELECT @@event_scheduler; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")=="OFF\n"+db,"Wrong schema")
    require(c["baseline"](db)==(work/"baseline.csv").read_text().strip(),"Original baseline changed")
    use="USE "+chr(96)+db+chr(96)+"; "
    baseline=[int(x) for x in (work/"baseline.csv").read_text().strip().split(",")]
    for t,delta in DELTAS.items():
        actual=int(q(cid,use+"SELECT COUNT(*) FROM "+chr(96)+"tab"+t+chr(96)+";"))
        require(actual==baseline[c["TABLES"].index(t)]+delta,"Unexpected migration delta: "+t)
    print("PASS: Intended account/department/party count deltas",flush=True)
    log=run/"migration-attempt"/"accounting-permission-audit.log"
    with log.open("ab") as err:
        p=subprocess.run((*cl["D"],"run","--rm","-i","--pull=never","--network",cl["NET"],"--user","1000:1000",
                          "--workdir",cl["BENCH"]+"/sites",
                          "--mount",f"type=volume,src={cl['PREFIX']}_sites,dst={cl['BENCH']}/sites,volume-nocopy",
                          "--mount",f"type=volume,src={cl['PREFIX']}_logs,dst={cl['BENCH']}/logs,volume-nocopy",
                          "--entrypoint",cl["BENCH"]+"/env/bin/python",cl["IMAGE"],"-c",PROBE),
                         input=json.dumps({"companies":COMPANIES}).encode(),stdout=err,stderr=err,timeout=180)
    require(p.returncode==0,"Accounting/permission probe failed; inspect private log")
    c["check_quiet"]()
    print("PASS: 4 company defaults, 20 accounts, 8 internal parties, 24 mappings, 24 allowed-company rows, 9 protected Finance DocTypes, 2 indexes and provenance field")
    if accept:
        with marker.open("x") as f:
            f.write("Owner accepted scoped accounting and direct-permission metadata audit; named-user UAT pending.\n")
            f.flush()
            os.fsync(f.fileno())
        print("PASS: Scoped accounting/permission acceptance recorded")
    else:
        print("HOLD: Owner review required before acceptance marker and startup")
    print("HOLD: No named-user authorization or operational transaction acceptance claimed")


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("self-test","audit","accept"))
    p.add_argument("--approval")
    a=p.parse_args()
    try:
        if a.mode=="self-test":
            mg=load()
            cl=mg["load"]()
            cl["load"]("ccpc_phase1_capture_backup.py")
            cl["load"]("ccpc_phase1_config.py")
            ast.parse(PROBE)
            require(len(COMPANIES)==4 and sum(DELTAS.values())==32,"Scope mismatch")
            print("PASS: Accounting probe syntax and pinned audit scope; no Docker/DB operations")
        else:
            if a.mode=="accept":
                require(a.approval=="ACCEPT-SCOPED-ACCOUNTING-PERMISSIONS","Separate owner acceptance required")
            audit(a.mode=="accept")
    except Exception as exc:
        if a.mode=="self-test":
            raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state")
        raise SystemExit(1)
