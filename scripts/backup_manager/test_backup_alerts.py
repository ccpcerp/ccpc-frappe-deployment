from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo
from backup_alerts import event,event_from_daily_history,plan_daily_alerts,dispatch,enqueue,EVENTS

DUE=datetime(2026,12,5,2,tzinfo=ZoneInfo("Asia/Manila"))
TARGET="a"*64


class AlertTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.lock=self.root/"lock"
        self.lock.touch(mode=0o600)
        self.item=event(TARGET,DUE,"NAS_FAILED_LOCAL_PRESERVED")

    def test_fixed_message_and_quiet(self):
        self.assertIsNone(event(TARGET,DUE,"CURRENT_PAIR_VERIFIED"))
        self.assertIsNone(event(TARGET,DUE,"REVIEW_CAPTURE_ELIGIBILITY"))
        for code in EVENTS: self.assertEqual(event(TARGET,DUE,code)["code"],code)
        with self.assertRaises(ValueError): event(TARGET,DUE,"secret traceback")

    def test_daily_history_terminal_and_incomplete(self):
        from boot_history import TERMINAL
        for path,status in TERMINAL["daily"].items():
            item=event_from_daily_history(TARGET,DUE,path)
            if status=="CLEAR_HISTORY":
                self.assertIsNone(item)
            else:
                self.assertEqual(item,event(TARGET,DUE,path[-1]))
            self.assertEqual(event_from_daily_history(TARGET,DUE,path[:-1]),
                             event(TARGET,DUE,"UNRESOLVED_ATTEMPT"))
        self.assertEqual(event_from_daily_history(TARGET,DUE,()),
                         event(TARGET,DUE,"UNRESOLVED_ATTEMPT"))
        self.assertEqual(event_from_daily_history(TARGET,DUE,("NAS_VERIFIED",)),
                         event(TARGET,DUE,"UNRESOLVED_ATTEMPT"))
        with self.assertRaises(ValueError):
            event_from_daily_history(TARGET,DUE,("private traceback",))

    def test_daily_history_public_recheck_failure_not_quiet(self):
        from boot_history import TERMINAL
        for path in TERMINAL["daily"]:
            for n in range(path.index("PUBLIC_RESUMED")+1,len(path)+1):
                item=event_from_daily_history(TARGET,DUE,
                          path[:n]+("PUBLIC_RESUME_RECHECK_FAILED",))
                self.assertEqual(item,event(TARGET,DUE,"PUBLIC_RESUME_RECHECK_FAILED"))
                self.assertEqual(item["severity"],"critical")
        self.assertEqual(event_from_daily_history(TARGET,DUE,
            ("PUBLIC_RESUME_RECHECK_FAILED",)),event(TARGET,DUE,"UNRESOLVED_ATTEMPT"))

    def test_daily_plan_keeps_unresolved_history_despite_current_pair(self):
        from boot_history import DAILY_BAD,TERMINAL
        now=DUE.replace(hour=3)
        receipt=dict(target=TARGET,manifest="b"*64,run_id="c"*32,
                     captured_at=now.isoformat(),**{"class":"daily"})
        complete=next(p for p,s in TERMINAL["daily"].items() if s=="CLEAR_HISTORY")
        history=(("2026-12-04",DAILY_BAD[:3]),("2026-12-05",complete))
        result=plan_daily_alerts(now,TARGET,[receipt],[receipt],history)
        self.assertEqual(result["policy"]["decision"],"CURRENT_PAIR_VERIFIED")
        self.assertEqual([e["code"] for e in result["events"]],["UNRESOLVED_ATTEMPT"])
        self.assertTrue(result["review_required"])
        for k in ("capture_authorized","delivery_authorized","replay_authorized","deletion_authorized"):
            self.assertFalse(result[k])

    def test_daily_plan_attempt_and_inventory_validation(self):
        now=DUE.replace(hour=3)
        history=(("2026-12-05",("PREFLIGHT_PASS",)),)
        result=plan_daily_alerts(now,TARGET,[],[],history)
        self.assertEqual(result["policy"]["decision"],"REVIEW_PREVIOUS_ATTEMPT")
        self.assertEqual([e["code"] for e in result["events"]],["UNRESOLVED_ATTEMPT"])
        with self.assertRaises(ValueError):
            plan_daily_alerts(now,TARGET,[],[],history+history)
        with self.assertRaises(ValueError):
            plan_daily_alerts(now,TARGET,[],[],(("2026-12-06",()),))
        result=plan_daily_alerts(now,TARGET,[],[],())
        self.assertFalse(result["review_required"])
        self.assertEqual(result["policy"]["decision"],"REVIEW_CAPTURE_ELIGIBILITY")
        result=plan_daily_alerts(now.replace(hour=4),TARGET,[],[],())
        self.assertEqual([e["code"] for e in result["events"]],["MISSED_WINDOW_REVIEW"])

    def test_combined_review_pinned_inventory_and_missing_copies(self):
        from unittest.mock import MagicMock,patch
        from boot_identity import digest
        from boot_history import TERMINAL
        from deployment_preflight import review_daily_backups
        now=DUE.replace(hour=3)
        receipt=dict(target=TARGET,manifest="b"*64,run_id="c"*32,
                     captured_at=DUE.isoformat(),**{"class":"daily"})
        older=dict(receipt,run_id="d"*32,captured_at=DUE.replace(day=4).isoformat())
        config={"schema":3}
        cp=digest(config)
        scope={"schema":1,"configuration":cp,"expected":[older,receipt]}
        complete=next(p for p,s in TERMINAL["daily"].items() if s=="CLEAR_HISTORY")
        observed={"history":(("2026-12-04",complete),("2026-12-05",complete)),
                  "local":(receipt,),"expected":(older,receipt),
                  "missing_local":(older["run_id"],)}
        remote={"nas":(receipt,),"missing":(older["run_id"],),
                "nas_live_verified":True,"publication_authorized":False,
                "replay_authorized":False,"deletion_authorized":False}
        b=MagicMock(root=self.root,lock=self.lock,pinned=TARGET)
        b.record.return_value={"ids":{}}
        b.history.return_value={}
        b.installation.local.return_value={"completion":"fixture"}
        (self.root/"daily").mkdir(mode=0o700)
        with patch("deployment_preflight.build_binding",return_value=b), \
             patch("boot_evidence.local_daily_receipts",return_value=observed) as local, \
             patch("publish_nas.review_nas_inventory",return_value=remote) as nas:
            result=review_daily_backups(config,cp,scope,digest(scope),now)
            self.assertEqual(result["policy"]["decision"],"CURRENT_PAIR_VERIFIED")
            self.assertEqual([e["code"] for e in result["events"]],["EXPECTED_BACKUP_BOTH_MISSING"])
            self.assertTrue(result["review_required"])
            self.assertTrue(result["nas_live_verified"])
            for key in ("capture_authorized","delivery_authorized","replay_authorized",
                        "deletion_authorized","publication_authorized","deployment_authorized","restore_authorized"):
                self.assertFalse(result[key])
            self.assertEqual(local.call_count,2)
            nas.assert_called_once()
            nas.reset_mock()
            bad=dict(scope,expected=[receipt])
            with self.assertRaisesRegex(RuntimeError,"independent pin"):
                review_daily_backups(config,cp,bad,digest(bad),now)
            nas.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,"scope mismatch"):
                review_daily_backups(config,cp,scope,"0"*64,now)
            nas.assert_not_called()
            local.side_effect=[observed,dict(observed,local=())]
            with self.assertRaisesRegex(RuntimeError,"evidence changed"):
                review_daily_backups(config,cp,scope,digest(scope),now)

    def test_ack_once_and_deduplicate(self):
        sent=[]
        def send(e): sent.append(e);return e["event_id"]
        self.assertEqual(dispatch(self.root,self.lock,self.item,send),"ACCEPTED")
        self.assertEqual(dispatch(self.root,self.lock,self.item,send),"ALREADY_ACCEPTED")
        self.assertEqual(sent,[self.item])

    def test_failure_no_blind_resend(self):
        def fail(e): raise OSError("private secret")
        self.assertEqual(dispatch(self.root,self.lock,self.item,fail),"REVIEW_DELIVERY_UNKNOWN")
        self.assertEqual(dispatch(self.root,self.lock,self.item,lambda e:self.fail("duplicate send")),
                         "REVIEW_DELIVERY_UNKNOWN")
        d=self.root/self.item["event_id"]
        self.assertNotIn("private secret",(d/"event.json").read_text())
        self.assertFalse((d/"accepted.json").exists())

    def test_bad_ack_and_ambiguous_state(self):
        self.assertEqual(dispatch(self.root,self.lock,self.item,lambda e:"wrong"),"REVIEW_DELIVERY_UNKNOWN")
        self.assertFalse((self.root/self.item["event_id"]/"accepted.json").exists())

    def test_envelope_tampering(self):
        with self.assertRaises(ValueError): dispatch(self.root,self.lock,dict(self.item,message="secret"),lambda e:None)

    def test_incomplete_outbox_refused(self):
        (self.root/self.item["event_id"]).mkdir(mode=0o700)
        with self.assertRaises(OSError): dispatch(self.root,self.lock,self.item,lambda e:None)

    def test_new_slot_and_new_code_are_distinct(self):
        self.assertNotEqual(self.item["event_id"],event(TARGET,DUE,"UNRESOLVED_ATTEMPT")["event_id"])


if __name__=="__main__": unittest.main()
