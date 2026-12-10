import unittest
from datetime import datetime
from daily_policy import assess, slot, propose_inventory_advance

TARGET = "a"*64
NOW = datetime.fromisoformat("2026-12-05T02:30:00+08:00")


def receipt(when="2026-12-05T02:10:00+08:00", run="b", kind="daily"):
    return {"target": TARGET, "manifest": "c"*64, "run_id": run*32,
            "class": kind, "captured_at": when}


class DailyPolicyTests(unittest.TestCase):
    def test_inventory_advance_preserves_previous_and_requires_fresh_pair(self):
        from boot_identity import digest
        from boot_history import DAILY_OK
        old=receipt("2026-12-04T02:10:00+08:00",run="d")
        new=receipt()
        historical=dict(old,run_id="e"*32,target="f"*64)
        previous={"schema":2,"configuration":"a"*64,"expected":[old],
                  "historical":[historical]}
        pin=digest(previous)
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        history=(("2026-12-04",complete),("2026-12-05",complete))
        result=propose_inventory_advance(NOW,TARGET,previous,pin,[old,new],
                                        [old,new],[new,old],history)
        self.assertEqual(result["candidate"]["expected"],[old,new])
        self.assertEqual(result["candidate"]["historical"],[historical])
        self.assertEqual(result["candidate_pin"],digest(result["candidate"]))
        self.assertEqual(digest(previous),pin)
        for name in ("custody_established","advance_authorized","capture_authorized",
                     "publication_authorized","deletion_authorized","replay_authorized"):
            self.assertFalse(result[name])
        result["candidate"]["expected"][0]["manifest"]="0"*64
        self.assertEqual(digest(previous),pin)

    def test_inventory_advance_rejects_rewrite_missing_pair_and_unresolved(self):
        from boot_identity import digest
        from boot_history import DAILY_OK
        old=receipt("2026-12-04T02:10:00+08:00",run="d")
        new=receipt()
        previous={"schema":2,"configuration":"a"*64,"expected":[old],"historical":[]}
        pin=digest(previous)
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        history=(("2026-12-04",complete),("2026-12-05",complete))
        for expected,local,nas,journal,p in (
            ([new],[new],[new],history,pin),
            ([dict(old,manifest="0"*64),new],[old,new],[old,new],history,pin),
            ([old,new],[old,new],[new],history,pin),
            ([old,new],[old,new],[old,new],history[:-1],pin),
            ([old,new],[old,new],[old,new],history[:-1]+(("2026-12-05",complete[:-1]),),pin),
            ([old,new],[old,new],[old,new],history,"0"*64),
            ([old,new],[old,new],[old,new],history[:-1]+(("2026-12-05",complete[:-1]+("NAS_FAILED_LOCAL_PRESERVED",)),),pin),
        ):
            with self.subTest(expected=expected,nas=nas,pin=p),self.assertRaises(ValueError):
                propose_inventory_advance(NOW,TARGET,previous,p,expected,local,nas,journal)

    def test_current_pair(self):
        r = receipt()
        a = assess(NOW, TARGET, [r], [r.copy()])
        self.assertEqual(a["decision"], "CURRENT_PAIR_VERIFIED")
        self.assertFalse(a["alert_required"])
        self.assertFalse(a["capture_authorized"])
        self.assertFalse(a["deletion_authorized"])

    def test_local_only(self):
        self.assertEqual(assess(NOW,TARGET,[receipt()],[])["decision"],
                         "REVIEW_PUBLICATION_ONLY")

    def test_nas_only(self):
        self.assertEqual(assess(NOW,TARGET,[],[receipt()])["decision"],
                         "REVIEW_LOCAL_MISSING")

    def test_attempt_no_retry(self):
        self.assertEqual(assess(NOW,TARGET,[],[],slot(NOW))["decision"],
                         "REVIEW_PREVIOUS_ATTEMPT")

    def test_missed_window(self):
        now = datetime.fromisoformat("2026-12-05T09:00:00+08:00")
        self.assertEqual(assess(now,TARGET,[],[])["decision"], "MISSED_WINDOW_REVIEW")

    def test_midnight_and_utc(self):
        now = datetime.fromisoformat("2026-12-04T17:30:00+00:00")
        self.assertEqual(slot(now).isoformat(), "2026-12-04T02:00:00+08:00")

    def test_preupgrade_not_daily(self):
        self.assertEqual(assess(NOW,TARGET,[receipt(kind="pre-upgrade")],[])["decision"],
                         "REVIEW_CAPTURE_ELIGIBILITY")

    def test_future_duplicate_wrong_target_and_mismatch(self):
        r = receipt()
        for local, nas in [([receipt("2026-12-06T02:10:00+08:00")],[]),
                           ([r,r],[]), ([dict(r,target="d"*64)],[]),
                           ([r],[dict(r,manifest="d"*64)])]:
            with self.subTest(local=local,nas=nas), self.assertRaises(ValueError):
                assess(NOW,TARGET,local,nas)

    def test_naive_and_bad_attempt_slot(self):
        with self.assertRaises(ValueError):
            assess(NOW.replace(tzinfo=None),TARGET,[],[])
        with self.assertRaises(ValueError):
            assess(NOW,TARGET,[],[],NOW)

    def test_different_current_runs_not_success(self):
        self.assertEqual(assess(NOW,TARGET,[receipt()],[receipt(run="d")])["decision"],
                         "REVIEW_PUBLICATION_ONLY")

    def test_matching_pair_among_multiple_same_day(self):
        r = receipt()
        self.assertEqual(assess(NOW,TARGET,[r,receipt(run="d")],[r])["decision"],
                         "CURRENT_PAIR_VERIFIED")


if __name__ == "__main__":
    unittest.main()
