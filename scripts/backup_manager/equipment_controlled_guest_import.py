#!/usr/bin/env python3
"""Offline only: atomic native Equipment Registry import rehearsal with rollback and exact reconciliation."""
import gzip
import csv
import io
from decimal import Decimal, InvalidOperation
import http.client
import time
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
ACCEPTED=Path("/var/lib/ccpc-equipment-scoped-e7882b2-retry3")
PARTIAL=Path("/var/lib/ccpc-equipment-runtime-e7882b2")
RUNTIME=Path("/var/lib/ccpc-equipment-runtime-e7882b2-resume")
WORK=Path("/var/lib/ccpc-equipment-import-e7882b2")
MANIFEST_SHA="bec40910ec27871289634b0a5c59cf74f152e3df2b9b8a26ac7b08846b31eb44"
P="ccpc-equipment-4a049a62"
NET=P+"-internal"
IMAGE="sha256:0ca5ecc1d1c5f9aabe7f4d9985d5f8224440d06ae181a9967e61fa9d620663e9"
BASE="sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
DB="sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"
REDIS="sha256:55563f45704d59e891b6aa643014bb6b562abf21909a44b3b297502415b68e29"
BENCH="/home/frappe/frappe-bench"
NAME="ccpc-equipment-runtime-e7882b2"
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

FIELDS=("equipment_number","equipment_description","company","department","section","status",
        "manufacturer","model","serial_number","criticality","motor_power","motor_fla","motor_rpm",
        "voltage","equipment_rpm","capacity","capacity_unit","physical_location")
LABELS=("Equipment Number","Equipment Description","Company","Department","Section","Status",
        "Manufacturer","Model","Serial Number","Criticality","Motor Power (KW)","Motor FLA","Motor RPM",
        "Voltage","Equipment RPM","Capacity","Capacity Unit","Physical Location")
NUMBERS={"motor_power","motor_fla","motor_rpm","equipment_rpm","capacity"}

def manifest():
    need(len(sys.argv)==3 and sys.argv[2]==APPROVAL,"Wrong approved import rehearsal scope")
    p=Path(sys.argv[1]).expanduser()
    # A root read of an operator-supplied file is allowed only for an ordinary
    # private file owned by the invoking sudo user; never follow symlinks.
    need(p.is_absolute() and p.resolve()==p,"Use a real absolute CSV path")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        owner=int(os.environ.get("SUDO_UID","0"))
        need(stat.S_ISREG(st.st_mode) and st.st_uid==owner and not st.st_mode&0o077
             and 0<st.st_size<=2*1024*1024,"Unsafe private manifest")
        raw=stream.read(2*1024*1024+1)
    need(len(raw)==st.st_size and hashlib.sha256(raw).hexdigest()==MANIFEST_SHA,"Exact accepted manifest digest mismatch")
    rows=list(csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True))
    need(rows and len(rows)<=113,"Unexpected manifest row count")
    labels=dict(zip(LABELS,FIELDS))
    header=[labels.get(x.strip(),x.strip()) for x in rows[0]]
    # Accept only the exact canonical 18 fields (any order), with optional ID
    # blank or equal to tag. No mapping or specification inference.
    need(len(header)==len(set(header)) and set(header) in (set(FIELDS),set(FIELDS)|{"ID"},set(FIELDS)|{"name"}),
         "CSV header must contain the 18 reviewed Equipment fields")
    result=[]
    for line in rows[1:]:
        if not any(line):
            continue
        need(len(line)==len(header),"CSV row width mismatch")
        row=dict(zip(header,line))
        identity=row.pop("ID",row.pop("name",""))
        need(not identity or identity==row["equipment_number"],"Manifest ID does not equal tag")
        for key,value in row.items():
            need(len(value)<=140 and not any(ord(ch)<32 for ch in value) and value==value.strip(),
                 "Manifest contains invalid or unreviewed whitespace")
        need(all(row[k] for k in ("equipment_number","equipment_description","company","department","status")),
             "Required equipment field missing")
        need(row["status"] in ("Active","Inactive","Decommissioned") and
             row["criticality"] in ("","Critical","Major","Minor") and
             row["capacity_unit"] in ("","TPH","kg/hr","m³/hr","L/min","GPM","CFM"),"Unexpected select value")
        for k in NUMBERS:
            try:
                n=Decimal(row[k] or "0")
            except InvalidOperation:
                raise RuntimeError("Invalid numeric specification")
            need(n.is_finite() and n>=0 and (k not in ("motor_rpm","equipment_rpm") or n==n.to_integral_value()),
                 "Invalid numeric specification")
        result.append(row)
    need(len(result)==111 and len({r["equipment_number"] for r in result})==111,
         "Expected exactly 111 distinct accepted equipment rows")
    return result

