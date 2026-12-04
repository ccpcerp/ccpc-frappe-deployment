"""Synthetic regression only; no actual Docker or production access."""
import json
import unittest
from unittest.mock import Mock, patch
import verified_lifecycle as vl
from hold_resume import APPS, DATA, signal_plan, start_plan

class VerifiedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.ids = {s: str(i+1)*64 for i,s in enumerate(APPS+DATA)}
        self.record = {"services": {s: {"id": cid} for s,cid in self.ids.items()}}
        self.gates = Mock()
        self.ctrl = vl.VerifiedLifecycle(self.record, self.gates)
        self.first = (123, "start", 456, ("config", "/test", "argv"))

    def test_exact_commands(self):
        self.assertEqual(vl.stop_command(self.ids,"frontend"),vl.DOCKER+("exec",self.ids["frontend"],"nginx","-s","quit"))
        self.assertEqual(vl.stop_command(self.ids,"backend"),vl.DOCKER+("kill","--signal=TERM",self.ids["backend"]))
        self.assertEqual(vl.stop_command(self.ids,"websocket"),vl.DOCKER+("kill","--signal=KILL",self.ids["websocket"]))
        with self.assertRaises(RuntimeError):
            vl.stop_command(self.ids,"db")

    def test_strict_exit_codes(self):
        for n,code in vl.EXIT_CODES.items():
            vl.acceptable_exit({"Running":False,"OOMKilled":False,"ExitCode":code},n)
            for bad in (0,1,137,143):
                if bad != code:
                    with self.assertRaises(RuntimeError):
                        vl.acceptable_exit({"Running":False,"OOMKilled":False,"ExitCode":bad},n)
            with self.assertRaises(RuntimeError):
                vl.acceptable_exit({"Running":False,"OOMKilled":True,"ExitCode":code},n)

    def test_frontend_native_quit(self):
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",return_value=self.first), patch.object(vl.sc,"run") as run, patch.object(vl.target,"docker",return_value=json.dumps([{"State":{"Running":False,"OOMKilled":False,"ExitCode":0}}])), patch.object(vl.target,"identity",return_value=self.record["services"]["frontend"]):
            self.ctrl.stop_app(signal_plan(self.ids,"frontend"),self.ids["frontend"])
            run.assert_called_once_with(vl.stop_command(self.ids,"frontend"))
            self.assertEqual(self.ctrl.stopped,("frontend",))
            self.gates.consume_websocket_authorization.assert_not_called()

    def test_websocket_refuses_missing_approval(self):
        self.ctrl.stopped = ("frontend",)
        self.gates.require_websocket_authorization.side_effect = RuntimeError("no approval")
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",return_value=self.first), patch.object(vl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"websocket"),self.ids["websocket"])
            run.assert_not_called()
            self.gates.consume_websocket_authorization.assert_not_called()

    def test_websocket_client_blocks_exit(self):
        self.ctrl.stopped = ("frontend",)
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",return_value=self.first), patch.object(vl,"no_websocket_clients",side_effect=RuntimeError("client")), patch.object(vl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"websocket"),self.ids["websocket"])
            run.assert_not_called()
            self.gates.consume_websocket_authorization.assert_not_called()

    def test_websocket_durable_consumption_failure(self):
        self.ctrl.stopped = ("frontend",)
        self.gates.consume_websocket_authorization.side_effect = RuntimeError("cannot consume")
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",return_value=self.first), patch.object(vl,"no_websocket_clients"), patch.object(vl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"websocket"),self.ids["websocket"])
            run.assert_not_called()
            self.assertTrue(self.ctrl.websocket_attempted)

    def test_websocket_one_attempt_no_retry_after_timeout(self):
        self.ctrl.stopped = ("frontend",)
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",return_value=self.first), patch.object(vl,"no_websocket_clients") as clients, patch.object(vl.sc,"run") as run, patch.object(vl.sc,"await_check",side_effect=RuntimeError("timeout")):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    self.ctrl.stop_app(signal_plan(self.ids,"websocket"),self.ids["websocket"])
            run.assert_called_once_with(vl.stop_command(self.ids,"websocket"))
            self.gates.consume_websocket_authorization.assert_called_once_with(self.record,self.ids["websocket"])
            self.assertEqual(clients.call_count,2)
            self.assertEqual(self.ctrl.stopped,("frontend",))

    def test_changed_identity_blocks_stop(self):
        with patch.object(self.ctrl,"assert_held"), patch.object(vl,"snapshot",side_effect=[self.first,(124,*self.first[1:])]), patch.object(vl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"frontend"),self.ids["frontend"])
            run.assert_not_called()

    def test_wrong_order_blocks_stop(self):
        with patch.object(vl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"backend"),self.ids["backend"])
            run.assert_not_called()

    def test_restart_rechecks_profile(self):
        self.ctrl.stopped = ("frontend","websocket","backend")
        with patch.object(vl.sc.ServiceControl,"start_app") as start, patch.object(vl,"snapshot") as snap:
            self.ctrl.start_app(start_plan(self.ids,"backend"),self.ids["backend"])
            start.assert_called_once()
            snap.assert_called_once_with(self.ids["backend"],"backend",self.record)

if __name__ == "__main__":
    unittest.main()
