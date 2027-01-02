"""Native Frappe probes derived from actual offline PASS. Library only.
Caller must establish exact candidate, exclusive ingress hold and recoverable checkpoint.
Separate metadata and patch calls permit durable attempt records before either commit.
"""


# This source is shared by the prewrite native check and independent read-only
# observation. Only fingerprints, counts and a known patch status leave Frappe.
RECOVERY_HELPERS=r"""
def recovery_hash(rows):
    return hashlib.sha256(json.dumps(normalize(rows),sort_keys=True,
        ensure_ascii=False,separators=(",",":")).encode()).hexdigest()

def recovery_state(snapshot):
    metadata={t:recovery_hash(snapshot[t]) for t in ("DocType","DocPerm","Custom DocPerm")}
    logs=snapshot["Patch Log"]
    target=[r for r in logs if r["patch"]==PATCH]
    return {"metadata":metadata,
            "other_patch_log":recovery_hash([r for r in logs if r["patch"]!=PATCH]),
            "target_patch_count":len(target),
            "target_patch_unskipped":sum(r.get("skipped")==0 for r in target)}

def recovery_expected(snapshot,standard,custom):
    expected=normalize(snapshot)
    for t,name,key in (("DocType",DT,"allow_import"),("DocPerm",standard,"import"),
                       ("Custom DocPerm",custom,"import")):
        rows=[r for r in expected[t] if r["name"]==name]
        need(len(rows)==1 and rows[0].get(key)==0,"Unexpected recovery baseline flag")
        rows[0][key]=1
    return {"before":recovery_state(snapshot),"after_metadata":recovery_state(expected)}
"""

def compare_metadata_evidence(baseline, observed):
    """Pure comparison; the result does not authorize recovery or establish SQL parity."""
    import re
    def state_valid(s):
        return (type(s) is dict and set(s)=={"metadata","other_patch_log","target_patch_count","target_patch_unskipped"}
                and type(s["metadata"]) is dict and set(s["metadata"])=={"DocType","DocPerm","Custom DocPerm"}
                and all(type(v) is str and re.fullmatch("[0-9a-f]{64}",v)
                        for v in (*s["metadata"].values(),s["other_patch_log"]))
                and all(type(s[k]) is int and s[k]>=0 for k in ("target_patch_count","target_patch_unskipped"))
                and s["target_patch_unskipped"]<=s["target_patch_count"])
    if type(baseline) is not dict or set(baseline)!={"before","after_metadata"}:
        return "UNRECONCILED"
    before,after=baseline["before"],baseline["after_metadata"]
    if not all(state_valid(x) for x in (before,after,observed)):
        return "UNRECONCILED"
    if (before["target_patch_count"] or after["target_patch_count"]
        or before["other_patch_log"]!=after["other_patch_log"]
        or any(before["metadata"][k]==after["metadata"][k] for k in before["metadata"])):
        return "UNRECONCILED"
    if observed==before:
        return "ORIGINAL_METADATA"
    if observed==after:
        return "METADATA_COMMITTED_PATCH_ABSENT"
    patched=dict(after,target_patch_count=1,target_patch_unskipped=1)
    if observed==patched:
        return "METADATA_COMMITTED_PATCH_PRESENT"
    return "UNRECONCILED"

