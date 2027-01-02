#!/usr/bin/env python3
"""Independent offline reusable recovery VM, DEVELOPMENT only.

One running fixture at a time; new writable overlay and identity for each
cycle. No seed/backup media, host shares, networking, restore, import,
production access, automatic cleanup or automatic retry.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import socket
import stat
import struct
import subprocess
import sys
import termios
import time
import tty

HOME=Path("/home/gani")
BASE=HOME/"ccpc-restore-labs"
BASE_DIR=BASE/"ccpc-reusable-recovery-base-20270102"
DISK=BASE_DIR/"standalone-base.qcow2"
RECEIPT=BASE_DIR/"PASS.json"
RECEIPT_SHA="93cf258e64993af54fa66b1091b3222555378070f46f984125a48c8d7386d214"
PREPARE_PIN="156d205a998331c5ef4becc2db4f9ffc2633bf4d"
ROOT=BASE/"ccpc-reusable-recovery-runs"
QEMU=Path("/usr/bin/qemu-system-x86_64")
VIRTUAL=60*1024**3

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def private_bytes(p,limit):
    need(p.resolve()==p,"Unexpected private path alias")
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        a=os.fstat(f.fileno())
        need(stat.S_ISREG(a.st_mode) and a.st_uid==1000
             and stat.S_IMODE(a.st_mode)==0o600 and a.st_nlink==1
             and 0<a.st_size<=limit,"Unexpected private file")
        data=f.read(limit+1)
        b=os.fstat(f.fileno())
        need((a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns,a.st_ctime_ns)==
             (b.st_dev,b.st_ino,b.st_size,b.st_mtime_ns,b.st_ctime_ns)
             and len(data)==a.st_size,"Private file changed")
        return data

def load_helper(path):
    raw=private_bytes(path,65536)
    need(hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==PREPARE_PIN,
         "Preparation helper source pin mismatch")
    env={"__name__":"reusable_base_library","__file__":str(path)}
    exec(compile(raw,str(path),"exec"),env)
    return env

def identity():
    need(socket.gethostname().split(".")[0]=="ccpcerpserver"
         and os.getuid()==os.geteuid()==1000 and sys.flags.isolated and sys.dont_write_bytecode,
         "Normal DEVELOPMENT gani user only")

def verify_base(h):
    h["private_dir"](BASE_DIR)
    raw=private_bytes(RECEIPT,65536)
    need(hashlib.sha256(raw).hexdigest()==RECEIPT_SHA,"Base receipt digest differs")
    rec=json.loads(raw)
    need(set(rec)=={"scope","sources","output","virtual_bytes","comparison","no_vm_launched"}
         and rec["scope"]=="standalone OS/runtime baseline; not a prewrite ERPNext fixture"
         and rec["virtual_bytes"]==VIRTUAL and rec["comparison"]=="exact virtual content"
         and rec["no_vm_launched"] is True,"Unexpected base receipt")
    output=rec["output"]
    need(set(output)=={"sha256","bytes","identity"}
         and output["bytes"]==7179468800
         and type(output["sha256"]) is str and re.fullmatch("[a-f0-9]{64}",output["sha256"]),
         "Invalid base output fingerprint")
    need(h["fingerprint"](DISK,0o400,output["bytes"],output["sha256"])==output,
         "Standalone base identity differs")
    info=h["info"](DISK)
    need(info["format"]=="qcow2" and info["virtual-size"]==VIRTUAL
         and info["format-specific"]["data"]["corrupt"] is False
         and "backing-filename" not in info,"Standalone base structure differs")
    return output

def run_dir(run_id):
    need(re.fullmatch("[a-z0-9]{8,16}",run_id) is not None,"Run ID must be 8-16 lowercase letters/digits")
    return ROOT/run_id

def qemu_args(directory):
    return [str(QEMU),"-name","ccpc-test-"+directory.name,"-no-user-config","-nodefaults",
            "-machine","q35,accel=kvm","-cpu","host","-smp","4","-m","8192",
            "-smbios","type=1,serial=CCPC-TEST-"+directory.name.upper(),
            "-drive",f"file={directory/'test.qcow2'},format=qcow2,if=virtio",
            "-boot","order=c,menu=off","-nic","none","-display","none",
            "-serial",f"unix:{directory/'serial.sock'},server=on,wait=off",
            "-qmp",f"unix:{directory/'qmp.sock'},server=on,wait=off",
            "-monitor","none","-no-reboot"]

def qemu_inventory():
    matches=[]
    for p in Path("/proc").iterdir():
        if not p.name.isdecimal():
            continue
        try:
            argv=[x.decode() for x in (p/"cmdline").read_bytes().split(b"\0") if x]
            if argv and Path(argv[0]).name=="qemu-system-x86_64" and any(str(ROOT)+"/" in x for x in argv):
                matches.append((int(p.name),p.stat().st_uid,argv))
        except (OSError,UnicodeError):
            continue
    return matches

def write_once(path,data):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def status(h,directory):
    h["private_dir"](ROOT)
    h["private_dir"](directory)
    pid=int(private_bytes(directory/"vm.pid",64).decode().strip())
    need(pid>1,"Invalid VM pid")
    matches=qemu_inventory()
    selected=[x for x in matches if x[0]==pid]
    if not selected:
        need(not any(any(str(directory)+"/" in a for a in x[2]) for x in matches),
             "Unexpected process uses fixture directory")
        print("FIXTURE NOT RUNNING; preserve overlay and review before next cycle",flush=True)
        return None
    need(len(matches)==1 and selected[0][1]==1000 and selected[0][2]==qemu_args(directory),
         "Unexpected fixture QEMU identity or arguments")
    for name in ("serial.sock","qmp.sock"):
        p=directory/name
        st=p.lstat()
        need(p.resolve()==p and stat.S_ISSOCK(st.st_mode) and st.st_uid==1000,
             "Unexpected fixture socket")
    print("PASS: Exact isolated fixture PID",pid,flush=True)
    print("PASS: Network NONE; no host shares or attached seed/backup media",flush=True)
    print("Guest identity: CCPC-TEST-"+directory.name.upper(),flush=True)
    return pid

def preflight(h):
    identity()
    h["host"]()
    h["private_dir"](BASE_DIR)
    st=QEMU.stat()
    need(QEMU.resolve()==QEMU and stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,
         "Unexpected QEMU executable")
    need(os.access("/dev/kvm",os.R_OK|os.W_OK),"KVM access unavailable")
    need(not qemu_inventory(),"Existing reusable fixture active; preserve")
    existing=h["guests"]()
    base=verify_base(h)
    need(h["guests"]()==existing,"Existing guest state changed")
    return existing,base

def start(h,directory):
    existing,base=preflight(h)
    need(not os.path.lexists(directory),"Run directory already exists; choose a new reviewed run ID")
    phrase="APPROVE OFFLINE FIXTURE "+directory.name
    need(input("Type "+phrase+" to proceed: ")==phrase,"Fixture launch not approved")
    if not os.path.lexists(ROOT):
        ROOT.mkdir(mode=0o700)
    h["private_dir"](ROOT)
    with os.fdopen(os.open(ROOT/"launch.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600),"rb+") as lock:
        st=os.fstat(lock.fileno())
        now=(ROOT/"launch.lock").lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid==1000 and stat.S_IMODE(st.st_mode)==0o600
             and st.st_nlink==1 and (st.st_dev,st.st_ino)==(now.st_dev,now.st_ino),"Unexpected fixture launch lock")
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        need(preflight(h)==(existing,base),"Fixture admission changed")
        directory.mkdir(mode=0o700)
        h["private_dir"](directory)
        overlay=directory/"test.qcow2"
        h["run"](h["QEMU"],"create","-f","qcow2","-F","qcow2","-b",DISK,overlay)
        os.chmod(overlay,0o600)
        info=h["info"](overlay)
        need(info["format"]=="qcow2" and info["virtual-size"]==VIRTUAL
             and info["backing-filename"]==str(DISK) and info["backing-filename-format"]=="qcow2"
             and info["format-specific"]["data"]["corrupt"] is False,"Unexpected writable overlay")
        need(verify_base(h)==base and h["guests"]()==existing and not qemu_inventory(),
             "Existing environment or base changed")
        write_once(directory/"launch-attempted.json",(json.dumps({"run":directory.name,
            "base_sha256":base["sha256"],"receipt_sha256":RECEIPT_SHA,"argv":qemu_args(directory)},sort_keys=True)+"\n").encode())
        with os.fdopen(os.open(directory/"qemu-output.log",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"wb") as log:
            proc=subprocess.Popen(qemu_args(directory),cwd=directory,stdin=subprocess.DEVNULL,
                                  stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
        write_once(directory/"vm.pid",(str(proc.pid)+"\n").encode())
        for _ in range(100):
            need(proc.poll() is None,"QEMU exited; preserve private log")
            if all((directory/n).is_socket() for n in ("serial.sock","qmp.sock")):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("Socket startup not confirmed")
        need(status(h,directory)==proc.pid and verify_base(h)==base and h["guests"]()==existing,
             "Postlaunch identity differs; inspect without retry")
        write_once(directory/"launch-confirmed",b"isolated reusable OS/runtime overlay launched\n")
        print("PASS: Base and existing DEVELOPMENT/rehearsal states preserved",flush=True)
        print("HOLD: Guest boot and application fixture not yet verified",flush=True)

def console(h,directory):
    pid=status(h,directory)
    need(pid is not None and sys.stdin.isatty(),"Running fixture and interactive terminal required")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.connect(str(directory/"serial.sock"))
        peer=struct.unpack("3i",sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        need(peer[:2]==(pid,1000),"Unexpected console peer")
        fd=sys.stdin.fileno()
        old=termios.tcgetattr(fd)
        with selectors.DefaultSelector() as selector:
            try:
                tty.setraw(fd)
                print("\r\nFIXTURE CONSOLE; Ctrl+] detaches.\r\n",end="",flush=True)
                selector.register(sock,selectors.EVENT_READ)
                selector.register(fd,selectors.EVENT_READ)
                while True:
                    for key,_ in selector.select():
                        if key.fileobj==sock:
                            data=sock.recv(16384)
                            if not data:
                                return
                            os.write(sys.stdout.fileno(),data)
                        else:
                            data=os.read(fd,1024)
                            if not data:
                                return
                            if b"\x1d" in data:
                                before=data.split(b"\x1d",1)[0]
                                if before:
                                    sock.sendall(before)
                                return
                            sock.sendall(data)
            finally:
                termios.tcsetattr(fd,termios.TCSADRAIN,old)
                print("\nFIXTURE CONSOLE DETACHED",flush=True)

def main():
    identity()
    os.umask(0o077)
    need(len(sys.argv) in (3,4),"Usage: script PREPARE_HELPER check | start/status/console RUN_ID")
    mode=sys.argv[2]
    h=load_helper(Path(sys.argv[1]).absolute())
    if mode=="check" and len(sys.argv)==3:
        preflight(h)
        print("PASS: Reusable base and host admission; no allocation or launch",flush=True)
        return
    need(len(sys.argv)==4 and mode in ("start","status","console"),"Invalid mode or run ID")
    directory=run_dir(sys.argv[3])
    {"start":start,"status":status,"console":console}[mode](h,directory)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve existing guests and any partial fixture; no automatic retry",flush=True)
        sys.exit(1)
