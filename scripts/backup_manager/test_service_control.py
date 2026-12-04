"""Mocked exact service control and bounded failure tests, no live commands."""
import unittest
from unittest.mock import Mock, patch
import json

import service_control as sc
from hold_resume import APPS, DATA, signal_plan, start_plan


class ServiceControlTests(unittest.TestCase):
    def setUp(self):
        self.ids = {s: str(i+1)*64 for i, s in enumerate(APPS + DATA)}
        self.record = {"services": {s: {"id": cid} for s, cid in self.ids.items()}}
        self.gates = Mock(spec_set=["before_hold", "drained", "writers_held", "public_verified"])
        self.ctrl = sc.ServiceControl(self.record, self.gates)
        self.probe = self.start_patch("service_control.target.probe", return_value=self.record)
        self.run = self.start_patch("service_control.run")
        self.ping = self.start_patch("service_control.ping")

    def start_patch(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def test_preflight(self):
        self.start_patch("service_control.load_record", return_value=self.record)
        self.ctrl.preflight(self.ids)
        self.gates.before_hold.assert_called_once_with(self.record)
        self.run.assert_not_called()

    def test_wrong_record(self):
        self.probe.return_value = {"wrong": True}
        with self.assertRaises(RuntimeError):
            self.ctrl.close_ingress()
        self.run.assert_not_called()

    def test_close_and_drain(self):
        self.ctrl.close_ingress()
        self.run.assert_called_once_with(("systemctl", "stop", sc.target.SOCKET, sc.target.UNIT.name), timeout=45)
        self.gates.drained.assert_called_once_with(self.record)

    def test_stop_order(self):
        with self.assertRaises(RuntimeError):
            self.ctrl.stop_app(signal_plan(self.ids, "backend"), self.ids["backend"])
        self.run.assert_not_called()

    def test_term_only(self):
        self.start_patch("service_control.target.docker", return_value=json.dumps([{
            "State": {"Running": False, "ExitCode": 143, "OOMKilled": False}}]))
        self.start_patch("service_control.target.identity")
        self.ctrl.stop_app(signal_plan(self.ids, "frontend"), self.ids["frontend"])
        self.run.assert_called_once_with(signal_plan(self.ids, "frontend"))
        self.assertEqual(self.ctrl.stopped, ("frontend",))

    def test_forced_exit_rejected(self):
        self.start_patch("service_control.target.docker", return_value=json.dumps([{
            "State": {"Running": False, "ExitCode": 137, "OOMKilled": False}}]))
        self.start_patch("service_control.target.identity")
        with self.assertRaises(RuntimeError):
            self.ctrl.stop_app(signal_plan(self.ids, "frontend"), self.ids["frontend"])
        self.assertEqual(self.ctrl.stopped, ())
        self.assertEqual(self.run.call_count, 1)

    def test_timeout_no_escalation(self):
        self.start_patch("service_control.await_check", side_effect=RuntimeError("timeout"))
        with self.assertRaises(RuntimeError):
            self.ctrl.stop_app(signal_plan(self.ids, "frontend"), self.ids["frontend"])
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.ctrl.stopped, ())

    def test_db_quiet_guard(self):
        self.ctrl.stopped = APPS
        command = self.start_patch("service_control.target.command", return_value="OFF\n0\n1")
        with self.assertRaises(RuntimeError):
            self.ctrl.assert_held(self.ids, APPS)
        command.return_value = "OFF\n0\n0"
        self.ctrl.assert_held(self.ids, APPS)

    def test_start_order(self):
        self.ctrl.stopped = APPS
        with self.assertRaises(RuntimeError):
            self.ctrl.start_app(start_plan(self.ids, "frontend"), self.ids["frontend"])
        self.run.assert_not_called()

    def test_start_existing_only(self):
        self.ctrl.stopped = APPS
        self.start_patch("service_control.target.command", return_value="OFF\n0\n0")
        self.start_patch("service_control.target.docker", return_value="[{}]")
        self.start_patch("service_control.target.identity")
        self.start_patch("service_control.subprocess.run", return_value=Mock(returncode=0))
        self.ctrl.start_app(start_plan(self.ids, "backend"), self.ids["backend"])
        self.run.assert_called_once_with(start_plan(self.ids, "backend"))
        self.assertEqual(self.ctrl.stopped, ("websocket", "frontend"))

    def test_open_requires_ready(self):
        with self.assertRaises(RuntimeError):
            self.ctrl.open_ingress()
        self.run.assert_not_called()

    def test_open_correct_socket(self):
        self.ctrl.assert_ready(self.ids)
        self.ctrl.open_ingress()
        self.run.assert_called_once_with(("systemctl", "start", sc.target.SOCKET), timeout=30)
        self.ctrl.assert_public(self.ids)
        self.gates.public_verified.assert_called_once_with(self.record)

    def test_bounded_poll(self):
        tick = iter([0, 0, 1, 2])
        with self.assertRaises(RuntimeError):
            sc.await_check(lambda: False, timeout=2, clock=lambda: next(tick),
                           sleep=lambda _: None)


if __name__ == "__main__":
    unittest.main()
