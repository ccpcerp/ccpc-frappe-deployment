#!/usr/bin/env python3
"""Build one narrow immutable Equipment Registry candidate on DEVELOPMENT.

No live volume mounts, dependency installation, registry push, or deployment.
Only the exact reviewed six-file delta is layered on the verified old image.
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
import tempfile

OLD="8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"
NEW="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
BASE="ccpcerp:phase1-8b05ebe-candidate"
TAG="ccpcerp:equipment-e7882b2-candidate"
INDEX="sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
CONFIG="sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
DEV="frappe_docker_devcontainer-frappe-1"
BENCH="/home/frappe/frappe-bench"
URL="https://github.com/ccpcerp/ccpcerp.git"
FILES={
    "ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json",
    "ccpcerp/patches.txt",
    "ccpcerp/patches/v1_0/create_department_accounting_dimension.py",
    "ccpcerp/patches/v1_0/test_create_department_accounting_dimension.py",
    "ccpcerp/setup.py",
    "tests/ci_department_dimension_disposable.py",
}
LABELS={
    "org.ccpc.frappe.sha":"988e54f3c4c291e2077a83809663f123731abe76",
    "org.ccpc.erpnext.sha":"4048fb70e14d1843956fcdabb7c3cca75a1cbcdd",
    "org.ccpc.ccpcerp.sha":OLD,
    "org.ccpc.erpnext.patch.sha256":"b543d14453d4370c6ddaf53bee8f8b786bf9199d5ce33182eb80aa5080e85ba1",
    "org.ccpc.erpnext.overlay.sha256":"13bfff41433c9ac380b9ed632911674b9b87f7e7cb728388912ed50c79c63d0e",
}
OVERLAY={
    "banking/yarn.lock":"267d9f2306b991e414608760b78929512f4b98ac14be9880e28aac5eac958433",
    "erpnext/stock/doctype/item/item.json":"df22435e3bc652d5cfa8a981e58ef1d1451128c2f3034a07d022f3957e455b38",
    "erpnext/stock/doctype/item/item.py":"0a470e78a97cbee0d72700cb7348abc0f7edaffc98eb0aec49a1094e9b1dff5e",
}

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def run(*args,timeout=120,data=None,env=None):
    p=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,env=env)
    if p.returncode:
        raise RuntimeError("Command failed: "+args[0]+" "+(args[1] if len(args)>1 else ""))
    return p.stdout

def image(ref):
    return json.loads(run("docker","image","inspect",ref))[0]

def live():
    o=json.loads(run("docker","inspect",DEV))[0]
    need(o["State"]["Running"],"Live DEVELOPMENT is not running")
    return (o["Id"],o["Image"],o["State"]["StartedAt"])

def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

def git_env(work):
    return {"PATH":"/usr/bin:/bin","HOME":str(work/"empty-home"),"LANG":"C.UTF-8",
            "GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null",
            "GIT_TERMINAL_PROMPT":"0","GIT_ASKPASS":"/bin/false","GIT_ALLOW_PROTOCOL":"https"}

def tree(git,commit):
    out={}
    for rec in git("ls-tree","-r","-z",commit).split(b"\0"):
        if not rec:
            continue
        info,path=rec.split(b"\t",1)
        mode,typ,h=info.decode().split()
        path=path.decode()
        need(typ=="blob" and mode in ("100644","100755","120000"),"Unexpected tree object")
        need(not path.startswith("/") and all(x not in ("",".","..") for x in path.split("/")),"Unsafe tree path")
        out[path]=(mode,h)
    return out

def verify(ref,manifest,changes):
    # No live paths or credentials; inspect tracked source in disposable image only.
    code=r'''
import ast,hashlib,json,os,stat
from pathlib import Path
root=Path("/home/frappe/frappe-bench/apps/ccpcerp")
d=json.loads(__import__("sys").stdin.read())
def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
for n,(mode,h) in d["tree"].items():
    p=root/n
    st=p.lstat()
    if mode=="120000":
        assert stat.S_ISLNK(st.st_mode),n
        b=os.readlink(p).encode()
    else:
        assert stat.S_ISREG(st.st_mode),n
        assert bool(st.st_mode & 0o111)==(mode=="100755"),n
        b=p.read_bytes()
    assert blob(b)==h,n
for n in d["absent"]:
    assert not os.path.lexists(root/n),n
for n,h in d["overlay"].items():
    assert hashlib.sha256((root.parent/"erpnext"/n).read_bytes()).hexdigest()==h,n
assert (root.parent.parent/"assets/assets.json").stat().st_size>0
for n in d["changed"]:
    if n.endswith(".py") and (root/n).is_file():
        ast.parse((root/n).read_bytes())
print("PASS: Exact tracked source, historical ERPNext overlay and assets")
'''
    # docker run receives source as environment-free stdin payload; code in argv is nonsecret.
    result=run("docker","run","--rm","-i","--network","none","--read-only",
               "--entrypoint",BENCH+"/env/bin/python",ref,"-I","-B","-c",code,
               data=json.dumps({"tree":manifest,"absent":changes["absent"],"changed":changes["changed"],"overlay":OVERLAY}).encode(),timeout=180)
    need(b"PASS: Exact tracked source" in result,"Image-only verification missing")
    print(result.decode().strip(),flush=True)

def main():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()==1000
         and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong DEVELOPMENT host/operator")
    need(sys.argv[1:]==["owner-approved-equipment-release-rehearsal-2026-12-29"],"Wrong approval scope")
    os.umask(0o077)
    need(shutil.disk_usage(Path.home()).free>=15*1024**3,"Insufficient private workspace capacity")
    before=live()
    base=image(BASE)
    need(base["Id"] in (INDEX,CONFIG) and base["Os"]=="linux" and base["Architecture"]=="amd64"
         and all(base["Config"]["Labels"].get(k)==v for k,v in LABELS.items()),"Old image identity mismatch")
    need(subprocess.run(["docker","image","inspect",TAG],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0,"Candidate tag already exists; inspect only")
    builder=run("docker","buildx","inspect","default").decode()
    need(any(line.startswith("Driver:") and line.split(":",1)[1].strip()=="docker" for line in builder.splitlines()),"Default local Docker builder required")
    work=Path(tempfile.mkdtemp(prefix=".ccpc-equipment-build-",dir=Path.home()))
    print("PRIVATE BUILD WORKSPACE:",work,flush=True)
    (work/"empty-home").mkdir(mode=0o700)
    repo=work/"source.git"
    env=git_env(work)
    run("git","init","--bare",str(repo),env=env)
    def git(*args):
        return run("git","--git-dir",str(repo),*args,env=env,timeout=180)
    for commit in (OLD,NEW):
        git("fetch","--no-tags","--depth=1",URL,commit)
        need(git("rev-parse",commit).decode().strip()==commit,"Exact source pin mismatch")
    old,new=tree(git,OLD),tree(git,NEW)
    delta={n for n in old.keys()|new.keys() if old.get(n)!=new.get(n)}
    need(delta==FILES and FILES<=new.keys(),"Unexpected candidate file delta")
    need(all(new[n][0]=="100644" for n in FILES),"Unexpected candidate file mode")
    verify(BASE,old,{"absent":sorted(FILES-old.keys()),"changed":sorted(FILES)})
    ctx=work/"context"
    ctx.mkdir(mode=0o700)
    for n in sorted(FILES):
        p=ctx/"delta"/n
        p.parent.mkdir(parents=True,exist_ok=True)
        b=git("cat-file","blob",new[n][1])
        need(blob(b)==new[n][1],"Source blob mismatch")
        p.write_bytes(b)
        p.chmod(0o644)
    # COPY only six source files. No RUN, network, new dependencies or assets.
    (ctx/"Dockerfile").write_text("FROM "+BASE+"\nCOPY --chown=1000:1000 delta/ "+BENCH+"/apps/ccpcerp/\n"
        +"LABEL org.ccpc.ccpcerp.sha=\""+NEW+"\" org.ccpc.ccpcerp.base.sha=\""+OLD+"\"\n")
    need(image(BASE)["Id"]==base["Id"] and live()==before,"Prebuild identities changed")
    with (work/"build.log").open("xb") as log:
        p=subprocess.run(["docker","buildx","build","--builder","default","--load","--pull=false",
            "--network=none","--provenance=false","--platform","linux/amd64","--tag",TAG,str(ctx)],
            stdout=log,stderr=subprocess.STDOUT,timeout=600)
    need(p.returncode==0,"Candidate build failed; preserve private log")
    candidate=image(TAG)
    expected=dict(LABELS,**{"org.ccpc.ccpcerp.sha":NEW,"org.ccpc.ccpcerp.base.sha":OLD})
    need(candidate["Id"]!=base["Id"] and candidate["Os"]=="linux" and candidate["Architecture"]=="amd64"
         and all(candidate["Config"]["Labels"].get(k)==v for k,v in expected.items()),"Candidate provenance mismatch")
    need(candidate["RootFS"]["Layers"][:-1]==base["RootFS"]["Layers"],"Candidate is not one layer over exact base")
    for k in ("User","Entrypoint","Cmd","Env","WorkingDir","Volumes","ExposedPorts"):
        need(candidate["Config"].get(k)==base["Config"].get(k),"Inherited runtime config changed")
    verify(TAG,new,{"absent":[],"changed":sorted(FILES)})
    need(image(BASE)["Id"]==base["Id"] and live()==before,"Existing DEVELOPMENT or base changed")
    receipt={"base":base["Id"],"candidate":candidate["Id"],"tag":TAG,"source":NEW,
             "tree":git("rev-parse",NEW+"^{tree}").decode().strip(),
             "delta":{n:new[n][1] for n in sorted(FILES)},"layers":candidate["RootFS"]["Layers"]}
    (work/"receipt.json").write_text(json.dumps(receipt,sort_keys=True)+"\n")
    print("PASS: Immutable six-file candidate image; existing DEVELOPMENT and base unchanged",flush=True)
    print("RECEIPT:",json.dumps(receipt,sort_keys=True),flush=True)
    print("HOLD: No guest load, database change, deployment or import",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,flush=True)
        print("HOLD: Preserve workspace and image; no blind retry",flush=True)
        sys.exit(1)
