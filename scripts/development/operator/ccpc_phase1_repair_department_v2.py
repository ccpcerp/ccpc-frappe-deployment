#!/usr/bin/env python3
"""One-time isolated candidate Department dimension repair; original held.
Exact CI-tested application patch is embedded as data, not installed in image.
Local candidate-only SQL recovery point before DDL; no automatic restoration.
"""
import argparse
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

PATCH_BLOB = "983ca3ea184ab781d201a3c84433883a89a70e9b"
PATCH = "\"\"\"Ensure the Department posting/report prerequisite via ERPNext's native API.\n\nRun only in a serialized migration or a separately authorized offline schema\nrepair. No business rows, defaults, permissions or existing fields are changed.\nDDL can commit implicitly: preserve partial state on failure; do not assume\ntransaction rollback reverses schema changes.\n\"\"\"\nfrom unittest.mock import patch\n\nimport frappe\nfrom frappe import _\nfrom erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (\n    AccountingDimension,\n    get_accounting_dimensions,\n    get_doctypes_with_dimensions,\n    make_dimension_in_accounting_doctypes,\n)\n\nIDENTITY = {\n    \"name\": \"Department\",\n    \"label\": \"Department\",\n    \"fieldname\": \"department\",\n    \"document_type\": \"Department\",\n    \"disabled\": 0,\n}\nREQUIRED = {\"Stock Entry\", \"Stock Entry Detail\", \"GL Entry\"}\n\n\ndef _fail(message):\n    frappe.throw(_(message), frappe.ValidationError)\n\n\ndef _existing_dimension():\n    candidates = [\n        row for row in frappe.get_all(\"Accounting Dimension\", fields=list(IDENTITY))\n        if any(row.get(k) == v for k, v in IDENTITY.items() if k != \"disabled\")\n    ]\n    if len(candidates) > 1:\n        _fail(\"Conflicting Department Accounting Dimensions; review required.\")\n    if not candidates:\n        return None\n    row = candidates[0]\n    if any(row.get(k) != v for k, v in IDENTITY.items()):\n        _fail(\"Existing Department Accounting Dimension has conflicting identity or status.\")\n    doc = frappe.get_doc(\"Accounting Dimension\", row.name)\n    if doc.get(\"dimension_defaults\"):\n        _fail(\"Existing Department dimension defaults require review; no settings changed.\")\n    return doc\n\n\ndef _columns(doctype):\n    return frappe.db.sql(\n        \"\"\"SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH\n           FROM information_schema.COLUMNS\n           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s\n             AND COLUMN_NAME = 'department'\"\"\",\n        (\"tab\" + doctype,),\n    )\n\n\ndef _missing_fields(targets):\n    missing = []\n    for dt in targets:\n        meta = frappe.get_meta(dt, cached=False)\n        fields = [f for f in meta.get(\"fields\") if f.fieldname == \"department\"]\n        if len(fields) > 1:\n            _fail(\"Duplicate department metadata on \" + dt)\n        field = fields[0] if fields else None\n        # Singles store values in tabSingles, not a separate physical table.\n        physical = not meta.issingle and not meta.get(\"is_virtual\")\n        columns = _columns(dt) if physical else []\n        if not field:\n            if columns:\n                _fail(\"Orphan department column on \" + dt)\n            missing.append(dt)\n            continue\n        if field.fieldtype != \"Link\" or field.options != \"Department\":\n            _fail(\"Conflicting department field on \" + dt)\n        if physical and (\n            len(columns) != 1 or columns[0][0] != \"varchar\"\n            or (columns[0][1] or 0) < 140\n        ):\n            _fail(\"Department physical column missing or incompatible on \" + dt)\n    return missing\n\n\ndef _budget_options():\n    field = frappe.get_meta(\"Budget\", cached=False).get_field(\"budget_against\")\n    if not field:\n        _fail(\"Budget accounting dimension selector missing.\")\n    return (field.options or \"\").splitlines()\n\n\ndef _insert_without_deferred_job():\n    doc = frappe.get_doc({\n        \"doctype\": \"Accounting Dimension\",\n        **{k: v for k, v in IDENTITY.items() if k != \"name\"},\n        \"dimension_defaults\": [],\n    })\n    # Keep validation, naming, insert and other framework hooks. Replace only\n    # this new document's standard on_update callback, which otherwise enqueues\n    # the dimension DDL after commit. Run the same native generator after insert.\n    if type(doc).on_update is not AccountingDimension.on_update:\n        _fail(\"Unexpected Accounting Dimension controller; review required.\")\n    calls = []\n\n    def defer_native_callback():\n        calls.append(True)\n\n    with patch.object(doc, \"on_update\", defer_native_callback):\n        doc.insert(ignore_permissions=True)\n    if len(calls) != 1 or doc.name != \"Department\":\n        _fail(\"Unexpected Accounting Dimension insert lifecycle; preserve state.\")\n    return doc\n\n\ndef execute():\n    targets = sorted(set(get_doctypes_with_dimensions()))\n    if not REQUIRED.issubset(targets) or \"Budget\" not in targets:\n        _fail(\"ERPNext accounting dimension target list is incomplete.\")\n    doc = _existing_dimension()\n    missing = _missing_fields(targets)\n    budget_count = _budget_options().count(\"Department\")\n    if budget_count != (0 if \"Budget\" in missing else 1):\n        _fail(\"Inconsistent Budget Department selector; review required.\")\n    if doc is None:\n        doc = _insert_without_deferred_job()\n    if missing:\n        make_dimension_in_accounting_doctypes(doc=doc, doclist=missing)\n    if _missing_fields(targets):\n        _fail(\"Department dimension fields remain incomplete.\")\n    if \"department\" not in get_accounting_dimensions():\n        _fail(\"Department dimension is not active.\")\n    if _budget_options().count(\"Department\") != 1:\n        _fail(\"Budget Department selector not configured exactly once.\")\n    if _existing_dimension() is None:\n        _fail(\"Department dimension identity missing after creation.\")\n"
PINS = {
    "ccpc_phase1_proxy.py": "ff9dbaaa526eb99e1510d034f0c5ead8eada23a1",
    "ccpc_phase1_start_apps.py": "7a1c616b81edfaa9876a3f9324369b8ef329032c",
    "ccpc_phase1_migrate.py": "6b0441ce124b241b3f21fd816949427e9aa6b410",
    "ccpc_phase1_clone.py": "77197b52c92e9daea4083742457c390a823b5c8c",
    "ccpc_phase1_capture_backup.py": "5d5cfe9f24a77776c8b57defbb398c3322c4384e",
    "ccpc_phase1_config.py": "e0682141c73e9222e4f93c4535642815a9105a59",
}
SOURCE_PINS = {
    "erpnext/erpnext/accounts/doctype/accounting_dimension/accounting_dimension.py": "97985dcc80c37aad2f4f525f68ccca6eb4ef47bd",
    "erpnext/erpnext/hooks.py": "e3d03caf6383de56d810b0f364c32742fab3004e",
    "frappe/frappe/model/document.py": "e4cc2fbadba02605d6a30bdb5f853e35e60a9e5a",
    "frappe/frappe/utils/background_jobs.py": "a5f5b206d64d71a79dfb4ce81d899fe219299196",
    "ccpcerp/ccpcerp/ccpc_erp/report/ccpc_department_material_consumption/ccpc_department_material_consumption.py": "a857786ef976fde4be611f1bf03c1c62c4951075",
    "ccpcerp/ccpcerp/ccpc_erp/withdrawal_issue_beneficiary.py": "61d73d0783ea7dd0d5e8525ec6facd6d7f1ff6b0",
}
RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
STAGE = Path("/var/lib/ccpc-phase1-private/final-stage-twCEFQ45")
ATTEMPT = RUN / "department-repair-attempt"

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()

