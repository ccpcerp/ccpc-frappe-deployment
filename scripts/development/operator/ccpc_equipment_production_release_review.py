"""Read-only production release review. No admission, deployment, backup capture, mount or service changes."""
import csv
import gzip
import tarfile
import shutil
from datetime import datetime, timezone
import io
import sys
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess

RUN=Path("/var/lib/ccpc-phase1-private/run-1d8bed4df5d4e30f")
PREFIX="ccpc_phase1_20261203"
NET=PREFIX+"_data"
BENCH="/home/frappe/frappe-bench"
D=("docker","--host","unix:///var/run/docker.sock")
APP_IMAGES={"sha256:734b2ab96ad594a270a5878bd1b5d4df63325bd5ef4c6066b834661dd925209c",
            "sha256:be17f0ab26d5dd288a87e0a0d6eaf53d6a736e624195df8802f456f58e9705f3"}
DB_IMAGE="sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4"

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

def read_private(p,dir=False):
    s=p.lstat()
    need((stat.S_ISDIR(s.st_mode) if dir else stat.S_ISREG(s.st_mode))
         and s.st_uid==0 and not s.st_mode&0o077,"Unsafe admission receipt")
    return None if dir else p.read_bytes()

def docker(*args):
    q=subprocess.run(D+args,capture_output=True,timeout=30)
    need(q.returncode==0,"Docker read-only inspection failed")
    return q.stdout.decode().strip()

FIELDS=("equipment_number","equipment_description","company","department","section","status",
        "manufacturer","model","serial_number","criticality","motor_power","motor_fla","motor_rpm",
        "voltage","equipment_rpm","capacity","capacity_unit","physical_location")
LABELS=("Equipment Number","Equipment Description","Company","Department","Section","Status",
        "Manufacturer","Model","Serial Number","Criticality","Motor Power (KW)","Motor FLA","Motor RPM",
        "Voltage","Equipment RPM","Capacity","Capacity Unit","Physical Location")
NUMBERS={"motor_power","motor_fla","motor_rpm","equipment_rpm","capacity"}

def manifest():
    need(len(sys.argv)==2,"Supply the private accepted CSV path")
    p=Path(sys.argv[1]).expanduser()
    # A root read of an operator-supplied file is allowed only for an ordinary
    # private file owned by the invoking sudo user; never follow symlinks.
    need(p.is_absolute() and p.resolve()==p,"Use a real absolute CSV path")
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        st=os.fstat(stream.fileno())
        owner=int(os.environ.get("SUDO_UID","0"))
        need(stat.S_ISREG(st.st_mode) and st.st_uid==owner and not st.st_mode&0o077
             and 0<st.st_size<=2*1024*1024,"Unsafe private manifest")
        raw=stream.read(2*1024*1024+1)
    need(len(raw)==st.st_size and hashlib.sha256(raw).hexdigest()=="bec40910ec27871289634b0a5c59cf74f152e3df2b9b8a26ac7b08846b31eb44","Exact accepted manifest digest mismatch")
    rows=list(csv.reader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True))
    need(rows and len(rows)<=113,"Unexpected manifest row count")
    labels=dict(zip(LABELS,FIELDS))
    header=[labels.get(x.strip(),x.strip()) for x in rows[0]]
    # Accept only the exact canonical 18 fields (any order), with optional ID
    # blank or equal to tag. No mapping or specification inference.
    need(len(header)==len(set(header)) and set(header) in (set(FIELDS),set(FIELDS)|{"ID"},set(FIELDS)|{"name"}),
         "CSV header must contain the 18 reviewed Equipment fields")
    result=[]
    for line in rows[1:]:
        if not any(line):
            continue
        need(len(line)==len(header),"CSV row width mismatch")
        row=dict(zip(header,line))
        identity=row.pop("ID",row.pop("name",""))
        need(not identity or identity==row["equipment_number"],"Manifest ID does not equal tag")
        for key,value in row.items():
            need(len(value)<=140 and not any(ord(ch)<32 for ch in value) and value==value.strip(),
                 "Manifest contains invalid or unreviewed whitespace")
        need(all(row[k] for k in ("equipment_number","equipment_description","company","department","status")),
             "Required equipment field missing")
        need(row["status"] in ("Active","Inactive","Decommissioned") and
             row["criticality"] in ("","Critical","Major","Minor") and
             row["capacity_unit"] in ("","TPH","kg/hr","m³/hr","L/min","GPM","CFM"),"Unexpected select value")
        for k in NUMBERS:
            try:
                n=Decimal(row[k] or "0")
            except InvalidOperation:
                raise RuntimeError("Invalid numeric specification")
            need(n.is_finite() and n>=0 and (k not in ("motor_rpm","equipment_rpm") or n==n.to_integral_value()),
                 "Invalid numeric specification")
        result.append(row)
    need(len(result)==111 and len({r["equipment_number"] for r in result})==111,
         "Expected exactly 111 distinct accepted equipment rows")
    return result

