"""Deterministic source-only review bundle; NEVER a deployment installer.

Build only from a clean pinned Git checkout, using an explicit source list.
No server data, environment secrets, generated receipts, or configuration.
Integrity verification needs an independently obtained archive SHA-256
and expected commit; the embedded manifest alone is not authentication.
"""
import hashlib
import io
import json
import os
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
    "sites_migration","sites_reversal","review_package")))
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

def verified_archive(archive,commit,expected_sha):
    """Read an independently pinned archive, without executing its contents."""
    need(re.fullmatch("[0-9a-f]{64}",expected_sha),"Invalid independent archive pin")
    # Read bounded bytes from a regular file, never follow a final symlink.
    with os.fdopen(os.open(archive,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as inp:
        before=os.fstat(inp.fileno())
        need(stat.S_ISREG(before.st_mode) and 0<before.st_size<=8*1024*1024,
             "Unsafe archive file")
        raw=inp.read(8*1024*1024+1)
        after=os.fstat(inp.fileno())
        need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)==
             (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)
             and len(raw)==before.st_size,"Archive changed during read")
    return verify(raw,commit,expected_sha)

def stage_receipt(commit,expected_sha,files):
    return {"schema":1,"status":"SOURCE_REVIEW_STAGED_ONLY","commit":commit,
            "archive_sha256":expected_sha,"files":{n:sha(b) for n,b in files.items()},
            "deployment_authorized":False,"execution_authorized":False}

def stage(archive,commit,expected_sha,out):
    """Offline source staging only. Never import, enroll, install or execute.
    Incomplete output is retained; no reuse, cleanup or overwrite.
    """
    files=verified_archive(archive,commit,expected_sha)
    out=Path(out)
    parent=out.parent
    need(out.is_absolute() and out.name not in ("",".","..") and
         parent!=Path("/") and parent.resolve()==parent,"Unsafe stage destination")
    pfd=os.open(parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        p=os.fstat(pfd)
        need(p.st_uid==os.geteuid() and stat.S_IMODE(p.st_mode)==0o700,
             "Stage parent must be owned and private (0700)")
        # mkdir refuses both existing directories and symlinks. All member
        # writes are relative to the freshly opened private directory.
        os.mkdir(out.name,0o700,dir_fd=pfd)
        os.fsync(pfd)
        fd=os.open(out.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=pfd)
        try:
            o=os.fstat(fd)
            need(o.st_uid==os.geteuid() and stat.S_IMODE(o.st_mode)==0o700,
                 "Stage directory not private")
            def put(name,data):
                with os.fdopen(os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,
                                       0o600,dir_fd=fd),"wb") as dest:
                    dest.write(data)
                    dest.flush()
                    os.fsync(dest.fileno())
                with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd),"rb") as check:
                    need(check.read(len(data)+1)==data,"Staged member readback mismatch")
            for name,data in sorted(files.items()):
                put(name,data)
            need(set(os.listdir(fd))==set(files),"Unexpected stage inventory")
            os.fsync(fd)
            receipt=stage_receipt(commit,expected_sha,files)
            put("STAGED-REVIEW.json",encode(receipt))
            os.fsync(fd)
            os.fsync(pfd)
            # Detect path replacement before reporting success.
            now=out.lstat()
            need((now.st_dev,now.st_ino)==(o.st_dev,o.st_ino) and
                 set(os.listdir(fd))==set(files)|{"STAGED-REVIEW.json"},
                 "Stage identity or inventory changed")
            return receipt
        finally:
            os.close(fd)
    finally:
        os.close(pfd)

def check_stage(archive,commit,expected_sha,out):
    """Reverify a retained stage before review. No execution or authority.
    Requires the original independently pinned archive, not receipt trust.
    Point-in-time evidence only; not a privileged-writer exclusion proof.
    """
    files=verified_archive(archive,commit,expected_sha)
    receipt=stage_receipt(commit,expected_sha,files)
    expected=dict(files,**{"STAGED-REVIEW.json":encode(receipt)})
    out=Path(out)
    need(out.is_absolute() and out.parent!=Path("/") and out.resolve()==out,
         "Unsafe stage path")
    def identity(s):
        return (s.st_dev,s.st_ino,s.st_uid,s.st_mode,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
    def private_dir(s):
        need(stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid() and
             stat.S_IMODE(s.st_mode)==0o700,"Stage directory not private")
    pfd=os.open(out.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        parent=os.fstat(pfd)
        private_dir(parent)
        fd=os.open(out.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=pfd)
        try:
            directory=os.fstat(fd)
            private_dir(directory)
            def scan():
                need(set(os.listdir(fd))==set(expected),"Unexpected stage inventory")
                seen={}
                for name,data in sorted(expected.items()):
                    with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,
                                           dir_fd=fd),"rb") as f:
                        before=os.fstat(f.fileno())
                        need(stat.S_ISREG(before.st_mode) and before.st_uid==os.geteuid()
                             and stat.S_IMODE(before.st_mode)==0o600 and before.st_nlink==1
                             and before.st_size==len(data),"Unsafe staged member")
                        need(f.read(len(data)+1)==data,"Staged member differs from archive")
                        after=os.fstat(f.fileno())
                        need(identity(before)==identity(after) and
                             identity(after)==identity(os.stat(name,dir_fd=fd,follow_symlinks=False)),
                             "Staged member changed during read")
                        seen[name]=identity(after)
                return seen
            first=scan()
            need(scan()==first and set(os.listdir(fd))==set(expected),
                 "Stage inventory changed during review")
            need(identity(os.fstat(fd))==identity(directory)==identity(out.lstat()) and
                 identity(os.fstat(pfd))==identity(parent)==identity(out.parent.lstat()),
                 "Stage path changed during review")
            return {"schema":1,"status":"SOURCE_REVIEW_REVERIFIED_ONLY","commit":commit,
                    "archive_sha256":expected_sha,"files_verified":len(files),
                    "execution_authorized":False,"deployment_authorized":False}
        finally:
            os.close(fd)
    finally:
        os.close(pfd)

