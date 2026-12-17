#!/usr/bin/env python3
"""Deliver ONLY the reviewed non-secret restore script via the dedicated VM serial console.
Operator must detach from an idle logged-in guest shell first. No restore is executed.
"""
import base64
import hashlib
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import sys
import time

CONTROL = Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
SERIAL = Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime/serial.sock")
EXPECTED = "9e67d1f22e7212ce8d7bb6898e9c2a9514b8d426"
DEST = ".ccpc-prod-restore-20261203.sh"

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def main():
    require(socket.gethostname().split(".")[0]=="ccpcerpserver" and os.getuid()==1000, "wrong host/user")
    require(len(sys.argv)==2,"supply exact downloaded restore script")
    require(subprocess.check_output(["git","hash-object",str(CONTROL)],text=True).strip()=="ba3b96a10dbe22b56f5777da8fb06bbbd671ede6","controller identity mismatch")
    status=subprocess.check_output([sys.executable,"-B",str(CONTROL),"--status"],text=True)
    require("Guest identity: CCPC-PROD-REHEARSAL-20261202" in status and "Network NONE" in status,"dedicated guest not verified")
    require(SERIAL.is_socket() and SERIAL.stat().st_uid==os.getuid(),"serial socket identity mismatch")
    data=Path(sys.argv[1]).read_bytes()
    require(0<len(data)<65536,"unexpected script size")
    require(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==EXPECTED,"restore script Git blob mismatch")
    subprocess.run(["bash","-n",sys.argv[1]],check=True)
    sha=hashlib.sha256(data).hexdigest()
    token=secrets.token_hex(12)
    ready=("CCPC_READY_"+token).encode()
    done=("CCPC_STAGED_"+token).encode()
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(SERIAL))
        def send(line):
            sock.sendall(line.encode("ascii")+b"\r")
        def wait(marker,seconds):
            end=time.monotonic()+seconds
            received=b""
            while time.monotonic()<end:
                try:
                    chunk=sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                received=(received+chunk)[-32768:]
                if marker in received:
                    return
            raise RuntimeError("guest handshake/checksum marker not seen; reattach console and inspect, do not retry blindly")
        send("")
        send('if test "$(id -un)" = ccpc-restore && test "$(hostname -s)" = ccpc-recovery && test ! -e "$HOME/'+DEST+'" && test ! -L "$HOME/'+DEST+'"; then stty -echo; printf "%s%s\\n" CCPC_READY_ '+token+'; fi')
        wait(ready,15)
        send('(umask 077; set -C; base64 -d > "$HOME/'+DEST+'") <<\'CCPC_SCRIPT_EOF\'')
        encoded=base64.b64encode(data).decode("ascii")
        for offset in range(0,len(encoded),256):
            send(encoded[offset:offset+256])
            time.sleep(0.025)
        send("CCPC_SCRIPT_EOF")
        send('if test "$(sha256sum "$HOME/'+DEST+'" | cut -d " " -f1)" = '+sha+' && bash -n "$HOME/'+DEST+'"; then printf "%s%s\\n" CCPC_STAGED_ '+token+'; fi; stty echo')
        wait(done,30)
    print("PASS: Reviewed script transferred to dedicated guest, SHA256 and Bash syntax verified")
    print("Guest script: $HOME/"+DEST)
    print("Script SHA256:",sha)
    print("HOLD: Operator must run approved guest-only restore; no restore executed by sender")

if __name__=="__main__":
    try:
        main()
    except (OSError,RuntimeError,subprocess.CalledProcessError) as exc:
        print("STOP:",exc,file=sys.stderr)
        sys.exit(1)
