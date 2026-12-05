"""Review-only input verification and private transfer for managed restore.
No Docker, SQL execution, network, NAS mount, service control or live CLI.
Caller must authenticate exact code and provide trusted private paths and,
for NAS retrieval, the separately reviewed read-only mount/identity guard.
Never unpack or import directly into an existing recovery or production site.
"""
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile

from backup_set import FILES, read_file, unique, verify
from capture_local import encode, syncdir
from publish_nas import copy_file

EXPECTED = {
    "manifest": "84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69",
    "target": "e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb",
    "run_id": "b8233230eba346c38f202b0ec5f923af",
    "class": "daily", "captured_at": "2026-12-05T01:10:10.205902+00:00",
}
MAINTENANCE_RUN = "c6f5696a5c403f456aeb56e7d993a779"
RELEASE = "8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"
MEMBERS = FILES | {"manifest.json", "COMPLETE"}
MAX_BYTES = 4 * 1024**3  # conservative review limit, not measured actual size
MAX_ENTRIES = 100000
CHUNK = 1024 * 1024


def need(ok, message):
    if not ok:
        raise ValueError(message)


def private(path):
    path = Path(path)
    s = path.lstat()
    need(path.is_absolute() and path.resolve() == path and
         stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid() and
         stat.S_IMODE(s.st_mode) == 0o700, "Unsafe private restore directory")


def metadata(path):
    _, _, raw = read_file(path, 1024 * 1024)
    return json.loads(raw, object_pairs_hook=unique)


def read_stream(stream, maximum):
    size = 0
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(CHUNK), b""):
        size += len(block)
        need(size <= maximum, "Restore stream exceeds review limit")
        h.update(block)
    return size, h.hexdigest()


def archive_inventory(path):
    """Validate exact managed files/ layout; never extract or trust tar modes."""
    entries = {}
    total = 0
    with tarfile.open(path, "r:") as tf:
        for m in tf:
            parts = m.name.split("/")
            need(len(entries) < MAX_ENTRIES and parts[0] == "files" and
                 not any(p in ("", ".", "..") or "\\" in p or
                         any(ord(c) < 32 or ord(c) == 127 for c in p)
                         for p in parts) and m.name not in entries and
                 not m.issparse() and (m.isdir() or m.isfile()),
                 "Unsafe managed attachment archive")
            if m.isdir():
                need(m.size == 0, "Unexpected attachment directory data")
                entries[m.name] = ("dir", 0, None)
            else:
                need(m.name != "files" and 0 <= m.size <= MAX_BYTES - total,
                     "Attachment size exceeds review limit")
                with tf.extractfile(m) as f:
                    size, digest = read_stream(f, m.size)
                need(size == m.size, "Truncated attachment")
                total += size
                entries[m.name] = ("file", size, digest)
    need(entries.get("files") == ("dir", 0, None), "Missing attachment root")
    for name in entries:
        if name != "files":
            need(entries.get(name.rsplit("/", 1)[0], (None,))[0] == "dir",
                 "Attachment parent missing or not a directory")
    return {"files": sum(v[0] == "file" for v in entries.values()),
            "bytes": total, "inventory": entries}


def validate_set(directory, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):
    """Pure verification of trusted stable paths. Returns only safe aggregate data.
    Does not prove SQL semantics, restored records, application or decryption.
    """
    p = Path(directory)
    need(p.is_absolute() and p.resolve() == p, "Unsafe restore source path")
    need(verify(p, expected["target"], expected["manifest"]) == expected,
         "Wrong managed backup receipt")
    cfg = metadata(p / "site-config.json")
    rec = metadata(p / "recovery.json")
    need(isinstance(cfg, dict) and set(cfg) == {"common", "site"} and
         all(isinstance(v, dict) for v in cfg.values()), "Wrong config bundle")
    need(isinstance(rec, dict) and rec.get("target") == expected["target"] and
         rec.get("maintenance_run") == maintenance_run,
         "Wrong capture metadata")
    enrolled = rec.get("enrolled_record")
    need(isinstance(enrolled, dict) and
         hashlib.sha256(encode(enrolled)).hexdigest() == expected["target"] and
         enrolled.get("release") == RELEASE and enrolled.get("site") == "ccpcerp.local",
         "Wrong enrolled release record")
    common, site = cfg["common"], cfg["site"]
    need(hashlib.sha256(json.dumps([common, site], sort_keys=True).encode()).hexdigest()
         == enrolled.get("config_sha256"), "Archived config identity mismatch")
    effective = dict(common, **site)
    schema = effective.get("db_name")
    need(isinstance(schema, str) and re.fullmatch("[A-Za-z0-9_]{1,64}", schema)
         and schema.lower() not in ("mysql", "sys", "information_schema", "performance_schema")
         and schema == enrolled.get("database") and effective.get("db_type") == "mariadb",
         "Wrong archived database identity")
    key = site.get("encryption_key")
    need(isinstance(key, str) and re.fullmatch("[A-Za-z0-9_-]{43}=", key)
         and len(base64.urlsafe_b64decode(key)) == 32, "Invalid archived encryption key")
    with gzip.open(p / "database.sql.gz", "rb") as f:
        sql_size, _ = read_stream(f, MAX_BYTES)
    need(sql_size > 0, "Empty SQL payload")
    archives = {}
    for kind in ("public", "private"):
        inv = archive_inventory(p / (kind + "-files.tar"))
        archives[kind] = {k: inv[k] for k in ("files", "bytes")}
    need(verify(p, expected["target"], expected["manifest"]) == expected,
         "Backup changed during input validation")
    return {"receipt": dict(expected), "sql_bytes": sql_size,
            "attachments": archives, "config_identity": "PASS",
            "restore_verified": False}


