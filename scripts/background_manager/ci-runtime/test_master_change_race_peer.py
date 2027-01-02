"""Hosted-only checker peer for committed master-change races.

The parent owns the master update and releases it only after observing the
peer's actual locking query. No live configuration or credentials accepted.
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from contextlib import ExitStack
from unittest.mock import patch
import frappe
from test_existing_site_upgrade import connect, SITE, DB, billing_interface_call
from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
from ccpcerp.ccpc_erp import intercompany_correction_drafts as corrections
from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError

def main():
    assert os.environ.get("GITHUB_ACTIONS")=="true"
    assert os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
    assert os.environ.get("GITHUB_REPOSITORY")=="ccpcerp/ccpc-frappe-deployment"
    assert os.environ.get("GITHUB_REF")=="refs/heads/review/production-background-processing-2026-12-11"
    assert subprocess.check_output(["git","-C","../apps/ccpcerp","rev-parse","HEAD"],text=True).strip()=="cf03e734be2b307249a0a15bd85a088f3d7b9777"
    args=json.loads(sys.argv[1])
    action=args["action"]
    assert action in ("create_invoice_drafts","post_invoices","create_correction_drafts","post_correction")
    dt=args["doctype"]
    assert dt in ("Item","Account")
    assert args["checker"]=="ci-billing-checker@example.invalid"
    assert args["requesting"]=="CI Synthetic Beta"
    assert all(k.startswith("ccpc_intercompany_") and ("_review_pairs" in k or k=="ccpc_intercompany_recharge_review_items_by_uom") for k in args["config"])
    reason={"Item":"enabled non-stock","Account":"enabled PHP ledger"}[dt]
    connect()
    try:
        for key,value in args["config"].items():
            assert not frappe.conf.get(key)
            frappe.conf[key]=value
        frappe.set_user(args["checker"])
        kwargs={"name":args["name"]}
        if action=="create_correction_drafts":
            kwargs["posting_date"]=args["day"]
        clock=datetime.fromisoformat(args["clock"])
        with ExitStack() as stack:
            for module,field,value in ((drafts,"now_datetime",clock),(corrections,"nowdate",args["day"]),
                    (posting,"nowdate",args["day"]),(posting,"now_datetime",clock)):
                stack.enter_context(patch.object(module,field,return_value=value))
            # Before parent releases its lock a consistent read sees the old
            # master. The actual service must use a current locking read.
            assert not frappe.db.get_value(dt,args["record"],"disabled")
            print("CCPC_MASTER_RACE_READY:"+str(frappe.db.sql("SELECT CONNECTION_ID()")[0][0]),flush=True)
            def invoke():
                billing_interface_call(args["issuing"],args["requesting"],action,**kwargs)
            try:
                invoke()
            except frappe.QueryDeadlockError as exc:
                cause=exc.__cause__
                number=cause.args[0] if cause and cause.args and isinstance(cause.args[0],int) else 0
                assert number==1213 or (number==1020 and ("tab"+dt) in str(cause))
                frappe.db.rollback()
                print("CCPC_MASTER_RACE_CONFLICT:"+str(number),flush=True)
            except (frappe.ValidationError,frappe.PermissionError,ReturnPolicyError) as exc:
                assert reason.lower() in str(exc).lower()
                # A caught policy error must not leave partial writes.
                frappe.db.commit()
                print("CCPC_MASTER_RACE_POLICY_DENIED",flush=True)
            else:
                frappe.db.rollback()
                raise AssertionError("Concurrent invalid master accepted")
            frappe.db.rollback()
            assert frappe.db.get_value(dt,args["record"],"disabled")==1
            frappe.db.rollback()
            try:
                invoke()
            except (frappe.ValidationError,frappe.PermissionError,ReturnPolicyError) as exc:
                assert reason.lower() in str(exc).lower()
                frappe.db.commit()
            else:
                frappe.db.rollback()
                raise AssertionError("Fresh retry accepted committed invalid master")
            print("CCPC_MASTER_RACE_RETRY_DENIED",flush=True)
    finally:
        frappe.db.rollback()
        frappe.destroy()

if __name__=="__main__":
    main()
