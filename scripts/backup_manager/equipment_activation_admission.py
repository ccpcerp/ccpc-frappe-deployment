#!/usr/bin/env python3
"""Read-only Equipment release admission library; not an activation entrypoint.
Reuse accepted backup enrollment and manifests. Never stop services, mount NAS,
create containers, or write to the database. Caller holds maintenance lock for
the held-state check; active-state observations are not cutover authorization.
"""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile

FINAL_BLOB="1076c1d3a1f98efeb542b97b2e773d46feda20e0"
SET="c8b669e4ab9641a4970c274563a79e4a"
MANIFEST="e473e46b64fcdc2c9092647b34523773078f3c1c60c50a8752cb2b1bc033a14d"
CAPTURED="2026-12-29T08:22:23.587255+00:00"
RUN="4df1b2a30cd74e9c95be7f88d6c1a290"
AUTH="297982254e9034bc512c59afa5d17df49df948444dad0c20448f96ac0c96f85a"
REVIEW_BLOB="af930db90ae194a2e90506eb9f589bbb4e69732a"
MAX_SQL=128*1024**2

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def pinned(path,blob):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        st=os.fstat(f.fileno())
        need(stat.S_ISREG(st.st_mode) and 0<st.st_size<=1024*1024,"Unsafe reviewed source")
        data=f.read(1024*1024+1)
    need(len(data)==st.st_size and hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==blob,"Reviewed source mismatch")
    env={"__name__":"equipment_admission_library","__file__":str(path)}
    exec(compile(data,str(path),"exec"),env)
    return env

def load(final,recovered,review,launcher):
    lib=pinned(final,FINAL_BLOB)
    old=lib["load"](recovered)
    epoch=old["load_review"](review)
    env,m=epoch["load_launcher"](launcher)
    return lib,old,epoch,env,m

def history(lib,m,record):
    sc=m["service_control"];t=m["active_target"];fc=m["first_capture"]
    need(sc.record_id(record)==lib["RECORD"]==fc.EXPECTED_RECORD,"Wrong enrollment")
    expected={lib["PRIOR"]:(lib["PRIOR_SET"],lib["PRIOR_MANIFEST"],lib["PRIOR_AUTH"]),
              RUN:(SET,MANIFEST,AUTH)}
    need({p.name for p in fc.RUNS.iterdir()}==set(expected)
         and {p.name for p in fc.SETS.iterdir()}=={v[0] for v in expected.values()},"Unexpected backup history")
    fc.prior_runs(fc.RUNS/"not-an-existing-run")
    for run,(sid,digest,authorization) in expected.items():
        auth=m["websocket_authorization"].WebsocketAuthorization(
            fc.RUNS/run,run,lib["RECORD"],record["services"]["websocket"]["id"],authorization)
        auth.verify_historical(lib["RECORD"],auth.cid)
        local=json.loads(t.trusted_file(fc.RUNS/run/"local-receipt.json"))
        nas=json.loads(t.trusted_file(fc.RUNS/run/"nas-receipt.json"))
        need(local==nas and local["run_id"]==sid and local["manifest"]==digest
             and m["backup_set"].verify(fc.SETS/sid,lib["RECORD"],digest)==local,"Backup receipt mismatch")
        if run==RUN:
            need(local["captured_at"]==CAPTURED,"Unexpected capture time")
    lib["stage"](m)
    return fc.SETS/SET

def prepare(final,recovered,review,launcher):
    """Caller must hold the existing maintenance lock for subsequent checks."""
    lib,old,epoch,env,m=load(final,recovered,review,launcher)
    return lib,old,epoch,env,m

def admit(lib,old,epoch,env,m):
    """Caller holds sc.LOCK. Checks original live target, candidate and backup."""
    record=old["configure"](epoch,env,m)
    lib["active"](m,record)
    backup=history(lib,m,record)
    t=m["active_target"]
    ids={n:v["id"] for n,v in record["services"].items()}
    need(set(t.docker("ps","-q","--no-trunc").splitlines())==set(ids.values()),"Unexpected running services")
    profiles={}
    for n in t.APPS:
        o=json.loads(t.docker("inspect",ids[n]))[0]
        c=o["Config"];h=o["HostConfig"];ep=o["NetworkSettings"]["Networks"][t.NET]
        need("phase1-"+n in (ep.get("Aliases") or []) and not h.get("PortBindings")
             and not h["Privileged"] and h["RestartPolicy"]["Name"]=="no","Unexpected app runtime")
        profiles[n]={"id":ids[n],"ip":ep["IPAddress"],"aliases":sorted(ep["Aliases"]),
                     "command":c["Cmd"],"entrypoint":c["Entrypoint"],"user":c["User"],
                     "workdir":c["WorkingDir"],"env":c["Env"],"mounts":o["Mounts"]}
    need(len({v["ip"] for v in profiles.values()})==3 and profiles["frontend"]["ip"]=="172.22.0.7","Unexpected app IPs")
    # Return private configuration to a later reviewed caller; never print it.
    return record,backup,profiles

