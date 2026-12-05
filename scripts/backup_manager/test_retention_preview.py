from datetime import datetime,timedelta
import unittest
from zoneinfo import ZoneInfo
from retention_preview import preview

TZ=ZoneInfo("Asia/Manila")
NOW=datetime(2026,12,5,3,tzinfo=TZ)
TARGET="a"*64
OLD="b"*64


def row(i,when,target=TARGET,kind="daily"):
    return {"run_id":f"{i:032x}","manifest":f"{i:064x}","target":target,
            "class":kind,"captured_at":when.isoformat()}


class PreviewTests(unittest.TestCase):
    def fixture(self):
        daily=[row(i+1,NOW-timedelta(days=i)) for i in range(40)]
        months=[row(100+i,NOW-timedelta(days=31*i),OLD if i else TARGET) for i in range(14)]
        return daily,months

    def test_counts_and_independence(self):
        d,m=self.fixture()
        r=preview(NOW,TARGET,[TARGET,OLD],d,d,m)
        self.assertEqual([len(r["stores"][s]["keep_periods"]) for s in ("local","nas","monthly")],[7,30,12])
        self.assertEqual(len(r["stores"]["local"]["older_for_review"]),33)
        self.assertEqual(len(r["stores"]["nas"]["older_for_review"]),0)
        self.assertEqual(len(r["stores"]["nas"]["held_older"]),10)
        self.assertEqual(len(r["stores"]["monthly"]["older_for_review"]),0)
        self.assertEqual(len(r["stores"]["monthly"]["held_older"]),2)
        self.assertFalse(r["deletion_authorized"])

    def test_missing_current_pair_holds_all(self):
        d,m=self.fixture()
        r=preview(NOW,TARGET,[TARGET,OLD],d,d[1:],m)
        self.assertIn("CURRENT_PAIR_MISSING",r["hold_reasons"])
        self.assertFalse(r["stores"]["local"]["older_for_review"])

    def test_missing_monthly_copy_recommends_no_action(self):
        d,m=self.fixture()
        r=preview(NOW,TARGET,[TARGET,OLD],d,d,m[1:])
        self.assertEqual(r["monthly_copy_review_run"],d[0]["run_id"])
        self.assertFalse(r["copy_authorized"])
        self.assertIn("CURRENT_MONTH_COPY_MISSING",r["hold_reasons"])

    def test_same_period_and_preupgrade_protected(self):
        d,m=self.fixture()
        extra=row(900,NOW-timedelta(minutes=30))
        upgrade=row(901,NOW-timedelta(days=100),kind="pre-upgrade")
        r=preview(NOW,TARGET,[TARGET,OLD],d+[extra,upgrade],d+[extra,upgrade],m,
                  protected=[d[-1]["run_id"]])
        self.assertIn(upgrade["run_id"],r["stores"]["local"]["pre_upgrade_protected"])
        self.assertNotIn(extra["run_id"],r["stores"]["local"]["older_for_review"])
        self.assertEqual(r["stores"]["local"]["held_older"][d[-1]["run_id"]],"PROTECTED")

    def test_unpaired_local_preserved(self):
        d,m=self.fixture()
        r=preview(NOW,TARGET,[TARGET,OLD],d,d[:-1],m)
        self.assertEqual(r["stores"]["local"]["held_older"][d[-1]["run_id"]],"NO_INDEPENDENT_COPY")

    def test_conflict_duplicate_future_unknown_rejected(self):
        d,m=self.fixture()
        bad=[(d,d+[d[0]],m),(d,[dict(d[0],manifest="f"*64)]+d[1:],m),
             (d+[row(999,NOW+timedelta(seconds=1))],d,m),(d,d,m+[row(999,NOW,"c"*64)])]
        for l,n,mo in bad:
            with self.subTest():
                with self.assertRaises(ValueError): preview(NOW,TARGET,[TARGET,OLD],l,n,mo)

    def test_cross_release_no_age_only_deletion(self):
        d,m=self.fixture()
        historic=row(999,NOW-timedelta(days=90),OLD)
        r=preview(NOW,TARGET,[TARGET,OLD],d+[historic],d,m)
        self.assertEqual(r["stores"]["local"]["held_older"][historic["run_id"]],"NO_INDEPENDENT_COPY")

    def test_local_under_review_preserves_both_nas_tiers(self):
        d,m=self.fixture()
        historic=row(999,NOW-timedelta(days=500),OLD)
        r=preview(NOW,TARGET,[TARGET,OLD],d+[historic],d+[historic],m+[historic])
        run=historic["run_id"]
        self.assertIn(run,r["stores"]["local"]["older_for_review"])
        for name in ("nas","monthly"):
            self.assertNotIn(run,r["stores"][name]["older_for_review"])
            self.assertEqual(r["stores"][name]["held_older"][run],"LOCAL_COPY_UNDER_REVIEW")

    def test_nas_review_possible_with_explicitly_protected_local(self):
        d,m=self.fixture()
        run=d[-1]["run_id"]
        r=preview(NOW,TARGET,[TARGET,OLD],d,d,m,protected=[run])
        # A protected run is held in all tiers, not just local.
        self.assertEqual(r["stores"]["nas"]["held_older"][run],"PROTECTED")
        self.assertNotIn(run,r["stores"]["local"]["older_for_review"])


if __name__=="__main__": unittest.main()
