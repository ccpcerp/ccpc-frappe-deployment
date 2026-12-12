#!/usr/bin/env python3
"""Draft capture-only checkpoint. Requires separate maintenance/backup approval.
Does not stop/start original services, publish to NAS, restore or migrate.
Native backup runs against a private site copy, not the original site volume.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import stat
import subprocess
import tarfile
import tempfile
import io

RUN = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
OLD = "ccpc_prod_erpnext-"
NET = "ccpc_prod_erpnext_default"
IMAGE = "sha256:4580454f7c43dd7c97b41f2fa1ac59b468e7d07759217a2e38e7ee711ee651d8"
DB_IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
BENCH = "/home/frappe/frappe-bench"
SITE = "ccpcerp.local"
D = ("docker", "--host", "unix:///var/run/docker.sock")
FILES = ("database.sql.gz", "files.tar", "private-files.tar", "site_config_backup.json")
TABLES = ("Company", "Item", "Warehouse", "Account", "Department", "Stock Entry",
          "Stock Ledger Entry", "GL Entry", "Purchase Invoice", "Sales Invoice",
          "User", "Supplier", "Customer", "Cost Center", "Employee", "File")


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def output(argv):
    p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    require(p.returncode == 0, "Read-only command failed")
    return p.stdout.decode().strip()


def docker(*args):
    return output((*D, *args))


def inspect(name):
    return json.loads(docker("inspect", name))[0]


def sql(query, db=None):
    args = (*D, "exec", OLD + "db-1", "sh", "-c",
            'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb --protocol=socket -uroot -Nse "$@"',
            "sh", query)
    return output(args + ((db,) if db else ()))


def check_quiet():
    require(socket.gethostname().split(".")[0] == "ccpcerp-prod" and os.geteuid() == 0
            and os.environ.get("SUDO_USER") == "ccpcadmin", "Wrong host/operator")
    require(docker("info", "--format", "{{.Name}}").split(".")[0] == "ccpcerp-prod", "Wrong daemon")
    for unit in ("ccpc-erpnext-upstream.socket", "ccpc-erpnext-upstream.service"):
        require(output(("systemctl", "show", "-p", "ActiveState", "--value", unit)) == "inactive",
                "Ingress not held")
    require((RUN / "empty-stage.pass").is_file(), "Missing empty-data stage")
    before = json.loads((RUN / "before.json").read_text())
    for cid, state in before.items():
        c = inspect(cid)
        name, image, started, was_running = state
        require(c["Name"] == name and c["Image"] == image and c["State"]["StartedAt"] == started,
                "Original identity/start time changed")
        app = name.lstrip("/") in {OLD + s + "-1" for s in ("frontend", "websocket", "backend")}
        require(c["State"]["Running"] == (False if app else was_running), "Unexpected original state")
        if app:
            require(image == IMAGE and {m["Name"] for m in c["Mounts"] if m["Type"] == "volume"}
                    == {"ccpc_prod_erpnext_sites", "ccpc_prod_erpnext_logs"}, "Original app mounts changed")
    for cid in docker("ps", "-q", "--no-trunc").splitlines():
        running = inspect(cid)
        require(not any(m.get("Name") in {"ccpc_prod_erpnext_sites", "ccpc_prod_erpnext_logs"}
                        for m in running["Mounts"]), "Running container still mounts original site/log volume")
    network = json.loads(docker("network", "inspect", NET))[0]
    require({x["Name"] for x in network["Containers"].values()}
            == {OLD + s + "-1" for s in ("db", "redis-cache", "redis-queue")},
            "Unexpected original network membership")
    dbc = inspect(OLD + "db-1")
    require(dbc["Image"] == DB_IMAGE and {m["Name"] for m in dbc["Mounts"] if m["Type"] == "volume"}
            == {"ccpc_prod_erpnext_db-data"}, "Wrong original database image or volume")
    require(sql("SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.EVENTS WHERE STATUS='ENABLED'; SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';").splitlines()
            == ["OFF", "0", "0"], "Database writers/events not quiet")
    for pattern in ("rq:queue:*", "rq:wip:*", "rq:deferred:*", "rq:scheduled:*"):
        redis = OLD + "redis-queue-1"
        for key in docker("exec", redis, "redis-cli", "--scan", "--pattern", pattern).splitlines():
            kind = docker("exec", redis, "redis-cli", "TYPE", key)
            require(kind in ("none", "list", "zset", "set"), "Unexpected queue key type")
            if kind != "none":
                require(docker("exec", redis, "redis-cli", {"list":"LLEN","zset":"ZCARD","set":"SCARD"}[kind], key)
                        == "0", "Queue not empty")


def archive_members(path):
    # Fail closed on unfamiliar archive layout; only relative regular/dir/link members.
    with tarfile.open(path, "r:") as tf:
        seen = set()
        symlinks = set()
        members = tf.getmembers()
        for m in members:
            p = PurePosixPath(m.name)
            require(not p.is_absolute() and ".." not in p.parts and p not in seen, "Unsafe archive member")
            seen.add(p)
            require(m.isfile() or m.isdir() or m.issym(), "Unsupported archive member type")
            if m.issym():
                require(p == PurePosixPath("assets") and m.linkname == BENCH + "/assets",
                        "Unexpected archive symlink")
                symlinks.add(p)
        require(not any(any(parent in symlinks for parent in p.parents) for p in seen),
                "Archive member beneath symlink")
        require(PurePosixPath(SITE + "/site_config.json") in seen
                and PurePosixPath("common_site_config.json") in seen, "Missing site configs")


def capture(argv, dest, log):
    with dest.open("xb") as out, log.open("ab") as err:
        p = subprocess.run(argv, stdout=out, stderr=err, timeout=1800)
        require(p.returncode == 0, "Capture failed; inspect private diagnostic log")


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda: f.read(1024*1024), b""):
            h.update(b)
    return h.hexdigest()


def baseline(db):
    parts = ["(SELECT COUNT(*) FROM " + chr(96) + "tab" + t + chr(96) + ")" for t in TABLES]
    parts += ["(SELECT COUNT(*) FROM " + chr(96) + "__Auth" + chr(96) + " WHERE encrypted=1)",
              "(SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE')",
              "(SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE())"]
    return sql("START TRANSACTION READ ONLY; SELECT CONCAT_WS(','," + ",".join(parts) + "); ROLLBACK;", db)


def run():
    check_quiet()
    # An existing attempt is never reused; preserve all failed evidence.
    work = RUN / "fresh-backup"
    work.mkdir(mode=0o700)
    log = work / "capture.log"
    archive = work / "sites.tar"
    print("Private checkpoint:", work, flush=True)
    capture((*D, "run", "--rm", "--pull=never", "--network", "none", "--user", "0:0",
             "--mount", "type=volume,src=ccpc_prod_erpnext_sites,dst=/source,readonly,volume-nocopy",
             "--entrypoint", "tar", IMAGE, "-C", "/source", "--numeric-owner", "-cf", "-", "."),
            archive, log)
    archive_members(archive)
    copy = work / "working-sites"
    copy.mkdir(mode=0o700)
    with log.open("ab") as err:
        p = subprocess.run(("tar", "--numeric-owner", "-xpf", str(archive), "-C", str(copy)),
                           stdout=err, stderr=err, timeout=1800)
    require(p.returncode == 0, "Private extraction failed")
    c = json.loads((copy / "common_site_config.json").read_text())
    s = json.loads((copy / SITE / "site_config.json").read_text())
    for config in (c, s):
        require(config.get("db_host") == "db" and config.get("db_port") == 3306
                and config.get("pause_scheduler") == 1 and config.get("maintenance_mode") == 0
                and not config.get("extra_config") and not config.get("db_socket"), "Source config changed")
    for k, host in (("redis_cache", "redis-cache"), ("redis_queue", "redis-queue"), ("redis_socketio", "redis-queue")):
        require(c.get(k) == "redis://" + host + ":6379" and not s.get(k), "Source Redis config changed")
    require(not s.get("db_user") and not any(c.get(k) for k in ("db_name", "db_user", "db_password", "encryption_key")),
            "Unexpected source credential layout")
    db = s.get("db_name")
    require(isinstance(db, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", db)
            and s.get("encryption_key") and s.get("db_password"), "Invalid source identity/key")
    require(sql("SELECT COUNT(*) FROM tabSingles WHERE doctype='System Settings' AND field='encrypt_backup' AND value NOT IN ('0','');", db) == "0",
            "Backup encryption enabled or unfamiliar value; HOLD")
    pre = baseline(db)
    require(re.fullmatch(r"\d+(,\d+){18}", pre), "Unexpected baseline")
    (work / "baseline.csv").write_text(pre + "\n")
    # Full native SQL checkpoint, never writes to the source DB.
    dump = work / "database.sql"
    capture((*D, "exec", OLD + "db-1", "sh", "-c",
             'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb-dump --protocol=socket -uroot --single-transaction --quick --skip-lock-tables --routines --events --triggers --databases "$1"',
             "sh", db), dump, log)
    require(dump.stat().st_size > 0, "Empty SQL dump")
    # Native Frappe backup writes only copied sites/logs and isolated output.
    artifacts = work / "native"
    logs = work / "working-logs"
    for path in (copy, artifacts, logs):
        if not path.exists():
            path.mkdir(mode=0o700)
        os.chown(path, 1000, 1000)
        path.chmod(0o700)
    # Verify the old image's exact reviewed Frappe source and absence of connection environment overrides.
    source_check = r"""
