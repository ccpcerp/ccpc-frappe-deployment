import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import restore_media as m


class MediaTests(unittest.TestCase):
    def original(self):
        return ["qemu-system-x86_64", "-nic", "none", "-drive",
                "file=original.qcow2,format=qcow2,if=virtio",
                "-serial", "unix:" + str(m.OLD_RUNTIME / "serial.sock") + ",server=on,wait=off",
                "-qmp", "unix:" + str(m.OLD_RUNTIME / "qmp.sock") + ",server=on,wait=off"]

    def test_only_expected_argv_delta(self):
        old = self.original()
        snapshot = old[:]
        new = m.new_args(old)
        self.assertEqual(old, snapshot)
        self.assertEqual(new[:-4], [x.replace(str(m.OLD_RUNTIME)+"/", str(m.NEW)+"/")
                                   for x in old])
        self.assertEqual(new[-4:], m.media_args(m.ISO))
        self.assertIn("readonly=on", new[-3])
        self.assertIn("addr=0x4", new[-1])
        self.assertIn("serial="+m.SERIAL_ID, new[-1])
        self.assertNotIn("-netdev", new)

    def test_wrong_or_duplicate_socket_rejected(self):
        old = self.original()
        with self.assertRaisesRegex(RuntimeError, "socket argument"):
            m.new_args(old[:-2])
        with self.assertRaisesRegex(RuntimeError, "socket argument"):
            m.new_args(old + old[-2:])

    def test_nonisolated_network_rejected(self):
        old = self.original()
        old[2] = "user"
        with self.assertRaisesRegex(RuntimeError, "Network isolation"):
            m.new_args(old)

    def test_cipher_receipt(self):
        b = b"Salted__synthetic-only"
        with patch.object(m, "CIPHER_SIZE", len(b)), patch.object(m, "CIPHER_SHA", hashlib.sha256(b).hexdigest()):
            m.ciphertext(b)
            with self.assertRaisesRegex(RuntimeError, "Ciphertext receipt"):
                m.ciphertext(b[:-1]+b"x")

    def test_exclusive_private_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)/"test"
            m.write_new(p, b"test")
            self.assertEqual(m.read_file(p, 4, os.getuid(), 0o600), b"test")
            with self.assertRaises(FileExistsError):
                m.write_new(p, b"other")
            q = Path(t)/"link"
            q.symlink_to(p)
            with self.assertRaises(OSError):
                m.read_file(q, 4)
            with self.assertRaisesRegex(RuntimeError, "Invalid regular input"):
                m.read_file(p, 3)

    def test_shutdown_requires_guest_event(self):
        q = object.__new__(m.QMP)
        q.call = Mock()
        q.sock = Mock()
        q.events = [{"event":"SHUTDOWN", "data":{"guest":True, "reason":"guest-shutdown"}}]
        q.shutdown()
        q.call.assert_called_once_with("system_powerdown")
        q.events = [{"event":"SHUTDOWN", "data":{"guest":False, "reason":"host-qmp-quit"}}]
        with self.assertRaisesRegex(RuntimeError, "Not a verified graceful"):
            q.shutdown()

    def test_disk_set_duplicate_or_empty_rejected(self):
        q = object.__new__(m.QMP)
        q.call = Mock(return_value=[{"device":"a","inserted":{"ro":True}}])
        self.assertEqual(q.disks(), {"a":True})
        q.call.return_value *= 2
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            q.disks()
        q.call.return_value = [{"device":"empty"}]
        with self.assertRaisesRegex(RuntimeError, "empty drive"):
            q.disks()

    def test_wrong_approval_no_host_access(self):
        with patch.object(m, "host_guard") as guard:
            with self.assertRaisesRegex(RuntimeError, "approval"):
                m.restart("wrong")
            guard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
