"""Synthetic contract tests: no host, Docker, network or production data."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from manifest import CHECKS, InvalidManifest, plan, read_manifest, validate


def fixture():
    config = "sha256:" + "a" * 64
    source = "b" * 40
    return {
        "schema_version": 1, "release_id": "fixture-1",
        "predecessor_sha256": "c" * 64, "site": "ccpcerp.local",
        "release_class": "schema-data", "migration_required": True,
        "sources": {**{k: source for k in ("frappe", "erpnext", "ccpcerp",
                       "deployment", "ccpcerp_tree")}, "overlay_sha256": "d" * 64},
        "image": {**{k: config for k in ("index", "platform_manifest", "config",
                       "base")}, "platform": "linux/amd64",
                  "archive_sha256": "e" * 64, "archive_bytes": 100},
        "evidence": {k: {"status": "PASS", "record_sha256": "f" * 64,
                         "image_config": config, "source_commit": source}
                     for k in CHECKS},
    }


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.m = fixture()

    def reject(self, path, value):
        m = copy.deepcopy(self.m)
        target = m
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        with self.assertRaises(InvalidManifest):
            validate(m)

    def test_valid_never_authorizes(self):
        result = plan(self.m, "c" * 64)
        self.assertEqual(result["contract"], "PASS")
        self.assertEqual(result["runtime_readiness"], "NOT_VERIFIED")
        self.assertIs(result["deployment_authorized"], False)

    def test_wrong_predecessor(self):
        with self.assertRaises(InvalidManifest):
            plan(self.m, "d" * 64)

    def test_wrong_site(self):
        self.reject(["site"], "development.localhost")

    def test_mutable_release_id(self):
        for value in ("latest", "MAIN", "stable", "../x", ""):
            with self.subTest(value=value):
                self.reject(["release_id"], value)

    def test_class_flags(self):
        self.reject(["release_class"], "app-only")
        self.reject(["migration_required"], False)
        self.reject(["migration_required"], 1)
        self.reject(["release_class"], [])
        self.reject(["schema_version"], True)

    def test_unknown_and_missing_fields(self):
        self.m["password"] = "synthetic"
        with self.assertRaises(InvalidManifest):
            validate(self.m)
        del self.m["password"]
        del self.m["image"]["config"]
        with self.assertRaises(InvalidManifest):
            validate(self.m)

    def test_source_and_image(self):
        self.reject(["sources", "ccpcerp"], "main")
        self.reject(["image", "config"], "sha256:" + "0" * 64)
        self.reject(["image", "platform"], "linux/arm64")
        self.reject(["image", "archive_bytes"], True)
        self.reject(["image", "archive_bytes"], 0)
        self.reject(["image", "archive_sha256"], "0" * 64)

    def test_missing_or_failed_evidence(self):
        self.reject(["evidence", "ledger", "status"], "NOT_TESTED")
        self.reject(["evidence", "permissions", "status"], "FAIL")
        del self.m["evidence"]["department-repair"]
        with self.assertRaises(InvalidManifest):
            validate(self.m)

    def test_evidence_binding(self):
        self.reject(["evidence", "ledger", "image_config"], "sha256:" + "1" * 64)
        self.reject(["evidence", "ledger", "source_commit"], "1" * 40)
        self.reject(["evidence", "ledger", "record_sha256"], "0" * 64)

    def read(self, raw, digest=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            path.write_bytes(raw)
            return read_manifest(path, digest or hashlib.sha256(raw).hexdigest())

    def test_exact_bytes(self):
        raw = json.dumps(self.m).encode()
        self.assertEqual(self.read(raw), self.m)
        with self.assertRaises(InvalidManifest):
            self.read(raw + b" ", hashlib.sha256(raw).hexdigest())

    def test_duplicate_json(self):
        raw = b'{"site":"ccpcerp.local","site":"ccpcerp.local"}'
        with self.assertRaisesRegex(InvalidManifest, "duplicate"):
            self.read(raw)

    def test_bad_json_and_size(self):
        for raw in (b"", b"\xff", b"{", b"x" * (256 * 1024 + 1)):
            with self.subTest(size=len(raw)):
                with self.assertRaises(InvalidManifest):
                    self.read(raw)


if __name__ == "__main__":
    unittest.main()
