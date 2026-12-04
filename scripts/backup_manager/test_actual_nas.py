"""One-shot synthetic NAS capability test; no production capture or service changes."""
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import types

STAGE = Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
ENROLL_SHA = "5ea244332a9aa9bc0514b4b6235804ff10d66b31"
RECORD_SHA = "e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"
APPROVAL = "NAS-SYNTHETIC-COMPATIBILITY-ONLY"
TEST_NAME = ".ccpc-nas-compat-20261204-7a05"
SOURCES = (
    ("backup_set", "54054ee4f24d5ee399cf4fbdf023394e72c8affa", "\"\"\"Offline backup integrity checks. No capture, mounts, deletion or authorization.\"\"\"\nimport argparse\nimport hashlib\nimport json\nimport os\nimport re\nimport stat\nfrom datetime import datetime\nfrom pathlib import Path\nfrom zoneinfo import ZoneInfo\n\nFILES = {'database.sql.gz', 'public-files.tar', 'private-files.tar',\n         'site-config.json', 'recovery.json'}\nHEX = re.compile(r'[0-9a-f]{64}')\nMANILA = ZoneInfo('Asia/Manila')\n\n\ndef require(ok, message):\n    if not ok:\n        raise ValueError(message)\n\n\ndef unique(pairs):\n    out = {}\n    for key, value in pairs:\n        require(key not in out, 'duplicate JSON key')\n        out[key] = value\n    return out\n\n\ndef read_file(path, limit=None):\n    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    with os.fdopen(fd, 'rb') as stream:\n        before = os.fstat(stream.fileno())\n        require(stat.S_ISREG(before.st_mode), 'not a regular file')\n        require(before.st_size > 0, 'empty file')\n        h = hashlib.sha256()\n        total = 0\n        data = bytearray()\n        for block in iter(lambda: stream.read(1024 * 1024), b''):\n            total += len(block)\n            require(limit is None or total <= limit, 'metadata too large')\n            h.update(block)\n            if limit is not None:\n                data.extend(block)\n        after = os.fstat(stream.fileno())\n        fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)\n        require(fingerprint(before) == fingerprint(after) == fingerprint(path.lstat())\n                and total == before.st_size, 'file changed while reading')\n        return total, h.hexdigest(), bytes(data)\n\n\ndef verify(directory, target, expected_manifest=None):\n    \"\"\"Trusted, stable private parent paths only; no claim of recoverability.\"\"\"\n    directory = Path(directory)\n    require(stat.S_ISDIR(directory.lstat().st_mode), 'invalid set directory')\n    require({p.name for p in directory.iterdir()} == FILES | {'manifest.json', 'COMPLETE'},\n            'unexpected or missing set members')\n    _, digest, raw = read_file(directory / 'manifest.json', 65536)\n    if expected_manifest is not None:\n        require(digest == expected_manifest, 'manifest mismatch')\n    _, _, marker = read_file(directory / 'COMPLETE', 128)\n    require(marker == (digest + '\\n').encode('ascii'), 'incomplete set')\n    m = json.loads(raw, object_pairs_hook=unique)\n    require(isinstance(m, dict) and set(m) == {'schema', 'site', 'target', 'run_id',\n            'class', 'captured_at', 'files'}, 'invalid manifest fields')\n    require(type(m['schema']) is int and m['schema'] == 1 and m['site'] == 'ccpcerp.local',\n            'wrong schema or site')\n    require(isinstance(target, str) and HEX.fullmatch(target) and m['target'] == target,\n            'wrong active target')\n    require(isinstance(m['run_id'], str) and re.fullmatch(r'[0-9a-f]{32}', m['run_id']),\n            'invalid run ID')\n    require(m['class'] in ('daily', 'pre-upgrade'), 'invalid backup class')\n    when = datetime.fromisoformat(m['captured_at'])\n    require(when.utcoffset() is not None, 'timezone missing')\n    require(isinstance(m['files'], dict) and set(m['files']) == FILES, 'wrong artifact set')\n    for name in sorted(FILES):\n        item = m['files'][name]\n        require(isinstance(item, dict) and set(item) == {'bytes', 'sha256'}\n                and type(item['bytes']) is int and item['bytes'] > 0\n                and isinstance(item['sha256'], str) and HEX.fullmatch(item['sha256']),\n                'invalid artifact metadata')\n        size, sha, _ = read_file(directory / name)\n        require((size, sha) == (item['bytes'], item['sha256']), 'artifact mismatch: ' + name)\n    require(read_file(directory / 'manifest.json', 65536)[1] == digest,\n            'manifest changed during verification')\n    require(read_file(directory / 'COMPLETE', 128)[2] == marker, 'marker changed')\n    return {'manifest': digest, 'target': target, 'run_id': m['run_id'],\n            'class': m['class'], 'captured_at': when.isoformat()}\n\n\ndef verify_pair(local, nas, target):\n    require(not os.path.samefile(local, nas), 'same directory is not independent')\n    first = verify(local, target)\n    second = verify(nas, target, first['manifest'])\n    require(first == second, 'receipt mismatch')\n    return first\n\n\ndef retention_plan(receipts, keep, monthly=False):\n    \"\"\"Group already verified receipts by Manila day/month; report only, never delete.\n\n    Not a prune authorization: caller must prove current local/NAS/monthly success,\n    provenance, approved roots, stable mounts and independent copies first.\n    \"\"\"\n    require(type(keep) is int and keep > 0, 'invalid retention')\n    groups = {}\n    seen = set()\n    for item in receipts:\n        require(item['run_id'] not in seen, 'duplicate run ID')\n        seen.add(item['run_id'])\n        if item['class'] != 'daily':\n            continue\n        when = datetime.fromisoformat(item['captured_at'])\n        require(when.utcoffset() is not None, 'timezone missing')\n        key = when.astimezone(MANILA).strftime('%Y-%m' if monthly else '%Y-%m-%d')\n        groups.setdefault(key, []).append(item['run_id'])\n    retained = sorted(groups, reverse=True)[:keep]\n    return {'keep_periods': retained, 'older_run_ids_for_review': sorted(\n        run for key, runs in groups.items() if key not in retained for run in runs),\n        'deletion_authorized': False}\n\n\ndef main():\n    p = argparse.ArgumentParser(description=__doc__)\n    p.add_argument('local', type=Path)\n    p.add_argument('nas', type=Path)\n    p.add_argument('--target', required=True)\n    args = p.parse_args()\n    try:\n        result = verify_pair(args.local, args.nas, args.target)\n    except (ValueError, OSError, TypeError, KeyError):\n        p.exit(1, 'HOLD: backup integrity verification failed\\n')\n    print(json.dumps({'integrity': 'PASS', 'receipt': result,\n                      'independent_mount_verified': False, 'restore_verified': False,\n                      'deletion_authorized': False}, sort_keys=True))\n\n\nif __name__ == '__main__':\n    main()\n"),
    ("publish_nas", "be33d3be8c0be69996d879a75dc3fa4555d8a3cb", "\"\"\"Verified publication to a separately mounted backup share, library only.\n\nMount adapter is deliberately not supplied: it must enforce a private mount\nnamespace, exact CIFS source, credentials custody, unique mount lifetime,\napproved remote directory, sole writer and separate RO remount. Never fall\nback to a local directory. No pruning or overwrite, including on failure.\n\"\"\"\nimport ctypes\nimport os\nfrom pathlib import Path\nimport re\nimport shutil\nimport stat\n\nfrom backup_set import FILES, verify\nfrom capture_local import private_dir, syncdir\n\n\ndef need(ok, msg):\n    if not ok:\n        raise RuntimeError(msg)\n\n\ndef rename_noreplace(source, dest):\n    # No fallback to ordinary rename (which could replace an existing set).\n    libc = ctypes.CDLL(None, use_errno=True)\n    fn = libc.renameat2\n    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]\n    fn.restype = ctypes.c_int\n    if fn(-100, os.fsencode(source), -100, os.fsencode(dest), 1) != 0:\n        code = ctypes.get_errno()\n        raise OSError(code, \"Atomic no-replace NAS publication failed\")\n\n\ndef copy_file(src, dst):\n    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n    with os.fdopen(fd, \"rb\") as inp:\n        need(stat.S_ISREG(os.fstat(inp.fileno()).st_mode), \"Nonregular source\")\n        with dst.open(\"xb\") as out:\n            shutil.copyfileobj(inp, out, 1024 * 1024)\n            out.flush()\n            os.fsync(out.fileno())\n\n\ndef publish(local, receipt, mount, assert_mount):\n    \"\"\"Caller holds shared operational lock and provides reviewed mount adapter.\n\n    mount(mode) -> context manager yielding the approved remote backup root.\n      Must successfully unmount on exit; separate RW/RO lifetimes, no aliases,\n      no mount propagation, no other writer, no local fallback.\n    assert_mount(root, mode) -> mount identity; rechecks source/type/options,\n      approved path and active mount ownership, raises on mismatch.\n    Return receipt only after a fresh RO mount and verified unmount.\n    \"\"\"\n    local = Path(local)\n    private_dir(local.parent)\n    private_dir(local)\n    target = receipt[\"target\"]\n    first = verify(local, target, receipt[\"manifest\"])\n    need(first == receipt, \"Local receipt mismatch\")\n    run = receipt[\"run_id\"]\n    need(re.fullmatch(\"[0-9a-f]{32}\", run) and local.name == run,\n         \"Local set path mismatch\")\n    members = sorted(FILES) + [\"manifest.json\", \"COMPLETE\"]\n\n    with mount(\"rw\") as root:\n        root = Path(root)\n        identity = assert_mount(root, \"rw\")\n        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)\n             and local.stat().st_dev != root.stat().st_dev,\n             \"NAS mount or independence not established\")\n\n        def guard():\n            need(assert_mount(root, \"rw\") == identity, \"RW mount identity changed\")\n\n        guard()\n        final = root / run\n        partial = root / (\".partial-\" + run)\n        need(not os.path.lexists(final) and not os.path.lexists(partial),\n             \"NAS run already present; preserve state\")\n        partial.mkdir(mode=0o700)\n        syncdir(root)\n        for name in members:\n            guard()\n            copy_file(local / name, partial / name)\n        guard()\n        need(verify(partial, target, first[\"manifest\"]) == first,\n             \"NAS staging verification failed\")\n        need(verify(local, target, first[\"manifest\"]) == first,\n             \"Local set changed during publication\")\n        syncdir(partial)\n        guard()\n        rename_noreplace(partial, final)\n        syncdir(root)\n        guard()\n        need(verify(final, target, first[\"manifest\"]) == first,\n             \"Published NAS set mismatch\")\n\n    with mount(\"ro\") as root:\n        root = Path(root)\n        identity = assert_mount(root, \"ro\")\n        need(identity is not None and stat.S_ISDIR(root.lstat().st_mode)\n             and local.stat().st_dev != root.stat().st_dev,\n             \"RO mount or independence not established\")\n        need(verify(root / run, target, first[\"manifest\"]) == first,\n             \"Independent NAS readback mismatch\")\n        need(assert_mount(root, \"ro\") == identity, \"RO mount identity changed\")\n    return first\n"),
    ("nas_mount", "97d5f344df4c52e6fef088223b69e2424eb31ad1", "\"\"\"Production CIFS mount adapter for publish_nas; library only, no CLI.\n\nInvoke only in a reviewed, separately private mount namespace, under the\nshared maintenance lock and approved publication scope. No creation of NAS\nroots, no deletion, no fallback or credential output. Actual CIFS semantics\nmust be established by a separately scoped test.\n\"\"\"\nfrom contextlib import contextmanager\nimport os\nfrom pathlib import Path\nimport socket\nimport stat\nimport subprocess\nimport tempfile\n\nSHARE = \"//192.168.50.132/ccpcerp-prod_backups\"\nCREDENTIALS = Path(\"/etc/ccpc-prod-nas/credentials\")\nROOT_CLASS = \"daily\"\nRUN = Path(\"/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f\")\n\n\ndef need(ok, msg):\n    if not ok:\n        raise RuntimeError(msg)\n\n\ndef mount_records(text):\n    records = []\n    for line in text.splitlines():\n        left, right = line.split(\" - \", 1)\n        fields, fs = left.split(), right.split()\n        need(len(fields) >= 6 and len(fs) == 3, \"Unexpected mountinfo format\")\n        records.append(dict(id=fields[0], device=fields[2], root=fields[3],\n                            path=fields[4], options=set(fields[5].split(\",\")),\n                            propagation=fields[6:], fstype=fs[0], source=fs[1],\n                            super_options=set(fs[2].split(\",\"))))\n    return records\n\n\ndef records():\n    return mount_records(Path(\"/proc/self/mountinfo\").read_text())\n\n\ndef mount_identity(rows, point, mode):\n    need(mode in (\"ro\", \"rw\"), \"Invalid mount mode\")\n    matches = [r for r in rows if r[\"path\"] == str(point)]\n    need(len(matches) == 1, \"Expected exactly one dedicated mount\")\n    m = matches[0]\n    need(m[\"fstype\"] == \"cifs\" and m[\"source\"] == SHARE and m[\"root\"] == \"/\"\n         and {mode, \"nosuid\", \"nodev\", \"noexec\"} <= m[\"options\"]\n         and (\"ro\" if mode == \"rw\" else \"rw\") not in m[\"options\"]\n         and not any(x.startswith((\"shared:\", \"master:\", \"propagate_from:\"))\n                     for x in m[\"propagation\"])\n         and len([r for r in rows if r[\"source\"] == SHARE]) == 1,\n         \"Wrong NAS mount source, mode or propagation\")\n    need(\"seal\" in m[\"super_options\"], \"SMB encryption not established\")\n    return (m[\"id\"], m[\"device\"], m[\"source\"], mode)\n\n\ndef run(args):\n    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)\n    need(p.returncode == 0, \"NAS mount or unmount command failed\")\n\n\nclass NasMount:\n    def __init__(self):\n        self.point = None\n        self.mode = None\n        self.identity = None\n\n    @staticmethod\n    def preflight():\n        need(os.geteuid() == 0 and os.environ.get(\"SUDO_USER\") == \"ccpcadmin\"\n             and socket.gethostname().split(\".\")[0] == \"ccpcerp-prod\",\n             \"Wrong production host/operator\")\n        need(os.readlink(\"/proc/self/ns/mnt\") != os.readlink(\"/proc/1/ns/mnt\"),\n             \"Separate mount namespace required\")\n        rows = records()\n        need(not any(any(x.startswith((\"shared:\", \"master:\", \"propagate_from:\"))\n                         for x in r[\"propagation\"]) for r in rows),\n             \"Mount namespace is not private\")\n        need(not any(r[\"source\"] == SHARE for r in rows), \"NAS already mounted\")\n        for path, mode, kind in ((RUN.parent, 0o700, stat.S_ISDIR),\n                                 (RUN, 0o700, stat.S_ISDIR),\n                                 (CREDENTIALS.parent, 0o700, stat.S_ISDIR),\n                                 (CREDENTIALS, 0o600, stat.S_ISREG)):\n            s = path.lstat()\n            need(kind(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == mode\n                 and path.resolve() == path, \"Unsafe NAS credential or private path\")\n\n    def assert_mount(self, root, mode):\n        need(self.point is not None and mode == self.mode\n             and Path(root) == self.point / ROOT_CLASS, \"Unexpected NAS root\")\n        current = mount_identity(records(), self.point, mode)\n        need(current == self.identity, \"NAS mount identity changed\")\n        s = Path(root).lstat()\n        need(stat.S_ISDIR(s.st_mode) and Path(root).resolve() == Path(root)\n             and s.st_dev == self.point.stat().st_dev, \"Unsafe NAS class directory\")\n        return current\n\n    @contextmanager\n    def mount(self, mode):\n        need(mode in (\"rw\", \"ro\") and self.point is None, \"Invalid mount lifecycle\")\n        self.preflight()\n        point = Path(tempfile.mkdtemp(prefix=\"nas-backup-\", dir=RUN))\n        self.point, self.mode = point, mode\n        try:\n            # No fallback to weaker SMB or unencrypted transport.\n            options = (\"credentials=\" + str(CREDENTIALS)\n                       + \",vers=3.1.1,sec=ntlmssp,seal,cache=none,\"\n                       + mode + \",nosuid,nodev,noexec,dir_mode=0700,file_mode=0600\")\n            run((\"mount\", \"-t\", \"cifs\", SHARE, str(point), \"-o\", options))\n            self.identity = mount_identity(records(), point, mode)\n            root = point / ROOT_CLASS\n            self.assert_mount(root, mode)\n            yield root\n        finally:\n            # Never unmount a different source or an unverified stacked mount.\n            rows = records()\n            matches = [r for r in rows if r[\"path\"] == str(point)]\n            if matches:\n                need(self.identity is not None\n                     and mount_identity(rows, point, mode) == self.identity,\n                     \"NAS mount uncertain; preserve namespace state for diagnosis\")\n                run((\"umount\", str(point)))\n                need(not any(r[\"path\"] == str(point) for r in records()),\n                     \"NAS unmount not confirmed\")\n            # Preserve private empty mountpoint as evidence; no deletion.\n            self.point, self.mode, self.identity = None, None, None\n"),
)
def need(ok, message):
    if not ok:
        raise RuntimeError(message)

