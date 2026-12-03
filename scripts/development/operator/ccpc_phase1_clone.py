#!/usr/bin/env python3
"""Draft clone-only stage. No migration, app startup, proxy or original-volume writes.
Requires accepted fresh backup and separate explicit import authorization.
Any partial attempt is preserved; do not retry or clear candidate state.
"""
import argparse
import copy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import subprocess
import tarfile
import tempfile

RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
WORK = RUN / "fresh-backup"
SITE = "ccpcerp.local"
PREFIX = "ccpc_phase1_20261203"
NET = PREFIX + "_data"
IMAGE = "sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
DB_IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
HELPERS = {"ccpc_phase1_capture_backup.py": "5d5cfe9f24a77776c8b57defbb398c3322c4384e",
           "ccpc_phase1_config.py": "e0682141c73e9222e4f93c4535642815a9105a59"}
FILES = {"sites.tar", "database.sql", "baseline.csv", "native/database.sql.gz",
         "native/files.tar", "native/private-files.tar", "native/site_config_backup.json"}
D = ("docker", "--host", "unix:///var/run/docker.sock")
BENCH = "/home/frappe/frappe-bench"


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def load(name):
    p = Path(__file__).resolve().with_name(name)
    b = p.read_bytes()
    require(hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == HELPERS[name],
            "Helper identity mismatch")
    ns = {"__name__": "verified_helper", "__file__": str(p)}
    exec(compile(b, str(p), "exec"), ns)
    return ns


def selected(path):
    """Minimal runtime tree. Historical backups, logs, locks, and old assets stay archived."""
    parts = PurePosixPath(path).parts
    if parts in (("common_site_config.json",), ("apps.txt",), ("apps.json",),
                 ("currentsite.txt",), (SITE,), (SITE, "site_config.json"),
                 (SITE, "public"), (SITE, "private")):
        return True
    return len(parts) >= 3 and parts[:3] in ((SITE, "public", "files"), (SITE, "private", "files"))


def build_sites(src, dest, c, prepare, password):
    c["archive_members"](src)
    with tarfile.open(src, "r:") as tf:
        entries = {str(PurePosixPath(m.name)): m for m in tf.getmembers()}
        def config(name):
            m = entries[name]
            require(m.isfile() and m.size < 1024 * 1024, "Invalid site config archive entry")
            return json.load(tf.extractfile(m))
        common = config("common_site_config.json")
        site = config(SITE + "/site_config.json")
        new_common, new_site = prepare(common, site, password, {})
        replacements = {"common_site_config.json": new_common, SITE + "/site_config.json": new_site}
        require("apps.txt" in entries and entries["apps.txt"].isfile(), "Missing apps.txt")
        for kind in ("public", "private"):
            name = SITE + "/" + kind + "/files"
            require(name in entries and entries[name].isdir(), "Missing attachment directory")
        with tarfile.open(dest, "x") as out:
            for name, m in entries.items():
                if not selected(name):
                    continue
                require(m.isfile() or m.isdir(), "Unexpected selected archive type")
                entry = copy.copy(m)
                entry.name = name
                entry.pax_headers = {}
                if name in replacements:
                    b = (json.dumps(replacements[name], indent=2) + "\n").encode()
                    entry.size = len(b)
                    entry.uid = entry.gid = 1000
                    entry.mode = 0o600
                    out.addfile(entry, io.BytesIO(b))
                else:
                    out.addfile(entry, tf.extractfile(m) if m.isfile() else None)
        # No archived old config/password or backup tree is copied to the target.
        return site["db_name"], site["encryption_key"]


