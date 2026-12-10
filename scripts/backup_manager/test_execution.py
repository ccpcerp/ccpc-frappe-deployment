"""Synthetic orchestration regression tests; no Docker, systemd or real NAS."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from backup_set import verify
from capture_local import produce
from hold_resume import APPS, DATA, execute, exclusive_lock, signal_plan
from publish_nas import publish


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = self.root / "maintenance.lock"
        self.lock.touch(mode=0o600)
        self.ids = {s: str(i + 1) * 64 for i, s in enumerate(APPS + DATA)}
        self.adapter = Mock(spec_set=[
            "preflight", "close_ingress", "assert_held", "stop_app",
            "start_app", "assert_ready", "open_ingress", "assert_public",
            "hold_on_failure",
        ])
        self.capture = Mock(return_value=("local", "receipt"))
        self.publish = Mock(return_value="NAS receipt")

    def run_backup(self):
        return execute(self.ids, self.lock, self.root / "journal",
                       self.adapter, self.capture, self.publish)

    def test_order(self):
        timeline = Mock()
        timeline.attach_mock(self.adapter, "adapter")
        timeline.attach_mock(self.capture, "capture")
        timeline.attach_mock(self.publish, "publish")
        self.assertEqual(self.run_backup(), "NAS receipt")
        names = [c[0] for c in timeline.mock_calls]
        self.assertLess(names.index("adapter.close_ingress"), names.index("adapter.stop_app"))
        self.assertLess(names.index("capture"), names.index("adapter.start_app"))
        self.assertLess(names.index("adapter.assert_public"), names.index("publish"))
        stops = [c.args[1] for c in self.adapter.stop_app.call_args_list]
        starts = [c.args[1] for c in self.adapter.start_app.call_args_list]
        self.assertEqual(stops, [self.ids[s] for s in reversed(APPS)])
        self.assertEqual(starts, [self.ids[s] for s in APPS])
        self.assertTrue(any(p.name.endswith("NAS_VERIFIED") for p in (self.root / "journal").iterdir()))

    def test_wrong_target(self):
        self.ids["backend"] = self.ids["db"]
        with self.assertRaises(RuntimeError):
            self.run_backup()
        self.adapter.preflight.assert_not_called()

    def test_no_data_stop(self):
        with self.assertRaises(RuntimeError):
            signal_plan(self.ids, "db")
        self.assertIn("--signal=TERM", signal_plan(self.ids, "websocket"))

    def test_lock_conflict(self):
        with exclusive_lock(self.lock):
            with self.assertRaises(BlockingIOError):
                self.run_backup()
        self.adapter.preflight.assert_not_called()

    def test_preflight_failure(self):
        self.adapter.preflight.side_effect = RuntimeError("wrong route")
        with self.assertRaises(RuntimeError):
            self.run_backup()
        self.adapter.close_ingress.assert_not_called()

    def test_stop_timeout(self):
        self.adapter.stop_app.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.run_backup()
        self.adapter.hold_on_failure.assert_called_once()
        self.capture.assert_not_called()
        self.adapter.open_ingress.assert_not_called()

    def test_capture_failure(self):
        self.capture.side_effect = ValueError("bad capture")
        with self.assertRaises(ValueError):
            self.run_backup()
        self.adapter.hold_on_failure.assert_called_once()
        self.adapter.start_app.assert_not_called()
        self.publish.assert_not_called()

    def test_failed_resume(self):
        self.adapter.assert_ready.side_effect = RuntimeError("bad IP")
        with self.assertRaises(RuntimeError):
            self.run_backup()
        self.adapter.open_ingress.assert_not_called()
        self.adapter.hold_on_failure.assert_called_once()

    def test_failed_public_probe(self):
        self.adapter.assert_public.side_effect = RuntimeError("bad route")
        with self.assertRaises(RuntimeError):
            self.run_backup()
        self.adapter.hold_on_failure.assert_called_once()
        self.publish.assert_not_called()

    def test_nas_failure_no_outage(self):
        self.publish.side_effect = OSError("NAS missing")
        with self.assertRaises(OSError):
            self.run_backup()
        self.adapter.assert_public.assert_called_once()
        self.adapter.hold_on_failure.assert_not_called()
        self.assertTrue(any(p.name.endswith("NAS_FAILED_LOCAL_PRESERVED")
                            for p in (self.root / "journal").iterdir()))


class PublicationTests(unittest.TestCase):
    def setUp(self):
        local = tempfile.TemporaryDirectory()
        remote = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(local.cleanup)
        self.addCleanup(remote.cleanup)
        self.root = Path(local.name)
        self.remote = Path(remote.name)
        site = self.root / "ccpcerp.local"
        for kind in ("public", "private"):
            folder = site / kind / "files"
            folder.mkdir(parents=True)
            (folder / "fixture.txt").write_text(kind)
        (site / "site_config.json").write_text('{"encryption_key":"synthetic"}')
        (self.root / "common_site_config.json").write_text("{}")
        sets = self.root / "sets"
        sets.mkdir(mode=0o700)
        target = "a" * 64
        self.local, self.receipt = produce(
            sets, site, target, "daily", {"target": target}, lambda: None,
            lambda raw: raw.write_text("synthetic SQL"), verify)
        self.modes = []

    @contextmanager
    def mount(self, mode):
        self.modes.append("enter-" + mode)
        try:
            yield self.remote
        finally:
            self.modes.append("exit-" + mode)

    def guard(self, root, mode):
        self.assertEqual(root, self.remote)
        return mode

    def test_publish(self):
        self.assertEqual(publish(self.local, self.receipt, self.mount, self.guard), self.receipt)
        self.assertEqual(self.modes, ["enter-rw", "exit-rw", "enter-ro", "exit-ro"])
        self.assertEqual(verify(self.remote / self.local.name, self.receipt["target"]), self.receipt)

    def test_collision_preserved(self):
        dest = self.remote / self.local.name
        dest.mkdir()
        (dest / "keep").write_text("old")
        with self.assertRaises(RuntimeError):
            publish(self.local, self.receipt, self.mount, self.guard)
        self.assertEqual((dest / "keep").read_text(), "old")

    def test_missing_mount(self):
        with self.assertRaises(RuntimeError):
            publish(self.local, self.receipt, self.mount, lambda *a: None)
        self.assertEqual(list(self.remote.iterdir()), [])

    def test_readback_failure(self):
        @contextmanager
        def bad_mount(mode):
            if mode == "ro":
                (self.remote / self.local.name / "database.sql.gz").write_text("bad")
            yield self.remote
        with self.assertRaises(ValueError):
            publish(self.local, self.receipt, bad_mount, self.guard)
        self.assertEqual(verify(self.local, self.receipt["target"]), self.receipt)

    def test_same_filesystem(self):
        @contextmanager
        def bad_mount(mode):
            yield self.root
        with self.assertRaises(RuntimeError):
            publish(self.local, self.receipt, bad_mount, lambda *a: "local")



class DailyWorkerTests(unittest.TestCase):
    def test_timeout_does_not_release_actual_worker_lock(self):
        import os
        import select
        import time
        from datetime import datetime,timezone
        from unittest.mock import patch
        from boot_identity import digest
        from deployment_preflight import DailyReviewWorker
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            lock=root/"lock"
            lock.touch(mode=0o600)
            config={"fixture":"config"}
            scope={"fixture":"scope"}
            cp,sp=digest(config),digest(scope)
            policy={"max_seconds":1}
            pin=digest(policy)
            r,w=os.pipe()
            worker=DailyReviewWorker()
            def blocked(*args,**kwargs):
                with exclusive_lock(lock):
                    (root/"entered").touch()
                    # Bounded fixture-only pause; parent releases explicitly.
                    ready,_,_=select.select([r],[],[],5)
                    if ready:
                        os.read(r,1)
                    return {"verification_policy":pin,"configuration":cp,
                            "hard_timeout_verified":False,"policy_custody_established":False}
            try:
                # Namespace creation is exercised by the actual root SMB fixture.
                with patch("deployment_preflight._daily_worker_namespace",side_effect=lambda ns:ns), \
                     patch("deployment_preflight.review_daily_with_policy",side_effect=blocked):
                    with self.assertRaises(TimeoutError):
                        worker.run(config,cp,scope,sp,datetime.now(timezone.utc),policy,pin)
                self.assertTrue((root/"entered").is_file())
                self.assertIsNone(worker.poll_exit())
                with self.assertRaises(BlockingIOError):
                    with exclusive_lock(lock):
                        self.fail("Timed-out worker lost its lock")
                with self.assertRaisesRegex(RuntimeError,"already consumed"):
                    worker.run(config,cp,scope,sp,datetime.now(timezone.utc),policy,pin)
            finally:
                os.write(w,b"x")
                end=time.monotonic()+6
                while worker.pid is not None and time.monotonic()<end:
                    worker.poll_exit()
                    time.sleep(.01)
                os.close(r)
                os.close(w)
            self.assertIsNone(worker.pid)
            with exclusive_lock(lock):
                pass



    def test_controller_death_retains_worker_lock_and_denies_result(self):
        import subprocess
        import sys
        # Subreaper is confined to this disposable process, so orphan exit
        # status can be collected without changing the unittest runner.
        source = r"""
