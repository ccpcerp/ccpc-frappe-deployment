"""Fresh private Stage A billing lab, from the reviewed main-site SQL snapshot.

Creates new isolated resources only; preserves the source and all old labs.
No live DB connection, migration, financial posting, worker or web process.
Run as the DEVELOPMENT operator with local Docker access, never production.
Partial failure retains new resources and private logs for inspection.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import time

D = ("docker", "--host", "unix:///var/run/docker.sock")
HOME = Path("/home/gani")
SNAP = HOME / ".ccpc-billing-snapshot-y0xwmfa4"
OLD = HOME / ".ccpc-phase3-rehearsal.88Px0PTQ" / "bench"
OLD_APP = "ccpc-phase3-lab-frappe-88px0ptq"
LIVE = "frappe_docker_devcontainer-"
BENCH = "/workspace/development/frappe-bench"
PIN = "cf03e734be2b307249a0a15bd85a088f3d7b9777"
STAGE_BLOB = "0eb5c0b74cb396bee422fec6c6fd0ab169f17aa6"
SITE = "development.localhost"
APP_IMAGE = "sha256:58db4c81ad96bfa10f37b2cac2f507cd42258db872f5f321875f2438c96953f7"
DB_IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
REDIS_IMAGE = "sha256:9d317178eceac8454a2284a9e6df2466b93c745529947f0cd42a0fa9609d7005"
FILES = ("database.sql", "common_site_config.json", "site_config.json")
PAIR = [["Cagayan Corn Products Corporation", "Ricor Mills Corporation"]]
AUTH = 'export MYSQL_PWD="$(cat /run/secrets/ccpc-root)"; exec mariadb --protocol=socket -uroot --binary-mode --local-infile=0 -N'
class Stop(RuntimeError):
    pass

def need(ok, msg):
    if not ok:
        raise Stop(msg)

def run(*args, data=None, timeout=30, label=None):
    p = subprocess.run(D+args,input=data,capture_output=True,timeout=timeout)
    need(p.returncode==0,label or "Docker "+args[0]+" failed")
    return p.stdout.decode().strip()

def inspect(name):
    return json.loads(run("inspect",name))[0]

def hashfile(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def private(path, directory=False):
    st=path.lstat()
    need(path.resolve()==path and st.st_uid==os.getuid() and not st.st_mode&0o077
         and (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink==1),
         "Unsafe private snapshot path")

def load_snapshot():
    private(SNAP, True)
    for n in (*FILES,"COMPLETE.json","SHA256SUMS"):
        private(SNAP/n)
    rec=json.loads((SNAP/"COMPLETE.json").read_text())
    need(rec["schema"]==1 and rec["site"]==SITE and rec["app_commit"]==PIN
         and rec["dump"]=="lock-all-tables" and set(rec["files"])==set(FILES),
         "Snapshot receipt mismatch")
    need(all(hashfile(SNAP/n)==rec["files"][n] for n in FILES),"Snapshot checksum mismatch")
    common=json.loads((SNAP/FILES[1]).read_text())
    site=json.loads((SNAP/FILES[2]).read_text())
    conf=dict(common,**site)
    schema=conf["db_name"]
    need(type(schema) is str and re.fullmatch("[A-Za-z0-9_]{1,64}",schema)
         and schema.lower() not in ("mysql","sys","information_schema","performance_schema"),
         "Invalid site schema")
    need(conf.get("db_type")=="mariadb" and conf.get("db_host")=="mariadb"
         and not conf.get("db_socket") and int(conf.get("db_port",3306))==3306,
         "Snapshot endpoint mismatch")
    need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
         {"ccpc_intercompany_ui_review_pairs":PAIR}, "Unexpected billing scope")
    # Frappe creates its encryption key lazily on first reversible encryption.
    # A missing key is only admissible after the isolated restored __Auth check.
    if "encryption_key" in conf:
        need(type(conf["encryption_key"]) is str and bool(conf["encryption_key"].strip()),
             "Invalid configured encryption key")
    # Reject configuration extensions/replica/SSL before constructing the new
    # endpoint. Preserve business settings; never follow external DB routes.
    for key in ("extra_config","replica_host","different_credentials_for_replica",
                "db_ssl_ca","db_ssl_cert","db_ssl_key"):
        need(not conf.get(key),"Unsupported external connection configuration")
    return rec,common,site,schema

def check_encryption_scope(conf, encrypted_rows):
    need(type(encrypted_rows) is int and encrypted_rows >= 0, "Invalid encrypted credential count")
    if "encryption_key" in conf:
        need(type(conf["encryption_key"]) is str and bool(conf["encryption_key"].strip()),
             "Invalid configured encryption key")
        return "existing key preserved; decryption not tested"
    need(encrypted_rows == 0, "Missing original key with encrypted credentials; HOLD")
    return "no configured key and zero encrypted __Auth rows; Stage A only"


def clone_config(common, site, password):
    # Explicitly override both layers and remove old credential values.
    common=dict(common)
    site=dict(site)
    for k in ("db_name","db_user","db_password","db_socket","db_root_password",
              "root_password","redis_cache","redis_queue","redis_socketio"):
        common.pop(k,None)
    site.pop("db_socket",None)
    site.pop("db_root_password",None)
    site.pop("root_password",None)
    site.update(db_user="ccpc_billing_lab",db_password=password,
                db_host="mariadb",db_port=3306,db_type="mariadb",
                redis_cache="redis://redis-cache:6379",
                redis_queue="redis://redis-queue:6379",
                redis_socketio="redis://redis-queue:6379",
                pause_scheduler=1,disable_scheduler=1,maintenance_mode=1,
                mute_emails=1)
    common.update(db_host="mariadb",db_port=3306,db_type="mariadb",
                  redis_cache=site["redis_cache"],redis_queue=site["redis_queue"],
                  redis_socketio=site["redis_socketio"],pause_scheduler=1,
                  disable_scheduler=1,maintenance_mode=1,mute_emails=1)
    return common,site

def main():
    os.umask(0o077)
    need(socket.gethostname().split(".")[0]=="ccpcerpserver" and Path.home()==HOME
         and os.getuid()!=0,"Wrong host/operator")
    need(len(sys.argv)==2,"Supply reviewed Stage A source path")
    stage=Path(sys.argv[1]).read_bytes()
    need(hashlib.sha1(("blob "+str(len(stage))+"\0").encode()+stage).hexdigest()==STAGE_BLOB,
         "Stage A Git blob mismatch")
    compile(stage,"stage-a","exec")
    rec,common,site,schema=load_snapshot()
    current={n:inspect(LIVE+n) for n in ("frappe-1","mariadb-1","redis-cache-1","redis-queue-1")}
    live_ids={v["Id"] for v in current.values()}
    need(set(run("ps","-q","--no-trunc").splitlines())==live_ids,"Unexpected running containers")
    need(current["frappe-1"]["Id"]==rec["source_app"]
         and current["mariadb-1"]["Id"]==rec["source_db"],"Snapshot source identity changed")
    need(run("exec","--user","frappe","-w",BENCH,rec["source_app"],"git","-C","apps/ccpcerp","rev-parse","HEAD")==PIN,
         "Source application changed")
    old=inspect(OLD_APP)
    need(not old["State"]["Running"] and old["Image"]==APP_IMAGE
         and OLD.resolve()==OLD and OLD.is_dir(),"Old rehearsal source mismatch")
    need(any(m["Type"]=="bind" and m["Source"]==str(OLD) and m["Destination"]==BENCH
             for m in old["Mounts"]),"Old rehearsal Bench mount mismatch")
    for v in current.values():
        for m in v["Mounts"]:
            src=Path(m["Source"]).resolve()
            need(not (src==OLD or src in OLD.parents or OLD in src.parents),
                 "Live container shares rehearsal source")
    for image in (APP_IMAGE,DB_IMAGE,REDIS_IMAGE):
        need(run("image","inspect","--format","{{.Id}}",image)==image,"Pinned image unavailable")
    # A distinct fresh root is created only after all read-only guards.
    root=Path(tempfile.mkdtemp(prefix=".ccpc-billing-lab-",dir=HOME))
    print("PRIVATE LAB DIRECTORY:",root,flush=True)
    name="ccpc-billing-lab-"+root.name.rsplit("-",1)[1]
    net=name+"-net"
    volume=name+"-dbdata"
    bench=root/"bench"
    bench.mkdir()
    password=secrets.token_hex(32)
    (root/"root-password").write_text(secrets.token_hex(32)+"\n")
    c,s=clone_config(common,site,password)
    sites=bench/"sites"
    (sites/SITE).mkdir(parents=True)
    (sites/"common_site_config.json").write_text(json.dumps(c,indent=2)+"\n")
    (sites/SITE/"site_config.json").write_text(json.dumps(s,indent=2)+"\n")
    (bench/"stage-a.py").write_bytes(stage)
    # No old site configs, site files, backups, logs or SSH mounts copied.
    copy=(
        "set -eu; cp -a /source/apps /source/env /target/; "
        "cp -a /source/sites/apps.txt /target/sites/; "
        "if test -f /source/sites/apps.json; then cp -a /source/sites/apps.json /target/sites/; fi; "
        "mkdir -p /target/logs /target/sites/development.localhost/logs "
        "/target/sites/development.localhost/public/files /target/sites/development.localhost/private/files; "
        "chown -R frappe:frappe /target/sites /target/logs; "
        "chown frappe:frappe /target /target/stage-a.py; "
        "chmod 700 /target /target/sites/development.localhost; "
        "chmod 600 /target/stage-a.py /target/sites/common_site_config.json "
        "/target/sites/development.localhost/site_config.json"
    )
    run("run","--rm","--pull=never","--network","none","--user","0",
        "--mount","type=bind,src="+str(OLD)+",dst=/source,readonly",
        "--mount","type=bind,src="+str(bench)+",dst=/target",
        "--entrypoint","/bin/sh",APP_IMAGE,"-c",copy,timeout=600,label="Independent Bench copy failed")
    print("INDEPENDENT BENCH COPY: PASS",flush=True)
    run("network","create","--internal","--label","ccpc.billing-lab="+name,net)
    run("volume","create","--label","ccpc.billing-lab="+name,volume)
    ids={}
    def create(key,image,alias,extra,command):
        ident=run("create","--pull=never","--restart","no","--name",name+"-"+key,
                  "--network",net,"--network-alias",alias,"--label","ccpc.billing-lab="+name,
                  *extra,image,*command)
        need(re.fullmatch("[0-9a-f]{64}",ident) is not None,"Invalid fresh identity")
        ids[key]=ident
        (root/"ids.json").write_text(json.dumps(ids,sort_keys=True)+"\n")
        return ident
    did=create("db",DB_IMAGE,"mariadb",(
        "--mount","type=volume,src="+volume+",dst=/var/lib/mysql",
        "--mount","type=bind,src="+str(root/"root-password")+",dst=/run/secrets/ccpc-root,readonly",
        "--env","MARIADB_ROOT_PASSWORD_FILE=/run/secrets/ccpc-root"),
        ("mariadbd","--event-scheduler=OFF"))
    for key in ("cache","queue"):
        create(key,REDIS_IMAGE,"redis-"+key,(),("redis-server","--save","","--appendonly","no"))
    aid=create("app",APP_IMAGE,"frappe",("--user","frappe","--workdir",BENCH,
        "--mount","type=bind,src="+str(bench)+",dst="+BENCH,
        "--entrypoint","/bin/sh"),("-c","exec sleep infinity"))
    def guard():
        need(set(run("ps","-q","--no-trunc").splitlines()) <= live_ids|set(ids.values()),
             "Unexpected running container")
        for k,cid in ids.items():
            obj=inspect(cid)
            need(obj["Id"]==cid and obj["Config"]["Labels"].get("ccpc.billing-lab")==name
                 and set(obj["NetworkSettings"]["Networks"])=={net}
                 and not obj["HostConfig"].get("PortBindings") and not obj["HostConfig"]["Privileged"]
                 and obj["HostConfig"]["RestartPolicy"]["Name"]=="no",
                 "Lab isolation mismatch: "+k)
            mounts=obj["Mounts"]
            if k=="db":
                need(len(mounts)==2 and any(m["Type"]=="volume" and m["Name"]==volume
                    and m["Destination"]=="/var/lib/mysql" for m in mounts)
                    and any(m["Type"]=="bind" and m["Source"]==str(root/"root-password")
                    and not m["RW"] and m["Destination"]=="/run/secrets/ccpc-root" for m in mounts),
                    "Lab DB mounts mismatch")
            elif k=="app":
                # Images may declare a harmless fresh anonymous volume;
                # do not permit any extra app mount without review.
                need(len(mounts)==1 and mounts[0]["Type"]=="bind"
                     and mounts[0]["Source"]==str(bench) and mounts[0]["Destination"]==BENCH,
                     "Lab app mounts mismatch")
            else:
                need(all(m["Type"]=="volume" and m["Destination"]=="/data" and
                         not any(m["Source"]==x["Source"] for v in current.values() for x in v["Mounts"])
                         for m in mounts),"Lab Redis mount mismatch")
        n=json.loads(run("network","inspect",net))[0]
        need(n["Internal"] and set(n["Containers"] or {}) <= set(ids.values()),"Lab network mismatch")
        need(all(inspect(v["Id"])["State"]["StartedAt"]==v["State"]["StartedAt"]
                 and inspect(v["Id"])["State"]["Running"] for v in current.values()),
             "Live runtime changed")
        need(not inspect(OLD_APP)["State"]["Running"],"Old lab unexpectedly running")
    guard()
    print("NEW LAB IDENTITY / STORAGE / INTERNAL NETWORK: PASS",flush=True)
    run("start",did)
    def sql(query):
        guard()
        return run("exec","-i","--user","0",did,"sh","-ec",AUTH,data=query.encode(),timeout=30,
                   label="Isolated DB query failed")
    ready=0
    for _ in range(90):
        p=subprocess.run(D+("exec","--user","0",did,"sh","-ec",
             'test "$(cat /proc/1/comm)" = mariadbd; '+AUTH+" -e 'SELECT 1'"),
             capture_output=True,timeout=5)
        ready=ready+1 if p.returncode==0 and p.stdout.strip()==b"1" else 0
        if ready>=3:
            break
        time.sleep(1)
    need(ready>=3,"Fresh MariaDB readiness failed")
    need(sql("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+schema+"';")=="OFF\n0",
         "Expected empty lab schema or disabled event scheduler missing")
    need(hashfile(SNAP/"database.sql")==rec["files"]["database.sql"],"Dump changed before restore")
    with (SNAP/"database.sql").open("rb") as inp, (root/"restore.log").open("xb") as log:
        q=subprocess.run(D+("exec","-i","--user","0",did,"sh","-ec",AUTH),
                         stdin=inp,stdout=log,stderr=log,timeout=240)
    need(q.returncode==0,"Isolated SQL restore failed; private restore.log retained")
    actual=sql("SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN "
               "('information_schema','mysql','performance_schema','sys') ORDER BY SCHEMA_NAME;")
    need(actual==schema,"Unexpected restored schema")
    need(sql("SELECT @@event_scheduler;")=="OFF","DB event scheduler not held")
    # __Auth is an internal table, not tab__Auth. Count only; no secret values.
    # Never generate a replacement Frappe key or attempt to decrypt credentials.
    encrypted = sql("SELECT COUNT(*) FROM "+chr(96)+schema+chr(96)+".`__Auth` WHERE encrypted=1;")
    need(re.fullmatch("[0-9]+", encrypted) is not None, "Encrypted credential inventory failed")
    print("ENCRYPTION SCOPE:", check_encryption_scope(dict(common,**site), int(encrypted)),flush=True)
    # Fresh credentials only on isolated DB; never reuse/reset the source account.
    sql("CREATE USER 'ccpc_billing_lab'@'%' IDENTIFIED BY '"+password+"'; "
        "GRANT ALL PRIVILEGES ON "+chr(96)+schema+chr(96)+".* TO 'ccpc_billing_lab'@'%';")
    counts=sql("SELECT ENGINE,COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+
               schema+"' AND TABLE_TYPE='BASE TABLE' GROUP BY ENGINE ORDER BY ENGINE;")
    need(counts=="InnoDB\t759\nMyISAM\t3","Restored table engine counts differ from inventory")
    print("ISOLATED SQL RESTORE / NEW SITE CREDENTIAL / 762 TABLES: PASS",flush=True)
    for key in ("cache","queue"):
        run("start",ids[key])
        for _ in range(30):
            q=subprocess.run(D+("exec",ids[key],"redis-cli","ping"),capture_output=True,timeout=5)
            if q.returncode==0 and q.stdout.strip()==b"PONG":
                break
            time.sleep(1)
        else:
            raise Stop("Isolated Redis readiness failed")
    run("start",aid)
    guard()
    need(run("exec","--user","frappe","-w",BENCH,aid,"git","-C","apps/ccpcerp","rev-parse","HEAD")==PIN,
         "Copied app commit mismatch")
    need(not run("exec","--user","frappe","-w",BENCH,aid,"git","-C","apps/ccpcerp","status","--porcelain","--untracked-files=all"),
         "Copied app tree changed")
    need(set(run("exec",aid,"ls","-d",BENCH+"/sites/"+SITE).splitlines())=={BENCH+"/sites/"+SITE},
         "Missing isolated site")
    apphost=run("exec",aid,"hostname")
    dbhost=sql("SELECT @@hostname")
    need(apphost==aid[:12] and dbhost==did[:12] and dbhost!="f361205a1cd6","Lab hostnames mismatch")
    # Independently bind all three service aliases to the new container IPs
    # before any Frappe initialization or connection.
    for alias,key in (("mariadb","db"),("redis-cache","cache"),("redis-queue","queue")):
        ip=inspect(ids[key])["NetworkSettings"]["Networks"][net]["IPAddress"]
        resolved=run("exec",aid,BENCH+"/env/bin/python","-B","-c",
                     "import socket,sys; print(socket.gethostbyname(sys.argv[1]))",alias)
        need(bool(ip) and ip==resolved,"Lab DNS mismatch: "+alias)
    print("LAB APPLICATION / DATABASE / REDIS ENDPOINTS: PASS",flush=True)
    guard()
    argv=D+("exec","--user","frappe","-e","FRAPPE_STREAM_LOGGING=1",
            "-e","CCPC_LAB_APP_HOSTNAME="+apphost,"-e","CCPC_LAB_DB_HOSTNAME="+dbhost,
            "-e","CCPC_LIVE_DB_HOSTNAME=f361205a1cd6","-w",BENCH+"/sites",
            aid,BENCH+"/env/bin/python","-B",BENCH+"/stage-a.py")
    with (root/"stage-a-private.log").open("xb") as log:
        q=subprocess.run(argv,stdout=log,stderr=log,timeout=180)
    guard()
    # Only bounded fixed-label output; private exceptions stay on server.
    for line in (root/"stage-a-private.log").read_text(errors="replace").splitlines():
        if re.fullmatch(r"(?:ACTUAL NAMED-USER API CASES: PASS|LEGACY SCOPE REFUSAL: PASS|"
                        r"PROTECTED RECORD FINGERPRINTS: PASS|preparer eligible:|checker eligible:|"
                        r"CURRENT MONTH UNCLAIMED SOURCE ROWS:|CURRENT MONTH SOURCE UOM COUNT:|"
                        r"RECHARGE MASTER CANDIDATE COUNT:) [0-9]+",line) or line in (
                            "MAKER CHECKER SEPARATION: PASS","ACCOUNT / COST CENTER / INTERNAL PARTY CHECK: PASS",
                            "ACCOUNT / COST CENTER / INTERNAL PARTY CHECK: HOLD",
                            "MONTH CLOSED: True","MONTH CLOSED: False","RECHARGE CONFIGURED: True",
                            "RECHARGE CONFIGURED: False",
                            "STAGE A AUTHORIZATION: PASS; FINANCIAL LIFECYCLE NOT RUN"):
            print(line,flush=True)
    need(q.returncode==0,"Stage A stopped; inspect private log by fixed stage labels")
    need("STAGE A AUTHORIZATION: PASS; FINANCIAL LIFECYCLE NOT RUN" in
         (root/"stage-a-private.log").read_text(errors="replace"),"Stage A success marker absent")
    need(all(hashfile(SNAP/n)==rec["files"][n] for n in FILES),"Snapshot input changed")
    (root/"STAGE_A_PASS").write_text("Stage A complete; no financial writes authorized.\n")
    print("PRIVATE BILLING STAGE A: PASS",flush=True)
    print("HOLD: Stage B not run; original services unchanged; lab retained",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is Stop else type(exc).__name__,flush=True)
        raise SystemExit(1)
