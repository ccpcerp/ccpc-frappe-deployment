#!/usr/bin/env python3
"""Synthetic dump/restore rehearsal, ONLY on the isolated ccpc-recovery guest.

No production/DEVELOPMENT connection, existing site, NAS or external network.
Pins the observed guest image and matching production filesystem layers.
Scoped compatibility test; image configuration equivalence is not established.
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

PRODUCTION_IMAGE = "sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
IMAGE = "sha256:0584f8a9edf68610996bd212f9fa3c45fe4fb85f53f1569de3311a15990227b6"
LAYERS = [
    "sha256:f103cd120fdd6cbc7f3d0e1d5bfb3e16290c32ead7b822d15c34460ecdf64b29",
    "sha256:e4f3a5a0a1ec44e905a0b47e05a2d65e61e4523135027da530d50b9477a8a8e7",
    "sha256:a1c7033d88714ba69f6e815302725542d8544d8ab52bbc861d353a3c922405b8",
    "sha256:3f91f2afb6267e2332e3c643ddcc872916041f43644d94573808939a90ae8936",
    "sha256:259f73474c86969f0cc80d27ffc425bbe4202f935201fbf18759ac270c461b67",
    "sha256:789d6c99d5648e8c2c8e26925fa0fcecc97cc70d1c2a70082cca738e430652f7",
    "sha256:42033ca34cfab2e25535bebac824b541b229ac06d89069b15c9f60cc079d24d8",
    "sha256:f77f2e4e09c8dc00eab6477e59293da2a4bfd1155b65c066e7297f6c89dc30da"
]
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


def service_snapshot(record):
    # Docker mount enumeration order is not a storage identity property.
    # Preserve every mount field, normalizing only list ordering.
    mounts = sorted(record["Mounts"],
                    key=lambda m: json.dumps(m, sort_keys=True))
    return [record["Id"], record["Image"], record["State"]["StartedAt"], mounts]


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
    names = ("ccpc-recovery-mariadb", "ccpc-recovery-redis-cache",
             "ccpc-recovery-redis-queue", "ccpc-rollback-proof-mariadb-20261203")

    def existing():
        records = [json.loads(docker("inspect", name))[0] for name in names]
        need(all(r["Name"] == "/" + name and r["State"]["Running"]
                 for name, r in zip(names, records)), "Expected recovery service not running")
        need(records[3]["Image"] == IMAGE
             and records[3]["HostConfig"]["NetworkMode"] == "none",
             "Rollback proof identity or isolation mismatch")
        ids = {r["Id"] for r in records}
        need(set(docker("ps", "-aq", "--no-trunc").splitlines()) == ids
             and set(docker("ps", "-q", "--no-trunc").splitlines()) == ids,
             "Recovery service inventory changed")
        return [service_snapshot(r) for r in records]

    baseline = existing()
    print("PASS: Four named recovery services verified, including preserved rollback proof", flush=True)
    image = json.loads(docker("image", "inspect", IMAGE))[0]
    need(image["Id"] == IMAGE and image["Architecture"] == "amd64"
         and image["Os"] == "linux" and image["RootFS"]["Layers"] == LAYERS,
         "Pinned guest image or production layer sequence mismatch")
    print("PASS: Pinned guest image and eight production filesystem layers; scoped compatibility only", flush=True)
    os.umask(0o077)
    tag = uuid.uuid4().hex[:16]
    work = Path(tempfile.mkdtemp(prefix="ccpc-backup-rehearsal-", dir="/var/tmp"))
    print("Private synthetic rehearsal:", work, flush=True)
    (work / "services-before.json").write_text(json.dumps(baseline, sort_keys=True, indent=2) + "\n")
    secret = work / "root-secret"
    secret.write_text(secrets.token_hex(32) + "\n")
    src = create(tag, "source", secret)
    dst = create(tag, "restore", secret)
    for cid in (src, dst):
        need("11.8.8-MariaDB-ubu2404" in docker("exec", cid, "mariadbd", "--version"),
             "Unexpected disposable MariaDB version")
    volumes = lambda cid: {m["Name"] for m in inspect(cid, tag, secret)["Mounts"] if m["Type"] == "volume"}
    need(not volumes(src) & volumes(dst), "Shared disposable DB volumes")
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
    after = existing()
    (work / "services-after.json").write_text(json.dumps(after, sort_keys=True, indent=2) + "\n")
    need(after == baseline, "Existing recovery service identity or mounts changed")
    need({x.name for x in Path("/sys/class/net").iterdir()} == {"lo"},
         "Recovery guest network isolation changed")
    print("PASS: Only the two disposable test containers removed; existing recovery services unchanged; private synthetic evidence retained")
    print("HOLD: Not a production capture, NAS test or application recovery rehearsal")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__,
              "; preserve private evidence and disposable state; no blind retry")
        raise SystemExit(1)