import ctypes, os, select, signal, tempfile
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch
from boot_identity import digest
from deployment_preflight import DailyReviewWorker
from hold_resume import exclusive_lock
assert ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0)==0
with tempfile.TemporaryDirectory() as tmp:
    lock=Path(tmp)/"lock"
    lock.touch(mode=0o600)
    entered_r,entered_w=os.pipe()
    release_r,release_w=os.pipe()
    config={"fixture":"config"}
    scope={"fixture":"scope"}
    policy={"max_seconds":10}
    cp,sp,pp=digest(config),digest(scope),digest(policy)
    def blocked(*args,**kwargs):
        with exclusive_lock(lock):
            os.write(entered_w,b"x")
            ready,_,_=select.select([release_r],[],[],5)
            assert ready and os.read(release_r,1)==b"x"
            return {"verification_policy":pp,"configuration":cp,
                    "hard_timeout_verified":False,"policy_custody_established":False}
    controller=os.fork()
    if controller==0:
        try:
            with patch("deployment_preflight._daily_worker_namespace",side_effect=lambda ns:ns), patch("deployment_preflight.review_daily_with_policy",side_effect=blocked):
                DailyReviewWorker().run(config,cp,scope,sp,datetime.now(timezone.utc),policy,pp)
            os._exit(2)
        except BaseException:
            os._exit(3)
    try:
        ready,_,_=select.select([entered_r],[],[],4)
        assert ready and os.read(entered_r,1)==b"x"
        os.kill(controller,signal.SIGKILL)
        got,status=os.waitpid(controller,0)
        assert got==controller and os.WIFSIGNALED(status) and os.WTERMSIG(status)==signal.SIGKILL
        try:
            with exclusive_lock(lock):
                raise AssertionError("Orphan worker lost lock")
        except BlockingIOError:
            pass
    finally:
        os.write(release_w,b"x")
    orphan,status=os.waitpid(-1,0)
    assert orphan>0 and os.WIFEXITED(status) and os.WEXITSTATUS(status)==1
    with exclusive_lock(lock):
        pass
