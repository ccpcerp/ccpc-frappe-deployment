#!/usr/bin/env python3
"""One approved encrypted offline delivery of the exact staged managed backup.
No DB, Docker mutation, network change, NAS access, cleanup or restore.
Ciphertext only leaves root-private production storage. No secret or backup
bytes in argv, terminal output, GitHub, CI or operator chat.
"""
import argparse
import base64
import binascii
import getpass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import socket
import stat
import struct
import subprocess
import sys
import termios
import time
import tty
import warnings

RUN = "b8233230eba346c38f202b0ec5f923af"
SIZE = 1259520
SHA = "290801fc1407a1f1fadc88a63ff078a1667c414201af5bdfb331f0556d36751b"
STAGE = Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f/restore-stage-" + RUN)
EXPORT = Path("/home/ccpcadmin/.ccpc-managed-transfer-" + RUN)
RELAY = Path("/home/gani/.ccpc-managed-transfer-" + RUN)
GUEST = Path("/var/lib/ccpc-recovery-managed-" + RUN)
CIPHER = "managed-backup.enc"
CONTROLLER = Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
CONTROL_BLOB = "ba3b96a10dbe22b56f5777da8fb06bbbd671ede6"
SERIAL = Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime/serial.sock")
DMI = "CCPC-PROD-REHEARSAL-20261202"
APPROVAL = "owner-chat-2026-12-05-step-7C-03-approved"
FRAME = 768
PREFIX = "#CCPC7C "
BOUND = 300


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


class Wire:
    """Bounded framed stream. All outgoing lines are shell comments if misrouted.
    Raw guest TTY, no echo; authenticated archive verified before plaintext write.
    Nonce binds to manually waiting receiver, not a cryptographic identity.
    """
    def __init__(self, fd, seconds=BOUND):
        self.fd = fd
        self.end = time.monotonic()+seconds
        self.buf = bytearray()

    def ready(self, writing=False):
        wait = min(15, self.end-time.monotonic())
        need(wait > 0, "Transfer deadline exceeded")
        r,w,_ = select.select([] if writing else [self.fd],
                              [self.fd] if writing else [], [], wait)
        need(bool(w if writing else r), "Transfer peer timeout")

    def put(self, text):
        need(text.startswith(PREFIX) and "\n" not in text and "\r" not in text
             and len(text) <= 2048, "Invalid wire frame")
        data = memoryview((text+"\n").encode("ascii"))
        while data:
            self.ready(True)
            try:
                n = os.write(self.fd, data)
            except BlockingIOError:
                continue
            need(n > 0, "Transfer peer closed")
            data = data[n:]

    def get(self):
        while b"\n" not in self.buf:
            self.ready()
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            need(bool(data), "Transfer peer closed")
            self.buf.extend(data)
            need(len(self.buf) <= 8192, "Oversize transfer frame")
        line, _, rest = self.buf.partition(b"\n")
        self.buf = bytearray(rest)
        need(len(line) <= 2048 and line.startswith(PREFIX.encode()), "Unexpected transfer frame")
        return line.decode("ascii")

    def expect(self, text):
        need(self.get() == PREFIX+text, "Unexpected transfer acknowledgement")


def send_stream(wire, data, nonce, sha, size):
    need(re.fullmatch("[0-9a-f]{32}", nonce), "Invalid receiver nonce")
    cipher_receipt(data, sha, size)
    wire.put(PREFIX+"HELLO "+nonce+" "+sha+" "+str(size))
    wire.expect("READY "+nonce)
    for offset in range(0, size, FRAME):
        chunk = base64.b64encode(data[offset:offset+FRAME]).decode("ascii")
        seq = offset//FRAME
        wire.put(PREFIX+"DATA "+str(seq)+" "+chunk)
        wire.expect("ACK "+str(seq))
    wire.put(PREFIX+"END "+nonce)
    # Final receipt includes guest-side decryption; allow the bounded crypto work.
    wire.expect("COMPLETE "+nonce+" "+SHA)


def receive_stream(wire, nonce, sha, size):
    need(re.fullmatch("[0-9a-f]{32}", nonce)
         and re.fullmatch("[0-9a-f]{64}", sha) and SIZE <= size <= SIZE+128,
         "Invalid encrypted receipt")
    wire.expect("HELLO "+nonce+" "+sha+" "+str(size))
    wire.put(PREFIX+"READY "+nonce)
    result = bytearray()
    for offset in range(0, size, FRAME):
        seq = offset//FRAME
        prefix = PREFIX+"DATA "+str(seq)+" "
        line = wire.get()
        need(line.startswith(prefix), "Unexpected transfer sequence")
        chunk = base64.b64decode(line[len(prefix):], validate=True)
        need(len(chunk) == min(FRAME, size-offset), "Unexpected transfer frame size")
        result.extend(chunk)
        wire.put(PREFIX+"ACK "+str(seq))
    wire.expect("END "+nonce)
    data = bytes(result)
    cipher_receipt(data, sha, size)
    return data


