import unittest
from datetime import datetime
from daily_policy import assess, slot

TARGET = "a"*64
NOW = datetime.fromisoformat("2026-12-05T02:30:00+08:00")


def receipt(when="2026-12-05T02:10:00+08:00", run="b", kind="daily"):
    return {"target": TARGET, "manifest": "c"*64, "run_id": run*32,
            "class": kind, "captured_at": when}


class DailyPolicyTests(unittest.TestCase):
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
