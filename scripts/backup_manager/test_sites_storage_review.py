import os
from pathlib import Path
import tempfile
import unittest
from sites_storage_review import snapshot,rollback_decision,SIZE_BYTES

class SitesTests(unittest.TestCase):
    def test_size(self):
        self.assertEqual(SIZE_BYTES,50*1024**3)
    def test_tree_preserves_links_and_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"f").write_bytes(b"fixture")
            os.link(p/"f",p/"h")
            (p/"assets").symlink_to("/not-followed")
            tree,groups=snapshot(p)
            self.assertEqual(groups,(("f","h"),))
            self.assertEqual(tree["assets"][-1],"/not-followed")
            self.assertEqual(tree["f"],tree["h"])
    def test_external_hardlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); (p/"tree").mkdir(); (p/"outside").write_bytes(b"x")
            os.link(p/"outside",p/"tree/f")
            with self.assertRaisesRegex(RuntimeError,"Hardlink outside"): snapshot(p/"tree")
    def test_special_entry_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); os.mkfifo(p/"fifo")
            with self.assertRaisesRegex(RuntimeError,"Unsupported"): snapshot(p)
    def test_pre_admission_reversal_only(self):
        r=rollback_decision(phase="MOUNTED_VERIFIED",original_verified=True,mount_verified=True,
             all_apps_held=True,admission_attempted=False,new_writes_excluded=True)
        self.assertEqual(r["action"],"REVIEW_PRE_ADMISSION_REVERSAL")
        self.assertFalse(r["authorized"])
    def test_after_admission_never_stale_rollback(self):
        for phase in ("ADMISSION_ATTEMPTED","PUBLIC","SWITCH_ATTEMPTED"):
            r=rollback_decision(phase=phase,original_verified=True,mount_verified=True,
                 all_apps_held=True,admission_attempted=True,new_writes_excluded=True)
            self.assertEqual(r["action"],"HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK")
    def test_uncertain_switch_inspection(self):
        r=rollback_decision(phase="SWITCH_ATTEMPTED",original_verified=True,mount_verified=False,
             all_apps_held=True,admission_attempted=False,new_writes_excluded=True)
        self.assertEqual(r["action"],"INSPECT_ACTUAL_MOUNT_AND_PATHS")

if __name__=="__main__": unittest.main()
