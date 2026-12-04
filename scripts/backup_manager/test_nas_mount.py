"""Synthetic mountinfo guards; no mount, credentials or NAS access."""
import unittest
from pathlib import Path

from nas_mount import SHARE, mount_records, mount_identity


class MountTests(unittest.TestCase):
    point = Path("/private/nas-test")

    def line(self, mode="rw", source=SHARE, fstype="cifs", propagation="", seal=True):
        return (f"100 99 0:45 / {self.point} {mode},nosuid,nodev,noexec {propagation}"
                f" - {fstype} {source} rw,vers=3.1.1" + (",seal" if seal else ""))

    def test_exact_mount(self):
        self.assertEqual(mount_identity(mount_records(self.line()), self.point, "rw"),
                         ("100", "0:45", SHARE, "rw"))
        mount_identity(mount_records(self.line("ro")), self.point, "ro")

    def test_absent(self):
        with self.assertRaises(RuntimeError):
            mount_identity([], self.point, "rw")

    def test_wrong_source(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line(source="//other/share")), self.point, "rw")

    def test_wrong_mode(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line("ro")), self.point, "rw")

    def test_wrong_fs(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line(fstype="ext4")), self.point, "rw")

    def test_shared(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line(propagation="shared:4")), self.point, "rw")

    def test_no_encryption(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line(seal=False)), self.point, "rw")

    def test_duplicate(self):
        with self.assertRaises(RuntimeError):
            mount_identity(mount_records(self.line() + "\n" + self.line()), self.point, "rw")


if __name__ == "__main__":
    unittest.main()