def private(path, is_dir=False):
    s = path.lstat()
    require((stat.S_ISDIR if is_dir else stat.S_ISREG)(s.st_mode)
            and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == (0o700 if is_dir else 0o600),
            "Untrusted private stage or file")

def load():
    private(STAGE, True)
    require(Path(__file__).resolve().parent == STAGE, "Wrong stage")
    private(Path(__file__))
    for name, digest in PINS.items():
        p = STAGE / name
        private(p)
        require(blob(p.read_bytes()) == digest, "Pinned helper mismatch: " + name)
    p = STAGE / "ccpc_phase1_proxy.py"
    proxy = {"__name__": "verified_proxy", "__file__": str(p)}
    exec(compile(p.read_bytes(), str(p), "exec"), proxy)
    return proxy

PROBE = r"""
import hashlib,json,sys
from pathlib import Path
import frappe
from frappe.utils.background_jobs import get_queue

args=json.load(sys.stdin)
def check(ok,label):
    if not ok:
        raise RuntimeError(label)
def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

for name, digest in args["pins"].items():
    check(blob((Path("/home/frappe/frappe-bench/apps")/name).read_bytes())==digest,
          "Runtime source mismatch: "+name)
check(blob(args["patch"].encode())==args["patch_blob"],"Embedded patch mismatch")
ns={"__name__":"verified_department_patch"}
exec(compile(args["patch"],"<verified Department repair>","exec"),ns)
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    check(c.db_host=="phase1-db" and c.db_port==3306 and c.db_type=="mariadb"
          and c.db_name==args["db"] and c.redis_cache=="redis://phase1-cache:6379"
          and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
          and c.maintenance_mode==args["maintenance"] and c.pause_scheduler==c.disable_scheduler==1,
          "Unexpected effective candidate configuration")
    frappe.connect()
    frappe.set_user("Administrator")
    check(frappe.db.sql("SELECT DATABASE()")[0][0]==args["db"],"Wrong DB")
    check(set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"},"Unexpected installed apps")
    check(not frappe.in_test,"Unexpected test mode")
    if args["mode"]=="preflight":
        frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
    targets=sorted(set(ns["get_doctypes_with_dimensions"]()))
    check(len(targets)==53 and ns["REQUIRED"].issubset(targets),"Native dimension targets changed")
    check(ns["_existing_dimension"]() is None,"Department dimension no longer absent")
    check(ns["REQUIRED"].issubset(ns["_missing_fields"](targets)),"Required missing-field state changed")
    check(ns["_budget_options"]().count("Department")==0,"Budget state changed")
    if args["mode"]=="preflight":
        frappe.db.rollback()
        print("PASS: exact runtime sources and 53 native targets; absent Department verified")
    else:
        check(args["maintenance"]==1,"Maintenance must be enabled")
        queues=lambda:{q:tuple(sorted(get_queue(q).job_ids)) for q in ("short","default","long")}
        before=queues()
        ns["execute"]()
        frappe.db.commit()
        check(ns["_existing_dimension"]() is not None and ns["_missing_fields"](targets)==[],
              "Incomplete native field coverage")
        check(ns["_budget_options"]().count("Department")==1,"Budget option mismatch")
        check(queues()==before,"Unexpected deferred job")
        from ccpcerp.ccpc_erp.report.ccpc_department_material_consumption import ccpc_department_material_consumption as report
        params=dict(company="Cagayan Corn Products Corporation",
                    department="__no_matching_department__",from_date="2026-12-01",
                    to_date="2026-12-31",row_limit=1001)
        for filtered in (False,True):
            check(frappe.db.sql(report._source_sql(filtered),params,as_dict=True)==[],
                  "Unexpected material consumption rows")
        frappe.db.rollback()
        print("PASS: Department active, 53 native targets complete, Budget unique, queue unchanged, report SQL passes")
finally:
    frappe.destroy()
"""

