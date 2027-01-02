#!/usr/bin/env python3
"""Prepare a standalone reusable OS/runtime baseline on DEVELOPMENT only.

Never boot a VM, change existing backing files, copy an active writable
guest disk, read private site data, or access production. No forced sharing
of image locks. A failed attempt is retained and is never automatically retried.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys

HOME=Path("/home/gani")
BASE=HOME/"ccpc-restore-labs"
STAGE=BASE/"ccpc-dev-restore-lab-20261123"
LAB=BASE/"ccpc-dev-recovery-baseline-20261123"
CLOUD=STAGE/"ubuntu-24.04-server-cloudimg-amd64.img"
INTERMEDIATE=STAGE/"ccpc-dev-restore-lab-20261123.qcow2"
PREPARED=LAB/"ubuntu-recovery-baseline.qcow2"
SEED=LAB/"cloud-init-seed.iso"
OUT=BASE/"ccpc-reusable-recovery-base-20270102"
DISK=OUT/"standalone-base.qcow2"
VIRTUAL=60*1024**3
SOURCES={
    CLOUD:(0o400,621284352,"04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94"),
    INTERMEDIATE:(0o600,197568,"6341680945ab3d251dcdca6401f869f0432d3177f9948f4cb82d268868b77ae7"),
    PREPARED:(0o600,5391974400,"20ce2767609dbdf85cd01735c599f3a2b71438bcd2da33e3ca5e01255ed1bc29"),
    SEED:(0o600,374784,"4a1a053e0112d08aa8a7e77034ae006e4a0f44d7c77238cbfa9270dfe0576c72"),
}
DEV=HOME/"ccpc-reviewed-scripts/ccpc_dev_recovery_clone01_dec01_control_20261201.py"
EQUIP=HOME/".ccpc-equipment-media-I97ypn7j/media.py"
QEMU=Path("/usr/bin/qemu-img")

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def run(*argv,timeout=30):
    p=subprocess.run(tuple(map(str,argv)),capture_output=True,timeout=timeout)
    need(p.returncode==0,"Command failed without forced sharing: "+str(argv[0]))
    return p.stdout

def private_dir(p):
    st=p.lstat()
    need(p.resolve()==p and stat.S_ISDIR(st.st_mode) and st.st_uid==1000
         and stat.S_IMODE(st.st_mode)==0o700,"Unexpected directory: "+p.name)

def fingerprint(p,mode,size=None,expected=None):
    need(p.resolve()==p,"Unexpected path alias: "+p.name)
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        before=os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_uid==1000
             and stat.S_IMODE(before.st_mode)==mode and before.st_nlink==1
             and (size is None or before.st_size==size),"Unexpected file: "+p.name)
        h=hashlib.file_digest(f,"sha256").hexdigest()
        after=os.fstat(f.fileno())
        now=p.lstat()
        fields=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_mode,s.st_uid,s.st_nlink)
        need(fields(before)==fields(after)==fields(now),"File changed during read: "+p.name)
        need(expected is None or h==expected,"Fingerprint changed: "+p.name)
        return {"sha256":h,"bytes":before.st_size,"identity":list(fields(before))}

def host():
    need(socket.gethostname().split(".")[0]=="ccpcerpserver"
         and os.getuid()==os.geteuid()==1000 and sys.flags.isolated
         and sys.dont_write_bytecode,"Normal DEVELOPMENT gani user only")
    for p in (BASE,STAGE,LAB):
        private_dir(p)
    st=QEMU.stat()
    need(QEMU.resolve()==QEMU and stat.S_ISREG(st.st_mode) and st.st_uid==0
         and not st.st_mode&0o022,"Unexpected qemu-img binary")
    need(shutil.disk_usage(BASE).free>=80*1024**3,"Insufficient available disk")
    mem=next(int(x.split()[1]) for x in Path("/proc/meminfo").read_text().splitlines()
             if x.startswith("MemAvailable:"))
    need(mem>=12*1024**2,"Insufficient available RAM")

def guests():
    for p,pin in ((DEV,"5433fe9905179d3abf11df99b74967e6c7de6e6c"),
                  (EQUIP,"2028dc46734d23e2bf750b0452bcff4f94c5418b")):
        need(run("git","hash-object",p).decode().strip()==pin,"Controller source differs")
    dev=run(sys.executable,"-I","-B",DEV,"--status")
    equip=run(sys.executable,"-I","-B",EQUIP,"status")
    need(b"NOT RUNNING; REVIEW WITHOUT RERUNNING" in dev,"DEV recovery guest state changed")
    need(b"Network NONE" in equip and b"CCPC-PROD-REHEARSAL-20261202" in equip,
         "Equipment rehearsal guest not admitted")
    live=run("docker","inspect","--format","{{.Id}} {{.State.StartedAt}} {{.State.Running}}",
             "frappe_docker_devcontainer-frappe-1")
    need(live.strip().endswith(b" true"),"Live DEVELOPMENT container not running")
    return (dev,equip,live)

def info(p,chain=False):
    args=["info","--output=json"]
    if chain:
        args.append("--backing-chain")
    return json.loads(run(QEMU,*args,p))

def source_state():
    state={str(p):fingerprint(p,*spec) for p,spec in SOURCES.items()}
    layers=info(PREPARED,True)
    need(type(layers) is list and len(layers)==3,"Unexpected backing chain")
    for i,(o,p) in enumerate(zip(layers,(PREPARED,INTERMEDIATE,CLOUD))):
        need(o["filename"]==str(p) and o["format"]=="qcow2"
             and o["format-specific"]["data"]["corrupt"] is False
             and o["virtual-size"]==(VIRTUAL if i<2 else 3758096384),"Unexpected source layer")
        if i<2:
            need(o["backing-filename"]==str((INTERMEDIATE,CLOUD)[i])
                 and o["backing-filename-format"]=="qcow2","Unexpected backing dependency")
        else:
            need("backing-filename" not in o,"Unexpected upstream backing dependency")
    return state

def write_receipt(value):
    with os.fdopen(os.open(OUT/"PASS.json",os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"w") as f:
        json.dump(value,f,sort_keys=True,indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    fd=os.open(OUT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def main():
    need(len(sys.argv)==2 and sys.argv[1] in ("check","prepare"),"Use check or prepare")
    os.umask(0o077)
    host()
    initial_guests=guests()
    need(not os.path.lexists(OUT),"Existing preparation directory; preserve")
    initial=source_state()
    need(guests()==initial_guests,"Existing guest state changed")
    print("PASS: Exact frozen source fingerprints and expected guest states",flush=True)
    if sys.argv[1]=="check":
        print("HOLD: Read-only source admission; no allocation",flush=True)
        return
    need(input("Type APPROVE INDEPENDENT BASE COPY to proceed: ")=="APPROVE INDEPENDENT BASE COPY",
         "Copy not approved")
    host()
    need(guests()==initial_guests and source_state()==initial,"Source or runtime changed")
    OUT.mkdir(mode=0o700)
    private_dir(OUT)
    # Normal QEMU source locking, no -U or force-share. Only a new destination.
    need(not os.path.lexists(DISK),"Unexpected output disk")
    run(QEMU,"convert","-f","qcow2","-O","qcow2",PREPARED,DISK,timeout=1800)
    os.chmod(DISK,0o600)
    result=info(DISK)
    need(result["format"]=="qcow2" and result["virtual-size"]==VIRTUAL
         and result["format-specific"]["data"]["corrupt"] is False
         and "backing-filename" not in result,"Output is not standalone")
    run(QEMU,"check","-f","qcow2",DISK,timeout=900)
    run(QEMU,"compare","-f","qcow2","-F","qcow2",PREPARED,DISK,timeout=1800)
    need(source_state()==initial and guests()==initial_guests,"Source or existing guest changed")
    with DISK.open("rb") as f:
        os.fsync(f.fileno())
    os.chmod(DISK,0o400)
    output=fingerprint(DISK,0o400)
    write_receipt({"scope":"standalone OS/runtime baseline; not a prewrite ERPNext fixture",
                   "sources":initial,"output":output,"virtual_bytes":VIRTUAL,
                   "comparison":"exact virtual content","no_vm_launched":True})
    print("PASS: Independent standalone base, exact virtual content and source fingerprints",flush=True)
    print("HOLD: No VM launched; application fixture preparation remains separate",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve any partial output; no retry or cleanup",flush=True)
        sys.exit(1)
