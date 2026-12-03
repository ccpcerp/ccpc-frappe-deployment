#!/usr/bin/env python3
"""Offline release input checks only. No Docker, DB, network or deployment actions."""
import argparse
import hashlib
import json
import os
import re
import stat
import tempfile
import unittest
from pathlib import Path

MAX_MANIFEST = 128 * 1024
CLASSES = {"app-only", "schema-update", "parallel-high-risk"}


class Rejected(ValueError):
    pass


def need(condition, label):
    if not condition:
        raise Rejected(label)


def keys(value, expected, label):
    need(type(value) is dict and set(value) == set(expected.split()), label)


def matches(value, pattern, label):
    need(type(value) is str and re.fullmatch(pattern, value) is not None, label)


def sha(value, label):
    matches(value, r"[0-9a-f]{64}", label)


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_):
    raise Rejected("nonfinite JSON number")


def validate(raw, expected_manifest, expected_predecessor):
    sha(expected_manifest, "invalid expected manifest digest")
    sha(expected_predecessor, "invalid expected predecessor digest")
    need(len(raw) <= MAX_MANIFEST, "manifest too large")
    need(hashlib.sha256(raw).hexdigest() == expected_manifest, "manifest digest mismatch")
    try:
        m = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                       parse_constant=invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Rejected("invalid manifest JSON") from exc
    keys(m, "schema release_id predecessor_sha256 site sources image change evidence", "manifest fields")
    need(type(m["schema"]) is int and m["schema"] == 1, "manifest schema")
    matches(m["release_id"], r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", "release ID")
    need(m["release_id"].lower() not in {"latest", "main", "master", "develop", "version-16"}, "mutable release ID")
    sha(m["predecessor_sha256"], "predecessor digest")
    need(m["predecessor_sha256"] == expected_predecessor, "predecessor mismatch")
    need(m["site"] == "ccpcerp.local", "wrong site")
    s = m["sources"]
    keys(s, "frappe erpnext ccpcerp deployment overlay_sha256", "source fields")
    for name in ("frappe", "erpnext", "ccpcerp", "deployment"):
        matches(s[name], r"[0-9a-f]{40}", "source commit pin")
        need(s[name] != "0" * 40, "zero source commit")
    sha(s["overlay_sha256"], "overlay fingerprint")
    i = m["image"]
    keys(i, "platform index_digest manifest_digest config_digest archive_sha256 archive_bytes", "image fields")
    need(i["platform"] == "linux/amd64", "unsupported platform")
    for name in ("index_digest", "manifest_digest", "config_digest"):
        matches(i[name], r"sha256:[0-9a-f]{64}", "image digest")
    sha(i["archive_sha256"], "archive digest")
    need(type(i["archive_bytes"]) is int and 0 < i["archive_bytes"] <= 2**63 - 1, "archive size")
    c = m["change"]
    keys(c, "class migration_required compatibility_proven department_patch_integrated", "change fields")
    need(type(c["class"]) is str and c["class"] in CLASSES, "change class")
    for name in ("migration_required", "compatibility_proven", "department_patch_integrated"):
        need(type(c[name]) is bool, "change flag must be boolean")
    need(c["department_patch_integrated"], "Department patch integration not declared")
    if c["class"] == "app-only":
        need(not c["migration_required"] and c["compatibility_proven"], "app-only compatibility not established")
    else:
        need(c["migration_required"], "conservative migration requirement")
    e = m["evidence"]
    keys(e, "tests_sha256 image_review_sha256 recovery_review_sha256", "evidence fields")
    for value in e.values():
        sha(value, "evidence digest")
    return m


def read_regular(path, limit=None, expected_size=None):
    """Read or hash an offline regular file; reject symlinks and changing files."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as f:
        before = os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode), "input is not a regular file")
        if limit is not None:
            need(before.st_size <= limit, "input too large")
            result = f.read(limit + 1)
            need(len(result) == before.st_size, "input length changed")
        else:
            need(before.st_size == expected_size, "archive size mismatch")
            digest = hashlib.sha256()
            count = 0
            while chunk := f.read(1024 * 1024):
                count += len(chunk)
                need(count <= expected_size, "archive grew")
                digest.update(chunk)
            need(count == expected_size, "archive length changed")
            result = digest.hexdigest()
        after = os.fstat(f.fileno())
        need((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
             (after.st_size, after.st_mtime_ns, after.st_ctime_ns), "input changed during read")
        return result


def plan(manifest, archive, expected_manifest, expected_predecessor):
    m = validate(read_regular(manifest, MAX_MANIFEST), expected_manifest, expected_predecessor)
    i = m["image"]
    need(read_regular(archive, expected_size=i["archive_bytes"]) == i["archive_sha256"], "archive digest mismatch")
    return {"release_id": m["release_id"], "change_class": m["change"]["class"],
            "migration_declared": m["change"]["migration_required"],
            "offline_input_checks": "PASS", "deployment_readiness": "HOLD",
            "pending": ["trusted evidence and OCI provenance review", "live active-target identity and health",
                        "active backup and restore acceptance", "release-specific approval and admission"]}


class OfflineTests(unittest.TestCase):
    def fixture(self):
        return {"schema": 1, "release_id": "v-test-1", "predecessor_sha256": "a" * 64,
                "site": "ccpcerp.local", "sources": {**{k: "b" * 40 for k in
                ("frappe", "erpnext", "ccpcerp", "deployment")}, "overlay_sha256": "c" * 64},
                "image": {"platform": "linux/amd64", **{k: "sha256:" + "d" * 64 for k in
                ("index_digest", "manifest_digest", "config_digest")},
                "archive_sha256": hashlib.sha256(b"test").hexdigest(), "archive_bytes": 4},
                "change": {"class": "schema-update", "migration_required": True,
                           "compatibility_proven": False, "department_patch_integrated": True},
                "evidence": {k: "e" * 64 for k in ("tests_sha256", "image_review_sha256", "recovery_review_sha256")}}

    def check(self, m):
        raw = json.dumps(m).encode()
        return validate(raw, hashlib.sha256(raw).hexdigest(), "a" * 64)

    def test_valid_classes(self):
        for kind in CLASSES:
            m = self.fixture()
            m["change"].update({"class": kind, "migration_required": kind != "app-only",
                                "compatibility_proven": kind == "app-only"})
            self.assertEqual(self.check(m), m)

    def test_rejections(self):
        changes = [((), "schema", True), ((), "site", "development.localhost"),
                   ((), "release_id", "latest"), ((), "predecessor_sha256", "f" * 64),
                   ((), "extra", "ignored"), (("sources",), "ccpcerp", "main"),
                   (("sources",), "frappe", "0" * 40), (("image",), "platform", "linux/arm64"),
                   (("image",), "archive_bytes", True), (("image",), "config_digest", "latest"),
                   (("change",), "department_patch_integrated", False),
                   (("change",), "migration_required", False), (("change",), "class", "app-only"),
                   (("change",), "compatibility_proven", 1), (("evidence",), "tests_sha256", "PASS")]
        for path, key, value in changes:
            with self.subTest(key=key, value=value):
                m = self.fixture()
                target = m if not path else m[path[0]]
                target[key] = value
                with self.assertRaises(Rejected):
                    self.check(m)
        m = self.fixture()
        del m["evidence"]
        with self.assertRaises(Rejected):
            self.check(m)

    def test_raw_inputs(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'\xff', b'['):
            with self.subTest(raw=raw), self.assertRaises(Rejected):
                validate(raw, hashlib.sha256(raw).hexdigest(), "a" * 64)
        with self.assertRaises(Rejected):
            validate(b"{}", "0" * 64, "a" * 64)

    def test_archive_and_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            raw = json.dumps(self.fixture()).encode()
            (p / "manifest").write_bytes(raw)
            (p / "archive").write_bytes(b"test")
            args = (p / "manifest", p / "archive", hashlib.sha256(raw).hexdigest(), "a" * 64)
            self.assertEqual(plan(*args)["deployment_readiness"], "HOLD")
            for bad in (b"oops", b"shorter"):
                (p / "archive").write_bytes(bad)
                with self.assertRaises(Rejected):
                    plan(*args)
            (p / "link").symlink_to(p / "manifest")
            with self.assertRaises(OSError):
                read_regular(p / "link", MAX_MANIFEST)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("self-test")
    p = sub.add_parser("plan")
    p.add_argument("--manifest", required=True)
    p.add_argument("--archive", required=True)
    p.add_argument("--expected-manifest-sha256", required=True)
    p.add_argument("--expected-predecessor-sha256", required=True)
    a = parser.parse_args()
    if a.mode == "self-test":
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(OfflineTests)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    try:
        print(json.dumps(plan(a.manifest, a.archive, a.expected_manifest_sha256,
                              a.expected_predecessor_sha256), indent=2))
        return 0
    except (Rejected, OSError, ValueError) as exc:
        print("HOLD: " + (str(exc) if isinstance(exc, Rejected) else "input unavailable or invalid"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