def plan_probe(start, cap, ids, db, maintenance, mode):
    return ((*cap["D"], "exec", "-i", "--user", "1000:1000", "--workdir",
             start["BENCH"]+"/sites", ids["backend"], start["BENCH"]+"/env/bin/python", "-B", "-c", PROBE),
            json.dumps(dict(db=db, pins=SOURCE_PINS, patch=PATCH, patch_blob=PATCH_BLOB,
                            maintenance=maintenance, mode=mode)).encode())

def invoke(start, cap, ids, db, maintenance, mode, log=None):
    argv, data = plan_probe(start, cap, ids, db, maintenance, mode)
    if log is None:
        p = subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
        # Read-only preflight emits only a sanitized success or failure; no credentials.
        require(p.returncode==0 and b"PASS: exact runtime sources" in p.stdout,
                "Runtime fingerprint or absent-state preflight failed")
    else:
        with log.open("ab") as f:
            p = subprocess.run(argv, input=data, stdout=f, stderr=f, timeout=900)
        require(p.returncode==0, "Candidate patch/probe failed; private repair log retained")

def sql(cl, cid, db, query):
    return cl["query"](cid, "USE " + chr(96)+db+chr(96)+"; START TRANSACTION READ ONLY; "+query+"; ROLLBACK;")

