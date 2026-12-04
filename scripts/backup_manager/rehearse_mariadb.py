#!/usr/bin/env python3
"""Synthetic dump/restore rehearsal, ONLY on the isolated ccpc-recovery guest.

No production/DEVELOPMENT connection, existing site, NAS or external network.
Requires the exact local MariaDB image and explicitly approved disposable test.
"""
import argparse
import gzip
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from backup_set import verify
from capture_local import native_dump, produce

IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
D = ("docker", "--host", "unix:///var/run/docker.sock")
SCHEMA = "ccpc_backup_rehearsal"
TARGET = "a" * 64


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def docker(*args, data=None, timeout=60):
    p = subprocess.run((*D, *args), input=data, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=timeout)
    need(p.returncode == 0, "Docker/SQL command failed")
    return p.stdout.decode().strip()


def sql(cid, query):
    return docker("exec", "-i", cid, "sh", "-c",
                  'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; '
                  'exec mariadb --protocol=socket -uroot --binary-mode -N',
                  data=query if isinstance(query, bytes) else query.encode(), timeout=120)


def inspect(cid, tag, secret):
    obj = json.loads(docker("inspect", cid))[0]
    need(obj["Id"] == cid and obj["Image"] == IMAGE
         and obj["Config"]["Labels"].get("ccpc.backup-rehearsal") == tag
         and obj["HostConfig"]["NetworkMode"] == "none"
         and not obj["HostConfig"].get("PortBindings")
         and not obj["HostConfig"]["Privileged"]
         and obj["HostConfig"]["RestartPolicy"]["Name"] == "no",
         "Unexpected disposable target")
    mounts = obj["Mounts"]
    need(len(mounts) == 2 and any(m["Type"] == "volume"
         and m["Destination"] == "/var/lib/mysql" for m in mounts)
         and any(m["Type"] == "bind" and m["Destination"] == "/run/secrets/mariadb-root-password"
                 and m["Source"] == str(secret) and not m["RW"] for m in mounts),
         "Unexpected disposable mounts")
    return obj


