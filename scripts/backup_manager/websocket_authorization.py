"""Review-only durable one-attempt receipt validation; no Docker or live CLI.

The receipt must be independently issued after explicit owner approval, in a
root-private run directory, and its exact SHA256 supplied by a reviewed caller.
This library neither grants approval nor establishes drain/writer exclusion.
Caller must hold the existing maintenance lock for the whole operation.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from datetime import datetime, timezone, timedelta

SCOPE = "ONE-PRODUCTION-WEBSOCKET-KILL"
HEX = re.compile(r"[0-9a-f]{64}")
RUN = re.compile(r"[0-9a-f]{32}")
RECEIPT = "websocket-authorization.json"
USED = "websocket-authorization.consumed"

def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)

def unique_object(pairs):
    out = {}
    for k,v in pairs:
        need(k not in out, "Duplicate receipt field")
        out[k] = v
    return out

class WebsocketAuthorization:
    """Bound to an exact enrolled target, run, service ID and receipt digest.

    The owner approval and receipt hash must originate from reviewed external
    evidence; never derive the expected digest from an untrusted receipt.
    """
    def __init__(self, directory, run_id, record_id, cid, receipt_sha256,
                 clock=lambda: datetime.now(timezone.utc)):
        need(isinstance(run_id, str) and RUN.fullmatch(run_id), "Invalid run ID")
        need(all(isinstance(x, str) and HEX.fullmatch(x) for x in
                 (record_id, cid, receipt_sha256)), "Invalid receipt identity")
        self.directory = Path(directory)
        need(self.directory.is_absolute() and self.directory.name == run_id,
             "Wrong authorization directory")
        self.run_id, self.record_id, self.cid = run_id, record_id, cid
        self.receipt_sha256, self.clock = receipt_sha256, clock

    def _open_dir(self):
        need(self.directory.resolve() == self.directory, "Unsafe authorization path")
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        s = os.fstat(fd)
        if s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o700:
            os.close(fd)
            raise RuntimeError("Authorization directory not private")
        return fd

    def _read(self, fd, record_id, cid, historical=False):
        need(record_id == self.record_id and cid == self.cid, "Authorization target mismatch")
        if not historical:
            try:
                os.stat(USED, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise RuntimeError("Websocket exception already consumed")
        with os.fdopen(os.open(RECEIPT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=fd), "rb") as f:
            s = os.fstat(f.fileno())
            need(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid()
                 and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1
                 and 0 < s.st_size <= 8192, "Unsafe authorization receipt")
            data = f.read(8193)
        need(hashlib.sha256(data).hexdigest() == self.receipt_sha256,
             "Authorization receipt digest mismatch")
        r = json.loads(data, object_pairs_hook=unique_object)
        need(set(r) == {"schema","scope","run_id","record_id","container_id",
                        "approved_at","expires_at","owner_approval_ref"},
             "Unexpected receipt fields")
        need(type(r["schema"]) is int and r["schema"] == 1 and r["scope"] == SCOPE
             and r["run_id"] == self.run_id and r["record_id"] == self.record_id
             and r["container_id"] == self.cid, "Wrong authorization scope")
        need(isinstance(r["owner_approval_ref"], str)
             and 0 < len(r["owner_approval_ref"]) <= 256, "Missing owner approval reference")
        start, end = (datetime.fromisoformat(r[k]) for k in ("approved_at","expires_at"))
        now = self.clock()
        need(all(d.tzinfo is not None and d.utcoffset() is not None for d in (start,end,now)),
             "Authorization must use offset-aware time")
        need(timedelta(0) < end-start <= timedelta(hours=2),
             "Invalid authorization window")
        if not historical:
            need(start <= now < end, "Authorization outside approved window")
        return data

    def require(self, record_id, cid):
        fd = self._open_dir()
        try:
            self._read(fd, record_id, cid)
        finally:
            os.close(fd)

    def verify_historical(self, record_id, cid):
        """Authenticate historical receipt bytes; NEVER grants permission."""
        fd = self._open_dir()
        try:
            self._read(fd, record_id, cid, historical=True)
        finally:
            os.close(fd)

    def consume(self, record_id, cid):
        fd = self._open_dir()
        try:
            self._read(fd, record_id, cid)
            # Irreversible attempt marker, never remove even after a failed
            # signal or fsync. Exclusive create closes concurrent replay.
            marker = (json.dumps({"receipt_sha256": self.receipt_sha256,
                                  "run_id": self.run_id, "container_id": self.cid,
                                  "attempted_at": self.clock().isoformat()},
                                 sort_keys=True) + "\n").encode()
            with os.fdopen(os.open(USED, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                   0o600, dir_fd=fd), "wb") as f:
                f.write(marker)
                f.flush()
                os.fsync(f.fileno())
            os.fsync(fd)
        finally:
            os.close(fd)