METADATA=r"""
import hashlib
import inspect
import json
import os
import socket
import sys
from pathlib import Path
from unittest.mock import patch
import frappe
from frappe.utils import logger
if os.environ.get("FRAPPE_STREAM_LOGGING")!="1" or logger.stream_logging!="1":
    raise RuntimeError("Native stream logging not enabled")

DT="Equipment Registry"
PATCH="ccpcerp.patches.v1_0.create_department_accounting_dimension"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
def blob(path):
    b=Path(path).read_bytes()
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
def fail(*a,**kw):
    raise RuntimeError("Unexpected Department repair mutation")
def normalize(x):
    return json.loads(json.dumps(x,default=str,sort_keys=True))
""" + RECOVERY_HELPERS + r"""

frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)==sys.argv[2]
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong production configuration")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Wrong site database")
    root=Path("../apps/ccpcerp")
    for name,h in {
        "ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":"b9ff26b8de5f665b97db552f58f0e72e2dee6ce8",
        "ccpcerp/setup.py":"98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b",
        "ccpcerp/patches.txt":"61db5e7615d2369ce144a036f7ba5be2e078498a",
        "ccpcerp/patches/v1_0/create_department_accounting_dimension.py":"983ca3ea184ab781d201a3c84433883a89a70e9b"
    }.items():
        need(blob(root/name)==h,"Candidate source mismatch")
    from ccpcerp.setup import ensure_equipment_import_permission
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as repair
    from frappe.modules import patch_handler
    from frappe.utils.background_jobs import get_queue
    def queues():
        return {n:tuple(sorted(get_queue(n).job_ids)) for n in ("short","default","long")}
    def dimension():
        targets=sorted(set(repair.get_doctypes_with_dimensions()))
        need(len(targets)==53 and repair._existing_dimension() is not None
             and repair._missing_fields(targets)==[] and "department" in repair.get_accounting_dimensions()
             and repair._budget_options().count("Department")==1,"Department metadata incomplete")
    def manager(rows):
        m=[r for r in rows if r.role=="System Manager" and r.permlevel==0 and not r.if_owner]
        need(len(m)==1 and all(m[0].get(k) for k in ("read","create","write"))
             and not any(r.get("import") for r in rows if r.name!=m[0].name),"Unexpected permission inventory")
        return m[0]
    def perms(dt):
        return frappe.get_all(dt,filters={"parent":DT},fields=["*"],order_by="name")
    def users():
        return [u for u in frappe.get_all("User",filters={"enabled":1,"user_type":"System User"},pluck="name") if u not in ("Administrator","Guest")]
    def access():
        frappe.local.role_permissions.clear()
        return {u:{k:bool(frappe.has_permission(DT,k,user=u,throw=False)) for k in ("read","create","write","import","delete","export")} for u in users()}
    tables=("Equipment Registry","Company","Department","CCPC Section","Account","Warehouse","Item","Stock Entry",
        "Stock Ledger Entry","GL Entry","Sales Invoice","Purchase Invoice","File","User","Has Role","User Permission",
        "Role","Custom Field","Property Setter","DocType","DocField","DocPerm","Custom DocPerm","Accounting Dimension",
        "Accounting Dimension Detail","Patch Log")
    def snapshot():
        result={}
        for t in tables:
            need(db.table_exists(t),"Protected table absent")
            result[t]=normalize(db.sql("SELECT * FROM "+chr(96)+"tab"+t+chr(96)+" ORDER BY name",as_dict=True))
        return result
    def schema():
        return normalize([db.sql("SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION"),db.sql("SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART,INDEX_TYPE FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX")])
    def transaction_mode(read_only):
        # Frappe rollback() starts another transaction using the CURRENT
        # default. Switch the default, then roll back again to start fresh.
        # No writes are allowed before either transition.
        need(not frappe.flags.read_only,"Unexpected framework read-only flag")
        db.rollback()
        db.sql("SET SESSION TRANSACTION "+("READ ONLY" if read_only else "READ WRITE"))
        db.rollback()
        need(db.sql("SELECT @@session.tx_read_only")[0][0]==int(read_only),"Transaction default mismatch")
        need(db.sql("SELECT @@session.in_transaction")[0][0]==1,"Fresh transaction missing")
    transaction_mode(True)
    need(not frappe.get_meta(DT,cached=False).allow_import and db.count("Property Setter",{"doc_type":DT,"property":"allow_import"})==0,"Unexpected initial equipment import metadata")
    std,custom=perms("DocPerm"),perms("Custom DocPerm")
    sm,cm=manager(std),manager(custom)
    need(len(custom)==11 and not sm.get("import") and not cm.get("import"),"Unexpected initial import permissions")
    need(db.count(DT)==2 and db.count("Company")==4 and db.count("Department")==53,"Production counts changed")
    dimension()
    need(patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.post_model_sync).count(PATCH)==1
         and PATCH not in patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.pre_model_sync)
         and not db.count("Patch Log",{"patch":PATCH}),"Unexpected Department patch history")
    initial=snapshot()
    columns=schema()
    queued=queues()
    # Check the exact callable signatures before any write. The public
    # permission wrapper forwards throw=False to native print_logs=False.
    inspect.signature(frappe.has_permission).bind(DT,"import",user="Administrator",throw=False)
    inspect.signature(db.set_value).bind("DocType",DT,"allow_import",1,update_modified=False)
    inspect.signature(frappe.clear_cache).bind(doctype=DT)
    inspect.signature(ensure_equipment_import_permission).bind()
    inspect.signature(patch_handler.run_single).bind(patchmodule=PATCH)
    inspect.signature(repair._existing_dimension).bind()
    inspect.signature(repair._missing_fields).bind([])
    inspect.signature(repair._budget_options).bind()
    rights=access()
    need(not any(v["import"] for v in rights.values()),"Unexpected effective initial import permission")
    manager_count=sum("System Manager" in frappe.get_roles(u) for u in rights)
    need(len(rights)==6 and manager_count==1,"Named-user inventory changed")
    print("PASS: Native public permission API baseline for %d named users including %d managers"%(len(rights),manager_count),flush=True)
    need(sys.argv[3] in ("check","apply"),"Wrong activation mode")
    if sys.argv[3]=="check":
        print("RECOVERY_METADATA_BASELINE: "+json.dumps(recovery_expected(initial,sm.name,cm.name),sort_keys=True),flush=True)
        print("PASS: Native metadata baseline read only",flush=True)
        sys.exit(0)
    transaction_mode(False)
    # Prove the active transaction is writable with a zero-row UPDATE on
    # the exact table, not by changing a business value or bypassing the DB.
    db.sql("UPDATE "+chr(96)+"tabDocType"+chr(96)+" SET allow_import=allow_import WHERE 1=0")
    need(snapshot()==initial and schema()==columns and queues()==queued,"Baseline changed during transaction transition")
    print("PASS: Fresh writable transaction and unchanged protected baseline",flush=True)
    print("PASS: Existing metadata, 53 Department targets and protected baseline",flush=True)
    # Avoid native reload's delete/reinsert of metadata. Only the source-defined
    # flag and standard permission bit, plus the reviewed custom helper.
    db.set_value("DocType",DT,"allow_import",1,update_modified=False)
    db.set_value("DocPerm",sm.name,"import",1,update_modified=False)
    frappe.clear_cache(doctype=DT)
    ensure_equipment_import_permission()
    frappe.clear_cache(doctype=DT)
    expected=normalize(initial)
    for t,name,key in (("DocType",DT,"allow_import"),("DocPerm",sm.name,"import"),("Custom DocPerm",cm.name,"import")):
        rows=[r for r in expected[t] if r["name"]==name]
        need(len(rows)==1,"Protected metadata identity mismatch")
        rows[0][key]=1
    need(snapshot()==expected and schema()==columns and queues()==queued,"Unexpected metadata change before commit")
    after=access()
    need(set(after)==set(rights),"User inventory changed")
    for u,v in after.items():
        need(v["import"]==("System Manager" in frappe.get_roles(u))
             and all(v[k]==rights[u][k] for k in v if k!="import"),"Unexpected effective user permission change")
    print("ATTEMPT: Three metadata flags commit",flush=True)
    db.commit()
    print("PASS: Three exact import flags and effective named user rights",flush=True)
    print("PASS: Scoped metadata commit accepted",flush=True)
except Exception as e:
    print("STOP: "+(str(e) if type(e) is RuntimeError else type(e).__name__),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""

PATCH=r"""
import hashlib
import inspect
import json
import os
import socket
import sys
from pathlib import Path
from unittest.mock import patch
import frappe
from frappe.utils import logger
if os.environ.get("FRAPPE_STREAM_LOGGING")!="1" or logger.stream_logging!="1":
    raise RuntimeError("Native stream logging not enabled")

