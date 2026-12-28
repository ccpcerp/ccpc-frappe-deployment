#!/usr/bin/env python3
"""One approved encrypted export of the exact staged equipment recovery backup.
No DB, Docker mutation, network change, NAS access, cleanup or restore.
Ciphertext only leaves root-private production storage. No secret or backup
bytes in argv, terminal output, GitHub, CI or operator chat.
"""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import warnings

RUN = "4a049a62e9424365bd3103e6f43c3ff7"
SIZE = 1259520
SHA = "22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101"
STAGE = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f/restore-stage-" + RUN)
EXPORT = Path("/home/ccpcadmin/.ccpc-managed-transfer-" + RUN)
CIPHER = "managed-backup.enc"
APPROVAL = "owner-approved-equipment-isolated-recovery-2026-12-28"


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def private(path, uid=None):
    s = path.lstat()
    need(path.is_absolute() and path.resolve() == path and stat.S_ISDIR(s.st_mode)
         and s.st_uid == (os.geteuid() if uid is None else uid)
         and stat.S_IMODE(s.st_mode) == 0o700, "Unsafe private directory")


def read_private(path, limit, uid=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode) == 0o600
             and s.st_uid == (os.geteuid() if uid is None else uid)
             and 0 < s.st_size <= limit, "Unsafe private file")
        data = f.read(limit+1)
        after = os.fstat(f.fileno())
        fp = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
        need(len(data) == s.st_size and fp(s) == fp(after) == fp(path.lstat()),
             "Private file changed during read")
    return data


def write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    syncdir(path.parent)


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exact_plain(data):
    need(len(data) == SIZE and digest(data) == SHA, "Pinned plaintext receipt mismatch")


def cipher_receipt(data, sha, size):
    need(isinstance(sha, str) and re.fullmatch("[0-9a-f]{64}", sha)
         and type(size) is int and SIZE <= size <= SIZE+128
         and len(data) == size and digest(data) == sha
         and data.startswith(b"Salted__"), "Encrypted transfer receipt mismatch")


def passphrase(twice=False):
    # Never accept redirected stdin or fall back to echoed password entry.
    with open("/dev/tty", "w", encoding="utf-8") as terminal, warnings.catch_warnings():
        need(os.isatty(terminal.fileno()), "Private terminal required")
        warnings.simplefilter("error", getpass.GetPassWarning)
        p = getpass.getpass("Private transfer passphrase (not shown): ", stream=terminal)
        need(re.fullmatch(r"[\x21-\x7e]{32,128}", p) is not None,
             "Use 32-128 printable non-space characters, generated randomly")
        if twice:
            need(p == getpass.getpass("Repeat private transfer passphrase: ", stream=terminal),
                 "Passphrase confirmation mismatch")
    return p.encode("ascii")


def crypt(data, password, decrypt=False):
    need(isinstance(password, bytes) and re.fullmatch(rb"[\x21-\x7e]{32,128}", password),
         "Invalid private passphrase")
    rd, wr = os.pipe()
    try:
        os.write(wr, password+b"\n")
        os.close(wr)
        wr = None
        args = ["/usr/bin/openssl", "enc", "-aes-256-cbc", "-pbkdf2",
                "-iter", "600000", "-md", "sha256", "-salt",
                "-pass", "fd:"+str(rd)]
        if decrypt:
            args.append("-d")
        p = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, pass_fds=(rd,), timeout=120,
                           env={"PATH":"/usr/bin:/bin", "LC_ALL":"C"})
        need(p.returncode == 0, "Private encryption/decryption failed")
        return p.stdout
    finally:
        if wr is not None:
            os.close(wr)
        os.close(rd)


def confirmation(message):
    # As in the proven capture launcher, use separate nonseekable streams.
    with open("/dev/tty", "w", encoding="utf-8") as terminal:
        terminal.write("Type exactly to confirm:\n"+message+"\n> ")
        terminal.flush()
    with open("/dev/tty", "r", encoding="utf-8") as terminal:
        need(terminal.readline().rstrip("\r\n") == message, "Local confirmation mismatch")


def guard_root(host, operator):
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid() == 0
         and socket.gethostname().split(".")[0] == host
         and os.environ.get("SUDO_USER") == operator, "Wrong host/operator or Python isolation")
    os.umask(0o077)


def release(approval):
    need(approval == APPROVAL, "Separate encrypted transfer approval required")
    guard_root("ccpcerp-prod", "ccpcadmin")
    private(STAGE)
    data = read_private(STAGE/"managed-backup.tar", SIZE)
    exact_plain(data)
    need(not os.path.lexists(EXPORT), "Prior export exists; preserve state")
    account = pwd.getpwnam("ccpcadmin")
    home = Path(account.pw_dir)
    need(home == EXPORT.parent and home.resolve() == home and
         stat.S_ISDIR(home.lstat().st_mode) and home.stat().st_uid == account.pw_uid
         and not home.stat().st_mode & 0o022, "Unsafe operator home")
    confirmation("APPROVE ENCRYPTED RECOVERY DELIVERY "+RUN+"; NO RESTORE")
    password = passphrase(True)
    encrypted = crypt(data, password)
    cipher_receipt(encrypted, digest(encrypted), len(encrypted))
    exact_plain(crypt(encrypted, password, True))
    exact_plain(read_private(STAGE/"managed-backup.tar", SIZE))
    EXPORT.mkdir(mode=0o700)
    syncdir(home)
    path = EXPORT/CIPHER
    write_private(path, encrypted)
    cipher_receipt(read_private(path, SIZE+128), digest(encrypted), len(encrypted))
    # Release only the encrypted file, never the root-private source.
    os.chown(path, account.pw_uid, account.pw_gid)
    os.chown(EXPORT, account.pw_uid, account.pw_gid)
    private(EXPORT, account.pw_uid)
    cipher_receipt(read_private(path, SIZE+128, account.pw_uid), digest(encrypted), len(encrypted))
    print("PASS: Encrypted copy independently decrypted and verified before release")
    print("EXPORT:", path)
    print("CIPHER:", json.dumps({"sha256":digest(encrypted),"bytes":len(encrypted)},sort_keys=True))
    print("HOLD: Ciphertext only; original root-private archive unchanged; no restore")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("release",))
    p.add_argument("--approval-ref", required=True)
    a = p.parse_args()
    release(a.approval_ref)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        # Never print raw exceptions, wire content, passwords or backup bytes.
        print("STOP:", type(exc).__name__, flush=True)
        print("HOLD: Preserve encrypted/received state; no blind retry or restore", flush=True)
        raise SystemExit(1)
