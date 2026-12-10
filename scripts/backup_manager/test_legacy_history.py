import hashlib
import tempfile
import unittest
from pathlib import Path
from backup_set import verify,FILES
from boot_history import LEGACY
from hold_resume import Journal
from capture_local import encode
from recurring_capture import write_private
from legacy_history import verify_inventory
from boot_identity import digest

class LegacyTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        root=Path(t.name)
        runs=root/"runs"; sets=root/"sets"
        runs.mkdir(mode=0o700); sets.mkdir(mode=0o700)
        run="a"*32; sid="b"*32; target="c"*64; cid="d"*64
        self.run=runs/run; self.run.mkdir(mode=0o700)
        self.backup=sets/sid; self.backup.mkdir(mode=0o700)
        j=Journal(self.run/"journal")
        for phase in LEGACY:
            j.mark(phase)
        a=encode(dict(schema=1,scope="ONE-PRODUCTION-WEBSOCKET-KILL",run_id=run,
             record_id=target,container_id=cid,approved_at="2026-12-03T00:00:00+00:00",
             expires_at="2026-12-03T01:00:00+00:00",owner_approval_ref="fixture"))
        ah=hashlib.sha256(a).hexdigest()
        u=encode(dict(receipt_sha256=ah,run_id=run,container_id=cid,
                      attempted_at="2026-12-03T00:01:00+00:00"))
        write_private(self.run/"websocket-authorization.json",a)
        write_private(self.run/"websocket-authorization.consumed",u)
        write_private(self.run/"native-dump.log",b"fixture")
        m=dict(schema=1,site="ccpcerp.local",target=target,run_id=sid,
               captured_at="2026-12-03T00:02:00+00:00",files={},**{"class":"daily"})
        for name in FILES:
            raw=name.encode()
            write_private(self.backup/name,raw)
            m["files"][name]=dict(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        raw=encode(m); mh=hashlib.sha256(raw).hexdigest()
        write_private(self.backup/"manifest.json",raw)
        write_private(self.backup/"COMPLETE",(mh+"\n").encode())
        receipt=verify(self.backup,target)
        for n in ("local-receipt.json","nas-receipt.json"):
            write_private(self.run/n,encode(receipt))
        self.scope=dict(schema=1,runs_root=str(runs),sets_root=str(sets),target=target,
                        websocket=cid,runs={run:dict(set=sid,manifest=mh,authorization=ah,
                                              consumed=hashlib.sha256(u).hexdigest())})
        self.pin=digest(self.scope)
    def check(self):
        return verify_inventory(self.scope,self.pin)
    def test_complete_history(self):
        result=self.check()
        self.assertTrue(result["local_bytes_verified"])
        self.assertFalse(result["nas_live_verified"])
        self.assertFalse(result["replay_authorized"])
        self.assertNotIn("receipts",result)
        expanded=verify_inventory(self.scope,self.pin,include_receipts=True)
        self.assertEqual(expanded["receipts"],(verify(self.backup,self.scope["target"]),))
    def test_unknown_run_or_set(self):
        for root in (self.run.parent,self.backup.parent):
            p=root/"unknown"
            p.mkdir(mode=0o700)
            with self.assertRaises(RuntimeError):
                self.check()
            p.rmdir()
    def test_partial_journal(self):
        sorted((self.run/"journal").iterdir())[-1].unlink()
        with self.assertRaises(RuntimeError):
            self.check()
    def test_tampered_same_size_artifact(self):
        p=self.backup/"database.sql.gz"
        p.write_bytes(b"x"*p.stat().st_size)
        with self.assertRaises(ValueError):
            self.check()
    def test_receipt_and_scope(self):
        self.scope["target"]="e"*64
        with self.assertRaises(RuntimeError):
            self.check()
        self.scope["target"]="c"*64
        (self.run/"nas-receipt.json").write_text("{}")
        with self.assertRaises(RuntimeError):
            self.check()
