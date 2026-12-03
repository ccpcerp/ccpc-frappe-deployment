#!/usr/bin/env python3
"""Candidate-only migration draft. Requires verified clone and separate approval.
No application services, ingress, workers or scheduler are started.
A failed attempt is preserved, never retried automatically.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

CLONE_BLOB = "77197b52c92e9daea4083742457c390a823b5c8c"
SPECS = {
    "tabCompany": "company_name abbr default_currency country parent_company is_group cost_center default_receivable_account default_payable_account default_expense_account default_income_account default_inventory_account stock_adjustment_account stock_received_but_not_billed enable_perpetual_inventory",
    "tabAccount": "account_name account_number company parent_account root_type report_type account_type account_currency is_group disabled freeze_account balance_must_be tax_rate",
    "tabDepartment": "department_name company parent_department is_group disabled",
    "tabWarehouse": "warehouse_name company parent_warehouse is_group disabled account warehouse_type",
    "tabSupplier": "supplier_name supplier_group supplier_type is_internal_supplier represents_company disabled tax_id default_currency default_bank_account payment_terms",
    "tabCost Center": "cost_center_name cost_center_number company parent_cost_center is_group disabled",
    "tabUser": "email enabled user_type first_name last_name",
}
PATCHES = """check_work_request_job_order_duplicates migrate_phase1_equipment_costing create_equipment_accounting_dimension grant_operational_requestor_roles grant_purchase_order_approver_role create_intercompany_material_accounts create_intercompany_parties add_intercompany_material_billing_indexes""".split()


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def load():
    p = Path(__file__).resolve().with_name("ccpc_phase1_clone.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == CLONE_BLOB, "Clone helper identity mismatch")
    ns = {"__name__": "verified_clone", "__file__": str(p)}
    exec(compile(b, str(p), "exec"), ns)
    return ns


def stable_select(table, fields):
    q = lambda x: chr(96) + x + chr(96)
    cols = ",".join(q(f) for f in fields.split())
    return "SELECT HEX(name),SHA2(JSON_ARRAY(" + cols + "),256) FROM " + q(table) + ";"


def parse_rows(raw):
    out = {}
    for line in raw.splitlines():
        name, sep, digest = line.partition("\t")
        require(sep and re.fullmatch(r"[0-9A-F]+", name) and re.fullmatch(r"[0-9a-f]{64}", digest)
                and name not in out, "Invalid master audit row")
        out[name] = digest
    return out


def compare(before, after):
    for table in before:
        require(all(after[table].get(n) == h for n, h in before[table].items()),
                "Missing or changed original master: " + table)


def archive_expectations(cl):
    work = cl["WORK"]
    with tarfile.open(work/"sites.tar", "r:") as tf:
        members = {str(PurePosixPath(m.name)):m for m in tf.getmembers()}
        cfg = json.load(tf.extractfile(members[cl["SITE"]+"/site_config.json"]))
        files = {}
        for name, m in members.items():
            parts = PurePosixPath(name).parts
            if len(parts)>3 and parts[:3] in ((cl["SITE"],"private","files"),(cl["SITE"],"public","files")) and m.isfile():
                h = hashlib.sha256()
                with tf.extractfile(m) as f:
                    for b in iter(lambda:f.read(1024*1024),b""):
                        h.update(b)
                files["/".join(parts[1:])] = h.hexdigest()
    return cfg["db_name"], {"key_sha256":hashlib.sha256(cfg["encryption_key"].encode()).hexdigest(),"files":files}


PROBE = r"""
import hashlib,json,os,socket,sys
from pathlib import Path
from urllib.parse import unquote
import frappe
from frappe.utils.password import decrypt
expected=json.load(sys.stdin)
assert not any(k.startswith(("FRAPPE_DB_","FRAPPE_REDIS_")) for k in os.environ)
frappe.init(site="ccpcerp.local", sites_path="/home/frappe/frappe-bench/sites")
try:
    c=frappe.conf
    assert c.db_host=="phase1-db" and c.db_port==3306 and c.db_type=="mariadb"
    assert c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
    assert c.maintenance_mode==c.pause_scheduler==1
    assert hashlib.sha256(c.encryption_key.encode()).hexdigest()==expected["key_sha256"]
    for ip,port in (("172.20.0.2",3306),("172.20.0.3",6379),("172.20.0.4",6379)):
        try:
            with socket.create_connection((ip,port),timeout=2): pass
        except OSError: pass
        else: raise RuntimeError("Original data endpoint reachable")
    frappe.connect()
    frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==c.db_name
    assert set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"}
    base=Path("/home/frappe/frappe-bench/sites/ccpcerp.local")
    actual={}
    for folder in ("public/files","private/files"):
        for p in (base/folder).rglob("*"):
            assert not p.is_symlink()
            if p.is_file():
                h=hashlib.sha256()
                with p.open("rb") as f:
                    for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
                actual[str(p.relative_to(base))]=h.hexdigest()
    assert actual==expected["files"]
    for (url,) in frappe.db.sql("SELECT file_url FROM tabFile WHERE is_folder=0"):
        if url and url.startswith("/private/files/"):
            assert unquote(url.lstrip("/")) in actual
        elif url and url.startswith("/files/"):
            assert "public/"+unquote(url.lstrip("/")) in actual
    credentials=frappe.db.sql("SELECT password FROM __Auth WHERE encrypted=1")
    assert len(credentials)==expected["encrypted_count"]
    for (cipher,) in credentials:
        assert decrypt(cipher)
    frappe.db.rollback()
finally:
    frappe.destroy()
