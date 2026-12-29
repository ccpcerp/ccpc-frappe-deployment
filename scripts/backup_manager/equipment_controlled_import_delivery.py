"""Transfer reviewed import source and exact private CSV to the existing offline rehearsal guest. No upload or import."""
import base64
import hashlib
import io
import tarfile
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import time

LAUNCHER=Path("/home/gani/.ccpc-equipment-media-I97ypn7j/media.py")
LAUNCHER_BLOB="2028dc46734d23e2bf750b0452bcff4f94c5418b"
SERIAL=Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime-equipment-4a049a62/serial.sock")
SOURCE_BLOB="b535db336c3387cd18d7b66298ae424e1e902685"
CSV_SHA="bec40910ec27871289634b0a5c59cf74f152e3df2b9b8a26ac7b08846b31eb44"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def main():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()==1000
         and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong host/operator")
    need(len(sys.argv)==3,"Supply pinned import source and private CSV copy")
    need(blob(LAUNCHER.read_bytes())==LAUNCHER_BLOB,"Launcher mismatch")
    data=Path(sys.argv[1]).read_bytes()
    need(0<len(data)<65536 and blob(data)==SOURCE_BLOB,"Restore source mismatch")
    import ast
    tree=ast.parse(data)
    for node in tree.body:
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="PROBE" for t in node.targets):
            compile(ast.literal_eval(node.value),"<equipment-native-import-probe>","exec")
    compile(data,"<equipment-import>","exec")
    path=Path(sys.argv[2])
    need(path.is_absolute() and path.resolve()==path,"Wrong private CSV path")
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
        st=os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==1000 and stat.S_IMODE(st.st_mode)==0o600
             and 0<st.st_size<=2*1024*1024,"Unsafe private CSV")
        bundle=stream.read(2*1024*1024+1)
    need(len(bundle)==st.st_size and hashlib.sha256(bundle).hexdigest()==CSV_SHA,"Exact private CSV digest mismatch")
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode="w:") as t:
        for name,content in (("import.py",data),("equipment.csv",bundle)):
            m=tarfile.TarInfo(name)
            m.mode=0o600
            m.size=len(content)
            t.addfile(m,io.BytesIO(content))
    data=stream.getvalue()
    need(0<len(data)<=131072,"Transport size exceeded")
    print("TRANSPORT BYTES:",len(data),flush=True)
    print("TRANSPORT SHA256:",hashlib.sha256(data).hexdigest(),flush=True)
    status=subprocess.check_output([sys.executable,"-I","-B",str(LAUNCHER),"status"],text=True,timeout=30)
    match=re.search(r"Dedicated PRODUCTION rehearsal QEMU PID: (\d+)",status)
    need(match and "Network NONE" in status and "Guest identity: CCPC-PROD-REHEARSAL-20261202" in status,
         "Offline guest status mismatch")
    st=SERIAL.lstat()
    need(SERIAL.resolve()==SERIAL and stat.S_ISSOCK(st.st_mode) and st.st_uid==1000,"Wrong serial socket")
    with open("/dev/tty","r",encoding="utf-8") as terminal:
        print("Confirm guest import bundle receiver is waiting and console detached (type READY): ",end="",flush=True)
        need(terminal.readline().rstrip("\r\n")=="READY","Receiver not confirmed")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(3)
        sock.connect(str(SERIAL))
        peer=struct.unpack("3i",sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        need(peer[:2]==(int(match.group(1)),1000),"Wrong serial peer")
        time.sleep(1)
        for line in base64.encodebytes(data).splitlines():
            sock.sendall(line+b"\n")
            time.sleep(.08)
        time.sleep(1)
        sock.sendall(b"\x04")
        received=b""
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            try:
                b=sock.recv(4096)
            except socket.timeout:
                continue
            if not b:
                break
            received=(received+b)[-32768:]
            if b"CCPC_EQUIPMENT_IMPORT_RECEIVED" in received:
                break
        need(b"CCPC_EQUIPMENT_IMPORT_RECEIVED" in received,"Guest acknowledgement absent; inspect, no blind retry")
    print("PASS: Guest receiver acknowledged private import bundle; independent checksum still required")
    print("HOLD: No guest import or database change")

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,flush=True)
        sys.exit(1)
