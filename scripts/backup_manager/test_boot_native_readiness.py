"""Synthetic command/guard tests; never connect to production."""
import unittest
from boot_native_readiness import NativeReadiness, DB_SQL
from hold_resume import DATA, APPS, DOCKER

IDS = {n: format(i+1, "064x") for i,n in enumerate(DATA+APPS)}

class NativeTests(unittest.TestCase):
    def setup_provider(self, responses, *, guard_fail=None, frontend_fail=False):
        self.t = 0
        self.calls, self.guards, self.http = [], [], 0
        responses = iter(responses)
        def sleep(t):
            self.t += t
        def run(argv, data, timeout):
            self.calls.append((argv, data, timeout))
            return next(responses, None)
        def guard(n,c):
            self.guards.append((n,c))
            if len(self.guards) == guard_fail:
                raise RuntimeError("guard failed")
        def frontend():
            self.http += 1
            if frontend_fail:
                raise RuntimeError("HTTP failed")
        return NativeReadiness(IDS, "fixture_db", "fixture-host", "fixture.local",
                               guard, frontend, runner=run, clock=lambda: self.t,
                               sleep=sleep, budget=5, interval=1)

    def test_db_stable_and_guarded(self):
        ok="OFF\n0\nfixture_db"
        p=self.setup_provider([ok,None,ok,ok,ok])
        p.ready("db",IDS["db"])
        self.assertEqual(len(self.calls),5)
        self.assertEqual(len(self.guards),10)
        for argv,data,timeout in self.calls:
            self.assertEqual(argv[:6],DOCKER+("exec","-i",IDS["db"]))
            self.assertEqual(data,DB_SQL.encode())
            self.assertGreater(timeout,0)

    def test_db_invariant_fails_without_retry(self):
        for bad in ("ON\n0\nfixture_db","OFF\n1\nfixture_db",
                    "OFF\n0\nwrong","OFF\n0\nfixture_db\nother"):
            with self.subTest(bad=bad):
                p=self.setup_provider([bad])
                with self.assertRaisesRegex(RuntimeError,"unexpected"):
                    p.ready("db",IDS["db"])
                self.assertEqual(len(self.calls),1)

    def test_timeout_and_guard_failure(self):
        p=self.setup_provider([])
        with self.assertRaisesRegex(RuntimeError,"timeout"):
            p.ready("redis-cache",IDS["redis-cache"])
        self.assertEqual(len(self.calls),5)
        p=self.setup_provider(["PONG"],guard_fail=2)
        with self.assertRaisesRegex(RuntimeError,"guard"):
            p.ready("redis-cache",IDS["redis-cache"])

    def test_redis_and_backend(self):
        p=self.setup_provider(["PONG","PONG","LISTENING","CCPC_NATIVE_SITE_READY"])
        for name in ("redis-cache","redis-queue","backend"):
            p.ready(name,IDS[name])
        self.assertIn("8000", self.calls[2][0])
        self.assertEqual(self.calls[3][0][-3:],("fixture.local","fixture_db","fixture-host"))

    def test_site_response_not_bypassed(self):
        p=self.setup_provider(["LISTENING","unexpected"])
        with self.assertRaisesRegex(RuntimeError,"unexpected"):
            p.ready("backend",IDS["backend"])

    def test_websocket_and_frontend(self):
        p=self.setup_provider(["LISTENING","LISTENING"])
        p.ready("websocket",IDS["websocket"])
        p.ready("frontend",IDS["frontend"])
        self.assertEqual(self.http,1)
        self.assertEqual(self.calls[0][0][-1],"9000")
        self.assertEqual(self.calls[1][0][-1],"8080")
        p=self.setup_provider(["LISTENING"],frontend_fail=True)
        with self.assertRaisesRegex(RuntimeError,"HTTP"):
            p.ready("frontend",IDS["frontend"])

    def test_wrong_identity_and_scope(self):
        p=self.setup_provider([])
        with self.assertRaisesRegex(RuntimeError,"identity"):
            p.ready("db",IDS["backend"])
        with self.assertRaisesRegex(RuntimeError,"scope"):
            p.assert_ready(dict(IDS,db=IDS["backend"]))
        self.assertFalse(self.calls)

    def test_end_to_end_readiness_order(self):
        p=self.setup_provider(["OFF\n0\nfixture_db"]*3+["PONG","PONG","LISTENING",
            "CCPC_NATIVE_SITE_READY","LISTENING","LISTENING"])
        p.assert_ready(IDS)
        self.assertEqual([argv[5] for argv,_,_ in self.calls],
            [IDS["db"]]*3+[IDS["redis-cache"],IDS["redis-queue"],IDS["backend"],
                         IDS["backend"],IDS["websocket"],IDS["frontend"]])
        self.assertEqual(self.http,1)
