#!/usr/bin/env python3
"""Offline verifier for a narrow Docker save OCI archive profile; never extracts."""
import argparse
import gzip
import hashlib
import json
import os
import re
import stat
import tarfile

MAX_JSON = 2 * 1024 * 1024
MAX_ARCHIVE = 8 * 1024**3
MAX_EXPANDED = 32 * 1024**3
MAX_MEMBERS = 4096
MAX_CACHED = 64 * 1024**2
INDEX = 'application/vnd.oci.image.index.v1+json'
MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
CONFIG = 'application/vnd.oci.image.config.v1+json'
LAYERS = {'application/vnd.oci.image.layer.v1.tar',
          'application/vnd.oci.image.layer.v1.tar+gzip',
          'application/vnd.in-toto+json'}


class Rejected(ValueError):
    pass


def need(ok, label):
    if not ok:
        raise Rejected(label)


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def pin(value):
    need(type(value) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', value)
         and value[7:] != '0'*64, 'invalid digest')
    return value


def pairs(items):
    out = {}
    for k, v in items:
        need(k not in out, 'duplicate JSON key')
        out[k] = v
    return out


def bad_constant(_):
    raise Rejected('nonfinite JSON')


def decode(raw):
    need(raw is not None and len(raw) <= MAX_JSON, 'metadata size')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                      parse_constant=bad_constant)


class Bounded:
    def __init__(self, f):
        self.f = f
        self.count = 0

    def read(self, n):
        data = self.f.read(n)
        self.count += len(data)
        need(self.count <= MAX_EXPANDED, 'expanded archive limit')
        return data


def scan(f):
    entries = {}
    seen = set()
    cached = 0
    with gzip.GzipFile(fileobj=f, mode='rb') as gz:
        stream = Bounded(gz)
        with tarfile.open(fileobj=stream, mode='r|', bufsize=512) as tar:
            for member in tar:
                name = member.name
                need(len(seen) < MAX_MEMBERS and name not in seen, 'duplicate or excessive archive members')
                seen.add(name)
                if member.isdir():
                    need(name in {'blobs', 'blobs/sha256'}, 'unexpected directory')
                    continue
                need(member.isfile() and not member.issparse(), 'nonregular archive member')
                blob = re.fullmatch(r'blobs/sha256/([0-9a-f]{64})', name)
                need(blob or name in {'index.json', 'oci-layout', 'manifest.json', 'repositories'}, 'unexpected archive path')
                need(0 <= member.size <= MAX_EXPANDED, 'member size')
                h = hashlib.sha256()
                small = bytearray() if member.size <= MAX_JSON else None
                if small is not None:
                    cached += member.size
                    need(cached <= MAX_CACHED, 'cached metadata limit')
                count = 0
                with tar.extractfile(member) as src:
                    while chunk := src.read(1024 * 1024):
                        count += len(chunk)
                        h.update(chunk)
                        if small is not None:
                            small.extend(chunk)
                need(count == member.size, 'member length mismatch')
                if blob:
                    need(h.hexdigest() == blob.group(1), 'blob content digest mismatch')
                else:
                    need(small is not None, 'metadata size')
                entries[name] = (count, bytes(small) if small is not None else None)
        # Consume gzip trailer, including CRC verification. No extraction.
        while chunk := stream.read(1024 * 1024):
            need(not any(chunk), 'nonzero trailing archive data')
    return entries