def baseline(cl, cap, cid, db):
    tables = list(cap["TABLES"])+["Withdrawal Slip", "Withdrawal Slip Item",
        "Stock Entry Detail", "Purchase Invoice Item", "Sales Invoice Item",
        "CCPC Expense Mapping Scope","CCPC Expense Mapping Revision",
        "CCPC Center Mapping Scope","CCPC Center Mapping Revision",
        "CCPC Accounting Mapping Decision","CCPC Mapping Decision Use"]
    parts = ["(SELECT COUNT(*) FROM "+chr(96)+"tab"+t+chr(96)+")" for t in tables]
    counts=sql(cl,cid,db,"SELECT CONCAT_WS(',',"+",".join(parts)+")")
    companies=sql(cl,cid,db,"SELECT name, cost_center, enable_perpetual_inventory FROM tabCompany ORDER BY name")
    return dict(counts=counts,companies=companies)

def idle(cl,cid):
    require(cl["query"](cid,"SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; SELECT COUNT(*) FROM information_schema.INNODB_TRX; SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Daemon','Sleep');").splitlines()
            ==["OFF","0","0","0"], "Candidate writers or events not quiet")

def verify_db(start,cl,cap,cid):
    obj=cap["inspect"](cid)
    require(obj["Image"]==cl["DB_IMAGE"] and {m["Name"] for m in obj["Mounts"] if m["Type"]=="volume"}
            == {start["PREFIX"]+"_db-data"}, "Wrong candidate database image/volume")
    require(any(m["Type"]=="bind" and m["Destination"]=="/run/secrets/mariadb-root-password"
                and m["Source"]==str(RUN/"mariadb-root-password") and not m["RW"] for m in obj["Mounts"]),
            "Wrong candidate database secret mount")

def dump_argv(cap,cid,db):
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}",db),"Invalid schema")
    return (*cap["D"],"exec",cid,"sh","-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --hex-blob --routines --events --triggers "$1"',
            "sh",db)

def sha256_file(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):
            h.update(b)
    return h.hexdigest()

def checkpoint(cap,cid,db,proxy):
    p=ATTEMPT/"candidate-before-department.sql"
    with p.open("xb") as out, (ATTEMPT/"repair.log").open("ab") as err:
        result=subprocess.run(dump_argv(cap,cid,db),stdout=out,stderr=err,timeout=900)
        out.flush()
        os.fsync(out.fileno())
    require(result.returncode==0 and p.stat().st_size>0,"Candidate SQL checkpoint failed")
    with p.open("rb") as f:
        f.seek(max(0,p.stat().st_size-8192))
        require(b"-- Dump completed on" in f.read(),"Candidate dump completion marker missing")
    digest=sha256_file(p)
    proxy["save"](ATTEMPT/"SHA256SUMS",(digest+"  "+p.name+"\n").encode())
    require(sha256_file(p)==digest,"Candidate SQL checkpoint readback mismatch")
    print("PASS: local candidate-only pre-DDL SQL recovery point verified",flush=True)

