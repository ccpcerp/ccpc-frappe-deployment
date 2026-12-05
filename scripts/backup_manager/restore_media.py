#!/usr/bin/env python3
"""Approved one-time offline recovery media reboot. No live ERPNext or restore."""
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
import types

APPROVAL = "owner-chat-2026-12-05-step-7C-05B-approved"
RUN = "b8233230eba346c38f202b0ec5f923af"
RELAY = Path("/home/gani/.ccpc-managed-transfer-" + RUN)
CIPHER = RELAY / "managed-backup.enc"
CIPHER_SIZE = 1259552
CIPHER_SHA = "880d9902162ba7d45dec27aee1097a3a174e1a4b7d39401f93e17f0aa2488f25"
CONTROL = Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
CONTROL_BLOB = "ba3b96a10dbe22b56f5777da8fb06bbbd671ede6"
DELIVERY_BLOB = "935a9554dd5d6cbd6f2be4ee668a0fff9899c742"
OLD_PID = 3069786
OLD_RUNTIME = Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime")
NEW = OLD_RUNTIME.with_name("runtime-media-7c05")
ISO = NEW / "encrypted-backup.iso"
SERIAL_ID = "CCPC7C05MEDIA"
DEVICE = Path("/dev/disk/by-id/virtio-" + SERIAL_ID)
MOUNT = Path("/mnt/ccpc7c05")
GUEST_SOURCE = Path("/home/ccpc-restore/.ccpc-managed-delivery-935a955/restore_delivery.py")
GUEST_OUT = Path("/var/lib/ccpc-recovery-managed-" + RUN + "-media")
BASE_DISKS = {"virtio0": False, "virtio1": True, "virtio2": True}


def need(ok, label):
    if not ok:
        raise RuntimeError(label)


def blob(b):
    return hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def read_file(path, limit, uid=None, mode=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0 < s.st_size <= limit, "Invalid regular input")
        need(uid is None or s.st_uid == uid, "Input owner mismatch")
        need(mode is None or stat.S_IMODE(s.st_mode) == mode, "Input mode mismatch")
        b = f.read(limit + 1)
        t = os.fstat(f.fileno())
        fp = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
        need(len(b) == s.st_size and fp(s) == fp(t) == fp(path.lstat()), "Input changed during read")
        return b


def load(path, pin, uid, limit=65536):
    b = read_file(path, limit, uid)
    need(blob(b) == pin, "Pinned Python source mismatch")
    m = types.ModuleType("ccpc_pinned")
    m.__file__ = str(path)
    exec(compile(b, str(path), "exec"), m.__dict__)
    return m


def private_dir(path, uid):
    s = path.lstat()
    need(path.resolve() == path and stat.S_ISDIR(s.st_mode)
         and s.st_uid == uid and stat.S_IMODE(s.st_mode) == 0o700, "Unsafe private directory")


def write_new(path, b):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ciphertext(b):
    need(len(b) == CIPHER_SIZE and sha(b) == CIPHER_SHA and b.startswith(b"Salted__"),
         "Ciphertext receipt mismatch")


def media_args(path):
    return ["-drive", "file=" + str(path) + ",format=raw,if=none,readonly=on,id=ccpc7c05",
            "-device", "virtio-blk-pci,bus=pcie.0,addr=0x4,drive=ccpc7c05,id=ccpc7c05_disk,serial=" + SERIAL_ID]


def new_args(old):
    a = list(old)
    for name in ("serial.sock", "qmp.sock"):
        before = "unix:" + str(OLD_RUNTIME / name) + ",server=on,wait=off"
        need(a.count(before) == 1, "Original socket argument mismatch")
        a[a.index(before)] = "unix:" + str(NEW / name) + ",server=on,wait=off"
    need(a.count("-nic") == 1 and a[a.index("-nic")+1] == "none", "Network isolation mismatch")
    return a + media_args(ISO)


def host_guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.getuid() == os.geteuid() == 1000
         and socket.gethostname().split(".")[0] == "ccpcerpserver", "Wrong DEVELOPMENT identity")
    os.umask(0o077)
    private_dir(RELAY, 1000)
    return load(CONTROL, CONTROL_BLOB, 1000)


