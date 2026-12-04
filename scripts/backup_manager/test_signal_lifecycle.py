"""Pure signal policy and mocked service-control tests. No live Docker calls."""
import json
import unittest
from unittest.mock import Mock, patch
import signal_lifecycle as sl
from hold_resume import APPS, DATA, signal_plan


class SignalLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.ids = {s: str(i+1)*64 for i,s in enumerate(APPS+DATA)}
        self.record = {"services": {s: {"id": cid} for s,cid in self.ids.items()}}
        self.profiles = {s: {"config": "x", "exe": "/test", "argv_sha256": "y",
                            "signal": sl.SIGNALS[s][0]} for s in APPS}
        self.ctrl = sl.SignalAwareServiceControl(self.record, Mock(), self.profiles)

    def test_selected_signals(self):
        for s,expected in (("frontend","INT"),("websocket","TERM"),("backend","TERM")):
            self.assertEqual(sl.checked_command(self.ids,s,self.profiles[s],self.profiles)[-2:],
                             ("--signal="+expected,self.ids[s]))

    def test_changed_profile_rejected(self):
        with self.assertRaises(RuntimeError):
            sl.checked_command(self.ids,"frontend",dict(self.profiles["frontend"],exe="/other"),self.profiles)

    def test_incomplete_rehearsal_rejected(self):
        with self.assertRaises(RuntimeError):
            sl.SignalAwareServiceControl(self.record,Mock(),{"frontend":self.profiles["frontend"]})

    def test_masks(self):
        def status(caught,ignored=0,blocked=0,ns="123 1"):
            return "NSpid: %s\nSigCgt: %x\nSigIgn: %x\nSigBlk: %x\n"%(ns,caught,ignored,blocked)
        sl.check_masks(status(2),2)
        sl.check_masks(status(0x4000),15)
        for data in (status(0),status(2,2),status(2,blocked=2),status(2,ns="123 2")):
            with self.assertRaises(RuntimeError):
                sl.check_masks(data,2)

    def test_launch_command(self):
        obj={"Image":"test","Config":{"Cmd":["nginx-entrypoint.sh"],
            "Entrypoint":["/usr/local/bin/entrypoint.sh"],"User":"1000:1000","WorkingDir":"bench"}}
        good=sl.config_fingerprint(obj,"frontend")
        self.assertEqual(len(good),64)
        obj["Config"]["Cmd"]=["other"]
        with self.assertRaises(RuntimeError):
            sl.config_fingerprint(obj,"frontend")

    def test_exits(self):
        for s,code in (("frontend",130),("backend",143),("websocket",143)):
            for ok in (0,code):
                sl.acceptable_exit({"Running":False,"OOMKilled":False,"ExitCode":ok},s)
            for bad in (137,1,143 if code==130 else 130):
                with self.assertRaises(RuntimeError):
                    sl.acceptable_exit({"Running":False,"OOMKilled":False,"ExitCode":bad},s)
            with self.assertRaises(RuntimeError):
                sl.acceptable_exit({"Running":False,"OOMKilled":True,"ExitCode":0},s)

    def test_frontend_int_only(self):
        first=(123,"start",456,self.profiles["frontend"])
        with patch.object(self.ctrl,"assert_held"), patch.object(sl,"snapshot",return_value=first), \
             patch.object(sl.sc,"run") as run, patch.object(sl.target,"docker",return_value=json.dumps([{
                 "State":{"Running":False,"OOMKilled":False,"ExitCode":130}}])), \
             patch.object(sl.target,"identity",return_value=self.record["services"]["frontend"]):
            self.ctrl.stop_app(signal_plan(self.ids,"frontend"),self.ids["frontend"])
            run.assert_called_once_with(sl.DOCKER+("kill","--signal=INT",self.ids["frontend"]))
            self.assertEqual(self.ctrl.stopped,("frontend",))

    def test_changed_pid_no_signal(self):
        first=(123,"start",456,self.profiles["frontend"])
        with patch.object(self.ctrl,"assert_held"), patch.object(sl,"snapshot",side_effect=[first,(124,*first[1:])]), \
             patch.object(sl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"frontend"),self.ids["frontend"])
            run.assert_not_called()

    def test_timeout_no_retry(self):
        first=(123,"start",456,self.profiles["frontend"])
        with patch.object(self.ctrl,"assert_held"), patch.object(sl,"snapshot",return_value=first), \
             patch.object(sl.sc,"run") as run, patch.object(sl.sc,"await_check",side_effect=RuntimeError("timeout")):
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"frontend"),self.ids["frontend"])
            self.assertEqual(run.call_count,1)
            self.assertEqual(self.ctrl.stopped,())

    def test_wrong_order_no_signal(self):
        with patch.object(sl.sc,"run") as run:
            with self.assertRaises(RuntimeError):
                self.ctrl.stop_app(signal_plan(self.ids,"backend"),self.ids["backend"])
            run.assert_not_called()


if __name__=="__main__":
    unittest.main()
