#!/usr/bin/env python3
"""Approved isolated managed backup restoration; preserve all old lab objects."""
import base64
import gzip
import hashlib
import http.client
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time

APPROVAL = "owner-approved-equipment-isolated-recovery-2026-12-28"
RUN = "4a049a62e9424365bd3103e6f43c3ff7"
ARCHIVE = Path("/var/lib/ccpc-recovery-managed-" + RUN + "-media/managed-backup.tar")
SHA = "22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101"
MANIFEST = "eda1129592bb50e26265f7a54cd69040f81253d78f1690c5cb902a5458ef16f6"
TARGET = "4e5ca17e4bf1860a5da12435526a683ba24318e04af83f6d07af46ff3d593472"
RELEASE = "8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"
P = "ccpc-equipment-4a049a62"
WORK = Path("/var/lib/" + P)
NET = P + "-internal"
BRIDGE = "br-ccpcequip"
SUBNET = "172.24.0.0/24"
FRONT = "172.24.0.7"
BENCH = "/home/frappe/frappe-bench"
SITE = "ccpcerp.local"
D = ("docker", "--host", "unix:///var/run/docker.sock")
APP = "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
DB = "sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"
REDIS = "sha256:55563f45704d59e891b6aa643014bb6b562abf21909a44b3b297502415b68e29"
OLD = {p+"-"+n for p in ("ccpc-lifecycle-7a06c","ccpc-managed-7c06") for n in ("frontend","websocket","backend","setup","queue","cache","db")} | {
    "ccpc-rollback-proof-mariadb-20261203","ccpc-recovery-redis-queue","ccpc-recovery-redis-cache","ccpc-recovery-mariadb"}
FILES = {"database.sql.gz","public-files.tar","private-files.tar","site-config.json","recovery.json"}
MEMBERS = FILES | {"manifest.json","COMPLETE"}
COUNTS = ("Company","Department","Warehouse","Account","Item","Stock Entry","Stock Ledger Entry","GL Entry","Purchase Invoice","Sales Invoice","File","Equipment Registry")
MAX_SQL = 512*1024**2
MAX_FILES = 256*1024**2


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def json_unique(b):
    def pairs(items):
        d = {}
        for k,v in items:
            need(k not in d, "Duplicate JSON key")
            d[k] = v
        return d
    return json.loads(b, object_pairs_hook=pairs)


def private(path):
    s = path.lstat()
    need(path.resolve() == path and stat.S_ISDIR(s.st_mode) and s.st_uid == 0
         and stat.S_IMODE(s.st_mode) == 0o700, "Unsafe private directory")


def write(path, b):
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())


def archive_bytes():
    private(ARCHIVE.parent)
    with os.fdopen(os.open(ARCHIVE, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode)==0o600
             and s.st_size==1259520,"Wrong archive identity")
        b = f.read(1259521)
    need(len(b)==1259520 and sha(b)==SHA,"Original archive mismatch")
    return b


def members(b):
    result = {}
    with tarfile.open(fileobj=io.BytesIO(b),mode="r:") as t:
        for m in t:
            need(m.name in MEMBERS and m.name not in result and m.isfile() and not m.issparse()
                 and 0<m.size<=len(b),"Unsafe transfer member")
            data = t.extractfile(m).read(m.size+1)
            need(len(data)==m.size,"Truncated member")
            result[m.name]=data
    need(set(result)==MEMBERS,"Missing transfer members")
    return result


def attachment_inventory(b):
    result={}
    total=0
    with tarfile.open(fileobj=io.BytesIO(b),mode="r:") as t:
        for m in t:
            parts=m.name.split("/")
            need(len(result)<100000 and parts[0]=="files" and m.name not in result
                 and all(p not in ("",".","..") and "\\" not in p
                         and not any(ord(c)<32 or ord(c)==127 for c in p) for p in parts)
                 and not m.issparse() and (m.isdir() or m.isfile()),"Unsafe attachment")
            if m.isdir():
                need(m.size==0,"Unexpected directory data")
                result[m.name]=None
            else:
                need(0<=m.size<=MAX_FILES-total,"Attachment size limit")
                data=t.extractfile(m).read(m.size+1)
                need(len(data)==m.size,"Truncated attachment")
                result[m.name]=data
                total+=m.size
    need("files" in result and result["files"] is None,"Missing attachment root")
    for name in result:
        if name!="files":
            parent=name.rsplit("/",1)[0]
            need(parent in result and result[parent] is None,"Invalid attachment parent")
    return result


