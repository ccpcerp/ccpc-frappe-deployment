"""Filesystem-only receipt tests; no production operations."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from websocket_authorization import WebsocketAuthorization, RECEIPT, USED, SCOPE

class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_id = "a"*32
        self.root = Path(self.tmp.name)/self.run_id
        self.root.mkdir(mode=0o700)
        self.record = "b"*64
        self.cid = "c"*64
        self.now = datetime(2026,12,4,7,0,tzinfo=timezone.utc)
        self.r = dict(schema=1,scope=SCOPE,run_id=self.run_id,record_id=self.record,
                      container_id=self.cid,approved_at=(self.now-timedelta(minutes=1)).isoformat(),
                      expires_at=(self.now+timedelta(minutes=30)).isoformat(),
                      owner_approval_ref="synthetic test only")

    def issue(self, data=None):
        if data is None:
            data = json.dumps(self.r).encode()
        p = self.root/RECEIPT
        p.write_bytes(data)
        p.chmod(0o600)
        return WebsocketAuthorization(self.root,self.run_id,self.record,self.cid,
                    hashlib.sha256(data).hexdigest(),clock=lambda:self.now)

    def test_single_durable_attempt(self):
        a=self.issue()
        a.require(self.record,self.cid)
        a.consume(self.record,self.cid)
        self.assertTrue((self.root/USED).exists())
        b=WebsocketAuthorization(self.root,self.run_id,self.record,self.cid,a.receipt_sha256,clock=lambda:self.now)
        for method in (b.require,b.consume):
            with self.assertRaises(RuntimeError):
                method(self.record,self.cid)

    def test_wrong_target(self):
        a=self.issue()
        for record,cid in (("d"*64,self.cid),(self.record,"d"*64)):
            with self.assertRaises(RuntimeError):
                a.consume(record,cid)
        self.assertFalse((self.root/USED).exists())

    def test_expired_or_future(self):
        for start,end in ((-60,-1),(1,2),(-1,121)):
            self.r.update(approved_at=(self.now+timedelta(minutes=start)).isoformat(),
                          expires_at=(self.now+timedelta(minutes=end)).isoformat())
            with self.assertRaises(RuntimeError):
                self.issue().consume(self.record,self.cid)

    def test_tamper(self):
        a=self.issue()
        with (self.root/RECEIPT).open("ab") as f:
            f.write(b" ")
        with self.assertRaises(RuntimeError):
            a.require(self.record,self.cid)

    def test_wrong_scope(self):
        self.r["scope"]="DISPOSABLE"
        with self.assertRaises(RuntimeError):
            self.issue().require(self.record,self.cid)

    def test_duplicate_fields(self):
        data=json.dumps(self.r).encode()
        a=self.issue(data[:-1]+b',"schema":1}')
        with self.assertRaises(RuntimeError):
            a.require(self.record,self.cid)

    def test_permissions_and_symlink(self):
        a=self.issue()
        p=self.root/RECEIPT
        p.chmod(0o644)
        with self.assertRaises(RuntimeError):
            a.require(self.record,self.cid)
        q=self.root/"other"
        p.rename(q)
        p.symlink_to(q)
        with self.assertRaises(OSError):
            a.require(self.record,self.cid)

    def test_existing_empty_marker_blocks(self):
        a=self.issue()
        (self.root/USED).touch()
        with self.assertRaises(RuntimeError):
            a.consume(self.record,self.cid)

if __name__=="__main__":
    unittest.main()
