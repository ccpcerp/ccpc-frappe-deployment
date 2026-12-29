#!/usr/bin/env python3
"""Owner-approved production image staging only. No container creation, start, stop or database operation."""
import gzip
import io
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile

TAG="ccpcerp:equipment-e7882b2-candidate"
ID="sha256:8289c303dfab2363ae0a7fe3e9b47601a0c8ead4d9ce849a5088326194b48def"
BASE="sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c"
BASE_CONFIG="sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
BASE_TAG="ccpcerp:phase1-8b05ebe-candidate"
SOURCE="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
TREE="854e85a96c012e36764152ab14a8d7ce2739b696"
DELTA_DIFF="sha256:5d58b3314f57897e553690bb412a605222283e16b6235bbc9d14319fda01479c"
CONFIG="sha256:0ca5ecc1d1c5f9aabe7f4d9985d5f8224440d06ae181a9967e61fa9d620663e9"
RUN=Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
PREFIX="ccpc_phase1_20261203"
NET=PREFIX+"_data"
BENCH="/home/frappe/frappe-bench"
PRIOR=RUN/"equipment-image-stage-e7882b2"
WORK=RUN/"equipment-image-stage-e7882b2-resume"
ARCHIVE=Path("/home/ccpcadmin/.ccpc-equipment-stage-e7882b2/candidate-image.tar")
D=("docker","--host","unix:///var/run/docker.sock")
ARCHIVE_SHA="sha256:aaba6ee4dfb505df2b0064af74a26f71eb2b05c7749e90fccbaea298cc6422dd"
APPROVAL="owner-approved-equipment-production-image-stage-only"
DELTA_FILES={
"ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":"b9ff26b8de5f665b97db552f58f0e72e2dee6ce8",
"ccpcerp/patches.txt":"61db5e7615d2369ce144a036f7ba5be2e078498a",
"ccpcerp/patches/v1_0/create_department_accounting_dimension.py":"983ca3ea184ab781d201a3c84433883a89a70e9b",
"ccpcerp/patches/v1_0/test_create_department_accounting_dimension.py":"d12fbaac81cf7c411c334ff30d03eff5d408589a",
"ccpcerp/setup.py":"98f99219c095a41bcba5a23c8ecb2ec2f4e4ab0b",
"tests/ci_department_dimension_disposable.py":"ef5ef2f8ddbc2e916b1c03efbd6c67ee366da232",
}

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def docker(*args,timeout=120):
    q=subprocess.run(D+args,capture_output=True,timeout=timeout)
    need(q.returncode==0,"Docker operation failed: "+args[0])
    return q.stdout

def obj(*args):
    return unique(docker(*args))[0]

def inspect(ref):
    return obj("image","inspect",ref)

def private(p,directory=False):
    st=p.lstat()
    need(p.resolve()==p and st.st_uid==0 and not st.st_mode&0o077
         and (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)),"Unsafe root-private receipt")
    if not directory:
        return p.read_bytes()

def write(p,data):
    with p.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

def digest(f):
    h=hashlib.sha256()
    size=0
    while True:
        b=f.read(1024*1024)
        if not b:
            return "sha256:"+h.hexdigest(),size
        h.update(b)
        size+=len(b)

def sha(b):
    return "sha256:"+hashlib.sha256(b).hexdigest()

def blobpath(h):
    need(re.fullmatch("sha256:[0-9a-f]{64}",h),"Invalid OCI digest")
    return "blobs/sha256/"+h[7:]

def unique(b):
    def pairs(xs):
        d={}
        for k,v in xs:
            need(k not in d,"Duplicate JSON key")
            d[k]=v
        return d
    return json.loads(b,object_pairs_hook=pairs)

