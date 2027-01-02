#!/usr/bin/env python3
"""Load the exact candidate config and layer using the existing guest base.

No container start/stop, database operation, network attachment or host share.
Preserve original base, restored site, and all historical recovery objects.
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tarfile

BASE="sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"
CONFIG="sha256:0ca5ecc1d1c5f9aabe7f4d9985d5f8224440d06ae181a9967e61fa9d620663e9"
CANDIDATE="sha256:8289c303dfab2363ae0a7fe3e9b47601a0c8ead4d9ce849a5088326194b48def"
DELTA="sha256:5d58b3314f57897e553690bb412a605222283e16b6235bbc9d14319fda01479c"
BUNDLE_SHA="sha256:0c40a3fa3361b8b35d9cca0542ad212d0f7967f469155a9bd3b57727b1db8585"
BLOB="sha256:1861eaa11ecc66474b193f84689bee0481cbde7e8651953167def25eff5dff3e"
TAG="ccpcerp:equipment-e7882b2-candidate"
SOURCE="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
OLD="8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"
WORK=Path("/var/lib/ccpc-equipment-candidate-e7882b2")
RECOVERY=Path("/var/lib/ccpc-equipment-4a049a62")
D=("docker","--host","unix:///var/run/docker.sock")
APPROVAL="owner-approved-equipment-release-rehearsal-2026-12-29"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def docker(*args,timeout=120):
    p=subprocess.run(D+args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    need(p.returncode==0,"Docker operation failed: "+args[0])
    return p.stdout

def obj(*args):
    return json.loads(docker(*args))[0]

def sha(b):
    return "sha256:"+hashlib.sha256(b).hexdigest()

def digest(f):
    h=hashlib.sha256()
    while True:
        b=f.read(1024*1024)
        if not b:
            return "sha256:"+h.hexdigest()
        h.update(b)

def guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==0
         and os.environ.get("SUDO_USER")=="ccpc-restore" and socket.gethostname()=="ccpc-recovery"
         and Path("/sys/class/dmi/id/product_serial").read_text().strip()=="CCPC-PROD-REHEARSAL-20261202","Wrong isolated guest")
    for f in ("-4","-6"):
        need(not json.loads(subprocess.check_output(["ip",f,"-j","route","show","default"],timeout=10)),"Default route exists")
    bridges={"br-ccpclife","br-ccpc7c06","br-ccpcequip"}
    for l in json.loads(subprocess.check_output(["ip","-j","-d","link","show"],timeout=10)):
        n=l["ifname"]
        k=l.get("linkinfo",{}).get("info_kind")
        need(n=="lo" or (n in bridges and k=="bridge") or
             (k=="veth" and (Path("/sys/class/net")/n/"master").resolve().name in bridges),"Unexpected guest interface")
    need(docker("info","--format","{{.Name}} | {{.DockerRootDir}}").strip()==b"ccpc-recovery | /var/lib/ccpc-recovery-docker","Wrong Docker daemon")
    need((RECOVERY/"PASS").read_bytes()==b"verified isolated restore and application smoke test\n","Recovery PASS receipt absent")

def state():
    out={}
    for cid in docker("ps","-aq","--no-trunc").decode().split():
        o=obj("inspect",cid)
        out[cid]=(o["Name"],o["Image"],o["State"]["Running"],o["State"]["StartedAt"],
                  sorted(json.dumps(m,sort_keys=True) for m in o["Mounts"]))
    need(len(out)==25,"Unexpected container inventory")
    for n in ("db","cache","queue","backend","websocket","frontend","setup"):
        cid=(RECOVERY/(n+".id")).read_text().strip()
        need(cid in out and out[cid][0]=="/ccpc-equipment-4a049a62-"+n
             and out[cid][2]==(n!="setup"),"Recovered service identity changed")
    newids={(RECOVERY/(n+".id")).read_text().strip() for n in ("db","cache","queue","backend","websocket","frontend","setup")}
    need(all(not v[2] for cid,v in out.items() if cid not in newids),"Historical container started")
    return out

def inventory(kind):
    return {n:obj(kind,"inspect",n) for n in docker(kind,"ls","-q").decode().split()}

def main():
    need(len(sys.argv)==3 and sys.argv[2]==APPROVAL,"Wrong approved scope")
    guard()
    before=state()
    networks,volumes=inventory("network"),inventory("volume")
    os.umask(0o077)
    need(not os.path.lexists(WORK),"Prior candidate load exists; preserve")
    need(shutil.disk_usage("/").free>=10*1024**3,"Insufficient guest storage")
    path=Path(sys.argv[1])
    need(path.resolve()==path,"Unexpected bundle path")
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and st.st_size==40960,"Wrong bundle identity")
        data=f.read(40961)
    need(sha(data)==BUNDLE_SHA,"Bundle digest mismatch")
    with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as t:
        a={}
        for m in t:
            need(m.name in ("receipt.json","config.json","layer.blob") and m.name not in a
                 and m.isfile() and 0<m.size<=40960,"Unsafe bundle member")
            a[m.name]=t.extractfile(m).read(m.size+1)
        need(set(a)=={"receipt.json","config.json","layer.blob"},"Bundle members missing")
    rec=json.loads(a["receipt.json"])
    expected={"candidate":CANDIDATE,"platform":CANDIDATE,"config":CONFIG,"base_config":BASE,
              "delta_blob":BLOB,"delta_bytes":15427,"tag":TAG,"source":SOURCE,
              "tree":"854e85a96c012e36764152ab14a8d7ce2739b696"}
    need(all(rec[k]==v for k,v in expected.items()),"Bundle metadata mismatch")
    config=a["config.json"]
    need(sha(config)==CONFIG and sha(a["layer.blob"])==BLOB and len(a["layer.blob"])==15427,"Candidate blob mismatch")
    cfg=json.loads(config)
    base=obj("image","inspect",BASE)
    layers=cfg["rootfs"]["diff_ids"]
    need(base["Id"]==BASE and base["RootFS"]["Layers"]==layers[:-1] and len(layers)==16
         and layers[-1]==DELTA and layers==rec["layers"],"Guest base layer mismatch")
    need(cfg["os"]=="linux" and cfg["architecture"]=="amd64"
         and cfg["config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Candidate config mismatch")
    for k in ("User","Entrypoint","Cmd","Env","WorkingDir","Volumes","ExposedPorts"):
        need(cfg["config"].get(k)==base["Config"].get(k),"Runtime config changed")
    need(subprocess.run(D+("image","inspect",TAG),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0,"Candidate tag already exists")
    need(subprocess.run(D+("image","inspect",CONFIG),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0,"Candidate config already loaded")
    with gzip.GzipFile(fileobj=io.BytesIO(a["layer.blob"])) as f:
        delta=f.read(8*1024*1024+1)
    need(len(delta)<=8*1024*1024 and sha(delta)==DELTA,"Uncompressed delta mismatch")
    WORK.mkdir(mode=0o700)
    old=WORK/"base.tar"
    with old.open("xb") as f:
        subprocess.run(D+("image","save",BASE),stdout=f,check=True,timeout=900)
    output=WORK/"candidate-load.tar"
    with tarfile.open(old,"r:") as source,tarfile.open(output,"x:") as target:
        def read(n,limit=4*1024*1024):
            m=source.getmember(n)
            need(m.isfile() and 0<m.size<=limit,"Unexpected base archive member")
            return source.extractfile(m).read(m.size+1)
        manifest=json.loads(read("manifest.json"))
        need(len(manifest)==1,"Unexpected base archive manifest")
        entry=manifest[0]
        need(sha(read(entry["Config"]))==BASE and len(entry["Layers"])==15,"Base archive config mismatch")
        names=[]
        for i,(name,h) in enumerate(zip(entry["Layers"],layers[:-1])):
            m=source.getmember(name)
            need(m.isfile() and m.size>0,"Unsafe base archive layer")
            with source.extractfile(m) as f:
                compressed=f.read(2)==b"\x1f\x8b"
                f.seek(0)
                if compressed:
                    with gzip.GzipFile(fileobj=f) as z:
                        actual=digest(z)
                else:
                    actual=digest(f)
            need(actual==h,"Existing base layer diffID mismatch")
            dest="layers/%02d.tar"%i
            names.append(dest)
            out=tarfile.TarInfo(dest)
            out.size=m.size
            out.mode=0o600
            with source.extractfile(m) as f:
                target.addfile(out,f)
        def add(name,b):
            m=tarfile.TarInfo(name)
            m.size=len(b)
            m.mode=0o600
            target.addfile(m,io.BytesIO(b))
        names.append("layers/15.tar")
        add(names[-1],delta)
        config_name=CONFIG[7:]+".json"
        add(config_name,config)
        add("manifest.json",json.dumps([{"Config":config_name,"RepoTags":[TAG],"Layers":names}]).encode())
    print("PASS: Reconstructed exact candidate config and 16 verified ordered layer diffIDs",flush=True)
    guard()
    need(state()==before and inventory("network")==networks and inventory("volume")==volumes,"Recovery environment changed before load")
    with (WORK/"load-attempted").open("xb") as f:
        f.write(b"exact image load only\n")
    docker("image","load","--input",str(output),timeout=900)
    loaded=obj("image","inspect",TAG)
    need(loaded["Id"]==CONFIG and loaded["RootFS"]["Layers"]==layers
         and loaded["Config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Loaded image identity mismatch")
    need(obj("image","inspect",BASE)["Id"]==BASE,"Original base changed")
    guard()
    need(state()==before and inventory("network")==networks and inventory("volume")==volumes,"Recovery environment changed")
    with (WORK/"PASS").open("xb") as f:
        f.write((CONFIG+"\n").encode())
    print("PASS: Exact candidate loaded; all 25 recovery container identities and network/volume metadata unchanged",flush=True)
    print("HOLD: Image load only; no database or application update",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,flush=True)
        print("HOLD: Preserve partials; no blind retry",flush=True)
        sys.exit(1)
