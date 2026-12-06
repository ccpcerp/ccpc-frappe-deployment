import unittest
from unittest.mock import patch
from boot_identity import digest
from barrier_release import verify_db_release

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.scope=dict(schema=1,container="a"*64,profile="b"*64,
                        boot_id="00000000-0000-0000-0000-000000000001",
                        pid=101,started_at="2026-12-06T00:00:00Z",connection_id=9)
        self.pin=digest(self.scope)
        for target,value in (("socket_identity",(1,2,0,0)),("db_epoch",(101,"epoch")),
                             ("query",b"root@localhost\t10\t1\t0\t1\t1\n")):
            p=patch("barrier_release."+target,return_value=value)
            setattr(self,target,p.start())
            self.addCleanup(p.stop)
    def verify(self,quiet=False):
        return verify_db_release(self.scope,self.pin,quiet=quiet)
    def test_exact_release_and_no_authority(self):
        result=self.verify(True)
        self.assertTrue(result["specific_session_absent"])
        self.assertTrue(result["strict_quiet_observed"])
        self.assertFalse(result["all_barriers_clear"])
        self.assertFalse(result["writers_independently_excluded"])
        self.assertFalse(result["authorized"])
        self.assertEqual(self.query.call_count,2)
        self.assertEqual(self.db_epoch.call_count,3)
    def test_live_session_denied(self):
        self.query.return_value=b"root@localhost\t10\t1\t1\t1\t2\n"
        with self.assertRaisesRegex(RuntimeError,"still present"): self.verify()
    def test_other_session_is_not_quiet(self):
        self.query.return_value=b"root@localhost\t10\t1\t0\t1\t2\n"
        self.assertFalse(self.verify()["strict_quiet_observed"])
        with self.assertRaisesRegex(RuntimeError,"Other database sessions"): self.verify(True)
    def test_visibility_and_output_rejected(self):
        for raw in (b"root@localhost\t10\t0\t0\t1\t1\n",
                    b"root@localhost\t9\t1\t0\t1\t1\n",
                    b"root@localhost\t10\t1\t0\t0\t0\n",
                    b"other@localhost\t10\t1\t0\t1\t1\n",
                    b"root@localhost\t10\t1\t0\t1\t1\nextra\n"):
            self.query.return_value=raw
            with self.assertRaises(RuntimeError): self.verify()
    def test_epoch_endpoint_and_scope_drift(self):
        self.scope["connection_id"]=10
        with self.assertRaises(RuntimeError): self.verify()
        self.query.assert_not_called()
        self.scope["connection_id"]=9
        self.db_epoch.side_effect=[(101,"epoch"),(102,"epoch")]
        with self.assertRaises(RuntimeError): self.verify()
        self.db_epoch.side_effect=None
        self.socket_identity.side_effect=[(1,2,0,0),(1,3,0,0)]
        with self.assertRaises(RuntimeError): self.verify()
    def test_second_observation_catches_session(self):
        self.query.side_effect=[b"root@localhost\t10\t1\t0\t1\t1\n",
                                b"root@localhost\t11\t1\t1\t1\t2\n"]
        with self.assertRaisesRegex(RuntimeError,"still present"): self.verify()

if __name__=="__main__": unittest.main()
