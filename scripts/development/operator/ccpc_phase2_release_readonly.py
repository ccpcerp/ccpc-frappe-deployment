"""Read-only Phase 2 existing DEVELOPMENT preflight; no checkout, DDL or import.

Read site metadata using an explicit MariaDB read-only transaction. Normal
framework cache reads may populate Redis. No raw records, credentials, user
names, private digests, or backup contents are printed.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

D = ("docker", "-H", "unix:///var/run/docker.sock")
APP = "frappe_docker_devcontainer-frappe-1"
DB = "frappe_docker_devcontainer-mariadb-1"
BENCH = "/workspace/development/frappe-bench"
PINS = {
    "frappe": "988e54f3c4c291e2077a83809663f123731abe76",
    "erpnext": "4048fb70e14d1843956fcdabb7c3cca75a1cbcdd",
    "ccpcerp": "c55ee4dea61b23baf65291b928ff35132aa6a5cb",
}
RECEIPT = ".ccpc-ccpc-equipment-negative-20261211-receipt"
# Exact previously reviewed December 2 release manifest overlay, not a general
# exemption for dirty ERPNext source. No index modifications or extra paths.
ERP_OVERLAY = {
    "banking/yarn.lock": "267d9f2306b991e414608760b78929512f4b98ac14be9880e28aac5eac958433",
    "erpnext/stock/doctype/item/item.json": "df22435e3bc652d5cfa8a981e58ef1d1451128c2f3034a07d022f3957e455b38",
    "erpnext/stock/doctype/item/item.py": "0a470e78a97cbee0d72700cb7348abc0f7edaffc98eb0aec49a1094e9b1dff5e",
}


def need(ok, label):
    if not ok:
        raise RuntimeError(label)


def cmd(*args, data=None):
    p = subprocess.run(D + args, input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120)
    need(p.returncode == 0, "Read-only Docker command failed: " + args[0])
    return p.stdout


def inspect(name):
    return json.loads(cmd("inspect", "--type", "container", name))[0]


def exec_app(cid, *args, data=None):
    return cmd("exec", "-i", "-w", BENCH + "/sites", cid, *args, data=data)


PROBE = r'''
import gzip
import hashlib
import json
from pathlib import Path
import socket
import sys
import tarfile
import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_doctypes_with_dimensions

SITE = "development.localhost"
BENCH = Path("/workspace/development/frappe-bench")
DT = "Equipment Registry"
PATCH = "ccpcerp.patches.v1_0.create_department_accounting_dimension"
IDENTITY = {"name":"Department", "label":"Department", "fieldname":"department",
            "document_type":"Department", "disabled":0}

def need(ok, label):
    if not ok:
        raise RuntimeError(label)

expected = json.loads(sys.argv[1])
frappe.init(site=SITE, sites_path=str(BENCH/"sites"))
try:
    need(frappe.local.site == SITE and frappe.conf.db_name, "Wrong site")
    host = frappe.conf.db_host or "localhost"
    port = int(frappe.conf.db_port or 3306)
    resolved = {x[4][0] for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    need(port == 3306 and resolved and resolved.issubset(set(expected["db_ips"])),
         "Configured database endpoint not enrolled DEVELOPMENT DB")
    frappe.connect()
    frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
    need(frappe.db.sql("SELECT DATABASE()")[0][0] == frappe.conf.db_name,
         "Connected database mismatch")
    need({"frappe","erpnext","ccpcerp"}.issubset(set(frappe.get_installed_apps())),
         "Required apps missing")
    print("PASS: exact DEVELOPMENT site and local DB endpoint; read-only transaction", flush=True)

    rows = frappe.get_all(DT, fields=["*"], order_by="name asc")
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    print("EQUIPMENT:", len(rows), "matches last negative-lab baseline:", digest == expected["equipment_digest"], flush=True)

    rights = ["name","role","permlevel","if_owner","read","create","write","import"]
    def permissions(kind):
        return frappe.get_all(kind, filters={"parent":DT}, fields=rights)
    def summarize(rows):
        managers = [r for r in rows if r.role == "System Manager" and
                    not r.permlevel and not r.if_owner]
        return {"rows":len(rows), "canonical_managers":len(managers),
                "manager_read_create_write_import":len(managers)==1 and
                all(bool(managers[0].get(x)) for x in ("read","create","write","import")),
                "other_import_grants":sum(bool(r.get("import")) for r in rows
                                         if not managers or r.name != managers[0].name)}
    standard = summarize(permissions("DocPerm"))
    custom = summarize(permissions("Custom DocPerm"))
    setters = frappe.get_all("Property Setter", filters={"doc_type":DT,"property":"allow_import"},
                            fields=["name"])
    print("IMPORT METADATA:", json.dumps({"allow_import":bool(frappe.get_meta(DT,cached=False).allow_import),
          "standard":standard,"custom":custom,"allow_import_property_setters":len(setters)},sort_keys=True), flush=True)

    candidates = [r for r in frappe.get_all("Accounting Dimension", fields=list(IDENTITY))
                  if any(r.get(k)==v for k,v in IDENTITY.items() if k!="disabled")]
    exact = len(candidates)==1 and all(candidates[0].get(k)==v for k,v in IDENTITY.items())
    defaults = len(frappe.get_doc("Accounting Dimension", candidates[0].name).get("dimension_defaults") or []) if exact else None
    targets = sorted(set(get_doctypes_with_dimensions()))
    missing, conflicts = [], []
    for dt in targets:
        meta = frappe.get_meta(dt,cached=False)
        fields = [f for f in meta.get("fields") if f.fieldname=="department"]
        physical = not meta.issingle and not meta.get("is_virtual")
        columns = frappe.db.sql("""SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH
             FROM information_schema.COLUMNS
             WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='department'""",
             ("tab"+dt,)) if physical else []
        if not fields:
            (conflicts if columns else missing).append(dt)
        elif (len(fields)!=1 or fields[0].fieldtype!="Link" or fields[0].options!="Department"
              or (physical and (len(columns)!=1 or columns[0][0]!="varchar" or (columns[0][1] or 0)<140))):
            conflicts.append(dt)
    budget = frappe.get_meta("Budget",cached=False).get_field("budget_against")
    count = (budget.options or "").splitlines().count("Department") if budget else None
    logs = frappe.get_all("Patch Log",filters={"patch":PATCH},fields=["skipped"])
    print("DEPARTMENT:", json.dumps({"identity_candidates":len(candidates),"exact_identity":exact,
          "dimension_defaults":defaults,"targets":len(targets),"required_targets_present":
          {"Stock Entry","Stock Entry Detail","GL Entry","Budget"}.issubset(targets),
          "missing":missing,"conflicts":conflicts,"budget_option_count":count,
          "patch_logs":len(logs),"skipped_patch_logs":sum(bool(x.skipped) for x in logs)},sort_keys=True), flush=True)
    frappe.db.rollback()

    # Existing local recovery set: inspect structure only, no restore or new backup.
    # The earlier backup predates deliberate metadata/Section/equipment writes.
    root = BENCH/".ccpc-equipment-recovery-dde6hmbr"
    sizes = [1607104,10240,20480,266]
    found = []
    if root.is_dir() and not root.is_symlink():
        for p in root.iterdir():
            if not p.is_symlink() and p.is_file() and p.name.startswith("20261211_130400"):
                found.append(p.stat().st_size)
    print("RECOVERY:", json.dumps({"prior_directory_present":root.is_dir() and not root.is_symlink(),
          "expected_four_artifact_sizes_match":sorted(found)==sorted(sizes),
          "current_backup_verified":False,"predates_authorized_writes":True},sort_keys=True), flush=True)
    print("HOLD: inspection only; no merge, migration, permission change or import", flush=True)
finally:
    frappe.db.rollback()
    frappe.destroy()
'''


def main():
    need(os.getuid()!=0 and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong DEVELOPMENT host/user")
    info=json.loads(cmd("info","--format","{{json .}}"))
    need(info["Name"]=="ccpcerpserver" and info["DockerRootDir"]=="/var/lib/docker","Wrong Docker daemon")
    app, db = inspect(APP), inspect(DB)
    need(app["Name"]=="/"+APP and db["Name"]=="/"+DB and
         app["State"]["Running"] and db["State"]["Running"],"Expected DEV containers not running")
    an, dn = app["NetworkSettings"]["Networks"], db["NetworkSettings"]["Networks"]
    shared = set(an) & set(dn)
    ips = sorted({dn[n][k] for n in shared for k in ("IPAddress","GlobalIPv6Address") if dn[n].get(k)})
    need(shared and ips and not app["HostConfig"]["Privileged"] and not db["HostConfig"]["Privileged"],
         "Unexpected DEVELOPMENT network/container identity")
    for name, sha in PINS.items():
        root=BENCH+"/apps/"+name
        got=exec_app(app["Id"],"git","-C",root,"rev-parse","HEAD").decode().strip()
        need(got==sha,"Unexpected source revision: "+name)
        status=exec_app(app["Id"],"git","--no-optional-locks","-C",root,"status","--porcelain=v1","--untracked-files=all")
        print("SOURCE:",name,"exact revision; changed/untracked entries:",len(status.splitlines()),flush=True)
        if name == "erpnext":
            expected = sorted((" M "+p).encode() for p in ERP_OVERLAY)
            need(sorted(status.splitlines())==expected,"Unexpected ERPNext overlay status; preserve all files")
            for p,want in ERP_OVERLAY.items():
                # Read only regular files, rejecting symlinks before hashing.
                got = exec_app(app["Id"],BENCH+"/env/bin/python","-I","-B","-c",
                    "import hashlib,os,stat,sys; p=sys.argv[1]; "
                    "assert stat.S_ISREG(os.lstat(p).st_mode); "
                    "print(hashlib.sha256(open(p,'rb').read()).hexdigest())",
                    root+"/"+p).decode().strip()
                need(got==want,"Historical ERPNext overlay digest mismatch: "+p)
            print("PASS: exact historical ERPNext overlay 3/3 hashes; no other source changes",flush=True)
        else:
            need(not status,"Preserve dirty source: "+name)
    receipt=Path.home()/RECEIPT
    path=receipt/"baseline.json"
    for p,mode in ((receipt,stat.S_ISDIR),(path,stat.S_ISREG)):
        st=p.lstat()
        need(mode(st.st_mode) and st.st_uid==os.getuid() and not st.st_mode&0o077,"Untrusted private baseline receipt")
    digest=json.loads(path.read_text())["equipment_digest"]
    need(re.fullmatch("[0-9a-f]{64}",digest),"Malformed baseline receipt")
    result=exec_app(app["Id"],BENCH+"/env/bin/python","-B","-",
                    json.dumps({"db_ips":ips,"equipment_digest":digest}),data=PROBE.encode())
    print(result.decode(),end="",flush=True)
    for original in (app,db):
        current=inspect(original["Id"])
        need(all(current[k]==original[k] for k in ("Id","Name","Image")) and
             all(current["State"][k]==original["State"][k] for k in ("Running","StartedAt","FinishedAt")) and
             sorted(json.dumps(x,sort_keys=True) for x in current["Mounts"])==
             sorted(json.dumps(x,sort_keys=True) for x in original["Mounts"]) and
             current["NetworkSettings"]["Networks"]==original["NetworkSettings"]["Networks"],
             "Existing container drift")
    print("PASS: existing DEV app/DB identities unchanged",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as e:
        print("STOP:",type(e).__name__ + (": "+str(e) if type(e) is RuntimeError else ""),file=sys.stderr)
        sys.exit(1)