def main():
    need(os.getuid()==0 and socket.gethostname().split(".")[0]=="ccpcerp-prod","Wrong host or operator")
    for p in (RUN.parent,RUN,RUN/"startup-attempt",RUN/"proxy-attempt"):
        read_private(p,True)
    for p in (RUN/"proxy-attempt"/"PUBLIC_ADMISSION_ATTEMPTED",RUN/"proxy-attempt"/"PROXY_PING_PASS",
              RUN/"startup-attempt"/"APPS_STARTED_PASS"):
        read_private(p)
    ids=json.loads(read_private(RUN/"candidate-ids.json"))
    need(set(ids)=={"db","redis-cache","redis-queue"},"Wrong data receipt")
    for name in ("backend","websocket","frontend"):
        ids[name]=read_private(RUN/"startup-attempt"/(name+".id")).decode().strip()
    need(len(set(ids.values()))==6 and all(re.fullmatch("[0-9a-f]{64}",x) for x in ids.values()),
         "Invalid admitted identities")
    def inspect(cid):
        return json.loads(docker("inspect","--type","container",cid))[0]
    def guard():
        for name,cid in ids.items():
            o=inspect(cid)
            need(o["Id"]==cid and o["Name"]=="/"+PREFIX+"-"+name and o["State"]["Running"]
                 and o["Config"]["Labels"].get("ccpc.run")==RUN.name
                 and set(o["NetworkSettings"]["Networks"])=={NET}
                 and not o["HostConfig"].get("PortBindings") and not o["HostConfig"]["Privileged"],
                 "Admitted container identity changed")
            if name in ("backend","websocket","frontend"):
                need(o["Image"] in APP_IMAGES and
                     {(m.get("Name"),m["Destination"],m["RW"],m["Type"]) for m in o["Mounts"]}==
                     {(PREFIX+"_sites",BENCH+"/sites",True,"volume"),
                      (PREFIX+"_logs",BENCH+"/logs",True,"volume")},
                     "Unexpected application image or mounts")
            elif name=="db":
                need(o["Image"]==DB_IMAGE and
                     {m.get("Name") for m in o["Mounts"] if m["Type"]=="volume"}=={PREFIX+"_db-data"},
                     "Unexpected DB storage")
        net=json.loads(docker("network","inspect",NET))[0]
        need(net["Internal"] and set(net["Containers"])==set(ids.values()),"Unexpected network membership")
        need(set(docker("ps","-q","--no-trunc").splitlines())==set(ids.values()),"Unexpected running containers")
        need(inspect(ids["frontend"])["NetworkSettings"]["Networks"][NET]["IPAddress"]=="172.22.0.7",
             "Frontend identity changed")
    rows=manifest()
    print("PRIVATE CSV STRUCTURE AND 111 DISTINCT TAGS: PASS",flush=True)
    print("OPTIONAL BLANK FIELD COUNTS:",json.dumps({k:sum(not r[k] for r in rows) for k in FIELDS if k not in ("equipment_number","equipment_description","company","department","status")},sort_keys=True),flush=True)
    print("EXPLICIT NUMERIC ZERO COUNTS:",json.dumps({k:sum(bool(r[k]) and Decimal(r[k])==0 for r in rows) for k in sorted(NUMBERS)},sort_keys=True),flush=True)
    guard()
    before={n:(inspect(cid)["State"]["StartedAt"],inspect(cid)["Image"]) for n,cid in ids.items()}
    print("ADMITTED SIX CONTAINERS AND ISOLATION: PASS",flush=True)
    ip=inspect(ids["db"])["NetworkSettings"]["Networks"][NET]["IPAddress"]
    cmd=D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites",
           ids["backend"],BENCH+"/env/bin/python","-B","-c",PROBE,ip)
    q=subprocess.run(cmd,input=json.dumps(rows,ensure_ascii=False).encode(),capture_output=True,timeout=90)
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:PASS|HOLD|TRUE|FALSE|[0-9]+|OLD RELEASE|REVIEW CANDIDATE|OTHER|[0-9a-f]{40}|[A-Za-z_][A-Za-z0-9_]* AT LINE [0-9]+)",line):
            print(line,flush=True)
    guard()
    need(q.returncode==0 and b"PRIVATE EQUIPMENT COMPARISON COMPLETE: PASS" in q.stdout.splitlines()
         and b"COLLISION AND MASTER LINK GATE: PASS" in q.stdout.splitlines()
         and b"NEW EQUIPMENT TAGS: 111" in q.stdout.splitlines(),"Inventory stopped or conflicts; no deployment or import")
    print("PRODUCTION FREE BYTES HOME:",shutil.disk_usage("/home/ccpcadmin").free,flush=True)
    root=json.loads(docker("info","--format","{{json .DockerRootDir}}"))
    print("DOCKER FREE BYTES:",shutil.disk_usage(root).free,flush=True)
    review_backup(ids["db"])
    guard()
    need(all((inspect(cid)["State"]["StartedAt"],inspect(cid)["Image"])==before[n] for n,cid in ids.items()),"Runtime changed during review")
    print("READ ONLY RELEASE REVIEW COMPLETE: PASS",flush=True)
    print("HOLD: No maintenance or image load authorized; freshness comparison is observational only",flush=True)

