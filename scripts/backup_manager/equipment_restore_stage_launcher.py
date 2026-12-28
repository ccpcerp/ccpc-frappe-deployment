"""Exact-source read-only NAS staging launcher for fresh equipment release restore.
No database, application, service, production backup, NAS write, or transfer.
Requires separate real-data staging authorization and local confirmation.
Creates only a new root-private local staging directory and checked archive.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import types

LAUNCHER_BLOB = "b088ce599f3291879292b3d5b1e7bf042681bbda"
INPUT_BLOB = "0ea860df36707c034d9eb91d6c21949e69650c3c"
INPUT_SOURCE = "\"\"\"Review-only input verification and private transfer for managed restore.\nNo Docker, SQL execution, network, NAS mount, service control or live CLI.\nCaller must authenticate exact code and provide trusted private paths and,\nfor NAS retrieval, the separately reviewed read-only mount/identity guard.\nNever unpack or import directly into an existing recovery or production site.\n\"\"\"\nimport base64\nimport gzip\nimport hashlib\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport shutil\nimport stat\nimport tarfile\n\nfrom backup_set import FILES, read_file, unique, verify\nfrom capture_local import encode, syncdir\nfrom publish_nas import copy_file\n\nEXPECTED = {\n    \"manifest\": \"84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69\",\n    \"target\": \"e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb\",\n    \"run_id\": \"b8233230eba346c38f202b0ec5f923af\",\n    \"class\": \"daily\", \"captured_at\": \"2026-12-05T01:10:10.205902+00:00\",\n}\nMAINTENANCE_RUN = \"c6f5696a5c403f456aeb56e7d993a779\"\nRELEASE = \"8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2\"\nMEMBERS = FILES | {\"manifest.json\", \"COMPLETE\"}\nMAX_BYTES = 4 * 1024**3  # conservative review limit, not measured actual size\nMAX_ENTRIES = 100000\nCHUNK = 1024 * 1024\n\n\ndef need(ok, message):\n    if not ok:\n        raise ValueError(message)\n\n\ndef private(path):\n    path = Path(path)\n    s = path.lstat()\n    need(path.is_absolute() and path.resolve() == path and\n         stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid() and\n         stat.S_IMODE(s.st_mode) == 0o700, \"Unsafe private restore directory\")\n\n\ndef metadata(path):\n    _, _, raw = read_file(path, 1024 * 1024)\n    return json.loads(raw, object_pairs_hook=unique)\n\n\ndef read_stream(stream, maximum):\n    size = 0\n    h = hashlib.sha256()\n    for block in iter(lambda: stream.read(CHUNK), b\"\"):\n        size += len(block)\n        need(size <= maximum, \"Restore stream exceeds review limit\")\n        h.update(block)\n    return size, h.hexdigest()\n\n\ndef archive_inventory(path):\n    \"\"\"Validate exact managed files/ layout; never extract or trust tar modes.\"\"\"\n    entries = {}\n    total = 0\n    with tarfile.open(path, \"r:\") as tf:\n        for m in tf:\n            parts = m.name.split(\"/\")\n            need(len(entries) < MAX_ENTRIES and parts[0] == \"files\" and\n                 not any(p in (\"\", \".\", \"..\") or \"\\\\\" in p or\n                         any(ord(c) < 32 or ord(c) == 127 for c in p)\n                         for p in parts) and m.name not in entries and\n                 not m.issparse() and (m.isdir() or m.isfile()),\n                 \"Unsafe managed attachment archive\")\n            if m.isdir():\n                need(m.size == 0, \"Unexpected attachment directory data\")\n                entries[m.name] = (\"dir\", 0, None)\n            else:\n                need(m.name != \"files\" and 0 <= m.size <= MAX_BYTES - total,\n                     \"Attachment size exceeds review limit\")\n                with tf.extractfile(m) as f:\n                    size, digest = read_stream(f, m.size)\n                need(size == m.size, \"Truncated attachment\")\n                total += size\n                entries[m.name] = (\"file\", size, digest)\n    need(entries.get(\"files\") == (\"dir\", 0, None), \"Missing attachment root\")\n    for name in entries:\n        if name != \"files\":\n            need(entries.get(name.rsplit(\"/\", 1)[0], (None,))[0] == \"dir\",\n                 \"Attachment parent missing or not a directory\")\n    return {\"files\": sum(v[0] == \"file\" for v in entries.values()),\n            \"bytes\": total, \"inventory\": entries}\n\n\ndef validate_set(directory, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):\n    \"\"\"Pure verification of trusted stable paths. Returns only safe aggregate data.\n    Does not prove SQL semantics, restored records, application or decryption.\n    \"\"\"\n    p = Path(directory)\n    need(p.is_absolute() and p.resolve() == p, \"Unsafe restore source path\")\n    need(verify(p, expected[\"target\"], expected[\"manifest\"]) == expected,\n         \"Wrong managed backup receipt\")\n    cfg = metadata(p / \"site-config.json\")\n    rec = metadata(p / \"recovery.json\")\n    need(isinstance(cfg, dict) and set(cfg) == {\"common\", \"site\"} and\n         all(isinstance(v, dict) for v in cfg.values()), \"Wrong config bundle\")\n    need(isinstance(rec, dict) and rec.get(\"target\") == expected[\"target\"] and\n         rec.get(\"maintenance_run\") == maintenance_run,\n         \"Wrong capture metadata\")\n    enrolled = rec.get(\"enrolled_record\")\n    need(isinstance(enrolled, dict) and\n         hashlib.sha256(encode(enrolled)).hexdigest() == expected[\"target\"] and\n         enrolled.get(\"release\") == RELEASE and enrolled.get(\"site\") == \"ccpcerp.local\",\n         \"Wrong enrolled release record\")\n    common, site = cfg[\"common\"], cfg[\"site\"]\n    need(hashlib.sha256(json.dumps([common, site], sort_keys=True).encode()).hexdigest()\n         == enrolled.get(\"config_sha256\"), \"Archived config identity mismatch\")\n    effective = dict(common, **site)\n    schema = effective.get(\"db_name\")\n    need(isinstance(schema, str) and re.fullmatch(\"[A-Za-z0-9_]{1,64}\", schema)\n         and schema.lower() not in (\"mysql\", \"sys\", \"information_schema\", \"performance_schema\")\n         and schema == enrolled.get(\"database\") and effective.get(\"db_type\") == \"mariadb\",\n         \"Wrong archived database identity\")\n    key = site.get(\"encryption_key\")\n    need(isinstance(key, str) and re.fullmatch(\"[A-Za-z0-9_-]{43}=\", key)\n         and len(base64.urlsafe_b64decode(key)) == 32, \"Invalid archived encryption key\")\n    with gzip.open(p / \"database.sql.gz\", \"rb\") as f:\n        sql_size, _ = read_stream(f, MAX_BYTES)\n    need(sql_size > 0, \"Empty SQL payload\")\n    archives = {}\n    for kind in (\"public\", \"private\"):\n        inv = archive_inventory(p / (kind + \"-files.tar\"))\n        archives[kind] = {k: inv[k] for k in (\"files\", \"bytes\")}\n    need(verify(p, expected[\"target\"], expected[\"manifest\"]) == expected,\n         \"Backup changed during input validation\")\n    return {\"receipt\": dict(expected), \"sql_bytes\": sql_size,\n            \"attachments\": archives, \"config_identity\": \"PASS\",\n            \"restore_verified\": False}\n\n\ndef package(directory, destination, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):\n    \"\"\"Private tar of exactly seven authenticated members; no remote writes.\n    Caller creates a fresh root-private directory, sets umask 077 and owns lock.\n    \"\"\"\n    p, dst = Path(directory), Path(destination)\n    private(dst.parent)\n    need(not os.path.lexists(dst), \"Transfer already exists\")\n    report = validate_set(p, expected, maintenance_run)\n    total = sum((p / n).stat().st_size for n in MEMBERS)\n    need(0 < total <= MAX_BYTES, \"Transfer exceeds review limit\")\n    with dst.open(\"xb\") as out:\n        os.fchmod(out.fileno(), 0o600)\n        with tarfile.open(fileobj=out, mode=\"w\") as tf:\n            for name in sorted(MEMBERS):\n                fd = os.open(p / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n                with os.fdopen(fd, \"rb\") as f:\n                    s = os.fstat(f.fileno())\n                    need(stat.S_ISREG(s.st_mode), \"Nonregular transfer member\")\n                    m = tarfile.TarInfo(name)\n                    m.size, m.mode = s.st_size, 0o600\n                    tf.addfile(m, f)\n        out.flush()\n        os.fsync(out.fileno())\n    syncdir(dst.parent)\n    need(validate_set(p, expected, maintenance_run) == report, \"Source changed during packaging\")\n    return report\n\n\n\ndef verify_transfer(archive, source, expected=EXPECTED):\n    \"\"\"Verify exact packaged bytes against independently authenticated source.\n    No second extracted copy or mutation. Source and archive parent are private.\n    \"\"\"\n    archive, source = Path(archive), Path(source)\n    private(archive.parent)\n    private(source)\n    need(verify(source, expected[\"target\"], expected[\"manifest\"]) == expected,\n         \"Transfer source receipt mismatch\")\n    members = {n: read_file(source / n)[:2] for n in MEMBERS}\n    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    with os.fdopen(fd, \"rb\") as inp:\n        s = os.fstat(inp.fileno())\n        need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and\n             stat.S_IMODE(s.st_mode) == 0o600 and\n             0 < s.st_size <= MAX_BYTES + 1024**2, \"Invalid private transfer archive\")\n        with tarfile.open(fileobj=inp, mode=\"r:\") as tf:\n            seen = set()\n            for m in tf:\n                need(m.name in members and m.name not in seen and m.isfile()\n                     and not m.issparse() and m.size == members[m.name][0],\n                     \"Unexpected transfer member\")\n                seen.add(m.name)\n                with tf.extractfile(m) as f:\n                    need(read_stream(f, m.size) == members[m.name], \"Transfer member mismatch\")\n            need(seen == MEMBERS, \"Missing transfer members\")\n        inp.seek(0)\n        size, digest = read_stream(inp, MAX_BYTES + 1024**2)\n        after = os.fstat(inp.fileno())\n        fingerprint = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)\n        need(size == s.st_size and fingerprint(s) == fingerprint(after) ==\n             fingerprint(archive.lstat()), \"Transfer archive changed\")\n    need(verify(source, expected[\"target\"], expected[\"manifest\"]) == expected,\n         \"Transfer source changed\")\n    return {\"bytes\": size, \"sha256\": digest}\n\n\ndef unpack(archive, directory, expected=EXPECTED, maintenance_run=MAINTENANCE_RUN):\n    \"\"\"Exclusive private unpack for an independently verified transfer archive.\n    No extractall, arbitrary path, link, mode or overwrite. Preserve failed state.\n    \"\"\"\n    archive, dst = Path(archive), Path(directory)\n    private(dst.parent)\n    private(archive.parent)\n    need(not os.path.lexists(dst), \"Restore input already exists\")\n    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    with os.fdopen(fd, \"rb\") as inp:\n        s = os.fstat(inp.fileno())\n        need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and\n             stat.S_IMODE(s.st_mode) == 0o600 and\n             0 < s.st_size <= MAX_BYTES + 1024**2, \"Invalid private transfer archive\")\n        with tarfile.open(fileobj=inp, mode=\"r:\") as tf:\n            seen = set()\n            total = 0\n            dst.mkdir(mode=0o700)\n            syncdir(dst.parent)\n            for m in tf:\n                need(m.name in MEMBERS and m.name not in seen and m.isfile() and\n                     not m.issparse() and 0 < m.size <= MAX_BYTES - total,\n                     \"Unexpected transfer member\")\n                seen.add(m.name)\n                total += m.size\n                with tf.extractfile(m) as f, (dst / m.name).open(\"xb\") as out:\n                    os.fchmod(out.fileno(), 0o600)\n                    shutil.copyfileobj(f, out, CHUNK)\n                    need(out.tell() == m.size, \"Truncated transfer member\")\n                    out.flush()\n                    os.fsync(out.fileno())\n            need(seen == MEMBERS, \"Missing transfer members\")\n        after = os.fstat(inp.fileno())\n        fingerprint = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)\n        need(fingerprint(s) == fingerprint(after) == fingerprint(archive.lstat()),\n             \"Transfer archive changed\")\n    syncdir(dst)\n    return validate_set(dst, expected, maintenance_run)\n\n\ndef stage_readonly(root, destination, assert_mount, expected=EXPECTED,\n                   maintenance_run=MAINTENANCE_RUN):\n    \"\"\"Copy exact set from a caller-owned verified RO mount, without mounting.\n    Destination parent must be private and fresh. Preserve partials on failure.\n    \"\"\"\n    root, dst = Path(root), Path(destination)\n    private(dst.parent)\n    identity = assert_mount(root, \"ro\")\n    need(identity is not None and root.stat().st_dev != dst.parent.stat().st_dev,\n         \"Independent read-only NAS source not established\")\n    source = root / expected[\"run_id\"]\n    need(not os.path.lexists(dst), \"Restore input already exists\")\n    report = validate_set(source, expected, maintenance_run)\n    def guard():\n        need(assert_mount(root, \"ro\") == identity, \"Read-only NAS identity changed\")\n    guard()\n    dst.mkdir(mode=0o700)\n    syncdir(dst.parent)\n    for name in sorted(MEMBERS):\n        guard()\n        copy_file(source / name, dst / name)\n        os.chmod(dst / name, 0o600)\n    syncdir(dst)\n    guard()\n    need(validate_set(dst, expected, maintenance_run) == report and\n         validate_set(source, expected, maintenance_run) == report,\n         \"Read-only NAS copy mismatch\")\n    guard()\n    return report\n"
APPROVAL = "owner-approved-equipment-recovery-staging-2026-12-28"
EXPECTED = {"captured_at": "2026-12-28T09:31:08.074363+00:00", "class": "daily",
    "manifest": "eda1129592bb50e26265f7a54cd69040f81253d78f1690c5cb902a5458ef16f6",
    "run_id": "4a049a62e9424365bd3103e6f43c3ff7",
    "target": "4e5ca17e4bf1860a5da12435526a683ba24318e04af83f6d07af46ff3d593472"}
MAINTENANCE_RUN = "dec28028e9c44743b33d44aef21a1180"


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def check_source():
    data = INPUT_SOURCE.encode("utf-8")
    need(blob(data) == INPUT_BLOB, "Restore input source mismatch")
    return compile(data, "<ccpc-restore-input>", "exec")


def load(staged):
    with os.fdopen(os.open(staged, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0 < s.st_size <= 65536,
             "Invalid staged capture launcher")
        raw = f.read(65537)
        need(len(raw) == s.st_size and blob(raw) == LAUNCHER_BLOB,
             "Staged capture launcher mismatch")
    env = {"__name__": "ccpc_pinned_capture_launcher", "__file__": str(staged)}
    exec(compile(raw, str(staged), "exec"), env)
    env["host_guard"]()
    modules = env["load"]()
    need("restore_input" not in sys.modules, "Unexpected preloaded restore input")
    ri = types.ModuleType("restore_input")
    exec(check_source(), ri.__dict__)
    return env, modules, ri


def stage(m, ri, confirm, approval):
    need(approval == APPROVAL, "Separate restore staging approval required")
    mount_type = m["nas_mount"].NasMount
    mount_type.preflight()
    confirm("APPROVE READ-ONLY NAS STAGING " + EXPECTED["run_id"] +
            "; PRIVATE LOCAL COPY ONLY; NO RESTORE OR TRANSFER")
    sc = m["service_control"]
    root = m["active_target"].RUN
    dest = root / ("restore-stage-" + EXPECTED["run_id"])
    with sc.exclusive_lock(sc.LOCK):
        ri.private(root)
        need(not os.path.lexists(dest), "Prior restore stage exists; preserve it")
        mount = mount_type()
        with mount.mount("ro") as remote:
            mount.assert_mount(remote, "ro")
            source = Path(remote) / EXPECTED["run_id"]
            report = ri.validate_set(source, EXPECTED, MAINTENANCE_RUN)
            total = sum((source / n).stat().st_size for n in ri.MEMBERS)
            capacity = os.statvfs(root)
            need(0 < total <= ri.MAX_BYTES and
                 capacity.f_bavail * capacity.f_frsize >= 2 * total + 64 * 1024**2
                 and capacity.f_favail >= 32, "Insufficient private local staging capacity")
            dest.mkdir(mode=0o700)
            ri.syncdir(root)
            copied = ri.stage_readonly(remote, dest / "input", mount.assert_mount, EXPECTED, MAINTENANCE_RUN)
            need(copied == report, "Read-only NAS staged receipt mismatch")
        print("PASS: Exact NAS source copied and read-only mount closed", flush=True)
        archive = dest / "managed-backup.tar"
        need(ri.package(dest / "input", archive, EXPECTED, MAINTENANCE_RUN) == report, "Transfer preparation mismatch")
        receipt = ri.verify_transfer(archive, dest / "input", EXPECTED)
        m["capture_local"].write(dest / "transfer-receipt.json",
            m["capture_local"].encode({"backup": report, "transfer": receipt}))
        ri.syncdir(dest)
        print("PASS: Private transfer archive independently verified", flush=True)
        print("STAGE:", str(dest), flush=True)
        print("TRANSFER:", json.dumps(receipt, sort_keys=True), flush=True)
        print("INPUT:", json.dumps(report, sort_keys=True), flush=True)
        print("HOLD: Root-private local copy only; no restore or transfer", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("check", "stage"))
    p.add_argument("--approval-ref")
    p.add_argument("--launcher", type=Path)
    a = p.parse_args()
    check_source()
    if a.mode == "check":
        need(a.approval_ref is None and a.launcher is None, "Check accepts no live arguments")
        print("PASS: Exact embedded source and syntax; no live access")
        return
    need(a.approval_ref == APPROVAL, "Separate restore staging approval required")
    need(a.launcher is not None, "Exact pinned launcher path required")
    env, m, ri = load(a.launcher)
    stage(m, ri, env["confirm"], a.approval_ref)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Paths, raw JSON, SQL and credentials never printed on failure.
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, flush=True)
        print("HOLD: Preserve any stage; no retry or restore", flush=True)
        raise SystemExit(1)
