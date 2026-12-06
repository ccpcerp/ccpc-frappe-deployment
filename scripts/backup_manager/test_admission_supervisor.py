import sys
import unittest
from admission_review import bounded_check,supervise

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
