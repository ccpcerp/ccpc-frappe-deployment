"""Mocked recovery execution: no live Docker/systemd commands."""
from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
import recover_run as rr

class RecoverTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)
        self.auth=Mock(directory=self.path)
        self.record={}
        self.ids={n:str(i+1)*64 for i,n in enumerate(rr.APPS+("db","redis-cache","redis-queue"))}
        self.ctrl=Mock(spec=rr.VerifiedLifecycle,ids=self.ids)
        self.ctrl.stopped=()
        self.deadline=datetime.now(timezone.utc)+timedelta(minutes=30)

    def run_recovery(self,expected=("frontend",),scope=rr.RECOVERY_SCOPE):
        return rr.recover(self.record,self.auth,"erp.example.test",expected,scope,"test approval",self.deadline)

    def test_wrong_scope_blocks_lock(self):
        with patch.object(rr,"exclusive_lock") as lock:
            with self.assertRaises(RuntimeError):
                self.run_recovery(scope="WRONG")
            lock.assert_not_called()

    def test_exact_order_and_no_stop(self):
        plan={"action":"REVIEW_SAME_ID_RESUME","start":("websocket","frontend")}
        with patch.object(rr,"exclusive_lock"),patch.object(rr,"inspect_recovery_locked",return_value=plan),patch.object(rr,"ManualGates"),patch.object(rr,"VerifiedLifecycle",return_value=self.ctrl),patch.object(rr,"ready_listener") as ready:
            self.assertEqual(self.run_recovery(plan["start"]),"HTTPS_RESUMED_NAMED_LOGIN_PENDING")
            self.assertEqual([c.args[1] for c in self.ctrl.start_app.call_args_list],[self.ids["websocket"],self.ids["frontend"]])
            ready.assert_called_once_with(self.ids["backend"],"backend",self.record)
            self.ctrl.stop_app.assert_not_called()
            self.ctrl.open_ingress.assert_called_once()
            self.assertTrue(any(p.name.endswith("PUBLIC_RESUMED") for p in (self.path/"recovery-attempt").iterdir()))

    def test_ambiguous_or_wrong_plan_rejected(self):
        for plan in ({"action":"INSPECT_PENDING_START","start":()},
                     {"action":"REVIEW_SAME_ID_RESUME","start":("backend","frontend")}):
            with patch.object(rr,"exclusive_lock"),patch.object(rr,"inspect_recovery_locked",return_value=plan),patch.object(rr,"VerifiedLifecycle") as ctrl:
                with self.assertRaises(RuntimeError):
                    self.run_recovery()
                ctrl.assert_not_called()

    def test_failure_preserved_no_repeat(self):
        plan={"action":"REVIEW_SAME_ID_RESUME","start":("frontend",)}
        self.ctrl.start_app.side_effect=RuntimeError("start failed")
        with patch.object(rr,"exclusive_lock"),patch.object(rr,"inspect_recovery_locked",return_value=plan),patch.object(rr,"ManualGates"),patch.object(rr,"VerifiedLifecycle",return_value=self.ctrl),patch.object(rr,"ready_listener"):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    self.run_recovery()
            self.ctrl.start_app.assert_called_once()
            self.ctrl.hold_on_failure.assert_called_once()
            self.ctrl.open_ingress.assert_not_called()
            self.assertTrue(any(p.name.endswith("FAILURE_INGRESS_HELD") for p in (self.path/"recovery-attempt").iterdir()))

if __name__=="__main__":
    unittest.main()