DT="Equipment Registry"
PATCH="ccpcerp.patches.v1_0.create_department_accounting_dimension"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
def blob(path):
    b=Path(path).read_bytes()
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
def fail(*a,**kw):
    raise RuntimeError("Unexpected Department repair mutation")
def normalize(x):
    return json.loads(json.dumps(x,default=str,sort_keys=True))

frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)==sys.argv[2]
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong production configuration")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Wrong site database")
    root=Path("../apps/ccpcerp")
    for name,h in {
        "ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":"b9ff26b8de5f665b97db552f58f0e72e2dee6ce8",
        "ccpcerp/setup.py":"98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b",
        "ccpcerp/patches.txt":"61db5e7615d2369ce144a036f7ba5be2e078498a",
        "ccpcerp/patches/v1_0/create_department_accounting_dimension.py":"983ca3ea184ab781d201a3c84433883a89a70e9b"
    }.items():
        need(blob(root/name)==h,"Candidate source mismatch")
    from ccpcerp.setup import ensure_equipment_import_permission
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as repair
    from frappe.modules import patch_handler
    from frappe.utils.background_jobs import get_queue
    def queues():
        return {n:tuple(sorted(get_queue(n).job_ids)) for n in ("short","default","long")}
    def dimension():
        targets=sorted(set(repair.get_doctypes_with_dimensions()))
        need(len(targets)==53 and repair._existing_dimension() is not None
             and repair._missing_fields(targets)==[] and "department" in repair.get_accounting_dimensions()
             and repair._budget_options().count("Department")==1,"Department metadata incomplete")
    def manager(rows):
        m=[r for r in rows if r.role=="System Manager" and r.permlevel==0 and not r.if_owner]
        need(len(m)==1 and all(m[0].get(k) for k in ("read","create","write"))
             and not any(r.get("import") for r in rows if r.name!=m[0].name),"Unexpected permission inventory")
        return m[0]
    def perms(dt):
        return frappe.get_all(dt,filters={"parent":DT},fields=["*"],order_by="name")
    def users():
        return [u for u in frappe.get_all("User",filters={"enabled":1,"user_type":"System User"},pluck="name") if u not in ("Administrator","Guest")]
    def access():
        frappe.local.role_permissions.clear()
        return {u:{k:bool(frappe.has_permission(DT,k,user=u,throw=False)) for k in ("read","create","write","import","delete","export")} for u in users()}
    tables=("Equipment Registry","Company","Department","CCPC Section","Account","Warehouse","Item","Stock Entry",
        "Stock Ledger Entry","GL Entry","Sales Invoice","Purchase Invoice","File","User","Has Role","User Permission",
        "Role","Custom Field","Property Setter","DocType","DocField","DocPerm","Custom DocPerm","Accounting Dimension",
        "Accounting Dimension Detail","Patch Log")
    def snapshot():
        result={}
        for t in tables:
            need(db.table_exists(t),"Protected table absent")
            result[t]=normalize(db.sql("SELECT * FROM "+chr(96)+"tab"+t+chr(96)+" ORDER BY name",as_dict=True))
        return result
    def schema():
        return normalize([db.sql("SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION"),db.sql("SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART,INDEX_TYPE FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX")])
    def transaction_mode(read_only):
        # Frappe rollback() starts another transaction using the CURRENT
        # default. Switch the default, then roll back again to start fresh.
        # No writes are allowed before either transition.
        need(not frappe.flags.read_only,"Unexpected framework read-only flag")
        db.rollback()
        db.sql("SET SESSION TRANSACTION "+("READ ONLY" if read_only else "READ WRITE"))
        db.rollback()
        need(db.sql("SELECT @@session.tx_read_only")[0][0]==int(read_only),"Transaction default mismatch")
        need(db.sql("SELECT @@session.in_transaction")[0][0]==1,"Fresh transaction missing")
    transaction_mode(True)
    need(frappe.get_meta(DT,cached=False).allow_import and db.count("Property Setter",{"doc_type":DT,"property":"allow_import"})==0,"Unexpected updated metadata")
    std,custom=perms("DocPerm"),perms("Custom DocPerm")
    sm,cm=manager(std),manager(custom)
    need(len(custom)==11 and sm.get("import") and cm.get("import"),"Unexpected updated import permissions")
    need(db.count(DT)==2 and db.count("Company")==4 and db.count("Department")==53,"Production counts changed")
    dimension()
    need(patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.post_model_sync).count(PATCH)==1
         and PATCH not in patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.pre_model_sync)
         and not db.count("Patch Log",{"patch":PATCH}),"Unexpected Department patch history")
    expected=snapshot()
    columns=schema()
    queued=queues()
    after=access()
    need(len(after)==6 and sum("System Manager" in frappe.get_roles(u) for u in after)==1
         and all(v["import"]==("System Manager" in frappe.get_roles(u)) for u,v in after.items()),"Unexpected named permissions")
    transaction_mode(False)
    need(snapshot()==expected and schema()==columns and queues()==queued and access()==after,"Prepatch baseline changed")
    # The dimension was independently verified complete. Fence creation and
    # repair entry points; native handler must record actual no-op completion.
    print("ATTEMPT: Authentic native patch registration",flush=True)
    with patch.object(repair,"_insert_without_deferred_job",side_effect=fail),patch.object(repair,"make_dimension_in_accounting_doctypes",side_effect=fail):
        need(patch_handler.run_single(patchmodule=PATCH),"Native patch handler failed")
    dimension()
    final=snapshot()
    logs=[r for r in final["Patch Log"] if r["patch"]==PATCH]
    need(len(logs)==1 and logs[0]["skipped"]==0,"Authentic patch log missing")
    final["Patch Log"]=[r for r in final["Patch Log"] if r["patch"]!=PATCH]
    need(final==expected and schema()==columns and queues()==queued and access()==after,"Unexpected post-patch change")
    need(patch_handler.run_single(patchmodule=PATCH) and db.count("Patch Log",{"patch":PATCH})==1,"Repeated patch registration changed")
    print("PASS: Native Department patch recorded exactly once with no DDL",flush=True)
    print("PASS: Scoped authentic patch accepted",flush=True)
