import os
import unittest
from storage_identity import lvm_id, process_identity, verify_lvm_device, verify_host_namespaces

VG = "abcdef-abcd-abcd-abcd-abcd-abcd-abcdef"
LV = "ABCDEF-ABCD-ABCD-ABCD-ABCD-ABCD-ABCDEF"

class StorageIdentityTests(unittest.TestCase):
    def test_exact_uuid(self):
        self.assertEqual(lvm_id(VG, LV), "LVM-" + VG.replace("-", "") + LV.replace("-", ""))
        for invalid in ("", VG+"-extra", VG.replace("-", ""), None):
            with self.assertRaises(RuntimeError):
                lvm_id(invalid, LV)
    def test_actual_process(self):
        identity = process_identity(os.getpid())
        self.assertEqual(identity[0], os.getpid())
        self.assertEqual(identity, process_identity(os.getpid()))
        for invalid in (0, -1, True):
            with self.assertRaises(RuntimeError):
                process_identity(invalid)
    def test_no_namespace_inventory(self):
        with self.assertRaises(RuntimeError):
            verify_host_namespaces("/nonexistent", "1:1", "1:2", ())
    def test_nonblock_rejected(self):
        with self.assertRaises(RuntimeError):
            verify_lvm_device("/dev/null", VG, LV)
