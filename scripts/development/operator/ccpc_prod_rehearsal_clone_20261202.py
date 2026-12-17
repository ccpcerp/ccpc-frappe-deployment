#!/usr/bin/env python3
"""One-shot dedicated production rehearsal clone. No network, restore or live DB access."""
from __future__ import annotations

import grp
import hashlib
import json
import os
import re
from pathlib import Path
import selectors
import shutil
import socket
import stat
import subprocess
import sys
import termios
import time
import tty

HOST = "ccpcerpserver"
UID = 1000
BASE = Path("/home/gani/ccpc-restore-labs")
STAGE = BASE / "ccpc-dev-restore-lab-20261123"
ORIGINAL_IMAGE = STAGE / "ubuntu-24.04-server-cloudimg-amd64.img"
ORIGINAL_DISK = STAGE / "ccpc-dev-restore-lab-20261123.qcow2"
LAB = BASE / "ccpc-dev-recovery-baseline-20261123"
BASELINE_DISK = LAB / "ubuntu-recovery-baseline.qcow2"

CLONE = BASE / "ccpc-prod-rehearsal-20261202"
DISK = CLONE / "recovery-clone.qcow2"
SEED = LAB / "cloud-init-seed.iso"
MEDIA = CLONE / "production-rehearsal.iso"
RUNTIME = CLONE / "runtime"
PID_FILE = RUNTIME / "vm.pid"
SERIAL = RUNTIME / "serial.sock"
QMP = RUNTIME / "qmp.sock"
STDERR_LOG = RUNTIME / "qemu-output.log"
VM_NAME = "ccpc-prod-rehearsal-20261202"
SERIAL_ID = "CCPC-PROD-REHEARSAL-20261202"
IMAGE_SHA = "04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94"
VIRTUAL_SIZE = 60 * 1024**3
CANDIDATE = BASE / "ccpc-prod-candidate-media-20261202-TOen4oZT/candidate-image.tar.gz"
BACKUP = BASE / "ccpc-prod-backup-media-20261202-frbrP7Ag/production-backup.tar"
INPUTS = {
    CANDIDATE: "67d1488126e878a996dcfb79cf237737c78fa8fa8750785ab3c8047a7ad8eebe",
    BACKUP: "d36f638d2567999658386b36b5f37155e190095e9c8efc6de3abaf2c55628e35",
}
DEV_CONTROL = Path("/home/gani/ccpc-reviewed-scripts/ccpc_dev_recovery_clone01_dec01_control_20261201.py")
DEV_DISK = BASE / "ccpc-dev-recovery-clone-01-20261124/recovery-clone.qcow2"
DEV_CONTAINER = "frappe_docker_devcontainer-frappe-1"

def stop(reason: str) -> None:
    raise RuntimeError(reason)


def check_identity() -> None:
    if socket.gethostname().split(".")[0] != HOST or os.getuid() != UID or os.geteuid() != UID:
        stop("reviewed DEVELOPMENT host normal gani user only, never sudo")


def correct_file(path: Path, directory: bool, mode: int) -> None:
    metadata = path.lstat()
    kind = stat.S_ISDIR(metadata.st_mode) if directory else stat.S_ISREG(metadata.st_mode)
    if not kind or metadata.st_uid != UID or stat.S_IMODE(metadata.st_mode) != mode:
        stop("identity, type, or permissions mismatch for " + path.name)


def digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as inp:
        for block in iter(lambda: inp.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def read_only(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode:
        stop("read-only subprocess failed: " + Path(argv[0]).name)
    return result.stdout.strip()


def disk_info(path: Path) -> dict:
    return json.loads(read_only(["qemu-img", "info", "--output=json", str(path)]))


def is_matching_qemu(pid: int) -> bool:
    process = Path(f"/proc/{pid}")
    try:
        argv = [a.decode("utf-8", "replace") for a in
                (process / "cmdline").read_bytes().split(b"\0") if a]
        return (process.stat().st_uid == UID and argv and
                Path(argv[0]).name == "qemu-system-x86_64" and
                VM_NAME in argv and any(str(DISK) in x for x in argv))
    except (OSError, FileNotFoundError, PermissionError, ProcessLookupError):
        return False



def dev_status():
    if read_only(["git","hash-object",str(DEV_CONTROL)]) != "5433fe9905179d3abf11df99b74967e6c7de6e6c":
        stop("existing DEV controller identity mismatch")
    result = read_only([sys.executable,"-B",str(DEV_CONTROL),"--status"])
    if "RUNNING; PID:" not in result or "QEMU NETWORK: NONE" not in result:
        stop("existing DEV guest status changed; review")
    pid = int(re.search(r"RUNNING; PID: (\d+)",result).group(1))
    return pid

def dev_container():
    info = read_only(["docker","inspect","--format","{{.Id}} {{.State.StartedAt}} {{.State.Running}}",DEV_CONTAINER])
    if not info.endswith(" true"):
        stop("live DEVELOPMENT container not running")
    return info

def preflight_start():
    check_identity()
    if grp.getgrnam("kvm").gr_gid not in (os.getegid(), *os.getgroups()) or not os.access("/dev/kvm",os.R_OK|os.W_OK):
        stop("use sg kvm for --start")
    for folder in (BASE,STAGE,LAB,CANDIDATE.parent,BACKUP.parent):
        correct_file(folder,True,0o700)
    for p,mode in ((ORIGINAL_IMAGE,0o400),(ORIGINAL_DISK,0o600),(BASELINE_DISK,0o600),(SEED,0o600),(CANDIDATE,0o600),(BACKUP,0o600)):
        correct_file(p,False,mode)
    if CLONE.exists() or CLONE.is_symlink():
        stop("one-shot clone directory already exists; preserve and inspect")
    if shutil.disk_usage(BASE).free < 80*1024**3:
        stop("less than 80 GiB host storage available")
    available = next(int(x.split()[1]) for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable:"))
    if available < 12*1024**2:
        stop("less than 12 GiB available RAM")
    old_pid = dev_status()
    before = dev_container()
    # Only the independently verified existing DEV clone may refer to this backing chain.
    for p in Path("/proc").iterdir():
        if not p.name.isdecimal():
            continue
        try:
            argv = (p/"cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argv and b"qemu-system" in argv[0]:
            if int(p.name) == old_pid:
                if not any(str(DEV_DISK).encode() in a for a in argv):
                    stop("existing DEV disk mismatch")
                continue
            if any(str(d).encode() in a for a in argv for d in (ORIGINAL_IMAGE,ORIGINAL_DISK,BASELINE_DISK,DISK)):
                stop("another QEMU uses recovery chain; review")
    for p,back in ((ORIGINAL_DISK,ORIGINAL_IMAGE),(BASELINE_DISK,ORIGINAL_DISK)):
        info = disk_info(p)
        if info.get("format")!="qcow2" or info.get("virtual-size")!=VIRTUAL_SIZE or info.get("backing-filename")!=str(back) or info.get("format-specific",{}).get("data",{}).get("corrupt") is not False:
            stop("baseline backing chain metadata mismatch")
    if digest(ORIGINAL_IMAGE)!=IMAGE_SHA:
        stop("original Ubuntu image checksum mismatch")
    for p,h in INPUTS.items():
        if digest(p)!=h:
            stop("source archive checksum mismatch: "+p.name)
    print("PASS: Existing DEV clone, live DEV identity, capacity, baseline and both input archives verified",flush=True)
    return old_pid,before

def qemu_args():
    return ["qemu-system-x86_64","-name",VM_NAME,"-no-user-config","-nodefaults",
            "-machine","q35,accel=kvm","-cpu","host","-smp","4","-m","8192",
            "-smbios","type=1,serial="+SERIAL_ID,
            "-drive",f"file={DISK},format=qcow2,if=virtio",
            "-drive",f"file={SEED},format=raw,if=virtio,readonly=on",
            "-drive",f"file={MEDIA},format=raw,if=virtio,readonly=on",
            "-boot","order=c,menu=off","-nic","none","-display","none",
            "-serial",f"unix:{SERIAL},server=on,wait=off",
            "-qmp",f"unix:{QMP},server=on,wait=off","-monitor","none","-no-reboot"]

def start():
    os.umask(0o077)
    old_pid,before=preflight_start()
    iso_tool=shutil.which("genisoimage") or shutil.which("mkisofs")
    if not iso_tool:
        stop("existing ISO creation tool not found; no package installation")
    CLONE.mkdir(mode=0o700)
    receipt=CLONE/"SHA256SUMS"
    receipt.write_text("".join(f"{h}  {p.name}\n" for p,h in INPUTS.items()),encoding="ascii")
    subprocess.run([iso_tool,"-quiet","-R","-J","-V","CCPCPROD26DEC02","-o",str(MEDIA),"-graft-points",
                    *[f"{p.name}={p}" for p in INPUTS],f"SHA256SUMS={receipt}"],check=True)
    correct_file(MEDIA,False,0o600)
    for p,h in INPUTS.items():
        if digest(p)!=h:
            stop("source archive changed during ISO creation")
    (CLONE/"iso.sha256").write_text(digest(MEDIA)+"  "+MEDIA.name+"\n",encoding="ascii")
    subprocess.run(["qemu-img","create","-f","qcow2","-F","qcow2","-b",str(BASELINE_DISK),str(DISK)],check=True)
    os.chmod(DISK,0o600)
    info=disk_info(DISK)
    if info.get("backing-filename")!=str(BASELINE_DISK) or info.get("virtual-size")!=VIRTUAL_SIZE or info.get("format")!="qcow2":
        stop("new overlay metadata mismatch")
    if dev_status()!=old_pid or dev_container()!=before:
        stop("existing DEV identity changed; no launch")
    RUNTIME.mkdir(mode=0o700)
    with os.fdopen(os.open(STDERR_LOG,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600),"wb",buffering=0) as log:
        proc=subprocess.Popen(qemu_args(),cwd=str(RUNTIME),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
    PID_FILE.write_text(str(proc.pid)+"\n",encoding="ascii")
    for _ in range(100):
        if proc.poll() is not None:
            stop("new QEMU exited; preserve private log")
        if SERIAL.is_socket() and QMP.is_socket():
            break
        time.sleep(0.1)
    else:
        stop("new guest socket timeout; inspect exact guest before retry")
    status()
    if dev_status()!=old_pid or dev_container()!=before:
        stop("existing DEV identity changed; review without retry")
    print("PASS: Existing DEVELOPMENT recovery guest and live container unchanged")
    print("PASS: Dedicated offline production rehearsal VM launched")
    print("HOLD: Guest boot, media verification and image loading pending; no restore")

def guest_pid():
    correct_file(RUNTIME,True,0o700)
    correct_file(PID_FILE,False,0o600)
    pid=int(PID_FILE.read_text().strip())
    if pid<=1:
        stop("invalid PID")
    return pid

def status():
    check_identity()
    pid=guest_pid()
    if not is_matching_qemu(pid):
        stop("dedicated rehearsal guest not running; review without retry")
    argv=[v.decode() for v in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if v]
    if argv[1:]!=qemu_args()[1:]:
        stop("QEMU argv mismatch")
    print("PASS: Dedicated PRODUCTION rehearsal QEMU PID:",pid)
    print("PASS: Network NONE; read-only seed and production ISO; no host shares")
    print("Guest identity:",SERIAL_ID)

def console() -> None:
    status()
    if not SERIAL.is_socket() or not sys.stdin.isatty():
        stop("serial socket unavailable or no interactive terminal")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(SERIAL))
    sock.setblocking(False)
    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    tty.setraw(fd)
    print("\r\nGUEST CONSOLE ATTACHED. Ctrl+] to detach.\r\n", end="", flush=True)
    selector = selectors.DefaultSelector()
    selector.register(sock, selectors.EVENT_READ)
    selector.register(fd, selectors.EVENT_READ)
    try:
        while True:
            for key, _ in selector.select():
                if key.fileobj == sock:
                    data = sock.recv(16384)
                    if not data:
                        return
                    os.write(sys.stdout.fileno(), data)
                else:
                    data = os.read(fd, 1024)
                    if not data:
                        return
                    if b"\x1d" in data:
                        before = data.split(b"\x1d", 1)[0]
                        if before:
                            sock.sendall(before)
                        return
                    sock.sendall(data)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, previous)
        sock.close()
        print("\nCONSOLE DETACHED; CHECK --status FOR VM STATE", flush=True)



if __name__ == "__main__":
    try:
        if len(sys.argv)!=2:
            stop("usage: --start | --status | --console")
        {"--start":start,"--status":status,"--console":console}[sys.argv[1]]()
    except (OSError,RuntimeError,ValueError,KeyError,IndexError,subprocess.CalledProcessError) as exc:
        print("STOP: "+str(exc),file=sys.stderr)
        sys.exit(1)
