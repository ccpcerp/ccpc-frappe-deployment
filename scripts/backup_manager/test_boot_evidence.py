import tempfile
import unittest
from pathlib import Path
from boot_evidence import daily_inventory,local_daily_receipts,kernel_boot_id,verify_boot_mount
from boot_history import DAILY_BAD
from hold_resume import Journal,APPS,DATA
from capture_local import encode
from recurring_capture import write_private

IDS={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
TARGET="a"*64

class EvidenceTests(unittest.TestCase):
    def test_kernel_boot_id(self):
        self.assertEqual(kernel_boot_id(),Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    def fixture(self,root):
        p=root/"daily-2026-12-06"
        j=Journal(p)
        record=dict(schema=1,target=TARGET,slot="2026-12-06",ids=IDS,mode="recurring-review")
        write_private(p/"intent.json",encode(record))
        self.assertEqual((p/"intent.json").stat().st_mode&0o777,0o600)
        (p/"candidate-quarantine").mkdir(mode=0o700)
        return j,record
    def test_actual_inventory_and_partial(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            self.assertEqual(daily_inventory(root,TARGET,IDS),())
            j,_=self.fixture(root)
            j.mark(DAILY_BAD[0])
            self.assertEqual(daily_inventory(root,TARGET,IDS),(("2026-12-06","HOLD_RECONCILE"),))
            for x in DAILY_BAD[1:]+("CAPTURE_FAILED_PUBLIC_RESUMED",):
                j.mark(x)
            self.assertEqual(daily_inventory(root,TARGET,IDS),(("2026-12-06","CLEAR_HISTORY_ALERT"),))
            self.assertEqual(daily_inventory(root,TARGET,IDS,include_phases=True),
                             (("2026-12-06",DAILY_BAD+("CAPTURE_FAILED_PUBLIC_RESUMED",)),))
    def eligible_fixture(self,root,end="NAS_VERIFIED"):
        from datetime import datetime,timezone
        from unittest.mock import patch
        from capture_local import produce
        from backup_set import verify
        from boot_history import DAILY_OK
        j,_=self.fixture(root)
        # Synthetic native bytes, actual producer and full artifact verifier.
        with tempfile.TemporaryDirectory() as tmp:
            site=Path(tmp)/"ccpcerp.local"
            for n in ("public","private"):
                (site/n/"files").mkdir(parents=True)
            (site/"site_config.json").write_text('{"encryption_key":"fixture"}')
            (site.parent/"common_site_config.json").write_text("{}")
            with patch("capture_local.datetime") as clock:
                clock.now.return_value=datetime(2026,12,6,0,0,tzinfo=timezone.utc)
                path,receipt=produce(j.directory/"candidate-quarantine",site,TARGET,"daily",
                    {"target":TARGET},lambda:None,lambda p:p.write_bytes(b"fixture SQL"),verify)
        for name in ("local-verified.json","publication-eligible.json"):
            write_private(j.directory/name,encode(receipt))
        for phase in DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED",end):
            j.mark(phase)
        return path,receipt

    def test_actual_local_receipt_verification_and_corruption(self):
        for end in ("NAS_VERIFIED","NAS_FAILED_LOCAL_PRESERVED"):
            with self.subTest(end=end),tempfile.TemporaryDirectory() as d:
                root=Path(d)
                path,receipt=self.eligible_fixture(root,end)
                result=local_daily_receipts(root,TARGET,IDS)
                self.assertEqual(result["local"],(receipt,))
                self.assertEqual(result["expected"],(receipt,))
                self.assertEqual(result["missing_local"],())
                self.assertFalse(result["nas_live_verified"])
                self.assertFalse(result["publication_authorized"])
                self.assertFalse(result["replay_authorized"])
                (path/"recovery.json").write_bytes(b"changed fixture")
                with self.assertRaisesRegex(ValueError,"artifact mismatch"):
                    local_daily_receipts(root,TARGET,IDS)

    def test_local_receipts_ignore_incomplete_and_deny_extra_candidate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            j,_=self.fixture(root)
            j.mark(DAILY_BAD[0])
            result=local_daily_receipts(root,TARGET,IDS)
            self.assertEqual(result["local"],())
            self.assertEqual(result["history"],(("2026-12-06",(DAILY_BAD[0],)),))
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            path,_=self.eligible_fixture(root)
            (path.parent/"extra").mkdir(mode=0o700)
            with self.assertRaisesRegex(RuntimeError,"candidate inventory"):
                local_daily_receipts(root,TARGET,IDS)

    def test_missing_local_keeps_expected_nas_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            path,receipt=self.eligible_fixture(root)
            # Move only the disposable fixture's set outside the journal
            # namespace, preserving all bytes for an independent comparison.
            with tempfile.TemporaryDirectory() as preserved:
                import shutil
                shutil.move(str(path),str(Path(preserved)/path.name))
                result=local_daily_receipts(root,TARGET,IDS)
                self.assertEqual(result["local"],())
                self.assertEqual(result["expected"],(receipt,))
                self.assertEqual(result["missing_local"],(receipt["run_id"],))
                self.assertFalse(result["nas_live_verified"])
                self.assertFalse(result["publication_authorized"])
                from backup_set import verify
                self.assertEqual(verify(Path(preserved)/path.name,TARGET),receipt)

    def test_wrong_target(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            self.fixture(root)
            with self.assertRaises(RuntimeError):
                daily_inventory(root,"b"*64,IDS)
    def test_unknown_entry_and_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"unknown").mkdir()
            with self.assertRaises(RuntimeError):
                daily_inventory(root,TARGET,IDS)
            (root/"unknown").rmdir()
            j,_=self.fixture(root)
            p=j.directory/"intent.json"
            p.unlink()
            p.symlink_to("/dev/null")
            with self.assertRaises(OSError):
                daily_inventory(root,TARGET,IDS)
    def test_nonblock_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                verify_boot_mount(d,"/dev/null",("/",d),"00000000-0000-0000-0000-000000000001")