def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()

def checked(path, expected):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_size < 65536, "Invalid staged source")
        data = f.read(65536)
    need(blob(data) == expected, "Source hash mismatch")
    return data

def load():
    data = checked(STAGE / "enroll_active_target.py", ENROLL_SHA)
    for name, expected, source in SOURCES:
        need(blob(source.encode()) == expected, "Embedded source hash mismatch")
    env = {"__name__": "enrollment_library", "__file__": str(STAGE / "enroll_active_target.py")}
    exec(compile(data, env["__file__"], "exec"), env)
    sc = env["modules"](env["probe_bytes"]())
    for name, _, source in SOURCES:
        need(name not in sys.modules, "Unexpected module already loaded")
        mod = types.ModuleType(name)
        mod.__file__ = name + ".py"
        sys.modules[name] = mod
        exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    return sc, sys.modules["nas_mount"], sys.modules["publish_nas"], sys.modules["backup_set"]

def check_test(root, mount, mode, device, expected):
    mount.assert_mount(root, mode)
    test = root / TEST_NAME
    for d in (test, test / "published", test / "collision-source", test / "collision-destination"):
        s = d.lstat()
        need(stat.S_ISDIR(s.st_mode) and s.st_dev == device and d.resolve() == d,
             "Unexpected test directory")
    need({p.name for p in test.iterdir()} == {"published", "collision-source", "collision-destination"},
         "Unexpected test members")
    for name in ("published", "collision-source"):
        d = test / name
        need({p.name for p in d.iterdir()} == {"SYNTHETIC-NOT-A-BACKUP.txt"}, "Unexpected test contents")
        size, digest, _ = sys.modules["backup_set"].read_file(d / "SYNTHETIC-NOT-A-BACKUP.txt", 4096)
        need((size, digest) == expected, "Synthetic checksum mismatch")
    need(not any((test / "collision-destination").iterdir()), "Collision destination changed")
    mount.assert_mount(root, mode)

