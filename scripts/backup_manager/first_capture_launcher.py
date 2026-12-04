"""Exact-source first managed backup launcher, manually approved only.

No scheduling, pruning, auto recovery, or default execution. The operator
must have separately approved this exact run in the conversation and confirm
exclusive access and named browser login before typing the local attestation.
This root operator is the trust boundary; the receipt is not a digital
signature or proof that future privileged writers cannot exist.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tempfile

STAGE=Path("/home/ccpcadmin/.ccpc-active-probe-9002d46")
OLD="98e71d494f4fd35733eaed7c5beae9f1ec3fd9ce"
BUNDLE="ee3a67b081df83e6a37dc8a7b8913ba8de7c31fe"
PATCH=(
    (b"650ee2eaaf7c06a9400252cb5e0e773651cc421d0c0107dad7271b8754973",
     b"650ee2eaaf7c06a9400252cb5e0e773651cc421d0c0107dad5797271b8754973"),
    (b"f6907e2ba37b58f63eab60c2095c6e726c383ba9",
     b"59f3b7aa325f51d6be54e2d5b36e572fb8d2cede"),
    (b"030cf888fe61a381ae1b3915b565740d2afe423a",
     b"e9d9d20714151edd6067991a6f7558002e5475a5"),
)
CA_SHA="59bfc148656e305996c1b4c0292e7f5baea8e092ae92ebe0b44e432537d24681"
CA_THUMB="9adb891acafb5442cb8a9dbf784051da2dd6c6f0"
HOST="ccpcerp.internal"
RECORD="e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb"
WINDOW=120

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def read_source(path,limit):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0<s.st_size<=limit,"Unsafe staged file")
        data=f.read(limit+1)
        need(len(data)==s.st_size,"Staged file changed")
        return data

def corrected(data):
    if blob(data)==OLD:
        for old,new in PATCH:
            need(data.count(old)==1,"Unexpected source correction count")
            data=data.replace(old,new)
    need(blob(data)==BUNDLE,"Corrected bundle identity mismatch")
    return data

def load():
    p=STAGE/"first_capture_bundle.py"
    data=corrected(read_source(p,256*1024))
    env={"__name__":"ccpc_pinned_bundle","__file__":str(p)}
    exec(compile(data,str(p),"exec"),env)
    modules=env["load_modules"]()
    print("PASS: Corrected outer bundle and 15 embedded source blobs",flush=True)
    return modules

def ca_bytes():
    data=read_source(STAGE/"ccpc-root-ca.cer",8192)
    need(len(data)==1391 and hashlib.sha256(data).hexdigest()==CA_SHA
         and hashlib.sha1(data).hexdigest()==CA_THUMB,"Trusted Windows CA mismatch")
    return data

@contextmanager
def trust():
    # Use only the already authenticated public certificate for this process.
    old={k:os.environ.get(k) for k in ("SSL_CERT_FILE","SSL_CERT_DIR")}
    with tempfile.TemporaryDirectory(prefix="ccpc-ca-") as d:
        pem=Path(d)/"root-ca.pem"
        pem.write_text(ssl.DER_cert_to_PEM_cert(ca_bytes()))
        out=subprocess.check_output(("openssl","x509","-in",str(pem),"-noout",
                                     "-ext","basicConstraints"),text=True,timeout=10)
        need("CA:TRUE" in out,"Invalid CA constraints")
        subprocess.run(("openssl","verify","-check_ss_sig","-CAfile",str(pem),str(pem)),
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       timeout=10,check=True)
        os.environ["SSL_CERT_FILE"]=str(pem)
        os.environ["SSL_CERT_DIR"]=d
        try:
            yield
        finally:
            for k,v in old.items():
                if v is None:
                    os.environ.pop(k,None)
                else:
                    os.environ[k]=v

def confirm(expected):
    # No redirected stdin or command-line flag substitutes for local operator.
    # Open separate unidirectional streams: terminals are not seekable.
    with open("/dev/tty","w",encoding="utf-8") as out:
        out.write("Type exactly to confirm the separately approved operation:\n"+expected+"\n> ")
        out.flush()
    with open("/dev/tty","r",encoding="utf-8") as inp:
        need(inp.readline().rstrip("\r\n")==expected,"Operator did not confirm")

def validate_run(run):
    need(isinstance(run,str) and re.fullmatch("[0-9a-f]{32}",run),"Invalid approved run ID")

def validate_ref(ref):
    need(isinstance(ref,str) and 1<=len(ref)<=256 and "\n" not in ref
         and ref.strip()==ref,"Explicit external approval reference required")

def host_guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpcadmin"
         and socket.gethostname().split(".")[0]=="ccpcerp-prod",
         "Wrong host, operator or Python isolation")
    os.umask(0o077)

def exact_record(m):
    sc=m["service_control"]
    record=sc.load_record()
    need(sc.record_id(record)==RECORD==m["first_capture"].EXPECTED_RECORD,
         "Wrong enrolled record")
    return record

def receipt_bytes(m,record,run,ref,start,end):
    wa=m["websocket_authorization"]
    return m["capture_local"].encode({"schema":1,"scope":wa.SCOPE,
        "run_id":run,"record_id":RECORD,"container_id":record["services"]["websocket"]["id"],
        "approved_at":start.isoformat(),"expires_at":end.isoformat(),
        "owner_approval_ref":ref})

def issue(m,run,ref):
    """Called only after local confirmation of independently approved scope.

    Exclusive first-ever root creation; preserve any partial state. Releasing
    the lock before execute_first is safe only with fresh full admission and
    unique prior-run checks under the reacquired same lock.
    """
    sc=m["service_control"];fc=m["first_capture"];t=m["active_target"]
    mg=m["manual_gates"];local=m["capture_local"];wa=m["websocket_authorization"]
    with sc.exclusive_lock(sc.LOCK):
        record=exact_record(m)
        need(t.probe()==record,"Active identity changed")
        need(not any(os.path.lexists(p) for p in (fc.RUNS,fc.SETS)),
             "Managed roots already exist; inspect, never retry")
        # Fail before creating run records if the coordinated window is not quiet.
        mg.caddy_guard()
        mg.public_ping(HOST)
        running,allowed,addresses=mg.live_inventory(record)
        mg.host_quiet(addresses)
        mg.app_quiet(running)
        mg.writer_snapshot([Path(p) for p in record["volumes"].values()],allowed)
        for n in t.APPS:
            m["verified_lifecycle"].snapshot(record["services"][n]["id"],n,record)
        fc.capacity(t.RUN,fc.allowance(record))
        need(t.probe()==record,"Active identity changed")
        start=datetime.now(timezone.utc)
        end=start+timedelta(minutes=WINDOW)
        m["bound_run"].private(t.RUN)
        for p in (fc.RUNS,fc.SETS):
            p.mkdir(mode=0o700)
            local.syncdir(t.RUN)
        directory=fc.RUNS/run
        directory.mkdir(mode=0o700)
        local.syncdir(fc.RUNS)
        data=receipt_bytes(m,record,run,ref,start,end)
        digest=hashlib.sha256(data).hexdigest()
        with os.fdopen(os.open(directory/wa.RECEIPT,
                              os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                              0o600),"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        local.syncdir(directory)
        auth=wa.WebsocketAuthorization(directory,run,RECORD,
                                       record["services"]["websocket"]["id"],digest)
        auth.require(RECORD,auth.cid)
        print("ISSUED:",json.dumps({"maintenance_run":run,"receipt_sha256":digest,
             "record_id":RECORD,"expires_at":end.isoformat()},sort_keys=True),flush=True)
        return record,auth,end

def execute(m,run,ref):
    validate_run(run);validate_ref(ref)
    m["nas_mount"].NasMount.preflight()
    confirm("APPROVE FIRST CAPTURE "+run+"; ONE WEBSOCKET KILL; NO USERS OR OTHER WRITERS; NAMED LOGIN VERIFIED")
    record,auth,end=issue(m,run,ref)
    result=m["first_capture"].execute_first(record,auth,HOST,m["manual_gates"].SCOPE,ref,end)
    print("PASS: Local backup, HTTPS resumed and independent NAS readback",flush=True)
    print("RECEIPT:",json.dumps(result,sort_keys=True),flush=True)
    print("REQUIRED: Verify named-user login through normal browser; do not schedule or prune",flush=True)

def historical(m,run,digest):
    validate_run(run)
    need(isinstance(digest,str) and re.fullmatch("[0-9a-f]{64}",digest),
         "Supply independently recorded issued receipt SHA256")
    record=exact_record(m)
    auth=m["websocket_authorization"].WebsocketAuthorization(
        m["first_capture"].RUNS/run,run,RECORD,record["services"]["websocket"]["id"],digest)
    return record,auth

def inspect(m,run,digest):
    record,auth=historical(m,run,digest)
    result=m["bound_run"].inspect_recovery(record,auth)
    print("RECOVERY PLAN:",json.dumps(result,sort_keys=True),flush=True)
    print("HOLD: Inspection only; separate recovery authorization required",flush=True)

def resume(m,run,digest,ref,starts):
    validate_ref(ref)
    record,auth=historical(m,run,digest)
    plan=m["bound_run"].inspect_recovery(record,auth)
    need(plan["action"]=="REVIEW_SAME_ID_RESUME" and tuple(starts)==plan["start"],
         "Recovery plan differs from approved starts")
    confirm("APPROVE RECOVERY "+run+"; START "+(",".join(starts) or "NONE")+"; NO NEW CAPTURE")
    end=datetime.now(timezone.utc)+timedelta(minutes=WINDOW)
    rr=m["recover_run"]
    print(rr.recover(record,auth,HOST,starts,rr.RECOVERY_SCOPE,ref,end),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("check","execute","inspect","resume"))
    p.add_argument("--run-id")
    p.add_argument("--approval-ref")
    p.add_argument("--receipt-sha256")
    p.add_argument("--start",nargs="*",choices=("backend","websocket","frontend"))
    a=p.parse_args()
    host_guard()
    m=load()
    if a.mode=="check":
        need(all(x is None for x in (a.run_id,a.approval_ref,a.receipt_sha256,a.start)),
             "Check accepts no live authorization arguments")
        with trust():
            print("PASS: Exact corrected bundle and process-local trusted CA; no live probes or service actions",flush=True)
        return
    validate_run(a.run_id)
    if a.mode=="execute":
        need(a.receipt_sha256 is None and a.start is None,"Unexpected capture arguments")
        with trust():
            execute(m,a.run_id,a.approval_ref)
    elif a.mode=="inspect":
        need(a.approval_ref is None and a.start is None,"Unexpected inspect arguments")
        inspect(m,a.run_id,a.receipt_sha256)
    else:
        need(a.start is not None,"Exact ordered recovery start list required")
        with trust():
            resume(m,a.run_id,a.receipt_sha256,a.approval_ref,a.start)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,flush=True)
        print("HOLD: Preserve receipts, journals and any partial sets; no blind retry",flush=True)
        raise SystemExit(1)
