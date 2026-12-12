#!/usr/bin/env python3
"""One-shot continuation of the imported candidate after the observed missing logger path.
Never reimport, grant privileges, change original volumes or start services.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile

CLONE_BLOB = "77197b52c92e9daea4083742457c390a823b5c8c"
MISSING = "/home/frappe/frappe-bench/sites/ccpcerp.local/logs/database.log"

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def load():
    p = Path(__file__).resolve().with_name("ccpc_phase1_clone.py")
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode()+b).hexdigest()==CLONE_BLOB,
            "Clone helper identity mismatch")
    ns = {"__name__":"verified_clone", "__file__":str(p)}
    exec(compile(b,str(p),"exec"),ns)
    return ns

def private(p, directory=False):
    s=p.lstat()
    require((stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
            and s.st_uid==0 and stat.S_IMODE(s.st_mode)==(0o700 if directory else 0o600),
            "Unexpected private path metadata")

def baseline(cl,c,cid,name):
    parts=["(SELECT COUNT(*) FROM "+chr(96)+"tab"+t+chr(96)+")" for t in c["TABLES"]]
    parts += ["(SELECT COUNT(*) FROM "+chr(96)+"__Auth"+chr(96)+" WHERE encrypted=1)",
              "(SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE')",
              "(SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE())"]
    return cl["query"](cid,"USE "+chr(96)+name+chr(96)+"; START TRANSACTION READ ONLY; SELECT CONCAT_WS(',',"+",".join(parts)+"); ROLLBACK;")

def incident(log):
    return any("FileNotFoundError:" in l and (repr(MISSING) in l or '"'+MISSING+'"' in l)
               for l in log.splitlines())

# Execute as the application UID, with only the candidate site volume attached.
DIRECTORY = r"""
import os,stat
from pathlib import Path
p=Path("/target/ccpcerp.local")
s=p.lstat()
assert stat.S_ISDIR(s.st_mode) and s.st_uid==s.st_gid==1000
assert os.getuid()==os.getgid()==1000
assert os.access(p,os.W_OK|os.X_OK)
q=p/"logs"
assert not os.path.lexists(q), "Unexpected existing logs path"
q.mkdir(mode=0o700)
s=q.lstat()
assert stat.S_ISDIR(s.st_mode) and s.st_uid==s.st_gid==1000
assert stat.S_IMODE(s.st_mode)==0o700
"""

PROBE = r"""
import os,frappe
assert not any(k.startswith(("FRAPPE_DB_","FRAPPE_REDIS_")) for k in os.environ)
frappe.init(site="ccpcerp.local", sites_path="/home/frappe/frappe-bench/sites")
try:
    c=frappe.conf
    assert c.db_host=="phase1-db" and c.db_port==3306 and c.db_type=="mariadb"
    assert c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
    assert c.maintenance_mode==1 and c.pause_scheduler==1 and c.encryption_key
    frappe.connect()
    frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==c.db_name
    assert frappe.db.sql("SELECT COUNT(*) FROM tabCompany")[0][0]>0
    frappe.db.rollback()
finally:
    frappe.destroy()