def test_stage(raw,commit,checksum,files,tampered):
    with tempfile.TemporaryDirectory(prefix="ccpc-stage-ci-") as temp:
        root=Path(temp)
        archive=root/"source.zip"
        archive.write_bytes(raw)
        dest=root/"stage"
        result=stage(archive,commit,checksum,dest)
        need(result["execution_authorized"] is False and result["deployment_authorized"] is False,
             "Staging returned authority")
        need(all((dest/n).read_bytes()==b for n,b in files.items()),"Staged bytes differ")
        need((dest/"STAGED-REVIEW.json").read_bytes()==encode(result),"Stage receipt differs")
        def denied(fn):
            try:
                fn()
            except (RuntimeError,OSError):
                return
            raise RuntimeError("Unsafe staging accepted")
        checked=check_stage(archive,commit,checksum,dest)
        need(checked["status"]=="SOURCE_REVIEW_REVERIFIED_ONLY" and
             checked["files_verified"]==len(files) and
             checked["execution_authorized"] is False and checked["deployment_authorized"] is False,
             "Stage recheck returned authority")
        denied(lambda:check_stage(archive,commit,"0"*64,dest))
        member=dest/"boot_review.py"
        original=files[member.name]
        member.write_bytes(original+b"\n# modified\n")
        denied(lambda:check_stage(archive,commit,checksum,dest))
        member.write_bytes(original)
        member.chmod(0o644)
        denied(lambda:check_stage(archive,commit,checksum,dest))
        member.chmod(0o600)
        extra=dest/"extra"
        extra.touch()
        denied(lambda:check_stage(archive,commit,checksum,dest))
        extra.unlink()
        alias=root/"hardlink"
        os.link(member,alias)
        denied(lambda:check_stage(archive,commit,checksum,dest))
        alias.unlink()
        member.unlink()
        source=root/"external.py"
        source.write_bytes(original)
        member.symlink_to(source)
        denied(lambda:check_stage(archive,commit,checksum,dest))
        member.unlink()
        member.write_bytes(original)
        member.chmod(0o600)
        receipt=dest/"STAGED-REVIEW.json"
        receipt.write_bytes(encode(dict(result,execution_authorized=True)))
        denied(lambda:check_stage(archive,commit,checksum,dest))
        receipt.write_bytes(encode(result))
        need(check_stage(archive,commit,checksum,dest)==checked,"Clean stage recheck changed")
        print("PASS: Independent retained-stage recheck; content, mode, inventory, hardlink, symlink and receipt tamper denied",flush=True)
        denied(lambda:stage(archive,commit,checksum,dest))
        denied(lambda:stage(archive,commit,"0"*64,root/"wrong-pin"))
        archive.write_bytes(tampered)
        denied(lambda:stage(archive,commit,sha(tampered),root/"tampered"))
        archive.write_bytes(raw)
        link=root/"link.zip"
        link.symlink_to(archive)
        denied(lambda:stage(link,commit,checksum,root/"link-stage"))
        (root/"stage-link").symlink_to(dest,target_is_directory=True)
        denied(lambda:stage(archive,commit,checksum,root/"stage-link"))
        public=root/"public"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        denied(lambda:stage(archive,commit,checksum,public/"stage"))
        need(not any((root/n).exists() for n in ("wrong-pin","tampered","link-stage"))
             and not (public/"stage").exists(),"Rejected staging created output")
        need(all((dest/n).read_bytes()==b for n,b in files.items()),"Existing stage changed")
        print("PASS: Offline exact-source private staging; wrong pin, tamper, symlinks, duplicate and unsafe parent denied",flush=True)

def main():
    if len(sys.argv)>1 and sys.argv[1]=="check-stage":
        need(len(sys.argv)==6,"Usage: review_package.py check-stage ARCHIVE COMMIT SHA256 PRIVATE_DIRECTORY")
        print(json.dumps(check_stage(*sys.argv[2:]),sort_keys=True),flush=True)
        return
    if len(sys.argv)>1 and sys.argv[1]=="stage":
        need(len(sys.argv)==6,"Usage: review_package.py stage ARCHIVE COMMIT SHA256 NEW_PRIVATE_DIRECTORY")
        result=stage(*sys.argv[2:])
        print(result["status"]+" "+result["commit"]+" "+str(len(result["files"]))+" files",flush=True)
        return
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
    test_stage(raw,commit,checksum,files,buf.getvalue())
    with tempfile.TemporaryDirectory(prefix="ccpc-package-ci-") as temp:
        for name,data in files.items():
            (Path(temp)/name).write_bytes(data)
        subprocess.run((sys.executable,"-I","-B","-c",
                        "import sys;sys.path.insert(0,sys.argv[1]);"
                        "import runtime_binding,boot_review,boot_topology,recurring_capture,admission_review,"
                        "db_write_barrier,nas_mount,retention_preview,backup_alerts,maintenance_admission,storage_identity,legacy_history,runtime_inspector,frontend_health,public_route,deployment_preflight,installation_history,barrier_release,filesystem_release,writer_observation,cgroup_writers,caddy_route,caddy_listener,maintenance_release_review,publish_nas,sites_migration,sites_reversal",temp),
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
