#!/usr/bin/env python3
"""Combined offline release checks; no deployment, Docker or host actions."""
import argparse
import gzip
import hashlib
import json
import os
import stat
import tarfile

MAX_LAYER_OUTPUT = 32 * 1024**3
CHUNK = 1024 * 1024


class Rejected(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise Rejected(message)


def diff_ids(fileobj, expected, outer_limit, output_limit=MAX_LAYER_OUTPUT):
    """Re-read runtime blobs from the same trusted open gzip TAR; never extract."""
    from oci_verify import Bounded
    seen = set()
    output = 0
    fileobj.seek(0)
    with gzip.GzipFile(fileobj=fileobj, mode='rb') as gz:
        stream = Bounded(gz)
        with tarfile.open(fileobj=stream, mode='r|', bufsize=512) as tar:
            for member in tar:
                name = member.name
                if name not in expected:
                    continue
                need(name not in seen and member.isfile() and not member.issparse(), 'invalid runtime member')
                seen.add(name)
                media, wanted = expected[name]
                h = hashlib.sha256()
                with tar.extractfile(member) as src:
                    if media == 'application/vnd.oci.image.layer.v1.tar+gzip':
                        reader = gzip.GzipFile(fileobj=src, mode='rb')
                    else:
                        need(media == 'application/vnd.oci.image.layer.v1.tar', 'unsupported runtime compression')
                        reader = src
                    try:
                        while chunk := reader.read(CHUNK):
                            output += len(chunk)
                            need(output <= output_limit, 'uncompressed layer budget exceeded')
                            h.update(chunk)
                    finally:
                        if reader is not src:
                            reader.close()
                need('sha256:' + h.hexdigest() == wanted, 'runtime diff-ID mismatch')
                need(stream.count <= outer_limit, 'expanded archive budget exceeded')
        while chunk := stream.read(CHUNK):
            need(not any(chunk), 'nonzero trailing archive data')
        need(stream.count <= outer_limit, 'expanded archive budget exceeded')
    need(seen == set(expected), 'missing runtime layer')
    return len(seen)


def image_check(path, image):
    import oci_verify as oci
    n = image['archive_bytes']
    need(type(n) is int and 0 < n <= oci.MAX_ARCHIVE, 'archive size limit')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_size == n, 'archive identity or size')
        h = hashlib.sha256()
        count = 0
        while chunk := f.read(CHUNK):
            count += len(chunk)
            need(count <= n, 'archive grew')
            h.update(chunk)
        need(count == n and h.hexdigest() == image['archive_sha256'], 'archive checksum mismatch')
        f.seek(0)
        entries = oci.scan(f)
        report = oci.verify_graph(entries, image['index_digest'], image['manifest_digest'], image['config_digest'])
        manifest = oci.decode(entries['blobs/sha256/' + image['manifest_digest'][7:]][1])
        config = oci.decode(entries['blobs/sha256/' + image['config_digest'][7:]][1])
        expected = {}
        for layer, diff in zip(manifest['layers'], config['rootfs']['diff_ids'], strict=True):
            key = 'blobs/sha256/' + layer['digest'][7:]
            pair = (layer['mediaType'], diff)
            need(key not in expected or expected[key] == pair, 'conflicting repeated layer')
            expected[key] = pair
        verified = diff_ids(f, expected, oci.MAX_EXPANDED)
        after = os.fstat(f.fileno())
        need((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
             (after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'archive changed')
    return {**report, 'diff_ids_recomputed': True, 'unique_runtime_blobs_verified': verified}


def check(manifest, archive, evidence_dir, manifest_hash, predecessor_hash):
    import release_plan as rp
    m = rp.validate(rp.read_regular(manifest, limit=rp.MAX_JSON), manifest_hash, predecessor_hash)
    rp.verify_evidence(m, evidence_dir)
    report = image_check(archive, m['image'])
    return {'release_id': m['release_id'], 'change_class': m['change']['class'],
            'evidence_bytes_verified': len(rp.CHECKS), 'image': report,
            'offline_integrity': 'PASS', 'evidence_truth_and_provenance': 'NOT_VERIFIED',
            'scope_content': 'NOT_VERIFIED', 'runtime_readiness': 'NOT_VERIFIED',
            'deployment_readiness': 'HOLD', 'deployment_authorized': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ('manifest', 'archive', 'evidence-dir', 'expected-manifest-sha256', 'expected-predecessor-sha256'):
        p.add_argument('--' + arg, required=True)
    a = p.parse_args()
    try:
        print(json.dumps(check(a.manifest, a.archive, a.evidence_dir,
                               a.expected_manifest_sha256, a.expected_predecessor_sha256), indent=2))
        return 0
    except (ValueError, OSError, EOFError, tarfile.TarError, TypeError, KeyError, RecursionError) as exc:
        print('HOLD: ' + (str(exc) if isinstance(exc, Rejected) else 'invalid or unsupported inputs'))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