import hashlib, os
from pathlib import Path
assert not any(k.startswith(("FRAPPE_DB_", "FRAPPE_REDIS_")) for k in os.environ)
for path, sha in (
    ("commands/site.py", "4b648dbae8afc3757419120c76455a9c4fee7e5d"),
    ("utils/backups.py", "5967c74ee69c403d8a1373dec5c66760df10faee"),
):
    b = (Path("/home/frappe/frappe-bench/apps/frappe/frappe") / path).read_bytes()
    assert hashlib.sha1(f"blob {len(b)}\0".encode() + b).hexdigest() == sha
"""
    docker("run", "--rm", "--pull=never", "--network", "none", "--user", "1000:1000",
           "--entrypoint", "python3", IMAGE, "-c", source_check)
    args = (*D, "run", "--rm", "--pull=never", "--network", NET, "--user", "1000:1000",
            "--workdir", BENCH, "--mount", f"type=bind,src={copy},dst={BENCH}/sites",
            "--mount", f"type=bind,src={logs},dst={BENCH}/logs",
            "--mount", f"type=bind,src={artifacts},dst=/checkpoint",
            "--entrypoint", "bench", IMAGE, "--site", SITE, "backup", "--with-files",
            "--ignore-backup-conf", "--backup-path-db", "/checkpoint/database.sql.gz",
            "--backup-path-files", "/checkpoint/files.tar",
            "--backup-path-private-files", "/checkpoint/private-files.tar",
            "--backup-path-conf", "/checkpoint/site_config_backup.json")
    with log.open("ab") as err:
        p = subprocess.run(args, stdout=err, stderr=err, timeout=1800)
    require(p.returncode == 0, "Native backup failed")
    require(b"file changed as we read it" not in log.read_bytes().lower(), "File changed during backup")
    require(set(x.name for x in artifacts.iterdir()) == set(FILES), "Unexpected native artifacts")
    for name in FILES:
        p = artifacts / name
        require(stat.S_ISREG(p.lstat().st_mode) and p.stat().st_size > 0, "Invalid native artifact")
    with gzip.open(artifacts / FILES[0], "rb") as f:
        while f.read(1024*1024):
            pass
    for name in FILES[1:3]:
        with tarfile.open(artifacts / name, "r:") as f:
            f.getmembers()
    cfg = json.loads((artifacts / FILES[3]).read_text())
    require(cfg.get("encryption_key") == s["encryption_key"], "Backup key mismatch")
    require(baseline(db) == pre, "Original baseline changed")
    check_quiet()
    items = [archive, dump, work / "baseline.csv", *(artifacts / n for n in FILES)]
    (work / "SHA256SUMS").write_text("".join(digest(p) + "  " + str(p.relative_to(work)) + "\n" for p in items))
    (work / "LOCAL_CAPTURE_PASS").touch(exist_ok=False)
    print("PASS: Local checkpoint, native four artifacts, key and 19 baseline counts")
    print("HOLD: Independent NAS receipt and clone authorization pending; ingress remains held")


def self_test():
    with tempfile.TemporaryDirectory() as d:
        for bad in (None, "../escape", "assets/evil", "/absolute"):
            archive = Path(d) / "synthetic.tar"
            with tarfile.open(archive, "w") as tf:
                for name in ("common_site_config.json", SITE + "/site_config.json"):
                    t = tarfile.TarInfo(name)
                    t.size = 2
                    tf.addfile(t, io.BytesIO(b"{}"))
                link = tarfile.TarInfo("assets")
                link.type = tarfile.SYMTYPE
                link.linkname = BENCH + "/assets"
                tf.addfile(link)
                if bad:
                    tf.addfile(tarfile.TarInfo(bad))
            try:
                archive_members(archive)
            except RuntimeError:
                require(bad is not None, "Rejected valid archive")
            else:
                require(bad is None, "Accepted unsafe archive")
    print("PASS: Synthetic archive layout and three unsafe member cases; no Docker or DB operations")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("self-test", "preflight", "capture"))
    parser.add_argument("--approval")
    args = parser.parse_args()
    try:
        if args.mode == "self-test":
            self_test()
        elif args.mode == "preflight":
            check_quiet()
            print("PASS: Quiet maintenance state; no checkpoint created")
        else:
            require(args.approval == "CONSISTENT-BACKUP-ONLY", "Separate approval required")
            run()
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              "; preserve evidence, do not retry or reopen ingress automatically")
        raise SystemExit(1)
