"""One-shot existing DEVELOPMENT combined release acceptance.

Separate explicit owner approval and quiet DEV maintenance window required.
No full migrate, production endpoint, import, service restart or cleanup.
Host lock coordinates this operator procedure only; it is not a writer fence.
Retain all receipts, source and backup on STOP; never automatically retry.
"""
import argparse
import contextlib
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

BASE = "c55ee4dea61b23baf65291b928ff35132aa6a5cb"
CANDIDATE = "e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
PREFLIGHT_BLOB = "b585a79ae087d8aeb9daad1a732eced7f045e3df"
D = ("docker", "-H", "unix:///var/run/docker.sock")
APP = "frappe_docker_devcontainer-frappe-1"
DB = "frappe_docker_devcontainer-mariadb-1"
BENCH = "/workspace/development/frappe-bench"
SOURCE = BENCH + "/apps/ccpcerp"
CHANGES = {
    "ccpcerp/patches.txt":"61db5e7615d2369ce144a036f7ba5be2e078498a",
    "ccpcerp/patches/v1_0/create_department_accounting_dimension.py":"983ca3ea184ab781d201a3c84433883a89a70e9b",
    "ccpcerp/patches/v1_0/test_create_department_accounting_dimension.py":"d12fbaac81cf7c411c334ff30d03eff5d408589a",
    "tests/ci_department_dimension_disposable.py":"ef5ef2f8ddbc2e916b1c03efbd6c67ee366da232",
}
UNCHANGED = {
    "ccpcerp/setup.py":"98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b",
    "ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":"b9ff26b8de5f665b97db552f58f0e72e2dee6ce8",
}


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def blob(data):
    return hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()


