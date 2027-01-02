#!/usr/bin/env python3
"""Boot the existing stopped offline recovery VM with fresh read-only media.

No live DB or Docker mutations on the host, no old disk recreation, no
networking, no shutdown/kill, no restore. Preserve old runtime and media.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import time
import types

RUN="4a049a62e9424365bd3103e6f43c3ff7"
CIPHER_SHA="f6161f1293fb9f5e42353c4b41235161c2b7937ca45226eed5d7defd91b34cc1"
CIPHER_SIZE=1259552
CONTROL=Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
CONTROL_BLOB="ba3b96a10dbe22b56f5777da8fb06bbbd671ede6"
MEDIA_BLOB="ee0564d8e5b9fb83863825c2a7add911d4c18977"
EXPORT_BLOB="0fda0c24b737bdfaeb2964e399f81cf52089167c"
BASE=Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202")
OLD=BASE/"runtime-media-7c05"
NEW=BASE/"runtime-equipment-4a049a62"
ISO=NEW/"encrypted-backup.iso"
RELAY=Path("/home/gani/.ccpc-managed-transfer-"+RUN)
SERIAL_ID="CCPCEQUIP4A049A62"
DEVICE=Path("/dev/disk/by-id/virtio-"+SERIAL_ID)
MOUNT=Path("/mnt/ccpc-equipment-recovery")
GUEST_OUT=Path("/var/lib/ccpc-recovery-managed-"+RUN+"-media")
APPROVAL="owner-approved-equipment-isolated-recovery-2026-12-28"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def read(path,limit,uid=None,mode=None):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=limit,"Invalid regular input")
        need(uid is None or st.st_uid==uid,"Wrong file owner")
        need(mode is None or stat.S_IMODE(st.st_mode)==mode,"Wrong file mode")
        b=f.read(limit+1)
        fp=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
        need(len(b)==st.st_size and fp(st)==fp(os.fstat(f.fileno()))==fp(path.lstat()),"File changed")
    return b

def load(path,pin,uid=None):
    b=read(path,65536,uid)
    need(blob(b)==pin,"Pinned source mismatch")
    m=types.ModuleType("equipment_pinned")
    m.__file__=str(path)
    exec(compile(b,str(path),"exec"),m.__dict__)
    return m

def private(path,uid):
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISDIR(st.st_mode) and st.st_uid==uid
         and stat.S_IMODE(st.st_mode)==0o700,"Unsafe private directory")

def write(path,b):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(b)
        f.flush()
        os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def ciphertext(b):
    need(len(b)==CIPHER_SIZE and sha(b)==CIPHER_SHA and b.startswith(b"Salted__"),"Ciphertext mismatch")

def media_args():
    return ["-drive","file="+str(ISO)+",format=raw,if=none,readonly=on,id=ccpcequip",
            "-device","virtio-blk-pci,bus=pcie.0,addr=0x4,drive=ccpcequip,id=ccpcequip_disk,serial="+SERIAL_ID]

def controller():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()==1000
         and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong DEVELOPMENT host/operator")
    os.umask(0o077)
    c=load(CONTROL,CONTROL_BLOB,1000)
    c.check_identity()
    need(c.CLONE==BASE,"Unexpected existing recovery clone")
    c.RUNTIME=NEW
    c.PID_FILE=NEW/"vm.pid"
    c.SERIAL=NEW/"serial.sock"
    c.QMP=NEW/"qmp.sock"
    a=c.qemu_args()+media_args()
    c.qemu_args=lambda:a
    return c

def stopped(c):
    # No PID file is authority for a stopped guest; check live argv and
    # rely on QEMU's normal exclusive image locks (never bypass them).
    for p in Path("/proc").iterdir():
        if not p.name.isdecimal():
            continue
        try:
            a=(p/"cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError,ProcessLookupError,PermissionError):
            continue
        if a and b"qemu-system" in a[0]:
            need(not any(str(c.DISK).encode() in x or c.VM_NAME.encode()==x for x in a),
                 "Recovery VM already running; inspect only")
    for p,back in ((c.DISK,c.BASELINE_DISK),(c.BASELINE_DISK,c.ORIGINAL_DISK),(c.ORIGINAL_DISK,c.ORIGINAL_IMAGE)):
        need(p.resolve()==p,"Unexpected disk path")
        c.correct_file(p,False,0o600)
        info=json.loads(subprocess.check_output(["qemu-img","info","--output=json",str(p)],timeout=20))
        need(info.get("format")=="qcow2" and info.get("virtual-size")==c.VIRTUAL_SIZE
             and info.get("backing-filename")==str(back)
             and info.get("format-specific",{}).get("data",{}).get("corrupt") is False,
             "Recovery disk chain mismatch")
    c.correct_file(c.ORIGINAL_IMAGE,False,0o400)
    for p in (c.SEED,c.MEDIA):
        need(p.resolve()==p,"Unexpected original media path")
        c.correct_file(p,False,0o600)
    private(OLD,1000)
    need((OLD/"relaunch-confirmed").is_file(),"Previous recovery receipt missing")

def start(media_source,export_source):
    c=controller()
    m=load(media_source,MEDIA_BLOB,1000)
    load(export_source,EXPORT_BLOB,1000)
    private(RELAY,1000)
    b=read(RELAY/"managed-backup.enc",CIPHER_SIZE,1000,0o600)
    ciphertext(b)
    stopped(c)
    need(not os.path.lexists(NEW),"Prior new runtime exists; inspect only")
    need(os.access("/dev/kvm",os.R_OK|os.W_OK),"KVM access unavailable; use existing sg kvm access")
    mem=next(int(x.split()[1]) for x in Path("/proc/meminfo").read_text().splitlines() if x.startswith("MemAvailable:"))
    need(mem>=12*1024**2 and shutil.disk_usage(BASE).free>=10*1024**3,"Insufficient recovery capacity")
    before=c.dev_container()
    qemu=Path("/usr/bin/qemu-system-x86_64")
    st=qemu.stat()
    need(qemu.resolve()==qemu and stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,"Unsafe QEMU executable")
    tool=shutil.which("genisoimage") or shutil.which("mkisofs")
    need(tool is not None,"Existing ISO tool missing")
    NEW.mkdir(mode=0o700)
    private(NEW,1000)
    for name,data in (("managed-backup.enc",b),("equipment_media.py",read(Path(__file__).absolute(),65536,1000)),
                      ("export.py",read(export_source,65536,1000))):
        write(NEW/name,data)
    subprocess.run([tool,"-quiet","-R","-J","-V","CCPCEQUIP4A049A62","-o",str(ISO),"-graft-points",
                    *[n+"="+str(NEW/n) for n in ("managed-backup.enc","equipment_media.py","export.py")]],
                   check=True,timeout=60)
    os.chmod(ISO,0o400)
    image=read(ISO,8*1024*1024,1000,0o400)
    need(image[32769:32774]==b"CD001" and all(image.count((NEW/n).read_bytes())==1
         for n in ("managed-backup.enc","equipment_media.py","export.py")),"ISO payload mismatch")
    write(NEW/"media-receipt.json",json.dumps({"iso_sha256":sha(image),"cipher_sha256":CIPHER_SHA,
         "source_blob":blob((NEW/"equipment_media.py").read_bytes())},sort_keys=True).encode())
    # Reuse actual QEMU synthetic read-only media test from prior reviewed code.
    m.NEW=NEW
    m.media_args=lambda path:["-drive","file="+str(path)+",format=raw,if=none,readonly=on,id=ccpc7c05",
        "-device","virtio-blk-pci,bus=pcie.0,addr=0x4,drive=ccpc7c05,id=ccpc7c05_disk,serial="+SERIAL_ID]
    m.synthetic(str(qemu))
    stopped(c)
    need(c.dev_container()==before and sha(read(ISO,8*1024*1024,1000,0o400))==sha(image),"Prelaunch identity changed")
    write(NEW/"launch-attempted",b"approved offline recovery only\n")
    with (NEW/"qemu-output.log").open("xb") as log:
        proc=subprocess.Popen([str(qemu)]+c.qemu_args()[1:],cwd=str(NEW),stdin=subprocess.DEVNULL,
                             stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
    write(c.PID_FILE,(str(proc.pid)+"\n").encode())
    m.await_socket(proc,c.QMP)
    m.await_socket(proc,c.SERIAL)
    c.status()
    with m.QMP(c.QMP,proc.pid) as q:
        need(q.call("query-status")["running"] is True and q.disks()==
             {"virtio0":False,"virtio1":True,"virtio2":True,"ccpcequip":True},"New disk inventory mismatch")
    need(c.dev_container()==before,"Live DEVELOPMENT identity changed")
    write(NEW/"relaunch-confirmed",b"original disk; fresh read-only media; network none\n")
    print("PASS: Existing offline recovery VM launched; live DEVELOPMENT unchanged",flush=True)
    print("HOLD: Guest boot/decryption and restore pending",flush=True)

def guest_guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpc-restore"
         and socket.gethostname().split(".")[0]=="ccpc-recovery"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip()=="CCPC-PROD-REHEARSAL-20261202","Wrong recovery guest")
    for f in ("-4","-6"):
        need(not json.loads(subprocess.check_output(["ip",f,"-j","route","show","default"],timeout=10)),"Default route exists")
    bridges={"br-ccpclife","br-ccpc7c06","docker0"}
    links=json.loads(subprocess.check_output(["ip","-j","-d","link","show"],timeout=10))
    need({x["ifname"] for x in links}=={p.name for p in Path("/sys/class/net").iterdir()},"Interface inventory changed")
    for l in links:
        n=l["ifname"];k=l.get("linkinfo",{}).get("info_kind")
        need(n=="lo" or (n in bridges and k=="bridge") or
             (k=="veth" and (Path("/sys/class/net")/n/"master").resolve().name in bridges),"Unexpected guest interface")

def guest():
    os.umask(0o077)
    guest_guard()
    need(DEVICE.is_symlink() and DEVICE.resolve().is_block_device(),"Exact media serial missing")
    dev=DEVICE.stat().st_rdev
    need((Path("/sys/dev/block")/("%d:%d"%(os.major(dev),os.minor(dev)))/"ro").read_text().strip()=="1","Media not read-only")
    fs=json.loads(subprocess.check_output(["findmnt","-J","-M",str(MOUNT),"-o","SOURCE,FSTYPE,OPTIONS"],timeout=10))["filesystems"]
    need(len(fs)==1 and fs[0]["fstype"]=="iso9660" and Path(fs[0]["source"]).stat().st_rdev==dev
         and {"ro","nosuid","nodev","noexec"}<=set(fs[0]["options"].split(",")),"Unexpected media mount")
    need(not os.path.lexists(GUEST_OUT),"Prior guest input exists; preserve")
    d=load(MOUNT/"export.py",EXPORT_BLOB)
    b=read(MOUNT/"managed-backup.enc",CIPHER_SIZE)
    ciphertext(b)
    print("PASS: Exact encrypted read-only media",flush=True)
    plain=d.crypt(b,d.passphrase(),True)
    d.exact_plain(plain)
    guest_guard()
    GUEST_OUT.mkdir(mode=0o700)
    d.private(GUEST_OUT)
    d.write_private(GUEST_OUT/"managed-backup.enc",b)
    d.write_private(GUEST_OUT/"managed-backup.tar",plain)
    ciphertext(d.read_private(GUEST_OUT/"managed-backup.enc",CIPHER_SIZE))
    d.exact_plain(d.read_private(GUEST_OUT/"managed-backup.tar",d.SIZE))
    print("PASS: Offline guest plaintext matches original archive receipt",flush=True)
    print("HOLD: No database restore yet",flush=True)

def main():
    a=sys.argv[1:]
    if len(a)==4 and a[0]=="start" and a[3]==APPROVAL:
        start(Path(a[1]),Path(a[2]))
    elif a in (["status"],["console"]):
        c=controller()
        private(NEW,1000)
        need((NEW/"relaunch-confirmed").is_file(),"No verified relaunch receipt")
        if a[0]=="console":
            c.console()
        else:
            c.status()
    elif a==["guest"]:
        guest()
    else:
        raise RuntimeError("Invalid mode or approval")

if __name__=="__main__":
    try:
        main()
    except Exception as e:
        print("STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,flush=True)
        print("HOLD: Preserve existing VM, media and partial state; no blind retry",flush=True)
        sys.exit(1)