def validate(b):
    a=members(b)
    need(sha(a["manifest.json"])==MANIFEST and a["COMPLETE"]==(MANIFEST+"\n").encode(),"Manifest receipt mismatch")
    m=json_unique(a["manifest.json"])
    need(m["schema"]==1 and m["site"]==SITE and m["target"]==TARGET and m["run_id"]==RUN
         and m["class"]=="daily" and m["captured_at"]=="2026-12-28T09:31:08.074363+00:00"
         and set(m["files"])==FILES,"Wrong backup metadata")
    for n in FILES:
        need(m["files"][n]=={"bytes":len(a[n]),"sha256":sha(a[n])},"Artifact receipt mismatch")
    cfg=json_unique(a["site-config.json"])
    rec=json_unique(a["recovery.json"])
    enrolled=rec["enrolled_record"]
    need(rec["target"]==TARGET and rec["maintenance_run"]=="dec28028e9c44743b33d44aef21a1180"
         and sha((json.dumps(enrolled,sort_keys=True,allow_nan=False)+"\n").encode())==TARGET
         and enrolled["release"]==RELEASE and enrolled["site"]==SITE,"Wrong enrolled record")
    common,site=cfg["common"],cfg["site"]
    need(set(cfg)=={"common","site"} and sha(json.dumps([common,site],sort_keys=True).encode())==enrolled["config_sha256"],"Config receipt mismatch")
    effective=dict(common,**site)
    schema=effective["db_name"]
    key=site["encryption_key"]
    need(re.fullmatch(r"[A-Za-z0-9_]{1,64}",schema) and schema.lower() not in ("mysql","sys","information_schema","performance_schema")
         and schema==enrolled["database"] and effective["db_type"]=="mariadb","Wrong schema")
    need(re.fullmatch(r"[A-Za-z0-9_-]{43}=",key) and len(base64.urlsafe_b64decode(key))==32,"Wrong encryption key")
    with gzip.GzipFile(fileobj=io.BytesIO(a["database.sql.gz"])) as f:
        sql=f.read(MAX_SQL+1)
    need(len(sql)==12025291 and re.search(rb"(?m)^USE `"+schema.encode()+rb"`;",sql),"Wrong dump schema")
    need(re.search(rb"(?m)^-- Dump completed on ",sql),"Incomplete native dump")
    attachments={k:attachment_inventory(a[k+"-files.tar"]) for k in ("public","private")}
    need([len(v) for v in attachments["private"].values() if v is not None]==[16501]
         and not any(v is not None for v in attachments["public"].values()),"Attachment receipt mismatch")
    return schema,key,sql,attachments