"""

def commands(cl):
    d=cl["D"]; prefix=cl["PREFIX"]; bench=cl["BENCH"]; image=cl["IMAGE"]
    common=(*d,"run","--rm","--pull=never","--user","1000:1000")
    return (
        (*common,"--network","none","--mount",f"type=volume,src={prefix}_sites,dst=/target,volume-nocopy",
         "--entrypoint",bench+"/env/bin/python",image,"-I","-B","-c",DIRECTORY),
        (*common,"--network",cl["NET"],"--workdir",bench+"/sites",
         "--mount",f"type=volume,src={prefix}_sites,dst={bench}/sites,volume-nocopy",
         "--mount",f"type=volume,src={prefix}_logs,dst={bench}/logs,volume-nocopy",
         "--entrypoint",bench+"/env/bin/python",image,"-c",PROBE))

def run():
    cl=load()
    c=cl["load"]("ccpc_phase1_capture_backup.py")
    cl["load"]("ccpc_phase1_config.py")
    c["check_quiet"]()
    root,work=cl["RUN"],cl["WORK"]
    attempt=root/"clone-attempt"
    for p in (root.parent,root,work,attempt):
        private(p,True)
    for p in (root/"maintenance-held.pass",work/"LOCAL_CAPTURE_PASS",work/"NAS_READBACK_PASS",
              work/"SHA256SUMS",attempt/"IMPORT_ATTEMPTED",attempt/"clone.log",attempt/"candidate-sites.tar"):
        private(p)
    require(not os.path.lexists(attempt/"CLONE_PASS") and not os.path.lexists(attempt/"logs-repair-attempt"),
            "Previous completion or repair attempt exists")
    require(incident((attempt/"clone.log").read_text(errors="replace")),"Exact logger incident not found")
    require((work/"NAS_READBACK_PASS").read_text().strip()=="ccpc-prod-phase1-20261203-1d8bed4df5d4e30f","Wrong NAS receipt")
    entries={}
    for line in (work/"SHA256SUMS").read_text().splitlines():
        m=re.fullmatch(r"([0-9a-f]{64})  (.+)",line)
        require(m and m[2] in cl["FILES"] and m[2] not in entries,"Invalid checkpoint manifest")
        entries[m[2]]=m[1]
    require(set(entries)==cl["FILES"],"Incomplete manifest")
    native=(work/"native").lstat()
    require(stat.S_ISDIR(native.st_mode) and native.st_uid==1000 and stat.S_IMODE(native.st_mode)==0o700,"Unexpected native backup directory")
    for n,h in entries.items():
        if n.startswith("native/"):
            require(stat.S_ISREG((work/n).lstat().st_mode),"Invalid native backup artifact")
        else:
            private(work/n)
        require(c["digest"](work/n)==h,"Checkpoint checksum mismatch")
    with tarfile.open(work/"sites.tar","r:") as tf:
        members={str(Path(m.name)):m for m in tf.getmembers()}
        name=json.load(tf.extractfile(members[cl["SITE"]+"/site_config.json"]))["db_name"]
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}",name),"Invalid database identifier")
    expected=(work/"baseline.csv").read_text().strip()
    require(len(expected.split(","))==19,"Unexpected baseline shape")
    def guard():
        c["check_quiet"]()
        cid=cl["candidate"](c)
        require(cl["query"](cid,"SELECT @@event_scheduler; SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');")=="OFF\n"+name,"Candidate schema or scheduler changed")
        require(cl["query"](cid,f"SELECT Host FROM mysql.user WHERE User='{name}';")=="172.22.0.0/255.255.0.0","Candidate account scope changed")
        require(baseline(cl,c,cid,name)==expected==c["baseline"](name),"Baseline mismatch")
        return cid
    cid=guard()
    require(c["docker"]("image","inspect","--format","{{.Id}}",cl["IMAGE"])==cl["IMAGE"],"Candidate image absent")
    print("PASS: Original quiet, both receipts and 19 original/candidate values",flush=True)
    repair=attempt/"logs-repair-attempt"
    repair.mkdir(mode=0o700)
    directory,probe=commands(cl)
    with (repair/"repair.log").open("xb") as log:
        require(subprocess.run(directory,stdout=log,stderr=log,timeout=60).returncode==0,"Candidate logs directory guard or creation failed")
        print("PASS: Missing candidate-only logs directory created",flush=True)
        require(guard()==cid,"Candidate identity changed")
        require(subprocess.run(probe,stdout=log,stderr=log,timeout=120).returncode==0,"Scoped Frappe login failed; inspect private repair log")
    require(guard()==cid,"Candidate identity changed")
    (repair/"REPAIR_PASS").touch(exist_ok=False)
    (attempt/"CLONE_PASS").touch(exist_ok=False)
    print("PASS: Scoped Frappe login and 19 original/candidate values; clone receipt recorded")
    print("HOLD: Attachment/key/decryption and master audit, migration authorization pending")

def self_test():
    cl=load()
    cl["self_test"]()
    require(incident("FileNotFoundError: [Errno 2] "+repr(MISSING)),"Incident rejected")
    require(not incident("FileNotFoundError: [Errno 2] '/other/path'"),"Wrong incident accepted")
    for code in (DIRECTORY,PROBE): compile(code,"<embedded>","exec")
    a,b=commands(cl)
    require("none" in a and cl["NET"] not in a and cl["NET"] in b,"Network guard failed")
    require(all("ccpc_prod_erpnext_" not in v for v in a+b),"Original volume referenced")
    require(len([x for x in a if x=="--mount"])==1 and len([x for x in b if x=="--mount"])==2,"Mount scope changed")
    print("PASS: Exact incident rejection, candidate-only command plans and embedded syntax (synthetic)")

if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("self-test","resume"))
    parser.add_argument("--approval")
    a=parser.parse_args()
    try:
        if a.mode=="self-test": self_test()
        else:
            require(a.approval=="REPAIR-CANDIDATE-LOGS-ONLY","Separate repair approval required")
            run()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,"; preserve state, do not retry")
        raise SystemExit(1)
