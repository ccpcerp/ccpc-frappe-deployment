import tempfile
import unittest
from pathlib import Path
from boot_evidence import daily_inventory,kernel_boot_id,verify_boot_mount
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
