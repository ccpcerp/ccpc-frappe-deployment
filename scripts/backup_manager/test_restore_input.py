"""Synthetic filesystem tests; no production/recovery data or live access."""
import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import restore_input as ri
from capture_local import encode


class RestoreInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.p = self.root / "source"
        self.p.mkdir(mode=0o700)
        self.cfg = {"common": {"db_type": "mariadb"}, "site": {
            "db_name": "fixture_db", "encryption_key": base64.urlsafe_b64encode(b"x"*32).decode()}}
        self.record = {"release": ri.RELEASE, "site": "ccpcerp.local", "database": "fixture_db",
            "config_sha256": hashlib.sha256(json.dumps(
                [self.cfg["common"], self.cfg["site"]], sort_keys=True).encode()).hexdigest()}
        self.target = hashlib.sha256(encode(self.record)).hexdigest()
        self.rec = {"target": self.target, "maintenance_run": ri.MAINTENANCE_RUN,
                    "enrolled_record": self.record}
        (self.p / "site-config.json").write_bytes(encode(self.cfg))
        (self.p / "recovery.json").write_bytes(encode(self.rec))
        (self.p / "database.sql.gz").write_bytes(gzip.compress(b"CREATE DATABASE fixture_db;\n"))
        self.tar("public-files.tar", [])
        self.tar("private-files.tar", [("files/example.txt", b"fixture")])
        self.seal()

    def tar(self, name, files):
        with tarfile.open(self.p / name, "w") as tf:
            root = tarfile.TarInfo("files")
            root.type = tarfile.DIRTYPE
            tf.addfile(root)
            for name, data in files:
                m = tarfile.TarInfo(name)
                m.size = len(data)
                tf.addfile(m, io.BytesIO(data))

    def seal(self):
        entries = {}
        for n in ri.FILES:
            raw = (self.p / n).read_bytes()
            entries[n] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        m = {"schema": 1, "site": "ccpcerp.local", "target": self.target,
             "run_id": "b"*32, "class": "daily",
             "captured_at": ri.EXPECTED["captured_at"], "files": entries}
        raw = encode(m)
        digest = hashlib.sha256(raw).hexdigest()
        (self.p / "manifest.json").write_bytes(raw)
        (self.p / "COMPLETE").write_text(digest + "\n")
        self.expected = {k: m[k] for k in ("target", "run_id", "class", "captured_at")}
        self.expected["manifest"] = digest

    def validate(self):
        return ri.validate_set(self.p, self.expected)

    def test_verified_aggregate_and_round_trip(self):
        report = self.validate()
        self.assertEqual(report["attachments"]["private"], {"files": 1, "bytes": 7})
        self.assertFalse(report["restore_verified"])
        archive = self.root / "transfer.tar"
        ri.package(self.p, archive, self.expected)
        self.assertEqual(ri.verify_transfer(archive, self.p, self.expected)["bytes"], archive.stat().st_size)
        restored = self.root / "received"
        self.assertEqual(ri.unpack(archive, restored, self.expected), report)
        with self.assertRaises(ValueError):
            ri.unpack(archive, restored, self.expected)
        with self.assertRaises(ValueError):
            ri.package(self.p, archive, self.expected)

    def test_verified_transfer_rejects_corrupted_member(self):
        archive = self.root / "transfer.tar"
        ri.package(self.p, archive, self.expected)
        with tarfile.open(archive, "r:") as tf:
            offset = tf.getmember("site-config.json").offset_data
        with archive.open("r+b") as f:
            f.seek(offset)
            b = f.read(1)
            f.seek(offset)
            f.write(bytes([b[0] ^ 1]))
        with self.assertRaisesRegex(ValueError, "Transfer member mismatch"):
            ri.verify_transfer(archive, self.p, self.expected)

    def test_wrong_pin_and_tamper(self):
        with self.assertRaises(ValueError):
            ri.validate_set(self.p)
        (self.p / "database.sql.gz").write_bytes(b"tamper")
        with self.assertRaises(ValueError):
            self.validate()

    def test_config_record_mismatch(self):
        self.cfg["site"]["db_name"] = "other"
        (self.p / "site-config.json").write_bytes(encode(self.cfg))
        self.seal()
        with self.assertRaisesRegex(ValueError, "config identity"):
            self.validate()

    def test_wrong_maintenance(self):
        self.rec["maintenance_run"] = "x"
        (self.p / "recovery.json").write_bytes(encode(self.rec))
        self.seal()
        with self.assertRaisesRegex(ValueError, "capture metadata"):
            self.validate()

    def test_unsafe_attachments(self):
        for members in ([("files/../escape", b"x")],
                        [("files/a/b", b"x")],
                        [("files/a", b"x"), ("files/a", b"y")],
                        [("/outside", b"x")],
                        [("files", b"x")]):
            self.tar("private-files.tar", members)
            self.seal()
            with self.assertRaises(ValueError):
                self.validate()

    def test_attachment_link_rejected(self):
        with tarfile.open(self.p / "private-files.tar", "w") as tf:
            m = tarfile.TarInfo("files")
            m.type = tarfile.DIRTYPE
            tf.addfile(m)
            m = tarfile.TarInfo("files/link")
            m.type = tarfile.SYMTYPE
            m.linkname = "/tmp/secret"
            tf.addfile(m)
        self.seal()
        with self.assertRaises(ValueError):
            self.validate()

    def test_invalid_gzip_even_with_new_manifest(self):
        (self.p / "database.sql.gz").write_bytes(b"invalid gzip")
        self.seal()
        with self.assertRaises(gzip.BadGzipFile):
            self.validate()

    def test_transfer_extra_or_traversal_rejected(self):
        archive = self.root / "transfer.tar"
        with tarfile.open(archive, "w") as tf:
            m = tarfile.TarInfo("../outside")
            m.size = 1
            tf.addfile(m, io.BytesIO(b"x"))
        archive.chmod(0o600)
        with self.assertRaises(ValueError):
            ri.unpack(archive, self.root / "received", self.expected)
        self.assertFalse((self.root.parent / "outside").exists())

    def test_stage_rejects_same_device_without_copy(self):
        with self.assertRaisesRegex(ValueError, "Independent"):
            ri.stage_readonly(self.root, self.root / "received", lambda p, m: "ro", self.expected)
        self.assertFalse((self.root / "received").exists())

    def test_mount_guard_rejects_missing_identity(self):
        with self.assertRaises(ValueError):
            ri.stage_readonly(self.root, self.root / "received", lambda p, m: None, self.expected)

    def test_bounds(self):
        with patch.object(ri, "MAX_BYTES", 4):
            with self.assertRaisesRegex(ValueError, "limit"):
                self.validate()


if __name__ == "__main__":
    unittest.main()
