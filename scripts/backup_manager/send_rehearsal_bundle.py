"""Send only pinned non-secret Python source to the manually started offline guest receiver."""
import base64
import hashlib
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import zipfile

CONTROL = Path("/home/gani/.ccpc-prod-clone-launcher-JafJFREU/ccpc_prod_rehearsal_clone_20261202.py")
SERIAL = Path("/home/gani/ccpc-restore-labs/ccpc-prod-rehearsal-20261202/runtime/serial.sock")
PINS = {
    "backup_set.py": "54054ee4f24d5ee399cf4fbdf023394e72c8affa",
    "capture_local.py": "18bab99822dc80538a9cea14a0e7f34f67317405",
    "rehearse_mariadb.py": "058b0bc75295cfd420c4222179c3de47cf530014",
    "test_backup_set.py": "e6c4e40aee0173aab65fe81595265b42f712b4cb",
    "test_capture_local.py": "878ee49253dacf79129227f1301e7c8b0fb572b4",
}


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def main():
    need(socket.gethostname().split(".")[0] == "ccpcerpserver" and os.getuid() == 1000,
         "Wrong host/operator")
    need(blob(CONTROL.read_bytes()) == "ba3b96a10dbe22b56f5777da8fb06bbbd671ede6",
         "Controller mismatch")
    status = subprocess.check_output([sys.executable, "-B", str(CONTROL), "--status"], text=True)
    need("Guest identity: CCPC-PROD-REHEARSAL-20261202" in status and "Network NONE" in status,
         "Guest identity mismatch")
    need(SERIAL.is_socket() and SERIAL.stat().st_uid == os.getuid(), "Wrong serial socket")
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
        for name, expected in PINS.items():
            data = Path(__file__).with_name(name).read_bytes()
            need(blob(data) == expected, "Source pin mismatch: " + name)
            compile(data, name, "exec")
            z.writestr(name, data)
    data = stream.getvalue()
    need(0 < len(data) < 65536, "Unexpected bundle size")
    print("PASS: Five pinned Python sources and syntax", flush=True)
    need(input("Confirm dedicated guest base64 receiver is waiting (type READY): ") == "READY",
         "Receiver not confirmed")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(SERIAL))
        time.sleep(1)
        for line in base64.encodebytes(data).splitlines():
            sock.sendall(line + b"\n")
            time.sleep(0.08)
        time.sleep(1)
        sock.sendall(b"\x04")
        received = b""
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            received = (received + chunk)[-32768:]
            if b"CCPC_BACKUP_BUNDLE_RECEIVED" in received:
                break
        need(b"CCPC_BACKUP_BUNDLE_RECEIVED" in received, "Receiver confirmation missing")
    print("PASS: Guest receiver acknowledged bundle; independent source verification pending")
    print("Bundle SHA256:", hashlib.sha256(data).hexdigest())
    print("HOLD: No rehearsal executed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print("STOP:", exc, "; reattach console and inspect; no blind retry")
        raise SystemExit(1)
