import gzip
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backup_set import verify
from capture_local import dump_command, native_dump, produce

TARGET = 'a' * 64
SQL = b'CREATE TABLE synthetic (id INT);\n'


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / 'backups'
        self.root.mkdir(mode=0o700)
        self.site = base / 'ccpcerp.local'
        for kind in ('public', 'private'):
            p = self.site / kind / 'files'
            p.mkdir(parents=True)
            (p / 'example.txt').write_text(kind)
        (base / 'common_site_config.json').write_text('{}')
        (self.site / 'site_config.json').write_text('{"encryption_key":"synthetic"}')
        self.checks = 0

    def quiet(self):
        self.checks += 1

    def dump(self, raw):
        raw.write_bytes(SQL)

    def run_capture(self, check=None, dump=None):
        return produce(self.root, self.site, TARGET, 'daily', {'target': TARGET},
                       check or self.quiet, dump or self.dump, verify)

    def assert_partial_only(self):
        entries = list(self.root.iterdir())
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0].name.startswith('.partial-'))

    def test_complete(self):
        final, receipt = self.run_capture()
        self.assertEqual(receipt, verify(final, TARGET))
        self.assertEqual(final.name, receipt['run_id'])
        self.assertEqual(gzip.decompress((final / 'database.sql.gz').read_bytes()), SQL)
        for kind in ('public', 'private'):
            with tarfile.open(final / (kind + '-files.tar')) as tf:
                self.assertEqual(tf.extractfile('files/example.txt').read(), kind.encode())
        cfg = json.loads((final / 'site-config.json').read_text())
        self.assertEqual(cfg['site']['encryption_key'], 'synthetic')
        self.assertEqual(self.checks, 6)

    def test_repeated_runs_preserved(self):
        first, _ = self.run_capture()
        second, _ = self.run_capture()
        self.assertNotEqual(first, second)
        verify(first, TARGET)
        verify(second, TARGET)

    def test_failed_dump(self):
        def fail(raw):
            raw.write_bytes(b'partial')
            raise RuntimeError('dump failure')
        with self.assertRaises(RuntimeError):
            self.run_capture(dump=fail)
        self.assert_partial_only()

    def test_lost_hold(self):
        def check():
            self.quiet()
            if self.checks == 6:
                raise RuntimeError('lost hold')
        with self.assertRaises(RuntimeError):
            self.run_capture(check=check)
        self.assert_partial_only()

    def test_symlink(self):
        (self.site / 'public/files/link').symlink_to('/etc/passwd')
        with self.assertRaises(ValueError):
            self.run_capture()
        self.assert_partial_only()

    def test_missing_key(self):
        (self.site / 'site_config.json').write_text('{}')
        with self.assertRaises(ValueError):
            self.run_capture()
        self.assert_partial_only()

    def test_insecure_root(self):
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.run_capture()
        self.assertFalse(list(self.root.iterdir()))

    def test_dump_command(self):
        argv = dump_command('b'*64, 'synthetic_db')
        self.assertIn('--lock-all-tables', argv[7])
        self.assertNotIn('--single-transaction', argv[7])
        self.assertEqual(argv[-1], 'synthetic_db')
        with self.assertRaises(ValueError):
            dump_command('b'*64, 'bad;name')
        with self.assertRaises(ValueError):
            dump_command('wrong', 'synthetic_db')

    def test_native_dump_failure(self):
        with patch('capture_local.subprocess.run') as run:
            run.return_value.returncode = 1
            with self.assertRaises(ValueError):
                native_dump('b'*64, 'synthetic_db', self.root/'raw', self.root/'log')
            self.assertEqual(run.call_count, 1)


if __name__ == '__main__':
    unittest.main()
