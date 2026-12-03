#!/usr/bin/env python3
"""Schema 2 offline release planner. No deployment or host inspection."""
import argparse
import hashlib
import json
import os
import re
import stat
from pathlib import Path

MAX_JSON = 256 * 1024
MAX_EVIDENCE = 64 * 1024 * 1024
CHECKS = frozenset(('source', 'integration', 'image-smoke', 'restore-rehearsal',
                    'department-repair', 'permissions', 'ledger', 'compatibility'))
CLASSES = frozenset(('app-only', 'schema-update', 'parallel-high-risk'))


class Rejected(ValueError):
    pass


def need(ok, label):
    if not ok:
        raise Rejected(label)


def fields(value, names, label):
    need(type(value) is dict and set(value) == set(names.split()), label)


def hex_pin(value, length, label):
    need(type(value) is str and re.fullmatch('[0-9a-f]{%d}' % length, value)
         and value != '0' * length, label)


def digest(value, label):
    need(type(value) is str and value.startswith('sha256:'), label)
    hex_pin(value[7:], 64, label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pairs(items):
    out = {}
    for key, value in items:
        need(key not in out, 'duplicate JSON key')
        out[key] = value
    return out


def bad_constant(_):
    raise Rejected('nonfinite JSON')


def decode(raw):
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                          parse_constant=bad_constant)
    except (UnicodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, Rejected):
            raise
        raise Rejected('invalid JSON') from exc


def subject(m):
    """Bind evidence to all release claims except the evidence digest map."""
    body = {k: v for k, v in m.items() if k != 'evidence'}
    return sha(json.dumps(body, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=True, allow_nan=False).encode('ascii'))


def read_regular(path, *, limit=None, size=None):
    # Offline trusted parent workspace only; never use as a root staging guard.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode), 'not a regular file')
        if limit is not None:
            need(0 < before.st_size <= limit, 'input size')
            result = f.read(limit + 1)
            need(len(result) == before.st_size, 'input length changed')
        else:
            need(before.st_size == size, 'payload size mismatch')
            h = hashlib.sha256()
            count = 0
            while chunk := f.read(1024 * 1024):
                count += len(chunk)
                need(count <= size, 'payload grew')
                h.update(chunk)
            need(count == size, 'payload length changed')
            result = h.hexdigest()
        after = os.fstat(f.fileno())
        need((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
             (after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'input changed')
        return result


def validate(raw, expected_manifest, expected_predecessor):
    hex_pin(expected_manifest, 64, 'trusted manifest hash')
    hex_pin(expected_predecessor, 64, 'trusted predecessor hash')
    need(0 < len(raw) <= MAX_JSON and sha(raw) == expected_manifest, 'manifest hash or size')
    m = decode(raw)
    fields(m, 'schema release_id predecessor_sha256 site sources image change evidence', 'manifest fields')
    need(type(m['schema']) is int and m['schema'] == 2, 'schema version')
    rid = m['release_id']
    need(type(rid) is str and re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,63}', rid)
         and rid.lower() not in {'latest', 'stable', 'main', 'master', 'develop', 'development', 'version-16'}, 'release ID')
    need(m['predecessor_sha256'] == expected_predecessor, 'wrong predecessor')
    need(m['site'] == 'ccpcerp.local', 'wrong site')
    s = m['sources']
    fields(s, 'frappe erpnext ccpcerp deployment ccpcerp_tree overlay_sha256', 'source fields')
    for k in ('frappe', 'erpnext', 'ccpcerp', 'deployment', 'ccpcerp_tree'):
        hex_pin(s[k], 40, 'source pin')
    hex_pin(s['overlay_sha256'], 64, 'overlay hash')
    i = m['image']
    fields(i, 'platform index_digest manifest_digest config_digest base_digest archive_sha256 archive_bytes', 'image fields')
    need(i['platform'] == 'linux/amd64', 'platform')
    for k in ('index_digest', 'manifest_digest', 'config_digest', 'base_digest'):
        digest(i[k], 'image digest')
    hex_pin(i['archive_sha256'], 64, 'archive hash')
    need(type(i['archive_bytes']) is int and 0 < i['archive_bytes'] < 2**63, 'archive size')
    c = m['change']
    fields(c, 'class migration_required compatibility_proven department_patch_integrated scope_sha256', 'change fields')
    need(type(c['class']) is str and c['class'] in CLASSES, 'release class')
    for k in ('migration_required', 'compatibility_proven', 'department_patch_integrated'):
        need(type(c[k]) is bool, 'change flag')
    need(c['department_patch_integrated'], 'Department integration not declared')
    if c['class'] == 'app-only':
        need(not c['migration_required'] and c['compatibility_proven'], 'app-only compatibility')
    else:
        need(c['migration_required'], 'migration required')
    hex_pin(c['scope_sha256'], 64, 'scope digest')
    e = m['evidence']
    need(type(e) is dict and set(e) == CHECKS, 'evidence categories')
    for value in e.values():
        hex_pin(value, 64, 'receipt hash')
    return m


def verify_evidence(m, directory):
    directory = Path(directory)
    expected = subject(m)
    for check in sorted(CHECKS):
        raw = read_regular(directory / (check + '.json'), limit=MAX_JSON)
        need(sha(raw) == m['evidence'][check], 'receipt hash mismatch: ' + check)
        r = decode(raw)
        fields(r, 'check status subject_sha256 artifact_sha256 artifact_bytes', 'receipt fields: ' + check)
        need(r['check'] == check and r['status'] == 'PASS', 'receipt status/category: ' + check)
        need(r['subject_sha256'] == expected, 'receipt subject mismatch: ' + check)
        hex_pin(r['artifact_sha256'], 64, 'artifact hash')
        need(type(r['artifact_bytes']) is int and 0 < r['artifact_bytes'] <= MAX_EVIDENCE, 'artifact size')
        got = read_regular(directory / (check + '.artifact'), size=r['artifact_bytes'])
        need(got == r['artifact_sha256'], 'artifact hash mismatch: ' + check)


def plan(manifest, archive, evidence_dir, expected_manifest, expected_predecessor):
    m = validate(read_regular(manifest, limit=MAX_JSON), expected_manifest, expected_predecessor)
    i = m['image']
    need(read_regular(archive, size=i['archive_bytes']) == i['archive_sha256'], 'archive hash mismatch')
    verify_evidence(m, evidence_dir)
    return {'release_id': m['release_id'], 'change_class': m['change']['class'],
            'migration_declared': m['change']['migration_required'],
            'offline_integrity': 'PASS', 'evidence_bytes_verified': len(CHECKS),
            'evidence_truth_and_provenance': 'NOT_VERIFIED', 'oci_identity': 'NOT_VERIFIED',
            'runtime_readiness': 'NOT_VERIFIED', 'deployment_readiness': 'HOLD',
            'deployment_authorized': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ('manifest', 'archive', 'evidence-dir', 'expected-manifest-sha256', 'expected-predecessor-sha256'):
        p.add_argument('--' + arg, required=True)
    a = p.parse_args()
    try:
        print(json.dumps(plan(a.manifest, a.archive, a.evidence_dir,
                              a.expected_manifest_sha256, a.expected_predecessor_sha256), indent=2))
        return 0
    except (ValueError, OSError, RecursionError) as exc:
        print('HOLD: ' + (str(exc) if isinstance(exc, Rejected) else 'input unavailable or invalid'))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