def create(tag, role, secret):
    name = "ccpc-backup-rehearsal-" + tag + "-" + role
    need(not docker("ps", "-aq", "--filter", "name=^/" + name + "$"),
         "Disposable name already exists")
    cid = docker("run", "-d", "--pull=never", "--network", "none", "--restart", "no",
                 "--name", name, "--label", "ccpc.backup-rehearsal=" + tag,
                 "--mount", "type=bind,src=" + str(secret)
                 + ",dst=/run/secrets/mariadb-root-password,readonly",
                 "-e", "MARIADB_ROOT_PASSWORD_FILE=/run/secrets/mariadb-root-password", IMAGE)
    inspect(cid, tag, secret)
    for _ in range(60):
        need(inspect(cid, tag, secret)["State"]["Running"], "Disposable DB exited")
        try:
            if sql(cid, "SELECT @@skip_networking;") == "0":
                return cid
        except RuntimeError:
            pass
        time.sleep(2)
    raise RuntimeError("Disposable DB not ready")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--approval", required=True)
    a = p.parse_args()
    need(a.approval == "DISPOSABLE-RECOVERY-MIXED-ENGINE-TEST", "Wrong test scope")
    need(os.geteuid() == 0 and socket.gethostname().split(".")[0] == "ccpc-recovery",
         "Wrong host or user")
    need(os.environ.get("SUDO_USER") == "ccpc-restore"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip()
         == "CCPC-PROD-REHEARSAL-20261202"
         and {x.name for x in Path("/sys/class/net").iterdir()} == {"lo"},
         "Wrong recovery guest or isolation")
    need(docker("info", "--format", "{{.Name}}").split(".")[0] == "ccpc-recovery"
         and docker("info", "--format", "{{.DockerRootDir}}") == "/var/lib/ccpc-recovery-docker",
         "Wrong Docker daemon")
    def existing():
        return [docker("inspect", "--format", "{{.Id}} {{.Image}} {{.State.Running}} {{.State.StartedAt}}",
                       "ccpc-recovery-" + name)
                for name in ("mariadb", "redis-cache", "redis-queue")]
    baseline = existing()
    need(all(" true " in line for line in baseline)
         and len(docker("ps", "-q").splitlines()) == 3, "Recovery service inventory changed")
    need(docker("image", "inspect", "--format", "{{.Id}}", IMAGE) == IMAGE,
         "Pinned local image unavailable")
    os.umask(0o077)
    tag = uuid.uuid4().hex[:16]
    work = Path(tempfile.mkdtemp(prefix="ccpc-backup-rehearsal-", dir="/var/tmp"))
    print("Private synthetic rehearsal:", work, flush=True)
    secret = work / "root-secret"
    secret.write_text(secrets.token_hex(32) + "\n")
    src = create(tag, "source", secret)
    dst = create(tag, "restore", secret)
    s = SCHEMA
    need(sql(src, f"""CREATE DATABASE {s}; USE {s};
CREATE TABLE tx (id INT PRIMARY KEY) ENGINE=InnoDB;
CREATE TABLE log_table (id INT PRIMARY KEY) ENGINE=MyISAM;
CREATE SEQUENCE seq START WITH 41 NOCACHE;
INSERT INTO tx VALUES (7); INSERT INTO log_table VALUES (9);
SELECT NEXT VALUE FOR seq;""") == "41", "Fixture creation failed")
    site = work / "ccpcerp.local"
    for kind in ("public", "private"):
        folder = site / kind / "files"
        folder.mkdir(parents=True)
        (folder / "fixture.txt").write_text(kind)
    (work / "common_site_config.json").write_text("{}")
    (site / "site_config.json").write_text('{"encryption_key":"synthetic-only"}')
    root = work / "sets"
    root.mkdir(mode=0o700)

    def quiet():
        need(inspect(src, tag, secret)["State"]["Running"], "Source exited")
        need(sql(src, "SELECT @@event_scheduler; SELECT COUNT(*) FROM information_schema.PROCESSLIST "
                 "WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';") in ("OFF\n0", "DISABLED\n0"),
             "Synthetic DB not quiet")

    # Fixture only: explicitly disable source events, never a live production change.
    sql(src, "SET GLOBAL event_scheduler=OFF;")
    final, receipt = produce(root, site, TARGET, "daily", {"target": TARGET, "synthetic": True},
                             quiet, lambda raw: native_dump(src, s, raw, work / "dump.log"), verify)
    need(verify(final, TARGET) == receipt, "Local verification failed")
    print("PASS: Real native dump and verified local archive", flush=True)
    with gzip.open(final / "database.sql.gz", "rb") as f:
        data = f.read(16 * 1024 * 1024 + 1)
    need(len(data) <= 16 * 1024 * 1024, "Unexpected fixture dump size")
    sql(dst, data)
    got = sql(dst, f"""USE {s};
SELECT id FROM tx; SELECT id FROM log_table;
SELECT NEXT VALUE FOR seq;
SELECT TABLE_NAME, TABLE_TYPE, ENGINE FROM information_schema.TABLES
WHERE TABLE_SCHEMA='{s}' ORDER BY TABLE_NAME;""")
    need(got == "7\n9\n42\nlog_table\tBASE TABLE\tMyISAM\nseq\tSEQUENCE\tInnoDB\ntx\tBASE TABLE\tInnoDB",
         "Restored engine, sequence or fixture mismatch")
    print("PASS: Restored InnoDB, MyISAM and sequence continuation", flush=True)
    for cid in (src, dst):
        inspect(cid, tag, secret)
        docker("stop", "--time", "30", cid)
        inspect(cid, tag, secret)
        docker("rm", "-v", cid)
    need(existing() == baseline and len(docker("ps", "-q").splitlines()) == 3
         and {x.name for x in Path("/sys/class/net").iterdir()} == {"lo"},
         "Existing recovery environment changed")
    print("PASS: Only the two disposable test containers removed; existing recovery services unchanged; private synthetic evidence retained")
    print("HOLD: Not a production capture, NAS test or application recovery rehearsal")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("STOP: Rehearsal failed; preserve private evidence and disposable state; no blind retry")
        raise SystemExit(1)
