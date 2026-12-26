"""Exact-key hosted CI image archive metadata. Not an artifact signature.

GitHub's branch-scoped cache and authorized repository writers are the trust
boundary. A self-contained digest detects corruption, not a malicious writer.
No archive extraction or execution here. Only a clean, successful hosted
workflow may seal the immutable image; callers verify identity after load.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

LIMIT = 2 * 1024**3
HEX = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def scope(root, fingerprint):
    need(os.environ.get("GITHUB_ACTIONS") == "true"
         and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
         and os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11",
         "Hosted review scope only")
    need(root == Path(os.environ["RUNNER_TEMP"]).resolve() / "ccpc-runtime-cache"
         and root.resolve() == root and root.is_dir() and not root.is_symlink()
         and HEX.fullmatch(fingerprint), "Invalid cache scope")


def archive(root):
    path = root / "runtime.tar.gz"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= LIMIT,
             "Invalid archive type or size")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        def ident(s):
            return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        need(ident(st) == ident(os.fstat(stream.fileno())) == ident(path.lstat()), "Archive changed")
        return {"size": st.st_size, "sha256": digest}


def seal(root, fingerprint, image):
    scope(root, fingerprint)
    need(set(p.name for p in root.iterdir()) == {"runtime.tar.gz"} and IMAGE.fullmatch(image),
         "Unexpected cache inventory or image")
    record = dict(schema=1, input_sha256=fingerprint, image=image, archive=archive(root),
                  seed_run=os.environ["GITHUB_RUN_ID"], seed_commit=os.environ["GITHUB_SHA"])
    need(record["seed_run"].isdigit() and re.fullmatch(r"[0-9a-f]{40}", record["seed_commit"]),
         "Invalid seed identity")
    with (root / "manifest.json").open("x") as out:
        json.dump(record, out, sort_keys=True)
    need(verify(root, fingerprint) == image, "Seal readback mismatch")


def verify(root, fingerprint):
    scope(root, fingerprint)
    need(set(p.name for p in root.iterdir()) == {"runtime.tar.gz", "manifest.json"},
         "Unexpected cache inventory")
    path = root / "manifest.json"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= 4096,
             "Invalid cache manifest")
        record = json.loads(stream.read(4097))
    need(type(record) is dict and set(record) == {"schema","input_sha256","image","archive","seed_run","seed_commit"}
         and type(record["schema"]) is int and record["schema"] == 1
         and record["input_sha256"] == fingerprint
         and IMAGE.fullmatch(record["image"]) and record["seed_run"].isdigit()
         and re.fullmatch(r"[0-9a-f]{40}", record["seed_commit"])
         and record["archive"] == archive(root), "Cache evidence mismatch")
    return record["image"]


if __name__ == "__main__":
    action, path, fingerprint, *extra = sys.argv[1:]
    root = Path(path)
    if action == "seal" and len(extra) == 1:
        seal(root, fingerprint, extra[0])
        print("PASS: validated image-only cache sealed")
    elif action == "verify" and not extra:
        print(verify(root, fingerprint))
    else:
        raise RuntimeError("Unsupported cache operation")
