#!/usr/bin/env python3
"""Offline only: original-image rollback startup and candidate reactivation.
Retain all imported records, metadata, data services and containers. No DB restore.
"""
import gzip
import ipaddress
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
IMPORTED=Path("/var/lib/ccpc-equipment-import-e7882b2")
WORK=Path("/var/lib/ccpc-equipment-rollback-e7882b2")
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
    for path in (REC,LOAD,ARCHIVE.parent,PRIOR,PREVIOUS,THIRD,ACCEPTED,PARTIAL,RUNTIME,IMPORTED):
        private(path)
    need(receipt(REC/"PASS")==b"verified isolated restore and application smoke test\n"
         and receipt(LOAD/"PASS")== (IMAGE+"\n").encode()
         and receipt(ACCEPTED/"PASS")==b"scoped isolated rehearsal passed\n"
         and receipt(RUNTIME/"PASS")==b"isolated candidate runtime and native importer authorization verified\n"
         and receipt(IMPORTED/"PASS")==b"exact private 111 record guest import and native reconciliation verified\n","Prior acceptance missing")
    need(hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Original recovery archive changed")
    need(not os.path.lexists(WORK),"Prior rollback rehearsal exists; preserve")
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
    apps=("backend","websocket","frontend")
    pairs={n:(ids[n],new[n]) for n in apps}
    appids={v for pair in pairs.values() for v in pair}
    fixed=allids-appids
    commands={"backend":["start.sh"],"websocket":["node",BENCH+"/apps/frappe/socketio.js"],"frontend":["nginx-entrypoint.sh"]}
    profiles={}
    for n,(original,candidate) in pairs.items():
        oo,co=obj("inspect",original),obj("inspect",candidate)
        need(oo["Config"]["Env"] and sorted(oo["Config"]["Env"])==sorted(co["Config"]["Env"]),"Application environment mismatch")
        for cid,o,image,name in ((original,oo,BASE,P+"-"+n),(candidate,co,IMAGE,NAME+"-"+n)):
            c=o["Config"];h=o["HostConfig"];ep=o["NetworkSettings"]["Networks"][NET]
            need(o["Id"]==cid and o["Image"]==image and o["Name"]=="/"+name
                 and c["Cmd"]==commands[n] and c["Entrypoint"]==["/usr/local/bin/entrypoint.sh"]
                 and c["User"]=="1000:1000" and c["WorkingDir"]==BENCH
                 and h["RestartPolicy"]["Name"]=="no" and not h["Privileged"] and not h.get("PortBindings")
                 and set(o["NetworkSettings"]["Networks"])=={NET} and "phase1-"+n in (ep.get("Aliases") or [])
                 and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}=={
                   (P+"-sites",BENCH+"/sites",True,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")},"Application profile mismatch")
            if image==IMAGE or n=="frontend":
                need((ep.get("IPAMConfig") or {}).get("IPv4Address")=="172.24.0."+str(apps.index(n)+5),"Static IP configuration changed")
            profiles[cid]=(o["Config"],o["HostConfig"],before[cid][4],ep.get("IPAMConfig"),sorted(ep.get("Aliases") or []))
    def inventory(kind):
        return {n:obj(kind,"inspect",n) for n in docker(kind,"ls","-q").decode().split()}
    networks,volumes=inventory("network"),inventory("volume")
    net=obj("network","inspect",NET)
    need(net["Id"]=="f8e099f62fc1fe4d860194f9c50640d4527e202ff179e4c23d0c83abea7494aa"
         and net["Name"]==NET and net["Scope"]=="local" and net["Internal"] and net["Driver"]=="bridge"
         and net["EnableIPv4"] and not net["EnableIPv6"] and not net["Ingress"] and not net["Attachable"]
         and not net["ConfigOnly"] and net["ConfigFrom"]=={"Network":""}
         and net["IPAM"]=={"Driver":"default","Options":{},"Config":[{"Subnet":"172.24.0.0/24","Gateway":"172.24.0.1"}]}
         and net["Options"]=={"com.docker.network.bridge.name":"br-ccpcequip"} and net["Labels"]=={"ccpc.restore":P}
         and set(net["Containers"])==active,"Wrong isolated network")
    def stable(o):
        status=o.get("Status",{})
        need(set(status)=={"IPAM"} and set(status["IPAM"])=={"Subnets"} and set(status["IPAM"]["Subnets"])=={"172.24.0.0/24"},"Unexpected network status shape")
        counters=status["IPAM"]["Subnets"]["172.24.0.0/24"]
        need(set(counters)=={"IPsInUse","DynamicIPsAvailable"} and all(type(v) is int and 0<=v<=256 for v in counters.values()),"Invalid IPAM counters")
        return {k:v for k,v in o.items() if k not in ("Containers","Status")}
    static=stable(net)
    dataids={ids[n] for n in ("db","cache","queue")}
    dataends={cid:net["Containers"][cid] for cid in dataids}
    def verify():
        guard()
        need(set(docker("ps","-aq","--no-trunc").decode().split())==allids
             and set(docker("ps","-q","--no-trunc").decode().split())==active
             and {cid:identity(cid) for cid in fixed}=={cid:before[cid] for cid in fixed}
             and inventory("volume")==volumes,"Preserved container or volume changed")
        current=inventory("network")
        need(set(current)==set(networks),"Network inventory changed")
        for k,o in current.items():
            if o["Name"]!=NET:
                need(o==networks[k],"Historical network changed")
            else:
                need(stable(o)==static and set(o["Containers"])==active,"Active network changed")
                need(all(o["Containers"].get(i)==e for i,e in dataends.items()),"Data endpoint changed")
                seen=set()
                for i,e in o["Containers"].items():
                    need(e["IPv6Address"]=="" and e["IPv4Address"] not in seen,"Unexpected endpoint address")
                    seen.add(e["IPv4Address"])
        for n,pair in pairs.items():
            need(len(set(pair)&active)<=1,"Both application versions running")
            for i in pair:
                o=obj("inspect",i);ep=o["NetworkSettings"]["Networks"][NET]
                need(o["Image"]==before[i][1] and o["Name"]==before[i][0]
                     and o["State"]["Running"]==(i in active)
                     and (o["Config"],o["HostConfig"],identity(i)[4],ep.get("IPAMConfig"),sorted(ep.get("Aliases") or []))==profiles[i],"Application identity or configuration changed")
                if i in active:
                    addr=ipaddress.IPv4Address(ep["IPAddress"])
                    need(addr in ipaddress.IPv4Network("172.24.0.0/24") and 5<=int(str(addr).split(".")[-1])<=254,"Unexpected app address")
                    if i==new[n] or n=="frontend":
                        need(str(addr)=="172.24.0."+str(apps.index(n)+5),"Static app address changed")
                    e=obj("network","inspect",NET)["Containers"][i]
                    need(e["Name"]==o["Name"][1:] and e["IPv4Address"]==str(addr)+"/24"
                         and e["EndpointID"]==ep["EndpointID"] and e["MacAddress"]==ep["MacAddress"],"Application endpoint mismatch")
    db=ids["db"]
    def sql(data):
        return docker("exec","-i",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --protocol=socket -uroot -N -B',data=data)
    schemas=set(sql(b"SHOW DATABASES;").decode().split())-{"information_schema","mysql","performance_schema","sys"}
    need(len(schemas)==1 and re.fullmatch("[A-Za-z0-9_]{1,64}",next(iter(schemas))),"Unexpected schema")
    schema=next(iter(schemas))
    def dump(*exclude):
        need(sql(b"SELECT @@event_scheduler;").strip()==b"OFF","Database events enabled")
        need(sql(b"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');").strip()==b"0","Guest DB active")
        args=["--ignore-table="+schema+"."+n for n in exclude]
        data=docker("exec",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers "$@"',"sh",*args,"--databases",schema,timeout=300)
        footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",data)
        need(footer is not None and 0<len(data)<=128*1024**2,"Incomplete native dump")
        return data,data[:footer.start()]
    admitted=json.loads(receipt(IMPORTED/"admitted.json"))
    need(admitted["manifest"]==MANIFEST_SHA and admitted["baseline"]==json.loads(receipt(PARTIAL/"baseline.json"))["normalized"],"Prior import receipt mismatch")
    need(hashlib.sha256(dump("tabEquipment Registry","tabDocument Follow")[1]).hexdigest()==admitted["protected"],"Unrelated database differs from accepted import")
    verify()
    raw,baseline=dump()
    WORK.mkdir(mode=0o700)
    write(WORK/"before.sql.gz",gzip.compress(raw,compresslevel=1))
    need(gzip.decompress((WORK/"before.sql.gz").read_bytes())==raw,"Checkpoint readback mismatch")
    write(WORK/"baseline.json",json.dumps({"sha256":hashlib.sha256(raw).hexdigest(),"normalized":hashlib.sha256(baseline).hexdigest()},sort_keys=True).encode())
    write(WORK/"app-ids.json",json.dumps(pairs,sort_keys=True).encode())
    write(WORK/"network-before.json",json.dumps(networks,sort_keys=True).encode())
    def check_sql():
        need(dump()[1]==baseline,"Post-import SQL baseline changed")
    def probe(cid,label,source):
        q=subprocess.run(D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites","--env","FRAPPE_STREAM_LOGGING=1",
                          cid,BENCH+"/env/bin/python","-B","-c",PROBE,schema,source),
                         input=json.dumps(rows,ensure_ascii=False).encode(),capture_output=True,timeout=120)
        write(WORK/(label+".log"),q.stdout+b"\n"+q.stderr)
        for line in q.stdout.decode(errors="replace").splitlines():
            if re.fullmatch(r"PASS: [A-Za-z0-9 ,/()_-]+|STOP: [A-Za-z0-9 ,/()_-]+",line):
                print(line,flush=True)
        need(q.returncode==0 and b"PASS: Native read only rollback verification" in q.stdout.splitlines(),"Application native verification stopped")
    def httpcheck(path,port=8080):
        conn=http.client.HTTPConnection("172.24.0.7",port,timeout=5)
        try:
            conn.request("GET",path,headers={"Host":"ccpcerp.local","Origin":"http://ccpcerp.local","Connection":"close"})
            res=conn.getresponse()
            body=res.read(1024*1024)
            return res.status,body
        finally:
            conn.close()
    def ready():
        end=time.monotonic()+120
        while time.monotonic()<end:
            try:
                status,body=httpcheck("/api/method/ping")
                if status==200 and json.loads(body).get("message")=="pong":
                    return
            except (OSError,ValueError,http.client.HTTPException):
                pass
            time.sleep(2)
        raise RuntimeError("Application HTTP readiness timeout")
    def health(which,label,source):
        ready()
        end=time.monotonic()+60
        while True:
            try:
                status,body=httpcheck("/socket.io/?EIO=4&transport=polling")
                if status==200 and body.startswith(b"0") and isinstance(json.loads(body[1:]).get("sid"),str):
                    break
            except (OSError,ValueError,http.client.HTTPException):
                pass
            need(time.monotonic()<end,"SocketIO handshake failed")
            time.sleep(2)
        probe(which["backend"],label,source)
        verify()
        check_sql()
        print("PASS: "+label+" HTTP websocket and entire SQL checkpoint",flush=True)
    def switch(off,on,label):
        for n in reversed(apps):
            verify()
            cid=off[n]
            need(cid in active and on[n] not in active,"Wrong switch state")
            write(WORK/(label+"-stop-"+n+".attempt"),(cid+"\n").encode())
            docker("stop","--time","20",cid,timeout=45)
            active.remove(cid)
            verify()
        need(active==dataids,"Unexpected service during switch")
        check_sql()
        for n in apps:
            verify()
            cid=on[n]
            write(WORK/(label+"-start-"+n+".attempt"),(cid+"\n").encode())
            docker("start",cid)
            active.add(cid)
            verify()
    oldapps={n:ids[n] for n in apps}
    health(new,"precheck","b9ff26b8de5f665b97db552f58f0e72e2dee6ce8")
    print("PASS: Post import checkpoint and current 113 records admitted",flush=True)
    switch(new,oldapps,"rollback")
    health(oldapps,"rollback","956fc17244eca20c50ef093170822e48e7c933a9")
    print("PASS: Original application restored without reverting database",flush=True)
    switch(oldapps,new,"reactivate")
    health(new,"reactivate","b9ff26b8de5f665b97db552f58f0e72e2dee6ce8")
    need(active==dataids|set(new.values()),"Wrong final active services")
    verify()
    write(WORK/"PASS",b"original app rollback and candidate reactivation with 113 preserved equipment records\n")
    print("PASS: All 32 containers retained and candidate reactivated",flush=True)
    print("HOLD: Offline application rollback only no production deployment",flush=True)

PROBE=r"""
import hashlib
import json
import socket
import sys
from decimal import Decimal
from pathlib import Path
import frappe
from frappe.utils.scheduler import is_scheduler_inactive
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)
rows=json.load(sys.stdin)
need(len(rows)==111,"Wrong private payload")
frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_name==sys.argv[1] and c.db_host=="phase1-db" and socket.gethostbyname(c.db_host)=="172.24.0.2"
         and c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong site")
    frappe.connect()
    frappe.set_user("Administrator")
    db=frappe.db
    db.rollback()
    db.sql("SET SESSION TRANSACTION READ ONLY")
    db.rollback()
    need(db.sql("SELECT @@session.tx_read_only")[0][0]==1 and db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Read only admission failed")
    need(set(frappe.get_installed_apps())=={"frappe","erpnext","ccpcerp"} and is_scheduler_inactive() and not c.developer_mode,"Unexpected app or scheduler")
    source=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json").read_bytes()
    need(hashlib.sha1(b"blob "+str(len(source)).encode()+b"\0"+source).hexdigest()==sys.argv[2],"Wrong application source")
    dt="Equipment Registry"
    need(frappe.get_meta(dt,cached=False).allow_import and db.count(dt)==113 and db.count("Department")==53 and db.count("Company")==4
         and db.count("Patch Log",{"patch":"ccpcerp.patches.v1_0.create_department_accounting_dimension","skipped":0})==1,"Accepted metadata changed")
    users=[u for u in frappe.get_all("User",filters={"enabled":1,"user_type":"System User"},pluck="name") if u not in ("Administrator","Guest")]
    managers=[u for u in users if "System Manager" in frappe.get_roles(u)]
    need(len(users)==6 and len(managers)==1,"Wrong user inventory")
    for u in users:
        frappe.set_user(u)
        frappe.local.role_permissions.clear()
        need(bool(frappe.has_permission(dt,"import",throw=False))==(u in managers),"Effective import rights changed")
    frappe.set_user(managers[0])
    nums={"motor_power","motor_fla","motor_rpm","equipment_rpm","capacity"}
    def canon(k,v):
        return Decimal(str(v or 0)) if k in nums else "" if v is None else str(v)
    count=0
    for row in rows:
        doc=frappe.get_doc(dt,row["equipment_number"])
        doc.check_permission("read")
        need(doc.owner==managers[0] and doc.modified_by==managers[0] and len(row)==18,"Imported audit fields changed")
        for k,v in row.items():
            need(canon(k,doc.get(k))==canon(k,v),"Equipment field mismatch")
            count+=1
    need(count==1998,"Incomplete reconciliation")
    print("PASS: 113 equipment records and 1998 imported field values",flush=True)
    print("PASS: Native read only rollback verification",flush=True)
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
        print("HOLD: Preserve rollback journal and containers no blind retry",flush=True)
        sys.exit(1)
