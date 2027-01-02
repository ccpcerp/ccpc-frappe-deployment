"""Read-only active-production equipment release inventory. No import or deployment."""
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
    guard()
    print("ADMITTED SIX CONTAINERS AND ISOLATION: PASS",flush=True)
    ip=inspect(ids["db"])["NetworkSettings"]["Networks"][NET]["IPAddress"]
    cmd=D+("exec","-i","--user","1000:1000","--workdir",BENCH+"/sites",
           ids["backend"],BENCH+"/env/bin/python","-B","-",ip)
    q=subprocess.run(cmd,input=PROBE.encode(),capture_output=True,timeout=90)
    for line in q.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:PASS|HOLD|TRUE|FALSE|[0-9]+|OLD RELEASE|REVIEW CANDIDATE|OTHER)",line):
            print(line,flush=True)
    guard()
    need(q.returncode==0 and b"READ ONLY EQUIPMENT INVENTORY: PASS" in q.stdout.splitlines(),
         "Inventory stopped; no deployment or import")

PROBE=r"""
import hashlib
import socket
import sys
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
    path=Path("../apps/ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json")
    data=path.read_bytes()
    sha=hashlib.sha1(("blob "+str(len(data))+chr(0)).encode()+data).hexdigest()
    print("EQUIPMENT SOURCE:",{"956fc17244eca20c50ef093170822e48e7c933a9":"OLD RELEASE",
           "b9ff26b8de5f665b97db552f58f0e72e2dee6ce8":"REVIEW CANDIDATE"}.get(sha,"OTHER"),flush=True)
    print("BILLING ACTIVATION KEYS:",sum(bool(v) for k,v in c.items() if k.startswith("ccpc_intercompany_")),flush=True)
    dt="Equipment Registry"
    meta=frappe.get_meta(dt,cached=False)
    print("EQUIPMENT IMPORT ENABLED:", "TRUE" if meta.allow_import else "FALSE",flush=True)
    ps=db.count("Property Setter",{"doc_type":dt,"property":"allow_import"})
    print("IMPORT PROPERTY SETTERS:",ps,flush=True)
    fields=["role","permlevel","if_owner","read","create","write","import"]
    standard=frappe.get_all("DocPerm",filters={"parent":dt},fields=fields)
    custom=frappe.get_all("Custom DocPerm",filters={"parent":dt},fields=fields)
    effective=custom or standard
    managers=[r for r in effective if r.role=="System Manager" and r.permlevel==0 and not r.if_owner]
    print("CUSTOM EQUIPMENT PERMISSION ROWS:",len(custom),flush=True)
    print("UNRESTRICTED SYSTEM MANAGER ROWS:",len(managers),flush=True)
    print("MANAGER READ CREATE WRITE:", "PASS" if len(managers)==1 and
          all(managers[0].get(x) for x in ("read","create","write")) else "HOLD",flush=True)
    print("MANAGER IMPORT:", "TRUE" if len(managers)==1 and managers[0].get("import") else "FALSE",flush=True)
    print("OTHER IMPORT PERMISSION ROWS:",sum(bool(r.get("import")) for r in effective if r not in managers),flush=True)
    columns=set(db.get_table_columns(dt))
    expected={"equipment_number","equipment_description","company","department","section","status",
              "manufacturer","model","serial_number","criticality","motor_power","motor_fla","motor_rpm",
              "voltage","equipment_rpm","capacity","capacity_unit","physical_location"}
    print("EQUIPMENT BUSINESS COLUMNS PRESENT:",len(expected&columns),flush=True)
    need(expected<=columns,"Equipment schema incomplete")
    indexes=db.sql("SHOW INDEX FROM "+chr(96)+"tabEquipment Registry"+chr(96),as_dict=True)
    unique=[r.Key_name for r in indexes if r.Column_name=="equipment_number" and
            int(r.Non_unique)==0 and int(r.Seq_in_index)==1 and r.Sub_part is None]
    print("UNIQUE EQUIPMENT NUMBER INDEX:", "PASS" if any(sum(r.Key_name==k for r in indexes)==1 for k in unique) else "HOLD",flush=True)
    print("EXISTING EQUIPMENT RECORDS:",db.count(dt),flush=True)
    print("EQUIPMENT NAME TAG MISMATCHES:",db.sql("SELECT COUNT(*) FROM "+chr(96)+"tabEquipment Registry"+chr(96)+" WHERE BINARY name != BINARY equipment_number OR equipment_number IS NULL OR equipment_number=''")[0][0],flush=True)
    print("COMPANIES:",db.count("Company"),flush=True)
    print("DEPARTMENTS:",db.count("Department"),flush=True)
    print("SECTIONS:",db.count("CCPC Section"),flush=True)
    from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_doctypes_with_dimensions
    targets=sorted(set(get_doctypes_with_dimensions()))
    complete=0
    for target in targets:
        m=frappe.get_meta(target,cached=False)
        fs=[f for f in m.fields if f.fieldname=="department"]
        if len(fs)==1 and fs[0].fieldtype=="Link" and fs[0].options=="Department":
            if m.issingle or m.get("is_virtual") or "department" in db.get_table_columns(target):
                complete+=1
    print("NATIVE DEPARTMENT TARGETS:",len(targets),flush=True)
    print("COMPLETE DEPARTMENT TARGETS:",complete,flush=True)
    dimension=db.get_value("Accounting Dimension","Department",["document_type","fieldname","disabled"])
    print("ACTIVE DEPARTMENT DIMENSION:", "PASS" if dimension==("Department","department",0) else "HOLD",flush=True)
    budget=frappe.get_meta("Budget",cached=False).get_field("budget_against")
    print("BUDGET DEPARTMENT OPTIONS:",(budget.options or "").splitlines().count("Department") if budget else 0,flush=True)
    print("DEPARTMENT PATCH LOG:",db.count("Patch Log",{"patch":"ccpcerp.patches.v1_0.create_department_accounting_dimension","skipped":0}),flush=True)
    print("READ ONLY EQUIPMENT INVENTORY: PASS",flush=True)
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