def main():
    guard()
    os.umask(0o077)
    rows=manifest()
    for path in (REC,LOAD,ARCHIVE.parent,PRIOR,PREVIOUS,THIRD,ACCEPTED,PARTIAL,RUNTIME):
        private(path)
    need(receipt(REC/"PASS")==b"verified isolated restore and application smoke test\n"
         and receipt(LOAD/"PASS")== (IMAGE+"\n").encode()
         and receipt(ACCEPTED/"PASS")==b"scoped isolated rehearsal passed\n"
         and receipt(RUNTIME/"PASS")==b"isolated candidate runtime and native importer authorization verified\n","Prior acceptance missing")
    need(hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Original recovery archive changed")
    need(not os.path.lexists(WORK),"Prior import rehearsal exists; preserve")
    names=("db","cache","queue","backend","websocket","frontend","setup")
    ids={n:receipt(REC/(n+".id")).decode().strip() for n in names}
    new={n:receipt(RUNTIME/(n+".id")).decode().strip() for n in ("backend","websocket","frontend")}
    old=json.loads(receipt(REC/"before.json"))
    need(len(old)==18,"Wrong historical snapshot")
    helpers={receipt(p/"helper.id").decode().strip() for p in (PRIOR,PREVIOUS,THIRD,ACCEPTED)}
    allids={v[0] for v in old.values()}|set(ids.values())|set(new.values())|helpers
    active={ids[n] for n in ("db","cache","queue")}|set(new.values())
    need(len(allids)==32 and all(re.fullmatch("[0-9a-f]{64}",v) for v in allids),"Wrong recovery inventory")
    need(set(docker("ps","-aq","--no-trunc").decode().split())==allids
         and set(docker("ps","-q","--no-trunc").decode().split())==active,"Unexpected running containers")
    before={cid:identity(cid) for cid in allids}
    for n,v in old.items():
        need(before[v[0]]==("/"+n,v[1],False,v[2],sorted(json.dumps(m,sort_keys=True) for m in v[3])),"Historical container changed")
    for n in ("backend","websocket","frontend"):
        need(before[ids[n]][:3]==("/"+P+"-"+n,BASE,False),"Original app changed")
    for n,cid in {**{n:ids[n] for n in ("db","cache","queue")},**new}.items():
        o=obj("inspect",cid)
        expected=DB if n=="db" else REDIS if n in ("cache","queue") else IMAGE
        name=P+"-"+n if n in ("db","cache","queue") else NAME+"-"+n
        want={(P+"-db","/var/lib/mysql")} if n=="db" else {(P+"-"+n,"/data")} if n in ("cache","queue") else {(P+"-sites",BENCH+"/sites"),(P+"-logs",BENCH+"/logs")}
        need(o["Name"]=="/"+name and o["Image"]==expected and o["State"]["Running"]
             and set(o["NetworkSettings"]["Networks"])=={NET} and not o["HostConfig"]["Privileged"]
             and not o["HostConfig"].get("PortBindings") and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
             and {(m.get("Name"),m["Destination"]) for m in o["Mounts"]}==want
             and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]),"Wrong active service profile")
        need(o["NetworkSettings"]["Networks"][NET]["IPAddress"]=="172.24.0."+str(("db","cache","queue","backend","websocket","frontend").index(n)+2),"Wrong active service IP")
    def inventory(kind):
        return {n:obj(kind,"inspect",n) for n in docker(kind,"ls","-q").decode().split()}
    net=obj("network","inspect",NET)
    need(net["Id"]=="f8e099f62fc1fe4d860194f9c50640d4527e202ff179e4c23d0c83abea7494aa"
         and net["Internal"] and net["Driver"]=="bridge" and not net["EnableIPv6"]
         and net["IPAM"]=={"Driver":"default","Options":{},"Config":[{"Subnet":"172.24.0.0/24","Gateway":"172.24.0.1"}]}
         and net["Options"]=={"com.docker.network.bridge.name":"br-ccpcequip"}
         and net["Labels"]=={"ccpc.restore":P} and set(net["Containers"])==active,"Wrong network")
    networks,volumes=inventory("network"),inventory("volume")
    def verify_runtime():
        guard()
        need(set(docker("ps","-aq","--no-trunc").decode().split())==allids
             and {cid:identity(cid) for cid in allids}==before and inventory("network")==networks
             and inventory("volume")==volumes,"Recovery runtime changed")
    db=ids["db"]
    def sql(data):
        return docker("exec","-i",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --protocol=socket -uroot -N -B',data=data)
    schemas=set(sql(b"SHOW DATABASES;").decode().split())-{"information_schema","mysql","performance_schema","sys"}
    need(len(schemas)==1 and re.fullmatch("[A-Za-z0-9_]{1,64}",next(iter(schemas))),"Unexpected schema")
    schema=next(iter(schemas))
    def normalize_dump(raw):
        footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",raw)
        need(footer is not None and 0<len(raw)<=128*1024**2,"Incomplete native dump")
        return raw[:footer.start()]
    def dump(*exclude):
        need(sql(b"SELECT @@event_scheduler;").strip()==b"OFF","Database events enabled")
        need(sql(b"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');").strip()==b"0","Guest DB active")
        args=["--ignore-table="+schema+"."+n for n in exclude]
        return normalize_dump(docker("exec",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers "$@"',"sh",*args,"--databases",schema,timeout=300))
    cp=json.loads(receipt(PARTIAL/"baseline.json"))
    path=PARTIAL/"before.sql.gz"
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=128*1024**2,"Unsafe checkpoint")
    with gzip.open(path,"rb") as f:
        raw=f.read(128*1024**2+1)
    need(hashlib.sha256(raw).hexdigest()==cp["sha256"],"Checkpoint digest mismatch")
    baseline=normalize_dump(raw)
    need(hashlib.sha256(baseline).hexdigest()==cp["normalized"] and dump()==baseline,"Post-update SQL differs from accepted checkpoint")
    # Whole database comparison excluding only the imported table, and the
    # native Document Follow table (exact additions checked inside transaction).
    protected=dump("tabEquipment Registry","tabDocument Follow")
    verify_runtime()
    WORK.mkdir(mode=0o700)
    write(WORK/"admitted.json",json.dumps({"manifest":MANIFEST_SHA,"baseline":cp["normalized"],"protected":hashlib.sha256(protected).hexdigest()},sort_keys=True).encode())
    print("PASS: Exact private manifest and accepted runtime database checkpoint",flush=True)
    def probe(mode):
        cmd=D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites","--env","FRAPPE_STREAM_LOGGING=1",
               new["backend"],BENCH+"/env/bin/python","-B","-c",PROBE,schema,mode)
        q=subprocess.run(cmd,input=json.dumps(rows,ensure_ascii=False).encode(),capture_output=True,timeout=600)
        write(WORK/(mode+".log"),q.stdout+b"\n"+q.stderr)
        for line in q.stdout.decode(errors="replace").splitlines():
            if re.fullmatch(r"PASS: [A-Za-z0-9 ,/()_-]+|STOP: [A-Za-z0-9 ,/()_-]+",line):
                print(line,flush=True)
        need(q.returncode==0 and ("PASS: "+mode+" complete").encode() in q.stdout.splitlines(),"Native import phase stopped; private log retained")
    # Each trial runs in an independent connection. The full SQL dump
    # must equal the original before we can advance to the commit phase.
    for phase in ("invalid","trial"):
        verify_runtime()
        probe(phase)
        need(dump()==baseline,"Trial changed persistent database")
        print("PASS: Entire SQL checkpoint unchanged after "+phase,flush=True)
    verify_runtime()
    write(WORK/"commit-attempt",b"offline guest native document batch only\n")
    probe("apply")
    need(dump("tabEquipment Registry","tabDocument Follow")==protected,"Unrelated database data changed")
    probe("verify")
    need(dump("tabEquipment Registry","tabDocument Follow")==protected,"Unrelated database data changed after verification")
    verify_runtime()
    write(WORK/"PASS",b"exact private 111 record guest import and native reconciliation verified\n")
    print("PASS: All 32 containers and unrelated database tables preserved",flush=True)
    print("HOLD: Offline rehearsal only no production import or deployment",flush=True)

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
rows=json.load(sys.stdin)
mode=sys.argv[2]
need(mode in ("invalid","trial","apply","verify") and len(rows)==111
     and all(set(r)==set(FIELDS) for r in rows),"Wrong private payload")
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)=="172.24.0.2"
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong site")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name and is_scheduler_inactive()
         and not c.developer_mode and not frappe.in_test,"Wrong import execution mode")
    source=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json").read_bytes()
    need(hashlib.sha1(b"blob "+str(len(source)).encode()+b"\0"+source).hexdigest()=="b9ff26b8de5f665b97db552f58f0e72e2dee6ce8","Wrong candidate source")
    need(frappe.get_meta(DT,cached=False).allow_import and db.count("Department")==53 and db.count("Company")==4
         and db.count("Patch Log",{"patch":"ccpcerp.patches.v1_0.create_department_accounting_dimension","skipped":0})==1,"Accepted metadata changed")
    engines=db.sql("SELECT ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s",(TABLE,))
    need(len(engines)==1 and engines[0][0]=="InnoDB","Nontransactional equipment table")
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
    if mode=="verify":
        db.rollback()
        db.sql("SET SESSION TRANSACTION READ ONLY")
        db.rollback()
        compare_records(equipment())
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
        # This guest has no external ingress or other users. Lock the existing
        # rows and rely on the native unique indexes to reject tag collisions.
        db.sql("SELECT name FROM "+chr(96)+TABLE+chr(96)+" ORDER BY name FOR UPDATE")
        original=equipment()
        before_follows=follows()
        schema=schema_state()
        queues=queue_state()
        need(len(original)==2,"Expected two original equipment records")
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
            if mode=="invalid":
                insert(rows[0])
                need(len(equipment())==3,"First test row was not inserted")
                bad=dict(rows[1],department="CCPC-INVALID-DEPARTMENT-REHEARSAL")
                need(not db.exists("Department",bad["department"]),"Invalid test link exists")
                try:
                    insert(bad)
                except (frappe.LinkValidationError,frappe.ValidationError):
                    pass
                else:
                    raise RuntimeError("Invalid Department accepted")
                db.rollback()
                need(ident(equipment())==ident(original) and ident(follows())==ident(before_follows),"Invalid batch rollback failed")
                print("PASS: Native invalid Department rejection and prior insert rollback",flush=True)
            else:
                for row in rows:
                    insert(row)
                records=equipment()
                compare_records(records)
                found={r.name:ident(r) for r in records}
                need(all(found.get(r.name)==ident(r) for r in original),"Existing equipment changed")
                count=validate_follows()
                need(schema_state()==schema and queue_state()==queues,"Unexpected schema or queue change")
                if mode=="trial":
                    try:
                        insert(rows[0])
                    except (frappe.DuplicateEntryError,frappe.UniqueValidationError):
                        pass
                    else:
                        raise RuntimeError("Native duplicate insert accepted")
                    need(len(equipment())==113,"Duplicate changed record count")
                    db.rollback()
                    need(ident(equipment())==ident(original) and ident(follows())==ident(before_follows),"Full batch rollback failed")
                    print("PASS: Native duplicate rejected and all 111 trial records rolled back",flush=True)
                else:
                    print("PASS: Exact existing equipment and native follow records preserved",flush=True)
        if mode=="apply":
            db.commit()
            compare_records(equipment())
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
if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if type(e) is RuntimeError else type(e).__name__,flush=True)
        print("HOLD: Preserve all private receipts and partial state no blind retry",flush=True)
        sys.exit(1)
