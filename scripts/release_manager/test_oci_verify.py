"""Synthetic OCI archives; no real image or Docker daemon."""
import gzip
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from oci_verify import CONFIG, INDEX, MANIFEST, Rejected, digest, verify


def encoded(obj):
    return json.dumps(obj, sort_keys=True).encode()


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'image.tar.gz'
        self.entries = {}
        self.build()

    def blob(self, data, kind):
        d = digest(data)
        self.entries['blobs/sha256/'+d[7:]] = data
        return {'mediaType': kind, 'digest': d, 'size': len(data)}

    def build(self, wrong_size=False, duplicate_platform=False, bad_platform=False, bad_config=False, auxiliary=False):
        self.entries.clear()
        layer = self.blob(b'synthetic layer', 'application/vnd.oci.image.layer.v1.tar')
        cfg = self.blob(encoded({'architecture': 'arm64' if bad_config else 'amd64', 'os': 'linux',
                                 'rootfs': {'type': 'layers', 'diff_ids': [layer['digest']]}}), CONFIG)
        self.cfg = cfg['digest']
        desc = self.blob(encoded({'schemaVersion': 2, 'mediaType': MANIFEST, 'config': cfg,
                                  'layers': [{**layer, 'size': layer['size']+int(wrong_size)}]}), MANIFEST)
        self.manifest = desc['digest']
        desc['platform'] = {'os': 'linux', 'architecture': 'arm64' if bad_platform else 'amd64'}
        children = [desc, desc] if duplicate_platform else [desc]
        if auxiliary:
            att = self.blob(b'synthetic attestation', 'application/vnd.in-toto+json')
            ac = self.blob(encoded({}), CONFIG)
            am = self.blob(encoded({'schemaVersion': 2, 'config': ac, 'layers': [att]}), MANIFEST)
            children.append({**am, 'platform': {'os': 'unknown', 'architecture': 'unknown'}})
        idx = self.blob(encoded({'schemaVersion': 2, 'manifests': children}), INDEX)
        self.index = idx['digest']
        self.entries['index.json'] = encoded({'schemaVersion': 2, 'manifests': [idx]})
        self.entries['oci-layout'] = encoded({'imageLayoutVersion': '1.0.0'})
        self.entries['manifest.json'] = encoded([{'Config': 'blobs/sha256/'+self.cfg[7:],
                                                 'Layers': ['blobs/sha256/'+layer['digest'][7:]]}])

    def write(self, extra=None):
        with tarfile.open(self.path, 'w:gz') as tar:
            for name, data in self.entries.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            if extra is not None:
                tar.addfile(extra, io.BytesIO(b''))

    def check(self, **kwargs):
        raw = self.path.read_bytes()
        args = dict(path=self.path, archive_sha=digest(raw), archive_size=len(raw),
                    index=self.index, manifest=self.manifest, config=self.cfg)
        args.update(kwargs)
        return verify(**args)

    def reject(self, **kwargs):
        with self.assertRaises((Rejected, OSError, ValueError, EOFError, tarfile.TarError)):
            self.check(**kwargs)

    def test_valid_always_hold(self):
        self.write()
        result = self.check()
        self.assertEqual(result['oci_descriptor_chain'], 'PASS')
        self.assertEqual(result['runtime_layers'], 1)
        self.assertFalse(result['deployment_authorized'])

    def test_auxiliary(self):
        self.build(auxiliary=True)
        self.write()
        self.assertEqual(self.check()['runtime_layers'], 1)

    def test_wrong_archive_hash(self):
        self.write()
        self.reject(archive_sha='sha256:'+'a'*64)

    def test_wrong_expected_identity(self):
        self.write()
        for name in ('index', 'manifest', 'config'):
            with self.subTest(name=name):
                self.reject(**{name: 'sha256:'+'a'*64})

    def test_blob_tamper(self):
        self.entries['blobs/sha256/'+self.cfg[7:]] += b' '
        self.write()
        self.reject()

    def test_missing_blob(self):
        del self.entries['blobs/sha256/'+self.cfg[7:]]
        self.write()
        self.reject()

    def test_size_mismatch(self):
        self.build(wrong_size=True)
        self.write()
        self.reject()

    def test_duplicate_platform(self):
        self.build(duplicate_platform=True)
        self.write()
        self.reject()

    def test_wrong_platform(self):
        self.build(bad_platform=True)
        self.write()
        self.reject()

    def test_wrong_config(self):
        self.build(bad_config=True)
        self.write()
        self.reject()

    def test_legacy_mapping(self):
        self.entries['manifest.json'] = encoded([{'Config': 'bad', 'Layers': []}])
        self.write()
        self.reject()

    def test_duplicate_json(self):
        self.entries['oci-layout'] = b'{"imageLayoutVersion":"1.0.0","imageLayoutVersion":"1.0.0"}'
        self.write()
        self.reject()

    def test_extra_blob(self):
        self.blob(b'extra', CONFIG)
        self.write()
        self.reject()

    def test_duplicate_member(self):
        self.write(tarfile.TarInfo('index.json'))
        self.reject()

    def test_path_traversal(self):
        self.write(tarfile.TarInfo('../outside'))
        self.reject()

    def test_symlink_member(self):
        info = tarfile.TarInfo('repositories')
        info.type = tarfile.SYMTYPE
        info.linkname = '/etc/passwd'
        self.write(info)
        self.reject()

    def test_truncated_gzip(self):
        self.write()
        self.path.write_bytes(self.path.read_bytes()[:-5])
        self.reject()

    def test_trailing_data(self):
        self.write()
        self.path.write_bytes(self.path.read_bytes()+gzip.compress(b'not tar padding'))
        self.reject()


if __name__ == '__main__':
    unittest.main()
