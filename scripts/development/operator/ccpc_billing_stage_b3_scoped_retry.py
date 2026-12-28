"""Retry B3 only after exact rollback and reviewed scoped correction candidate. Private lab only."""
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
OLD_PIN="cf03e734be2b307249a0a15bd85a088f3d7b9777"
PIN="502e017371ac51e924649388861c3fc6cf15e94c"
CHANGED="ccpcerp/ccpc_erp/intercompany_correction_drafts.py"
BLOB="3b3e97cfc467b307c38cd8a07851966547347ee3"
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

def host():
    need(socket.gethostname().split(".")[0]=="ccpcerpserver" and os.getuid()!=0,"Wrong host/operator")
    need(ROOT.resolve()==ROOT and ROOT.stat().st_uid==os.getuid() and not ROOT.stat().st_mode&0o077,
         "Wrong private lab directory")
    for f in ("ids.json","STAGE_A_PASS","STAGE_B1_PASS","STAGE_B2_PASS","stage-b2-finalize-private.log","STAGE_B3_ATTEMPT","stage-b3-private.log"):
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
    git=("exec","--user","frappe","-w",BENCH,ids["app"],"git","-C","apps/ccpcerp")
    need(docker(*git,"rev-parse","HEAD")==OLD_PIN,"Wrong original candidate")
    need(not docker(*git,"status","--porcelain","--untracked-files=all"),"Dirty candidate")
    need(docker(*git,"rev-parse","--git-common-dir")==".git"
         and docker("exec",ids["app"],"realpath",BENCH+"/apps/ccpcerp/.git")==BENCH+"/apps/ccpcerp/.git",
         "Unexpected private Git storage")
    need(docker("exec",ids["app"],"sh","-ec",
         'test ! -e "$1/objects/info/alternates" && test ! -L "$1" && test ! -L "$1/objects" && printf OK',
         "sh",BENCH+"/apps/ccpcerp/.git")=="OK","Unexpected shared Git object store")
    print("EXISTING PRIVATE LAB GUARDS: PASS",flush=True)

    receipt=(ROOT/"stage-b2-finalize-private.log").read_text(errors="replace").splitlines()
    need(all(x in receipt for x in ("EXACT POSTED APPROVAL AND LEDGER IDENTITY: PASS",
         "DUPLICATE POSTING REFUSAL: PASS","PROTECTED RECORDS AND QUEUE UNCHANGED: PASS",
         "B2 COMPLETION STATE WRITTEN: PASS")),"Missing B2 acceptance evidence")
    previous=(ROOT/"stage-b3-private.log").read_text(errors="replace").splitlines()
    need("INDEPENDENT CORRECTION APPROVAL: PASS" in previous
         and "STAGE B3 STOP AT: DRAFT_PAIR" in previous and "STOP: PermissionError" in previous,
         "Unexpected original B3 stop")
    need(not (ROOT/"STAGE_B3_PASS").exists() and not (ROOT/"STAGE_B3_RETRY_ATTEMPT").exists()
         and not (ROOT/"stage-b3-retry-private.log").exists(),"Stage B3 retry already attempted")
    for cid in live:
        for mount in inspect(cid)["Mounts"]:
            path=Path(mount["Source"]).resolve()
            need(not (path==ROOT or path in ROOT.parents or ROOT in path.parents),
                 "Live container shares private source")
    # Verify baseline and native permission denial in the original application
    # before touching the private checkout. No writes in this preflight.
    cmd=D+("exec","-i","--user","frappe","-e","FRAPPE_STREAM_LOGGING=1",
           "-e","CCPC_STAGE_B_APP="+ids["app"][:12],"-e","CCPC_STAGE_B_DB="+ids["db"][:12],
           "-w",BENCH+"/sites",ids["app"],BENCH+"/env/bin/python","-B","-","preflight")
    pre=subprocess.run(cmd,input=Path(__file__).read_bytes(),capture_output=True,timeout=120)
    for line in pre.stdout.decode(errors="replace").splitlines():
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: PASS",line):
            print(line,flush=True)
    need(pre.returncode==0 and b"EXACT B3 RETRY ADMISSION: PASS" in pre.stdout.splitlines(),
         "B3 read-only preflight stopped; original candidate preserved")
    guard()
    os.umask(0o077)
    with (ROOT/"STAGE_B3_RETRY_ATTEMPT").open("x") as marker:
        marker.write("Reviewed scoped candidate 502e017; exact original rollback verified; one retry only.\n")
        marker.flush()
        os.fsync(marker.fileno())
    # Host fetch uses the existing GitHub SSH connection. Transfer only Git
    # objects for this exact one-commit delta into the internal-network lab.
    # No SSH credentials, new network connection or host checkout in container.
    import tempfile
    with tempfile.TemporaryDirectory(prefix=".ccpc-scoped-source-",dir=ROOT) as tmp:
        bare=str(Path(tmp)/"repo")
        def hg(*args, data=None):
            q=subprocess.run(("git","--git-dir="+bare,*args),input=data,capture_output=True,timeout=120)
            need(q.returncode==0,"Private source retrieval failed")
            return q.stdout
        hg("init","--bare","-q")
        hg("fetch","--no-tags","--depth=2","git@github.com:ccpcerp/ccpcerp.git",PIN)
        need(hg("rev-parse","FETCH_HEAD").decode().strip()==PIN
             and hg("rev-parse",PIN+"^").decode().strip()==OLD_PIN
             and hg("diff","--name-only",OLD_PIN,PIN).decode().splitlines()==[CHANGED]
             and hg("rev-parse",PIN+":"+CHANGED).decode().strip()==BLOB,
             "Reviewed source identity mismatch")
        pack=hg("pack-objects","--stdout","--revs",data=(PIN+"\n^"+OLD_PIN+"\n").encode())
        need(pack.startswith(b"PACK") and 0<len(pack)<10*1024*1024,"Unexpected source pack")
        guard()
        need(docker(*git,"rev-parse","HEAD")==OLD_PIN
             and not docker(*git,"status","--porcelain","--untracked-files=all"),"Private source changed")
        # docker exec -i only writes verified objects into the private .git.
        imported=subprocess.run(D+("exec","-i","--user","frappe","-w",BENCH,ids["app"],
                      "git","-C","apps/ccpcerp","index-pack","--stdin"),input=pack,
                      capture_output=True,timeout=60)
        need(imported.returncode==0,"Private Git object import failed")
    need(docker(*git,"rev-parse",PIN+"^")==OLD_PIN
         and docker(*git,"diff","--name-only",OLD_PIN,PIN)==CHANGED
         and docker(*git,"rev-parse",PIN+":"+CHANGED)==BLOB,"Private imported candidate mismatch")
    docker(*git,"-c","core.hooksPath=/dev/null","switch","--detach",PIN)
    need(docker(*git,"rev-parse","HEAD")==PIN
         and not docker(*git,"status","--porcelain","--untracked-files=all"),"Private candidate checkout mismatch")
    guard()
    print("EXACT REVIEWED PRIVATE APPLICATION: PASS",flush=True)
    with (ROOT/"stage-b3-retry-private.log").open("xb") as log:
        q=subprocess.run(cmd[:-1]+("inside",),input=Path(__file__).read_bytes(),stdout=log,stderr=log,timeout=300)
    guard()
    report=(ROOT/"stage-b3-retry-private.log").read_text(errors="replace").splitlines()
    for line in report:
        if re.fullmatch(r"[A-Z][A-Z0-9 /_-]+: (?:PASS|HOLD|[0-9]+)",line) or re.fullmatch(r"STAGE B3 STOP AT: [A-Z_]+",line):
            print(line,flush=True)
    need(q.returncode==0 and "STAGE B3: PASS" in report,"Stage B3 stopped; preserve log and state")
    with (ROOT/"STAGE_B3_PASS").open("x") as out:
        out.write("Synthetic full billing-only correction accepted.\n")
    print("PRIVATE STAGE B3: PASS",flush=True)

