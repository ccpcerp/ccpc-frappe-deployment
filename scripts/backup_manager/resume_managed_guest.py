"""Resume only the verified empty-DB checkpoint; never rerun initial creation."""
import hashlib
from pathlib import Path
import sys

BLOB = "0fdfb57db04e80b2499f6103c87d33a1d27e9145"
SOURCE = Path("/home/ccpc-restore/.ccpc-restore-7c06/restore.py")
IDS = {
    "db": "ee72ea69f6846cddf33cedbdf93c1e4b3ffec8e7e2318ae9d1ad49047946fe92",
    "cache": "94b7902cbcdccfe366d18d7a25220b86a22943e22e16d24ca46ca6af0a4474b9",
    "queue": "13fbb85c8de83322719884d86681a23e1c17bc34270fbc33f291fd9ca9fc614a",
}


def transformed(raw):
    if hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()!=BLOB:
        raise RuntimeError("Original executor blob mismatch")
    s=raw.decode()
    def replace(start,end,new):
        nonlocal s
        if s.count(start)!=1 or s.count(end)!=1:
            raise RuntimeError("Original checkpoint code mismatch")
        a=s.index(start)
        b=s.index(end,a+len(start))
        s=s[:a]+new+s[b:]
    replace('    need(set(docker("ps","-aq","--no-trunc").decode().split())==old_ids,"Unexpected container inventory")', '    mounts=["--user"',
'''    private(WORK)
    need(set(p.name for p in WORK.iterdir())=={"before.json","db.env","db.id","cache.id","queue.id"},"Unexpected checkpoint files")
    recorded=json.loads((WORK/"before.json").read_bytes())
    for row in recorded.values():
        row[3]=sorted(row[3],key=lambda m:json.dumps(m,sort_keys=True))
    need(recorded==json.loads(json.dumps(old)),"Original lab fingerprint changed")
    ids='''+repr(IDS)+'''
    need(all((WORK/(n+".id")).read_text().strip()==cid for n,cid in ids.items()),"Recorded container ID mismatch")
    need(set(docker("ps","-aq","--no-trunc").decode().split())==old_ids|set(ids.values()),"Unexpected resumed inventory")
    need(shutil.disk_usage("/").free>=10*1024**3,"Insufficient storage")
    for image in (APP,DB,REDIS):
        o=obj("image","inspect",image)
        need(o["Id"]==image and o["Architecture"]=="amd64" and o["Os"]=="linux","Pinned image absent")
    n=obj("network","inspect",NET)
    net=n["Id"]
    need(n["Name"]==NET and n["Driver"]=="bridge" and n["Internal"]
         and n["Labels"]["ccpc.restore"]==P and n["Options"]["com.docker.network.bridge.name"]==BRIDGE
         and [x["Subnet"] for x in n["IPAM"]["Config"]]==[SUBNET],"Wrong resumed network")
    for v in ("db","cache","queue","sites","logs"):
        o=obj("volume","inspect",P+"-"+v)
        mp=Path("/var/lib/ccpc-recovery-docker/volumes")/(P+"-"+v)/"_data"
        need(o["Name"]==P+"-"+v and o["Driver"]=="local" and o["Labels"]["ccpc.restore"]==P
             and o["Mountpoint"]==str(mp) and mp.resolve()==mp,"Wrong resumed volume")
        if v in ("sites","logs"):
            need(not any(mp.iterdir()),"Existing site/log content; preserve")
    schema,key,sql,attachments=validate(archive_bytes())
    os.umask(0o077)
    print("PASS: Exact retained checkpoint, images, volumes and backup",flush=True)
''')
    replace('    rootpw=secrets.token_hex(32)', '    def sqlroot(data):',
'''    dbpw=secrets.token_hex(32)
    guard()
    need(all(check(n)["State"]["Running"] for n in ids),"Retained data service stopped")
''')
    marker='    sqlroot(sql)\n'
    if s.count(marker)!=1:
        raise RuntimeError("Import checkpoint mismatch")
    s=s.replace(marker,'''    need(sqlroot(("SELECT COUNT(*) FROM mysql.user WHERE User='"+schema+"';").encode()).strip()==b"0","Existing application account; preserve")
    need(sqlroot(b"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID<>CONNECTION_ID() AND COMMAND<>'Daemon';").strip()==b"0","Unexpected DB client; preserve")
    guard()
    write(WORK/"resume-started",b"approved empty DB import\\n")
    print("BEGIN: Native import into retained empty dedicated DB",flush=True)
    sqlroot(sql)
''')
    mount_expr='o["State"]["StartedAt"],o["Mounts"])'
    if s.count(mount_expr)!=1:
        raise RuntimeError("Original mount fingerprint code mismatch")
    s=s.replace(mount_expr,'o["State"]["StartedAt"],sorted(o["Mounts"],key=lambda m:json.dumps(m,sort_keys=True)))')
    return s


if __name__=="__main__":
    try:
        # The original executor independently checks the same approval and guest identity.
        exec(compile(transformed(SOURCE.read_bytes()),str(SOURCE),"exec"),{"__name__":"__main__","__file__":str(SOURCE)})
    except Exception as e:
        print("STOP: Resume preparation:",str(e) if type(e) is RuntimeError else type(e).__name__,flush=True)
        print("HOLD: Preserve checkpoint; no blind retry",flush=True)
        sys.exit(1)
