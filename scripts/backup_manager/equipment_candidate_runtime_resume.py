#!/usr/bin/env python3
"""Rehearse candidate application cutover in the existing offline guest only.
Preserve all historical objects and current data services, no import or migration.
"""
import gzip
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
WORK=Path("/var/lib/ccpc-equipment-runtime-e7882b2-resume")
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

def main():
    need(sys.argv[1:]==[APPROVAL],"Wrong approved scope")
    guard()
    os.umask(0o077)
    for path in (REC,LOAD,ARCHIVE.parent,PRIOR,PREVIOUS,THIRD,ACCEPTED,PARTIAL):
        private(path)
    need(receipt(REC/"PASS")==b"verified isolated restore and application smoke test\n"
         and receipt(LOAD/"PASS")== (IMAGE+"\n").encode()
         and receipt(ACCEPTED/"PASS")==b"scoped isolated rehearsal passed\n","Prior acceptance missing")
    need(hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Original recovery archive changed")
    need(not os.path.lexists(WORK),"Prior runtime rehearsal exists; preserve")
    for image in (IMAGE,BASE,DB,REDIS):
        o=obj("image","inspect",image)
        need(o["Id"]==image and o["Os"]=="linux" and o["Architecture"]=="amd64","Pinned image absent")
    names=("db","cache","queue","backend","websocket","frontend","setup")
    ids={n:receipt(REC/(n+".id")).decode().strip() for n in names}
    need({p.name for p in PARTIAL.iterdir()}=={"baseline.json","before.sql.gz","old-app-ids.json","stop-frontend.attempt"},"Unexpected partial runtime journal")
    need(json.loads(receipt(PARTIAL/"old-app-ids.json"))=={n:ids[n] for n in ("backend","websocket","frontend")}
         and receipt(PARTIAL/"stop-frontend.attempt")== (ids["frontend"]+"\n").encode(),"Original app receipt mismatch")
    helpers={}
    for path,name in ((PRIOR,"ccpc-equipment-scoped-e7882b2"),(PREVIOUS,"ccpc-equipment-scoped-e7882b2-retry"),
                      (THIRD,"ccpc-equipment-scoped-e7882b2-retry2"),(ACCEPTED,"ccpc-equipment-scoped-e7882b2-retry3")):
        cid=receipt(path/"helper.id").decode().strip()
        o=obj("inspect",cid)
        need(o["Id"]==cid and o["Name"]=="/"+name and o["Image"]==IMAGE and not o["State"]["Running"]
             and o["State"]["ExitCode"]==(0 if path==ACCEPTED else 1),"Rehearsal helper changed")
        helpers[name]=cid
    old=json.loads(receipt(REC/"before.json"))
    need(len(old)==18,"Wrong historical receipt")
    oldids={v[0] for v in old.values()}
    allids=oldids|set(ids.values())|set(helpers.values())
    need(len(allids)==29 and all(re.fullmatch("[0-9a-f]{64}",v) for v in allids)
         and set(docker("ps","-aq","--no-trunc").decode().split())==allids,"Unexpected recovery inventory")
    before={cid:identity(cid) for cid in allids}
    for n,v in old.items():
        need(before[v[0]]==("/"+n,v[1],False,v[2],sorted(json.dumps(m,sort_keys=True) for m in v[3])),"Historical container changed")
    appnames=("backend","websocket","frontend")
    commands={"backend":["start.sh"],"websocket":["node",BENCH+"/apps/frappe/socketio.js"],"frontend":["nginx-entrypoint.sh"]}
    envs={"backend":["GUNICORN_WORKERS=2","GUNICORN_THREADS=4"],"websocket":[],
          "frontend":["BACKEND=phase1-backend:8000","SOCKETIO=phase1-websocket:9000","FRAPPE_SITE_NAME_HEADER=ccpcerp.local"]}
    mounts={(P+"-sites",BENCH+"/sites",True,"volume"),(P+"-logs",BENCH+"/logs",True,"volume")}
    def appcheck(cid,n,image,running,name):
        o=obj("inspect",cid)
        c=o["Config"];h=o["HostConfig"];ep=o["NetworkSettings"]["Networks"].get(NET,{})
        need(o["Id"]==cid and o["Name"]=="/"+name and o["Image"]==image
             and o["State"]["Running"]==running and h["RestartPolicy"]["Name"]=="no"
             and not h["Privileged"] and not h.get("PortBindings")
             and set(o["NetworkSettings"]["Networks"])=={NET}
             and c["Entrypoint"]==["/usr/local/bin/entrypoint.sh"] and c["Cmd"]==commands[n]
             and c["User"]=="1000:1000" and c["WorkingDir"]==BENCH and set(envs[n])<=set(c["Env"])
             and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}==mounts,
             "Unexpected application runtime configuration")
        need("phase1-"+n in (ep.get("Aliases") or []),"Unexpected application alias")
        if n=="frontend":
            need((ep.get("IPAMConfig") or {}).get("IPv4Address")=="172.24.0.7"
                 and (not running or ep["IPAddress"]=="172.24.0.7"),"Unexpected frontend IP")
        return o
    original={n:appcheck(ids[n],n,BASE,n!="frontend",P+"-"+n) for n in appnames}
    need(original["frontend"]["State"]["ExitCode"]==137 and not original["frontend"]["State"]["OOMKilled"],"Unexpected frontend exit")
    addresses={"backend":"172.24.0.5","websocket":"172.24.0.6","frontend":"172.24.0.7"}
    for n in ("backend","websocket"):
        need(original[n]["NetworkSettings"]["Networks"][NET]["IPAddress"]==addresses[n],"Original application IP mismatch")
    for n in ("db","cache","queue","setup"):
        o=obj("inspect",ids[n]);h=o["HostConfig"]
        expected=DB if n=="db" else REDIS if n in ("cache","queue") else BASE
        want={(P+"-db","/var/lib/mysql",True,"volume")} if n=="db" else {(P+"-"+n,"/data",True,"volume")} if n in ("cache","queue") else mounts
        need(o["Name"]=="/"+P+"-"+n and o["Image"]==expected and o["State"]["Running"]==(n!="setup")
             and h["RestartPolicy"]["Name"]=="no" and not h["Privileged"] and not h.get("PortBindings")
             and set(o["NetworkSettings"]["Networks"])=={NET}
             and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}==want,"Recovered service changed")
    def inventory(kind):
        return {n:obj(kind,"inspect",n) for n in docker(kind,"ls","-q").decode().split()}
    networks=inventory("network")
    volumes=inventory("volume")
    net=obj("network","inspect",NET)
    # Pin the observed isolated network, and permit only the two documented
    # runtime IPAM counter values to vary. All other inspect fields remain exact.
    need(net["Id"]=="f8e099f62fc1fe4d860194f9c50640d4527e202ff179e4c23d0c83abea7494aa"
         and net["Name"]==NET and net["Scope"]=="local" and net["Internal"] and net["Driver"]=="bridge"
         and net["EnableIPv4"] and not net["EnableIPv6"] and not net["Ingress"]
         and not net["Attachable"] and not net["ConfigOnly"] and net["ConfigFrom"]=={"Network":""}
         and net["Options"]=={"com.docker.network.bridge.name":"br-ccpcequip"}
         and net["Labels"]=={"ccpc.restore":P}
         and net["IPAM"]=={"Driver":"default","Options":{},"Config":[{"Subnet":"172.24.0.0/24","Gateway":"172.24.0.1"}]}
         and set(net["Containers"])=={ids[n] for n in names if n not in ("setup","frontend")},"Unexpected network admission")
    def stable_network(o):
        status=o.get("Status",{})
        need(set(status)=={"IPAM"} and set(status["IPAM"])=={"Subnets"} and set(status["IPAM"]["Subnets"])=={"172.24.0.0/24"},"Unexpected network status shape")
        counters=status["IPAM"]["Subnets"]["172.24.0.0/24"]
        need(set(counters)=={"IPsInUse","DynamicIPsAvailable"}
             and all(type(v) is int and 0<=v<=256 for v in counters.values()),"Invalid IPAM counters")
        return {k:v for k,v in o.items() if k not in ("Containers","Status")}
    network_static=stable_network(net)
    initial_endpoints=net["Containers"]
    expected_endpoints={ids[n]:(P+"-"+n,"172.24.0."+str(i)+"/24") for n,i in (("db",2),("cache",3),("queue",4),("backend",5),("websocket",6))}
    for cid,(name,ip) in expected_endpoints.items():
        e=initial_endpoints[cid]
        need(e["Name"]==name and e["IPv4Address"]==ip and e["IPv6Address"]=="","Unexpected initial endpoint")
    new={}
    def check_inventory(expected,active):
        guard()
        need(set(docker("ps","-aq","--no-trunc").decode().split())==expected
             and set(docker("ps","-q","--no-trunc").decode().split())==active,"Container membership changed")
        need(inventory("volume")==volumes,"Volume metadata changed")
        current=inventory("network")
        need(set(current)==set(networks),"Network inventory changed")
        for k,o in current.items():
            if o["Name"]!=NET:
                need(o==networks[k],"Historical network changed")
            else:
                need(stable_network(o)==network_static and set(o["Containers"])==active,"Active network configuration or membership changed")
                for cid,e in o["Containers"].items():
                    if cid in initial_endpoints:
                        need(e==initial_endpoints[cid],"Retained endpoint changed")
                    else:
                        matches=[n for n,v in new.items() if v==cid]
                        need(len(matches)==1,"Unrecognized replacement endpoint")
                        n=matches[0]
                        need(e["Name"]==NAME+"-"+n and e["IPv4Address"]==addresses[n]+"/24"
                             and e["IPv6Address"]=="","Replacement endpoint mismatch")
                        ep=obj("inspect",cid)["NetworkSettings"]["Networks"][NET]
                        need(e["EndpointID"]==ep["EndpointID"] and e["MacAddress"]==ep["MacAddress"],"Replacement endpoint identity mismatch")
        need(all(identity(i)==before[i] for i in allids-set(ids[n] for n in appnames)),"Existing data or historical container changed")
    active={ids[n] for n in names if n not in ("setup","frontend")}
    check_inventory(allids,active)
    db=ids["db"]
    def sql(data):
        return docker("exec","-i",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --protocol=socket -uroot -N -B',data=data)
    schemas=set(sql(b"SHOW DATABASES;").decode().split())-{"information_schema","mysql","performance_schema","sys"}
    need(len(schemas)==1 and re.fullmatch("[A-Za-z0-9_]{1,64}",next(iter(schemas))),"Unexpected guest schema")
    schema=next(iter(schemas))
    def quiet():
        need(sql(b"SELECT @@event_scheduler;").strip()==b"OFF","Database events enabled")
        need(sql(b"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND NOT IN ('Sleep','Daemon');").strip()==b"0","Guest DB active")
    def dump():
        quiet()
        data=docker("exec",db,"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers --databases "$1"',"sh",schema,timeout=300)
        footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",data)
        need(footer is not None and 0<len(data)<=128*1024**2,"Incomplete checkpoint")
        return data,data[:footer.start()]
    # Reuse the accepted post-metadata checkpoint, never replace it.
    cp=json.loads(receipt(PARTIAL/"baseline.json"))
    path=PARTIAL/"before.sql.gz"
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==0
         and stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=128*1024**2,"Unsafe prior checkpoint")
    with gzip.open(path,"rb") as f:
        prior=f.read(128*1024**2+1)
    footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",prior)
    need(0<len(prior)<=128*1024**2 and footer is not None and hashlib.sha256(prior).hexdigest()==cp["sha256"],"Prior checkpoint mismatch")
    baseline=prior[:footer.start()]
    need(hashlib.sha256(baseline).hexdigest()==cp["normalized"] and dump()[1]==baseline,"Post-metadata SQL changed")
    check_inventory(allids,active)
    WORK.mkdir(mode=0o700)
    private(WORK)
    write(WORK/"baseline.json",json.dumps(cp,sort_keys=True).encode())
    write(WORK/"network-before.json",json.dumps(networks,sort_keys=True).encode())
    write(WORK/"old-app-ids.json",json.dumps({n:ids[n] for n in appnames},sort_keys=True).encode())
    print("PASS: Exact partial frontend stop and unchanged post-metadata SQL checkpoint",flush=True)
    print("PASS: Exact isolated network and five retained endpoint identities",flush=True)
    def probe(cid):
        q=subprocess.run(D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites","--env","FRAPPE_STREAM_LOGGING=1",
                          cid,BENCH+"/env/bin/python","-B","-",schema,
                          obj("inspect",db)["NetworkSettings"]["Networks"][NET]["IPAddress"]),
                         input=PROBE.encode(),capture_output=True,timeout=120)
        write(WORK/"native-probe.log",q.stdout+b"\n"+q.stderr)
        for line in q.stdout.decode(errors="replace").splitlines():
            if re.fullmatch(r"PASS: [A-Za-z0-9 ,/()_-]+|STOP: [A-Za-z0-9 ,/()_-]+",line):
                print(line,flush=True)
        need(q.returncode==0 and b"PASS: Native candidate importer authorization smoke" in q.stdout,"Native candidate probe failed")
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
        raise RuntimeError("Candidate HTTP readiness timeout")
    # Frontend was already stopped; stop only the remaining two old apps.
    for n in ("websocket","backend"):
        check_inventory(allids,active)
        appcheck(ids[n],n,BASE,True,P+"-"+n)
        write(WORK/("stop-"+n+".attempt"),(ids[n]+"\n").encode())
        docker("stop","--time","20",ids[n],timeout=45)
        active.remove(ids[n])
        appcheck(ids[n],n,BASE,False,P+"-"+n)
    check_inventory(allids,active)
    print("PASS: Three original application containers stopped and retained",flush=True)
    for n in appnames:
        opts=["--user","1000:1000","--workdir",BENCH,
              "--mount","type=volume,src="+P+"-sites,dst="+BENCH+"/sites",
              "--mount","type=volume,src="+P+"-logs,dst="+BENCH+"/logs",
              "--entrypoint","/usr/local/bin/entrypoint.sh"]
        # Retain the original three guest IPs, avoiding allocation conflicts
        # while preserving the frontend address and internal aliases.
        opts+=["--ip",addresses[n]]
        for e in envs[n]:
            opts+=["--env",e]
        name=NAME+"-"+n
        cid=docker("create","--pull=never","--restart=no","--name",name,"--network",NET,
                   "--network-alias","phase1-"+n,"--label","ccpc.rehearsal="+NAME,*opts,IMAGE,*commands[n]).decode().strip()
        need(re.fullmatch("[0-9a-f]{64}",cid) and cid not in allids|set(new.values()),"Unexpected replacement ID")
        new[n]=cid
        write(WORK/(n+".id"),(cid+"\n").encode())
        o=appcheck(cid,n,IMAGE,False,name)
        need(sorted(o["Config"]["Env"])==sorted(original[n]["Config"]["Env"]),"Inherited application environment changed")
        need((o["NetworkSettings"]["Networks"][NET].get("IPAMConfig") or {}).get("IPv4Address")==addresses[n],"Replacement IP mismatch")
        check_inventory(allids|set(new.values()),active)
        docker("start",cid)
        active.add(cid)
        o=appcheck(cid,n,IMAGE,True,name)
        need(o["NetworkSettings"]["Networks"][NET]["IPAddress"]==addresses[n],"Replacement running IP mismatch")
        check_inventory(allids|set(new.values()),active)
    ready()
    for n in appnames:
        appcheck(new[n],n,IMAGE,True,NAME+"-"+n)
    print("PASS: Exact candidate backend websocket frontend and internal HTTP ping",flush=True)
    # Verify the websocket transport, not just the container state.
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
    print("PASS: Native websocket polling handshake",flush=True)
    probe(new["backend"])
    need(dump()[1]==baseline,"Database changed during candidate runtime smoke")
    check_inventory(allids|set(new.values()),active)
    for n in appnames:
        appcheck(ids[n],n,BASE,False,P+"-"+n)
        appcheck(new[n],n,IMAGE,True,NAME+"-"+n)
        need(obj("inspect",ids[n])["State"]["StartedAt"]==before[ids[n]][3],"Original app restarted")
    need(hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Recovery archive changed")
    write(WORK/"PASS",b"isolated candidate runtime and native importer authorization verified\n")
    print("PASS: Entire post-metadata SQL baseline unchanged and all 29 prior containers retained",flush=True)
    print("HOLD: Candidate running in offline guest only no production deployment or import",flush=True)

PROBE=r"""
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
         and c.pause_scheduler==c.disable_scheduler==1 and not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Wrong guest configuration")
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

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if type(e) is RuntimeError else type(e).__name__,flush=True)
        print("HOLD: Preserve old and new containers and checkpoint no blind retry",flush=True)
        sys.exit(1)