def attachments(root):
    need(root.is_dir() and root.resolve()==root,"Unsafe attachment tree")
    out={}
    for p in root.rglob("*"):
        st=p.lstat()
        name=p.relative_to(root).as_posix()
        if stat.S_ISDIR(st.st_mode):
            out[name]=None
        else:
            need(stat.S_ISREG(st.st_mode),"Unsupported attachment type")
            h=hashlib.sha256()
            with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
                before=os.fstat(f.fileno())
                for data in iter(lambda:f.read(1024*1024),b""):
                    h.update(data)
                after=os.fstat(f.fileno())
            need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==
                 (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),"Attachment changed during read")
            out[name]=(before.st_size,h.hexdigest())
    return out

def archived(path):
    out={}
    with tarfile.open(path,"r:") as t:
        for m in t:
            name=m.name.rstrip("/")
            if name=="files":
                need(m.isdir(),"Invalid archive root")
                continue
            need(name.startswith("files/") and all(x not in ("",".","..") for x in name.split("/")),"Unsafe archived attachment")
            name=name[6:]
            need(name not in out and (m.isdir() or m.isfile()),"Unexpected archive entry")
            if m.isdir():
                out[name]=None
            else:
                h=hashlib.sha256()
                size=0
                with t.extractfile(m) as f:
                    for data in iter(lambda:f.read(1024*1024),b""):
                        h.update(data);size+=len(data)
                need(size==m.size,"Truncated archived file")
                out[name]=(size,h.hexdigest())
    return out

def files_match(record,backup):
    sites=Path(record["volumes"]["sites"])
    site=sites/"ccpcerp.local"
    current={"common":json.loads((sites/"common_site_config.json").read_bytes()),
             "site":json.loads((site/"site_config.json").read_bytes())}
    result={"configuration":current==json.loads((backup/"site-config.json").read_bytes())}
    for kind in ("public","private"):
        result[kind]=attachments(site/kind/"files")==archived(backup/(kind+"-files.tar"))
    return result

def normalized(data):
    footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",data)
    need(0<len(data)<=MAX_SQL and footer is not None,"Incomplete or oversized native SQL")
    return data[:footer.start()]

def held_freshness(m,record,backup,assert_held):
    """Only for a future explicitly approved cutover, NOT a live preflight.
    Require real verified lifecycle hold and writer checks immediately before
    and after the exact native dump command. No silent exclusion of tables.
    """
    t=m["active_target"]
    assert_held()
    need(t.probe(tuple(reversed(t.APPS)),"inactive")==record,"Target not fully held")
    need(set(t.docker("ps","-q","--no-trunc").splitlines())==
         {record["services"][n]["id"] for n in t.DATA},"Unexpected active services in hold")
    with gzip.open(backup/"database.sql.gz","rb") as f:
        original=normalized(f.read(MAX_SQL+1))
    cmd=m["capture_local"].dump_command(record["services"]["db"]["id"],record["database"])
    q=subprocess.run(cmd,capture_output=True,timeout=900)
    need(q.returncode==0,"Native held snapshot failed")
    equal=normalized(q.stdout)==original
    files=files_match(record,backup)
    assert_held()
    need(t.probe(tuple(reversed(t.APPS)),"inactive")==record,"Held identity changed")
    need(equal and all(files.values()),"Fresh checkpoint differs; separate recapture or reconciliation required")
    return hashlib.sha256(original).hexdigest()

def manifest_review(path,csv,record):
    """Native old-release duplicate/master-link verification, active state only."""
    lib=pinned(path,REVIEW_BLOB)
    import sys
    original=sys.argv
    try:
        sys.argv=[str(path),str(csv)]
        rows=lib["manifest"]()
    finally:
        sys.argv=original
    cid=record["services"]["backend"]["id"]
    db=record["services"]["db"]["id"]
    bench=lib["BENCH"];D=lib["D"]
    ip=json.loads(lib["docker"]("inspect",db))[0]["NetworkSettings"]["Networks"][lib["NET"]]["IPAddress"]
    q=subprocess.run(D+("exec","-i","--user","1000:1000","--workdir",bench+"/sites",
                         cid,bench+"/env/bin/python","-B","-c",lib["PROBE"],ip),
                     input=json.dumps(rows,ensure_ascii=False).encode(),capture_output=True,timeout=90)
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:PASS|HOLD|TRUE|FALSE|[0-9]+|OLD RELEASE|REVIEW CANDIDATE|OTHER|[0-9a-f]{40}|[A-Za-z_][A-Za-z0-9_]* AT LINE [0-9]+)",line):
            print(line,flush=True)
    need(q.returncode==0 and {b"PRIVATE EQUIPMENT COMPARISON COMPLETE: PASS",b"COLLISION AND MASTER LINK GATE: PASS",b"NEW EQUIPMENT TAGS: 111",b"EXISTING PRODUCTION EQUIPMENT: 2"}<=set(q.stdout.splitlines()),"Native current manifest admission failed")
    return rows
