import unittest
from datetime import datetime
from daily_policy import assess, slot, propose_inventory_advance, propose_inventory_checkpoint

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

    def test_checkpoint_preserves_failed_journal_and_chains_head(self):
        from boot_identity import digest
        from boot_history import DAILY_OK,DAILY_BAD
        old=receipt("2026-12-03T02:10:00+08:00",run="d")
        new=receipt()
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        failure=DAILY_BAD+("CAPTURE_FAILED_PUBLIC_RESUMED",)
        scope={"schema":2,"configuration":"a"*64,"expected":[old],"historical":[]}
        baseline={"schema":1,"sequence":0,"previous":None,"target":TARGET,
                  "scope":scope,"history":[["2026-12-03",list(complete)],
                                          ["2026-12-04",list(failure)]]}
        pin=digest(baseline)
        history=baseline["history"]+[["2026-12-05",list(complete)]]
        result=propose_inventory_checkpoint(NOW,TARGET,baseline,pin,[old,new],
                                            [old,new],[new,old],history)
        candidate=result["candidate"]
        self.assertEqual(candidate["history"],history)
        self.assertEqual(candidate["sequence"],1)
        self.assertEqual(candidate["previous"],pin)
        self.assertEqual(result["candidate_head"],digest(candidate))
        self.assertEqual(candidate["scope"]["expected"],[old,new])
        for key in ("custody_established","latest_head_verified","advance_authorized",
                    "capture_authorized","publication_authorized","deletion_authorized",
                    "replay_authorized"):
            self.assertFalse(result[key])
        candidate["history"][0][1].append("fixture")
        self.assertEqual(digest(baseline),pin)

    def test_checkpoint_denies_history_loss_rewrite_and_wrong_head(self):
        from boot_identity import digest
        from boot_history import DAILY_OK,DAILY_BAD
        old=receipt("2026-12-03T02:10:00+08:00",run="d")
        new=receipt()
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        failure=DAILY_BAD+("CAPTURE_FAILED_PUBLIC_RESUMED",)
        scope={"schema":2,"configuration":"a"*64,"expected":[old],"historical":[]}
        baseline={"schema":1,"sequence":0,"previous":None,"target":TARGET,
                  "scope":scope,"history":[["2026-12-03",list(complete)],
                                          ["2026-12-04",list(failure)]]}
        pin=digest(baseline)
        good=baseline["history"]+[["2026-12-05",list(complete)]]
        for head,journal in ((pin,[good[0],good[2]]),
                             (pin,[good[0],["2026-12-04",list(DAILY_OK+("LOCAL_REVERIFY_FAILED",))],good[2]]),
                             ("0"*64,good),(pin,good[:-1]),
                             (pin,[good[1],good[0],good[2]])):
            with self.subTest(head=head,journal=journal),self.assertRaises(ValueError):
                propose_inventory_checkpoint(NOW,TARGET,baseline,head,[old,new],
                                             [old,new],[old,new],journal)
        result=propose_inventory_checkpoint(NOW,TARGET,baseline,pin,[old,new],
                                            [old,new],[old,new],good)
        with self.assertRaises(ValueError):
            propose_inventory_checkpoint(NOW,TARGET,result["candidate"],result["candidate_head"],
                                         [old,new],[old,new],[old,new],good)

    def test_external_anchor_comparison_rejects_stale_local_and_changed_observation(self):
        from boot_identity import digest
        from boot_history import DAILY_OK
        from daily_policy import review_checkpoint_anchor
        scope={"schema":2,"configuration":"e"*64,"expected":[],"historical":[]}
        baseline={"schema":1,"sequence":0,"previous":None,"target":TARGET,
                  "scope":scope,"history":[]}
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        new=receipt()
        proposal=propose_inventory_checkpoint(NOW,TARGET,baseline,digest(baseline),
                     [new],[new],[new],[["2026-12-05",list(complete)]])
        current=proposal["candidate"]
        old_anchor={"schema":1,"target":TARGET,"configuration":"e"*64,
                    "sequence":0,"head":digest(baseline)}
        new_anchor=dict(old_anchor,sequence=1,head=proposal["candidate_head"])
        result=review_checkpoint_anchor(current,TARGET,"e"*64,new_anchor,new_anchor.copy())
        self.assertTrue(result["observations_match"])
        for key in ("custody_established","latest_head_verified","advance_authorized"):
            self.assertFalse(result[key])
        for local,before,after in (
            (baseline,new_anchor,new_anchor),
            (current,old_anchor,old_anchor),
            (current,old_anchor,new_anchor),
            (current,new_anchor,dict(new_anchor,head="0"*64)),
            (current,dict(new_anchor,sequence=True),dict(new_anchor,sequence=True)),
            (current,new_anchor,dict(new_anchor,configuration="f"*64)),
            (current,new_anchor,None),
        ):
            with self.subTest(before=before,after=after),self.assertRaises(ValueError):
                review_checkpoint_anchor(local,TARGET,"e"*64,before,after)

    def test_checkpoint_transition_classifies_both_interrupted_states(self):
        from boot_identity import digest
        from boot_history import DAILY_OK
        from daily_policy import review_checkpoint_transition
        scope={"schema":2,"configuration":"e"*64,"expected":[],"historical":[]}
        old={"schema":1,"sequence":0,"previous":None,"target":TARGET,
             "scope":scope,"history":[]}
        complete=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        r=receipt()
        proposal=propose_inventory_checkpoint(NOW,TARGET,old,digest(old),
                       [r],[r],[r],[["2026-12-05",list(complete)]])
        new=proposal["candidate"]
        p,q=digest(old),proposal["candidate_head"]
        a={"schema":1,"target":TARGET,"configuration":"e"*64,"sequence":0,"head":p}
        b=dict(a,sequence=1,head=q)
        def review(local,before,after,candidate=new,pin=q):
            return review_checkpoint_transition(TARGET,"e"*64,old,p,candidate,pin,
                                                local,before,after)
        for local,anchor,status in (
            (old,a,"PREDECESSOR_PAIR_OBSERVED"),
            (new,b,"CANDIDATE_PAIR_OBSERVED"),
            (new,a,"HOLD_LOCAL_AHEAD"),
            (old,b,"HOLD_EXTERNAL_AHEAD"),
        ):
            result=review(local,anchor,anchor.copy())
            self.assertEqual(result["status"],status)
            for key in ("custody_established","latest_head_verified","advance_authorized",
                        "adoption_authorized","retry_authorized","rollback_authorized"):
                self.assertFalse(result[key])
        for local,before,after in ((old,a,b),(new,b,None),(None,b,b),
                                   (dict(new,sequence=2),b,b),
                                   (new,dict(b,head="0"*64),dict(b,head="0"*64))):
            with self.subTest(local=local,before=before),self.assertRaises(ValueError):
                review(local,before,after)
        for invalid in (dict(new,sequence=2),dict(new,previous="0"*64)):
            with self.assertRaises(ValueError):
                review(old,a,a,invalid,digest(invalid))
        with self.assertRaises(ValueError):
            review(new,b,b,new,p)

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




class DisposableCheckpointLedgerTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from boot_identity import digest
        from boot_history import DAILY_OK
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"fixture.sqlite"
        self.configuration="e"*64
        self.old={"schema":1,"sequence":0,"previous":None,"target":TARGET,
                  "scope":{"schema":2,"configuration":self.configuration,
                           "expected":[],"historical":[]},"history":[]}
        self.p=digest(self.old)
        r=receipt()
        phases=DAILY_OK+("PUBLICATION_ELIGIBLE","NAS_ATTEMPTED","NAS_VERIFIED")
        self.proposal=propose_inventory_checkpoint(NOW,TARGET,self.old,self.p,
                        [r],[r],[r],[["2026-12-05",list(phases)]])
        self.new=self.proposal["candidate"]
        self.q=self.proposal["candidate_head"]
        self.db=self.connect()
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE checkpoint_anchor(sequence INTEGER PRIMARY KEY,"
                        "target TEXT NOT NULL,configuration TEXT NOT NULL,"
                        "head TEXT NOT NULL UNIQUE,previous TEXT)")
        self.db.execute("INSERT INTO checkpoint_anchor VALUES(?,?,?,?,?)",
                        (0,TARGET,self.configuration,self.p,None))

    def connect(self):
        import sqlite3
        db=sqlite3.connect(self.path,timeout=0,isolation_level=None)
        db.execute("PRAGMA synchronous=FULL")
        return db

    def append(self,db):
        from checkpoint_ledger import append_anchor
        return append_anchor(db,TARGET,self.configuration,self.old,self.p,self.new,self.q)

    def read(self,db):
        from checkpoint_ledger import read_anchor
        return read_anchor(db,TARGET,self.configuration)

    def test_real_ledger_commit_contention_and_stale_predecessor(self):
        import sqlite3
        other=self.connect()
        self.addCleanup(other.close)
        self.db.execute("BEGIN IMMEDIATE")
        with self.assertRaises(sqlite3.OperationalError):
            self.append(other)
        self.db.execute("ROLLBACK")
        self.assertEqual(self.read(other)["head"],self.p)
        self.assertEqual(self.append(other)["head"],self.q)
        self.assertEqual(self.read(self.db)["head"],self.q)
        with self.assertRaises(ValueError):
            self.append(self.db)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM checkpoint_anchor").fetchone(),(2,))

    def test_real_process_exit_before_commit_and_after_commit(self):
        import json
        import subprocess
        import sys
        # Pass only disposable synthetic data and a temporary database path.
        payload=json.dumps([str(self.path),TARGET,self.configuration,self.old,
                            self.p,self.new,self.q])
        source=("import json,os,sqlite3,sys\n"
                "from checkpoint_ledger import append_anchor\n"
                "path,*args=json.loads(sys.argv[1])\n"
                "db=sqlite3.connect(path,timeout=0,isolation_level=None)\n"
                "db.execute('PRAGMA synchronous=FULL')\n"
                "if sys.argv[2]=='before':\n"
                "    db.set_trace_callback(lambda sql: os._exit(73) if sql=='COMMIT' else None)\n"
                "append_anchor(db,*args)\n"
                "os._exit(74)\n")
        for stage,code,head in (("before",73,self.p),("after",74,self.q)):
            result=subprocess.run([sys.executable,"-B","-c",source,payload,stage],
                                  capture_output=True,timeout=15)
            self.assertEqual(result.returncode,code,result.stderr.decode())
            fresh=self.connect()
            try:
                self.assertEqual(self.read(fresh)["head"],head)
            finally:
                fresh.close()
        with self.assertRaises(ValueError):
            self.append(self.db)
        self.assertEqual(self.read(self.db)["head"],self.q)


if __name__ == "__main__":
    unittest.main()
