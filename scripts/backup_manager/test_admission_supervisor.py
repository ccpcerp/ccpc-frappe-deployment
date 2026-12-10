import sys
import unittest
from admission_review import bounded_check,supervise,stop_and_observe,supervisor_cycle

class SupervisorTests(unittest.TestCase):
    def test_checker_failure_and_timeout(self):
        self.assertTrue(bounded_check((sys.executable,"-c","pass"),2))
        self.assertFalse(bounded_check((sys.executable,"-c","raise SystemExit(1)"),2))
        self.assertFalse(bounded_check((sys.executable,"-c","import time;time.sleep(5)"),.1))
        self.assertFalse(bounded_check(("/missing-ccpc-checker",),1))
    def test_wrong_unit_pair_and_initial_denial(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with self.assertRaises(ValueError):
                supervise(("false",),"ccpc-x.socket","ccpc-y.service",transition_root=root,check_timeout=1,stop_timeout=1,interval=.1)
            with self.assertRaisesRegex(RuntimeError,"Initial admission denied"):
                supervise(("/usr/bin/false",),"ccpc-x.socket","ccpc-x.service",transition_root=root,check_timeout=1,stop_timeout=1,interval=.1)

    def test_stop_acknowledges_exact_inactive_units_without_reopening(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        s,a="ccpc-x.socket","ccpc-x.service"
        def state(unit):
            return SimpleNamespace(returncode=0,stdout=(
                f"Id={unit}\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nJob=\n"
            ).encode())
        with patch("subprocess.run",side_effect=[SimpleNamespace(returncode=0,stdout=b""),state(s),state(a)]) as run:
            self.assertIs(stop_and_observe(s,a,timeout=2),True)
            self.assertEqual(run.call_count,3)
            self.assertEqual(run.call_args_list[0].args[0],("/usr/bin/systemctl","stop",s,a))
            self.assertEqual([c.args[0][1] for c in run.call_args_list],["stop","show","show"])
            self.assertTrue(all(0<c.kwargs["timeout"]<=2 for c in run.call_args_list))

    def test_stop_denies_unacknowledged_or_wrong_units(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import subprocess
        s,a="ccpc-x.socket","ccpc-x.service"
        ok=SimpleNamespace(returncode=0,stdout=b"")
        good=b"Id=ccpc-x.socket\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nJob=\n"
        for raw in (good.replace(b"Job=\n",b"Job=123\n"),
                    good.replace(b"ActiveState=inactive",b"ActiveState=active"),
                    good.replace(b"Id=ccpc-x.socket",b"Id=ccpc-y.socket"),
                    good.replace(b"LoadState=loaded",b"LoadState=not-found"),
                    good+b"Job=\n",b""):
            with self.subTest(raw=raw),patch("subprocess.run",side_effect=[ok,SimpleNamespace(returncode=0,stdout=raw)]) as run:
                with self.assertRaises(RuntimeError):
                    stop_and_observe(s,a,timeout=2)
                self.assertEqual(run.call_count,2)
        for failure in (SimpleNamespace(returncode=1,stdout=b""),subprocess.TimeoutExpired("stop",2)):
            with patch("subprocess.run",side_effect=[failure]) as run:
                with self.assertRaises(RuntimeError):
                    stop_and_observe(s,a,timeout=2)
                self.assertEqual(run.call_count,1)
        with patch("subprocess.run") as run:
            with self.assertRaises(ValueError):
                stop_and_observe(s,"ccpc-y.service",timeout=2)
            run.assert_not_called()

    def test_reopen_marker_waits_for_inflight_denial_and_stop(self):
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch
        from hold_resume import transition_guard,Journal
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            daily=root/"daily"
            daily.mkdir(mode=0o700)
            journal=Journal(daily/"daily-2026-12-07")
            journal.mark("CANDIDATE_READY")
            entered=threading.Event()
            release=threading.Event()
            attempted=threading.Event()
            results=[]
            errors=[]
            def stop(*args,**kwargs):
                entered.set()
                if not release.wait(2):
                    raise RuntimeError("Fixture stop release timeout")
                self.assertFalse((journal.directory/"002-REOPEN_ATTEMPTED").exists())
                return True
            def gate():
                try:
                    results.append(supervisor_cycle(("false",),"ccpc-x.socket","ccpc-x.service",
                          transition_root=root,check_timeout=1,stop_timeout=1))
                except BaseException as exc:
                    errors.append(exc)
            def reopen():
                try:
                    attempted.set()
                    with transition_guard(root):
                        journal.mark("REOPEN_ATTEMPTED")
                except BaseException as exc:
                    errors.append(exc)
            with patch("admission_review.bounded_check",return_value=False),patch(
                    "admission_review.stop_and_observe",side_effect=stop):
                g=threading.Thread(target=gate,daemon=True)
                w=threading.Thread(target=reopen,daemon=True)
                g.start()
                try:
                    self.assertTrue(entered.wait(2))
                    w.start()
                    self.assertTrue(attempted.wait(1))
                    self.assertFalse((journal.directory/"002-REOPEN_ATTEMPTED").exists())
                finally:
                    release.set()
                    g.join(3)
                    if w.ident is not None:
                        w.join(3)
                self.assertFalse(g.is_alive() or w.is_alive())
                self.assertEqual(errors,[])
                self.assertEqual(results,[False])
                self.assertTrue((journal.directory/"002-REOPEN_ATTEMPTED").is_file())

    def test_handoff_requires_distinct_pinned_commands(self):
        from admission_review import HandoffGate
        from boot_identity import digest
        from boot_evidence import kernel_boot_id
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            scope=dict(schema=1,root=d,boot=kernel_boot_id(),gate="ccpc-x-gate.service",
                       socket="ccpc-x.socket",service="ccpc-x.service",
                       migration=[str(Path(sys.executable).resolve()),"-c","pass"],
                       runtime=[str(Path(sys.executable).resolve()),"-c","raise SystemExit(1)"])
            HandoffGate(scope,digest(scope))
            with self.assertRaisesRegex(RuntimeError,"scope mismatch"):
                HandoffGate(scope,"0"*64)
            scope["runtime"]=scope["migration"]
            with self.assertRaisesRegex(RuntimeError,"Distinct"):
                HandoffGate(scope,digest(scope))

    def test_transition_contention_fails_closed_without_checker_or_stop(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from hold_resume import transition_guard
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with transition_guard(root),patch("admission_review.bounded_check") as check,patch("admission_review.stop_and_observe") as stop:
                with self.assertRaisesRegex(RuntimeError,"Journal guard contention timeout"):
                    supervisor_cycle(("true",),"ccpc-x.socket","ccpc-x.service",
                          transition_root=root,check_timeout=1,stop_timeout=1)
                check.assert_not_called()
                stop.assert_not_called()
