"""Hosted-only migration from accepted application to billing candidate.

Capture existing populated records on accepted source, then run actual
native SiteMigration on candidate and compare every pre-existing column.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import frappe

OLD="bf7cad04de0d21703fa2d92108604a2a12b02672"
NEW="cf03e734be2b307249a0a15bd85a088f3d7b9777"
SITE="ci-upgrade.localhost"
DB="ci_ccpc_cross_run_upgrade"
PARENTS=(
    "Stock Entry","Stock Ledger Entry","GL Entry","Bin","Withdrawal Slip",
    "Equipment Registry","CCPC Expense Mapping Revision","CCPC Center Mapping Revision",
    "CCPC Mapping Decision Use","CCPC Material Return","CCPC Material Return Reversal",
    "Intercompany Material Billing Batch","Intercompany Material Billing Item",
    "Sales Invoice","Purchase Invoice","Payment Ledger Entry","Advance Payment Ledger Entry",
    "Payment Entry","Journal Entry","Unreconcile Payment","Repost Accounting Ledger",
    "Repost Payment Ledger","Company","Account","Cost Center","Customer","Supplier",
    "Item","UOM","Warehouse","Department","File","User Permission",
)

def connect(site=SITE,database=DB):
    frappe.init(site,sites_path=".")
    frappe.connect()
    frappe.set_user("Administrator")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==database and frappe.conf.db_name==database
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    assert set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"}

def normalize(x):
    return json.loads(json.dumps(x,default=str,sort_keys=True))

def table_inventory():
    pending=list(PARENTS)
    tables=set()
    while pending:
        dt=pending.pop()
        if dt in tables:
            continue
        assert frappe.db.table_exists(dt),dt
        tables.add(dt)
        for field in frappe.get_meta(dt).fields:
            if field.fieldtype in ("Table","Table MultiSelect") and field.options:
                pending.append(field.options)
    return sorted(tables)

def fields(dt):
    return [r[0] for r in frappe.db.sql("SHOW COLUMNS FROM "+chr(96)+"tab"+dt+chr(96))]

def records(inventory):
    result={}
    for dt,columns in inventory.items():
        assert set(columns)<=set(fields(dt)),"Missing pre-upgrade column: "+dt
        result[dt]=frappe.get_all(dt,fields=columns,order_by="name")
    return normalize(result)

def roles():
    return normalize(frappe.get_all("Has Role",filters={"parenttype":"User"},
        fields=["parent","role"],order_by="parent asc,role asc,name asc"))

def patches():
    return normalize(frappe.get_all("Patch Log",fields=["*"],order_by="name"))

def capture(path):
    assert not path.exists()
    assert frappe.db.count("CCPC Material Return")==1
    assert frappe.db.count("CCPC Material Return Reversal")==1
    assert frappe.db.count("Stock Ledger Entry")>0 and frappe.db.count("GL Entry")>0
    assert frappe.db.count("Intercompany Material Billing Batch")==0
    assert not frappe.db.table_exists("CCPC Billing Correction Request")
    inventory={dt:fields(dt) for dt in table_inventory()}
    before=records(inventory)
    payload=dict(inventory=inventory,records=before,roles=roles(),patches=patches(),
        config=hashlib.sha256((Path(SITE)/"site_config.json").read_bytes()).hexdigest())
    frappe.db.rollback()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as out:
        json.dump(payload,out,sort_keys=True)
    print("CCPC_RELEASE_BASELINE_PASS: "+str(len(inventory))+" datasets, "+
          str(sum(len(v) for v in before.values()))+" rows on accepted application",flush=True)

def migrate(path):
    from frappe.migrate import SiteMigration
    state=json.loads(path.read_text())
    assert records(state["inventory"])==state["records"]
    assert roles()==state["roles"]
    assert patches()==state["patches"]
    assert not frappe.db.table_exists("CCPC Billing Correction Request")
    frappe.db.rollback()
    SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)
    connect()
    assert hashlib.sha256((Path(SITE)/"site_config.json").read_bytes()).hexdigest()==state["config"]
    after=records(state["inventory"])
    for dt,rows in state["records"].items():
        assert after[dt]==rows,"Native upgrade altered pre-existing dataset: "+dt
    assert roles()==state["roles"],"Native upgrade changed user role assignments"
    current=patches()
    by_name={r["name"]:r for r in current}
    old_names={r["name"] for r in state["patches"]}
    assert all(by_name.get(r["name"])==r for r in state["patches"])
    assert not any(r.get("skipped") for r in current if r["name"] not in old_names)
    print("CCPC_RELEASE_MIGRATION_PRESERVATION_PASS: exact original columns, roles, patch history and config",flush=True)
    expected={
        "CCPC Material Return":("request_id","receipt"),
        "CCPC Material Return Reversal":("request_id","material_return","compensation"),
        "Intercompany Material Billing Batch":("review_scope_key",),
        "Intercompany Material Billing Item":("stock_entry_detail",),
        "CCPC Billing Correction Request":("request_id","billing_batch","sales_invoice","purchase_invoice","credit_note","debit_note"),
    }
    for dt,names in expected.items():
        assert frappe.db.table_exists(dt),dt
        indexes=frappe.db.sql("SHOW INDEX FROM "+chr(96)+"tab"+dt+chr(96),as_dict=True)
        for field in names:
            keys={r.Key_name for r in indexes if r.Column_name==field and int(r.Non_unique)==0
                  and int(r.Seq_in_index)==1 and r.Sub_part is None}
            assert any(sum(r.Key_name==key for r in indexes)==1 for key in keys),dt+":"+field
    assert frappe.db.count("CCPC Billing Correction Request")==0
    assert not frappe.get_meta("CCPC Billing Correction Request").permissions
    assert not frappe.db.count("Custom DocPerm",{"parent":"CCPC Billing Correction Request"})
    page=frappe.get_doc("Page","ccpc-intercompany-billing")
    assert {r.role for r in page.roles}=={"CCPC Billing Preparer","Finance Controller"}
    page.load_assets()
    assert "ccpcBillingColumns" in page.script
    assert not any(v for k,v in frappe.conf.items() if k.startswith("ccpc_intercompany_") and "_review_" in k)
    assert not frappe.conf.get("ccpc_intercompany_recharge_review_item")
    assert not frappe.conf.get("ccpc_intercompany_recharge_review_items_by_uom")
    frappe.db.rollback()
    assert records(state["inventory"])==state["records"]
    frappe.db.rollback()
    print("CCPC_RELEASE_MIGRATION_SCHEMA_PASS: 13 unique indexes, new private correction schema, native Page and disabled scopes",flush=True)

def rollback_smoke(path):
    """Read-only old-version check on a separately restored pre-upgrade site."""
    state=json.loads(path.read_text())
    assert records(state["inventory"])==state["records"]
    assert roles()==state["roles"] and patches()==state["patches"]
    assert not frappe.db.table_exists("CCPC Billing Correction Request")
    assert not frappe.db.exists("Page","ccpc-intercompany-billing")
    if os.environ.get("CCPC_SHARED_BENCH_RECOVERY_REVIEW")=="1":
        from frappe.utils.background_jobs import get_queue
        assert frappe.conf.redis_cache=="redis://127.0.0.1:13001"
        assert frappe.conf.redis_queue==frappe.conf.redis_socketio=="redis://127.0.0.1:11001"
        assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
        cache=frappe.cache
        assert cache.connection_pool.connection_kwargs.get("host")=="127.0.0.1"
        assert cache.connection_pool.connection_kwargs.get("port")==13001
        cache.set_value("ccpc_private_rollback_probe","restored")
        try:
            assert cache.get_value("ccpc_private_rollback_probe")=="restored"
        finally:
            cache.delete_value("ccpc_private_rollback_probe")
        for name in ("short","default","long"):
            queue=get_queue(name)
            assert queue.connection.connection_pool.connection_kwargs.get("port")==11001
            assert queue.count==0
        print("CCPC_RELEASE_SHARED_BENCH_NATIVE_PASS: restored common config, independent native cache and queues",flush=True)
    assert frappe.db.count("Intercompany Material Billing Batch")==0
    receipt=frappe.get_doc("CCPC Material Return","ci-upgrade-return-001")
    reversal=frappe.get_doc("CCPC Material Return Reversal","ci-upgrade-reversal-001")
    assert receipt.returned_cost_cents==reversal.reversed_cost_cents==12500
    assert reversal.material_return==receipt.name
    from ccpcerp.ccpc_erp.linked_return_api import get_return_context
    from ccpcerp.ccpc_erp.phase1_release_scope import Phase1ScopeError,require_billing_disabled
    slip=frappe.db.get_value("Stock Entry",receipt.original_issue,"withdrawal_slip")
    assert slip
    frappe.db.rollback()
    frappe.set_user("ci-upgrade-return@example.invalid")
    ctx=get_return_context(slip)
    assert (ctx["issued_qty"],ctx["returned_qty"],ctx["remaining_qty"],ctx["unit_cost_cents"])==(3,0,3,12500)
    assert len(ctx["records"])==1 and ctx["records"][0]["name"]==receipt.name
    assert ctx["records"][0]["reversed"] and not ctx["records"][0]["can_reverse"]
    frappe.db.rollback()
    try:
        require_billing_disabled()
    except Phase1ScopeError:
        pass
    else:
        raise AssertionError("Accepted release billing unexpectedly enabled")
    frappe.set_user("Administrator")
    frappe.db.rollback()
    assert records(state["inventory"])==state["records"]
    assert roles()==state["roles"] and patches()==state["patches"]
    frappe.db.rollback()
    print("CCPC_RELEASE_ROLLBACK_NATIVE_PASS: old release named return context, historical ledgers and disabled billing",flush=True)


if __name__=="__main__":
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
    mode,filename=sys.argv[1:]
    assert mode in ("capture","migrate","rollback")
    path=Path(filename)
    assert path.parent.resolve()==Path(os.environ["RUNNER_TEMP"]).resolve()
    assert subprocess.check_output(["git","-C",str(Path(os.environ["BENCH_DIR"])/"apps/ccpcerp"),"rev-parse","HEAD"],text=True).strip()==(NEW if mode=="migrate" else OLD)
    connect("ci-release-rollback.localhost","ci_ccpc_release_rollback") if mode=="rollback" else connect()
    try:
        {"capture":capture,"migrate":migrate,"rollback":rollback_smoke}[mode](path)
    finally:
        frappe.db.rollback()
        frappe.destroy()