def review_backup(db):
    # Exact independently staged/read-back archive previously restored.
    stage=RUN/"restore-stage-4a049a62e9424365bd3103e6f43c3ff7"
    read_private(stage,True)
    archive=stage/"managed-backup.tar"
    st=archive.lstat()
    need(archive.resolve()==archive and stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077 and st.st_size==1259520,"Backup archive identity changed")
    with os.fdopen(os.open(archive,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        raw=f.read(1259521)
    need(len(raw)==1259520 and hashlib.sha256(raw).hexdigest()=="22e9e36a7c94e148a7db4b6fd4cb9940ed60d003a2169a86b3f3edd2511dd101","Backup archive digest mismatch")
    members={"database.sql.gz","public-files.tar","private-files.tar","site-config.json","recovery.json","manifest.json","COMPLETE"}
    with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as t:
        a={}
        for m in t:
            need(m.name in members and m.name not in a and m.isfile() and 0<m.size<=1259520,"Unexpected backup member")
            a[m.name]=t.extractfile(m).read(m.size+1)
        need(set(a)==members,"Backup members missing")
    need(hashlib.sha256(a["manifest.json"]).hexdigest()=="eda1129592bb50e26265f7a54cd69040f81253d78f1690c5cb902a5458ef16f6","Backup manifest mismatch")
    cfg=json.loads(a["site-config.json"])
    need(set(cfg)=={"common","site"},"Backup config format changed")
    schema=cfg["site"]["db_name"]
    need(re.fullmatch("[A-Za-z0-9_]{1,64}",schema),"Invalid archived database identity")
    volume=json.loads(docker("volume","inspect",PREFIX+"_sites"))[0]
    need(volume["Name"]==PREFIX+"_sites" and volume["Driver"]=="local","Unexpected sites volume")
    sites=Path(volume["Mountpoint"])
    need(sites.is_absolute() and sites.is_dir() and sites.resolve()==sites,"Unexpected sites path")
    site=sites/"ccpcerp.local"
    current={"common":json.loads((sites/"common_site_config.json").read_bytes()),"site":json.loads((site/"site_config.json").read_bytes())}
    need(current["site"]["db_name"]==schema,"Current database identity differs")
    print("BACKUP ARCHIVE INTEGRITY: PASS",flush=True)
    print("BACKUP CAPTURE UTC: 2026-12-28T09:31:08.074363+00:00",flush=True)
    print("BACKUP AGE MINUTES:",int((datetime.now(timezone.utc)-datetime.fromisoformat("2026-12-28T09:31:08.074363+00:00")).total_seconds()/60),flush=True)
    print("CURRENT CONFIG VS BACKUP:", "MATCH" if current==cfg else "DIFFERENT",flush=True)
    def tree_digest(root):
        need(root.is_dir() and root.resolve()==root,"Attachment root missing or unsafe")
        result={}
        for p in root.rglob("*"):
            st=p.lstat()
            rel=p.relative_to(root).as_posix()
            if stat.S_ISDIR(st.st_mode):
                result[rel]=None
            else:
                need(stat.S_ISREG(st.st_mode),"Unsupported live attachment entry")
                h=hashlib.sha256()
                with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
                    before=os.fstat(f.fileno())
                    for data in iter(lambda:f.read(1024*1024),b""):
                        h.update(data)
                    after=os.fstat(f.fileno())
                need((before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_ino,after.st_size,after.st_mtime_ns),"Attachment changed during read")
                result[rel]=(before.st_size,h.hexdigest())
        return result
    def archive_tree(data):
        out={}
        with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as t:
            for m in t:
                name=m.name.rstrip("/")
                if name=="files":
                    need(m.isdir(),"Invalid attachment root")
                    continue
                need(name.startswith("files/") and all(x not in ("",".","..") for x in name.split("/")),"Unsafe archived attachment")
                rel=name[6:]
                need(rel not in out and (m.isdir() or m.isfile()),"Invalid attachment entry")
                if m.isdir():
                    out[rel]=None
                else:
                    b=t.extractfile(m).read(m.size+1)
                    need(len(b)==m.size,"Truncated archived file")
                    out[rel]=(m.size,hashlib.sha256(b).hexdigest())
        return out
    for kind in ("public","private"):
        expected=archive_tree(a[kind+"-files.tar"])
        actual=tree_digest(site/kind/"files")
        print(kind.upper()+" ATTACHMENTS VS BACKUP:","MATCH" if actual==expected else "DIFFERENT",flush=True)
    # Consistent InnoDB snapshot without the production backup's global read lock.
    # Compare all dump bytes except completion time. Differences may be normal
    # (e.g. sessions or dump representation); never treat a mismatch as proof
    # of loss or silently ignore it. No consistent joint DB/file barrier here.
    with gzip.GzipFile(fileobj=io.BytesIO(a["database.sql.gz"])) as f:
        old=f.read(128*1024**2+1)
    def normalized(data):
        footer=re.search(rb"(?m)^-- Dump completed on [0-9]{4}-[0-9]{2}-[0-9]{2} +[0-9]{1,2}:[0-9]{2}:[0-9]{2}\r?\n?\Z",data)
        need(0<len(data)<=128*1024**2 and footer is not None,"Unexpected SQL dump format")
        return data[:footer.start()]
    q=subprocess.run(D+("exec",db,"sh","-ec",'export MYSQL_PWD="$(cat /run/secrets/mariadb-root-password)"; exec mariadb-dump --protocol=socket -uroot --single-transaction --skip-lock-tables --quick --routines --events --triggers --databases "$1"',"sh",schema),capture_output=True,timeout=300)
    need(q.returncode==0,"Read-only database snapshot failed")
    print("CURRENT SQL VS BACKUP:","MATCH" if normalized(q.stdout)==normalized(old) else "DIFFERENT",flush=True)


PROBE=r"""
import hashlib
import json
import socket
import sys
from decimal import Decimal
from pathlib import Path
import frappe

def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)

frappe.init(site="ccpcerp.local",sites_path=".")
try:
    c=frappe.conf
    need(c.db_host=="phase1-db" and c.db_port==3306
         and socket.gethostbyname(c.db_host)==sys.argv[1]
         and c.redis_cache=="redis://phase1-cache:6379"
         and c.redis_queue==c.redis_socketio=="redis://phase1-queue:6379"
         and c.pause_scheduler==c.disable_scheduler==1,"Wrong effective site configuration")
    frappe.connect()
    db=frappe.db
    db.rollback()
    db.sql("SET SESSION TRANSACTION READ ONLY")
    db.rollback()
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Wrong site database")
    need(db.sql("SELECT @@tx_read_only")[0][0]==1,"Read-only session not established")
    need(not any(v for k,v in c.items() if k.startswith("ccpc_intercompany_")),"Billing activation present")
    print("NATIVE SITE AND READ ONLY DB SESSION: PASS",flush=True)
    source=Path("/home/frappe/frappe-bench/apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json").read_bytes()
    blob=hashlib.sha1(("blob "+str(len(source))+chr(0)).encode()+source).hexdigest()
    print("EQUIPMENT SOURCE BLOB:",blob,flush=True)
    print("EQUIPMENT SOURCE:",{"956fc17244eca20c50ef093170822e48e7c933a9":"OLD RELEASE",
           "b9ff26b8de5f665b97db552f58f0e72e2dee6ce8":"REVIEW CANDIDATE"}.get(blob,"OTHER"),flush=True)
    enabled=bool(frappe.get_meta("Equipment Registry",cached=False).allow_import)
    print("EQUIPMENT IMPORT ENABLED:","TRUE" if enabled else "FALSE",flush=True)
    need(blob=="956fc17244eca20c50ef093170822e48e7c933a9","Production source is not old release")
    need(not enabled,"Equipment import state changed")
    print("OLD RELEASE AND IMPORT DISABLED: PASS",flush=True)
    rows=json.load(sys.stdin)
    need(isinstance(rows,list) and len(rows)==111,"Wrong manifest")
    fields=tuple(rows[0])
    need(all(set(r)==set(fields) for r in rows),"Manifest fields differ")
    table=chr(96)+"tabEquipment Registry"+chr(96)
    numbers={"motor_power","motor_fla","motor_rpm","equipment_rpm","capacity"}
    need(set(fields)=={"equipment_number","equipment_description","company","department","section","status",
              "manufacturer","model","serial_number","criticality","motor_power","motor_fla","motor_rpm",
              "voltage","equipment_rpm","capacity","capacity_unit","physical_location"},"Wrong manifest fields")
    # The native MariaDB column collation, not Python lowercasing, decides
    # whether tags collide. Compare pairwise input via SQL using column
    # character set and collation validated from information_schema.
    col=db.sql("SELECT CHARACTER_SET_NAME,COLLATION_NAME FROM information_schema.COLUMNS "
               "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='equipment_number'",
               ("tabEquipment Registry",))
    import re
    need(len(col)==1 and all(re.fullmatch("[A-Za-z0-9_]+",v or "") for v in col[0]),"Unknown tag collation")
    charset,collation=col[0]
    tags=[r["equipment_number"] for r in rows]
    expr="CONVERT(%s USING "+charset+") COLLATE "+collation
    tag_union=" UNION ALL ".join("SELECT "+expr+" AS tag" for _ in tags)
    duplicates=db.sql("SELECT COUNT(*)-COUNT(DISTINCT tag) FROM ("+tag_union+") AS input_tags",tuple(tags))[0][0]
    print("MANIFEST COLLATION DUPLICATES:",duplicates,flush=True)
    need(not duplicates,"Input tags collide under production collation")
    missing=identical=conflicts=invalid=0
    differences={f:0 for f in fields}
    def canon(k,value):
        if k in numbers:
            return Decimal(str(value or 0))
        return "" if value is None else str(value)
    need(db.count("Equipment Registry")==2,"Production inventory changed since accepted inspection")
    print("EXISTING PRODUCTION EQUIPMENT:",2,flush=True)
    for row in rows:
        company=row["company"]
        department=row["department"]
        dep=db.get_value("Department",department,["name","company","disabled","is_group"],as_dict=True)
        sec=db.get_value("CCPC Section",row["section"],["name","company","department","disabled"],as_dict=True) if row["section"] else None
        valid=(db.get_value("Company",company,"name")==company and dep and dep.name==department
               and dep.company==company and not dep.disabled and not dep.is_group
               and (not row["section"] or sec and sec.name==row["section"] and sec.company==company
                    and sec.department==department and not sec.disabled))
        if not valid:
            invalid+=1
        matches=db.sql("SELECT name,"+",".join(chr(96)+f+chr(96) for f in fields)
                       +" FROM "+table+" WHERE equipment_number=%s OR name=%s",
                       (row["equipment_number"],row["equipment_number"]),as_dict=True)
        if not matches:
            missing+=1
            continue
        need(len(matches)==1,"Ambiguous production equipment identity")
        old=matches[0]
        changed=[k for k in fields if canon(k,old[k])!=canon(k,row[k])]
        if old.name==row["equipment_number"] and not changed:
            identical+=1
        else:
            conflicts+=1
            for k in changed:
                differences[k]+=1
    print("NEW EQUIPMENT TAGS:",missing,flush=True)
    print("EXACT EXISTING MATCHES:",identical,flush=True)
    print("CONFLICTING EXISTING TAGS:",conflicts,flush=True)
    print("INVALID COMPANY DEPARTMENT SECTION LINKS:",invalid,flush=True)
    print("EXISTING FIELD DIFFERENCES:",sum(differences.values()),flush=True)
    need(missing+identical+conflicts==111,"Incomplete manifest comparison")
    print("COLLISION AND MASTER LINK GATE:","PASS" if not conflicts and not invalid else "HOLD",flush=True)
    print("PRIVATE EQUIPMENT COMPARISON COMPLETE: PASS",flush=True)
except Exception as exc:
    import traceback
    frames=traceback.extract_tb(exc.__traceback__)
    frame=next((x for x in reversed(frames) if x.filename=="<string>"),None)
    print("NATIVE PROBE ERROR:",type(exc).__name__+" AT LINE "+str(frame.lineno if frame else 0),flush=True)
    raise
finally:
    if getattr(frappe.local,"db",None):
        frappe.db.rollback()
    frappe.destroy()
"""
if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is RuntimeError else type(exc).__name__,flush=True)
        raise SystemExit(1)