def package(directory, destination, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):
    """Private tar of exactly seven authenticated members; no remote writes.
    Caller creates a fresh root-private directory, sets umask 077 and owns lock.
    """
    p, dst = Path(directory), Path(destination)
    private(dst.parent)
    need(not os.path.lexists(dst), "Transfer already exists")
    report = validate_set(p, expected, maintenance_run)
    total = sum((p / n).stat().st_size for n in MEMBERS)
    need(0 < total <= MAX_BYTES, "Transfer exceeds review limit")
    with dst.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        with tarfile.open(fileobj=out, mode="w") as tf:
            for name in sorted(MEMBERS):
                fd = os.open(p / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as f:
                    s = os.fstat(f.fileno())
                    need(stat.S_ISREG(s.st_mode), "Nonregular transfer member")
                    m = tarfile.TarInfo(name)
                    m.size, m.mode = s.st_size, 0o600
                    tf.addfile(m, f)
        out.flush()
        os.fsync(out.fileno())
    syncdir(dst.parent)
    need(validate_set(p, expected, maintenance_run) == report, "Source changed during packaging")
    return report



def verify_transfer(archive, source, expected=EXPECTED):
    """Verify exact packaged bytes against independently authenticated source.
    No second extracted copy or mutation. Source and archive parent are private.
    """
    archive, source = Path(archive), Path(source)
    private(archive.parent)
    private(source)
    need(verify(source, expected["target"], expected["manifest"]) == expected,
         "Transfer source receipt mismatch")
    members = {n: read_file(source / n)[:2] for n in MEMBERS}
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        s = os.fstat(inp.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and
             stat.S_IMODE(s.st_mode) == 0o600 and
             0 < s.st_size <= MAX_BYTES + 1024**2, "Invalid private transfer archive")
        with tarfile.open(fileobj=inp, mode="r:") as tf:
            seen = set()
            for m in tf:
                need(m.name in members and m.name not in seen and m.isfile()
                     and not m.issparse() and m.size == members[m.name][0],
                     "Unexpected transfer member")
                seen.add(m.name)
                with tf.extractfile(m) as f:
                    need(read_stream(f, m.size) == members[m.name], "Transfer member mismatch")
            need(seen == MEMBERS, "Missing transfer members")
        inp.seek(0)
        size, digest = read_stream(inp, MAX_BYTES + 1024**2)
        after = os.fstat(inp.fileno())
        fingerprint = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
        need(size == s.st_size and fingerprint(s) == fingerprint(after) ==
             fingerprint(archive.lstat()), "Transfer archive changed")
    need(verify(source, expected["target"], expected["manifest"]) == expected,
         "Transfer source changed")
    return {"bytes": size, "sha256": digest}


def unpack(archive, directory, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):
    """Exclusive private unpack for an independently verified transfer archive.
    No extractall, arbitrary path, link, mode or overwrite. Preserve failed state.
    """
    archive, dst = Path(archive), Path(directory)
    private(dst.parent)
    private(archive.parent)
    need(not os.path.lexists(dst), "Restore input already exists")
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        s = os.fstat(inp.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and
             stat.S_IMODE(s.st_mode) == 0o600 and
             0 < s.st_size <= MAX_BYTES + 1024**2, "Invalid private transfer archive")
        with tarfile.open(fileobj=inp, mode="r:") as tf:
            seen = set()
            total = 0
            dst.mkdir(mode=0o700)
            syncdir(dst.parent)
            for m in tf:
                need(m.name in MEMBERS and m.name not in seen and m.isfile() and
                     not m.issparse() and 0 < m.size <= MAX_BYTES - total,
                     "Unexpected transfer member")
                seen.add(m.name)
                total += m.size
                with tf.extractfile(m) as f, (dst / m.name).open("xb") as out:
                    os.fchmod(out.fileno(), 0o600)
                    shutil.copyfileobj(f, out, CHUNK)
                    need(out.tell() == m.size, "Truncated transfer member")
                    out.flush()
                    os.fsync(out.fileno())
            need(seen == MEMBERS, "Missing transfer members")
        after = os.fstat(inp.fileno())
        fingerprint = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
        need(fingerprint(s) == fingerprint(after) == fingerprint(archive.lstat()),
             "Transfer archive changed")
    syncdir(dst)
    return validate_set(dst, expected, maintenance_run)


def stage_readonly(root, destination, assert_mount, expected=EXPECTED,
                   maintenance_run=MAINTENANCE_RUN):
    """Copy exact set from a caller-owned verified RO mount, without mounting.
    Destination parent must be private and fresh. Preserve partials on failure.
    """
    root, dst = Path(root), Path(destination)
    private(dst.parent)
    identity = assert_mount(root, "ro")
    need(identity is not None and root.stat().st_dev != dst.parent.stat().st_dev,
         "Independent read-only NAS source not established")
    source = root / expected["run_id"]
    need(not os.path.lexists(dst), "Restore input already exists")
    report = validate_set(source, expected, maintenance_run)
    def guard():
        need(assert_mount(root, "ro") == identity, "Read-only NAS identity changed")
    guard()
    dst.mkdir(mode=0o700)
    syncdir(dst.parent)
    for name in sorted(MEMBERS):
        guard()
        copy_file(source / name, dst / name)
        os.chmod(dst / name, 0o600)
    syncdir(dst)
    guard()
    need(validate_set(dst, expected, maintenance_run) == report and
         validate_set(source, expected, maintenance_run) == report,
         "Read-only NAS copy mismatch")
    guard()
    return report
