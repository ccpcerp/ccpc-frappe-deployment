"""Read-only native application verification of the restored hosted database."""
import os
from pathlib import Path
import subprocess
import sys
import frappe

SITE="ci-recovery.localhost"
DB="ci_ccpc_recovery_verified"
PIN="cf03e734be2b307249a0a15bd85a088f3d7b9777"

if __name__=="__main__":
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
    assert subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()==PIN
    assert len(sys.argv)==1
    frappe.init(SITE,sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.db.sql("SELECT DATABASE()")[0][0]==DB
        assert frappe.conf.db_name==DB and frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
        assert set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"}
        assert not any(v for k,v in frappe.conf.items() if k.startswith("ccpc_intercompany_") and "_review_" in k)
        from ccpcerp.ccpc_erp import intercompany_billing_api as api
        batch=frappe.get_doc("Intercompany Material Billing Batch",frappe.db.get_value(
            "Intercompany Material Billing Batch",{"status":"Invoiced"},"name"))
        req=frappe.get_doc("CCPC Billing Correction Request","ci-multi-source-correction-001")
        assert batch.total_amount==575 and len(batch.items)==3
        assert req.status=="Posted" and req.amount_cents==57500 and req.billing_batch==batch.name
        assert len(batch.review_approval_digest)==64 and len(req.approval_digest)==64
        assert sorted(float(row.quantity) for row in batch.items)==[1,2,2.5]
        for dt,original,note in (("Sales Invoice",batch.sales_invoice,req.credit_note),
                                 ("Purchase Invoice",batch.purchase_invoice,req.debit_note)):
            assert frappe.db.get_value(dt,original,"outstanding_amount")==0
            assert frappe.db.get_value(dt,note,"docstatus")==1
            ordinary=frappe.get_all(dt,filters={"docstatus":1,"name":["not in",[original,note]]},
                fields=["outstanding_amount","grand_total"])
            assert len(ordinary)==2 and all(row.outstanding_amount==125 and row.grand_total==250 for row in ordinary)
        assert frappe.db.count("CCPC Material Return")==frappe.db.count("CCPC Material Return Reversal")==2
        assert frappe.db.count("Unreconcile Payment",{"docstatus":1})==4
        assert frappe.db.count("Repost Accounting Ledger",{"docstatus":1,"status":"Completed"})==2
        assert frappe.db.count("Repost Payment Ledger",{"docstatus":1,"repost_status":"Completed"})==4
        page=frappe.get_doc("Page","ccpc-intercompany-billing")
        assert {row.role for row in page.roles}=={"CCPC Billing Preparer","Finance Controller"}
        page.load_assets()
        assert "ccpcBillingColumns" in page.script
        frappe.db.rollback()
        frappe.set_user("ci-billing-checker@example.invalid")
        assert api.list_billing_pairs("checker")==[]
        try:
            api.get_billing_context(batch.issuing_company,batch.requesting_company,str(batch.billing_month),"checker")
        except frappe.PermissionError as exc:
            assert "interface review is disabled" in str(exc)
        else:
            raise AssertionError("Recovery unexpectedly enabled billing")
        frappe.db.rollback()
        frappe.conf[api.UI_KEY]=[[batch.issuing_company,batch.requesting_company]]
        ctx=api.get_billing_context(batch.issuing_company,batch.requesting_company,str(batch.billing_month),"checker")
        assert ctx["batch"]["total_cents"]==57500 and ctx["correction"]["status"]=="Posted"
        assert sorted(str(row["quantity"]) for row in ctx["lines"])==["1","2","2.5"]
        assert sum(row["amount_cents"] for row in ctx["lines"])==57500
        frappe.db.rollback()
        frappe.conf.pop(api.UI_KEY,None)
        print("CCPC_POPULATED_RECOVERY_NATIVE_PASS: restored financial evidence, named authority and disabled default scope",flush=True)
    finally:
        frappe.db.rollback()
        frappe.destroy()