TABLES=tuple("tab"+t for t in ("User","Has Role","User Permission","Company","Department","Account","Cost Center",
    "Item","Warehouse","Customer","Supplier","Party Account","Allowed To Transact With",
    "Withdrawal Slip","Withdrawal Slip Item","Stock Entry","Stock Entry Detail","Stock Ledger Entry",
    "GL Entry","Bin","Intercompany Material Billing Batch","Intercompany Material Billing Item",
    "CCPC Billing Correction Request","Sales Invoice","Sales Invoice Item","Purchase Invoice","Purchase Invoice Item",
    "Payment Ledger Entry","Payment Entry","Journal Entry","Equipment Registry","CCPC Expense Mapping Scope",
    "CCPC Expense Mapping Revision","CCPC Center Mapping Scope","CCPC Center Mapping Revision",
    "CCPC Accounting Mapping Decision","CCPC Mapping Decision Use","CCPC Mapping Retirement Event",
    "Sales Taxes and Charges","Purchase Taxes and Charges"))

def inside(preflight=False):
    os.umask(0o077)
    import frappe
    from datetime import timedelta
    from unittest.mock import patch
    from contextlib import ExitStack
    from frappe.utils import getdate,get_datetime,get_first_day,get_last_day,today
    from rq import Queue
    from rq.job import Job
    from frappe.utils.background_jobs import get_redis_conn
    from ccpcerp.ccpc_erp import intercompany_billing_api as api
    from ccpcerp.ccpc_erp import intercompany_invoice_drafts as drafts
    from ccpcerp.ccpc_erp import intercompany_billing_correction as eligibility
    from ccpcerp.ccpc_erp import intercompany_correction_request as requests
    from ccpcerp.ccpc_erp import intercompany_correction_drafts as corrections
    from ccpcerp.ccpc_erp import intercompany_correction_posting as posting
    from ccpcerp.ccpc_erp.linked_return_source import _integer
    need(socket.gethostname()==os.environ["CCPC_STAGE_B_APP"],"Wrong app")
    frappe.init(site=SITE,sites_path=".")
    stage="ADMISSION"
    try:
        conf=frappe.conf
        need(conf.db_host=="mariadb" and conf.db_user=="ccpc_billing_lab"
             and conf.redis_cache=="redis://redis-cache:6379"
             and conf.redis_queue==conf.redis_socketio=="redis://redis-queue:6379"
             and conf.pause_scheduler==conf.disable_scheduler==conf.maintenance_mode==conf.mute_emails==1,
             "Lab config mismatch")
        ui={"ccpc_intercompany_ui_review_pairs":PAIR}
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==ui,
             "Financial scope changed")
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

        cfg=(Path("common_site_config.json"),Path(SITE)/"site_config.json")
        saved=[x.read_bytes() for x in cfg]
        def private_state(path):
            need(path.is_file() and not path.is_symlink() and path.stat().st_uid==os.getuid()
                 and not path.stat().st_mode&0o077,"Unsafe state")
            return json.loads(path.read_text())
        state=private_state(Path("../.ccpc-stage-b2.json"))
        b1=private_state(Path("../.ccpc-stage-b1.json"))
        need(set(state)==set(b1)|{"checker","sales_invoice","purchase_invoice","simulated_close"}
             and all(state[k]==v for k,v in b1.items()) and state["amount_cents"]==25000
             and not Path("../.ccpc-stage-b3.json").exists()
             and not Path("../.ccpc-stage-b3-retry-baseline.json").exists(),"Unexpected B3 state")
        maker,checker=state["maker"],state["checker"]
        need(maker.casefold() not in ("administrator","guest",checker.casefold())
             and checker.casefold() not in ("administrator","guest"),"Invalid actor separation")
        batch=frappe.get_doc("Intercompany Material Billing Batch",state["batch"])
        need(batch.status=="Invoiced" and batch.owner==maker and batch.approved_by==checker
             and (batch.sales_invoice,batch.purchase_invoice)==(state["sales_invoice"],state["purchase_invoice"])
             and (batch.issuing_company,batch.requesting_company)==(ISSUER,BUYER)
             and _integer(batch.total_amount,100)==25000,"B2 batch mismatch")
        originals=[frappe.get_doc(dt,state[key]) for dt,key in
                   (("Sales Invoice","sales_invoice"),("Purchase Invoice","purchase_invoice"))]
        need(all(o.docstatus==1 and not o.is_return and not o.update_stock and
                 _integer(o.outstanding_amount,100)==25000 for o in originals),"Original pair mismatch")
        day=getdate(batch.period_end)
        simulated=get_datetime(state["simulated_close"])+timedelta(hours=1)
        need(getdate(simulated)>day and simulated>=get_datetime(batch.approved_on),"Invalid simulated correction clock")
        reqid="ccpc-lab-3koovo9v-full-correction"
        need(not db.exists(requests.REQUEST,{"billing_batch":batch.name})
             and not db.exists(requests.REQUEST,reqid),"Existing correction request")
        def snapshot():
            assert_queue_held()
            return {t:{row["name"]:dict(row) for row in db.sql(
                "SELECT * FROM "+chr(96)+t+chr(96)+" ORDER BY name",as_dict=True)} for t in TABLES}
        before=snapshot()
        def hashes(rows):
            return {t:{n:hashlib.sha256(json.dumps(row,default=str,sort_keys=True,
                     separators=(",",":")).encode()).hexdigest() for n,row in group.items()}
                    for t,group in rows.items()}
        baseline=private_state(Path("../.ccpc-stage-b3-baseline.json"))
        need(sum(len(v) for v in baseline.values())==2229 and hashes(before)==baseline,
             "Original B3 rollback baseline mismatch")
        def permissions():
            return {t:db.sql("SELECT * FROM "+chr(96)+"tab"+t+chr(96)+
                    " WHERE parent IN (%s,%s) ORDER BY name",
                    ("Sales Invoice","Purchase Invoice"),as_dict=True)
                    for t in ("DocPerm","Custom DocPerm")}
        original_permissions=permissions()
        def ordinary_denials():
            from erpnext.controllers.sales_and_purchase_return import make_return_doc
            frappe.set_user(checker)
            try:
                for o in originals:
                    for doc,ptype in ((o,"read"),(frappe.new_doc(o.doctype),"create"),(o,"write"),(o,"submit")):
                        try:
                            doc.check_permission(ptype)
                        except frappe.PermissionError:
                            pass
                        else:
                            raise Stop("Ordinary invoice permission unexpectedly allowed")
                    try:
                        make_return_doc(o.doctype,o.name)
                    except frappe.PermissionError:
                        pass
                    else:
                        raise Stop("Ordinary invoice mapper unexpectedly allowed")
            finally:
                frappe.set_user("Administrator")
            need(permissions()==original_permissions,"Invoice permissions changed")
        ordinary_denials()
        need(snapshot()==before,"Permission check changed protected rows")
        print("EIGHT NATIVE INVOICE PERMISSIONS AND MAPPERS DENIED: PASS",flush=True)
        if preflight:
            db.rollback()
            print("EXACT B3 RETRY ADMISSION: PASS",flush=True)
            return
        with Path("../.ccpc-stage-b3-retry-baseline.json").open("x") as out:
            json.dump({"protected":hashes(before),"permissions":hashlib.sha256(
                json.dumps(original_permissions,default=str,sort_keys=True,separators=(",",":")).encode()).hexdigest()},
                out,sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        db.rollback()
        print("B2 POSTED PAIR AND PRIVATE BASELINE: PASS",flush=True)
        keys=("ccpc_intercompany_batch_review_pairs","ccpc_intercompany_invoice_draft_review_pairs",
              "ccpc_intercompany_correction_review_pairs","ccpc_intercompany_correction_draft_review_pairs",
              "ccpc_intercompany_correction_post_review_pairs")
        for k in keys[:2]:
            conf[k]=PAIR
        conf["ccpc_intercompany_recharge_review_item"]=state["recharge"]
        def denied(fn,actor,kind,reason):
            prior=snapshot()
            frappe.set_user(actor)
            try:
                fn()
            except kind as exc:
                need(reason.lower() in str(exc).lower(),"Unexpected denial reason")
            else:
                raise Stop("Invalid operation accepted")
            finally:
                frappe.set_user("Administrator")
            need(snapshot()==prior,"Denied operation changed protected rows")
        def call(actor,fn):
            frappe.set_user(actor)
            try:
                return fn()
            finally:
                frappe.set_user("Administrator")
        def no_commit():
            raise Stop("Unexpected internal commit")
        with ExitStack() as stack:
            # Simulate only service-level clock, not OS, DB or ERPNext native clock.
            stack.enter_context(patch.object(drafts,"now_datetime",return_value=simulated))
            stack.enter_context(patch.object(requests,"now_datetime",return_value=simulated))
            stack.enter_context(patch.object(corrections,"nowdate",return_value=str(getdate(simulated))))
            stack.enter_context(patch.object(posting,"nowdate",return_value=str(getdate(simulated))))
            stack.enter_context(patch.object(posting,"now_datetime",return_value=simulated))
            stack.enter_context(patch.object(db,"commit",side_effect=no_commit))
            stage="REQUEST"
            reason="Synthetic full unpaid billing correction acceptance"
            denied(lambda:api.request_correction(batch.name,reqid,reason),maker,
                   frappe.PermissionError,"correction review is disabled")
            conf[keys[2]]=PAIR
            ctx=call(checker,lambda:eligibility.read_billing_correction_context(batch.name))
            need(ctx["original_amount_cents"]==25000 and ctx["scope"]=="unpaid_full_billing_only","Correction eligibility mismatch")
            need(call(maker,lambda:api.request_correction(batch.name,reqid,reason))=={"name":reqid},"Request response mismatch")
            denied(lambda:api.request_correction(batch.name,reqid,reason),maker,frappe.ValidationError,"already exists")
            print("UNPAID ELIGIBILITY AND UNIQUE MAKER REQUEST: PASS",flush=True)
            stage="APPROVAL"
            # Maker cannot use checker role; do not rely on a particular message.
            prior=snapshot()
            try:
                call(maker,lambda:api.approve_correction(reqid))
            except frappe.PermissionError:
                pass
            else:
                raise Stop("Maker approved own correction")
            need(snapshot()==prior,"Maker denial changed records")
            need(call(checker,lambda:api.approve_correction(reqid))=={"name":reqid,"status":"Approved"},"Approval response mismatch")
            denied(lambda:api.approve_correction(reqid),checker,frappe.ValidationError,"Only an unapproved")
            print("INDEPENDENT CORRECTION APPROVAL: PASS",flush=True)
            stage="DRAFT_PAIR"
            denied(lambda:api.create_correction_drafts(reqid,str(day)),checker,frappe.PermissionError,"draft review is disabled")
            conf[keys[3]]=PAIR
            denied(lambda:api.create_correction_drafts(reqid,str(day-timedelta(days=1))),checker,
                   frappe.ValidationError,"must not precede")
            original_insert=corrections._insert_note
            def fail_second_draft(original,total,day):
                if original.doctype=="Purchase Invoice":
                    need(db.count("Sales Invoice",{"return_against":originals[0].name,"docstatus":0})==1,
                         "First correction draft not observed")
                    raise RuntimeError("Isolated second correction draft failure")
                return original_insert(original,total,day)
            with patch.object(corrections,"_insert_note",side_effect=fail_second_draft):
                denied(lambda:api.create_correction_drafts(reqid,str(day)),checker,RuntimeError,
                       "Isolated second correction draft failure")
            print("SECOND CORRECTION DRAFT FAILURE ATOMIC ROLLBACK: PASS",flush=True)
            pair=call(checker,lambda:api.create_correction_drafts(reqid,str(day)))
            need(set(pair)=={"credit_note","debit_note"},"Correction draft response mismatch")
            notes=[frappe.get_doc(dt,pair[key]) for dt,key in
                   (("Sales Invoice","credit_note"),("Purchase Invoice","debit_note"))]
            for o,n in zip(originals,notes):
                corrections._check_note(n,o,25000,day)
            drafted=snapshot()
            print("EXACT NATIVE CREDIT AND DEBIT DRAFTS: PASS",flush=True)
            stage="ROLLBACK"
            denied(lambda:api.post_correction(reqid),checker,frappe.PermissionError,"posting review is disabled")
            conf[keys[4]]=PAIR
            original_submit=posting._submit
            def fail_second(note,request):
                if note.doctype=="Purchase Invoice":
                    need(db.get_value("Sales Invoice",notes[0].name,"docstatus")==1
                         and db.count("GL Entry",{"voucher_type":"Sales Invoice","voucher_no":notes[0].name})>0,
                         "First correction submission not observed")
                    raise RuntimeError("Isolated second correction failure")
                return original_submit(note,request)
            with patch.object(posting,"_submit",side_effect=fail_second):
                denied(lambda:api.post_correction(reqid),checker,RuntimeError,"Isolated second correction failure")
            need(snapshot()==drafted,"Correction savepoint did not restore rows")
            print("SECOND CORRECTION FAILURE ATOMIC ROLLBACK: PASS",flush=True)
            stage="NATIVE_CORRECTION"
            need(call(checker,lambda:api.post_correction(reqid))==pair,"Correction posting response mismatch")
            request=frappe.get_doc(requests.REQUEST,reqid)
            need(request.status=="Posted" and request.posted_by==checker and request.approved_by==checker
                 and request.requested_by==maker and _integer(request.amount_cents)==25000,"Posted correction evidence mismatch")
            for o,n in zip(originals,notes):
                o.reload()
                n.reload()
                corrections._check_note(n,o,25000,day,submitted=True)
                need(o.docstatus==1 and _integer(o.outstanding_amount,100)==0,"Original outstanding not zero")
                gl=posting._rows("GL Entry",n)
                ple=posting._rows("Payment Ledger Entry",n)
                need(len(gl)==2 and sum(_integer(x.debit,100) for x in gl)==
                     sum(_integer(x.credit,100) for x in gl)==25000
                     and len(ple)==1 and _integer(ple[0].amount,100)==-25000,
                     "Exact reversal ledger mismatch")
            print("PAIRED NATIVE CORRECTION AND ZERO OUTSTANDING: PASS",flush=True)
            stage="FINAL_RECONCILIATION"
            final=snapshot()
            # Restrict original changes to the two invoice outstanding/status
            # fields and the issuer native monthly-sales summary, not whole tables.
            allowed={"tabCompany":{ISSUER:{"total_monthly_sales"}},
                     "tabSales Invoice":{originals[0].name:{"outstanding_amount","status","modified","modified_by"}},
                     "tabPurchase Invoice":{originals[1].name:{"outstanding_amount","status","modified","modified_by"}}}
            additions={"tab"+requests.REQUEST:1,"tabSales Invoice":1,"tabSales Invoice Item":1,
                       "tabPurchase Invoice":1,"tabPurchase Invoice Item":1,"tabGL Entry":4,
                       "tabPayment Ledger Entry":2}
            for t,rows in before.items():
                need(set(rows)<=set(final[t]) and len(set(final[t])-set(rows))==additions.get(t,0),
                     "Unexpected correction row count: "+t)
                for n,row in rows.items():
                    changed={k for k,v in row.items() if final[t][n].get(k)!=v}
                    need(changed<=allowed.get(t,{}).get(n,set()),"Unexpected correction field change: "+t)
            total=db.sql("SELECT COALESCE(SUM(base_grand_total),0) FROM "+chr(96)+"tabSales Invoice"+chr(96)+
                         " WHERE company=%s AND docstatus=1 AND posting_date BETWEEN %s AND %s",
                         (ISSUER,get_first_day(today()),get_last_day(today())))[0][0]
            need(_integer(db.get_value("Company",ISSUER,"total_monthly_sales"),100)==_integer(total,100),
                 "Native sales summary mismatch")
            print("EXACT HISTORICAL ROWS STOCK AND REVERSAL LEDGERS: PASS",flush=True)
            # Duplicate posting must fail, even with all review gates enabled.
            with patch.object(posting,"_submit",side_effect=Stop("Duplicate reached native submit")):
                denied(lambda:api.post_correction(reqid),checker,frappe.ValidationError,"unpaid invoice")
            ordinary_denials()
            need(snapshot()==final and permissions()==original_permissions,"Duplicate or permission check changed rows")
            print("ORDINARY INVOICE PERMISSIONS REMAIN DENIED: PASS",flush=True)
            print("DUPLICATE CORRECTION REFUSAL: PASS",flush=True)
            need([x.read_bytes() for x in cfg]==saved,"Config changed")
        for k in keys+("ccpc_intercompany_recharge_review_item",):
            conf.pop(k,None)
        need({k:v for k,v in conf.items() if k.startswith("ccpc_intercompany")}==ui
             and [x.read_bytes() for x in cfg]==saved,"Correction scope changed")
        stage="COMMIT"
        assert_queue_held()
        db.commit()
        need(snapshot()==final and permissions()==original_permissions,"Committed correction differs from verified state")
        db.rollback()
        state.update(correction_request=reqid,credit_note=pair["credit_note"],debit_note=pair["debit_note"],
                     correction_posting_date=str(day))
        with Path("../.ccpc-stage-b3.json").open("x") as out:
            json.dump(state,out)
        print("STAGE B3: PASS",flush=True)
    except Exception:
        print("STAGE B3 STOP AT: "+stage,flush=True)
        raise
    finally:
        if getattr(frappe.local,"db",None):
            frappe.db.rollback()
        frappe.destroy()

if __name__=="__main__":
    try:
        if sys.argv[1:] in (["inside"],["preflight"]):
            inside(preflight=sys.argv[1:]==["preflight"])
        else:
            need(not sys.argv[1:],"Unexpected arguments")
            host()
    except Exception as exc:
        print("STOP:",str(exc) if type(exc) is Stop else type(exc).__name__,flush=True)
        raise SystemExit(1)
