import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from backup_set import FILES, verify, verify_pair, retention_plan

TARGET = 'a' * 64


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.local = Path(self.tmp.name) / 'local'
        self.nas = Path(self.tmp.name) / 'nas'
        self.local.mkdir()
        self.m = dict(schema=1, site='ccpcerp.local', target=TARGET, run_id='b'*32,
                      captured_at='2026-12-03T18:00:00+00:00', files={}, **{'class': 'daily'})
        for name in FILES:
            raw = name.encode()
            (self.local / name).write_bytes(raw)
            self.m['files'][name] = dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        self.seal()
        shutil.copytree(self.local, self.nas)

    def seal(self):
        raw = json.dumps(self.m).encode()
        (self.local / 'manifest.json').write_bytes(raw)
        (self.local / 'COMPLETE').write_text(hashlib.sha256(raw).hexdigest()+'\n')

    def test_shared_budget_counts_all_reads_and_latches_exhaustion(self):
        from backup_set import VerificationBudget
        cost=sum((self.local/n).stat().st_size for n in FILES)+2*sum(
             (self.local/n).stat().st_size for n in ('manifest.json','COMPLETE'))
        budget=VerificationBudget(2*cost,30)
        expected=verify(self.local,TARGET)
        self.assertEqual(verify(self.local,TARGET,budget=budget),expected)
        self.assertEqual(verify(self.nas,TARGET,budget=budget),expected)
        self.assertEqual(budget.reserved,2*cost)
        with self.assertRaisesRegex(ValueError,'byte budget'):
            verify(self.local,TARGET,budget=budget)
        with self.assertRaisesRegex(ValueError,'exhausted'):
            verify(self.local,TARGET,budget=budget)
        short=VerificationBudget(cost-1,30)
        with self.assertRaisesRegex(ValueError,'byte budget'):
            verify(self.local,TARGET,budget=short)
        self.assertLessEqual(short.reserved,cost-1)

    def test_cooperative_deadline_and_corruption(self):
        from backup_set import VerificationBudget
        from unittest.mock import patch
        with patch('backup_set.monotonic',return_value=10) as clock:
            budget=VerificationBudget(1024*1024,1)
            clock.return_value=11
            with self.assertRaisesRegex(ValueError,'exhausted'):
                verify(self.local,TARGET,budget=budget)
            self.assertEqual(budget.reserved,0)
            clock.return_value=10
            with self.assertRaisesRegex(ValueError,'exhausted'):
                verify(self.local,TARGET,budget=budget)
        (self.local/'database.sql.gz').write_bytes(b'x'*len('database.sql.gz'))
        with self.assertRaisesRegex(ValueError,'artifact mismatch'):
            verify(self.local,TARGET,budget=VerificationBudget(1024*1024,30))

    def test_pair(self):
        self.assertEqual(verify_pair(self.local, self.nas, TARGET)['run_id'], 'b'*32)

    def test_same_path(self):
        with self.assertRaises(ValueError):
            verify_pair(self.local, self.local, TARGET)

    def test_wrong_target(self):
        with self.assertRaises(ValueError):
            verify(self.local, 'c'*64)

    def test_tamper(self):
        (self.nas / 'database.sql.gz').write_bytes(b'altered')
        with self.assertRaises(ValueError):
            verify_pair(self.local, self.nas, TARGET)

    def test_different_valid_manifest(self):
        self.m['run_id'] = 'd'*32
        self.seal()
        with self.assertRaises(ValueError):
            verify_pair(self.local, self.nas, TARGET)

    def test_partial(self):
        (self.local / 'COMPLETE').unlink()
        with self.assertRaises(ValueError):
            verify(self.local, TARGET)

    def test_extra_file(self):
        (self.local / 'extra').touch()
        with self.assertRaises(ValueError):
            verify(self.local, TARGET)

    def test_symlink(self):
        p = self.local / 'site-config.json'
        p.unlink()
        p.symlink_to(self.nas / p.name)
        with self.assertRaises(OSError):
            verify(self.local, TARGET)

    def test_naive_date(self):
        self.m['captured_at'] = '2026-12-04T02:00:00'
        self.seal()
        with self.assertRaises(ValueError):
            verify(self.local, TARGET)

    def test_retention_distinct_manila_days(self):
        def r(i, when, kind='daily'):
            return dict(run_id=str(i), captured_at=when, **{'class': kind})
        rows = [r(1,'2026-12-02T18:00:00+00:00'), r(2,'2026-12-03T18:00:00+00:00'),
                r(3,'2026-12-04T05:00:00+08:00'), r(4,'2026-11-01T00:00:00+08:00','pre-upgrade')]
        plan = retention_plan(rows, 1)
        self.assertEqual(plan['keep_periods'], ['2026-12-04'])
        self.assertEqual(plan['older_run_ids_for_review'], ['1'])
        self.assertFalse(plan['deletion_authorized'])
        self.assertEqual(retention_plan(rows, 1, monthly=True)['older_run_ids_for_review'], [])
        with self.assertRaises(ValueError):
            retention_plan(rows + rows, 1)


if __name__ == '__main__':
    unittest.main()