def run():
    proxy=load()
    start,cl,cap=proxy["load"]()
    cap["check_quiet"]()
    fd=os.open(RUN/"maintenance.lock",os.O_RDWR|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not ATTEMPT.exists() and not proxy["ADMISSION"].exists()
                and not proxy["ATTEMPT"].exists(), "Existing repair/cutover attempt; HOLD")
        require((RUN/"local-uat-attempt"/"LOCAL_HTTP_PASS").is_file(),"Missing local UAT receipt")
        ids=proxy["candidate"](start,cl,cap,maintenance=0)
        proxy["proxy_state"](cap,proxy["OLD"],False)
        # This is a post-clone repair, not a new clone. Preserve the completed
        # clone receipt and validate the same original backup manifest.
        work = cl["WORK"]
        for directory in (RUN.parent, RUN, work, RUN/"clone-attempt"):
            private(directory, True)
        require((RUN/"clone-attempt"/"CLONE_PASS").is_file(),
                "Completed clone receipt missing")
        require((work/"LOCAL_CAPTURE_PASS").is_file()
                and (work/"NAS_READBACK_PASS").is_file(),
                "Missing local or independent NAS receipt")
        require((work/"NAS_READBACK_PASS").read_text().strip()
                == "ccpc-prod-phase1-20261203-1d8bed4df5d4e30f",
                "Unexpected NAS receipt")
        entries = {}
        for line in (work/"SHA256SUMS").read_text().splitlines():
            m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
            require(m and m[2] in cl["FILES"] and m[2] not in entries,
                    "Invalid checkpoint manifest")
            entries[m[2]] = m[1]
        require(set(entries) == cl["FILES"], "Incomplete checkpoint manifest")
        for name, digest in entries.items():
            backup = work/name
            require(stat.S_ISREG(backup.lstat().st_mode)
                    and cap["digest"](backup) == digest,
                    "Checkpoint checksum mismatch")
        print("PASS: completed clone and original local/NAS backup receipts verified", flush=True)
        db,_=start["load"]()["archive_expectations"](cl)
        require(re.fullmatch(r"[A-Za-z0-9_]{1,64}",db),"Invalid schema")
        cid=json.loads((RUN/"candidate-ids.json").read_text())["db"]
        verify_db(start,cl,cap,cid)
        require(cl["query"](cid,"SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")==db,"Candidate schema mismatch")
        invoke(start,cap,ids,db,0,"preflight")
        print("PASS: exact candidate source and missing dimension verified",flush=True)
        ATTEMPT.mkdir(mode=0o700)
        proxy["syncdir"](RUN)
        proxy["save"](ATTEMPT/"REPAIR_ATTEMPTED",(PATCH_BLOB+"\n").encode())
        cap["docker"]("exec","--user","1000:1000","--workdir",start["BENCH"],ids["backend"],
                      "bench","--site","ccpcerp.local","set-maintenance-mode","on")
        proxy["candidate"](start,cl,cap,maintenance=1)
        idle(cl,cid)
        invoke(start,cap,ids,db,1,"preflight")
        before=baseline(cl,cap,cid,db)
        proxy["save"](ATTEMPT/"baseline.json",json.dumps(before,sort_keys=True).encode())
        checkpoint(cap,cid,db,proxy)
        idle(cl,cid)
        require(baseline(cl,cap,cid,db)==before,"Candidate baseline changed before repair")
        invoke(start,cap,ids,db,1,"apply",ATTEMPT/"repair.log")
        require(baseline(cl,cap,cid,db)==before,"Selected business counts or company defaults changed")
        idle(cl,cid)
        proxy["candidate"](start,cl,cap,maintenance=1)
        proxy["proxy_state"](cap,proxy["OLD"],False)
        proxy["save"](ATTEMPT/"DEPARTMENT_REPAIR_PASS",(PATCH_BLOB+"\n").encode())
        print("PASS: Department active; 53 fields, Budget, queue and both report SQL variants")
        print("PASS: selected business counts/company defaults unchanged; original quiet")
        print("HOLD: candidate maintenance ON; resume restricted UAT separately; no public admission")
    finally:
        os.close(fd)

def self_test():
    require(blob(PATCH.encode())==PATCH_BLOB,"Embedded patch fingerprint mismatch")
    ast.parse(PATCH)
    ast.parse(PROBE)
    argv, data=plan_probe({"BENCH":"/bench"},{"D":("docker",)},{"backend":"candidate-id"},"synthetic_db",1,"apply")
    require(argv[:4]==("docker","exec","-i","--user") and "candidate-id" in argv
            and "/bench/sites" in argv and json.loads(data)["patch_blob"]==PATCH_BLOB,
            "Unexpected probe plan")
    require(dump_argv({"D":("docker",)},"candidate-db","synthetic_db")[-1]=="synthetic_db","Wrong dump plan")
    for bad in ("mysql; DROP", "../db", ""):
        try:
            dump_argv({"D":("docker",)},"candidate-db",bad)
        except RuntimeError:
            pass
        else:
            raise RuntimeError("Invalid database accepted")
    print("PASS: exact embedded patch, syntax, candidate command plans and invalid-schema rejection; no Docker/DB operations")

if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("self-test","repair"))
    p.add_argument("--approval")
    args=p.parse_args()
    if args.mode=="self-test":
        self_test()
    else:
        try:
            require(args.approval=="REPAIR-DEPARTMENT-CANDIDATE-ONLY-NO-BUSINESS-WRITES","Missing scoped approval")
            run()
        except Exception as exc:
            print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state, no blind retry")
            raise SystemExit(1)