def docker(*args, data=None, timeout=90):
    p=subprocess.run(D+args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode:
        # Save potentially sensitive diagnostic output locally, never to chat.
        if WORK.is_dir():
            write(WORK/("failure-"+secrets.token_hex(6)+".log"),p.stdout+b"\n"+p.stderr)
        raise RuntimeError("Docker operation failed: "+args[0])
    return p.stdout


def obj(*args):
    return json.loads(docker(*args))[0]


def inspect(cid):
    return obj("inspect",cid)


def old_state():
    rows={}
    for n in sorted(OLD):
        o=inspect(n)
        need(o["Name"]=="/"+n and not o["State"]["Running"],"Old recovery container not stopped")
        rows[n]=(o["Id"],o["Image"],o["State"]["StartedAt"],o["Mounts"])
    return rows


def isolation():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpc-restore" and socket.gethostname()=="ccpc-recovery"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip()=="CCPC-PROD-REHEARSAL-20261202","Wrong isolated guest")
    for family in ("-4","-6"):
        need(not json.loads(subprocess.check_output(["ip",family,"-j","route","show","default"],timeout=10)),"Default route exists")
    for l in json.loads(subprocess.check_output(["ip","-j","-d","link","show"],timeout=10)):
        n=l["ifname"]
        k=l.get("linkinfo",{}).get("info_kind")
        need(n=="lo" or (n in ("br-ccpclife","br-ccpc7c06",BRIDGE) and k=="bridge")
             or (k=="veth" and (Path("/sys/class/net")/n/"master").resolve().name in ("br-ccpclife","br-ccpc7c06",BRIDGE)),"Unexpected interface")
    need(docker("info","--format","{{.Name}} | {{.DockerRootDir}}").strip()==b"ccpc-recovery | /var/lib/ccpc-recovery-docker","Wrong Docker daemon")


def wait(fn,label,seconds=120):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if fn():
            return
        time.sleep(2)
    raise RuntimeError(label+" readiness timeout")


def main():
    need(sys.argv[1:]==[APPROVAL],"Wrong approved restore scope")
    isolation()
    old=old_state()
    need(len(old)==18,"Wrong historical container count")
    old_ids={v[0] for v in old.values()}
    need(set(docker("ps","-aq","--no-trunc").decode().split())==old_ids,"Unexpected container inventory")
    need(not os.path.lexists(WORK),"Prior restore exists; preserve")
    need(shutil.disk_usage("/").free>=10*1024**3,"Insufficient storage")
    for image in (APP,DB,REDIS):
        o=obj("image","inspect",image)
        need(o["Id"]==image and o["Architecture"]=="amd64" and o["Os"]=="linux","Pinned image absent")
    need(not any(n.startswith(P) for n in docker("volume","ls","-q").decode().split()),"Prior restore volume exists")
    old_networks={}
    for i in docker("network","ls","-q").decode().split():
        o=obj("network","inspect",i)
        old_networks[o["Name"]]=o
        need(o["Name"]!=NET,"Prior restore network exists")
        for ip in o["IPAM"].get("Config") or []:
            if ip.get("Subnet"):
                s=ipaddress.ip_network(ip["Subnet"])
                need(s.version!=4 or not s.overlaps(ipaddress.ip_network(SUBNET)),"Restore subnet overlaps")
    need(set(old_networks)=={"host","none","ccpc-lifecycle-7a06c-internal","ccpc-managed-7c06-internal"},"Unexpected historical network inventory")
    for name,subnet in (("ccpc-lifecycle-7a06c-internal","172.22.0.0/16"),("ccpc-managed-7c06-internal","172.23.0.0/24")):
        o=old_networks[name]
        need(o["Internal"] and {x["Subnet"] for x in o["IPAM"]["Config"]}=={subnet} and not o["Containers"],"Historical internal network mismatch")
    old_volumes={n:obj("volume","inspect",n) for n in docker("volume","ls","-q").decode().split()}
    schema,key,sql,attachments=validate(archive_bytes())
    print("PASS: Exact offline Docker images, 18 stopped prior containers and historical networks",flush=True)
    print("PASS: Exact backup manifest, native SQL, archived key and attachments",flush=True)
    os.umask(0o077)
    WORK.mkdir(mode=0o700)
    private(WORK)
    write(WORK/"before.json",json.dumps(old,sort_keys=True).encode())
    net=docker("network","create","--internal","--subnet",SUBNET,"--opt","com.docker.network.bridge.name="+BRIDGE,
               "--label","ccpc.restore="+P,NET).decode().strip()
    for v in ("db","cache","queue","sites","logs"):
        need(docker("volume","create","--label","ccpc.restore="+P,P+"-"+v).decode().strip()==P+"-"+v,"Volume create failed")
    ids={}
    mounts=["--user","1000:1000","--workdir",BENCH,"--mount","type=volume,src="+P+"-sites,dst="+BENCH+"/sites",
            "--mount","type=volume,src="+P+"-logs,dst="+BENCH+"/logs"]
    def create(n,image,opts,cmd):
        cid=docker("create","--pull=never","--restart","no","--name",P+"-"+n,"--network",NET,
                   "--network-alias","phase1-"+n,"--label","ccpc.restore="+P,*opts,image,*cmd).decode().strip()
        need(re.fullmatch("[0-9a-f]{64}",cid) and cid not in old_ids and cid not in ids.values(),"New ID mismatch")
        ids[n]=cid
        write(WORK/(n+".id"),(cid+"\n").encode())
        check(n)
        return cid
    def check(n):
        o=inspect(ids[n])
        expected=DB if n=="db" else REDIS if n in ("cache","queue") else APP
        want={("db", "/var/lib/mysql")} if n=="db" else {(n,"/data")} if n in ("cache","queue") else {("sites",BENCH+"/sites"),("logs",BENCH+"/logs")}
        need(o["Image"]==expected and o["Id"]==ids[n] and o["Name"]=="/"+P+"-"+n
             and o["Config"]["Labels"]["ccpc.restore"]==P and not o["HostConfig"]["Privileged"]
             and not o["HostConfig"].get("PortBindings") and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
             and set(o["NetworkSettings"]["Networks"])=={NET}
             and {(m.get("Name"),m["Destination"]) for m in o["Mounts"]}=={(P+"-"+v,d) for v,d in want}
             and all(m["Type"]=="volume" and m["RW"] for m in o["Mounts"]),"Unexpected new container configuration")
        if n=="frontend":
            endpoint=o["NetworkSettings"]["Networks"][NET]
            need((endpoint.get("IPAMConfig") or {}).get("IPv4Address")==FRONT and (not o["State"]["Running"] or endpoint["IPAddress"]==FRONT),"Frontend endpoint mismatch")
        return o
    def guard():
        isolation()
        need(old_state()==old,"Preserved recovery container changed")
        need(all(obj("network","inspect",o["Id"])==o for o in old_networks.values()),"Preserved network changed")
        need(all(obj("volume","inspect",n)==o for n,o in old_volumes.items()),"Preserved volume metadata changed")
        need(set(docker("volume","ls","-q").decode().split())==set(old_volumes)|{P+"-"+n for n in ("db","cache","queue","sites","logs")},"Volume inventory changed")
        need(set(docker("ps","-aq","--no-trunc").decode().split())==old_ids|set(ids.values()),"Container inventory changed")
        n=obj("network","inspect",net)
        need(n["Internal"] and n["Name"]==NET and set(n["Containers"])=={cid for name,cid in ids.items() if check(name)["State"]["Running"]},"Network membership mismatch")
    rootpw=secrets.token_hex(32)
    dbpw=secrets.token_hex(32)
    env=WORK/"db.env"
    write(env,("MARIADB_ROOT_PASSWORD="+rootpw+"\nMARIADB_ROOT_HOST=localhost\n").encode())
    create("db",DB,["--mount","type=volume,src="+P+"-db,dst=/var/lib/mysql","--env-file",str(env)],
           ["--event-scheduler=OFF","--character-set-server=utf8mb4","--collation-server=utf8mb4_unicode_ci"])
    for n in ("cache","queue"):
        create(n,REDIS,["--mount", "type=volume,src="+P+"-"+n+",dst=/data"],[])
    for n in ("db","cache","queue"):
        docker("start",ids[n])
    guard()
    def sqlroot(data):
        return docker("exec","-i",ids["db"],"sh","-ec",'export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; exec mariadb --protocol=socket -uroot -N -B',data=data,timeout=600)
    def dbready():
        p=subprocess.run(D+("exec",ids["db"],"sh","-ec",'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" mariadb --protocol=socket -uroot -N -e "SELECT @@event_scheduler"'),capture_output=True,timeout=10)
        if p.returncode!=0 or p.stdout.strip()!=b"OFF":
            return False
        h=subprocess.run(D+("exec",ids["db"],"healthcheck.sh","--connect","--innodb_initialized"),capture_output=True,timeout=10)
        return h.returncode==0
    wait(dbready,"MariaDB")
    for n in ("cache","queue"):
        need(docker("exec",ids[n],"redis-cli","PING").strip()==b"PONG","Redis unavailable")
    need(set(sqlroot(b"SHOW DATABASES;").decode().split())=={"information_schema","mysql","performance_schema","sys"},"New DB instance not empty")
    guard()
    sqlroot(sql)
    need(set(sqlroot(b"SHOW DATABASES;").decode().split())=={"information_schema","mysql","performance_schema","sys",schema},"Unexpected restored schemas")
    need(sqlroot(b"SELECT @@event_scheduler;").strip()==b"OFF","DB events enabled after import")
    sqlroot(("CREATE USER '"+schema+"'@'%' IDENTIFIED BY '"+dbpw+"'; GRANT ALL PRIVILEGES ON `"+schema+"`.* TO '"+schema+"'@'%';").encode())
    count_sql=";".join("SELECT '"+n+"',COUNT(*) FROM `"+schema+"`.`tab"+n+"`" for n in COUNTS)+";"
    counts={n:int(v) for n,v in (l.split("\t") for l in sqlroot(count_sql.encode()).decode().splitlines())}
    need(set(counts)==set(COUNTS) and counts["Company"]>0 and counts["Account"]>0,"Unexpected restored counts")
    write(WORK/"counts.json",json.dumps(counts,sort_keys=True).encode())
    print("PASS: Actual native SQL restored into fresh dedicated MariaDB; counts",json.dumps(counts,sort_keys=True),flush=True)
    # Construct fresh site files; do not copy archived production connection settings.
    common={"db_host":"phase1-db","db_port":3306,"redis_cache":"redis://phase1-cache:6379","redis_queue":"redis://phase1-queue:6379",
            "redis_socketio":"redis://phase1-queue:6379","socketio_port":9000,"pause_scheduler":1,"disable_scheduler":1,"maintenance_mode":0}
    cfg={"db_name":schema,"db_password":dbpw,"db_type":"mariadb","encryption_key":key,
         "pause_scheduler":1,"disable_scheduler":1,"maintenance_mode":0}
    # Build a controlled tar with numeric UID/GID 1000, no archive-supplied modes/links.
    out=io.BytesIO()
    expected_files={}
    with tarfile.open(fileobj=out,mode="w") as t:
        def add(n,b=None):
            m=tarfile.TarInfo(n); m.uid=m.gid=1000
            if b is None:
                m.type=tarfile.DIRTYPE; m.mode=0o700; t.addfile(m)
            else:
                m.size=len(b); m.mode=0o600; t.addfile(m,io.BytesIO(b))
                expected_files[n]=sha(b)
        add("common_site_config.json",json.dumps(common).encode())
        add("apps.txt",b"frappe\nerpnext\nccpcerp\n")
        add(SITE)
        add(SITE+"/site_config.json",json.dumps(cfg).encode())
        add(SITE+"/logs")
        for kind,files in attachments.items():
            add(SITE+"/"+kind)
            for name,b in sorted(files.items(),key=lambda x:(x[0].count("/"),x[0])):
                add(SITE+"/"+kind+"/"+name,b)
    # Run one setup helper with only the new sites/logs mounts; extract via stdin.
    create("setup",APP,mounts+["--entrypoint","/bin/bash","-i"],["-ec","test ! -e sites/ccpcerp.local; tar -xf - -C sites; test -f sites/ccpcerp.local/site_config.json"])
    guard()
    docker("start","-ai",ids["setup"],data=out.getvalue(),timeout=120)
    need(check("setup")["State"]["ExitCode"]==0,"Site setup failed")
    guard()
    commands={"backend":["start.sh"],"websocket":["node",BENCH+"/apps/frappe/socketio.js"],"frontend":["nginx-entrypoint.sh"]}
    envs={"backend":["GUNICORN_WORKERS=2","GUNICORN_THREADS=4"],"websocket":[],"frontend":["BACKEND=phase1-backend:8000","SOCKETIO=phase1-websocket:9000","FRAPPE_SITE_NAME_HEADER="+SITE]}
    for n in commands:
        opts=mounts+["--entrypoint","/usr/local/bin/entrypoint.sh"]
        if n=="frontend":
            opts+=["--ip",FRONT]
        for e in envs[n]:
            opts+=["-e",e]
        create(n,APP,opts,commands[n])
        docker("start",ids[n])
        guard()
    # Verify every restored site file before application-level checks.
    for n,h in expected_files.items():
        result=docker("exec",ids["backend"],"sha256sum",BENCH+"/sites/"+n).decode().split()[0]
        need(result==h,"Restored site file mismatch")
    print("PASS: Restored site config and attachment byte checks",flush=True)
    def ping():
        conn=http.client.HTTPConnection(FRONT,8080,timeout=4)
        try:
            conn.request("GET","/api/method/ping",headers={"Host":SITE})
            res=conn.getresponse()
            return res.status==200 and json.loads(res.read(65536)).get("message")=="pong"
        except (OSError,ValueError,http.client.HTTPException):
            return False
        finally:
            conn.close()
    wait(ping,"ERPNext HTTP")
    apps=docker("exec",ids["backend"],"bench","--site",SITE,"list-apps",timeout=90).decode()
    need(all(re.search(r"(?m)^\s*"+n+r"\s",apps) for n in ("frappe","erpnext","ccpcerp")),"Installed app set mismatch")
    # Ping alone is not a database health check; Frappe list-apps and SQL prove connectivity.
    guard()
    need(sqlroot(b"SELECT @@event_scheduler;").strip()==b"OFF","DB events enabled")
    need({n:int(v) for n,v in (l.split("\t") for l in sqlroot(count_sql.encode()).decode().splitlines())}==counts,"Restored counts changed during smoke test")
    need(sha(archive_bytes())==SHA,"Original archive changed")
    write(WORK/"PASS",b"verified isolated restore and application smoke test\n")
    print("PASS: Installed apps, ERPNext HTTP and restored record counts; 18 old containers and historical network/volume metadata unchanged",flush=True)
    print("HOLD: Isolated smoke test only; no workers, scheduler, production action or migration",flush=True)


if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        # Only emit fixed diagnostic labels, never raw SQL, paths or credentials.
        print("STOP:",str(e) if type(e) is RuntimeError else type(e).__name__,flush=True)
        print("HOLD: Preserve all new and old recovery objects; no blind retry",flush=True)
        raise SystemExit(1)
