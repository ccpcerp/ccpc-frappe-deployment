import copy
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from installation_history import initialize,advance,inspect,review,reversal_paths,verify_public_history
from sites_storage_review import original_evidence,review_digest,dev,INSTALL_PHASES
from hold_resume import exclusive_lock

class InstallationHistoryTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.lock=self.root/"lock"
        self.lock.touch(mode=0o600)
        self.journal=self.root/"journal"
        sites=self.root/"sites"; sites.mkdir()
        protected=dev(sites)
        self.plan=dict(schema=1,sites=str(sites),retained=str(self.root/"retained"),
                       original=original_evidence(sites),protected=protected,
                       device="999:1" if protected!="999:1" else "999:2")
        self.scope=dict(schema=1,journal=str(self.journal),lock=str(self.lock),
                        plan=review_digest(self.plan),attempt="a"*64)
        self.pin=review_digest(self.scope)
        self.anchor=initialize(self.scope,self.pin)
    def append(self,phase):
        self.anchor=advance(self.scope,self.pin,self.anchor,phase)
    def check(self):
        return inspect(self.scope,self.pin,self.anchor)
    def decision(self):
        return review(self.scope,self.pin,self.anchor,self.plan,
                      all_apps_held=True,new_writes_excluded=True)
    def test_transitions_and_post_admission(self):
        self.assertEqual(self.decision()["action"],"REVIEW_ORIGINAL_PATH_RESUME")
        self.assertTrue(self.decision()["journal_matches_anchor"])
        self.assertFalse(self.decision()["history_custody_verified"])
        with self.assertRaises(RuntimeError): self.append("SWITCH_ATTEMPTED")
        with self.assertRaises(FileExistsError): initialize(self.scope,self.pin)
        self.append("COPY_VERIFIED")
        with self.assertRaises(RuntimeError): self.append("COPY_VERIFIED")
        self.append("SWITCH_ATTEMPTED")
        self.assertEqual(self.decision()["action"],"INSPECT_ACTUAL_MOUNT_AND_PATHS")
        self.append("MOUNTED_VERIFIED")
        self.append("ADMISSION_ATTEMPTED")
        self.assertEqual(self.decision()["action"],"HOLD_RECONCILE_CURRENT_DATA_NO_STALE_ROLLBACK")
        self.append("PUBLIC")
        self.assertFalse(self.decision()["authorized"])
        with self.assertRaises(RuntimeError): self.append("PUBLIC")
    def test_reversal_entries_block_admission_and_future_public_history(self):
        for phase in INSTALL_PHASES[1:4]:
            self.append(phase)
        with self.assertRaisesRegex(RuntimeError,"not PUBLIC"):
            verify_public_history(self.scope,self.pin,self.anchor)
        attempt,placeholder=reversal_paths(self.journal)
        for path in (attempt,placeholder):
            path.symlink_to(self.root/"missing")
            with self.assertRaisesRegex(RuntimeError,"Prior reversal"):
                self.append("ADMISSION_ATTEMPTED")
            self.assertEqual(self.check()["seq"],4)
            path.unlink()
        self.append("ADMISSION_ATTEMPTED")
        self.append("PUBLIC")
        with self.assertRaisesRegex(RuntimeError,"Missing public completion"):
            verify_public_history(self.scope,self.pin,self.anchor)
        attempt.mkdir(mode=0o700)
        with self.assertRaisesRegex(RuntimeError,"Prior reversal"):
            verify_public_history(self.scope,self.pin,self.anchor)
        self.assertEqual(self.check()["seq"],6)

    def test_reversal_marker_denies_initialization(self):
        journal=self.root/"other"
        scope=dict(self.scope,journal=str(journal))
        attempt,_=reversal_paths(journal)
        attempt.touch()
        with self.assertRaisesRegex(RuntimeError,"Prior reversal"):
            initialize(scope,review_digest(scope))
        self.assertFalse(journal.exists())

    def first_write_fixture(self):
        for phase in INSTALL_PHASES[1:4]:
            self.append(phase)
        auth=dict(schema=1,history=self.pin,latest=copy.deepcopy(self.anchor),attempt="c"*64)
        remote=copy.deepcopy(self.anchor)
        calls=[]
        def ack(a):
            remote.clear(); remote.update(a)
            calls.append("ack")
            return dict(remote)
        def pre():
            calls.append("pre")
        def start():
            self.assertEqual(remote["seq"],5)
            self.assertTrue((self.journal/"005.json").is_file())
            calls.append("start")
        def started():
            calls.append("verified")
        def hold():
            calls.append("hold")
        args=dict(read_anchor=lambda:dict(remote),acknowledge=ack,verify_pre_start=pre,
                  start_apps=start,verify_started=started,hold_on_failure=hold)
        def invoke(**overrides):
            from installation_history import first_write
            return first_write(self.scope,self.pin,auth,review_digest(auth),
                               **dict(args,**overrides))
        return invoke,calls,remote

    def test_first_write_ack_before_start_and_no_replay(self):
        invoke,calls,remote=self.first_write_fixture()
        result=invoke()
        self.assertEqual(calls,["pre","ack","pre","start","verified"])
        self.assertEqual(result["anchor"],remote)
        self.assertFalse(result["public_authorized"])
        self.assertFalse(result["reversal_authorized"])
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"):
            invoke()
        self.assertEqual(calls.count("start"),1)

    def test_first_write_failed_ack_never_starts(self):
        invoke,calls,remote=self.first_write_fixture()
        def bad(a):
            a["head"]="0"*64
            return a
        with self.assertRaisesRegex(RuntimeError,"not acknowledged"):
            invoke(acknowledge=bad)
        self.assertEqual(calls,["pre"])
        self.assertEqual(remote["seq"],4)
        self.assertTrue((self.journal/"005.json").exists())
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"):
            invoke()

    def test_first_write_ack_echo_without_readback_denied(self):
        invoke,calls,remote=self.first_write_fixture()
        with self.assertRaisesRegex(RuntimeError,"Independent latest anchor mismatch"):
            invoke(acknowledge=lambda a:a)
        self.assertEqual(calls,["pre"])
        self.assertEqual(remote["seq"],4)

    def test_first_write_started_failure_holds_and_preserves_phase(self):
        invoke,calls,remote=self.first_write_fixture()
        def fail():
            raise RuntimeError("synthetic startup failure")
        with self.assertRaisesRegex(RuntimeError,"synthetic startup failure"):
            invoke(verify_started=fail)
        self.assertEqual(calls,["pre","ack","pre","start","hold"])
        self.assertEqual(remote["seq"],5)
        self.assertEqual(inspect(self.scope,self.pin,remote),remote)
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"):
            invoke()

    def test_first_write_reversal_and_lock_rejected(self):
        invoke,calls,remote=self.first_write_fixture()
        with exclusive_lock(self.lock):
            with self.assertRaises(BlockingIOError): invoke()
        attempt,_=reversal_paths(self.journal)
        attempt.mkdir(mode=0o700)
        with self.assertRaisesRegex(RuntimeError,"Prior reversal"): invoke()
        self.assertEqual(calls,[])
        self.assertEqual(remote["seq"],4)

    def test_worker_requires_exact_held_lock(self):
        from installation_history import NasAnchorWorker
        fd=os.open(self.lock,os.O_RDWR)
        try:
            with self.assertRaisesRegex(RuntimeError,"not held"):
                NasAnchorWorker(self.scope,self.pin,fd)
            with exclusive_lock(self.lock) as owner:
                with self.assertRaises(BlockingIOError):
                    NasAnchorWorker(self.scope,self.pin,fd)
                worker=NasAnchorWorker(self.scope,self.pin,owner)
                self.assertFalse(worker.failed)
        finally:
            os.close(fd)

    def test_first_write_rejects_mixed_custody(self):
        invoke,calls,remote=self.first_write_fixture()
        with self.assertRaisesRegex(RuntimeError,"conflicting first-write adapter"):
            invoke(nas_custody=True)
        self.assertEqual(calls,[])
        self.assertEqual(remote["seq"],4)

    def public_fixture(self):
        from installation_history import restore_public,public_path
        for phase in INSTALL_PHASES[1:5]:
            self.append(phase)
        remote=copy.deepcopy(self.anchor)
        auth=dict(schema=1,history=self.pin,latest=copy.deepcopy(remote),
                  attempt="d"*64,route="e"*64)
        calls=[]
        def held(): calls.append("held")
        def opened():
            self.assertTrue((public_path(self.journal)/"001-attempted.json").is_file())
            self.assertEqual(remote["seq"],5)
            calls.append("open")
        def verified(): calls.append("verify")
        def ack(a):
            remote.clear(); remote.update(a)
            calls.append("ack")
            return dict(remote)
        def hold(): calls.append("failure-hold")
        args=dict(read_anchor=lambda:dict(remote),acknowledge=ack,
                  verify_held=held,open_ingress=opened,verify_public=verified,
                  hold_on_failure=hold)
        def invoke(**overrides):
            return restore_public(self.scope,self.pin,auth,review_digest(auth),**dict(args,**overrides))
        return invoke,calls,remote

    def test_public_attempt_before_open_and_verified_completion(self):
        invoke,calls,remote=self.public_fixture()
        result=invoke()
        self.assertEqual(calls,["held","held","open","verify","ack","verify"])
        self.assertEqual(result["anchor"],remote)
        self.assertEqual(verify_public_history(self.scope,self.pin,remote),remote)
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"): invoke()
        self.assertEqual(calls.count("open"),1)

    def test_public_failed_readback_closes_and_blocks_admission(self):
        invoke,calls,remote=self.public_fixture()
        with self.assertRaisesRegex(RuntimeError,"Independent latest anchor mismatch"):
            invoke(acknowledge=lambda a:a)
        self.assertEqual(calls,["held","held","open","verify","failure-hold"])
        self.assertEqual(remote["seq"],5)
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"): invoke()
        from installation_history import scan
        actual=scan(self.journal,self.pin)
        with self.assertRaisesRegex(RuntimeError,"Incomplete public attempt"):
            verify_public_history(self.scope,self.pin,actual)

    def test_public_open_failure_no_replay(self):
        invoke,calls,remote=self.public_fixture()
        def fail(): raise RuntimeError("fixture open failed")
        with self.assertRaisesRegex(RuntimeError,"fixture open failed"):
            invoke(open_ingress=fail)
        self.assertEqual(calls,["held","held","failure-hold"])
        self.assertEqual(remote["seq"],5)
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"): invoke()

    def test_public_second_verification_failure_after_ack(self):
        invoke,calls,remote=self.public_fixture()
        def verify():
            if remote["seq"]==6: raise RuntimeError("fixture post-ack failure")
        with self.assertRaisesRegex(RuntimeError,"fixture post-ack failure"):
            invoke(verify_public=verify)
        self.assertEqual(remote["seq"],6)
        self.assertIn("failure-hold",calls)
        with self.assertRaisesRegex(RuntimeError,"Incomplete public attempt"):
            verify_public_history(self.scope,self.pin,remote)

    def test_public_rejects_existing_attempt_even_dangling_symlink(self):
        invoke,calls,remote=self.public_fixture()
        from installation_history import public_path
        public_path(self.journal).symlink_to(self.root/"missing")
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"): invoke()
        self.assertEqual(calls,[])
        self.assertEqual(remote["seq"],5)

    def test_public_attempt_blocks_earlier_phase_and_first_write(self):
        from installation_history import public_path
        invoke,calls,remote=self.first_write_fixture()
        public_path(self.journal).symlink_to(self.root/"missing")
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"):
            invoke()
        with self.assertRaisesRegex(RuntimeError,"Prior public attempt"):
            self.append("ADMISSION_ATTEMPTED")
        self.assertEqual(calls,[])
        self.assertEqual(remote["seq"],4)

    def test_public_route_binding_rejects_callback_override(self):
        invoke,calls,remote=self.public_fixture()
        with self.assertRaisesRegex(RuntimeError,"Unexpected unbound public route"):
            invoke(route=object())
        self.assertEqual(calls,[])
        self.assertEqual(remote["seq"],5)

    def test_local_public_receipt_inventory_and_failure_marker(self):
        from installation_history import local_public_receipts,public_path
        invoke,calls,remote=self.public_fixture()
        def opened():
            proof=local_public_receipts(self.journal,self.pin,"attempt")
            self.assertEqual(proof["scope"],self.pin)
            self.assertEqual(list(proof["receipts"]),["001-attempted.json"])
        invoke(open_ingress=opened)
        proof=local_public_receipts(self.journal,self.pin,"complete")
        self.assertEqual(proof["receipts"]["002-verified.json"]["latest"],remote)
        with self.assertRaisesRegex(RuntimeError,"Wrong public custody phase"):
            local_public_receipts(self.journal,self.pin,"attempt")
        (public_path(self.journal)/"003-failure.json").touch()
        with self.assertRaisesRegex(RuntimeError,"Incomplete public attempt"):
            local_public_receipts(self.journal,self.pin,"complete")

    def test_truncated_history_and_stale_anchor(self):
        old=copy.deepcopy(self.anchor)
        self.append("COPY_VERIFIED")
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"):
            inspect(self.scope,self.pin,old)
        (self.journal/"002.json").unlink()
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"): self.check()
    def test_tampered_marker_and_scope(self):
        with self.assertRaises(RuntimeError): inspect(self.scope,"0"*64,self.anchor)
        p=self.journal/"001.json"
        p.write_bytes(p.read_bytes()+b" ")
        with self.assertRaisesRegex(RuntimeError,"chain mismatch"): self.check()
    def test_unknown_entry_and_symlink(self):
        p=self.journal/"extra"
        p.touch()
        with self.assertRaises(RuntimeError): self.check()
        p.unlink()
        marker=self.journal/"001.json"
        marker.rename(self.root/"outside")
        marker.symlink_to(self.root/"outside")
        with self.assertRaises(OSError): self.check()
    def test_lock_contention(self):
        with exclusive_lock(self.lock):
            with self.assertRaises(BlockingIOError): self.append("COPY_VERIFIED")
        self.assertEqual(self.check(),self.anchor)
    def test_replaced_directory(self):
        import shutil
        saved=self.root/"saved"
        self.journal.rename(saved)
        shutil.copytree(saved,self.journal)
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"): self.check()
    def test_real_process_kill_after_append_before_anchor(self):
        # Actual independent process, disposable journal only, no external access.
        payload=json.dumps([self.scope,self.pin,self.anchor])
        code=("import json,os,signal,sys; from installation_history import advance;"
              "s,p,a=json.loads(sys.argv[1]); advance(s,p,a,'COPY_VERIFIED');"
              "os.kill(os.getpid(),signal.SIGKILL)")
        run=subprocess.run((sys.executable,"-B","-c",code,payload),
                           cwd=str(Path(__file__).resolve().parent),timeout=15)
        self.assertEqual(run.returncode,-signal.SIGKILL)
        self.assertTrue((self.journal/"002.json").is_file())
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"): self.check()
        with self.assertRaisesRegex(RuntimeError,"anchor mismatch"): self.append("COPY_VERIFIED")
        self.assertEqual(sorted(x.name for x in self.journal.iterdir()),["001.json","002.json"])

if __name__=="__main__": unittest.main()