def receipt(c):
    for p in (RUN.parent, RUN, WORK):
        s = p.lstat()
        require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == 0o700,
                "Invalid private directory")
    require((WORK / "LOCAL_CAPTURE_PASS").is_file() and (WORK / "NAS_READBACK_PASS").is_file(),
            "Missing local or independent NAS receipt")
    require((WORK / "NAS_READBACK_PASS").read_text().strip() == "ccpc-prod-phase1-20261203-1d8bed4df5d4e30f",
            "Unexpected NAS receipt")
    entries = {}
    for line in (WORK / "SHA256SUMS").read_text().splitlines():
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        require(m and m[2] in FILES and m[2] not in entries, "Invalid checkpoint manifest")
        entries[m[2]] = m[1]
    require(set(entries) == FILES, "Incomplete checkpoint manifest")
    for n, h in entries.items():
        p = WORK / n
        require(stat.S_ISREG(p.lstat().st_mode) and c["digest"](p) == h, "Checkpoint checksum mismatch")
    require(not (RUN / "clone-attempt").exists(), "Prior clone attempt exists")


def candidate(c):
    docker, inspect = c["docker"], c["inspect"]
    ids = json.loads((RUN / "candidate-ids.json").read_text())
    require(set(ids) == {"db", "redis-cache", "redis-queue"}, "Missing candidate identities")
    network = json.loads(docker("network", "inspect", NET))[0]
    require(network["Internal"] and {x["Name"] for x in network["Containers"].values()}
            == {PREFIX + "-" + s for s in ids}, "Unexpected candidate network")
    require({x["Subnet"] for x in network["IPAM"]["Config"]} == {"172.22.0.0/16"},
            "Candidate subnet changed")
    for service, cid in ids.items():
        obj = inspect(cid)
        require(obj["Name"] == "/" + PREFIX + "-" + service and obj["State"]["Running"]
                and set(obj["NetworkSettings"]["Networks"]) == {NET}
                and not obj["HostConfig"].get("PortBindings"), "Candidate service state changed")
        require(obj["Config"]["Labels"].get("ccpc.run") == RUN.name, "Candidate run label changed")
    db = inspect(ids["db"])
    require(db["Image"] == DB_IMAGE and {m["Name"] for m in db["Mounts"] if m["Type"] == "volume"}
            == {PREFIX + "_db-data"}, "Wrong candidate database target")
    require(any(m["Type"] == "bind" and m["Destination"] == "/run/secrets/mariadb-root-password"
                and m["Source"] == str(RUN / "mariadb-root-password") and not m["RW"] for m in db["Mounts"]),
            "Wrong candidate secret mount")
    for suffix in ("sites", "logs"):
        name = PREFIX + "_" + suffix
        v = json.loads(docker("volume", "inspect", name))[0]
        require(v["Labels"].get("ccpc.run") == RUN.name and v["Driver"] == "local" and not v.get("Options"),
                "Wrong candidate volume")
        require(not docker("ps", "-aq", "--filter", "volume=" + name), "Candidate volume already attached")
    return ids["db"]