class QMP:
    def __init__(self, path, pid):
        s = path.lstat()
        need(path.resolve() == path and stat.S_ISSOCK(s.st_mode) and s.st_uid == 1000,
             "QMP socket identity mismatch")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.settimeout(8)
            self.sock.connect(str(path))
            p, u, _ = struct.unpack("3i", self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            need((p, u) == (pid, 1000), "QMP peer identity mismatch")
            self.f = self.sock.makefile("rwb")
            self.events = []
            need("QMP" in self.read(), "Missing QMP greeting")
            self.call("qmp_capabilities")
        except BaseException:
            if hasattr(self, "f"):
                self.f.close()
            self.sock.close()
            raise

    def read(self):
        b = self.f.readline(1048577)
        need(0 < len(b) <= 1048576 and b.endswith(b"\n"), "Incomplete QMP response")
        return json.loads(b)

    def call(self, name):
        self.f.write(json.dumps({"execute": name, "id": name}).encode() + b"\r\n")
        self.f.flush()
        for _ in range(100):
            v = self.read()
            if "event" in v:
                self.events.append(v)
            elif v.get("id") == name:
                need("return" in v and "error" not in v, "QMP command rejected: " + name)
                return v["return"]
            else:
                raise RuntimeError("Unexpected QMP response")
        raise RuntimeError("Missing QMP response")

    def disks(self):
        b = self.call("query-block")
        need(all("inserted" in x for x in b), "Unexpected empty drive")
        pairs = [(x["device"], x["inserted"]["ro"]) for x in b]
        need(len(dict(pairs)) == len(pairs), "Duplicate QMP disk identity")
        return dict(pairs)

    def shutdown(self):
        self.call("system_powerdown")
        self.sock.settimeout(180)
        end = time.monotonic() + 180
        while time.monotonic() < end:
            if self.events:
                v = self.events.pop(0)
            else:
                self.sock.settimeout(max(0.1, end - time.monotonic()))
                v = self.read()
            if v.get("event") == "SHUTDOWN":
                d = v.get("data", {})
                need(d.get("guest") is True and d.get("reason") == "guest-shutdown",
                     "Not a verified graceful guest shutdown")
                return
        raise RuntimeError("Graceful shutdown event timed out")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.f.close()
        self.sock.close()


def running(pid):
    p = Path("/proc") / str(pid) / "stat"
    try:
        return p.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def disk_exclusive(disk):
    for p in Path("/proc").iterdir():
        if not p.name.isdecimal():
            continue
        try:
            a = (p / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if a and b"qemu-system" in a[0] and any(str(disk).encode() in x for x in a):
            raise RuntimeError("Existing QEMU still references recovery overlay")


def await_socket(proc, path):
    end = time.monotonic() + 15
    while time.monotonic() < end:
        need(proc.poll() is None, "QEMU exited; preserve private log")
        if path.is_socket():
            return
        time.sleep(.1)
    raise RuntimeError("QEMU socket startup timeout")


def synthetic(qemu):
    # Same machine family, bus/slot, read-only block device, no actual recovery disk.
    fixture = NEW / "synthetic.raw"
    write_new(fixture, bytes(4096))
    q = NEW / "test.sock"
    a = [qemu, "-name", "ccpc7c05-synthetic", "-no-user-config", "-nodefaults",
         "-machine", "q35,accel=tcg", "-m", "128", "-S", "-nic", "none",
         "-display", "none", "-serial", "none", "-monitor", "none",
         "-qmp", "unix:" + str(q) + ",server=on,wait=off"] + media_args(fixture)
    with (NEW / "synthetic.log").open("xb") as log:
        p = subprocess.Popen(a, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        try:
            await_socket(p, q)
            with QMP(q, p.pid) as m:
                need(m.disks() == {"ccpc7c05": True}, "Synthetic read-only media mismatch")
                m.call("quit")
            need(p.wait(timeout=10) == 0, "Synthetic QEMU exit mismatch")
        finally:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)
    print("PASS: Actual local QEMU synthetic read-only media", flush=True)


def prepare_iso():
    ciphertext(read_file(CIPHER, CIPHER_SIZE, 1000, 0o600))
    # Exclusive copies in a private directory; no backup data printed.
    staged = NEW / "managed-backup.enc"
    write_new(staged, read_file(CIPHER, CIPHER_SIZE, 1000, 0o600))
    ciphertext(read_file(staged, CIPHER_SIZE, 1000, 0o600))
    src = NEW / "restore_media.py"
    write_new(src, read_file(Path(__file__).absolute(), 65536, 1000))
    tool = shutil.which("genisoimage") or shutil.which("mkisofs")
    need(tool is not None, "Existing ISO builder unavailable")
    subprocess.run([tool, "-quiet", "-R", "-J", "-V", "CCPC7C05",
                    "-o", str(ISO), "-graft-points",
                    "managed-backup.enc=" + str(staged), "restore_media.py=" + str(src)],
                   check=True, timeout=30)
    os.chmod(ISO, 0o400)
    ciphertext(read_file(staged, CIPHER_SIZE, 1000, 0o600))
    image = read_file(ISO, 8*1024*1024, 1000, 0o400)
    # ISO is independently verified in the guest before decryption.
    need(image[32769:32774] == b"CD001", "ISO signature mismatch")
    # Ensure the exact source and ciphertext are present in the actual ISO bytes
    # before shutdown. Guest still verifies extracted bytes independently.
    need(image.count(staged.read_bytes()) == 1 and image.count(src.read_bytes()) == 1,
         "ISO does not contain exact staged input bytes")
    write_new(NEW / "media-receipt.json",
              json.dumps({"iso_sha256": sha(image), "source_blob": blob(src.read_bytes()),
                          "cipher_sha256": CIPHER_SHA, "cipher_bytes": CIPHER_SIZE}).encode())
    print("PASS: Private read-only encrypted ISO prepared", flush=True)


def adapt(c):
    a = new_args(c.qemu_args())
    c.RUNTIME = NEW
    c.PID_FILE = NEW / "vm.pid"
    c.SERIAL = NEW / "serial.sock"
    c.QMP = NEW / "qmp.sock"
    c.qemu_args = lambda: a
    return c


def verified_executable(pid):
    # Root read-only operator probe established the running executable path.
    # Do not elevate QEMU or relax procfs/ptrace restrictions.
    expected = Path("/usr/bin/qemu-system-x86_64")
    need(pid == OLD_PID, "Wrong enrolled QEMU PID")
    s = expected.lstat()
    need(expected.resolve() == expected and stat.S_ISREG(s.st_mode)
         and s.st_uid == 0 and not s.st_mode & 0o022
         and os.access(expected, os.X_OK), "Unsafe installed QEMU executable")
    try:
        live = (Path("/proc") / str(pid) / "exe").resolve(strict=True)
    except PermissionError:
        # The pinned controller already checks the exact live argv and UID.
        # Require an independent privileged read-only path/inode comparison.
        print("INFO: Restricted procfs executable; verifying read-only with sudo", flush=True)
        subprocess.run(["sudo", "/usr/bin/test", "/proc/" + str(pid) + "/exe",
                        "-ef", str(expected)], check=True, timeout=120)
    else:
        need(live == expected, "Running QEMU executable mismatch")
    need(os.access("/dev/kvm", os.R_OK | os.W_OK), "KVM access unavailable")
    return str(expected)


def restart(approval):
    need(approval == APPROVAL, "Exact restart approval required")
    c = host_guard()
    c.status()
    need(c.guest_pid() == OLD_PID, "Original enrolled PID changed")
    original = c.qemu_args()
    a = new_args(original)
    # Verify all three original disks and paths before touching the running guest.
    for p in (c.DISK, c.SEED, c.MEDIA):
        need(p.resolve() == p and p.is_file() and p.stat().st_uid == 1000
             and stat.S_IMODE(p.stat().st_mode) == 0o600, "Original disk identity mismatch")
    need(not os.path.lexists(NEW), "Prior media attempt exists; preserve")
    qemu = verified_executable(OLD_PID)
    NEW.mkdir(mode=0o700)
    private_dir(NEW, 1000)
    write_new(NEW / "original-argv.json", json.dumps(original).encode())
    write_new(NEW / "new-argv.json", json.dumps(a).encode())
    prepare_iso()
    synthetic(qemu)
    c.status()
    need(c.guest_pid() == OLD_PID, "Original PID changed during preparation")
    with QMP(c.QMP, OLD_PID) as m:
        need(m.call("query-status")["running"] is True, "Original guest not running")
        need(m.disks() == BASE_DISKS, "Original disk set changed")
        write_new(NEW / "shutdown-attempted", b"approved\n")
        print("BEGIN: Graceful shutdown of exact offline RECOVERY VM", flush=True)
        m.shutdown()
    end = time.monotonic() + 30
    while running(OLD_PID) and time.monotonic() < end:
        time.sleep(.2)
    need(not running(OLD_PID), "Original QEMU has not exited; no force")
    disk_exclusive(c.DISK)
    write_new(NEW / "guest-shutdown-confirmed", b"guest-shutdown\n")
    print("PASS: Graceful guest shutdown; original disks retained", flush=True)
    need(sha(read_file(ISO, 8*1024*1024, 1000, 0o400))
         == json.loads((NEW / "media-receipt.json").read_text())["iso_sha256"], "ISO changed")
    write_new(NEW / "launch-attempted", b"approved\n")
    with (NEW / "qemu-output.log").open("xb") as log:
        p = subprocess.Popen([qemu] + a[1:], cwd=str(NEW), stdin=subprocess.DEVNULL,
                             stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=True, close_fds=True)
    write_new(NEW / "vm.pid", (str(p.pid) + "\n").encode())
    await_socket(p, NEW / "qmp.sock")
    c = adapt(c)
    c.status()
    with QMP(c.QMP, p.pid) as m:
        need(m.call("query-status")["running"] is True, "New guest not running")
        need(m.disks() == dict(BASE_DISKS, ccpc7c05=True), "New disk set mismatch")
    write_new(NEW / "relaunch-confirmed", b"same original disks; additional read-only ISO\n")
    print("PASS: Recovery relaunched with original disks and read-only encrypted media", flush=True)
    print("HOLD: Guest boot and decryption pending; no restore", flush=True)


def guest():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid() == 0
         and os.environ.get("SUDO_USER") == "ccpc-restore", "Wrong guest privilege")
    d = load(GUEST_SOURCE, DELIVERY_BLOB, pwd.getpwnam("ccpc-restore").pw_uid)
    d.guest_guard()
    need(DEVICE.is_symlink() and DEVICE.resolve().is_block_device(), "Exact media serial not present")
    dev = DEVICE.stat().st_rdev
    sysdev = Path("/sys/dev/block") / ("%d:%d" % (os.major(dev), os.minor(dev)))
    need((sysdev / "ro").read_text().strip() == "1", "Media is not read-only")
    r = json.loads(subprocess.check_output(["findmnt", "-J", "-M", str(MOUNT),
                                             "-o", "SOURCE,FSTYPE,OPTIONS"], timeout=10))
    fs = r["filesystems"]
    need(len(fs) == 1 and fs[0]["fstype"] == "iso9660"
         and Path(fs[0]["source"]).stat().st_rdev == dev
         and {"ro", "nosuid", "nodev", "noexec"} <= set(fs[0]["options"].split(",")),
         "Unexpected media mount")
    need(not os.path.lexists(GUEST_OUT), "Prior media receipt exists; preserve")
    b = read_file(MOUNT / "managed-backup.enc", CIPHER_SIZE)
    ciphertext(b)
    print("PASS: Exact encrypted media receipt verified", flush=True)
    plain = d.crypt(b, d.passphrase(), True)
    d.exact_plain(plain)
    d.guest_guard()
    GUEST_OUT.mkdir(mode=0o700)
    d.private(GUEST_OUT)
    d.write_private(GUEST_OUT / "managed-backup.enc", b)
    d.write_private(GUEST_OUT / "managed-backup.tar", plain)
    ciphertext(d.read_private(GUEST_OUT / "managed-backup.enc", CIPHER_SIZE))
    d.exact_plain(d.read_private(GUEST_OUT / "managed-backup.tar", d.SIZE))
    print("PASS: Offline guest plaintext matches independently pinned original receipt", flush=True)
    print("GUEST:", GUEST_OUT / "managed-backup.tar")
    print("HOLD: No database import or restore")


def main():
    need(len(sys.argv) in (2, 3), "Usage: restart APPROVAL | status | console | guest")
    mode = sys.argv[1]
    if mode == "restart":
        need(len(sys.argv) == 3, "Approval missing")
        restart(sys.argv[2])
    elif mode == "guest":
        need(len(sys.argv) == 2, "Unexpected guest arguments")
        guest()
    elif mode in ("console", "status"):
        need(len(sys.argv) == 2, "Unexpected arguments")
        c = adapt(host_guard())
        private_dir(NEW, 1000)
        need((NEW / "relaunch-confirmed").is_file(), "No verified relaunch receipt")
        if mode == "console":
            c.console()
        else:
            c.status()
            with QMP(c.QMP, c.guest_pid()) as m:
                need(m.disks() == dict(BASE_DISKS, ccpc7c05=True), "New disk set mismatch")
    else:
        raise RuntimeError("Unknown mode")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        # Messages are fixed, nonsecret stage labels; do not print raw exceptions/data.
        print("STOP:", str(exc), flush=True)
        print("HOLD: Preserve runtime, media and receipts; no blind retry", flush=True)
        sys.exit(1)
    except (Exception, KeyboardInterrupt) as exc:
        print("STOP:", type(exc).__name__, flush=True)
        print("HOLD: Preserve runtime, media and receipts; no blind retry", flush=True)
        sys.exit(1)
