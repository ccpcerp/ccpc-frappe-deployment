#!/usr/bin/env python3
"""Send only base64 script bytes to an operator-started guest base64 receiver.
First start receiver manually in verified guest and detach. Never execute restore.
"""
import base64
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

CONTROL=Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
SERIAL=Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime/serial.sock")
BLOB="9e67d1f22e7212ce8d7bb6898e9c2a9514b8d426"

def require(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def main():
    require(socket.gethostname().split(".")[0]=="ccpcerpserver" and os.getuid()==1000,"wrong host/user")
    require(len(sys.argv)==2,"supply pinned local restore script")
    require(subprocess.check_output(["git","hash-object",str(CONTROL)],text=True).strip()=="ba3b96a10dbe22b56f5777da8fb06bbbd671ede6","controller mismatch")
    status=subprocess.check_output([sys.executable,"-B",str(CONTROL),"--status"],text=True)
    require("Guest identity: CCPC-PROD-REHEARSAL-20261202" in status and "Network NONE" in status,"guest status mismatch")
    require(SERIAL.is_socket() and SERIAL.stat().st_uid==os.getuid(),"wrong serial socket")
    data=Path(sys.argv[1]).read_bytes()
    require(0<len(data)<65536,"unexpected size")
    require(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==BLOB,"restore blob mismatch")
    subprocess.run(["bash","-n",sys.argv[1]],check=True)
    require(input("Confirm base64 receiver is waiting in the dedicated guest (type READY): ")=="READY","receiver not confirmed")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(SERIAL))
        time.sleep(1)
        for line in base64.encodebytes(data).splitlines():
            sock.sendall(line+b"\n")
            time.sleep(0.08)
        time.sleep(1)
        sock.sendall(b"\x04")
        received=b""
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            try:
                chunk=sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            received=(received+chunk)[-32768:]
            if b"CCPC_SCRIPT_RECEIVED" in received:
                break
        require(b"CCPC_SCRIPT_RECEIVED" in received,"receiver confirmation missing; reattach and inspect without retry")
    print("PASS: Guest receiver reported completion (guest file integrity still pending)")
    print("Expected guest script SHA256:",hashlib.sha256(data).hexdigest())
    print("HOLD: Verify guest SHA256 and bash syntax before running restore")

if __name__=="__main__":
    try:
        main()
    except (OSError,RuntimeError,subprocess.CalledProcessError) as exc:
        print("STOP:",exc,file=sys.stderr)
        sys.exit(1)