def guest_guard():
    guard_root("ccpc-recovery", "ccpc-restore")
    need(Path("/sys/class/dmi/id/product_serial").read_text().strip() == DMI,
         "Wrong offline guest")
    links = json.loads(subprocess.check_output(("/usr/sbin/ip","-j","-d","link","show"), timeout=15))
    names = {x["ifname"] for x in links}
    need("lo" in names and names == {x.name for x in Path("/sys/class/net").iterdir()},
         "Unexpected guest interface inventory")
    for link in links:
        name = link["ifname"]
        if name == "lo":
            continue
        kind = link.get("linkinfo",{}).get("info_kind")
        need((name == "br-ccpclife" and kind == "bridge") or
             (kind == "veth" and (Path("/sys/class/net")/name/"master").resolve().name == "br-ccpclife"),
             "Unexpected external or unreviewed guest interface")
    for family in ("-4","-6"):
        need(not json.loads(subprocess.check_output(("/usr/sbin/ip",family,"-j","route","show","default"), timeout=15)),
             "Guest default route exists")


def receive(approval, sha, size):
    need(approval == APPROVAL, "Separate encrypted transfer approval required")
    guest_guard()
    need(re.fullmatch("[0-9a-f]{64}", sha) and SIZE <= size <= SIZE+128,
         "Invalid encrypted receipt")
    need(not os.path.lexists(GUEST), "Prior guest transfer exists; preserve state")
    password = passphrase()
    GUEST.mkdir(mode=0o700)
    syncdir(GUEST.parent)
    nonce = secrets.token_hex(16)
    fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    original = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        os.write(fd, ("RECEIVER READY (detach with Ctrl+]): "+nonce+"\r\n").encode("ascii"))
        os.set_blocking(fd, False)
        wire = Wire(fd)
        # Longer initial readiness window allows operator to detach and run sender.
        wire.ready = lambda writing=False: ready_guest(wire, writing)
        encrypted = receive_stream(wire, nonce, sha, size)
        write_private(GUEST/CIPHER, encrypted)
        cipher_receipt(read_private(GUEST/CIPHER, SIZE+128), sha, size)
        data = crypt(encrypted, password, True)
        exact_plain(data)
        write_private(GUEST/"managed-backup.tar", data)
        exact_plain(read_private(GUEST/"managed-backup.tar", SIZE))
        guest_guard()
        wire.put(PREFIX+"COMPLETE "+nonce+" "+SHA)
    finally:
        os.set_blocking(fd, True)
        termios.tcsetattr(fd, termios.TCSADRAIN, original)
        os.close(fd)
    print("PASS: Offline guest plaintext archive matches independent original receipt")
    print("GUEST:", GUEST/"managed-backup.tar")
    print("HOLD: No extraction, database import or application restore")


def ready_guest(wire, writing=False):
    wait = min(BOUND, wire.end-time.monotonic())
    need(wait > 0, "Transfer deadline exceeded")
    r,w,_ = select.select([] if writing else [wire.fd],
                          [wire.fd] if writing else [], [], wait)
    need(bool(w if writing else r), "Transfer peer timeout")


def send(approval, nonce, sha, size):
    need(approval == APPROVAL, "Separate encrypted transfer approval required")
    need(os.getuid() == os.geteuid() == 1000 and
         socket.gethostname().split(".")[0] == "ccpcerpserver", "Wrong DEVELOPMENT host/operator")
    private(RELAY)
    encrypted = read_private(RELAY/CIPHER, SIZE+128)
    cipher_receipt(encrypted, sha, size)
    raw = CONTROLLER.read_bytes()
    need(blob(raw) == CONTROL_BLOB, "Offline guest controller mismatch")
    status = subprocess.check_output([sys.executable,"-I","-B",str(CONTROLLER),"--status"],text=True,timeout=30)
    match = re.search(r"Dedicated PRODUCTION rehearsal QEMU PID: (\d+)", status)
    need(match is not None and "Network NONE" in status and "Guest identity: "+DMI in status,
         "Offline guest controller status mismatch")
    need(SERIAL.is_socket() and SERIAL.stat().st_uid == os.getuid(), "Wrong serial socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(str(SERIAL))
        peer_pid, peer_uid, _ = struct.unpack("3i",sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        need(peer_pid == int(match.group(1)) and peer_uid == 1000, "Wrong QEMU peer identity")
        sock.setblocking(False)
        send_stream(Wire(sock.fileno()), encrypted, nonce, sha, size)
    print("PASS: Exact offline guest acknowledged independently verified original backup SHA256")
    print("HOLD: Reattach guest and confirm final status; no restore")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("release","receive","send"))
    p.add_argument("--approval-ref", required=True)
    p.add_argument("--cipher-sha")
    p.add_argument("--cipher-bytes", type=int)
    p.add_argument("--nonce")
    a = p.parse_args()
    if a.mode == "release":
        need(a.cipher_sha is None and a.cipher_bytes is None and a.nonce is None,
             "Unexpected release arguments")
        release(a.approval_ref)
    else:
        need(isinstance(a.cipher_sha,str) and re.fullmatch("[0-9a-f]{64}",a.cipher_sha)
             and type(a.cipher_bytes) is int and SIZE <= a.cipher_bytes <= SIZE+128,
             "Invalid encrypted receipt")
        if a.mode == "receive":
            need(a.nonce is None, "Receiver generates own nonce")
            receive(a.approval_ref,a.cipher_sha,a.cipher_bytes)
        else:
            need(isinstance(a.nonce,str) and re.fullmatch("[0-9a-f]{32}",a.nonce),
                 "Invalid receiver nonce")
            send(a.approval_ref,a.nonce,a.cipher_sha,a.cipher_bytes)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        # Never print raw exceptions, wire content, passwords or backup bytes.
        print("STOP:", type(exc).__name__, flush=True)
        print("HOLD: Preserve encrypted/received state; no blind retry or restore", flush=True)
        raise SystemExit(1)
