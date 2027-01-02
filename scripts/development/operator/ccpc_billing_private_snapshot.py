"""Capture main DEVELOPMENT database/config for a new private billing lab.

No stop, migration, grant, config edit, lab creation or production operation.
MariaDB root socket dump uses --lock-all-tables for mixed InnoDB/MyISAM.
This can briefly block writes across DEVELOPMENT; run when users are idle.
No attachment archive: this is billing test input, not a full recovery backup.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile

D = ("docker", "--host", "unix:///var/run/docker.sock")
PREFIX = "frappe_docker_devcontainer-"
APP = PREFIX + "frappe-1"
DB = PREFIX + "mariadb-1"
BENCH = "/workspace/development/frappe-bench"
SITE = "development.localhost"
PIN = "cf03e734be2b307249a0a15bd85a088f3d7b9777"
PAIR = [["Cagayan Corn Products Corporation", "Ricor Mills Corporation"]]
AUTH = r'''
p=${MARIADB_ROOT_PASSWORD:-${MYSQL_ROOT_PASSWORD:-}}
f=${MARIADB_ROOT_PASSWORD_FILE:-${MYSQL_ROOT_PASSWORD_FILE:-}}
if [ -n "$f" ]; then
    p=$(cat "$f")
fi
export MYSQL_PWD="$p"
unset p f
'''

def need(ok, message):
    if not ok:
        raise RuntimeError(message)

def docker(*args, timeout=30):
    p = subprocess.run(D + args, capture_output=True, timeout=timeout)
    need(p.returncode == 0, "Docker command failed: " + args[0])
    return p.stdout

def inspect(name):
    return json.loads(docker("inspect", name))[0]

def root_sql(cid, sql):
    return docker("exec", "--user", "0", cid, "sh", "-ec",
                  AUTH + 'exec mariadb --protocol=socket -uroot -NBe "$1"',
                  "sh", sql).decode().strip()

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def main():
    os.umask(0o077)
    need(socket.gethostname().split(".")[0] == "ccpcerpserver", "wrong host")
    app, db = inspect(APP), inspect(DB)
    need(app["Id"].startswith("48a951912597") and db["Id"].startswith("f361205a1cd6"),
         "source identities changed")
    need(app["State"]["Running"] and db["State"]["Running"], "source stopped")
    need(db["Image"] == "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4",
         "source DB image changed")
    need(not db["HostConfig"].get("PortBindings"), "unexpected DB publication")
    expected = {inspect(PREFIX+n)["Id"] for n in
                ("frappe-1","mariadb-1","redis-cache-1","redis-queue-1")}
    need(set(docker("ps","-q","--no-trunc").decode().splitlines()) == expected,
         "unexpected running container")
    aid, did = app["Id"], db["Id"]
    need(docker("exec", "--user", "frappe", "-w", BENCH, aid, "git",
                "-C", "apps/ccpcerp", "rev-parse", "HEAD").decode().strip() == PIN,
         "wrong application commit")
    need(not docker("exec", "--user", "frappe", "-w", BENCH, aid, "git",
                    "-C", "apps/ccpcerp", "status", "--porcelain", "--untracked-files=all").strip(),
         "application worktree changed")
    net_a, net_d = app["NetworkSettings"]["Networks"], db["NetworkSettings"]["Networks"]
    common = set(net_a) & set(net_d)
    need(len(common) == 1, "unexpected shared network")
    ip = net_d[next(iter(common))]["IPAddress"]
    need(bool(ip), "missing database IP")
    actual = docker("exec", aid, BENCH+"/env/bin/python", "-B", "-c",
                    "import socket; print(socket.gethostbyname('mariadb'))").decode().strip()
    need(actual == ip, "source DB alias mismatch")
    def configs():
        return [docker("exec", "--user", "frappe", aid, "cat", BENCH+"/sites/"+rel)
                for rel in ("common_site_config.json", SITE+"/site_config.json")]
    raw = configs()
    conf = dict(json.loads(raw[0]), **json.loads(raw[1]))
    need(conf.get("db_host") == "mariadb" and not conf.get("db_socket")
         and int(conf.get("db_port",3306)) == 3306, "wrong source DB endpoint")
    need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")} ==
         {"ccpc_intercompany_ui_review_pairs":PAIR}, "unexpected billing switches")
    schema = conf["db_name"]
    need(isinstance(schema,str) and re.fullmatch("[A-Za-z0-9_]{1,64}",schema), "invalid schema")
    need(root_sql(did,"SELECT @@hostname") == "f361205a1cd6", "wrong DB server")
    need(root_sql(did, "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+schema+"'")=="1",
         "source schema missing")
    engines = root_sql(did, "SELECT ENGINE,COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+
                       schema+"' AND TABLE_TYPE='BASE TABLE' GROUP BY ENGINE ORDER BY ENGINE")
    need(set(line.split()[0] for line in engines.splitlines()) == {"InnoDB","MyISAM"},
         "storage engines changed; review dump policy")
    print("SOURCE IDENTITY / CONFIG / ROOT AUTHENTICATION: PASS",flush=True)
    root = Path(tempfile.mkdtemp(prefix=".ccpc-billing-snapshot-",dir=Path.home()))
    print("PRIVATE SNAPSHOT DIRECTORY:",root,flush=True)
    for name,data in zip(("common_site_config.json","site_config.json"),raw):
        (root/name).write_bytes(data)
    with (root/"database.sql").open("xb") as out, (root/"dump-private.log").open("xb") as err:
        proc = subprocess.run(D + ("exec","--user","0",did,"sh","-ec",AUTH+
              'exec timeout -k 5 120 mariadb-dump --protocol=socket -uroot '
              '--lock-all-tables --quick --hex-blob --routines --events --triggers --databases "$1"',
              "sh",schema),stdout=out,stderr=err,timeout=140)
        need(proc.returncode==0,"database dump failed; preserve private logs")
        out.flush()
        os.fsync(out.fileno())
    need((root/"database.sql").stat().st_size>0,"empty dump")
    need(configs()==raw,"configuration changed during capture")
    need(inspect(APP)["Id"]==aid and inspect(DB)["Id"]==did
         and inspect(APP)["State"]["StartedAt"]==app["State"]["StartedAt"]
         and inspect(DB)["State"]["StartedAt"]==db["State"]["StartedAt"],"source runtime changed")
    files=("database.sql","common_site_config.json","site_config.json")
    hashes={n:digest(root/n) for n in files}
    (root/"SHA256SUMS").write_text("".join(hashes[n]+"  "+n+"\n" for n in files))
    need(all(digest(root/n)==hashes[n] for n in files),"snapshot checksum mismatch")
    receipt={"schema":1,"site":SITE,"app_commit":PIN,"source_app":aid,"source_db":did,
             "dump":"lock-all-tables","files":hashes}
    (root/"COMPLETE.json").write_text(json.dumps(receipt,sort_keys=True)+"\n")
    for n in (*files,"SHA256SUMS","COMPLETE.json"):
        with (root/n).open("rb") as f:
            os.fsync(f.fileno())
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print("CONSISTENT MAIN SITE SQL SNAPSHOT: PASS",flush=True)
    print("PRIVATE CONFIG / CHECKSUM VERIFICATION: PASS",flush=True)
    print("NO LIVE CONFIG CHANGE OR SERVICE RESTART; RESTORE NOT YET TESTED",flush=True)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:", str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        raise SystemExit(1)
