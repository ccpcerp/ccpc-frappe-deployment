"""Offline backup integrity checks. No capture, mounts, deletion or authorization."""
import argparse
import hashlib
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

FILES = {'database.sql.gz', 'public-files.tar', 'private-files.tar',
         'site-config.json', 'recovery.json'}
HEX = re.compile(r'[0-9a-f]{64}')
MANILA = ZoneInfo('Asia/Manila')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, 'duplicate JSON key')
        out[key] = value
    return out


def read_file(path, limit=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode), 'not a regular file')
        require(before.st_size > 0, 'empty file')
        h = hashlib.sha256()
        total = 0
        data = bytearray()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            total += len(block)
            require(limit is None or total <= limit, 'metadata too large')
            h.update(block)
            if limit is not None:
                data.extend(block)
        after = os.fstat(stream.fileno())
        fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        require(fingerprint(before) == fingerprint(after) == fingerprint(path.lstat())
                and total == before.st_size, 'file changed while reading')
        return total, h.hexdigest(), bytes(data)


def verify(directory, target, expected_manifest=None):
    """Trusted, stable private parent paths only; no claim of recoverability."""
    directory = Path(directory)
    require(stat.S_ISDIR(directory.lstat().st_mode), 'invalid set directory')
    require({p.name for p in directory.iterdir()} == FILES | {'manifest.json', 'COMPLETE'},
            'unexpected or missing set members')
    _, digest, raw = read_file(directory / 'manifest.json', 65536)
    if expected_manifest is not None:
        require(digest == expected_manifest, 'manifest mismatch')
    _, _, marker = read_file(directory / 'COMPLETE', 128)
    require(marker == (digest + '\n').encode('ascii'), 'incomplete set')
    m = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(m, dict) and set(m) == {'schema', 'site', 'target', 'run_id',
            'class', 'captured_at', 'files'}, 'invalid manifest fields')
    require(type(m['schema']) is int and m['schema'] == 1 and m['site'] == 'ccpcerp.local',
            'wrong schema or site')
    require(isinstance(target, str) and HEX.fullmatch(target) and m['target'] == target,
            'wrong active target')
    require(isinstance(m['run_id'], str) and re.fullmatch(r'[0-9a-f]{32}', m['run_id']),
            'invalid run ID')
    require(m['class'] in ('daily', 'pre-upgrade'), 'invalid backup class')
    when = datetime.fromisoformat(m['captured_at'])
    require(when.utcoffset() is not None, 'timezone missing')
    require(isinstance(m['files'], dict) and set(m['files']) == FILES, 'wrong artifact set')
    for name in sorted(FILES):
        item = m['files'][name]
        require(isinstance(item, dict) and set(item) == {'bytes', 'sha256'}
                and type(item['bytes']) is int and item['bytes'] > 0
                and isinstance(item['sha256'], str) and HEX.fullmatch(item['sha256']),
                'invalid artifact metadata')
        size, sha, _ = read_file(directory / name)
        require((size, sha) == (item['bytes'], item['sha256']), 'artifact mismatch: ' + name)
    require(read_file(directory / 'manifest.json', 65536)[1] == digest,
            'manifest changed during verification')
    require(read_file(directory / 'COMPLETE', 128)[2] == marker, 'marker changed')
    return {'manifest': digest, 'target': target, 'run_id': m['run_id'],
            'class': m['class'], 'captured_at': when.isoformat()}


def verify_pair(local, nas, target):
    require(not os.path.samefile(local, nas), 'same directory is not independent')
    first = verify(local, target)
    second = verify(nas, target, first['manifest'])
    require(first == second, 'receipt mismatch')
    return first


def retention_plan(receipts, keep, monthly=False):
    """Group already verified receipts by Manila day/month; report only, never delete.

    Not a prune authorization: caller must prove current local/NAS/monthly success,
    provenance, approved roots, stable mounts and independent copies first.
    """
    require(type(keep) is int and keep > 0, 'invalid retention')
    groups = {}
    seen = set()
    for item in receipts:
        require(item['run_id'] not in seen, 'duplicate run ID')
        seen.add(item['run_id'])
        if item['class'] != 'daily':
            continue
        when = datetime.fromisoformat(item['captured_at'])
        require(when.utcoffset() is not None, 'timezone missing')
        key = when.astimezone(MANILA).strftime('%Y-%m' if monthly else '%Y-%m-%d')
        groups.setdefault(key, []).append(item['run_id'])
    retained = sorted(groups, reverse=True)[:keep]
    return {'keep_periods': retained, 'older_run_ids_for_review': sorted(
        run for key, runs in groups.items() if key not in retained for run in runs),
        'deletion_authorized': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('local', type=Path)
    p.add_argument('nas', type=Path)
    p.add_argument('--target', required=True)
    args = p.parse_args()
    try:
        result = verify_pair(args.local, args.nas, args.target)
    except (ValueError, OSError, TypeError, KeyError):
        p.exit(1, 'HOLD: backup integrity verification failed\n')
    print(json.dumps({'integrity': 'PASS', 'receipt': result,
                      'independent_mount_verified': False, 'restore_verified': False,
                      'deletion_authorized': False}, sort_keys=True))


if __name__ == '__main__':
    main()
