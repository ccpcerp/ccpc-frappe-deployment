#!/usr/bin/env python3
"""Scoped equipment metadata and authentic patch rehearsal on offline recovery only.

Preserve existing 28 containers, including three failed helpers. No full migration,
no business import, no external ingress, no production approval.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

D=("docker","--host","unix:///var/run/docker.sock")
REC=Path("/var/lib/ccpc-equipment-4a049a62")
LOAD=Path("/var/lib/ccpc-equipment-candidate-e7882b2")
PRIOR=Path("/var/lib/ccpc-equipment-scoped-e7882b2")
PREVIOUS=Path("/var/lib/ccpc-equipment-scoped-e7882b2-retry")
THIRD=Path("/var/lib/ccpc-equipment-scoped-e7882b2-retry2")
WORK=Path("/var/lib/ccpc-equipment-scoped-e7882b2-retry3")
P="ccpc-equipment-4a049a62"
NET=P+"-internal"
IMAGE="sha256:0ca5ecc1d1c5f9aabe7f4d9985d5f8224440d06ae181a9967e61fa9d620663e9"
BASE="sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
DB="sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"
REDIS="sha256:55563f45704d59e891b6aa643014bb6b562abf21909a44b3b297502415b68e29"
BENCH="/home/frappe/frappe-bench"
NAME="ccpc-equipment-scoped-e7882b2-retry3"
APPROVAL="owner-approved-equipment-release-rehearsal-2026-12-29"
ARCHIVE=Path("/var/lib/ccpc-recovery-managed-4a049a62e9424365bd3103e6f43c3ff7-media/managed-backup.tar")

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def docker(*args,data=None,timeout=120):
    q=subprocess.run(D+args,input=data,capture_output=True,timeout=timeout)
    if q.returncode:
        if WORK.is_dir():
            write(WORK/("failure-"+os.urandom(6).hex()+".log"),q.stdout+b"\n"+q.stderr)
        raise RuntimeError("Docker operation failed: "+args[0])
    return q.stdout

def obj(*args):
    return json.loads(docker(*args))[0]

def write(path,data):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

def private(path):
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISDIR(st.st_mode) and st.st_uid==0
         and stat.S_IMODE(st.st_mode)==0o700,"Unsafe private directory")

def receipt(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600
             and 0<st.st_size<1048576,"Unsafe recovery receipt")
        return f.read()

def guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpc-restore" and socket.gethostname()=="ccpc-recovery"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip()=="CCPC-PROD-REHEARSAL-20261202","Wrong isolated guest")
    for family in ("-4","-6"):
        need(not json.loads(subprocess.check_output(["ip",family,"-j","route","show","default"],timeout=10)),"Default route exists")
    bridges={"br-ccpclife","br-ccpc7c06","br-ccpcequip"}
    for l in json.loads(subprocess.check_output(["ip","-j","-d","link","show"],timeout=10)):
        n=l["ifname"];k=l.get("linkinfo",{}).get("info_kind")
        need(n=="lo" or (n in bridges and k=="bridge")
             or (k=="veth" and (Path("/sys/class/net")/n/"master").resolve().name in bridges),"Unexpected guest interface")
    need(docker("info","--format","{{.Name}} | {{.DockerRootDir}}").strip()==b"ccpc-recovery | /var/lib/ccpc-recovery-docker","Wrong Docker daemon")

def identity(cid):
    o=obj("inspect",cid)
    return (o["Name"],o["Image"],o["State"]["Running"],o["State"]["StartedAt"],
            sorted(json.dumps(x,sort_keys=True) for x in o["Mounts"]))

def main():
    need(sys.argv[1:]==[APPROVAL],"Wrong approved scope")
    guard()
    os.umask(0o077)
    for p in (REC,LOAD,ARCHIVE.parent,PRIOR,PREVIOUS,THIRD):
        private(p)
    need(receipt(REC/"PASS")==b"verified isolated restore and application smoke test\n"
         and receipt(LOAD/"PASS")== (IMAGE+"\n").encode(),"Prior acceptance missing")
    need(hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Original recovery archive changed")
    need(obj("image","inspect",IMAGE)["Id"]==IMAGE,"Candidate image absent")
    need(not os.path.lexists(WORK),"Prior rehearsal exists; preserve")
    ids={n:receipt(REC/(n+".id")).decode().strip() for n in ("db","cache","queue","backend","websocket","frontend","setup")}
    need(len(set(ids.values()))==7 and all(re.fullmatch("[0-9a-f]{64}",v) for v in ids.values()),"Invalid recovered receipts")
    before={cid:identity(cid) for cid in docker("ps","-aq","--no-trunc").decode().split()}
    need({p.name for p in PRIOR.iterdir()}=={"before.sql.gz","checkpoint.json","helper.id","probe.log"},"Unexpected prior rehearsal state")
    failed=receipt(PRIOR/"helper.id").decode().strip()
    need(re.fullmatch("[0-9a-f]{64}",failed) and failed not in ids.values(),"Wrong failed helper receipt")
    o=obj("inspect",failed)
    need(o["Id"]==failed and o["Name"]=="/ccpc-equipment-scoped-e7882b2" and o["Image"]==IMAGE
         and not o["State"]["Running"] and o["State"]["ExitCode"]==1
         and o["Config"]["Labels"].get("ccpc.rehearsal")=="ccpc-equipment-scoped-e7882b2"
         and set(o["NetworkSettings"]["Networks"])=={NET} and not o["HostConfig"]["Privileged"]
         and not o["HostConfig"].get("PortBindings")
         and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}=={
             (P+"-sites",BENCH+"/sites",False,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")},"Unexpected failed helper configuration")
    log=receipt(PRIOR/"probe.log")
    need(b"STOP: OSError" in log and b"Read-only file system:" in log
         and b"/sites/ccpcerp.local/logs/database.log" in log
         and b"PASS:" not in log,"Unexpected prior probe outcome")
    need({p.name for p in PREVIOUS.iterdir()}=={"checkpoint-compare.json","helper.id","probe.log"},"Unexpected second rehearsal state")
    failed2=receipt(PREVIOUS/"helper.id").decode().strip()
    need(re.fullmatch("[0-9a-f]{64}",failed2) and failed2 not in set(ids.values())|{failed},"Wrong second helper receipt")
    o=obj("inspect",failed2)
    need(o["Id"]==failed2 and o["Name"]=="/ccpc-equipment-scoped-e7882b2-retry" and o["Image"]==IMAGE
         and not o["State"]["Running"] and o["State"]["ExitCode"]==1
         and o["Config"]["Labels"].get("ccpc.rehearsal")=="ccpc-equipment-scoped-e7882b2-retry"
         and "FRAPPE_STREAM_LOGGING=1" in o["Config"]["Env"]
         and set(o["NetworkSettings"]["Networks"])=={NET} and not o["HostConfig"]["Privileged"]
         and not o["HostConfig"].get("PortBindings")
         and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}=={
             (P+"-sites",BENCH+"/sites",False,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")},"Unexpected second helper configuration")
    log2=receipt(PREVIOUS/"probe.log")
    need(b"STOP: TypeError" in log2 and b"TypeError: has_permission() got an unexpected keyword argument 'print_logs'" in log2
         and b'line 95, in <module>' in log2 and b'line 67, in access' in log2
         and b"PASS:" not in log2,"Unexpected second probe outcome")
    need({p.name for p in THIRD.iterdir()}=={"checkpoint-compare.json","helper.id","probe.log"},"Unexpected third rehearsal state")
    failed3=receipt(THIRD/"helper.id").decode().strip()
    need(re.fullmatch("[0-9a-f]{64}",failed3) and failed3 not in set(ids.values())|{failed,failed2},"Wrong third helper receipt")
    o=obj("inspect",failed3)
    need(o["Id"]==failed3 and o["Name"]=="/ccpc-equipment-scoped-e7882b2-retry2" and o["Image"]==IMAGE
         and not o["State"]["Running"] and o["State"]["ExitCode"]==1
         and o["Config"]["Labels"].get("ccpc.rehearsal")=="ccpc-equipment-scoped-e7882b2-retry2"
         and "FRAPPE_STREAM_LOGGING=1" in o["Config"]["Env"]
         and set(o["NetworkSettings"]["Networks"])=={NET} and not o["HostConfig"]["Privileged"]
         and not o["HostConfig"].get("PortBindings")
         and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}=={
             (P+"-sites",BENCH+"/sites",False,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")},"Unexpected third helper configuration")
    log3=receipt(THIRD/"probe.log")
    need(b"PASS: Native public permission API baseline for 6 named users including 1 managers" in log3
         and b"PASS: Existing metadata, 53 Department targets and protected baseline" in log3
         and b"STOP: InReadOnlyMode" in log3 and b"1792" in log3
         and b"PASS: Three exact import flags" not in log3
         and b"PASS: Native Department patch" not in log3,"Unexpected third probe outcome")
    need(len(before)==28 and (set(ids.values())|{failed,failed2,failed3})<=set(before),"Unexpected container inventory")
    saved=json.loads(receipt(REC/"before.json"))
    need(len(saved)==18,"Wrong historical snapshot")
    for n,v in saved.items():
        need(before.get(v[0])==("/"+n,v[1],False,v[2],sorted(json.dumps(m,sort_keys=True) for m in v[3])),
             "Historical container changed")
    for n,cid in ids.items():
        o=obj("inspect",cid)
        expected=DB if n=="db" else REDIS if n in ("cache","queue") else BASE
        need(o["Name"]=="/"+P+"-"+n and o["Image"]==expected and o["State"]["Running"]==(n!="setup")
             and set(o["NetworkSettings"]["Networks"])=={NET} and not o["HostConfig"]["Privileged"]
             and not o["HostConfig"].get("PortBindings"),"Recovered service changed")
        want={(P+"-db","/var/lib/mysql")} if n=="db" else {(P+"-"+n,"/data")} if n in ("cache","queue") else {
             (P+"-sites",BENCH+"/sites"),(P+"-logs",BENCH+"/logs")}
        need({(m.get("Name"),m["Destination"]) for m in o["Mounts"]}==want
             and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]),"Unexpected recovered mounts")
    net=obj("network","inspect",NET)
    need(net["Internal"] and set(net["Containers"])=={ids[n] for n in ids if n!="setup"},"Unexpected network membership")
    before_vol={n:obj("volume","inspect",n) for n in docker("volume","ls","-q").decode().split()}
    before_net={n:obj("network","inspect",n) for n in docker("network","ls","-q").decode().split()}
    db=ids["db"]
    def sql(data):
        return docker("exec","-i",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --protocol=socket -uroot -N -B',data=data)
    schemas=set(sql(b"SHOW DATABASES;").decode().split())-{"information_schema","mysql","performance_schema","sys"}
    need(len(schemas)==1 and re.fullmatch("[A-Za-z0-9_]{1,64}",next(iter(schemas))),"Unexpected guest DB schema")
    schema=next(iter(schemas))
    def quiet():
        need(sql(b"SELECT @@event_scheduler;").strip()==b"OFF","Database events enabled")
        need(sql(b"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');").strip()==b"0","Guest DB has active operations")
    quiet()
    WORK.mkdir(mode=0o700)
    private(WORK)
    # Compare the current native dump to the retained pre-change checkpoint.
    # Never overwrite or restore that checkpoint here.
    dump=docker("exec",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers --databases "$1"',"sh",schema,timeout=300)
    need(0<len(dump)<=128*1024**2 and b"-- Dump completed on " in dump and ("USE "+chr(96)+schema+chr(96)+";").encode() in dump,"Incomplete guest checkpoint")
    cp=json.loads(receipt(PRIOR/"checkpoint.json"))
    oldpath=PRIOR/"before.sql.gz"
    st=oldpath.lstat()
    need(oldpath.resolve()==oldpath and stat.S_ISREG(st.st_mode) and st.st_uid==0
         and stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=128*1024**2,"Unsafe prior checkpoint")
    with gzip.open(oldpath,"rb") as f:
        old=f.read(128*1024**2+1)
    need(len(old)==cp["bytes"] and len(old)<=128*1024**2
         and hashlib.sha256(old).hexdigest()==cp["sha256"],"Prior checkpoint digest mismatch")
    def stable(b):
        footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",b)
        need(footer is not None,"Missing exact dump completion footer")
        return b[:footer.start()]
    need(stable(old)==stable(dump),"Database differs from original checkpoint; preserve")
    comparison={"original_sha256":cp["sha256"],"normalized_sha256":hashlib.sha256(stable(dump)).hexdigest()}
    need(all(json.loads(receipt(p/"checkpoint-compare.json"))==comparison for p in (PREVIOUS,THIRD)),"Prior checkpoint comparison receipt changed")
    write(WORK/"checkpoint-compare.json",json.dumps(comparison,sort_keys=True).encode())
    print("PASS: Existing checkpoint verified and entire native dump unchanged",flush=True)
    quiet()
    need({cid:identity(cid) for cid in before}==before,"Recovered containers changed before rehearsal")
    cid=docker("create","-i","--pull=never","--restart=no","--name",NAME,"--network",NET,
        "--label","ccpc.rehearsal="+NAME,"--user","1000:1000","--workdir",BENCH+"/sites",
        "--env","FRAPPE_STREAM_LOGGING=1",
        "--mount","type=volume,src="+P+"-sites,dst="+BENCH+"/sites,readonly",
        "--mount","type=volume,src="+P+"-logs,dst="+BENCH+"/logs",
        "--entrypoint",BENCH+"/env/bin/python",IMAGE,"-B","-",schema,
        obj("inspect",db)["NetworkSettings"]["Networks"][NET]["IPAddress"]).decode().strip()
    need(re.fullmatch("[0-9a-f]{64}",cid) and cid not in before,"Invalid candidate helper")
    write(WORK/"helper.id",(cid+"\n").encode())
    o=obj("inspect",cid)
    need(o["Image"]==IMAGE and o["Name"]=="/"+NAME and set(o["NetworkSettings"]["Networks"])=={NET}
         and "FRAPPE_STREAM_LOGGING=1" in o["Config"]["Env"]
         and not o["HostConfig"]["Privileged"] and not o["HostConfig"].get("PortBindings")
         and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}=={
             (P+"-sites",BENCH+"/sites",False,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")},"Unexpected helper configuration")
    q=subprocess.run(D+("start","-ai",cid),input=PROBE.encode(),capture_output=True,timeout=300)
    write(WORK/"probe.log",q.stdout+b"\n"+q.stderr)
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"PASS: [A-Za-z0-9 ,/()_-]+|STOP: [A-Za-z0-9 ,/()_-]+",line):
            print(line,flush=True)
    need(q.returncode==0 and b"PASS: Scoped candidate metadata and authentic patch rehearsal" in q.stdout,"Candidate rehearsal stopped; private diagnostic retained")
    guard()
    need({i:identity(i) for i in before}==before and set(docker("ps","-aq","--no-trunc").decode().split())==set(before)|{cid},"Existing container inventory changed")
    need(not obj("inspect",cid)["State"]["Running"],"Helper still running")
    need({n:obj("volume","inspect",n) for n in docker("volume","ls","-q").decode().split()}==before_vol
         and {n:obj("network","inspect",n) for n in docker("network","ls","-q").decode().split()}==before_net,"Historical network or volume metadata changed")
    write(WORK/"PASS",b"scoped isolated rehearsal passed\n")
    print("PASS: All 28 existing recovery containers preserved",flush=True)
    print("HOLD: Guest rehearsal only; no live application cutover or import",flush=True)

PROBE=r"""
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
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong guest configuration")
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
        return normalize(db.sql("SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION"))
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
    need(db.count(DT)==2 and db.count("Company")==4 and db.count("Department")==53,"Recovered counts changed")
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
    print("PASS: Native public permission API baseline for %d named users including %d managers"%(len(rights),manager_count),flush=True)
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
    db.commit()
    print("PASS: Three exact import flags and effective named user rights",flush=True)
    # The dimension was independently verified complete. Fence creation and
    # repair entry points; native handler must record actual no-op completion.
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
    print("PASS: Scoped candidate metadata and authentic patch rehearsal",flush=True)
except Exception as e:
    print("STOP: "+(str(e) if type(e) is RuntimeError else type(e).__name__),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if type(e) is RuntimeError else type(e).__name__,flush=True)
        print("HOLD: Preserve checkpoint and partial state; no blind retry",flush=True)
        sys.exit(1)
