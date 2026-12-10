import os
import unittest
from storage_identity import lvm_id, process_identity, verify_lvm_device, verify_host_namespaces, check_linear_table, validate_storage_scope, verify_storage_scope, StorageGuard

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
    def test_container_mount_exact_whole_device(self):
        from attachment_write_barrier import parse_mountinfo
        from storage_identity import check_container_mount
        dest="/home/frappe/frappe-bench/sites"
        good=f"10 1 253:9 / {dest} rw - ext4 /dev/dm-9 rw"
        self.assertEqual(check_container_mount(parse_mountinfo(good),dest,"253:9").device,"253:9")
        for bad in (good.replace("253:9","253:0"),
                    good.replace(" / "," /old "),
                    good.replace(" rw"," ro"),
                    good+"\n"+good,
                    good+f"\n11 10 253:9 / /alias rw - ext4 /dev/dm-9 rw",
                    good+f"\n11 10 0:9 / {dest}/nested rw - tmpfs tmpfs rw"):
            with self.assertRaises(RuntimeError):
                check_container_mount(parse_mountinfo(bad),dest,"253:9")

    def test_empty_container_inventory(self):
        from storage_identity import verify_container_sites
        with self.assertRaises(RuntimeError):
            verify_container_sites("/nonexistent","253:9","253:0","/sites",())

    def test_nonblock_rejected(self):
        with self.assertRaises(RuntimeError):
            verify_lvm_device("/dev/null", VG, LV)

    def test_linear_table(self):
        check_linear_table("0 131072 linear 7:9 2048\n", "7:9", 2048, 131072)
        for table in ("0 131072 linear 7:8 2048", "0 131072 linear 7:9 2049",
                      "0 131071 linear 7:9 2048", "0 131072 striped 7:9 2048",
                      "0 131072 linear 7:9 2048\n131072 1 linear 7:9 0"):
            with self.assertRaises(RuntimeError):
                check_linear_table(table, "7:9", 2048, 131072)
        with self.assertRaises(RuntimeError):
            check_linear_table("0 1 linear 7:9 0", "7:9", 0, True)


    def test_scope_pin_and_roles(self):
        from boot_identity import digest
        scope = dict(schema=1, sites="/srv/sites", block="/dev/vg/lv", pv="/dev/sda1",
                     vg_uuid=VG, lv_uuid=LV, pv_uuid=VG, offset=2048, sectors=131072,
                     fs_uuid="00000000-0000-0000-0000-000000000001",
                     protected_paths=["/", "/var/lib/docker"], daemon_roles=["dockerd"])
        pin = digest(scope)
        self.assertEqual(validate_storage_scope(scope, pin), scope)
        with self.assertRaises(RuntimeError):
            verify_storage_scope(scope, pin, {})
        with self.assertRaises(RuntimeError):
            validate_storage_scope(dict(scope, offset=2049), pin)
        for change in (dict(protected_paths=["/var/lib/docker"]),
                       dict(protected_paths=["/", "/srv/sites/child"]),
                       dict(daemon_roles=["dockerd","dockerd"]), dict(sites="/"),
                       dict(sectors=True)):
            bad=dict(scope, **change)
            with self.assertRaises(RuntimeError):
                validate_storage_scope(bad, digest(bad))

    def test_migration_guard_binds_storage_and_plan(self):
        from boot_identity import digest
        from sites_storage_review import review_digest
        from storage_identity import MigrationStorageGuard
        scope=dict(schema=1,sites="/srv/sites",block="/dev/vg/lv",pv="/dev/sda1",
                   vg_uuid=VG,lv_uuid=LV,pv_uuid=VG,offset=2048,sectors=131072,
                   fs_uuid="00000000-0000-0000-0000-000000000001",
                   protected_paths=["/","/var/lib/docker"],daemon_roles=["dockerd"])
        plan=dict(schema=1,sites="/srv/sites",retained="/srv/retained",
                  original={},device="253:9",protected="253:0")
        MigrationStorageGuard(scope,digest(scope),plan,review_digest(plan),lambda:{})
        for bad in (dict(plan,sites="/other"),dict(plan,protected=plan["device"])):
            with self.assertRaisesRegex(RuntimeError,"Migration storage plan mismatch"):
                MigrationStorageGuard(scope,digest(scope),bad,review_digest(bad),lambda:{})
        with self.assertRaisesRegex(RuntimeError,"Migration storage plan mismatch"):
            MigrationStorageGuard(scope,digest(scope),plan,"0"*64,lambda:{})

    def test_guard_never_rebinds(self):
        from unittest.mock import patch
        from boot_identity import digest
        scope = dict(schema=1, sites="/srv/sites", block="/dev/vg/lv", pv="/dev/sda1",
                     vg_uuid=VG, lv_uuid=LV, pv_uuid=VG, offset=2048, sectors=131072,
                     fs_uuid="00000000-0000-0000-0000-000000000001",
                     protected_paths=["/", "/var/lib/docker"], daemon_roles=["dockerd"])
        guard=StorageGuard(scope,digest(scope),lambda: {})
        with patch("storage_identity.verify_storage_scope", side_effect=[("first",),("first",),("changed",)]):
            self.assertEqual(guard(),("first",))
            self.assertEqual(guard(),("first",))
            with self.assertRaises(RuntimeError):
                guard()
