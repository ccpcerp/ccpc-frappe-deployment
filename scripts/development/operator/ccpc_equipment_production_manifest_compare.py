"""Compare a private previously accepted 111-row equipment CSV with production; never insert or update."""
import csv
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
    need(len(raw)==st.st_size,"Manifest size changed")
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
    guard()
    print("ADMITTED SIX CONTAINERS AND ISOLATION: PASS",flush=True)
    ip=inspect(ids["db"])["NetworkSettings"]["Networks"][NET]["IPAddress"]
    cmd=D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites",
           ids["backend"],BENCH+"/env/bin/python","-B","-c",PROBE,ip)
    q=subprocess.run(cmd,input=json.dumps(rows,ensure_ascii=False).encode(),capture_output=True,timeout=90)
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:PASS|HOLD|TRUE|FALSE|[0-9]+|OLD RELEASE|REVIEW CANDIDATE|OTHER)",line):
            print(line,flush=True)
    guard()
    need(q.returncode==0 and b"PRIVATE EQUIPMENT COMPARISON COMPLETE: PASS" in q.stdout.splitlines(),
         "Inventory stopped; no deployment or import")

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
    need(db.sql("SELECT DATABASE()")[0][0]==c.db_name,"Wrong site database")
    need(db.sql("SELECT @@tx_read_only")[0][0]==1,"Read-only session not established")
    print("NATIVE SITE AND READ ONLY DB SESSION: PASS",flush=True)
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