def db_command(cid):
    return (*D, "exec", "-i", cid, "sh", "-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot --binary-mode -N')


def query(cid, sql):
    p = subprocess.run(db_command(cid), input=sql.encode(), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=60)
    require(p.returncode == 0, "Candidate query failed")
    return p.stdout.decode().strip()


def run():
    c = load("ccpc_phase1_capture_backup.py")
    prepare = load("ccpc_phase1_config.py")["prepare"]
    c["check_quiet"]()
    require((RUN / "maintenance-held.pass").is_file(), "Maintenance hold marker missing")
    receipt(c)
    cid = candidate(c)
    require(query(cid, "SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');") == "OFF\n0",
            "Candidate DB not empty")
    require(c["docker"]("image", "inspect", "--format", "{{.Id}}", IMAGE) == IMAGE, "Candidate image absent")
    attempt = RUN / "clone-attempt"
    attempt.mkdir(mode=0o700)
    log = attempt / "clone.log"
    password = secrets.token_hex(32)
    archive = attempt / "candidate-sites.tar"
    name, key = build_sites(WORK / "sites.tar", archive, c, prepare, password)
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}", name), "Invalid database identifier")
    # Validate source baseline again while original is held; no new writes allowed.
    require(c["baseline"](name) == (WORK / "baseline.csv").read_text().strip(), "Original baseline changed")
    for suffix in ("sites", "logs"):
        # Temporary helper has no network and only one verified candidate volume.
        args = (*D, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
                "--mount", f"type=volume,src={PREFIX}_{suffix},dst=/target,volume-nocopy",
                "--entrypoint", "sh", IMAGE, "-c",
                'test -z "$(ls -A /target)" && chown 1000:1000 /target && chmod 700 /target')
        with log.open("ab") as err:
            p = subprocess.run(args, stdout=err, stderr=err, timeout=60)
        require(p.returncode == 0, "Candidate volume not empty or unavailable")
    # Original config is never written to candidate volume.
    with archive.open("rb") as inp, log.open("ab") as err:
        p = subprocess.run((*D, "run", "--rm", "-i", "--pull=never", "--network", "none",
                            "--user", "0:0", "--mount", f"type=volume,src={PREFIX}_sites,dst=/target,volume-nocopy",
                            "--entrypoint", "tar", IMAGE, "--numeric-owner", "-xpf", "-", "-C", "/target"),
                           stdin=inp, stdout=err, stderr=err, timeout=1800)
    require(p.returncode == 0, "Candidate site extraction failed")
    # Explicit attempt marker before any SQL import. Never restore into an existing schema.
    (attempt / "IMPORT_ATTEMPTED").touch(exist_ok=False)
    require(query(cid, "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');") == "0", "Candidate DB changed")
    with (WORK / "database.sql").open("rb") as inp, log.open("ab") as err:
        p = subprocess.run(db_command(cid), stdin=inp, stdout=err, stderr=err, timeout=1800)
    require(p.returncode == 0, "Candidate import failed")
    require(query(cid, "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN ('information_schema','mysql','performance_schema','sys');") == name,
            "Unexpected restored schema")
    # Scope account to the candidate IPv4 network. Grant only this schema, escape LIKE wildcards.
    grant_name = name.replace("_", "\\_")
    host = "172.22.0.0/255.255.0.0"
    require(query(cid, f"SELECT COUNT(*) FROM mysql.user WHERE User='{name}';") == "0", "Application account already exists")
    query(cid, f"CREATE USER '{name}'@'{host}' IDENTIFIED BY '{password}'; GRANT ALL PRIVILEGES ON {chr(96)}{grant_name}{chr(96)}.* TO '{name}'@'{host}';")
    parts = ["(SELECT COUNT(*) FROM " + chr(96) + "tab" + t + chr(96) + ")" for t in c["TABLES"]]
    parts += ["(SELECT COUNT(*) FROM " + chr(96) + "__Auth" + chr(96) + " WHERE encrypted=1)",
              "(SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE')",
              "(SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE())"]
    actual = query(cid, "USE " + chr(96) + name + chr(96) + "; START TRANSACTION READ ONLY; SELECT CONCAT_WS(','," + ",".join(parts) + "); ROLLBACK;")
    require(actual == (WORK / "baseline.csv").read_text().strip(), "Candidate baseline mismatch")
    # Check effective Frappe configuration and actual scoped site-user DB login.
    probe = r"""
import frappe
frappe.init(site="ccpcerp.local", sites_path="/home/frappe/frappe-bench/sites")
try:
    c=frappe.conf
    assert c.db_host=="phase1-db" and c.db_port==3306 and c.db_type=="mariadb"
    assert c.redis_cache=="redis://phase1-cache:6379" and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
    assert c.maintenance_mode==1 and c.pause_scheduler==1 and c.encryption_key
    frappe.connect()
    assert frappe.db.sql("SELECT DATABASE()")[0][0]==c.db_name
    assert frappe.db.sql("SELECT COUNT(*) FROM tabCompany")[0][0]>0
    frappe.db.rollback()
finally:
    frappe.destroy()
"""
    with log.open("ab") as err:
        p = subprocess.run((*D, "run", "--rm", "--pull=never", "--network", NET, "--user", "1000:1000",
                            "--workdir", BENCH + "/sites", "--mount", f"type=volume,src={PREFIX}_sites,dst={BENCH}/sites,volume-nocopy",
                            "--mount", f"type=volume,src={PREFIX}_logs,dst={BENCH}/logs,volume-nocopy",
                            "--entrypoint", BENCH + "/env/bin/python", IMAGE, "-c", probe),
                           stdout=err, stderr=err, timeout=120)
    require(p.returncode == 0, "Candidate effective configuration or scoped login failed")
    require(c["baseline"](name) == actual, "Original baseline changed")
    c["check_quiet"]()
    (attempt / "CLONE_PASS").touch(exist_ok=False)
    print("PASS: Candidate clone and 19 baseline values; scoped application login verified")
    print("HOLD: Attachment/key/decryption and master audit, migration authorization pending")