except Exception as e:
    print("STOP: "+(str(e) if type(e) is RuntimeError else type(e).__name__),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""

VERIFY=r"""
import hashlib
import socket
import sys
from pathlib import Path
import frappe
from frappe.core.doctype.data_import.data_import import DataImport
from frappe.utils.scheduler import is_scheduler_inactive
from frappe.utils.background_jobs import get_queue
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)==sys.argv[2]
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong production configuration")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    db.rollback()
    db.sql("SET SESSION TRANSACTION READ ONLY")
    db.rollback()
    need(db.sql("SELECT @@session.tx_read_only")[0][0]==1,"Read-only verification missing")
    need(set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"},"Installed apps mismatch")
    root=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json")
    data=root.read_bytes()
    need(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()=="b9ff26b8de5f665b97db552f58f0e72e2dee6ce8","Wrong runtime candidate")
    dt="Equipment Registry"
    need(frappe.get_meta(dt,cached=False).allow_import and db.count(dt)==2
         and db.count("Department")==53 and db.count("Company")==4
         and db.count("Patch Log",{"patch":"ccpcerp.patches.v1_0.create_department_accounting_dimension","skipped":0})==1,"Accepted metadata changed")
    users=[u for u in frappe.get_all("User",filters={"enabled":1,"user_type":"System User"},pluck="name") if u not in ("Administrator","Guest")]
    need(len(users)==6,"Named user inventory changed")
    managers=0
    for u in users:
        roles=frappe.get_roles(u)
        expected="System Manager" in roles
        managers+=expected
        frappe.set_user(u)
        frappe.local.role_permissions.clear()
        need(bool(frappe.has_permission(dt,"import",throw=False))==expected,"Runtime import permission mismatch")
        doc=frappe.new_doc("Data Import")
        doc.reference_doctype=dt
        doc.import_type="Insert New Records"
        need(isinstance(doc,DataImport),"Unexpected importer controller")
        try:
            doc.validate_doctype()
        except frappe.PermissionError:
            need(not expected,"Manager denied by native importer")
        else:
            need(expected,"Nonmanager allowed by native importer")
            need(frappe.has_permission("Data Import","create",throw=False)
                 and frappe.has_permission("Data Import","write",throw=False),"Manager lacks Data Import form rights")
        frappe.clear_messages()
    need(managers==1,"Unexpected manager count")
    frappe.set_user("Administrator")
    need(is_scheduler_inactive() and not frappe.conf.developer_mode,"Unexpected scheduler or developer mode")
    print("PASS: Native Data Import authorization 6 users 1 manager and 5 denials",flush=True)
    print("PASS: Scheduler inactive and billing activation absent",flush=True)
    print("PASS: Native candidate importer authorization smoke",flush=True)
except Exception as e:
    print("STOP: "+(str(e) if type(e) is RuntimeError else type(e).__name__),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""


OBSERVE=r"""
import hashlib
import json
import socket
import sys
from pathlib import Path
import frappe
DT="Equipment Registry"
PATCH="ccpcerp.patches.v1_0.create_department_accounting_dimension"
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
def normalize(x):
    return json.loads(json.dumps(x,default=str,sort_keys=True))
""" + RECOVERY_HELPERS + r"""
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)==sys.argv[2]
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong production configuration")
    source=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json").read_bytes()
    need(hashlib.sha1(b"blob "+str(len(source)).encode()+b"\0"+source).hexdigest()=="b9ff26b8de5f665b97db552f58f0e72e2dee6ce8","Wrong candidate source")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    db.rollback()
    db.sql("SET SESSION TRANSACTION READ ONLY")
    db.rollback()
    need(db.sql("SELECT @@session.tx_read_only")[0][0]==1 and db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Read-only admission missing")
    snapshot={t:normalize(db.sql("SELECT * FROM "+chr(96)+"tab"+t+chr(96)+" ORDER BY name",as_dict=True))
              for t in ("DocType","DocPerm","Custom DocPerm","Patch Log")}
    print("RECOVERY_METADATA_OBSERVED: "+json.dumps(recovery_state(snapshot),sort_keys=True),flush=True)
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""
