"""Synthetic offline tests, no real evidence or production data."""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from release_plan import CHECKS, CLASSES, Rejected, plan, sha, subject, validate


def encode(value):
    return json.dumps(value, sort_keys=True).encode()


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.p = Path(self.tmp.name)
        self.m = {'schema': 2, 'release_id': 'fixture-2', 'predecessor_sha256': 'a'*64,
                  'site': 'ccpcerp.local', 'sources': {**{k: 'b'*40 for k in
                  ('frappe', 'erpnext', 'ccpcerp', 'deployment', 'ccpcerp_tree')}, 'overlay_sha256': 'c'*64},
                  'image': {**{k: 'sha256:'+'d'*64 for k in ('index_digest', 'manifest_digest', 'config_digest', 'base_digest')},
                            'platform': 'linux/amd64', 'archive_sha256': sha(b'test'), 'archive_bytes': 4},
                  'change': {'class': 'schema-update', 'migration_required': True, 'compatibility_proven': False,
                             'department_patch_integrated': True, 'scope_sha256': 'e'*64}, 'evidence': {}}
        (self.p/'archive').write_bytes(b'test')
        self.receipts()

    def receipts(self):
        for check in CHECKS:
            data = ('synthetic '+check).encode()
            (self.p/(check+'.artifact')).write_bytes(data)
            r = {'check': check, 'status': 'PASS', 'subject_sha256': subject(self.m),
                 'artifact_sha256': sha(data), 'artifact_bytes': len(data)}
            self.write_receipt(check, r)

    def write_receipt(self, check, r):
        raw = encode(r)
        (self.p/(check+'.json')).write_bytes(raw)
        self.m['evidence'][check] = sha(raw)

    def run_plan(self, manifest_hash=None, predecessor='a'*64):
        raw = encode(self.m)
        (self.p/'manifest').write_bytes(raw)
        return plan(self.p/'manifest', self.p/'archive', self.p, manifest_hash or sha(raw), predecessor)

    def reject(self, *args, **kwargs):
        with self.assertRaises((Rejected, OSError)):
            self.run_plan(*args, **kwargs)

    def test_valid_classes_always_hold(self):
        for kind in CLASSES:
            self.m['change'].update({'class': kind, 'migration_required': kind != 'app-only', 'compatibility_proven': kind == 'app-only'})
            self.receipts()
            r = self.run_plan()
            self.assertEqual(r['offline_integrity'], 'PASS')
            self.assertEqual(r['evidence_bytes_verified'], 8)
            self.assertEqual(r['deployment_readiness'], 'HOLD')
            self.assertIs(r['deployment_authorized'], False)
            self.assertEqual(r['evidence_truth_and_provenance'], 'NOT_VERIFIED')

    def test_wrong_manifest_hash(self):
        self.reject('1'*64)

    def test_wrong_predecessor(self):
        self.reject(predecessor='1'*64)

    def test_invalid_fields(self):
        mutations = [('schema', True), ('schema', 1), ('site', 'dev.localhost'), ('release_id', 'stable'), ('release_id', '../x'), ('extra', 'x')]
        for key, value in mutations:
            with self.subTest(key=key, value=value):
                m = copy.deepcopy(self.m)
                m[key] = value
                raw = encode(m)
                with self.assertRaises(Rejected):
                    validate(raw, sha(raw), 'a'*64)

    def test_invalid_nested_claims(self):
        for group, key, value in [('sources','ccpcerp_tree','0'*40), ('image','base_digest','sha256:'+'0'*64),
                                  ('image','archive_bytes',True), ('image','platform','linux/arm64'),
                                  ('change','department_patch_integrated',False), ('change','migration_required',False),
                                  ('change','class','app-only'), ('change','class',[]), ('change','scope_sha256','0'*64)]:
            m = copy.deepcopy(self.m)
            m[group][key] = value
            raw = encode(m)
            with self.subTest(key=key, value=value), self.assertRaises(Rejected):
                validate(raw, sha(raw), 'a'*64)

    def test_bad_json(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'\xff', b'[', b''):
            with self.assertRaises(Rejected):
                validate(raw, sha(raw), 'a'*64)

    def test_archive_tamper(self):
        for raw in (b'oops', b'longer'):
            (self.p/'archive').write_bytes(raw)
            self.reject()

    def test_missing_category(self):
        del self.m['evidence']['ledger']
        self.reject()

    def test_missing_receipt(self):
        (self.p/'ledger.json').unlink()
        self.reject()

    def test_receipt_tamper(self):
        (self.p/'ledger.json').write_bytes(b'{}')
        self.reject()

    def test_failed_receipt(self):
        r = json.loads((self.p/'ledger.json').read_bytes())
        r['status'] = 'FAIL'
        self.write_receipt('ledger', r)
        self.reject()

    def test_cross_category_receipt(self):
        r = json.loads((self.p/'ledger.json').read_bytes())
        self.write_receipt('permissions', r)
        self.reject()

    def test_subject_replay(self):
        self.m['sources']['erpnext'] = 'f'*40
        self.reject()

    def test_scope_replay(self):
        self.m['change']['scope_sha256'] = 'f'*64
        self.reject()

    def test_artifact_tamper(self):
        p = self.p/'ledger.artifact'
        p.write_bytes(b'x'*p.stat().st_size)
        self.reject()

    def test_symlink(self):
        p = self.p/'ledger.artifact'
        p.rename(self.p/'actual')
        p.symlink_to(self.p/'actual')
        self.reject()

    def test_fifo(self):
        p = self.p/'ledger.artifact'
        p.unlink()
        os.mkfifo(p)
        self.reject()


if __name__ == '__main__':
    unittest.main()
