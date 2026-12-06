import sys
import unittest
from admission_review import bounded_check,supervise,stop_and_observe

class SupervisorTests(unittest.TestCase):
    def test_checker_failure_and_timeout(self):
        self.assertTrue(bounded_check((sys.executable,"-c","pass"),2))
        self.assertFalse(bounded_check((sys.executable,"-c","raise SystemExit(1)"),2))
        self.assertFalse(bounded_check((sys.executable,"-c","import time;time.sleep(5)"),.1))
        self.assertFalse(bounded_check(("/missing-ccpc-checker",),1))
    def test_wrong_unit_pair_and_initial_denial(self):
        with self.assertRaises(ValueError):
            supervise(("false",),"ccpc-x.socket","ccpc-y.service",check_timeout=1,stop_timeout=1,interval=.1)
        with self.assertRaises(RuntimeError):
            supervise(("/usr/bin/false",),"ccpc-x.socket","ccpc-x.service",check_timeout=1,stop_timeout=1,interval=.1)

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