PROBE = r'''
import contextlib
import gzip
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import shutil
import sys
import tarfile
import tempfile
import time
import frappe
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
    get_doctypes_with_dimensions, get_accounting_dimensions)

SITE = "development.localhost"
BENCH = Path("/workspace/development/frappe-bench")
DT = "Equipment Registry"
PATCH = "ccpcerp.patches.v1_0.create_department_accounting_dimension"
args = json.loads(sys.argv[1])

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()

def file_hash(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""):
            h.update(b)
    return h.hexdigest()

def rows(dt, filters=None):
    return frappe.get_all(dt, filters=filters or {}, fields=["*"], order_by="name asc")

def read_begin():
    frappe.db.rollback()
    frappe.db.sql("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")

def snapshot():
    equipment = rows(DT)
    need(len(equipment)==17 and digest(equipment)==args["equipment_digest"],
         "Equipment baseline drift")
    state = {"equipment":equipment, "standard":rows("DocPerm",{"parent":DT}),
             "custom":rows("Custom DocPerm",{"parent":DT}),
             "equipment_setters":rows("Property Setter",{"doc_type":DT}),
             "dimensions":rows("Accounting Dimension"),
             "defaults":rows("Accounting Dimension Detail"),
             "fields":rows("Custom Field",{"fieldname":"department"}),
             "budget_setters":rows("Property Setter",{"doc_type":"Budget"})}
    need(frappe.get_meta(DT,cached=False).allow_import,"Import metadata drift")
    need(not any(x.property=="allow_import" for x in state["equipment_setters"]),
         "Unexpected import Property Setter")
    for k,n in (("standard",3),("custom",12)):
        rr=state[k]
        mgr=[r for r in rr if r.role=="System Manager" and not r.permlevel and not r.if_owner]
        need(len(rr)==n and len(mgr)==1 and
             all(mgr[0].get(x) for x in ("read","create","write","import")) and
             not any(r.get("import") for r in rr if r.name!=mgr[0].name),
             "Import permission baseline drift")
    identity={"name":"Department","label":"Department","fieldname":"department",
              "document_type":"Department","disabled":0}
    candidates=[r for r in state["dimensions"] if
                any(r.get(k)==v for k,v in identity.items() if k!="disabled")]
    need(len(candidates)==1 and all(candidates[0].get(k)==v for k,v in identity.items()),
         "Department identity drift")
    need(not frappe.get_doc("Accounting Dimension","Department").get("dimension_defaults"),
         "Department defaults drift")
    targets=sorted(set(get_doctypes_with_dimensions()))
    need(len(targets)==53 and {"Stock Entry","Stock Entry Detail","GL Entry","Budget"}.issubset(targets),
         "Department target list drift")
    state["target_columns"]={}
    for dt in targets:
        meta=frappe.get_meta(dt,cached=False)
        fields=[f for f in meta.get("fields") if f.fieldname=="department"]
        physical=not meta.issingle and not meta.get("is_virtual")
        columns=frappe.db.sql("""SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE,
          COLUMN_DEFAULT, COLUMN_TYPE, COLLATION_NAME FROM information_schema.COLUMNS
          WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='department'""",
          ("tab"+dt,)) if physical else []
        need(len(fields)==1 and fields[0].fieldtype=="Link" and fields[0].options=="Department"
             and (not physical or (len(columns)==1 and columns[0][0]=="varchar" and
                                  (columns[0][1] or 0)>=140)),
             "Department target mismatch: "+dt)
        state["target_columns"][dt]=columns
    budget=frappe.get_meta("Budget",cached=False).get_field("budget_against")
    need(budget and (budget.options or "").splitlines().count("Department")==1 and
         "department" in get_accounting_dimensions(),"Budget/active dimension drift")
    state["budget_options"]=budget.options
    return digest(state), rows("Patch Log")

def checked_backup(root, manifest):
    need(root.parent==BENCH and root.name.startswith(".ccpc-phase2-recovery-") and
         not root.is_symlink() and root.is_dir() and root.stat().st_uid==os.getuid() and
         not root.stat().st_mode & 0o077,"Untrusted backup directory")
    need(time.time()-manifest["created"]>=0 and time.time()-manifest["created"]<=1800,
         "Recovery point expired")
    files=manifest["files"]
    need(set(files)=={"db.sql.gz","public.tar","private.tar","site_config.json"},
         "Incomplete backup manifest")
    for name,expected in files.items():
        p=root/name
        st=p.lstat()
        need(stat.S_ISREG(st.st_mode) and not st.st_mode&0o077 and st.st_uid==os.getuid()
             and st.st_size==expected["size"] and file_hash(p)==expected["sha256"],
             "Recovery artifact mismatch")

def backup():
    from frappe.utils.backups import BackupGenerator
    read_begin()
    before,logs=snapshot()
    need(not any(x.patch==PATCH for x in logs),"Prior Department patch attempt")
    need(not frappe.get_system_settings("encrypt_backup"),"Encrypted backup requires separate review")
    frappe.db.rollback()
    need(shutil.disk_usage(BENCH).free>=1024**3,"Insufficient local recovery capacity")
    root=Path(tempfile.mkdtemp(prefix=".ccpc-phase2-recovery-",dir=BENCH))
    b=BackupGenerator(frappe.conf.db_name,frappe.conf.db_user,frappe.conf.db_password,
        db_socket=frappe.conf.db_socket,db_host=frappe.conf.db_host,db_port=frappe.conf.db_port,
        db_type=frappe.conf.db_type,backup_path=str(root),
        backup_path_db=str(root/"db.sql.gz"),backup_path_files=str(root/"public.tar"),
        backup_path_private_files=str(root/"private.tar"),backup_path_conf=str(root/"site_config.json"),
        ignore_conf=True)
    b.get_backup(force=True,ignore_files=False)
    files={}
    for name in ("db.sql.gz","public.tar","private.tar","site_config.json"):
        p=root/name
        need(p.is_file() and not p.is_symlink() and p.stat().st_size>0,"Backup artifact missing")
        p.chmod(0o600)
        files[name]={"size":p.stat().st_size,"sha256":file_hash(p)}
        if name.endswith(".gz"):
            with gzip.open(p,"rb") as f:
                need(bool(f.read(1)),"Empty SQL dump")
                while f.read(1024*1024):
                    pass
        elif name.endswith(".tar"):
            with tarfile.open(p,"r:") as t:
                for m in t:
                    if m.isfile():
                        with t.extractfile(m) as f:
                            while f.read(1024*1024):
                                pass
        else:
            need(p.read_bytes()==(BENCH/"sites"/SITE/"site_config.json").read_bytes(),
                 "Site configuration copy mismatch")
            need(json.loads(p.read_text()).get("db_name")==frappe.conf.db_name,
                 "Backup configuration database mismatch")
    read_begin()
    after,after_logs=snapshot()
    need(before==after and logs==after_logs,"Tracked state changed during backup")
    frappe.db.rollback()
    manifest={"created":time.time(),"state":before,"patch_logs":digest(logs),"files":files}
    with (root/"receipt.json").open("x") as f:
        json.dump(manifest,f,sort_keys=True)
    checked_backup(root,manifest)
    print("BACKUP_READY:"+str(root),flush=True)

def accept():
    from frappe.modules import patch_handler
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as repair
    from ccpcerp.setup import ensure_equipment_import_permission
    root=Path(args["backup"])
    need(root.parent==BENCH and root.name.startswith(".ccpc-phase2-recovery-"),"Wrong backup path")
    p=root/"receipt.json"
    need(not root.is_symlink() and not p.is_symlink() and p.is_file()
         and p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077,
         "Untrusted backup receipt")
    manifest=json.loads(p.read_text())
    checked_backup(root,manifest)
    read_begin()
    before,logs=snapshot()
    need(before==manifest["state"] and digest(logs)==manifest["patch_logs"],
         "Tracked state drift since recovery capture")
    need(not any(x.patch==PATCH for x in logs),"Prior Department patch attempt")
    need(patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.post_model_sync).count(PATCH)==1
         and PATCH not in patch_handler.get_patches_from_app("ccpcerp",patch_handler.PatchType.pre_model_sync),
         "Native patch registration mismatch")
    need(repair._existing_dimension() is not None and not repair._missing_fields(
         sorted(set(repair.get_doctypes_with_dimensions()))) and repair._budget_options().count("Department")==1,
         "Repair would not be a no-op")
    # Exercise only the verified no-change branch under DB-enforced read-only.
    from unittest.mock import patch
    def reject_creation(*a, **kw):
        raise RuntimeError("Unexpected Department creation/DDL path; stop")
    with patch.object(repair,"_insert_without_deferred_job",reject_creation), \
         patch.object(repair,"make_dimension_in_accounting_doctypes",reject_creation):
        repair.execute()
        ensure_equipment_import_permission()
    trial,trial_logs=snapshot()
    need(trial==before and trial_logs==logs,"Read-only acceptance drift")
    frappe.db.rollback()
    print("PASS: combined exact source no-change repair and permission helper in read-only transaction",flush=True)
    # Recheck before the native handler's internal commit. Quiet maintenance is
    # an explicit operator prerequisite, not enforced by this cooperative lock.
    read_begin()
    latest,latest_logs=snapshot()
    need(latest==before and latest_logs==logs,"Pre-patch tracked state drift")
    frappe.db.rollback()
    # No creation/DDL is authorized for this already-repaired site. The native
    # handler still invokes the exact patch execute and records its authentic
    # success; only unexpected mutation branches are fenced off in memory.
    with patch.object(repair,"_insert_without_deferred_job",reject_creation), \
         patch.object(repair,"make_dimension_in_accounting_doctypes",reject_creation):
        need(patch_handler.run_single(patchmodule=PATCH),"Native Department patch failed")
    read_begin()
    final,final_logs=snapshot()
    completed=[x for x in final_logs if x.patch==PATCH]
    need(final==before and len(completed)==1 and not completed[0].skipped
         and patch_handler.executed(PATCH)==completed[0].name
         and [x for x in final_logs if x.patch!=PATCH]==logs,
         "Post-patch verification failed; preserve committed state")
    frappe.db.rollback()
    print("PASS: one authentic native Department Patch Log; tracked fields, permissions and equipment unchanged",flush=True)

os.umask(0o077)
frappe.init(site=SITE,sites_path=str(BENCH/"sites"))
try:
    need(frappe.local.site==SITE and frappe.conf.db_name and
         (frappe.conf.db_type or "mariadb")=="mariadb","Wrong site or DB type")
    host=frappe.conf.db_host or "localhost"
    port=int(frappe.conf.db_port or 3306)
    resolved={x[4][0] for x in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)}
    need(port==3306 and resolved and resolved.issubset(set(args["db_ips"])),"Wrong DB endpoint")
    frappe.connect()
    frappe.set_user("Administrator")
    need(frappe.db.sql("SELECT DATABASE()")[0][0]==frappe.conf.db_name,"Wrong connected DB")
    if args["mode"]=="backup":
        backup()
    elif args["mode"]=="accept":
        accept()
    else:
        raise RuntimeError("Wrong mode")
finally:
    frappe.db.rollback()
    frappe.destroy()
'''


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--preflight",type=Path,required=True)
    ap.add_argument("--approval",required=True)
    a=ap.parse_args()
    need(a.approval=="DEV-QUIET-WINDOW-BACKUP-COMBINED-NATIVE-PATCH-ONLY","Wrong scope")
    os.umask(0o077)
    need(blob(a.preflight.read_bytes())==PREFLIGHT_BLOB,"Wrong preflight source")
    compile(PROBE,"embedded-acceptance","exec")
    p=runpy.run_path(str(a.preflight))
    # Reuse the exact previously successful host/source/DB identity checks.
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        p["main"]()
    text=capture.getvalue()
    need("PASS: existing DEV app/DB identities unchanged" in text and
         "EQUIPMENT: 17 matches last negative-lab baseline: True" in text,"Preflight incomplete")
    dep=json.loads(next(x.removeprefix("DEPARTMENT: ") for x in text.splitlines() if x.startswith("DEPARTMENT: ")))
    need(dep=={"budget_option_count":1,"conflicts":[],"dimension_defaults":0,"exact_identity":True,
               "identity_candidates":1,"missing":[],"patch_logs":0,"required_targets_present":True,
               "skipped_patch_logs":0,"targets":53},"Department baseline drift")
    print(text,end="",flush=True)
    app,db=p["inspect"](APP),p["inspect"](DB)
    shared=set(app["NetworkSettings"]["Networks"]) & set(db["NetworkSettings"]["Networks"])
    ips=sorted({db["NetworkSettings"]["Networks"][n][k] for n in shared
                for k in ("IPAddress","GlobalIPv6Address")
                if db["NetworkSettings"]["Networks"][n].get(k)})
    need(ips,"No shared DEV database endpoint")
    receipt=Path.home()/".ccpc-phase2-combined-e7882b2-receipt"
    receipt.mkdir(mode=0o700)
    lock=(receipt/"operation.lock").open("x")
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    args={"db_ips":ips,"equipment_digest":json.loads(
        (Path.home()/p["RECEIPT"]/"baseline.json").read_text())["equipment_digest"]}
    def call(*cmd,data=None,timeout=120,log=None):
        r=subprocess.run(D+("exec","-i","-w",BENCH+"/sites",app["Id"])+cmd,
                         input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
        if log:
            (receipt/log).write_bytes(r.stdout+b"\n"+r.stderr)
        need(r.returncode==0,"Operation failed; preserve private receipt: "+(log or cmd[0]))
        return r.stdout
    def git(*cmd,**kw):
        return call("env","GIT_TERMINAL_PROMPT=0","git","--no-optional-locks","-C",SOURCE,*cmd,**kw)
    def clean_at(sha):
        need(git("rev-parse","HEAD").decode().strip()==sha and
             not git("status","--porcelain=v1","--untracked-files=all"),"CCPC checkout drift")
    clean_at(BASE)
    git("fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",CANDIDATE,timeout=180,log="fetch.log")
    need(git("rev-parse","FETCH_HEAD").decode().strip()==CANDIDATE,"Wrong fetched candidate")
    need(set(git("diff","--name-only",BASE,CANDIDATE).decode().splitlines())==set(CHANGES),
         "Unexpected candidate scope")
    for path,want in (CHANGES|UNCHANGED).items():
        need(blob(git("show",CANDIDATE+":"+path))==want,"Candidate blob mismatch")
    print("PASS: exact combined candidate fetched; four additional files only",flush=True)
    def probe(mode,**extra):
        return call(BENCH+"/env/bin/python","-B","-",json.dumps(args|{"mode":mode}|extra),
                    data=PROBE.encode(),timeout=900,log=mode+".log").decode()
    out=probe("backup")
    backup_log=(receipt/"backup.log").read_bytes().lower()
    need(b"file changed as we read it" not in backup_log,"Concurrent backup file change; stop before checkout")
    markers=[x.removeprefix("BACKUP_READY:") for x in out.splitlines() if x.startswith("BACKUP_READY:")]
    need(len(markers)==1,"Missing recovery receipt")
    backup=markers[0]
    (receipt/"backup-path.txt").write_text(backup+"\n")
    print("PASS: fresh four-artifact local recovery point, archive/readback hashes and tracked snapshot verified",flush=True)
    clean_at(BASE)
    # No force, reset, stash, or other repository changes.
    git("checkout","--detach",CANDIDATE,log="checkout.log")
    clean_at(CANDIDATE)
    for path,want in (CHANGES|UNCHANGED).items():
        need(blob(call("cat",SOURCE+"/"+path))==want,"Installed candidate blob mismatch")
    print("PASS: exact combined CCPC checkout installed",flush=True)
    out=probe("accept",backup=backup)
    for marker in ("PASS: combined exact source no-change repair and permission helper in read-only transaction",
                   "PASS: one authentic native Department Patch Log; tracked fields, permissions and equipment unchanged"):
        need(out.splitlines().count(marker)==1,"Missing native acceptance receipt")
        print(marker,flush=True)
    clean_at(CANDIDATE)
    for name,sha in p["PINS"].items():
        if name=="ccpcerp":
            continue
        root=BENCH+"/apps/"+name
        need(call("git","-C",root,"rev-parse","HEAD").decode().strip()==sha,"Upstream revision drift")
        status=call("git","--no-optional-locks","-C",root,"status","--porcelain=v1","--untracked-files=all")
        if name=="frappe":
            need(not status,"Frappe source drift")
        else:
            need(sorted(status.splitlines())==sorted((" M "+x).encode() for x in p["ERP_OVERLAY"]),
                 "ERPNext overlay status drift")
            for path,want in p["ERP_OVERLAY"].items():
                need(hashlib.sha256(call("cat",root+"/"+path)).hexdigest()==want,"ERPNext overlay digest drift")
    for original in (app,db):
        current=p["inspect"](original["Id"])
        need(all(current[k]==original[k] for k in ("Id","Name","Image")) and
             all(current["State"][k]==original["State"][k] for k in ("Running","StartedAt","FinishedAt")) and
             sorted(json.dumps(x,sort_keys=True) for x in current["Mounts"])==
             sorted(json.dumps(x,sort_keys=True) for x in original["Mounts"]) and
             current["NetworkSettings"]["Networks"]==original["NetworkSettings"]["Networks"],
             "DEV container identity drift")
    print("PASS: pinned upstream overlay and DEV app/DB identities preserved",flush=True)
    print("HOLD: combined existing-site acceptance complete; no broad migration or production action",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as e:
        print("STOP:",type(e).__name__+(": "+str(e) if type(e) is RuntimeError else ""),
              "; preserve state and receipts; no automatic rollback or retry",file=sys.stderr)
        sys.exit(1)