"""
        result=subprocess.run([sys.executable,"-B","-c",source],
                              capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr.decode())



    def test_recorded_review_blocks_unresolved_new_controller(self):
        from datetime import datetime,timezone
        from unittest.mock import patch
        from boot_identity import digest
        from deployment_preflight import review_daily_recorded
        from boot_evidence import private
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            lock=root/"lock"
            lock.touch(mode=0o600)
            journal=root/"daily-review-attempts"
            journal.mkdir(mode=0o700)
            config={"root":str(root),"lock":str(lock)}
            scope={"fixture":"scope"}
            policy={"fixture":"policy"}
            cp,sp,pp=digest(config),digest(scope),digest(policy)
            auth={"schema":1,"configuration":cp,"inventory":sp,"policy":pp,
                  "advance":False,"attempt":"a"*64,"root_identity":list(private(journal)),
                  "previous":[]}
            def invoke(a):
                return review_daily_recorded(config,cp,scope,sp,datetime.now(timezone.utc),
                                             policy,pp,a,digest(a))
            evidence={"configuration":cp,"verification_policy":pp}
            with patch("deployment_preflight.DailyReviewWorker.run",return_value=evidence) as run:
                first=invoke(auth)
                self.assertFalse(first["review_history_custody_established"])
                self.assertTrue((journal/("attempt-"+auth["attempt"])/"completed.json").is_file())
                with self.assertRaisesRegex(RuntimeError,"Unresolved or unknown"):
                    invoke(dict(auth,attempt="b"*64))
                prior=[{"attempt":auth["attempt"],"completion":first["review_completion"]}]
                with self.assertRaisesRegex(RuntimeError,"already consumed"):
                    invoke(dict(auth,previous=prior))
                self.assertEqual(run.call_count,1)
            second=dict(auth,attempt="b"*64,previous=prior)
            with patch("deployment_preflight.DailyReviewWorker.run",side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    invoke(second)
            pending=journal/("attempt-"+second["attempt"])
            self.assertEqual({p.name for p in pending.iterdir()},{"attempted.json"})
            with exclusive_lock(lock):
                pass
            with patch("deployment_preflight.DailyReviewWorker.run") as run:
                with self.assertRaisesRegex(RuntimeError,"Unresolved or unknown"):
                    invoke(dict(second,attempt="c"*64))
                with self.assertRaisesRegex(RuntimeError,"Unresolved prior"):
                    invoke(dict(second,attempt="c"*64,previous=prior+[
                        {"attempt":second["attempt"],"completion":"0"*64}]))
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
