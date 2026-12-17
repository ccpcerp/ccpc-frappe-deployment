# Reviewed inline operator continuation. Restricted read-only UAT only.
import fcntl, hashlib, json, os, stat
from pathlib import Path

def require(ok, label):
    if not ok:
        raise RuntimeError(label)

os.umask(0o077)
stage = Path("/var/lib/ccpc-phase1-private/final-stage-twCEFQ45")
source = stage/"ccpc_phase1_repair_department_v2.py"
s = source.lstat()
require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and stat.S_IMODE(s.st_mode) == 0o600, "Untrusted repair helper")
data = source.read_bytes()
require(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest() == "aae07fdf68e3a31800f86be0c52b041c1eb8caad", "Repair helper mismatch")
r = {"__name__":"verified_repair", "__file__":str(source)}
exec(compile(data, str(source), "exec"), r)
proxy = r["load"]()
start, cl, cap = proxy["load"]()
cap["check_quiet"]()
run = r["RUN"]
attempt = r["ATTEMPT"]
resume = run/"department-uat-resume-attempt"
with os.fdopen(os.open(run/"maintenance.lock", os.O_RDWR|os.O_NOFOLLOW), "rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
    r["private"](run, True)
    r["private"](attempt, True)
    receipt = attempt/"DEPARTMENT_REPAIR_PASS"
    r["private"](receipt)
    require(receipt.read_text().strip() == r["PATCH_BLOB"], "Repair receipt mismatch")
    require((run/"local-uat-attempt"/"LOCAL_HTTP_PASS").is_file(), "Prior UAT receipt missing")
    require(not proxy["ATTEMPT"].exists() and not proxy["ADMISSION"].exists() and not resume.exists(), "Existing resume or cutover attempt")
    ids = proxy["candidate"](start, cl, cap, maintenance=1)
    proxy["proxy_state"](cap, proxy["OLD"], False)
    db, _ = start["load"]()["archive_expectations"](cl)
    cid = json.loads((run/"candidate-ids.json").read_text())["db"]
    r["verify_db"](start, cl, cap, cid)
    r["idle"](cl, cid)
    require(r["baseline"](cl, cap, cid, db) == json.loads((attempt/"baseline.json").read_text()), "Selected business baseline changed")
    print("PASS: repair receipt, candidate identity, business baseline and original hold", flush=True)
    resume.mkdir(mode=0o700)
    proxy["syncdir"](run)
    proxy["save"](resume/"RESUME_ATTEMPTED", b"Restricted local UAT only; no business writes.\n")
    cap["docker"]("exec", "--user", "1000:1000", "--workdir", start["BENCH"], ids["backend"], "bench", "--site", "ccpcerp.local", "set-maintenance-mode", "off")
    proxy["candidate"](start, cl, cap, maintenance=0)
    proxy["proxy_state"](cap, proxy["OLD"], False)
    proxy["save"](resume/"LOCAL_HTTP_PASS", b"Post-repair direct HTTP and effective flags verified.\n")
    print("PASS: repaired candidate local HTTP; scheduler held; public ingress closed")
    print("HOLD: complete restricted read-only UAT before proxy staging")
