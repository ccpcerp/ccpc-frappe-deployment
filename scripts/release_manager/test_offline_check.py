"""Combined tests using actual verifier modules and synthetic image/evidence bytes."""
import gzip
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import oci_verify as oci
import release_plan as rp
from offline_check import check, diff_ids, Rejected
from release_state import Review, STEPS


def encode(obj):
    return json.dumps(obj, sort_keys=True).encode()


class Combined(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)
        self.archive = self.p/'image.tar.gz'

    def build(self, compressed=True, wrong_diff=False, bad_gzip=False, repeat=False):
        entries = {}
        def blob(raw, media):
            d = oci.digest(raw)
            entries['blobs/sha256/'+d[7:]] = raw
            return {'mediaType': media, 'digest': d, 'size': len(raw)}
        inner = io.BytesIO()
        with tarfile.open(fileobj=inner, mode='w') as t:
            member = tarfile.TarInfo('fixture.txt')
            member.size = 7
            t.addfile(member, io.BytesIO(b'fixture'))
        raw = inner.getvalue()
        payload = gzip.compress(raw) if compressed else raw
        if bad_gzip:
            payload = payload[:-4]
        layer = blob(payload, 'application/vnd.oci.image.layer.v1.tar'+('+gzip' if compressed else ''))
        diff = 'sha256:'+'1'*64 if wrong_diff else oci.digest(raw)
        layers = [layer, layer] if repeat else [layer]
        diffs = [diff, diff] if repeat else [diff]
        cfg = blob(encode({'os':'linux','architecture':'amd64','rootfs':{'type':'layers','diff_ids':diffs}}), oci.CONFIG)
        manifest = blob(encode({'schemaVersion':2,'config':cfg,'layers':layers}), oci.MANIFEST)
        idx = blob(encode({'schemaVersion':2,'manifests':[{**manifest,'platform':{'os':'linux','architecture':'amd64'}}]}), oci.INDEX)
        entries['index.json'] = encode({'schemaVersion':2,'manifests':[idx]})
        entries['oci-layout'] = encode({'imageLayoutVersion':'1.0.0'})
        entries['manifest.json'] = encode([{'Config':'blobs/sha256/'+cfg['digest'][7:], 'Layers':['blobs/sha256/'+x['digest'][7:] for x in layers]}])
        with tarfile.open(self.archive, 'w:gz') as tar:
            for name, data in entries.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        self.layer = 'blobs/sha256/'+layer['digest'][7:]
        self.diff = diff
        self.media = layer['mediaType']
        self.m = {'schema':2,'release_id':'fixture-3','predecessor_sha256':'a'*64,'site':'ccpcerp.local',
                  'sources':{**{k:'b'*40 for k in ('frappe','erpnext','ccpcerp','deployment','ccpcerp_tree')},'overlay_sha256':'c'*64},
                  'image':{'platform':'linux/amd64','index_digest':idx['digest'],'manifest_digest':manifest['digest'],'config_digest':cfg['digest'],
                           'base_digest':'sha256:'+'d'*64,'archive_bytes':self.archive.stat().st_size,'archive_sha256':rp.sha(self.archive.read_bytes())},
                  'change':{'class':'schema-update','migration_required':True,'compatibility_proven':False,'department_patch_integrated':True,'scope_sha256':'e'*64},'evidence':{}}
        for category in rp.CHECKS:
            data = ('synthetic '+category).encode()
            (self.p/(category+'.artifact')).write_bytes(data)
            receipt = encode({'check':category,'status':'PASS','subject_sha256':rp.subject(self.m),'artifact_sha256':rp.sha(data),'artifact_bytes':len(data)})
            (self.p/(category+'.json')).write_bytes(receipt)
            self.m['evidence'][category] = rp.sha(receipt)

    def run_check(self):
        raw = encode(self.m)
        path = self.p/'manifest'
        path.write_bytes(raw)
        return check(path,self.archive,self.p,rp.sha(raw),'a'*64)

    def test_gzip_layer(self):
        self.build()
        result = self.run_check()
        self.assertTrue(result['image']['diff_ids_recomputed'])
        self.assertEqual(result['evidence_bytes_verified'],8)
        self.assertEqual(result['deployment_readiness'],'HOLD')
        self.assertFalse(result['deployment_authorized'])

    def test_raw_layer(self):
        self.build(compressed=False)
        self.assertTrue(self.run_check()['image']['diff_ids_recomputed'])

    def test_repeated_layer(self):
        self.build(repeat=True)
        result = self.run_check()['image']
        self.assertEqual(result['runtime_layers'],2)
        self.assertEqual(result['unique_runtime_blobs_verified'],1)

    def test_wrong_diff(self):
        self.build(wrong_diff=True)
        with self.assertRaisesRegex(Rejected,'diff-ID'):
            self.run_check()

    def test_bad_gzip(self):
        self.build(bad_gzip=True)
        with self.assertRaises((EOFError,OSError)):
            self.run_check()

    def test_layer_budget(self):
        self.build()
        with self.archive.open('rb') as f, self.assertRaisesRegex(Rejected,'budget'):
            diff_ids(f,{self.layer:(self.media,self.diff)},oci.MAX_EXPANDED,output_limit=4)

    def test_evidence_tamper(self):
        self.build()
        (self.p/'ledger.artifact').write_bytes(b'corrupt')
        with self.assertRaises(rp.Rejected):
            self.run_check()

    def test_archive_tamper(self):
        self.build()
        self.archive.write_bytes(self.archive.read_bytes()+b'x')
        with self.assertRaises(Rejected):
            self.run_check()


