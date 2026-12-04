"""Filesystem and mocked reconciliation tests; no live commands."""
import hashlib
import json
from datetime import datetime,timezone,timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
import bound_run as br
from hold_resume import APPS,DATA,Journal
from recovery_plan import NORMAL,STOP_ORDER,classify,read_journal
from verified_lifecycle import EXIT_CODES
from websocket_authorization import WebsocketAuthorization,RECEIPT,SCOPE,USED

def phases(last, failure=None):
    p=NORMAL[:NORMAL.index(last)+1]
    return p+(failure,) if failure else p

def states(*stopped):
    return {n:dict(Running=n not in stopped,OOMKilled=False,
                   ExitCode=EXIT_CODES[n] if n in stopped else 0) for n in APPS}

class RecoveryTests(unittest.TestCase):
    def test_partial_frontend(self):
        r=classify(phases("STOP_FRONTEND_PASS","FAILURE_INGRESS_HELD"),states("frontend"),"inactive")
        self.assertEqual(r["start"],("frontend",))

    def test_full_stop_capture_failure(self):
        r=classify(phases("STOP_BACKEND_PASS","FAILURE_INGRESS_HELD"),states(*APPS),"inactive")
        self.assertEqual(r["start"],APPS)
        self.assertFalse(r["local_capture_recorded"])

    def test_pending_stop_no_retry(self):
        r=classify(phases("STOP_WEBSOCKET_ATTEMPTED"),states("frontend"),"inactive")
        self.assertEqual((r["action"],r["start"]),("INSPECT_PENDING_STOP",()))

    def test_late_stop(self):
        r=classify(phases("STOP_WEBSOCKET_ATTEMPTED"),states("frontend","websocket"),"inactive")
        self.assertEqual(r["start"],("websocket","frontend"))

    def test_pending_start_both_states(self):
        for stopped in (APPS,("frontend","websocket")):
            r=classify(phases("START_BACKEND_ATTEMPTED"),states(*stopped),"inactive")
            self.assertEqual((r["action"],r["start"]),("INSPECT_PENDING_START",()))

    def test_resume_failure_after_backend_pass(self):
        r=classify(phases("START_BACKEND_PASS","FAILURE_INGRESS_HELD"),states("frontend","websocket"),"inactive")
        self.assertEqual(r["start"],("websocket","frontend"))
        self.assertTrue(r["local_capture_recorded"])

    def test_invalid_state_and_exit(self):
        p=phases("STOP_FRONTEND_PASS")
        for s in (states(),states("backend"),states(*APPS)):
            with self.assertRaises(RuntimeError):
                classify(p,s,"inactive")
        s=states("frontend")
        s["frontend"]["OOMKilled"]=True
        with self.assertRaises(RuntimeError):
            classify(p,s,"inactive")

    def test_ingress_uncertain(self):
        r=classify(phases("STOP_FRONTEND_PASS","FAILURE_INGRESS_UNVERIFIED"),states("frontend"),"inactive")
        self.assertEqual((r["action"],r["start"]),("INSPECT_INGRESS",()))

    def test_nas_failure_no_service_action(self):
        r=classify(phases("NAS_ATTEMPTED","NAS_FAILED_LOCAL_PRESERVED"),states(),"active")
        self.assertEqual((r["action"],r["start"]),("REVIEW_LOCAL_NAS_ONLY",()))
        self.assertEqual(classify(NORMAL,states(),"active")["action"],"COMPLETE")

    def test_bad_journal_order(self):
        for p in (("STOP_BACKEND_PASS",),("PREFLIGHT_PASS","NAS_VERIFIED"),phases("PREFLIGHT_PASS","FAILURE_INGRESS_HELD")):
            with self.assertRaises(RuntimeError):
                classify(p,states(),"inactive")

    def test_real_journal_read_and_tamper(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"journal"
            j=Journal(p)
            for phase in phases("STOP_FRONTEND_PASS"):
                j.mark(phase)
            for f in p.iterdir():
                self.assertEqual(f.stat().st_mode & 0o777,0o600)
            self.assertEqual(read_journal(p),phases("STOP_FRONTEND_PASS"))
            (p/"001-PREFLIGHT_PASS").write_text("changed")
            with self.assertRaises(RuntimeError):
                read_journal(p)

class BindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run="a"*32
        self.dir=Path(self.tmp.name)/self.run
        self.dir.mkdir(mode=0o700)
        self.ids={n:str(i+1)*64 for i,n in enumerate(APPS+DATA)}
        self.record={"services":{n:{"id":cid} for n,cid in self.ids.items()}}
        self.now=datetime(2026,12,4,7,tzinfo=timezone.utc)
        r=dict(schema=1,scope=SCOPE,run_id=self.run,record_id=br.sc.record_id(self.record),
               container_id=self.ids["websocket"],approved_at=self.now.isoformat(),
               expires_at=(self.now+timedelta(minutes=30)).isoformat(),owner_approval_ref="test")
        b=json.dumps(r).encode()
        p=self.dir/RECEIPT
        p.write_bytes(b)
        p.chmod(0o600)
        self.auth=WebsocketAuthorization(self.dir,self.run,r["record_id"],r["container_id"],hashlib.sha256(b).hexdigest(),clock=lambda:self.now)

    def test_bound_receipt_real_consumption(self):
        op=Mock()
        ctrl,j=br.build(self.record,self.auth,op)
        self.assertEqual(j,self.dir/"journal")
        ctrl.gates.require_websocket_authorization(self.record,self.ids["websocket"])
        ctrl.gates.consume_websocket_authorization(self.record,self.ids["websocket"])
        self.assertTrue((self.dir/USED).is_file())
        with self.assertRaises(RuntimeError):
            ctrl.gates.require_websocket_authorization(self.record,self.ids["websocket"])

    def test_historical_receipt_not_reauthorization(self):
        self.auth.consume(br.sc.record_id(self.record),self.ids["websocket"])
        self.auth.clock=lambda:self.now+timedelta(hours=3)
        self.auth.verify_historical(br.sc.record_id(self.record),self.ids["websocket"])
        with self.assertRaises(RuntimeError):
            self.auth.require(br.sc.record_id(self.record),self.ids["websocket"])
        with (self.dir/RECEIPT).open("ab") as f:
            f.write(b" ")
        with self.assertRaises(RuntimeError):
            self.auth.verify_historical(br.sc.record_id(self.record),self.ids["websocket"])

    def test_orchestration_exact_path_and_lock(self):
        with patch.object(br,"execute",return_value="receipt") as run:
            self.assertEqual(br.execute_bound(self.record,self.auth,Mock(),Mock(),Mock()),"receipt")
            self.assertEqual(run.call_args.args[:3],(self.ids,br.sc.LOCK,self.dir/"journal"))

    def test_existing_journal_rejected(self):
        (self.dir/"journal").mkdir()
        with self.assertRaises(RuntimeError):
            br.build(self.record,self.auth,Mock())

    def test_wrong_record_rejected(self):
        with self.assertRaises(RuntimeError):
            br.build(dict(self.record,extra="wrong"),self.auth,Mock())

    def test_delegate_failure_not_bypassed(self):
        op=Mock()
        op.writers_held.side_effect=RuntimeError("writer")
        ctrl,_=br.build(self.record,self.auth,op)
        with self.assertRaises(RuntimeError):
            ctrl.gates.writers_held(self.record)
        self.assertFalse((self.dir/USED).exists())

if __name__=="__main__":
    unittest.main()