def main():
    need(sys.argv[1:] == [APPROVAL], "Separate NAS test approval required")
    need(os.geteuid() == 0 and os.environ.get("SUDO_USER") == "ccpcadmin", "Wrong operator")
    os.umask(0o077)
    sc, nas, pub, backup = load()
    print("PASS: Exact GitHub sources verified", flush=True)
    mount = nas.NasMount()
    mount.preflight()
    with sc.exclusive_lock(sc.LOCK):
        record = sc.load_record()
        need(sc.record_id(record) == RECORD_SHA and sc.target.probe() == record,
             "Enrolled production target changed")
        print("PASS: Enrolled production target and existing maintenance lock", flush=True)
        local = nas.RUN / TEST_NAME
        need(not os.path.lexists(local), "Prior NAS test attempt; preserve and review")
        local.mkdir(mode=0o700)
        pub.syncdir(nas.RUN)
        payload = local / "SYNTHETIC-NOT-A-BACKUP.txt"
        data = b"CCPC synthetic NAS capability test. No ERPNext records. Not a backup.\n"
        with payload.open("xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        pub.syncdir(local)
        expected = (len(data), hashlib.sha256(data).hexdigest())
        print("PASS: Private one-shot synthetic test source", flush=True)
        with mount.mount("rw") as root:
            identity = mount.assert_mount(root, "rw")
            device = root.stat().st_dev
            need(device != local.stat().st_dev, "NAS not independent from local disk")
            def guard():
                need(mount.assert_mount(root, "rw") == identity, "RW mount changed")
                rows = [r for r in nas.records() if r["id"] == identity[0]]
                need(len(rows) == 1 and "vers=3.1.1" in rows[0]["super_options"],
                     "SMB 3.1.1 not established")
            guard()
            print("PASS: Private encrypted SMB 3.1.1 RW mount", flush=True)
            test = root / TEST_NAME
            need(not os.path.lexists(test), "Existing NAS test path; preserve")
            test.mkdir(mode=0o700)
            pub.syncdir(root)
            for name in ("staging", "collision-source", "collision-destination"):
                guard()
                (test / name).mkdir(mode=0o700)
            for name in ("staging", "collision-source"):
                guard()
                pub.copy_file(payload, test / name / payload.name)
                size, digest, _ = backup.read_file(test / name / payload.name, 4096)
                need((size, digest) == expected, "Synthetic staging checksum mismatch")
                pub.syncdir(test / name)
            pub.syncdir(test / "collision-destination")
            pub.syncdir(test)
            guard()
            # Empty destination intentionally detects ordinary rename replacement.
            try:
                pub.rename_noreplace(test / "collision-source", test / "collision-destination")
            except OSError as exc:
                need(exc.errno == errno.EEXIST, "No-replace collision unsupported")
            else:
                raise RuntimeError("No-replace collision guard failed")
            need((test / "collision-source").is_dir() and
                 not any((test / "collision-destination").iterdir()), "Collision modified test paths")
            guard()
            pub.rename_noreplace(test / "staging", test / "published")
            pub.syncdir(test)
            pub.syncdir(root)
            check_test(root, mount, "rw", device, expected)
            print("PASS: NAS exclusive writes, file/directory fsync, no-replace collision and publication", flush=True)
        print("PASS: RW mount disconnected", flush=True)
        with mount.mount("ro") as root:
            identity = mount.assert_mount(root, "ro")
            rows = [r for r in nas.records() if r["id"] == identity[0]]
            need(len(rows) == 1 and "vers=3.1.1" in rows[0]["super_options"],
                 "RO SMB 3.1.1 not established")
            device = root.stat().st_dev
            need(device != local.stat().st_dev, "RO NAS not independent from local disk")
            check_test(root, mount, "ro", device, expected)
            print("PASS: Fresh encrypted RO remount and synthetic checksum readback", flush=True)
        need(not any(r["source"] == nas.SHARE for r in nas.records()), "NAS mount still present")
        need(sc.load_record() == record and sc.target.probe() == record, "Production target changed")
        with (local / "PASS").open("xb") as f:
            f.write((expected[1] + "\n").encode())
            f.flush()
            os.fsync(f.fileno())
        pub.syncdir(local)
        print("PASS: NAS disconnected; enrolled production target unchanged")
        print("Synthetic evidence:", TEST_NAME)
        print("HOLD: No actual ERPNext backup, service suspension, deletion or scheduling")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP: NAS test not confirmed; preserve evidence; no retry:", type(exc).__name__,
              str(exc) if isinstance(exc, RuntimeError) else "")
        raise SystemExit(1)
