"""Local backup producer for a verified, already quiesced source.

Library only. No live adapter, service stop/start, mount, retention or CLI.
Caller must hold exclusive operational lock and verify all writers held.
"""
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

FILES = ("database.sql.gz", "public-files.tar", "private-files.tar",
         "site-config.json", "recovery.json")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def dump_command(cid, schema):
    require(re.fullmatch(r"[0-9a-f]{64}", cid) is not None, "Invalid DB identity")
    require(re.fullmatch(r"[A-Za-z0-9_]{1,64}", schema) is not None, "Invalid schema")
    return ("docker", "--host", "unix:///var/run/docker.sock", "exec", cid,
            "sh", "-c", 'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; '
            'exec mariadb-dump --protocol=socket -uroot --lock-all-tables --quick '
            '--routines --events --triggers --databases "$1"', "sh", schema)


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def encode(data):
    return (json.dumps(data, sort_keys=True, allow_nan=False) + "\n").encode()


def private_dir(path):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid()
            and not s.st_mode & 0o077, "Expected private trusted directory")


def archive(source, dest):
    require(stat.S_ISDIR(source.lstat().st_mode), "Invalid attachment directory")

    def regular_only(info):
        require(info.isdir() or info.isfile(), "Unsupported attachment entry")
        return info

    with dest.open("xb") as f:
        with tarfile.open(fileobj=f, mode="w", dereference=False) as tf:
            tf.add(source, arcname="files", filter=regular_only)
        f.flush()
        os.fsync(f.fileno())
    with tarfile.open(dest, "r:") as tf:
        seen = set()
        for info in tf:
            parts = info.name.split("/")
            require(parts[0] == "files" and not any(p in ("", ".", "..") for p in parts)
                    and info.name not in seen and (info.isdir() or info.isfile()),
                    "Unsafe attachment archive")
            seen.add(info.name)
            if info.isfile():
                with tf.extractfile(info) as f:
                    while f.read(1024 * 1024):
                        pass
        require("files" in seen, "Missing attachment root")


def file_entry(path):
    h = hashlib.sha256()
    count = 0
    with path.open("rb") as f:
        for data in iter(lambda: f.read(1024 * 1024), b""):
            count += len(data)
            h.update(data)
    require(count > 0, "Empty backup artifact")
    return {"bytes": count, "sha256": h.hexdigest()}


def produce(root, site, target, backup_class, metadata, check_quiet, dump, verify):
    """Trusted local Linux paths; caller supplies actual live identity/writer guard.

    dump(raw_path) writes a complete native SQL file or raises.
    verify(directory, target) is the separately reviewed backup_set.verify.
    No failure cleanup or automatic service resumption.
    """
    root, site = Path(root), Path(site)
    private_dir(root)
    require(re.fullmatch(r"[0-9a-f]{64}", target) is not None, "Invalid target")
    require(backup_class in ("daily", "pre-upgrade"), "Invalid backup class")
    require(isinstance(metadata, dict) and metadata.get("target") == target,
            "Recovery metadata target mismatch")
    require(site.name == "ccpcerp.local", "Wrong site")
    check_quiet()
    run = uuid.uuid4().hex
    partial, final = root / (".partial-" + run), root / run
    partial.mkdir(mode=0o700)
    syncdir(root)
    raw = partial / "database.sql.incomplete"
    dump(raw)
    check_quiet()
    require(stat.S_ISREG(raw.lstat().st_mode) and raw.stat().st_size > 0, "Invalid dump")
    with raw.open("rb") as src, (partial / FILES[0]).open("xb") as dest:
        with gzip.GzipFile(fileobj=dest, mode="wb", mtime=0, filename="") as gz:
            shutil.copyfileobj(src, gz, 1024 * 1024)
        dest.flush()
        os.fsync(dest.fileno())
    with gzip.open(partial / FILES[0], "rb") as f:
        while f.read(1024 * 1024):
            pass
    raw.unlink()  # only our own redundant intermediate, never another backup
    for folder, name in (("public", FILES[1]), ("private", FILES[2])):
        check_quiet()
        archive(site / folder / "files", partial / name)
    common = json.loads((site.parent / "common_site_config.json").read_bytes())
    cfg = json.loads((site / "site_config.json").read_bytes())
    require(isinstance(common, dict) and isinstance(cfg, dict)
            and isinstance(cfg.get("encryption_key"), str) and cfg["encryption_key"],
            "Missing configuration/key")
    write(partial / FILES[3], encode({"common": common, "site": cfg}))
    write(partial / FILES[4], encode(metadata))
    check_quiet()
    manifest = encode(dict(schema=1, site=site.name, target=target, run_id=run,
                           captured_at=datetime.now(timezone.utc).isoformat(),
                           files={name: file_entry(partial / name) for name in FILES},
                           **{"class": backup_class}))
    write(partial / "manifest.json", manifest)
    write(partial / "COMPLETE", (hashlib.sha256(manifest).hexdigest() + "\n").encode())
    syncdir(partial)
    receipt = verify(partial, target)
    check_quiet()
    require(not os.path.lexists(final), "Backup destination already exists")
    # Root is private and exclusively locked by caller; no other publisher allowed.
    partial.rename(final)
    syncdir(root)
    return final, receipt


def native_dump(cid, schema, raw, log, timeout=900):
    """For a reviewed live adapter only. Private log; no credentials in argv."""
    with Path(raw).open("xb") as out, Path(log).open("xb") as err:
        result = subprocess.run(dump_command(cid, schema), stdout=out, stderr=err,
                                timeout=timeout, check=False)
        require(result.returncode == 0, "Native dump failed")
        out.flush()
        os.fsync(out.fileno())
