import tempfile
import unittest
from pathlib import Path
from boot_history import BOOT, DAILY_OK, DAILY_BAD, classify, inspect_history, read_markers
from hold_resume import Journal

class HistoryTests(unittest.TestCase):
    def test_every_boot_prefix_held(self):
        for i in range(len(BOOT)):
            self.assertEqual(classify("boot",BOOT[:i])["action"],"HOLD_RECONCILE")
        self.assertEqual(classify("boot",BOOT)["action"],"CLEAR_HISTORY")
    def test_every_daily_prefix_held(self):
        full=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        for i in range(len(full)):
            self.assertEqual(classify("daily",full[:i])["action"],"HOLD_RECONCILE")
        self.assertEqual(classify("daily",full)["action"],"CLEAR_HISTORY")
    def test_alert_terminal(self):
        for p in (DAILY_BAD+("CAPTURE_FAILED_PUBLIC_RESUMED",),
                  DAILY_OK+("LOCAL_REVERIFY_FAILED",),
                  DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_FAILED_LOCAL_PRESERVED")):
            self.assertEqual(classify("daily",p)["action"],"CLEAR_HISTORY_ALERT")
    def test_forged_terminal(self):
        for kind in ("boot","daily"):
            self.assertEqual(classify(kind,("PUBLIC_VERIFIED",))["action"],"HOLD_RECONCILE")
    def test_private_markers_and_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"boot"
            j=Journal(p)
            for phase in BOOT:
                j.mark(phase)
            self.assertEqual(read_markers(p,"boot"),BOOT)
            gates=dict(inventory_verified=True,binding_verified=True,
                       barriers_clear=True,ingress_held=True)
            self.assertTrue(inspect_history([("boot",p)],**gates)["journals_clear"])
            for key in gates:
                bad=dict(gates)
                bad[key]=False
                with self.assertRaises(RuntimeError):
                    inspect_history([("boot",p)],**bad)
            (p/"999-UNKNOWN").touch(mode=0o600)
            with self.assertRaises(RuntimeError):
                read_markers(p,"boot")
    def test_journal_guard_timeout_denies_even_empty_valid_inventory(self):
        from hold_resume import journal_guard,APPS,DATA
        from maintenance_admission import permit,allowed
        ids={n:format(i+1,"064x") for i,n in enumerate(APPS+DATA)}
        epoch="b"*64
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            args=(root,"a"*64,ids,{epoch},epoch)
            self.assertTrue(permit(*args))
            with journal_guard(root,write=True):
                with self.assertRaisesRegex(RuntimeError,"Journal guard contention timeout"):
                    permit(*args)
                self.assertFalse(allowed(*args))
            self.assertTrue(permit(*args))
            self.assertEqual(list(root.iterdir()),[])

    def test_journal_guard_refuses_unsafe_directory(self):
        from hold_resume import journal_guard
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"unsafe"
            p.mkdir(mode=0o755)
            with self.assertRaisesRegex(RuntimeError,"Unsafe journal guard directory"):
                with journal_guard(p,write=False):
                    self.fail("Unsafe guard entered")

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"boot"
            j=Journal(p)
            j.mark("PREFLIGHT_PASS")
            (p/"002-FAKE").symlink_to(p/"001-PREFLIGHT_PASS")
            with self.assertRaises(OSError):
                read_markers(p,"boot")
