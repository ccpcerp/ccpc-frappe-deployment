from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backup_set import verify
from capture_local import produce
from hold_resume import APPS, DATA
from recurring_capture import execute, RunHeld

IDS={n:("%064x"%(i+1)) for i,n in enumerate(APPS+DATA)}
TARGET="f"*64
SLOT=date(2026,12,5)


class Adapter:
    def __init__(self,fail=None):
        self.fail=fail
        self.calls=[]
        self.ingress=True
        self.stopped=[]
        self.db=False
        self.files=False
    def call(self,name):
        self.calls.append(name)
        if self.fail==name: raise RuntimeError("synthetic injected failure")
    def preflight(self,*args): self.call("preflight")
    def close_ingress(self): self.call("hold"); self.ingress=False
    def assert_held(self,ids,stopped):
        assert ids==IDS and not self.ingress and tuple(self.stopped)==stopped
    def stop_app(self,n,command,cid):
        self.call("stop_"+n)
        assert cid==IDS[n] and "--signal=KILL" not in command
        self.stopped.append(n)
    def acquire_db(self): self.call("acquire_db"); self.db=True
    def acquire_files(self): self.call("acquire_files"); self.files=True
    def check_db(self): self.call("check_db"); assert self.db
    def check_files(self): self.call("check_files"); assert self.files
    def release_db(self): self.call("release_db"); self.db=False
    def release_files(self): self.call("release_files"); self.files=False
    def check_db_released(self): self.call("db_released"); assert not self.db
    def check_files_released(self): self.call("files_released"); assert not self.files
    def start_app(self,n,command,cid):
        self.call("start_"+n)
        assert not self.db and not self.files and cid==IDS[n]
        self.stopped.remove(n)
    def assert_ready(self,ids): self.call("ready"); assert not self.stopped
    def open_ingress(self): self.call("open"); self.ingress=True
    def assert_public(self,ids): self.call("public"); assert self.ingress
    def hold_on_failure(self): self.call("failure_hold"); self.ingress=False


class IntegratedTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.runs=self.root/"runs"
        self.runs.mkdir(mode=0o700)
        self.lock=self.root/"lock"
        self.lock.touch(mode=0o600)
        self.site=self.root/"sites"/"ccpcerp.local"
        for n in ("public","private"):
            p=self.site/n/"files"
            p.mkdir(parents=True)
            (p/"file").write_bytes(b"fixture")
        (self.site/"site_config.json").write_text('{"encryption_key":"synthetic"}')
        (self.site.parent/"common_site_config.json").write_text("{}")
        self.a=Adapter()
        self.published=[]
        self.runroot=self.runs/("daily-"+SLOT.isoformat())

    def capture(self,root,quiet):
        assert self.a.db and self.a.files
        return produce(root,self.site,TARGET,"daily",{"target":TARGET},
                       quiet,lambda p:p.write_bytes(b"synthetic SQL"),verify)

    def publish(self,p,r):
        assert self.a.ingress and not self.a.db and not self.a.files
        self.published.append(p)
        return verify(p,TARGET)

    def run_one(self,capture=None,publish=None):
        return execute(IDS,TARGET,SLOT,self.lock,self.runs,self.a,
                       capture or self.capture,publish or self.publish)

    def phases(self):
        return [p.name.split("-",1)[1] for p in sorted(self.runroot.glob("[0-9][0-9][0-9]-*"))]

    def test_success_and_duplicate_slot(self):
        r=self.run_one()
        self.assertEqual(r["status"],"COMPLETE")
        self.assertEqual(len(self.published),1)
        self.assertLess(self.phases().index("BOTH_BARRIERS_RELEASED"),self.phases().index("START_BACKEND_ATTEMPTED"))
        self.assertLess(self.phases().index("PUBLIC_RESUMED"),self.phases().index("NAS_ATTEMPTED"))
        with self.assertRaises(RunHeld): self.run_one()
        self.assertEqual(len(self.published),1)

    def test_capture_failure_resumes_without_publication(self):
        def fail(root,quiet):
            quiet()
            self.capture(root,quiet)
            raise OSError("synthetic failure after complete marker")
        r=self.run_one(capture=fail)
        self.assertEqual(r["status"],"CAPTURE_FAILED_PUBLIC_RESUMED")
        self.assertTrue(self.a.ingress)
        self.assertFalse(self.published)
        self.assertFalse((self.runroot/"local-verified.json").exists())
        self.assertEqual(len(list((self.runroot/"candidate-quarantine").iterdir())),1)

    def test_ambiguous_second_acquire_no_restart(self):
        self.a.fail="acquire_files"
        with self.assertRaises(RuntimeError): self.run_one()
        self.assertFalse(self.a.db)
        self.assertNotIn("release_files",self.a.calls)
        self.assertNotIn("start_backend",self.a.calls)
        self.assertFalse(self.a.ingress)

    def test_release_failure_attempts_other_once(self):
        self.a.fail="release_files"
        with self.assertRaises(RunHeld): self.run_one()
        self.assertEqual(self.a.calls.count("release_files"),1)
        self.assertEqual(self.a.calls.count("release_db"),1)
        self.assertNotIn("start_backend",self.a.calls)
        self.assertFalse(self.a.ingress)

    def test_independent_release_check_failure(self):
        self.a.fail="db_released"
        with self.assertRaises(RunHeld): self.run_one()
        self.assertNotIn("start_backend",self.a.calls)
        self.assertFalse(self.a.ingress)

    def test_nas_failure_keeps_public_and_local(self):
        def fail(p,r): raise OSError("synthetic NAS failure")
        r=self.run_one(publish=fail)
        self.assertEqual(r["status"],"NAS_FAILED_LOCAL_PRESERVED")
        self.assertTrue(self.a.ingress)
        self.assertNotIn("failure_hold",self.a.calls)
        self.assertEqual(verify(self.runroot/"candidate-quarantine"/r["receipt"]["run_id"],TARGET),r["receipt"])

    def test_partial_start_never_retried(self):
        self.a.fail="start_websocket"
        with self.assertRaises(RuntimeError): self.run_one()
        self.assertEqual(self.a.calls.count("start_websocket"),1)
        self.assertNotIn("start_frontend",self.a.calls)
        self.assertFalse(self.a.ingress)
        self.assertFalse(self.published)

    def test_wrong_receipt_rejected(self):
        def wrong(root,quiet):
            p,r=self.capture(root,quiet)
            return p,dict(r,manifest="0"*64)
        self.assertEqual(self.run_one(capture=wrong)["status"],"CAPTURE_FAILED_PUBLIC_RESUMED")
        self.assertFalse(self.published)

    def test_changed_local_after_public_resumed_is_not_valid_copy(self):
        original=self.a.assert_public
        def tamper(ids):
            original(ids)
            p=next((self.runroot/"candidate-quarantine").iterdir())/"database.sql.gz"
            p.write_bytes(b"changed")
        self.a.assert_public=tamper
        r=self.run_one()
        self.assertEqual(r["status"],"LOCAL_REVERIFY_FAILED")
        self.assertIsNone(r["receipt"])
        self.assertTrue(self.a.ingress)
        self.assertNotIn("NAS_ATTEMPTED",self.phases())
        self.assertFalse((self.runroot/"publication-eligible.json").exists())
        self.assertFalse(self.published)

    def test_postcommit_gate_revocation_preserves_candidate_without_replay(self):
        from hold_resume import Journal
        from boot_history import classify,read_markers
        original=Journal.mark
        def revoke(journal,phase):
            original(journal,phase)
            if phase=="PUBLIC_RESUMED":
                self.a.ingress=False
        with patch.object(Journal,"mark",revoke):
            with self.assertRaisesRegex(RunHeld,"Committed public access unverified"):
                self.run_one()
        self.assertEqual(self.phases()[-1],"PUBLIC_RESUME_RECHECK_FAILED")
        self.assertEqual(classify("daily",read_markers(self.runroot,"daily"))["action"],"HOLD_RECONCILE")
        self.assertFalse(self.published)
        self.assertEqual(self.a.calls.count("open"),1)
        self.assertNotIn("failure_hold",self.a.calls)
        candidate=next((self.runroot/"candidate-quarantine").iterdir())
        self.assertEqual(verify(candidate,TARGET)["class"],"daily")
        self.assertFalse((self.runroot/"publication-eligible.json").exists())
        with self.assertRaises(RunHeld): self.run_one()

    def test_revocation_at_nas_intent_is_not_a_transfer_failure(self):
        from hold_resume import Journal
        original=Journal.mark
        def revoke(journal,phase):
            original(journal,phase)
            if phase=="NAS_ATTEMPTED":
                self.a.ingress=False
        with patch.object(Journal,"mark",revoke):
            with self.assertRaisesRegex(RunHeld,"Committed public access unverified"):
                self.run_one()
        self.assertEqual(self.phases()[-1],"PUBLIC_RESUME_RECHECK_FAILED")
        self.assertIn("NAS_ATTEMPTED",self.phases())
        self.assertNotIn("NAS_FAILED_LOCAL_PRESERVED",self.phases())
        self.assertFalse(self.published)
        self.assertEqual(self.a.calls.count("open"),1)

    def test_terminal_revocation_does_not_report_completed_capture(self):
        from hold_resume import Journal
        original=Journal.mark
        def revoke(journal,phase):
            original(journal,phase)
            if phase=="NAS_VERIFIED":
                self.a.ingress=False
        with patch.object(Journal,"mark",revoke):
            with self.assertRaisesRegex(RunHeld,"Committed public access unverified"):
                self.run_one()
        self.assertIn("NAS_VERIFIED",self.phases())
        self.assertEqual(self.phases()[-1],"PUBLIC_RESUME_RECHECK_FAILED")
        self.assertEqual(len(self.published),1)
        with self.assertRaises(RunHeld): self.run_one()
        self.assertEqual(len(self.published),1)

    def test_mismatched_nas_receipt_not_success(self):
        r=self.run_one(publish=lambda p,r:dict(r,manifest="0"*64))
        self.assertEqual(r["status"],"NAS_FAILED_LOCAL_PRESERVED")
        self.assertTrue(self.a.ingress)
        self.assertIn("PUBLICATION_ELIGIBLE",self.phases())
        self.assertNotIn("NAS_VERIFIED",self.phases())
        self.assertFalse(r["retry_authorized"])


if __name__=="__main__":
    unittest.main()
