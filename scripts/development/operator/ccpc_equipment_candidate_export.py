#!/usr/bin/env python3
"""Export the exact accepted image and a bounded, non-secret offline delta.

The delta is not a new build. Guest reconstruction/load must independently
verify the original image config digest and all ordered rootfs diff IDs.
No live container/volume mutation, guest action or registry push.
"""
import gzip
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
DEV="frappe_docker_devcontainer-frappe-1"
RECEIPT=Path("/home/gani/.ccpc-equipment-build-zcgfcvjp/receipt.json")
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

def command(*args):
    return subprocess.check_output(args,timeout=60)

def inspect(ref):
    return json.loads(command("docker","image","inspect",ref))[0]

def live():
    o=json.loads(command("docker","inspect",DEV))[0]
    need(o["State"]["Running"],"Live DEVELOPMENT is not running")
    return (o["Id"],o["Image"],o["State"]["StartedAt"])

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
    need(sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()==1000
         and socket.gethostname().split(".")[0]=="ccpcerpserver","Wrong host/operator")
    os.umask(0o077)
    need(sys.argv[1:]==["owner-approved-equipment-release-rehearsal-2026-12-29"],"Wrong scope")
    need(shutil.disk_usage(Path.home()).free>=12*1024**3,"Insufficient export space")
    st=RECEIPT.lstat()
    need(RECEIPT.resolve()==RECEIPT and stat.S_ISREG(st.st_mode) and st.st_uid==1000
         and stat.S_IMODE(st.st_mode)==0o600 and st.st_size<65536,"Wrong build receipt")
    rec=unique(RECEIPT.read_bytes())
    need(all(rec[k]==v for k,v in {"base":BASE,"candidate":ID,"tag":TAG,"source":SOURCE,"tree":TREE,"delta":DELTA_FILES}.items()),"Build receipt mismatch")
    before=live()
    old,new=inspect(BASE_TAG),inspect(TAG)
    layers=rec["layers"]
    need(old["Id"]==BASE and new["Id"]==ID and old["RootFS"]["Layers"]==layers[:-1]
         and new["RootFS"]["Layers"]==layers and len(layers)==16 and layers[-1]==DELTA_DIFF,
         "Live immutable image identities changed")
    need(new["Config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Candidate source label mismatch")
    work=Path(tempfile.mkdtemp(prefix=".ccpc-equipment-image-",dir=Path.home()))
    print("PRIVATE EXPORT WORKSPACE:",work,flush=True)
    archive=work/"candidate-image.tar"
    with archive.open("xb") as f:
        subprocess.run(["docker","image","save",TAG],stdout=f,check=True,timeout=900)
        f.flush()
        os.fsync(f.fileno())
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
        cfg=unique(config)
        need(cfg["os"]=="linux" and cfg["architecture"]=="amd64" and cfg["rootfs"]["diff_ids"]==layers
             and cfg["config"]["Labels"]["org.ccpc.ccpcerp.sha"]==SOURCE,"Runtime image config mismatch")
        need(len(manifest["layers"])==len(layers),"OCI layer count mismatch")
        for d in manifest["layers"]:
            m=byname[blobpath(d["digest"])]
            need(m.isfile() and m.size==d["size"],"OCI layer size mismatch")
            with t.extractfile(m) as f:
                need(digest(f)==(d["digest"],d["size"]),"OCI layer digest mismatch")
        legacy=unique(read("manifest.json"))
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
    with archive.open("rb") as f:
        archive_sha,size=digest(f)
    bundle=work/"candidate-delta.tar"
    metadata={"candidate":ID,"platform":platform,"config":cfgdesc["digest"],"base":BASE,
              "base_config":BASE_CONFIG,"layers":layers,"delta_blob":last["digest"],"delta_bytes":len(delta),
              "tag":TAG,"source":SOURCE,"tree":TREE}
    with tarfile.open(bundle,"x:") as t:
        for name,data in (("receipt.json",json.dumps(metadata,sort_keys=True).encode()),("config.json",config),("layer.blob",delta)):
            m=tarfile.TarInfo(name)
            m.mode=0o600
            m.size=len(data)
            t.addfile(m,io.BytesIO(data))
    with bundle.open("rb") as f:
        bundle_sha,bundle_size=digest(f)
    need(inspect(TAG)["Id"]==ID and inspect(BASE_TAG)["Id"]==BASE and live()==before,"Existing image or DEVELOPMENT changed")
    result=dict(metadata,archive_sha256=archive_sha,archive_bytes=size,bundle_sha256=bundle_sha,bundle_bytes=bundle_size)
    (work/"receipt.json").write_text(json.dumps(result,sort_keys=True)+"\n")
    print("PASS: Exact OCI root, runtime manifest, config and all 16 layer hashes",flush=True)
    print("PASS: Exact six-file delta and unchanged DEVELOPMENT",flush=True)
    print("RECEIPT:",json.dumps(result,sort_keys=True),flush=True)
    print("HOLD: Image exported only; no guest load or deployment",flush=True)

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as e:
        print("STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,flush=True)
        print("HOLD: Preserve partial archive/workspace; no blind retry",flush=True)
        sys.exit(1)
