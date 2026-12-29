"""Production native equipment import probe, derived from accepted offline batch.
Library only: requires separate owner-approved caller with exclusive writer hold,
verified successor, exact private manifest and fresh recovery checkpoint.
No live invocation, invalid-row trial or duplicate insertion rehearsal here.
"""

PROBE=r"""
import hashlib
import json
import re
import socket
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
import frappe
from frappe.core.doctype.data_import.data_import import DataImport
from frappe.utils.scheduler import is_scheduler_inactive
from frappe.utils.background_jobs import get_queue
DT="Equipment Registry"
TABLE="tabEquipment Registry"
FIELDS=("equipment_number","equipment_description","company","department","section","status",
        "manufacturer","model","serial_number","criticality","motor_power","motor_fla","motor_rpm",
        "voltage","equipment_rpm","capacity","capacity_unit","physical_location")
NUMBERS={"motor_power","motor_fla","motor_rpm","equipment_rpm","capacity"}
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
def canon(k,v):
    return Decimal(str(v or 0)) if k in NUMBERS else "" if v is None else str(v)
def ident(v):
    return json.loads(json.dumps(v,default=str,sort_keys=True))
def refuse_commit(*a,**k):
    raise RuntimeError("Unexpected nested commit during equipment insert")
payload=json.load(sys.stdin)
mode=sys.argv[2]
need(isinstance(payload,dict) and set(payload)=={"rows","baseline"},"Wrong native import envelope")
rows=payload["rows"]
baseline=payload["baseline"]
need((baseline is None)==(mode=="check"),"Wrong baseline scope")
need(len(sys.argv)==4 and mode in ("check","apply","verify") and len(rows)==111
     and all(set(r)==set(FIELDS) for r in rows),"Wrong private payload")
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)==sys.argv[3]
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong site")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    db.rollback()
    db.sql("SET SESSION TRANSACTION READ ONLY")
    db.rollback()
    need(db.sql("SELECT @@session.tx_read_only")[0][0]==1,"Read only admission missing")
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name and is_scheduler_inactive()
         and not c.developer_mode and not frappe.in_test,"Wrong import execution mode")
    source=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json").read_bytes()
    need(hashlib.sha1(b"blob "+str(len(source)).encode()+b"\0"+source).hexdigest()=="b9ff26b8de5f665b97db552f58f0e72e2dee6ce8","Wrong candidate source")
    need(frappe.get_meta(DT,cached=False).allow_import and db.count("Department")==53 and db.count("Company")==4
         and db.count("Patch Log",{"patch":"ccpcerp.patches.v1_0.create_department_accounting_dimension","skipped":0})==1,"Accepted metadata changed")
    engines=db.sql("SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",(TABLE,))
    need(len(engines)==1 and engines[0][0]=="InnoDB","Nontransactional equipment table")
    follow_engine=db.sql("SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",("tabDocument Follow",))
    need(follow_engine==engines,"Nontransactional follow table")
    col=db.sql("SELECT CHARACTER_SET_NAME,COLLATION_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='equipment_number'",(TABLE,))
    need(len(col)==1 and all(re.fullmatch("[A-Za-z0-9_]+",v or "") for v in col[0]),"Invalid collation")
    charset,collation=col[0]
    expr="CONVERT(%s USING "+charset+") COLLATE "+collation
    tags=[r["equipment_number"] for r in rows]
    union=" UNION ALL ".join("SELECT "+expr+" AS tag" for _ in tags)
    need(db.sql("SELECT COUNT(*)-COUNT(DISTINCT tag) FROM ("+union+") AS manifest",tuple(tags))[0][0]==0,"Manifest duplicate tags")
    unique=db.sql("SELECT INDEX_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND NON_UNIQUE=0 GROUP BY INDEX_NAME HAVING COUNT(*)=1 AND MAX(COLUMN_NAME)='equipment_number'",(TABLE,))
    need(bool(unique),"Unique equipment number index missing")
    for row in rows:
        dep=db.get_value("Department",row["department"],["name","company","disabled","is_group"],as_dict=True)
        sec=db.get_value("CCPC Section",row["section"],["name","company","department","disabled"],as_dict=True) if row["section"] else None
        need(db.get_value("Company",row["company"],"name")==row["company"] and dep and dep.name==row["department"]
             and dep.company==row["company"] and not dep.disabled and not dep.is_group
             and (not row["section"] or sec and sec.name==row["section"] and sec.company==row["company"]
                  and sec.department==row["department"] and not sec.disabled),"Invalid private master link")
    users=[u for u in frappe.get_all("User",filters={"enabled":1,"user_type":"System User"},pluck="name") if u not in ("Administrator","Guest")]
    managers=[u for u in users if "System Manager" in frappe.get_roles(u)]
    need(len(users)==6 and len(managers)==1,"Wrong named user inventory")
    manager=managers[0]
    def queue_state():
        return {n:tuple(sorted(get_queue(n).job_ids)) for n in ("short","default","long")}
    def equipment():
        return db.sql("SELECT * FROM "+chr(96)+TABLE+chr(96)+" ORDER BY name",as_dict=True)
    def follows():
        return db.sql("SELECT * FROM "+chr(96)+"tabDocument Follow"+chr(96)+" ORDER BY name",as_dict=True)
    def schema_state():
        return ident([db.sql("SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION"),db.sql("SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART,INDEX_TYPE FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX")])
    def fingerprint(value):
        return hashlib.sha256(json.dumps(ident(value),sort_keys=True,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    def baseline_state():
        return {"equipment":sorted(fingerprint(r) for r in equipment()),
                "follows":sorted(fingerprint(r) for r in follows()),
                "schema":fingerprint(schema_state()),"queues":fingerprint(queue_state())}
    def verify_baseline():
        need(isinstance(baseline,dict) and set(baseline)=={"equipment","follows","schema","queues"},"Invalid original baseline")
        current=equipment()
        need(sorted(fingerprint(r) for r in current if r.name not in tags)==baseline["equipment"]
             and len(baseline["equipment"])==2,"Original equipment baseline differs")
        from collections import Counter
        old=Counter(baseline["follows"])
        now=Counter(fingerprint(r) for r in follows())
        need(not old-now,"Original follow baseline differs")
        extra=now-old
        records=[r for r in follows() if fingerprint(r) in extra]
        need(len(records)==sum(extra.values()) and
             all(r.ref_doctype==DT and r.ref_docname in tags and r.user==manager for r in records)
             and len({r.ref_docname for r in records})==len(records),"Unexpected additional follow records")
        need(fingerprint(schema_state())==baseline["schema"] and fingerprint(queue_state())==baseline["queues"],"Original schema or queue differs")
    def compare_records(records):
        found={r.name:r for r in records}
        need(len(found)==113 and set(tags)<=set(found),"Wrong final equipment inventory")
        count=0
        for row in rows:
            record=found[row["equipment_number"]]
            need(record.name==row["equipment_number"] and record.owner==manager and record.modified_by==manager,"Wrong equipment identity or audit user")
            for k in FIELDS:
                need(canon(k,record[k])==canon(k,row[k]),"Equipment field reconciliation failed: "+k)
                count+=1
        need(count==1998,"Incomplete field comparison")
        print("PASS: 111 records and 1998 exact business field values",flush=True)
    def admission():
        for row in rows:
            need(not db.sql("SELECT name FROM "+chr(96)+TABLE+chr(96)+" WHERE equipment_number=%s OR name=%s",(row["equipment_number"],row["equipment_number"])),"Manifest already exists or collides")
    frappe.set_user(manager)
    need(frappe.has_permission(DT,"import",throw=False) and frappe.has_permission(DT,"create",throw=False)
         and frappe.has_permission("Data Import","create",throw=False) and frappe.has_permission("Data Import","write",throw=False),"Manager permission denied")
    di=frappe.new_doc("Data Import")
    di.reference_doctype=DT
    di.import_type="Insert New Records"
    need(isinstance(di,DataImport),"Wrong native importer controller")
    di.validate_doctype()
    if mode=="check":
        need(db.count(DT)==2,"Expected two original equipment records")
        admission()
        print("PRIVATE BASELINE: "+json.dumps(baseline_state(),sort_keys=True),flush=True)
        print("PASS: check complete",flush=True)
    elif mode=="verify":
        db.rollback()
        db.sql("SET SESSION TRANSACTION READ ONLY")
        db.rollback()
        compare_records(equipment())
        verify_baseline()
        # A second invocation must reject the complete existing manifest,
        # not update or silently skip any previously imported record.
        try:
            admission()
        except RuntimeError as e:
            need(str(e)=="Manifest already exists or collides","Unexpected retry rejection")
        else:
            raise RuntimeError("Duplicate batch incorrectly admitted")
        print("PASS: Fresh duplicate batch admission refused",flush=True)
        print("PASS: verify complete",flush=True)
    else:
        db.rollback()
        db.sql("SET SESSION TRANSACTION READ WRITE")
        db.rollback()
        need(db.sql("SELECT @@session.tx_read_only")[0][0]==0 and db.sql("SELECT @@session.in_transaction")[0][0]==1,"Writable transaction missing")
        # Caller must establish exclusive maintenance and a verified current checkpoint.
        # Lock existing rows; native uniqueness also refuses colliding tags.
        db.sql("SELECT name FROM "+chr(96)+TABLE+chr(96)+" ORDER BY name FOR UPDATE")
        original=equipment()
        before_follows=follows()
        schema=schema_state()
        queues=queue_state()
        need(len(original)==2,"Expected two original equipment records")
        need(baseline_state()==baseline,"Original native baseline differs before apply")
        admission()
        def insert(row):
            doc=frappe.get_doc({"doctype":DT,**row})
            doc.insert()
            need(doc.name==row["equipment_number"],"Native autoname mismatch")
            return doc
        def validate_follows():
            current=follows()
            old={r.name:ident(r) for r in before_follows}
            now={r.name:ident(r) for r in current}
            need(all(now.get(k)==v for k,v in old.items()),"Existing document follows changed")
            extra=[r for r in current if r.name not in old]
            need(all(r.ref_doctype==DT and r.ref_docname in tags and r.user==manager for r in extra)
                 and len({r.ref_docname for r in extra})==len(extra),"Unexpected native follow records")
            return len(extra)
        # Fence nested framework commits without suppressing validation,
        # permissions, native controller hooks or unique-key errors.
        with patch.object(db,"commit",side_effect=refuse_commit):
            for row in rows:
                insert(row)
            records=equipment()
            compare_records(records)
            found={r.name:ident(r) for r in records}
            need(all(found.get(r.name)==ident(r) for r in original),"Existing equipment changed")
            count=validate_follows()
            need(schema_state()==schema and queue_state()==queues,"Unexpected schema or queue change")
            print("PASS: Exact existing equipment and native follow records preserved",flush=True)
        # No retry or trial on production. The caller MUST durably journal the
        # attempt before invoking apply, and reconcile any interrupted commit.
        db.commit()
        compare_records(equipment())
        verify_baseline()
        need(validate_follows()==count and queue_state()==queues and schema_state()==schema,"Unexpected postcommit state")
        print("PASS: One committed batch and 113 equipment records",flush=True)
        print("PASS: "+mode+" complete",flush=True)
except Exception as e:
    print("STOP: "+(str(e) if type(e) is RuntimeError else type(e).__name__),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""
