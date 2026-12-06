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

    def test_installation_review_original_and_history(self):
        from sites_storage_review import installation_review,original_evidence,review_digest,dev,INSTALL_PHASES
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); sites=p/"sites"; sites.mkdir(); old=p/"old"
            (sites/"f").write_bytes(b"fixture")
            protected=dev(sites)
            plan=dict(schema=1,sites=str(sites),retained=str(old),original=original_evidence(sites),
                      device="999:1" if protected!="999:1" else "999:2",protected=protected)
            pin=review_digest(plan)
            def review(history,**kw):
                return installation_review(plan,pin,history,review_digest({"plan":pin,"phases":history}),
                     **dict({"all_apps_held":True,"new_writes_excluded":True},**kw))
            first=list(INSTALL_PHASES[:1])
            self.assertEqual(review(first)["action"],"REVIEW_ORIGINAL_PATH_RESUME")
            self.assertFalse(review(first)["authorized"])
            self.assertFalse(review(first)["independent_hold_verified"])
            self.assertEqual(review(first,all_apps_held=False)["action"],"HOLD_VERIFY_ORIGINAL_AND_WRITERS")
            self.assertEqual(review(list(INSTALL_PHASES[:3]))["action"],"INSPECT_ACTUAL_MOUNT_AND_PATHS")
            for phase in (list(INSTALL_PHASES[:5]),list(INSTALL_PHASES)):
                self.assertEqual(review(phase)["action"],"HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK")
            self.assertEqual(review(first,new_writes_excluded=False)["action"],"HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK")
            with self.assertRaises(RuntimeError): review(["BASELINE_VERIFIED","MOUNTED_VERIFIED"])
            with self.assertRaises(RuntimeError): installation_review(plan,pin,first,"0"*64,all_apps_held=True,new_writes_excluded=True)
            (sites/"f").write_bytes(b"changed")
            with self.assertRaises(RuntimeError): review(first)
    def test_installation_review_refuses_recreated_original(self):
        from sites_storage_review import installation_review,original_evidence,review_digest,dev
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); sites=p/"sites"; sites.mkdir(); old=p/"old"
            protected=dev(sites)
            plan=dict(schema=1,sites=str(sites),retained=str(old),original=original_evidence(sites),
                      device="999:1" if protected!="999:1" else "999:2",protected=protected)
            pin=review_digest(plan); phases=["BASELINE_VERIFIED"]
            sites.rename(p/"moved"); sites.mkdir()
            with self.assertRaisesRegex(RuntimeError,"Original tree or inode changed"):
                installation_review(plan,pin,phases,review_digest({"plan":pin,"phases":phases}),
                                    all_apps_held=True,new_writes_excluded=True)

if __name__=="__main__": unittest.main()