class State(unittest.TestCase):
    def setUp(self):
        self.keys = ('a'*64,'b'*64,'c'*64)
        self.review = Review(*self.keys)

    def advance(self,n):
        for i,stage in enumerate(STEPS[:n]):
            self.review = self.review.record(stage,format(i+1,'064x'),*self.keys)
        return self.review

    def test_all_stages_never_authorizes(self):
        r = self.advance(len(STEPS))
        self.assertEqual(r.status()['last_recorded_stage'],'LIVE_VERIFIED')
        self.assertFalse(r.status()['deployment_authorized'])
        self.assertFalse(r.status()['automatic_rollback'])

    def test_no_skip(self):
        with self.assertRaises(ValueError):
            self.review.record('MUTATION_ATTEMPTED','d'*64,*self.keys)

    def test_identity_binding(self):
        for i in range(3):
            keys = list(self.keys)
            keys[i] = 'f'*64
            with self.assertRaises(ValueError):
                self.review.record('STAGED','d'*64,*keys)

    def test_duplicate_receipt(self):
        r = self.advance(1)
        with self.assertRaises(ValueError):
            r.record('PREFLIGHT_PASS',r.receipts[0],*self.keys)

    def test_failure_stops(self):
        r = self.advance(5).fail()
        with self.assertRaises(ValueError):
            r.record('MUTATION_ATTEMPTED','d'*64,*self.keys)

    def test_mutation_and_admission_policies(self):
        for n,want in [(0,'PRESERVE_CURRENT_TARGET_AND_INSPECT'),(4,'REVIEW_UNCHANGED_TARGET_BEFORE_REOPEN'),
                       (6,'HOLD_AND_RECONCILE_MUTATION'),(10,'HOLD_AND_RECONCILE_WRITES')]:
            self.review = Review(*self.keys)
            r = self.advance(n).fail()
            self.assertEqual(r.status()['incident_policy'],want)

    def test_invalid_history(self):
        with self.assertRaises(ValueError):
            Review(*self.keys,stages=('ADMISSION_ATTEMPTED',),receipts=('d'*64,))


if __name__ == '__main__':
    unittest.main()
