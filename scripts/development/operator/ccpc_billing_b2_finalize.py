"""Finish already-posted B2 from exact accepted history; never submit invoices again."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys

D=("docker","--host","unix:///var/run/docker.sock")
ROOT=Path("/home/gani/.ccpc-billing-lab-3koovo9v")
NAME="ccpc-billing-lab-3koovo9v"
NET=NAME+"-net"
BENCH="/workspace/development/frappe-bench"
SITE="development.localhost"
PIN="cf03e734be2b307249a0a15bd85a088f3d7b9777"
ISSUER="Cagayan Corn Products Corporation"
BUYER="Ricor Mills Corporation"
PAIR=[[ISSUER,BUYER]]

class Stop(RuntimeError):
    pass

def need(ok,label):
    if not ok:
        raise Stop(label)

def docker(*args):
    p=subprocess.run(D+args,capture_output=True,timeout=30)
    need(p.returncode==0,"Docker "+args[0]+" failed")
    return p.stdout.decode().strip()

def inspect(cid):
    return json.loads(docker("inspect",cid))[0]


# Compare original native dump rows with a fresh read-only private dump.
# No SQL from the historical file is executed. Only fixed protected tables.
TABLES=tuple("tab"+t for t in ("User","Has Role","User Permission","Company","Department","Account","Cost Center",
    "Item","Warehouse","Customer","Supplier","Party Account","Allowed To Transact With",
    "Withdrawal Slip","Withdrawal Slip Item","Stock Entry","Stock Entry Detail","Stock Ledger Entry",
    "GL Entry","Bin","Intercompany Material Billing Batch","Intercompany Material Billing Item",
    "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
    "Payment Ledger Entry","Payment Entry","Journal Entry","Equipment Registry","CCPC Expense Mapping Scope",
    "CCPC Expense Mapping Revision","CCPC Center Mapping Scope","CCPC Center Mapping Revision",
    "CCPC Accounting Mapping Decision","CCPC Mapping Decision Use","CCPC Mapping Retirement Event",
    "Sales Taxes and Charges","Purchase Taxes and Charges"))
SNAP=Path("/home/gani/.ccpc-billing-snapshot-y0xwmfa4")

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()

def private(path, directory=False):
    need(path.resolve()==path and path.stat().st_uid==os.getuid()
         and not path.stat().st_mode&0o077
         and (path.is_dir() if directory else path.is_file()),"Unsafe private input")

def tuples(payload):
    # Native scalar tuples, including multiline extended INSERT layout.
    pos=0
    n=len(payload)
    while pos<n:
        while pos<n and payload[pos] in b" \r\n\t":
            pos+=1
        need(payload[pos:pos+1]==b"(","Unexpected INSERT tuple")
        pos+=1
        start=pos
        fields=[]
        quoted=False
        while pos<n:
            ch=payload[pos]
            if quoted:
                if ch==92:
                    pos+=2
                    continue
                if ch==39:
                    if payload[pos+1:pos+2]==b"'":
                        pos+=2
                        continue
                    quoted=False
            elif ch==39:
                quoted=True
            elif ch in (44,41):
                token=payload[start:pos].strip()
                need(bool(token),"Empty INSERT field")
                fields.append(token)
                if ch==41:
                    pos+=1
                    break
                start=pos+1
            pos+=1
        else:
            raise Stop("Unterminated INSERT tuple")
        yield tuple(fields)
        while pos<n and payload[pos] in b" \r\n\t":
            pos+=1
        if payload[pos:pos+1]==b";":
            need(not payload[pos+1:].strip(),"Unexpected INSERT tail")
            return
        need(payload[pos:pos+1]==b",","Unexpected tuple separator")
        pos+=1
    raise Stop("Missing INSERT terminator")

def read_dump(lines,tables=TABLES):
    data={t:{} for t in tables}
    cols={}
    current=None
    pending=None
    parts=[]
    def finish(name,payload):
        need(name in cols and "name" in cols[name],"Missing table columns")
        idx=cols[name].index("name")
        for row in tuples(payload):
            need(len(row)==len(cols[name]),"INSERT field count mismatch")
            key=row[idx]
            need(key not in data[name],"Duplicate row identity")
            data[name][key]=row
    for raw in lines:
        line=raw.rstrip(b"\r\n")
        if pending is not None:
            parts.append(line)
            if line.rstrip().endswith(b";"):
                finish(pending,b"\n".join(parts))
                pending=None
                parts=[]
            continue
        m=re.fullmatch(rb"CREATE TABLE \x60([^\x60]+)\x60 \(",line)
        if m:
            name=m[1].decode()
            current=name if name in data else None
            if current:
                need(current not in cols,"Repeated table definition")
                cols[current]=[]
            continue
        if current:
            m=re.match(rb"  \x60([^\x60]+)\x60 ",line)
            if m:
                cols[current].append(m[1].decode())
            if line.startswith(b") ENGINE="):
                current=None
        m=re.match(rb"INSERT INTO\s+\x60([^\x60]+)\x60\s+VALUES\b(.*)$",line)
        if m:
            name=m[1].decode()
            if name not in data:
                continue
            payload=m[2].lstrip()
            if payload.rstrip().endswith(b";"):
                finish(name,payload)
            else:
                pending=name
                parts=[payload]
        elif line.lstrip().upper().startswith((b"INSERT ",b"REPLACE ")):
            # Refuse unsupported INSERT forms for selected tables.
            need(not any(b"\x60"+t.encode()+b"\x60" in line for t in tables),
                 "Unsupported protected table INSERT")
    need(pending is None,"Incomplete INSERT statement")
    need(set(cols)==set(tables),"Incomplete protected table definitions")
    return cols,data

def parser_self_test():
    import io
    ddl=b"CREATE TABLE \x60tabProbe\x60 (\n  \x60name\x60 varchar(140),\n  \x60value\x60 text\n) ENGINE=InnoDB;\n"
    single=ddl+b"INSERT INTO \x60tabProbe\x60 VALUES ('a','x,y'),('b','it\\'s');\n"
    multi=ddl+b"INSERT INTO \x60tabProbe\x60 VALUES\n('a','x,y'),\n('b','it\\'s');\n"
    a=read_dump(io.BytesIO(single),("tabProbe",))
    z=read_dump(io.BytesIO(multi),("tabProbe",))
    need(a==z and len(a[1]["tabProbe"])==2,"Parser self-test failed")
    try:
        read_dump(io.BytesIO(ddl+b"INSERT INTO \x60tabProbe\x60 VALUES\n('a','x')\n"),("tabProbe",))
    except Stop:
        pass
    else:
        raise Stop("Parser accepted incomplete INSERT")
    print("PARSER SELF TEST: PASS",flush=True)

def compare(old,new):
    old_cols,a=old
    new_cols,z=new
    need(old_cols==new_cols,"Protected table schema columns changed")
    summary=[]
    for t in TABLES:
        missing=set(a[t])-set(z[t])
        added=set(z[t])-set(a[t])
        changed=[k for k in a[t].keys()&z[t].keys() if a[t][k]!=z[t][k]]
        fields=sorted({field for k in changed for field,x,y in zip(old_cols[t],a[t][k],z[t][k]) if x!=y})
        summary.append((t,missing,added,changed,fields))
    return summary

def host():
    need(socket.gethostname().split(".")[0]=="ccpcerpserver" and os.getuid()!=0,"Wrong host/operator")
    need(ROOT.resolve()==ROOT and ROOT.stat().st_uid==os.getuid() and not ROOT.stat().st_mode&0o077,
         "Wrong private lab directory")
    for f in ("ids.json","STAGE_A_PASS","STAGE_B1_PASS"):
        x=ROOT/f
        need(x.is_file() and not x.is_symlink() and x.stat().st_uid==os.getuid()
             and not x.stat().st_mode&0o077,"Missing or unsafe lab receipt")
    ids=json.loads((ROOT/"ids.json").read_text())
    need(set(ids)=={"db","cache","queue","app"} and len(set(ids.values()))==4
         and all(re.fullmatch("[0-9a-f]{64}",x) for x in ids.values()),"Invalid lab IDs")
    live={inspect("frappe_docker_devcontainer-"+n)["Id"] for n in
          ("frappe-1","mariadb-1","redis-cache-1","redis-queue-1")}
    need(not live.intersection(ids.values()),"Live/lab ID overlap")
    def guard():
        for k,cid in ids.items():
            o=inspect(cid)
            need(o["Name"]=="/"+NAME+"-"+k and o["Id"]==cid
                 and o["State"]["Running"] and o["Config"]["Labels"].get("ccpc.billing-lab")==NAME
                 and set(o["NetworkSettings"]["Networks"])=={NET}
                 and not o["HostConfig"].get("PortBindings") and not o["HostConfig"]["Privileged"],
                 "Lab identity/network mismatch")
            m=o["Mounts"]
            if k=="app":
                need(len(m)==1 and m[0]["Type"]=="bind" and m[0]["Source"]==str(ROOT/"bench")
                     and m[0]["Destination"]==BENCH,"Wrong private Bench")
            elif k=="db":
                need(len(m)==2 and any(x["Type"]=="volume" and x["Name"]==NAME+"-dbdata"
                     and x["Destination"]=="/var/lib/mysql" for x in m)
                     and any(x["Source"]==str(ROOT/"root-password") and not x["RW"]
                     and x["Destination"]=="/run/secrets/ccpc-root" for x in m),"Wrong private DB storage")
            else:
                need(all(x["Type"]=="volume" and x["Destination"]=="/data" for x in m),
                     "Wrong private Redis storage")
        n=json.loads(docker("network","inspect",NET))[0]
        need(n["Internal"] and set(n["Containers"])==set(ids.values()),"Lab network mismatch")
        need(set(docker("ps","-q","--no-trunc").splitlines())==live|set(ids.values()),
             "Unexpected running containers")
        need(docker("exec",ids["app"],"cat","/proc/1/comm")=="sleep","Lab not idle")
        for alias,k in (("mariadb","db"),("redis-cache","cache"),("redis-queue","queue")):
            ip=inspect(ids[k])["NetworkSettings"]["Networks"][NET]["IPAddress"]
            need(ip and docker("exec",ids["app"],BENCH+"/env/bin/python","-B","-c",
                "import socket,sys; print(socket.gethostbyname(sys.argv[1]))",alias)==ip,"Wrong lab DNS")
    guard()
    need(docker("exec","--user","frappe","-w",BENCH,ids["app"],"git","-C","apps/ccpcerp",
                "rev-parse","HEAD")==PIN,"Wrong candidate")
    need(not docker("exec","--user","frappe","-w",BENCH,ids["app"],"git","-C","apps/ccpcerp",
                    "status","--porcelain","--untracked-files=all"),"Dirty candidate")
    print("EXISTING PRIVATE LAB GUARDS: PASS",flush=True)


    for f in ("STAGE_B2_ATTEMPT","STAGE_B2_RETRY_ATTEMPT","stage-b2-retry-private.log"):
        private(ROOT/f)
    lines=(ROOT/"stage-b2-retry-private.log").read_text(errors="replace").splitlines()
    need("SECOND INVOICE FAILURE ATOMIC ROLLBACK: PASS" in lines and
         "STAGE B2 STOP AT: NATIVE_POSTING" in lines and
         "STOP: Unexpected protected table change" in lines and
         not (ROOT/"STAGE_B2_PASS").exists(),"Unexpected prior stop")
    private(SNAP,True)
    for f in ("database.sql","common_site_config.json","site_config.json","COMPLETE.json"):
        private(SNAP/f)
    rec=json.loads((SNAP/"COMPLETE.json").read_text())
    need(rec.get("schema")==1 and rec.get("site")==SITE and rec.get("app_commit")==PIN
         and rec.get("dump")=="lock-all-tables"
         and set(rec.get("files",{}))=={"database.sql","common_site_config.json","site_config.json"}
         and all(digest(SNAP/f)==h for f,h in rec["files"].items()),"Original snapshot mismatch")
    print("ORIGINAL SNAPSHOT CHECKSUMS: PASS",flush=True)
    conf=json.loads((ROOT/"bench"/"sites"/SITE/"site_config.json").read_text())
    schema=conf.get("db_name")
    need(isinstance(schema,str) and re.fullmatch("[A-Za-z0-9_]{1,64}",schema)
         and schema.lower() not in ("mysql","sys","information_schema","performance_schema")
         and conf.get("db_user")=="ccpc_billing_lab","Wrong private schema")
    # Verify the exact schema and runtime through the site before root dump.
    cmd=D+("exec","-i","--user","frappe","-e","CCPC_STAGE_B_APP="+ids["app"][:12],
           "-e","CCPC_STAGE_B_DB="+ids["db"][:12],"-w",BENCH+"/sites",ids["app"],
           BENCH+"/env/bin/python","-B","-","inside")
    q=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=90)
    need(q.returncode==0 and b"PRIVATE POSTED STATE: PASS" in q.stdout.splitlines(),"Private site verification stopped")
    for line in q.stdout.decode().splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 _-]+: (?:PASS|FAIL|TRUE|FALSE|[0-9]+|-?[0-9]+\.[0-9]{2})",line):
            print(line,flush=True)
    parser_self_test()
    with (SNAP/"database.sql").open("rb") as stream:
        old=read_dump(stream)
    need(len(old[1]["tabCompany"])>=2 and len(old[1]["tabUser"])>=2
         and len(old[1]["tabEquipment Registry"])>=17,
         "Original snapshot positive controls missing")
    # Same native client and tuple format; private idle lab only, no locks
    # on the original DEVELOPMENT DB and no imported historical SQL.
    auth='export MYSQL_PWD="$(cat /run/secrets/ccpc-root)"; exec mariadb-dump --protocol=socket -uroot --single-transaction --skip-lock-tables --quick --hex-blob --skip-triggers "$@"'
    dump=subprocess.run(D+("exec","--user","0",ids["db"],"sh","-ec",auth,"sh",schema,*TABLES),
                        capture_output=True,timeout=120)
    need(dump.returncode==0,"Private read-only dump failed")
    import io
    new=read_dump(io.BytesIO(dump.stdout))
    # Independently count every selected table in the same idle private DB.
    sql=" UNION ALL ".join("SELECT "+str(i)+",COUNT(*) FROM `"+t+"`" for i,t in enumerate(TABLES))
    count_cmd='export MYSQL_PWD="$(cat /run/secrets/ccpc-root)"; exec mariadb --protocol=socket -uroot -N -B "$1" -e "$2"'
    counts=docker("exec","--user","0",ids["db"],"sh","-ec",count_cmd,"sh",schema,sql)
    actual={int(i):int(n) for i,n in (line.split("\t") for line in counts.splitlines())}
    need(set(actual)==set(range(len(TABLES))) and all(actual[i]==len(new[1][t]) for i,t in enumerate(TABLES)),
         "Parsed row counts disagree with actual database")
    print("ALL PARSED PRIVATE TABLE COUNTS: PASS",flush=True)
    summary=compare(old,new)
    additions={t:len(added) for t,missing,added,changed,fields in summary}
    for t,n in (("tabUser",2),("tabItem",2),("tabStock Entry",2),
                ("tabIntercompany Material Billing Batch",1),("tabSales Invoice",1),
                ("tabPurchase Invoice",1),("tabPayment Ledger Entry",2)):
        need(additions[t]==n,"Expected synthetic addition missing: "+t)
    print("SYNTHETIC ADDITION POSITIVE CONTROLS: PASS",flush=True)
    print("ORIGINAL PARSED ROWS:",sum(len(v) for v in old[1].values()),flush=True)
    print("CURRENT PARSED ROWS:",sum(actual.values()),flush=True)
    for table,missing,added,changed,fields in summary:
        if missing or added or changed:
            print(table[3:]+": added="+str(len(added))+" removed="+str(len(missing))+
                  " changed="+str(len(changed))+" fields="+",".join(fields),flush=True)
    print("ORIGINAL ROWS REMOVED:",sum(len(x[1]) for x in summary),flush=True)
    print("ORIGINAL ROWS CHANGED:",sum(len(x[3]) for x in summary),flush=True)
    # Require exact observed additions and sole native summary field change.
    expected={"User":2,"Has Role":8,"User Permission":4,"Item":2,
              "Withdrawal Slip":1,"Withdrawal Slip Item":1,"Stock Entry":2,
              "Stock Entry Detail":2,"Stock Ledger Entry":2,"GL Entry":8,"Bin":1,
              "Intercompany Material Billing Batch":1,"Intercompany Material Billing Item":1,
              "Sales Invoice":1,"Sales Invoice Item":1,"Purchase Invoice":1,
              "Purchase Invoice Item":1,"Payment Ledger Entry":2}
    need(sum(len(v) for v in old[1].values())==2188 and sum(actual.values())==2229
         and all(not missing and len(added)==expected.get(table[3:],0)
                 for table,missing,added,changed,fields in summary),
         "Historical population mismatch")
    changes=[(t,k,fields) for t,missing,added,changed,fields in summary for k in changed]
    need(changes==[("tabCompany",("'"+ISSUER+"'").encode(),["total_monthly_sales"])],
         "Unexpected historical field or identity")
    print("EXACT HISTORICAL DELTA: PASS",flush=True)
    guard()
    need(digest(SNAP/"database.sql")==rec["files"]["database.sql"],"Original dump changed")
    print("HISTORICAL COMPARISON COMPLETE: PASS",flush=True)
    os.umask(0o077)
    with (ROOT/"STAGE_B2_FINALIZE_ATTEMPT").open("x") as marker:
        marker.write("Historical delta verified; duplicate refusal and state completion only.\n")
    with (ROOT/"stage-b2-finalize-private.log").open("xb") as log:
        result=subprocess.run(cmd[:-1]+("finalize",),input=Path(__file__).read_bytes(),
                              stdout=log,stderr=log,timeout=120)
    guard()
    receipt=(ROOT/"stage-b2-finalize-private.log").read_text(errors="replace").splitlines()
    for line in receipt:
        if re.fullmatch(r"[A-Z][A-Z0-9 _-]+: (?:PASS|FAIL|TRUE|FALSE|[0-9]+|-?[0-9]+\.[0-9]{2})",line):
            print(line,flush=True)
    need(result.returncode==0 and "B2 COMPLETION STATE WRITTEN: PASS" in receipt,
         "Finalization stopped; preserve private log and state")
    with (ROOT/"STAGE_B2_PASS").open("x") as out:
        out.write("Posted pair accepted after exact historical reconciliation and duplicate refusal.\n")
    print("PRIVATE STAGE B2: PASS",flush=True)

def inside(finalize=False):
    os.umask(0o077)
    import frappe
    from rq import Queue
    from rq.job import Job
    from datetime import datetime,timedelta
    from unittest.mock import patch
    from frappe.utils import getdate
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp import intercompany_invoice_posting as posting
    from frappe.utils.background_jobs import get_redis_conn
    from frappe.utils import get_first_day,get_last_day,today
    from ccpcerp.ccpc_erp.linked_return_source import _integer
    need(socket.gethostname()==os.environ["CCPC_STAGE_B_APP"],"Wrong app")
    frappe.init(site=SITE,sites_path=".")
    try:
        conf=frappe.conf
        need(conf.db_host=="mariadb" and conf.db_user=="ccpc_billing_lab"
             and conf.redis_cache=="redis://redis-cache:6379"
             and conf.redis_queue==conf.redis_socketio=="redis://redis-queue:6379"
             and conf.pause_scheduler==conf.disable_scheduler==conf.maintenance_mode==conf.mute_emails==1,
             "Lab config mismatch")
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
             {"ccpc_intercompany_ui_review_pairs":PAIR},"Financial scope changed")
        frappe.connect()
        db=frappe.db
        need(tuple(db.sql("SELECT DATABASE(), @@hostname")[0])==(conf.db_name,os.environ["CCPC_STAGE_B_DB"])
             and os.environ["CCPC_STAGE_B_DB"]!="f361205a1cd6","Wrong DB")
        conn=get_redis_conn()
        # B1 native User.on_update enqueues create_contact after commit.
        # Admit only the two exact synthetic identities; never execute/delete jobs.
        actors={"ccpc-lab-3koovo9v-request@example.invalid",
                "ccpc-lab-3koovo9v-issuer@example.invalid"}
        method="frappe.core.doctype.user.user.create_contact"
        def queue_snapshot():
            need(conn.ping() and not conn.scard("rq:workers")
                 and not any(conn.scard(k) for k in conn.scan_iter(match="rq:workers:*")),
                 "Background workers not held")
            queues=Queue.all(connection=conn)
            need(len(queues)==1 and queues[0].count==2,"Unexpected pending queue inventory")
            q=queues[0]
            ids=q.get_job_ids()
            need(len(ids)==2 and len(set(ids))==2,"Unexpected queued identities")
            seen=set()
            payloads=[]
            for jid in ids:
                job=Job.fetch(jid,connection=conn)
                args=job.kwargs
                need(job.func_name=="frappe.utils.background_jobs.execute_job"
                     and args.get("site")==SITE and args.get("method")==method
                     and args.get("user")=="Administrator" and args.get("is_async") is True,
                     "Unexpected queued method or execution scope")
                kw=args.get("kwargs")
                need(isinstance(kw,dict) and set(kw)=={"user","ignore_mandatory"}
                     and kw["ignore_mandatory"] is True,"Unexpected contact job arguments")
                user=kw["user"]
                actor=getattr(user,"name",None)
                need(actor in actors and actor not in seen and getattr(user,"doctype",None)=="User"
                     and getattr(user,"email",None)==actor
                     and getattr(user,"first_name",None)=="Synthetic isolated billing actor",
                     "Unexpected contact job identity")
                need(db.get_value("User",actor,"first_name")=="Synthetic isolated billing actor",
                     "Missing synthetic contact owner")
                seen.add(actor)
                raw=conn.hgetall(job.key)
                need(bool(raw),"Missing queued job payload")
                payloads.append((jid,raw))
            need(seen==actors and q.get_job_ids()==ids and q.count==2,
                 "Contact queue inventory changed")
            return (q.name,payloads)
        held_queue=queue_snapshot()
        def assert_queue_held():
            need(queue_snapshot()==held_queue,"Held contact queue changed")
        print("TWO EXACT SYNTHETIC CONTACT JOBS HELD: PASS",flush=True)
        p=Path("../.ccpc-stage-b1.json")
        need(p.is_file() and not p.is_symlink() and p.stat().st_uid==os.getuid() and not p.stat().st_mode&0o077,"Unsafe B1 state")
        state=json.loads(p.read_text())
        need(state.get("amount_cents")==25000 and not Path("../.ccpc-stage-b2.json").exists(),"Unexpected state")
        batch=frappe.get_doc("Intercompany Material Billing Batch",state["batch"])
        need(batch.status=="Invoiced" and batch.owner==state["maker"] and
             (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER) and
             _integer(batch.total_amount,100)==25000,"Batch mismatch")
        sales=frappe.get_doc("Sales Invoice",batch.sales_invoice)
        purchase=frappe.get_doc("Purchase Invoice",batch.purchase_invoice)
        need(sales.docstatus==purchase.docstatus==1 and sales.inter_company_invoice_reference==purchase.name
             and purchase.inter_company_invoice_reference==sales.name and not sales.update_stock and not purchase.update_stock
             and all(_integer(x.outstanding_amount,100)==25000 for x in (sales,purchase)),"Posted pair mismatch")
        current=db.get_value("Company",ISSUER,"total_monthly_sales")
        total=db.sql("SELECT COALESCE(SUM(base_grand_total),0) FROM \x60tabSales Invoice\x60 WHERE company=%s AND docstatus=1 AND posting_date BETWEEN %s AND %s",
                     (ISSUER,get_first_day(today()),get_last_day(today())))[0][0]
        print("SELLING EACH TRANSACTION:", "TRUE" if db.get_single_value("Selling Settings","sales_update_frequency")=="Each Transaction" else "FALSE",flush=True)
        print("COMPANY MONTHLY SALES MATCH:", "PASS" if _integer(current,100)==_integer(total,100) else "FAIL",flush=True)
        print("PURCHASE INTERNAL SUPPLIER:", "TRUE" if purchase.is_internal_supplier else "FALSE",flush=True)
        print("RECHARGE LAST PURCHASE RATE:",format(float(db.get_value("Item",state["recharge"],"last_purchase_rate") or 0),".2f"),flush=True)
        bins=frappe.get_all("Bin",filters={"item_code":state["material"]},fields=["actual_qty","stock_value"])
        print("MATERIAL STOCK QUANTITY:",format(sum(float(x.actual_qty or 0) for x in bins),".2f"),flush=True)
        print("MATERIAL STOCK VALUE:",format(sum(float(x.stock_value or 0) for x in bins),".2f"),flush=True)
        need(db.get_single_value("Selling Settings","sales_update_frequency")=="Each Transaction"
             and _integer(current,100)==_integer(total,100) and purchase.is_internal_supplier
             and _integer(db.get_value("Item",state["recharge"],"last_purchase_rate") or 0,100)==0
             and _integer(sum(float(x.actual_qty or 0) for x in bins),1000)==8000
             and _integer(sum(float(x.stock_value or 0) for x in bins),100)==100000,
             "Native summary or stock balance mismatch")
        print("PRIVATE POSTED STATE: PASS",flush=True)
        if not finalize:
            return
        checker=batch.approved_by
        need(checker and checker.casefold() not in ("administrator","guest",state["maker"].casefold())
             and batch.finalized_by==checker,"Independent approval mismatch")
        after_close=datetime.combine(getdate(batch.period_end)+timedelta(days=1),
                                     datetime.min.time()).replace(hour=9)
        need(getdate(batch.approved_on)==getdate(after_close),"Simulated approval period mismatch")
        cfg=(Path("common_site_config.json"),Path(SITE)/"site_config.json")
        saved=[x.read_bytes() for x in cfg]
        def snapshot():
            assert_queue_held()
            return {t:{row["name"]:hashlib.sha256(json.dumps(row,default=str,sort_keys=True,
                    separators=(",",":")).encode()).hexdigest() for row in db.sql(
                    "SELECT * FROM "+chr(96)+t+chr(96)+" ORDER BY name",as_dict=True)} for t in TABLES}
        before=snapshot()
        db.rollback()
        keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
              "ccpc_intercompany_invoice_post_review_pairs")
        for k in keys:
            conf[k]=PAIR
        conf["ccpc_intercompany_recharge_review_item"]=state["recharge"]
        try:
            frappe.set_user(checker)
            with patch.object(drafts,"now_datetime",return_value=after_close):
                checked,total_cents=drafts._approved(batch.name,existing_pair=True,correction=True)
                need(total_cents==25000 and checked.review_approval_digest==batch.review_approval_digest,
                     "Frozen approval evidence mismatch")
                code=drafts._recharge_item(checked)
                a=drafts._defaults(checked,ISSUER)
                z=drafts._defaults(checked,BUYER)
                customer=drafts._party(checked,"Customer",BUYER,ISSUER,a.receivable_account)
                supplier=drafts._party(checked,"Supplier",ISSUER,BUYER,z.payable_account)
                posting._check_links(checked,sales,purchase)
                for inv,defaults,party in ((sales,a,customer),(purchase,z,supplier)):
                    drafts._check_invoice(checked,inv,defaults,total_cents,party,code,submitted=True)
                    posting._ledger(inv,defaults,total_cents,party)
                db.rollback()
                print("EXACT POSTED APPROVAL AND LEDGER IDENTITY: PASS",flush=True)
                # Require actual public service refusal; fail closed before any
                # unexpected native submit, and never commit this invocation.
                with patch.object(posting,"_native_submit",side_effect=Stop("Duplicate reached native submit")):
                    try:
                        api.post_invoices(batch.name)
                    except frappe.ValidationError as exc:
                        need("Approved batch and original Finance checker required." in str(exc),
                             "Unexpected duplicate refusal")
                    else:
                        raise Stop("Duplicate request accepted")
                db.rollback()
        finally:
            db.rollback()
            frappe.set_user("Administrator")
            db.rollback()
            for k in keys+("ccpc_intercompany_recharge_review_item",):
                conf.pop(k,None)
        need(snapshot()==before and [x.read_bytes() for x in cfg]==saved
             and {k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==
             {"ccpc_intercompany_ui_review_pairs":PAIR},"Duplicate refusal changed protected state")
        db.rollback()
        print("DUPLICATE POSTING REFUSAL: PASS",flush=True)
        print("PROTECTED RECORDS AND QUEUE UNCHANGED: PASS",flush=True)
        state.update(checker=checker,sales_invoice=sales.name,purchase_invoice=purchase.name,
                     simulated_close=after_close.isoformat())
        with Path("../.ccpc-stage-b2.json").open("x") as out:
            json.dump(state,out)
        print("B2 COMPLETION STATE WRITTEN: PASS",flush=True)
    finally:
        if getattr(frappe.local,"db",None):
            frappe.db.rollback()
        frappe.destroy()

if __name__=="__main__":
    try:
        if sys.argv[1:] in (["inside"],["finalize"]):
            inside(finalize=sys.argv[1:]==["finalize"])
        else:
            need(not sys.argv[1:],"Unexpected arguments")
            host()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is Stop else type(exc).__name__,flush=True)
        raise SystemExit(1)
