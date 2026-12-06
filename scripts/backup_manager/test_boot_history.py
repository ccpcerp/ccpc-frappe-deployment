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
    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"boot"
            j=Journal(p)
            j.mark("PREFLIGHT_PASS")
            (p/"002-FAKE").symlink_to(p/"001-PREFLIGHT_PASS")
            with self.assertRaises(OSError):
                read_markers(p,"boot")
