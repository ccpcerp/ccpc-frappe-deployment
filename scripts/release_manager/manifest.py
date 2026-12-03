#!/usr/bin/env python3
"""Offline release-contract validator. Does not inspect or mutate a host."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

MAX_MANIFEST = 256 * 1024
CLASSES = {"app-only", "schema-data", "parallel-high-risk"}
CHECKS = {"source", "integration", "image-smoke", "restore-rehearsal",
          "department-repair", "permissions", "ledger", "compatibility"}


class InvalidManifest(ValueError):
    pass


def require(ok, field):
    if not ok:
        raise InvalidManifest(field)


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "duplicate JSON field")
        out[key] = value
    return out


def fields(value, expected, label):
    require(type(value) is dict and set(value) == set(expected), label)


def matches(value, pattern, label):
    require(type(value) is str and re.fullmatch(pattern, value), label)


def sha256(value, label):
    matches(value, r"[0-9a-f]{64}", label)
    require(value != "0" * 64, label)


def git_sha(value, label):
    matches(value, r"[0-9a-f]{40}", label)
    require(value != "0" * 40, label)


def digest(value, label):
    matches(value, r"sha256:[0-9a-f]{64}", label)
    sha256(value[7:], label)


def read_manifest(path, trusted_sha256):
    """Expected hash must come from independently approved release evidence."""
    sha256(trusted_sha256, "trusted manifest hash")
    with Path(path).open("rb") as f:
        raw = f.read(MAX_MANIFEST + 1)
    require(0 < len(raw) <= MAX_MANIFEST, "manifest size")
    require(hashlib.sha256(raw).hexdigest() == trusted_sha256, "manifest hash mismatch")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidManifest("invalid JSON") from exc
    validate(value)
    return value


def validate(m):
    fields(m, {"schema_version", "release_id", "predecessor_sha256", "site",
               "release_class", "migration_required", "sources", "image",
               "evidence"}, "manifest fields")
    require(type(m["schema_version"]) is int and m["schema_version"] == 1,
            "schema version")
    matches(m["release_id"], r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", "release ID")
    require(m["release_id"].lower() not in {"latest", "stable", "main", "master",
                                           "develop", "development"}, "mutable release ID")
    sha256(m["predecessor_sha256"], "predecessor hash")
    require(m["site"] == "ccpcerp.local", "wrong site")
    kind = m["release_class"]
    require(type(kind) is str and kind in CLASSES, "release class")
    require(type(m["migration_required"]) is bool, "migration flag")
    require(kind != "app-only" or not m["migration_required"], "app-only migration conflict")
    require(kind != "schema-data" or m["migration_required"], "schema migration missing")
    sources = m["sources"]
    fields(sources, {"frappe", "erpnext", "ccpcerp", "deployment", "ccpcerp_tree",
                     "overlay_sha256"}, "source fields")
    for name in ("frappe", "erpnext", "ccpcerp", "deployment", "ccpcerp_tree"):
        git_sha(sources[name], "source " + name)
    sha256(sources["overlay_sha256"], "overlay hash")
    image = m["image"]
    fields(image, {"index", "platform_manifest", "config", "base", "platform",
                   "archive_sha256", "archive_bytes"}, "image fields")
    for name in ("index", "platform_manifest", "config", "base"):
        digest(image[name], "image " + name)
    require(image["platform"] == "linux/amd64", "platform")
    sha256(image["archive_sha256"], "archive hash")
    require(type(image["archive_bytes"]) is int and 0 < image["archive_bytes"] <= 2**63 - 1,
            "archive size")
    evidence = m["evidence"]
    fields(evidence, CHECKS, "evidence fields")
    for name in sorted(CHECKS):
        item = evidence[name]
        fields(item, {"status", "record_sha256", "image_config", "source_commit"},
               "evidence " + name)
        require(item["status"] == "PASS", "missing PASS " + name)
        sha256(item["record_sha256"], "evidence hash " + name)
        require(item["image_config"] == image["config"], "evidence image " + name)
        require(item["source_commit"] == sources["ccpcerp"], "evidence source " + name)
    return m


def plan(m, expected_predecessor):
    sha256(expected_predecessor, "expected predecessor hash")
    validate(m)
    require(m["predecessor_sha256"] == expected_predecessor, "wrong predecessor")
    return {
        "release_id": m["release_id"],
        "release_class": m["release_class"],
        "migration_required": m["migration_required"],
        "contract": "PASS",
        "runtime_readiness": "NOT_VERIFIED",
        "deployment_authorized": False,
        "pending": ["authenticate evidence and inspect actual image/archive",
                    "verify live active target and recovery checkpoint",
                    "review change scope and obtain maintenance approval",
                    "complete restricted acceptance and separate public admission"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--predecessor-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        m = read_manifest(args.manifest, args.manifest_sha256)
        print(json.dumps(plan(m, args.predecessor_sha256), indent=2))
        return 0
    except (InvalidManifest, OSError, RecursionError) as exc:
        # Do not emit supplied paths, JSON values, or OS diagnostics.
        print("STOP: " + (str(exc) if isinstance(exc, InvalidManifest)
                         else "manifest unreadable"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
