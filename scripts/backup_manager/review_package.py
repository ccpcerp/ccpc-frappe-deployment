"""Deterministic source-only review bundle; NEVER a deployment installer.

Build only from a clean pinned Git checkout, using an explicit source list.
No server data, environment secrets, generated receipts, or configuration.
Integrity verification needs an independently obtained archive SHA-256
and expected commit; the embedded manifest alone is not authentication.
"""
import hashlib
import io
import json
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile,ZipInfo,ZIP_STORED

MODULES=tuple(sorted((
    "active_target","admission_review","attachment_write_barrier","backup_alerts",
    "backup_set","barrier_release","boot_evidence","boot_history","boot_identity","boot_review","boot_topology",
    "capture_local","filesystem_release","frontend_health","daily_policy","db_write_barrier","hold_resume","legacy_history","maintenance_admission","nas_mount",
    "public_route","installation_history","deployment_preflight","recurring_capture","recurring_lifecycle","retention_preview","runtime_binding","runtime_inspector",
    "service_control","signal_lifecycle","sites_storage_review","storage_identity","verified_lifecycle","writer_observation","cgroup_writers","caddy_route","caddy_listener","maintenance_release_review","publish_nas",
    "review_package")))
NAMES=tuple(n+".py" for n in MODULES)
README=b"""CCPC backup-manager source review package.
REVIEW ONLY. No production installer or deployment authorization.
No enrolled target record, credentials, site data, or recovery artifacts.
Hosted fixture success is not proof of production startup or physical recovery.
Verify source commit and independent archive SHA-256 before using the bundle.
"""
def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def git(root,*args):
    return subprocess.run(("git","-C",str(root))+args,check=True,
                          capture_output=True,timeout=30).stdout

def encode(o):
    return (json.dumps(o,sort_keys=True,separators=(",",":"))+"\n").encode()

def source(root,commit):
    root=Path(root)
    need(re.fullmatch("[0-9a-f]{40}",commit) and
         git(root,"rev-parse","HEAD").decode().strip()==commit,"Wrong checkout commit")
    result={}
    for name in NAMES:
        path="scripts/backup_manager/"+name
        f=root/path
        need(stat.S_ISREG(f.lstat().st_mode) and f.resolve()==f,"Unsafe checkout member")
        entry=git(root,"ls-tree",commit,"--",path).decode().strip()
        m=re.fullmatch(r"100(?:644|755) blob ([0-9a-f]{40})\t"+re.escape(path),entry)
        need(m is not None,"Source not a tracked regular blob")
        data=git(root,"show",commit+":"+path)
        need(0<len(data)<=256*1024 and f.read_bytes()==data and blob(data)==m[1],
             "Checkout source differs from commit")
        compile(data,name,"exec")
        result[name]=data
    return result

def pack(root,commit):
    files=source(root,commit)
    manifest={"schema":1,"purpose":"review-only","commit":commit,
              "files":{n:{"sha256":sha(b),"git_blob":blob(b),"bytes":len(b)}
                       for n,b in files.items()},"readme_sha256":sha(README)}
    files.update({"README.txt":README,"manifest.json":encode(manifest)})
    out=io.BytesIO()
    with ZipFile(out,"w",compression=ZIP_STORED) as z:
        for name,data in sorted(files.items()):
            info=ZipInfo(name,date_time=(1980,1,1,0,0,0))
            info.create_system=3
            info.external_attr=(stat.S_IFREG|0o644)<<16
            z.writestr(info,data)
    return out.getvalue()

def verify(raw,commit,expected_sha):
    need(isinstance(raw,bytes) and len(raw)<=8*1024*1024 and sha(raw)==expected_sha,
         "Archive integrity mismatch")
    need(re.fullmatch("[0-9a-f]{40}",commit),"Invalid commit")
    with ZipFile(io.BytesIO(raw)) as z:
        names=z.namelist()
        need(len(names)==len(set(names)) and set(names)==set(NAMES)|{"README.txt","manifest.json"},
             "Unexpected archive inventory")
        need(all(x.file_size<=256*1024 and x.compress_type==ZIP_STORED
                 and stat.S_ISREG(x.external_attr>>16) for x in z.infolist()),
             "Unsafe package entry")
        files={n:z.read(n) for n in NAMES}
        manifest={"schema":1,"purpose":"review-only","commit":commit,
                  "files":{n:{"sha256":sha(b),"git_blob":blob(b),"bytes":len(b)}
                           for n,b in files.items()},"readme_sha256":sha(README)}
        need(z.read("README.txt")==README and z.read("manifest.json")==encode(manifest),
             "Manifest or member integrity mismatch")
        for n,b in files.items():
            compile(b,n,"exec")
    return files

def main():
    need(len(sys.argv)==4,"Usage: review_package.py CHECKOUT COMMIT OUTPUT_DIRECTORY")
    root=Path(sys.argv[1]).resolve()
    commit=sys.argv[2]
    out=Path(sys.argv[3]).resolve()
    raw=pack(root,commit)
    need(raw==pack(root,commit),"Nondeterministic package")
    checksum=sha(raw)
    files=verify(raw,commit,checksum)
    need(files==source(root,commit),"Package not exact checkout")
    # Negative verification with modified member, recomputed outer digest,
    # unchanged manifest. No extraction of arbitrary external ZIP input.
    buf=io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as old,ZipFile(buf,"w") as altered:
        for info in old.infolist():
            data=old.read(info.filename)
            altered.writestr(info,data+b"\n# changed\n" if info.filename=="boot_review.py" else data)
    try:
        verify(buf.getvalue(),commit,sha(buf.getvalue()))
    except RuntimeError:
        pass
    else:
        raise RuntimeError("Tampered member accepted")
    with tempfile.TemporaryDirectory(prefix="ccpc-package-ci-") as temp:
        for name,data in files.items():
            (Path(temp)/name).write_bytes(data)
        subprocess.run((sys.executable,"-I","-B","-c",
                        "import sys;sys.path.insert(0,sys.argv[1]);"
                        "import runtime_binding,boot_review,boot_topology,recurring_capture,admission_review,"
                        "db_write_barrier,nas_mount,retention_preview,backup_alerts,maintenance_admission,storage_identity,legacy_history,runtime_inspector,frontend_health,public_route,deployment_preflight,installation_history,barrier_release,filesystem_release,writer_observation,cgroup_writers,caddy_route,caddy_listener,maintenance_release_review,publish_nas",temp),
                       check=True,timeout=30)
    out.mkdir(mode=0o700)
    with (out/"ccpc-review-source.zip").open("xb") as f:
        f.write(raw)
    with (out/"SHA256SUMS").open("x") as f:
        f.write(checksum+"  ccpc-review-source.zip\n")
    print("PASS: Exact commit "+commit+"; "+str(len(files))+" allowlisted source files; deterministic package, tamper rejection, isolated imports",flush=True)
    print("REVIEW PACKAGE SHA256:",checksum,flush=True)
if __name__=="__main__":
    main()