def main():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpcadmin" and socket.gethostname().split(".")[0]=="ccpcerp-prod"
         and sys.argv[1:]==[APPROVAL],"Wrong host/operator/scope")
    os.umask(0o077)
    for p in (RUN.parent,RUN,RUN/"startup-attempt",RUN/"proxy-attempt"):
        private(p,True)
    for p in (RUN/"startup-attempt"/"APPS_STARTED_PASS",RUN/"proxy-attempt"/"PUBLIC_ADMISSION_ATTEMPTED",RUN/"proxy-attempt"/"PROXY_PING_PASS"):
        private(p)
    ids=unique(private(RUN/"candidate-ids.json"))
    need(set(ids)=={"db","redis-cache","redis-queue"},"Wrong data receipt")
    apps=("backend","websocket","frontend")
    for n in apps:
        ids[n]=private(RUN/"startup-attempt"/(n+".id")).decode().strip()
    need(len(set(ids.values()))==6 and all(re.fullmatch("[0-9a-f]{64}",x) for x in ids.values()),"Invalid admitted IDs")
    def container(cid):
        return obj("inspect","--type","container",cid)
    def guard():
        need(set(docker("ps","-q","--no-trunc").decode().split())==set(ids.values()),"Unexpected running containers")
        net=obj("network","inspect",NET)
        need(net["Internal"] and set(net["Containers"])==set(ids.values()),"Active network changed")
        for n,cid in ids.items():
            o=container(cid)
            need(o["Id"]==cid and o["Name"]=="/"+PREFIX+"-"+n and o["State"]["Running"]
                 and o["Config"]["Labels"].get("ccpc.run")==RUN.name
                 and not o["HostConfig"]["Privileged"] and not o["HostConfig"].get("PortBindings")
                 and o["HostConfig"]["RestartPolicy"]["Name"]=="no"
                 and set(o["NetworkSettings"]["Networks"])=={NET},"Admitted runtime changed")
            if n in apps:
                need(o["Image"] in (BASE,BASE_CONFIG)
                     and {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}==
                     {(PREFIX+"_sites",BENCH+"/sites",True,"volume"),(PREFIX+"_logs",BENCH+"/logs",True,"volume")},"Original app image or mounts changed")
            if n=="db":
                need(o["Image"]=="sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"
                     and {m.get("Name") for m in o["Mounts"] if m["Type"]=="volume"}=={PREFIX+"_db-data"},"DB identity changed")
        need(container(ids["frontend"])["NetworkSettings"]["Networks"][NET]["IPAddress"]=="172.22.0.7","Frontend address changed")
    def state():
        out={}
        for cid in docker("ps","-aq","--no-trunc").decode().split():
            o=container(cid)
            out[cid]=(o["Name"],o["Image"],o["State"]["Running"],o["State"]["StartedAt"],
                      o["State"]["Restarting"],o["RestartCount"],sorted(json.dumps(m,sort_keys=True) for m in o["Mounts"]),
                      o["Config"],o["HostConfig"],o["NetworkSettings"])
        return out
    def inventory(kind):
        return {n:obj(kind,"inspect",n) for n in docker(kind,"ls","-q").decode().split()}
    def image_tags():
        result={}
        for l in docker("image","ls","-a","--no-trunc","--format","{{json .}}").decode().splitlines():
            o=unique(l)
            if o["Repository"]!="<none>" and o["Tag"]!="<none>":
                result[o["Repository"]+":"+o["Tag"]]=o["ID"]
        return result
    guard()
    before=state()
    networks,volumes=inventory("network"),inventory("volume")
    tags=image_tags()
    need(TAG not in tags,"Candidate tag already exists; preserve")
    base=inspect(BASE_TAG)
    need(base["Id"] in (BASE,BASE_CONFIG) and base["Os"]=="linux" and base["Architecture"]=="amd64","Original tagged image changed")
    need(all(container(ids[n])["Image"]==base["Id"] for n in apps),"Running original image differs from retained tag")
    for ref in (ID,CONFIG):
        q=subprocess.run(D+("image","inspect",ref),capture_output=True,timeout=30)
        need(q.returncode!=0 and b"No such image" in q.stderr,"Candidate already exists or inspection failed")
    private(PRIOR,True)
    need({p.name for p in PRIOR.iterdir()}=={"candidate-image.tar"},"Unexpected prior staging journal; preserve")
    previous=PRIOR/"candidate-image.tar"
    st=previous.lstat()
    need(previous.resolve()==previous and stat.S_ISREG(st.st_mode) and st.st_uid==0
         and stat.S_IMODE(st.st_mode)==0o600 and st.st_size==0,"Prior partial archive differs; preserve")
    need(not os.path.lexists(WORK),"Prior continuation exists; preserve")
    print("PASS: Prior empty staging archive preserved and no candidate image admitted",flush=True)
    root=unique(docker("info","--format","{{json .DockerRootDir}}"))
    need(Path(root).is_dir() and shutil.disk_usage(root).free>=10*1024**3
         and shutil.disk_usage(RUN).free>=2*1024**3,"Insufficient staging capacity")
    st=ARCHIVE.parent.lstat()
    owner=int(os.environ["SUDO_UID"])
    need(ARCHIVE.parent.resolve()==ARCHIVE.parent and stat.S_ISDIR(st.st_mode)
         and st.st_uid==owner and not st.st_mode&0o077,"Unsafe operator staging directory")
    WORK.mkdir(mode=0o700)
    private(WORK,True)
    archive=WORK/"candidate-image.tar"
    # Copy into root-private storage and verify the exact bytes that will be loaded.
    with os.fdopen(os.open(ARCHIVE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f,archive.open("xb") as dest:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_uid==owner and st.st_size==916342784 and stat.S_IMODE(st.st_mode)==0o600,"Unexpected source archive")
        shutil.copyfileobj(f,dest,1024*1024)
        dest.flush()
        os.fsync(dest.fileno())
    with archive.open("rb") as f:
        need(digest(f)==(ARCHIVE_SHA,916342784),"Exact transferred archive mismatch")
    print("PASS: Root private copy of exact approved candidate archive",flush=True)
    layers=base["RootFS"]["Layers"]+[DELTA_DIFF]
    need(len(layers)==16,"Original layer count changed")
    with tarfile.open(archive,"r:") as t:
        allmembers=t.getmembers()
        byname={m.name:m for m in allmembers}
        need(len(byname)==len(allmembers),"Duplicate image archive entries")
        def read(name,limit=4*1024*1024):
            m=byname[name]
            need(m.isfile() and 0<m.size<=limit,"Unexpected image archive member")
            b=t.extractfile(m).read(m.size+1)
            need(len(b)==m.size,"Truncated image archive member")
            return b
        def desc(d,limit=4*1024*1024):
            b=read(blobpath(d["digest"]),limit)
            need(len(b)==d["size"] and sha(b)==d["digest"],"OCI descriptor mismatch")
            return unique(b)
        idx=unique(read("index.json"))
        roots=[d for d in idx["manifests"] if d["digest"]==ID]
        need(len(roots)>=1 and all(d["size"]==roots[0]["size"] for d in roots),"Exact candidate root descriptor missing")
        root=desc(roots[0])
        if "manifests" in root:
            choices=[d for d in root["manifests"] if d.get("platform",{}).get("os")=="linux"
                     and d.get("platform",{}).get("architecture")=="amd64"]
            need(len(choices)==1,"Unexpected runtime platform inventory")
            platform=choices[0]["digest"]
            manifest=desc(choices[0])
        else:
            platform=ID
            manifest=root
        cfgdesc=manifest["config"]
        config=read(blobpath(cfgdesc["digest"]))
        need(sha(config)==cfgdesc["digest"] and len(config)==cfgdesc["size"],"Config descriptor mismatch")
        need(cfgdesc["digest"]==CONFIG and platform==ID,"Exact candidate runtime digest mismatch")
        cfg=unique(config)
        need(cfg["os"]=="linux" and cfg["architecture"]=="amd64" and cfg["rootfs"]["diff_ids"]==layers
             and cfg["config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Runtime image config mismatch")
        for k in ("User","Entrypoint","Cmd","Env","WorkingDir","Volumes","ExposedPorts"):
            need(cfg["config"].get(k)==base["Config"].get(k),"Runtime config changed")
        need(len(manifest["layers"])==len(layers),"OCI layer count mismatch")
        for d in manifest["layers"]:
            m=byname[blobpath(d["digest"])]
            need(m.isfile() and m.size==d["size"],"OCI layer size mismatch")
            with t.extractfile(m) as f:
                need(digest(f)==(d["digest"],d["size"]),"OCI layer digest mismatch")
        legacy=unique(read("manifest.json"))
        need(len(legacy)==1 and legacy[0].get("RepoTags")==[TAG],"Unexpected archive tag inventory")
        matches=[m for m in legacy if TAG in (m.get("RepoTags") or [])]
        need(len(matches)==1 and matches[0]["Config"]==blobpath(cfgdesc["digest"])
             and matches[0]["Layers"]==[blobpath(d["digest"]) for d in manifest["layers"]],
             "Docker load manifest mismatch")
        last=manifest["layers"][-1]
        delta=read(blobpath(last["digest"]),1024*1024)
        if delta.startswith(b"\x1f\x8b"):
            # Bounded decompression; retain original compressed bytes for transfer.
            import io
            with gzip.GzipFile(fileobj=io.BytesIO(delta)) as f:
                raw=f.read(8*1024*1024+1)
        else:
            raw=delta
        need(len(raw)<=8*1024*1024 and sha(raw)==DELTA_DIFF,"Delta uncompressed identity mismatch")
        import io
        with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as layer:
            prefix="home/frappe/frappe-bench/apps/ccpcerp/"
            files={}
            for m in layer:
                name=m.name.removeprefix("./").rstrip("/")
                if m.isdir():
                    need(name in ("",".") or prefix.startswith(name+"/")
                         or (name.startswith(prefix) and any((prefix+x).startswith(name+"/") for x in DELTA_FILES)),
                         "Unexpected delta directory")
                else:
                    need(m.isfile() and name.startswith(prefix) and name[len(prefix):] in DELTA_FILES
                         and name not in files,"Unexpected delta file")
                    b=layer.extractfile(m).read(m.size+1)
                    need(len(b)==m.size,"Truncated delta source")
                    files[name]=""+hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()
            need(files=={prefix+n:h for n,h in DELTA_FILES.items()},"Delta source inventory mismatch")
    print("PASS: Exact OCI config and all layers and six changed source files",flush=True)
    def unchanged():
        guard()
        need(state()==before and inventory("network")==networks and inventory("volume")==volumes,"Existing production runtime changed")
        need(inspect(BASE_TAG)==base,"Original image changed")
    unchanged()
    need(image_tags()==tags,"Image tags changed before load")
    write(WORK/"load-attempted",b"exact approved image staging only\n")
    docker("image","load","--input",str(archive),timeout=900)
    loaded=inspect(TAG)
    need(loaded["Id"] in (ID,CONFIG) and loaded["RootFS"]["Layers"]==layers
         and loaded["Os"]=="linux" and loaded["Architecture"]=="amd64"
         and loaded["Config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Loaded image identity mismatch")
    for k in ("User","Entrypoint","Cmd","Env","WorkingDir","Volumes","ExposedPorts"):
        need(loaded["Config"].get(k)==base["Config"].get(k),"Loaded runtime config changed")
    unchanged()
    need(image_tags()==dict(tags,**{TAG:loaded["Id"]}),"Unexpected image tag changes")
    need({p.name for p in PRIOR.iterdir()}=={"candidate-image.tar"}
         and previous.lstat().st_size==0,"Prior staging journal changed")
    write(WORK/"PASS",json.dumps({"archive":ARCHIVE_SHA,"source":SOURCE,"image":loaded["Id"],"config":CONFIG,"tag":TAG,"layers":layers},sort_keys=True).encode()+b"\n")
    print("PASS: Exact candidate loaded and all existing container identities and network volume metadata unchanged",flush=True)
    print("LOADED IMAGE:",loaded["Id"],flush=True)
    print("HOLD: Image staging only no activation maintenance database change or import",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        print("HOLD: Preserve staging journal and existing images no blind retry",flush=True)
        sys.exit(1)