def verify_graph(entries, expected_index, expected_manifest, expected_config):
    used = set()

    def metadata(name):
        need(name in entries, 'missing archive metadata')
        return decode(entries[name][1])

    def resolve(d, allowed):
        need(type(d) is dict and d.get('mediaType') in allowed, 'descriptor media type')
        ident = pin(d.get('digest'))
        name = 'blobs/sha256/' + ident[7:]
        need(name in entries and type(d.get('size')) is int and d['size'] == entries[name][0], 'descriptor size or missing blob')
        used.add(name)
        return name

    def schema(obj, kind):
        need(type(obj) is dict and type(obj.get('schemaVersion')) is int and obj['schemaVersion'] == 2
             and obj.get('mediaType', kind) == kind, 'invalid OCI schema')

    layout = metadata('oci-layout')
    need(layout == {'imageLayoutVersion': '1.0.0'}, 'OCI layout version')
    root = metadata('index.json')
    schema(root, INDEX)
    # Docker containerd save wraps the image index in a one-entry root index.
    need(type(root.get('manifests')) is list and len(root['manifests']) == 1, 'expected one exported image')
    outer = root['manifests'][0]
    name = resolve(outer, {INDEX})
    need(outer['digest'] == expected_index, 'image index mismatch')
    index = metadata(name)
    schema(index, INDEX)
    children = index.get('manifests')
    need(type(children) is list and 1 <= len(children) <= 32, 'index manifests')
    found = []
    seen = set()
    for child in children:
        name = resolve(child, {MANIFEST})
        need(name not in seen, 'duplicate manifest')
        seen.add(name)
        platform = child.get('platform')
        need(type(platform) is dict, 'missing platform')
        pair = (platform.get('os'), platform.get('architecture'))
        need(pair in [('linux', 'amd64'), ('unknown', 'unknown')], 'unsupported platform')
        manifest = metadata(name)
        schema(manifest, MANIFEST)
        config = manifest.get('config')
        config_name = resolve(config, {CONFIG})
        cfg = metadata(config_name)
        need(type(cfg) is dict, 'image config')
        layers = manifest.get('layers')
        need(type(layers) is list and 1 <= len(layers) <= 512, 'image layers')
        layer_names = [resolve(layer, LAYERS) for layer in layers]
        if pair == ('linux', 'amd64'):
            need(child['digest'] == expected_manifest and config['digest'] == expected_config, 'runtime identity mismatch')
            need(cfg.get('os') == 'linux' and cfg.get('architecture') == 'amd64', 'config platform mismatch')
            need(all(layer['mediaType'] != 'application/vnd.in-toto+json' for layer in layers), 'runtime layer type')
            rootfs = cfg.get('rootfs')
            need(type(rootfs) is dict and rootfs.get('type') == 'layers' and type(rootfs.get('diff_ids')) is list
                 and len(rootfs['diff_ids']) == len(layers), 'config layer count')
            for diff in rootfs['diff_ids']:
                pin(diff)
            found.append((config_name, layer_names))
    need(len(found) == 1, 'expected one runtime platform')
    legacy = metadata('manifest.json')
    need(type(legacy) is list and len(legacy) == 1 and type(legacy[0]) is dict, 'legacy manifest count')
    need(legacy[0].get('Config') == found[0][0] and legacy[0].get('Layers') == found[0][1], 'legacy runtime mapping mismatch')
    need(used == {name for name in entries if name.startswith('blobs/')}, 'unreferenced blobs')
    return {'oci_descriptor_chain': 'PASS', 'runtime_layers': len(found[0][1]),
            'diff_ids_recomputed': False, 'source_provenance': 'NOT_VERIFIED',
            'deployment_readiness': 'HOLD', 'deployment_authorized': False}


def verify(path, archive_sha, archive_size, index, manifest, config):
    for value in (archive_sha, index, manifest, config):
        pin(value)
    need(type(archive_size) is int and 0 < archive_size <= MAX_ARCHIVE, 'archive size limit')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        before = os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_size == archive_size, 'archive identity or size')
        h = hashlib.sha256()
        count = 0
        while chunk := f.read(1024 * 1024):
            count += len(chunk)
            need(count <= archive_size, 'archive grew')
            h.update(chunk)
        need(count == archive_size and 'sha256:' + h.hexdigest() == archive_sha, 'archive checksum mismatch')
        f.seek(0)
        result = verify_graph(scan(f), index, manifest, config)
        after = os.fstat(f.fileno())
        need((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
             (after.st_size, after.st_mtime_ns, after.st_ctime_ns), 'archive changed')
        return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive')
    for name in ('archive-sha256', 'index', 'manifest', 'config'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--archive-bytes', type=int, required=True)
    a = p.parse_args()
    try:
        print(json.dumps(verify(a.archive, 'sha256:' + a.archive_sha256, a.archive_bytes,
                                a.index, a.manifest, a.config), indent=2))
        return 0
    except (ValueError, OSError, tarfile.TarError, EOFError, RecursionError, TypeError) as exc:
        print('HOLD: ' + (str(exc) if isinstance(exc, Rejected) else 'invalid or unsupported archive'))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