def self_test():
    c = load("ccpc_phase1_capture_backup.py")
    p = load("ccpc_phase1_config.py")
    p["self_test"]()
    for path in ("apps.txt", SITE + "/private/files/a", SITE + "/public/files/b"):
        require(selected(path), "Expected runtime path rejected")
    for path in ("assets", SITE + "/private/backups/a", SITE + "/private/ccpc-predeploy/a", SITE + "/locks/x"):
        require(not selected(path), "Historical or generated path selected")
    with tempfile.TemporaryDirectory() as d:
        src, dest = Path(d)/"source.tar", Path(d)/"candidate.tar"
        common = dict(db_host="db", db_port=3306, maintenance_mode=0, pause_scheduler=1,
                      redis_cache="redis://redis-cache:6379", redis_queue="redis://redis-queue:6379",
                      redis_socketio="redis://redis-queue:6379")
        site = dict(db_host="db", db_port=3306, maintenance_mode=0, pause_scheduler=1,
                    db_name="synthetic_db", db_password="synthetic-old", encryption_key="synthetic-key")
        with tarfile.open(src, "w") as tf:
            for name in (SITE, SITE+"/public", SITE+"/private", SITE+"/public/files", SITE+"/private/files", SITE+"/private/backups"):
                m=tarfile.TarInfo(name)
                m.type=tarfile.DIRTYPE
                m.uid=m.gid=1000
                m.mode=0o700
                tf.addfile(m)
            for name, data in (("common_site_config.json", json.dumps(common).encode()),
                               (SITE+"/site_config.json", json.dumps(site).encode()),
                               ("apps.txt", b"frappe\nerpnext\nccpcerp\n"),
                               (SITE+"/private/files/sample", b"private-attachment"),
                               (SITE+"/private/backups/old", b"synthetic-old")):
                m=tarfile.TarInfo(name)
                m.size=len(data)
                tf.addfile(m, io.BytesIO(data))
        require(build_sites(src, dest, c, p["prepare"], "a"*64) == ("synthetic_db", "synthetic-key"), "Clone identity changed")
        with tarfile.open(dest, "r:") as tf:
            require(SITE+"/private/backups/old" not in tf.getnames(), "Historical backup leaked")
            new=json.load(tf.extractfile(SITE+"/site_config.json"))
            require(new["db_password"]=="a"*64 and new["encryption_key"]=="synthetic-key", "Clone config mismatch")
            require(tf.extractfile(SITE+"/private/files/sample").read()==b"private-attachment", "Attachment bytes changed")
            require(tf.getmember(SITE+"/site_config.json").mode==0o600, "Config permissions changed")
    print("PASS: Synthetic candidate archive, config rewrite, attachment bytes and historical-backup exclusions")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("self-test", "clone"))
    parser.add_argument("--approval")
    args = parser.parse_args()
    try:
        if args.mode == "self-test":
            self_test()
        else:
            require(args.approval == "CLONE-TO-CANDIDATE-ONLY", "Separate clone approval required")
            run()
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              "; preserve partial state, do not retry")
        raise SystemExit(1)