"""


def run():
    cl=load()
    c=cl["load"]("ccpc_phase1_capture_backup.py")
    c["check_quiet"]()
    run,work=cl["RUN"],cl["WORK"]
    require((run/"clone-attempt"/"CLONE_PASS").is_file() and (work/"NAS_READBACK_PASS").is_file(),
            "Clone or NAS receipt missing")
    entries={}
    for line in (work/"SHA256SUMS").read_text().splitlines():
        h,n=line.split("  ",1)
        require(n in cl["FILES"] and n not in entries and re.fullmatch(r"[0-9a-f]{64}",h),"Invalid receipt")
        entries[n]=h
    require(set(entries)==cl["FILES"],"Incomplete receipt")
    for n,h in entries.items():
        require(c["digest"](work/n)==h,"Checkpoint checksum mismatch")
    cid=cl["candidate"](c)
    q=cl["query"]
    db,expected=archive_expectations(cl)
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}",db),"Invalid DB identifier")
    require(q(cid,"SELECT @@event_scheduler; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")=="OFF\n"+db,"Wrong candidate schema")
    require(q(cid,"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';")=="0","Candidate database has other sessions")
    require(c["baseline"](db)==(work/"baseline.csv").read_text().strip(),"Original baseline changed")
    expected["encrypted_count"]=int((work/"baseline.csv").read_text().strip().split(",")[16])
    use="USE "+chr(96)+db+chr(96)+"; "
    before={t:parse_rows(c["sql"](stable_select(t,f),db)) for t,f in SPECS.items()}
    cloned={t:parse_rows(q(cid,use+stable_select(t,f))) for t,f in SPECS.items()}
    require(before==cloned,"Clone master comparison failed")
    attempt=run/"migration-attempt"
    attempt.mkdir(mode=0o700)
    log=attempt/"migration.log"
    base=(*cl["D"],"run","--rm","-i","--pull=never","--network",cl["NET"],"--user","1000:1000",
          "--workdir",cl["BENCH"]+"/sites",
          "--mount",f"type=volume,src={cl['PREFIX']}_sites,dst={cl['BENCH']}/sites,volume-nocopy",
          "--mount",f"type=volume,src={cl['PREFIX']}_logs,dst={cl['BENCH']}/logs,volume-nocopy")
    def invoke(entry,args,data=None,timeout=1800):
        with log.open("ab") as err:
            p=subprocess.run((*base,"--entrypoint",entry,cl["IMAGE"],*args),
                             input=data,stdout=err,stderr=err,timeout=timeout)
        require(p.returncode==0,"Candidate operation failed; inspect private log")
    invoke(cl["BENCH"]+"/env/bin/python",("-c",PROBE),json.dumps(expected).encode(),120)
    print("PASS: Original master equality, candidate attachment bytes, key and credential recovery",flush=True)
    with (attempt/"MIGRATION_ATTEMPTED").open("x") as f:
        f.write(cl["IMAGE"]+"\n")
        f.flush()
        os.fsync(f.fileno())
    # Assets link is candidate-only. No normal app entrypoint or service startup.
    invoke("sh",("-ec","test ! -e assets && test ! -L assets; ln -s /home/frappe/frappe-bench/assets assets; cd /home/frappe/frappe-bench; exec bench --site ccpcerp.local migrate"))
    invoke(cl["BENCH"]+"/env/bin/python",("-c",PROBE),json.dumps(expected).encode(),120)
    after={t:parse_rows(q(cid,use+stable_select(t,f))) for t,f in SPECS.items()}
    compare(before,after)
    for i,t in enumerate(c["TABLES"]):
        if t in ("Account","Department","Supplier","Customer"):
            continue
        count=q(cid,use+"SELECT COUNT(*) FROM "+chr(96)+"tab"+t+chr(96)+";")
        require(count==(work/"baseline.csv").read_text().strip().split(",")[i],"Unexpected count change: "+t)
    for patch in PATCHES:
        require(q(cid,use+"SELECT COUNT(*) FROM "+chr(96)+"tabPatch Log"+chr(96)+" WHERE patch='ccpcerp.patches.v1_0."+patch+"' AND skipped=0;")=="1","Patch not verified: "+patch)
    c["check_quiet"]()
    require(c["baseline"](db)==(work/"baseline.csv").read_text().strip(),"Original baseline changed")
    (attempt/"MIGRATION_PASS").touch(exist_ok=False)
    print("PASS: Native migration, seven selected master groups, stable counts, eight patches and recovery checks")
    print("HOLD: Detailed accounting/permission reconciliation and service acceptance required; no ingress change")


def self_test():
    cl=load()
    cl["load"]("ccpc_phase1_capture_backup.py")
    cl["load"]("ccpc_phase1_config.py")
    import ast
    ast.parse(PROBE)
    rows=parse_rows("41\t"+"a"*64)
    compare({"t":rows},{"t":dict(rows, **{"42":"b"*64})})
    try:
        compare({"t":rows},{"t":{}})
    except RuntimeError:
        pass
    else:
        raise RuntimeError("Missing master accepted")
    print("PASS: Synthetic master parser/comparison and embedded probe syntax; no Docker/DB operations")


if __name__=="__main__":
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("self-test","migrate"))
    p.add_argument("--approval")
    a=p.parse_args()
    try:
        if a.mode=="self-test":
            self_test()
        else:
            require(a.approval=="MIGRATE-CANDIDATE-ONLY","Separate migration approval required")
            run()
    except Exception as exc:
        if a.mode=="self-test":
            raise
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state, no retry")
        raise SystemExit(1)
