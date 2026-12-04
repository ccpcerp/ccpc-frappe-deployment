"""Synthetic launcher and durable issuance tests; no production access."""
from contextlib import ExitStack, nullcontext
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import first_capture_launcher as launcher
import first_capture as fc
import active_target as target
import service_control as sc
import manual_gates as mg
import verified_lifecycle as vl
import websocket_authorization as wa
import capture_local as local
import bound_run

class LauncherTests(unittest.TestCase):
    def test_exact_existing_bundle_correction(self):
        new=Path(__file__).with_name("first_capture_bundle.py").read_bytes()
        self.assertEqual(launcher.blob(new),launcher.BUNDLE)
        old=new
        for a,b in reversed(launcher.SETTLE_PATCH):
            self.assertEqual(old.count(b),1)
            old=old.replace(b,a)
        self.assertEqual(launcher.blob(old),launcher.BASE_BUNDLE)
        self.assertEqual(launcher.corrected(old),new)
        for a,b in reversed(launcher.PATCH):
            self.assertEqual(old.count(b),1)
            old=old.replace(b,a)
        self.assertEqual(launcher.blob(old),launcher.OLD)
        self.assertEqual(launcher.corrected(old),new)
        self.assertEqual(launcher.corrected(new),new)
        with self.assertRaises(RuntimeError):
            launcher.corrected(old+b"\n")

    def test_invalid_capture_scope_stops_before_host_or_confirmation(self):
        with patch.object(launcher,"confirm") as confirm:
            with self.assertRaises(RuntimeError):
                launcher.execute({},"not-a-run","approval")
            confirm.assert_not_called()

    def test_approval_required_before_issue(self):
        with patch.object(launcher,"confirm",side_effect=RuntimeError("declined")),patch.object(launcher,"issue") as issue,patch("nas_mount.NasMount.preflight"):
            import nas_mount
            with self.assertRaises(RuntimeError):
                launcher.execute({"nas_mount":nas_mount},"a"*32,"owner approved exact run")
            issue.assert_not_called()

    def fixture(self,root,stack):
        record={"services":{n:{"id":str(i+1)*64} for i,n in enumerate(target.APPS+target.DATA)},
                "volumes":{}}
        modules={"service_control":sc,"first_capture":fc,"active_target":target,
                 "manual_gates":mg,"capture_local":local,"websocket_authorization":wa,
                 "bound_run":bound_run,"verified_lifecycle":vl}
        for obj,name,val in [(target,"RUN",root),(fc,"RUNS",root/"managed-backup-runs"),
                             (fc,"SETS",root/"managed-backup-sets")]:
            stack.enter_context(patch.object(obj,name,val))
        for obj,name,value in [(sc,"load_record",record),(sc,"record_id",launcher.RECORD),
                               (target,"probe",record),(mg,"caddy_guard",123),
                               (mg,"public_ping",None),(mg,"settle_proxy",None),(mg,"live_inventory",({},set(),set())),
                               (mg,"host_quiet",None),(mg,"app_quiet",None),
                               (mg,"writer_snapshot",None),(vl,"snapshot",None),
                               (fc,"capacity",None),(fc,"allowance",1)]:
            stack.enter_context(patch.object(obj,name,return_value=value))
        stack.enter_context(patch.object(sc,"exclusive_lock",return_value=nullcontext()))
        return modules,record

    def test_durable_receipt_and_no_reissue(self):
        with tempfile.TemporaryDirectory() as d,ExitStack() as stack:
            root=Path(d)
            modules,record=self.fixture(root,stack)
            got,auth,end=launcher.issue(modules,"a"*32,"owner approved exact run")
            self.assertEqual(got,record)
            p=auth.directory/wa.RECEIPT
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),auth.receipt_sha256)
            auth.require(launcher.RECORD,record["services"]["websocket"]["id"])
            self.assertFalse((auth.directory/"journal").exists())
            with self.assertRaises(RuntimeError):
                launcher.issue(modules,"b"*32,"second approval")
            self.assertEqual(len(list(fc.RUNS.iterdir())),1)

    def test_busy_before_issuance_preserves_absent_roots(self):
        with tempfile.TemporaryDirectory() as d,ExitStack() as stack:
            modules,_=self.fixture(Path(d),stack)
            mg.host_quiet.side_effect=RuntimeError("busy")
            with self.assertRaises(RuntimeError):
                launcher.issue(modules,"a"*32,"owner approved exact run")
            mg.public_ping.assert_not_called()
            self.assertFalse(fc.RUNS.exists())
            self.assertFalse(fc.SETS.exists())

if __name__=="__main__":
    unittest.main()
