"""Restore a verified public synthetic seed into two disposable hosted MariaDB databases.

Artifact retrieval and producer verification must precede this entry point.
Never invoke on an existing site or a live database server.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tarfile
import tempfile

MAX_BYTES = 64 * 1024 * 1024
FILES = ("schema.sql", "reference.sql", "global-defaults.sql",
         "selected-singles.sql", "selected-page-report-roles.sql")
DATABASES = ("ci_ccpc_cross_run_a", "ci_ccpc_cross_run_b")


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(package):
    started = time.monotonic()
    need(os.environ.get("GITHUB_ACTIONS") == "true"
         and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
         and os.environ.get("GITHUB_REPOSITORY") == "ccpcerp/ccpc-frappe-deployment"
         and os.environ.get("GITHUB_REF") == "refs/heads/review/production-background-processing-2026-12-11",
         "Hosted review only")
    cid = os.environ["CCPC_CI_DB_ID"]
    need(re.fullmatch("[0-9a-f]{64}", cid), "Invalid service ID")
    obj, = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", cid], timeout=10))
    need(obj["Id"] == cid and obj["State"]["Running"]
         and obj["NetworkSettings"]["Ports"]["3306/tcp"] ==
         [{"HostIp": "127.0.0.1", "HostPort": "3306"}], "Wrong database service")
    need(not package.is_symlink() and package.is_dir(), "Invalid package")
    need({p.name for p in package.iterdir()} == set(FILES) | {"manifest.json", "sequences.json"}, "Package inventory")
    for p in package.iterdir():
        need(p.is_file() and not p.is_symlink() and 0 < p.stat().st_size <= MAX_BYTES, "Invalid package entry")
    manifest_bytes = (package / "manifest.json").read_bytes()
    need(hashlib.sha256(manifest_bytes).hexdigest() == os.environ["CCPC_EXPECTED_MANIFEST_SHA256"], "Manifest anchor mismatch")
    manifest = json.loads(manifest_bytes)
    need(manifest["format"] == 1 and manifest["repository"] == os.environ["GITHUB_REPOSITORY"]
         and manifest["commit"] == os.environ["CCPC_EXPECTED_PRODUCER_SHA"], "Manifest identity")
    need(set(manifest["files"]) == set(FILES), "SQL inventory")
    for name in FILES:
        payload = (package / name).read_bytes()
        need(manifest["files"][name] == {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}, "SQL digest mismatch")
    sequences = json.loads((package / "sequences.json").read_bytes())
    need(hashlib.sha256(json.dumps(sequences, sort_keys=True).encode()).hexdigest() == manifest["sequences"], "Sequence digest")
    allowed = set(manifest["tables"])
    need(len(allowed) == 73 and not allowed.intersection({"tabUser", "__Auth", "tabSessions", "tabGL Entry", "tabStock Ledger Entry", "tabSales Invoice", "tabPurchase Invoice"}), "Protected table inventory")
    env = dict(os.environ, MYSQL_PWD=os.environ["CI_DB_ROOT_PASSWORD"])
    cli = ["mariadb", "--no-defaults", "--protocol=tcp", "--host=127.0.0.1", "--port=3306", "--user=root", "--batch", "--skip-column-names", "--raw"]
    def sql(query, db=None):
        return subprocess.check_output(cli + (["--database="+db] if db else []) + ["-e", query], env=env, timeout=60, text=True).rstrip("\n")
    def quote(name):
        need(re.fullmatch(r"[A-Za-z0-9_ -]{1,128}", name), "Invalid identifier")
        return chr(96)+name+chr(96)
    need(sql("SELECT VERSION()").startswith("11.8."), "MariaDB version mismatch")
    created = []
    def snapshot(db):
        names = sql("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+db+"' AND TABLE_TYPE='BASE TABLE' ORDER BY BINARY TABLE_NAME").splitlines()
        need(len(names) == 737 and allowed <= set(names), "Schema inventory mismatch")
        result = {}
        for table in names:
            count = int(sql("SELECT COUNT(*) FROM "+quote(table), db))
            if table not in allowed | {"tabDefaultValue", "tabSingles", "tabHas Role"}:
                need(count == 0, "Unexpected populated table: "+table)
            if count:
                fields = sql("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+db+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION").splitlines()
                projection = "SELECT SHA2(JSON_ARRAY("+",".join(quote(f) for f in fields)+"),256) FROM "+quote(table)+" ORDER BY 1"
                result[table] = (count, hashlib.sha256(sql(projection, db).encode()).hexdigest())
        need(result["tabPatch Log"][0] == 771, "Patch count")
        return result
    try:
        for db in DATABASES:
            need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+db+"'") == "0", "Existing target")
            collation = os.environ["CCPC_EXPECTED_COLLATION"]
            need(re.fullmatch(r"utf8mb4_[a-z0-9_]+", collation), "Invalid collation")
            sql("CREATE DATABASE "+db+" CHARACTER SET utf8mb4 COLLATE "+collation)
            created.append(db)
            for name in FILES:
                with (package/name).open("rb") as stream:
                    result = subprocess.run(cli+["--database="+db], stdin=stream, env=env, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    need(result.returncode == 0, "Restore failed: "+name)
            for name, definition in sequences.items():
                reported, separator, ddl = definition.partition("\t")
                need(separator and reported == name and ddl.startswith("CREATE SEQUENCE "+quote(name)+" ") and not any(c in ddl for c in ";\n\r"), "Invalid sequence")
                sql(ddl, db)
        first, second = map(snapshot, DATABASES)
        need(first == second, "Independent row digests differ")
        for db in DATABASES:
            need(sql("SELECT COUNT(*) FROM "+quote("tabHas Role")+" WHERE parenttype='User'", db) == "0", "User roles restored")
        print("PASS: two independent cross-run MariaDB restores; exact populated table digests and protected empty tables", flush=True)
        print("Cross-run restore and comparison seconds: "+str(round(time.monotonic()-started, 2)), flush=True)
        if os.environ.get("CCPC_RUNTIME_PROBE") == "1":
            import secrets
            bench = Path(os.environ["BENCH_DIR"])
            for app, sha in (("frappe","988e54f3c4c291e2077a83809663f123731abe76"),("erpnext","4048fb70e14d1843956fcdabb7c3cca75a1cbcdd")):
                need(subprocess.check_output(["git","-C",str(bench/"apps"/app),"rev-parse","HEAD"],text=True).strip()==sha,"App pin mismatch")
            db=DATABASES[0]
            user="ci_cross_"+secrets.token_hex(8)
            password=secrets.token_hex(32)
            identity="'"+user+"'@'%'"
            sql("CREATE USER "+identity+" IDENTIFIED BY '"+password+"'")
            try:
                sql("GRANT ALL PRIVILEGES ON "+quote(db)+".* TO "+identity)
                sites=bench/"sites"
                site=sites/"ci-cross.localhost"
                site.mkdir(mode=0o700)
                for rel in ("public/files","private/files","private/backups","locks","logs"):
                    (site/rel).mkdir(parents=True,exist_ok=True)
                config=site/"site_config.json"
                config.write_text(json.dumps(dict(db_name=db,db_user=user,db_password=password,db_type="mariadb",db_host="127.0.0.1",db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1)))
                config.chmod(0o600)
                probe="""import frappe,sys,secrets
from frappe.utils.install import install_basic_docs
from frappe.utils.password import update_password,check_password
from frappe.permissions import AUTOMATIC_ROLES
from frappe.desk.page.setup_wizard.setup_wizard import add_all_roles_to
from frappe.utils.background_jobs import get_queue
frappe.init('ci-cross.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    assert frappe.db.count('User')==0
    frappe.flags.in_install='frappe'
    install_basic_docs()
    frappe.get_doc('User','Administrator').add_roles(*sorted(AUTOMATIC_ROLES))
    add_all_roles_to('Administrator')
    fresh=secrets.token_hex(32)
    update_password('Administrator',fresh)
    frappe.flags.in_install=False
    assert check_password('Administrator',fresh)=='Administrator'
    assert set(frappe.get_all('User',pluck='name'))=={'Administrator','Guest'}
    assert 'System Manager' in frappe.get_roles('Administrator')
    frappe.cache.set_value('ccpc_cross_probe','isolated')
    assert frappe.cache.get_value('ccpc_cross_probe')=='isolated'
    assert not any(get_queue(n).count for n in ('short','default','long'))
    frappe.db.commit()
    from frappe.app import application
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    client=Client(application,Response)
    response=client.post('/api/method/login',data={'usr':'Administrator','pwd':fresh},headers={'Host':'ci-cross.localhost'})
    assert response.status_code==200
    response=client.get('/api/method/frappe.auth.get_logged_user',headers={'Host':'ci-cross.localhost'})
    assert response.status_code==200 and response.json['message']=='Administrator'
    frappe.init('ci-cross.localhost',sites_path='.')
    frappe.connect()
    from frappe.utils.background_jobs import enqueue
    from rq import SimpleWorker
    from frappe.utils.background_jobs import get_redis_conn
    job=enqueue('frappe.utils.nowdate',queue='short',enqueue_after_commit=False)
    assert job is not None
    queue=get_queue('short')
    assert queue.count==1
    worker=SimpleWorker([queue],connection=get_redis_conn())
    assert worker.work(burst=True,logging_level='WARNING')
    job.refresh()
    assert job.is_finished and isinstance(job.result,str)
    assert queue.count==0
    print('CCPC_CROSS_HTTP_JOB_PASS',flush=True)
    print('CCPC_CROSS_RUNTIME_PASS',flush=True)
finally:
    frappe.destroy()
"""
                child=dict(os.environ)
                child.pop("CI",None)
                result=subprocess.run([str(bench/"env/bin/python"),"-B","-c",probe,db],cwd=sites,env=child,capture_output=True,text=True,timeout=120)
                if result.returncode:
                    print("Runtime exception class: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",result.stderr)[-1:]),flush=True)
                need(result.returncode==0 and "CCPC_CROSS_RUNTIME_PASS" in result.stdout.splitlines(),"Native runtime probe failed")
                need(sql("SELECT COUNT(*) FROM "+quote("tabUser"),DATABASES[1])=="0","Second database mutated")
                print("PASS: actual cross-run Frappe accounts, HTTP authentication, Redis and executed background job; second database unchanged",flush=True)
                if os.environ.get("CCPC_AIRCON_NATIVE_REVIEW") == "1":
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_aircon_native.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe)],
                        cwd=sites,env=review_env,capture_output=True,text=True,timeout=1200)
                    markers=("SETUP","ROLLBACK","COMPLETION","TRANSFER","PROTECTED","WORKLIST","WORKLIST_TRANSFER","ROOM_COMBINED","API_ROLE","SUPERVISOR","DESK_SETUP",
                             "BROWSER_HTTP","BROWSER_PRINT","BROWSER_SELECTION","BROWSER_SUPERVISOR",
                             "BROWSER_CONFIG_RESTORED","BROWSER_PERSISTENCE")
                    print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_AC_NATIVE_")),flush=True)
                    if result.returncode:
                        print("Aircon synthetic fixture error:",result.stderr[-3500:],flush=True)
                    need(result.returncode==0 and "CCPC_AC_NATIVE_PASS" in result.stdout.splitlines()
                         and all("CCPC_AC_NATIVE_"+m+"_PASS" in result.stdout.splitlines() for m in markers),
                         "Native aircon review failed")
                    need(snapshot(DATABASES[1])==second,"Aircon changed independent control")
                    print("CCPC_AC_NATIVE_ISOLATION_PASS",flush=True)
                    return
                if os.environ.get("CCPC_OPERATIONAL_NATIVE_REVIEW") == "1":
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_operational_assignment_native.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe)],
                        cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                    markers=("VALUATION_FREE","MULTIPLE_COMPONENTS","SWAP_ROLLBACK","ATOMIC_SWAP",
                             "REPLACEMENT","CONCURRENT_DUPLICATE","CONCURRENT_ROLLBACK","PROTECTED",
                             "REPAIR_SELECTION","REPAIR_HISTORY","REPAIR_IMMUTABLE",
                             "LEGACY_BLOCK","LEGACY_ALIAS")
                    print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_OP_NATIVE_")),flush=True)
                    if result.returncode:
                        print("Operational synthetic fixture error:",result.stderr[-3500:],flush=True)
                    need(result.returncode==0 and "CCPC_OP_NATIVE_PASS" in result.stdout.splitlines()
                         and all("CCPC_OP_NATIVE_"+m+"_PASS" in result.stdout.splitlines() for m in markers),
                         "Native operational assignment review failed")
                    need(snapshot(DATABASES[1])==second,"Operational assignment changed independent control")
                    print("CCPC_OP_NATIVE_ISOLATION_PASS",flush=True)
                    return
                if os.environ.get("CCPC_OPERATIONAL_MIGRATION_REVIEW") == "1":
                    # Separate Operational Asset upgrade from accepted PM source.
                    git=["git","-C",str(bench/"apps/ccpcerp")]
                    old="d8fb168d0cea5f48e7deb1eb0d947f14bc040487"
                    new="9cec31d744b58062dbba2d6695d8754bd318eaec"
                    need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,
                         "Unexpected Operational migration candidate")
                    need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),
                         "Disposable app checkout not clean")
                    state_path=Path(os.environ["RUNNER_TEMP"])/"ccpc-operational-migration-state.json"
                    need(not state_path.exists(),"Unexpected Operational migration state")
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_operational_existing_site_upgrade.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    try:
                        subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",old],check=True,timeout=90)
                        need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==old,
                             "Operational migration source pin mismatch")
                        for mode,pin,markers in (
                            ("seed",old,("CCPC_OP_MIGRATION_BASELINE_PASS",)),
                            ("migrate",new,("CCPC_OP_MIGRATION_REPEAT_PASS:1","CCPC_OP_MIGRATION_REPEAT_PASS:2","CCPC_OP_MIGRATION_PASS"))):
                            subprocess.run(git+["switch","--detach",pin],check=True,timeout=30)
                            need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==pin,
                                 "Operational migration checkout mismatch")
                            result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),mode,str(state_path)],
                                cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                            print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_OP_MIGRATION_")),flush=True)
                            if result.returncode:
                                print("Operational migration error:",result.stderr[-3500:],flush=True)
                            need(result.returncode==0 and all(any(line.startswith(m) for line in result.stdout.splitlines()) for m in markers),
                                 "Operational existing site migration failed: "+mode)
                            need(snapshot(DATABASES[1])==second,"Operational migration changed independent control")
                        print("CCPC_OP_MIGRATION_ISOLATION_PASS: independent control unchanged",flush=True)
                    finally:
                        subprocess.run(git+["switch","--detach",new],check=True,timeout=30)
                        state_path.unlink(missing_ok=True)
                    return
                if os.environ.get("CCPC_PM_MIGRATION_REVIEW") == "1":
                    # Separate PM-only upgrade from the accepted billing source.
                    git=["git","-C",str(bench/"apps/ccpcerp")]
                    old="502e017371ac51e924649388861c3fc6cf15e94c"
                    new="d8fb168d0cea5f48e7deb1eb0d947f14bc040487"
                    need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,
                         "Unexpected PM migration candidate")
                    need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),
                         "Disposable app checkout not clean")
                    state_path=Path(os.environ["RUNNER_TEMP"])/"ccpc-pm-migration-state.json"
                    need(not state_path.exists(),"Unexpected PM migration state")
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_pm_existing_site_upgrade.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    try:
                        subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",old],check=True,timeout=90)
                        need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==old,
                             "PM migration source pin mismatch")
                        for mode,pin,markers in (
                            ("seed",old,("CCPC_PM_MIGRATION_BASELINE_PASS:",)),
                            ("migrate",new,("CCPC_PM_MIGRATION_REPEAT_PASS:1:","CCPC_PM_MIGRATION_REPEAT_PASS:2:","CCPC_PM_MIGRATION_PASS"))):
                            subprocess.run(git+["switch","--detach",pin],check=True,timeout=30)
                            need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==pin,
                                 "PM migration checkout mismatch")
                            result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),mode,str(state_path)],
                                cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                            print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_PM_MIGRATION_")),flush=True)
                            if result.returncode:
                                print("PM migration error:",result.stderr[-3500:],flush=True)
                            need(result.returncode==0 and all(any(line.startswith(m) for line in result.stdout.splitlines()) for m in markers),
                                 "PM existing site migration failed: "+mode)
                            need(snapshot(DATABASES[1])==second,"PM migration changed independent control")
                        print("CCPC_PM_MIGRATION_ISOLATION_PASS: independent control unchanged",flush=True)
                    finally:
                        subprocess.run(git+["switch","--detach",new],check=True,timeout=30)
                        state_path.unlink(missing_ok=True)
                    return
                if os.environ.get("CCPC_PM_NATIVE_REVIEW") == "1":
                    # First native PM persistence probe, isolated synthetic site.
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_pm_native.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe)],
                        cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                    print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_PM_NATIVE_")),flush=True)
                    if result.returncode:
                        print("PM synthetic fixture error:",result.stderr[-3500:],flush=True)
                    need(result.returncode==0 and "CCPC_PM_NATIVE_PASS" in result.stdout.splitlines(),
                         "Native PM review failed")
                    need(snapshot(DATABASES[1])==second,"PM changed independent control")
                    print("CCPC_PM_NATIVE_ISOLATION_PASS: independent control unchanged",flush=True)
                    return
                if os.environ.get("CCPC_BILLING_READINESS_NATIVE_REVIEW") == "1":
                    # Focused native readiness, no repeated invoice/return lifecycle.
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_billing_readiness_native.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe)],
                        cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                    print("\n".join(line for line in result.stdout.splitlines() if line.startswith(("CCPC_READINESS_","CCPC_BILLING_READINESS_NATIVE_"))),flush=True)
                    if result.returncode:
                        print("Readiness synthetic fixture error:",result.stderr[-3500:],flush=True)
                    need(result.returncode==0 and "CCPC_BILLING_READINESS_NATIVE_PASS" in result.stdout.splitlines(),
                         "Native billing readiness failed")
                    need(snapshot(DATABASES[1])==second,"Readiness changed independent control")
                    print("CCPC_BILLING_READINESS_ISOLATION_PASS: independent control unchanged",flush=True)
                    return
                if os.environ.get("CCPC_HISTORICAL_DEV_REVIEW") == "1":
                    # Targeted additional coverage only: reuse reconstructed seed,
                    # independent control, and native runtime initialization.
                    git=["git","-C",str(bench/"apps/ccpcerp")]
                    accepted="bf7cad04de0d21703fa2d92108604a2a12b02672"
                    need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==accepted,
                         "Unexpected initial application pin")
                    need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Disposable app checkout not clean")
                    state_path=Path(os.environ["RUNNER_TEMP"])/"ccpc-historical-dev-upgrade.json"
                    need(not state_path.exists(),"Existing historical review state")
                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_historical_dev_upgrade.py")
                    review_env=dict(child)
                    review_env.pop("CI_DB_ROOT_PASSWORD",None)
                    try:
                        for mode,pin,markers in (
                            ("seed","8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2",("CCPC_HISTORICAL_DEV_BASELINE_PASS:",)),
                            ("migrate","cf03e734be2b307249a0a15bd85a088f3d7b9777",("CCPC_HISTORICAL_DEV_MIGRATION_PASS:1:","CCPC_HISTORICAL_DEV_MIGRATION_PASS:2:","CCPC_HISTORICAL_DEV_DIRECT_PASS:"))):
                            subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",pin],check=True,timeout=90)
                            need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==pin,"Historical review pin mismatch")
                            subprocess.run(git+["switch","--detach",pin],check=True,timeout=30)
                            result=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),mode,str(state_path)],
                                cwd=sites,env=review_env,capture_output=True,text=True,timeout=600)
                            print("\n".join(line for line in result.stdout.splitlines() if line.startswith("CCPC_HISTORICAL_DEV_")),flush=True)
                            if result.returncode:
                                print("Historical upgrade error classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",result.stderr)[-4:]),flush=True)
                                print("Historical upgrade error frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',result.stderr)[-10:]),flush=True)
                            need(result.returncode==0 and all(any(line.startswith(m) for line in result.stdout.splitlines()) for m in markers),
                                 "Historical DEVELOPMENT upgrade stage failed: "+mode)
                            need(snapshot(DATABASES[1])==second,"Historical upgrade changed independent control")
                        print("CCPC_HISTORICAL_DEV_ISOLATION_PASS: independent control unchanged",flush=True)
                    finally:
                        subprocess.run(git+["switch","--detach",accepted],check=True,timeout=30)
                        state_path.unlink(missing_ok=True)
                    return
                if os.environ.get("CCPC_SITE_INSTALL_PROBE") == "1":
                    need(subprocess.check_output(["git","-C",str(bench/"apps/ccpcerp"),"rev-parse","HEAD"],text=True).strip()=="bf7cad04de0d21703fa2d92108604a2a12b02672","CCPC pin mismatch")
                    install_probe="""import frappe,sys
from frappe.installer import install_app
frappe.init('ci-cross.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    assert set(frappe.get_installed_apps())=={'frappe','erpnext'}
    frappe.set_user('Administrator')
    install_app('ccpcerp')
    frappe.db.commit()
    # install_app runs inside the original context, which cached document hooks
    # before CCPC was installed. Start a normal new site context before business tests.
    old_hooks=frappe.get_doc_hooks().get('Stock Entry',{})
    print('CCPC_INSTALL_CONTEXT_HOOKS: '+str(any('ccpcerp.' in h for h in old_hooks.get('before_submit',[]))),flush=True)
    frappe.destroy()
    frappe.init('ci-cross.localhost',sites_path='.')
    frappe.connect()
    frappe.set_user('Administrator')
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    hooks=frappe.get_doc_hooks().get('Stock Entry',{})
    for event,handler in [('validate','validate_withdrawal_slip_stock_entry'),('before_submit','validate_withdrawal_slip_stock_entry'),('on_submit','sync_withdrawal_slip_issue_status')]:
        assert 'ccpcerp.ccpc_erp.withdrawal_slip_stock.'+handler in hooks.get(event,[]),event
    assert 'ccpcerp.ccpc_erp.moving_average_cancel_bin.reconcile_latest_issue_bin' in hooks.get('on_cancel',[])
    print('CCPC_POST_INSTALL_DOCUMENT_HOOKS_PASS',flush=True)
    assert set(frappe.get_installed_apps())=={'frappe','erpnext','ccpcerp'}
    for name in ('Equipment Registry','Withdrawal Slip','CCPC Expense Mapping Scope'):
        assert frappe.db.exists('DocType',name), name
        assert frappe.db.table_exists(name), name
    assert frappe.db.count('GL Entry')==0
    assert frappe.db.count('Stock Ledger Entry')==0
    print('CCPC_SITE_INSTALL_PASS',flush=True)
    from ccpcerp.patches.v1_0 import create_department_accounting_dimension as department
    from frappe.modules.patch_handler import run_single
    patch_name='ccpcerp.patches.v1_0.create_department_accounting_dimension'
    targets=sorted(set(department.get_doctypes_with_dimensions()))
    assert department.REQUIRED.issubset(targets)
    print('Department targets: '+str(len(targets)),flush=True)
    print('Department missing before repair: '+str(len(department._missing_fields(targets))),flush=True)
    # Fresh app installation may mark patches as completed without executing them.
    # Exercise the exact native repair directly; do not delete or forge Patch Logs.
    logs=frappe.get_all('Patch Log',fields=['name','patch','skipped'],order_by='name')
    department.execute()
    frappe.db.commit()
    assert department._existing_dimension() is not None
    assert not department._missing_fields(targets)
    assert department._budget_options().count('Department')==1
    before=frappe.get_all('Custom Field',filters={'fieldname':'department'},fields=['name','dt','fieldtype','options','modified'],order_by='name')
    department.execute()
    frappe.db.commit()
    assert before==frappe.get_all('Custom Field',filters={'fieldname':'department'},fields=['name','dt','fieldtype','options','modified'],order_by='name')
    assert logs==frappe.get_all('Patch Log',fields=['name','patch','skipped'],order_by='name')
    assert frappe.db.count('GL Entry')==0 and frappe.db.count('Stock Ledger Entry')==0
    print('CCPC_DEPARTMENT_REPAIR_PASS',flush=True)
    # Fresh install skips the app's after_migrate helper; exercise the exact reviewed helper.
    from ccpcerp.setup import ensure_withdrawal_slip_stock_entry_fields
    expected_fields={
        'Stock Entry': {'withdrawal_slip':('Link','Withdrawal Slip'),'withdrawal_slip_issued_by':('Link','User')},
        'Stock Entry Detail': {'withdrawal_slip_item':('Data',None),'ccpc_equipment_at_issue':('Link','Equipment Registry'),'ccpc_equipment_code_at_issue':('Data',None),'ccpc_item_group_at_issue':('Link','Item Group'),'ccpc_expense_mapping_revision':('Link','CCPC Expense Mapping Revision'),'ccpc_center_mapping_revision':('Link','CCPC Center Mapping Revision'),'ccpc_center_assignment_source':('Select','Company Default\\nSigned Department Revision')}
    }
    def missing_withdrawal_fields():
        return [(dt,field) for dt,fields in expected_fields.items() for field in fields if not frappe.get_meta(dt).has_field(field) or not frappe.db.has_column(dt,field)]
    print('CCPC_WITHDRAWAL_SCHEMA_MISSING_BEFORE: '+str(len(missing_withdrawal_fields())),flush=True)
    ensure_withdrawal_slip_stock_entry_fields()
    frappe.db.commit()
    for dt,fields in expected_fields.items():
        frappe.clear_cache(doctype=dt)
        for field,(kind,options) in fields.items():
            df=frappe.get_meta(dt).get_field(field)
            assert df and df.fieldtype==kind and (not options or df.options==options), (dt,field)
            assert df.read_only and df.no_copy,(dt,field)
            assert frappe.db.has_column(dt,field),(dt,field)
            assert frappe.db.count('Custom Field',{'dt':dt,'fieldname':field})==1,(dt,field)
    before_fields=frappe.get_all('Custom Field',filters={'name':['in',[dt+'-'+field for dt,fields in expected_fields.items() for field in fields]]},fields=['name','fieldtype','options','read_only','no_copy'],order_by='name')
    assert len(before_fields)==9
    ensure_withdrawal_slip_stock_entry_fields()
    frappe.db.commit()
    assert not missing_withdrawal_fields()
    assert before_fields==frappe.get_all('Custom Field',filters={'name':['in',[r.name for r in before_fields]]},fields=['name','fieldtype','options','read_only','no_copy'],order_by='name')
    print('CCPC_WITHDRAWAL_SCHEMA_REPAIR_PASS: 9 metadata and physical fields',flush=True)
    # Native synthetic company and department masters; no private plant data.
    from erpnext.setup.setup_wizard.operations.install_fixtures import get_preset_records
    transit=[r for r in get_preset_records('Philippines') if r.get('doctype')=='Warehouse Type' and r.get('name')=='Transit']
    assert len(transit)==1
    if not frappe.db.exists('Warehouse Type','Transit'):
        frappe.get_doc(transit[0]).insert()
    assert frappe.db.exists('Warehouse Type','Transit')
    print('CCPC_NATIVE_TRANSIT_FIXTURE_PASS',flush=True)
    companies=[]
    for label,abbr in [('CI Synthetic Alpha','CIA'),('CI Synthetic Beta','CIB')]:
        company=frappe.get_doc(dict(doctype='Company',company_name=label,abbr=abbr,default_currency='PHP',country='Philippines',create_chart_of_accounts_based_on='Standard Template',chart_of_accounts='Standard')).insert()
        assert company.default_currency=='PHP'
        dep=frappe.get_doc(dict(doctype='Department',department_name='CI Maintenance',company=company.name,is_group=0)).insert()
        companies.append((company.name,dep.name))
    company,dep=companies[0]
    other,other_dep=companies[1]
    def equipment(number,department_name):
        return frappe.get_doc(dict(doctype='Equipment Registry',equipment_number=number,equipment_description='Synthetic pump',company=company,department=department_name,status='Active'))
    valid=equipment('CI-PUMP-001',dep).insert()
    assert frappe.db.get_value('Equipment Registry',valid.name,'department')==dep
    def rejected(number,department_name):
        frappe.db.savepoint('equipment_negative')
        try:
            equipment(number,department_name).insert()
        except frappe.ValidationError:
            frappe.db.rollback(save_point='equipment_negative')
        else:
            raise AssertionError('Invalid equipment accepted')
        assert not frappe.db.exists('Equipment Registry',number)
    rejected('CI-PUMP-WRONG',other_dep)
    frappe.db.set_value('Department',dep,'disabled',1)
    frappe.clear_document_cache('Department',dep)
    rejected('CI-PUMP-DISABLED',dep)
    frappe.db.set_value('Department',dep,'disabled',0)
    frappe.clear_document_cache('Department',dep)
    frappe.db.commit()
    assert frappe.db.count('Equipment Registry')==1
    assert frappe.db.count('GL Entry')==0 and frappe.db.count('Stock Ledger Entry')==0
    print('CCPC_EQUIPMENT_MASTER_PASS',flush=True)
    for preset in get_preset_records('Philippines'):
        if preset.get('doctype')=='Stock Entry Type':
            if not frappe.db.exists('Stock Entry Type',preset['name']):
                frappe.get_doc(preset).insert()
            assert frappe.db.get_value('Stock Entry Type',preset['name'],'purpose')==preset['purpose']
    assert frappe.db.exists('Stock Entry Type','Material Receipt')
    assert frappe.db.exists('Stock Entry Type','Material Issue')
    print('CCPC_NATIVE_STOCK_TYPES_PASS',flush=True)
    from frappe.utils import getdate
    from erpnext.accounts.utils import get_fiscal_year
    today=getdate()
    year='CI-'+str(today.year)
    if not frappe.db.exists('Fiscal Year',year):
        frappe.get_doc(dict(doctype='Fiscal Year',year=year,year_start_date=str(today.year)+'-01-01',year_end_date=str(today.year)+'-12-31',companies=[dict(company=c) for c,d in companies])).insert()
    for c,d in companies:
        assert get_fiscal_year(today,company=c)[0]==year
    frappe.db.commit()
    print('CCPC_FISCAL_YEAR_PASS',flush=True)
    # Use actual stock receipts, not fabricated Bin balances.
    warehouse=frappe.db.get_value('Warehouse',{'company':company,'warehouse_name':'Stores','is_group':0},'name')
    assert warehouse
    for dt,name,fields in [('UOM','Nos',{'uom_name':'Nos','must_be_whole_number':1}),('Item Group','CI Materials',{'item_group_name':'CI Materials','is_group':0})]:
        if not frappe.db.exists(dt,name):
            frappe.get_doc(dict(doctype=dt,**fields)).insert()
    item=frappe.get_doc(dict(doctype='Item',item_code='CI-BEARING-001',item_name='Synthetic bearing',item_group='CI Materials',stock_uom='Nos',is_stock_item=1,valuation_method='Moving Average')).insert()
    receipt=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=10,basic_rate=100,allow_zero_valuation_rate=0)]))
    receipt.insert()
    receipt.submit()
    frappe.db.commit()
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==10
    assert frappe.db.count('Stock Ledger Entry',{'voucher_no':receipt.name,'is_cancelled':0})==1
    print('CCPC_NATIVE_STOCK_RECEIPT_PASS',flush=True)
    def withdrawal(qty):
        return frappe.get_doc(dict(doctype='Withdrawal Slip',requestor='Synthetic Requestor',company=company,requesting_company=company,department=dep,equipment=valid.name,source_warehouse=warehouse,physical_location='Synthetic plant',purpose='Synthetic maintenance',items=[dict(item_code=item.name,requested_qty=qty)]))
    slip=withdrawal(3).insert()
    assert slip.items[0].available_qty==10
    assert slip.work_for_department==dep
    assert slip.equipment_description=='Synthetic pump'
    frappe.db.savepoint('withdrawal_negative')
    try:
        withdrawal(11).insert()
    except frappe.ValidationError as exc:
        assert 'exceeds the current available stock' in str(exc), str(exc)
        frappe.db.rollback(save_point='withdrawal_negative')
    else:
        raise AssertionError('Overstock withdrawal accepted')
    assert frappe.db.count('Withdrawal Slip')==1
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==10
    frappe.db.commit()
    print('CCPC_WITHDRAWAL_REQUEST_PASS',flush=True)
    # A second actual receipt establishes the weighted average before issue.
    receipt2=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=10,basic_rate=150,allow_zero_valuation_rate=0)]))
    receipt2.insert()
    receipt2.submit()
    frappe.db.commit()
    from frappe.utils import flt
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==20
    assert flt(balance.valuation_rate,6)==125
    assert flt(balance.stock_value,2)==2500
    assert frappe.db.get_value('Item',item.name,'valuation_method')=='Moving Average'
    for voucher,expected in [(receipt.name,1000),(receipt2.name,1500)]:
        entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher,'is_cancelled':0},fields=['debit','credit','company'])
        assert entries and all(e.company==company for e in entries)
        assert flt(sum(e.debit for e in entries),2)==expected
        assert flt(sum(e.credit for e in entries),2)==expected
    print('CCPC_PHP_WEIGHTED_RECEIPTS_PASS: quantity=20 rate=125 value=2500 balanced GL',flush=True)
    # Native issue control: not a linked CCPC Withdrawal or Finance approval.
    issue=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Issue',purpose='Material Issue',company=company,items=[dict(item_code=item.name,s_warehouse=warehouse,qty=3)]))
    issue.insert()
    issue.submit()
    frappe.db.commit()
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==17 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2125
    sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue.name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(sle)==1 and flt(sle[0].actual_qty,6)==-3 and flt(sle[0].stock_value_difference,2)==-375
    entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue.name,'is_cancelled':0},fields=['debit','credit','company'])
    assert entries and all(e.company==company for e in entries)
    assert flt(sum(e.debit for e in entries),2)==375 and flt(sum(e.credit for e in entries),2)==375
    assert frappe.db.get_value('Withdrawal Slip',slip.name,'status')=='Draft'
    print('CCPC_NATIVE_ISSUE_PASS: quantity=17 rate=125 value=2125 issue=375',flush=True)
    # Native cancellation must restore quantity/value and reverse accounting.
    issue.cancel()
    frappe.db.commit()
    # Cancellation forces native reposting; the disposable site's scheduler is disabled.
    before_repost=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    print('CCPC_CANCEL_BEFORE_REPOST: '+str(dict(before_repost)),flush=True)
    assert flt(before_repost.actual_qty,6)==20 and flt(before_repost.valuation_rate,6)==125 and flt(before_repost.stock_value,2)==2500,dict(before_repost)
    print('CCPC_CANCEL_IMMEDIATE_BIN_RECONCILIATION_PASS',flush=True)
    from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import execute_reposting_entry, get_repost_item_valuation_entries
    processed=[]
    for attempt in range(10):
        pending=get_repost_item_valuation_entries()
        if not pending:
            break
        for row in pending:
            assert frappe.db.get_value('Repost Item Valuation',row.name,'company')==company
            assert row.name not in processed, 'Repost did not finish: '+row.name
            execute_reposting_entry(row.name)
            status=frappe.db.get_value('Repost Item Valuation',row.name,'status')
            print('CCPC_CANCEL_REPOST_STATUS: '+str(status),flush=True)
            assert status in ('Completed','Skipped'), status
            processed.append(row.name)
    assert processed, 'Expected native cancellation repost'
    assert not get_repost_item_valuation_entries()
    assert not frappe.db.count('Repost Item Valuation',{'company':company,'status':'Failed'})
    frappe.db.commit()
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    print('CCPC_CANCEL_AFTER_REPOST: '+str(dict(balance)),flush=True)
    def restored(row):
        return flt(row.actual_qty,6)==20 and flt(row.valuation_rate,6)==125 and flt(row.stock_value,2)==2500
    automatic_cancel_ok=restored(balance)
    from erpnext.stock.doctype.bin.bin import get_last_sle_values
    last=get_last_sle_values(item.name,warehouse)
    print('CCPC_CANCEL_LAST_ACTIVE_SLE: '+str(dict(last)),flush=True)
    assert flt(last.qty_after_transaction,6)==20 and flt(last.valuation_rate,6)==125 and flt(last.stock_value,2)==2500, dict(last)
    active=frappe.get_all('Stock Ledger Entry',filters={'item_code':item.name,'warehouse':warehouse,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert flt(sum(r.actual_qty for r in active),6)==20
    assert flt(sum(r.stock_value_difference for r in active),2)==2500
    print('CCPC_CANCEL_STOCK_LEDGER_PASS',flush=True)
    assert frappe.db.get_value('Stock Entry',issue.name,'docstatus')==2
    entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue.name},fields=['account','debit','credit','company'])
    assert entries and all(e.company==company for e in entries)
    for account in {e.account for e in entries}:
        assert flt(sum(e.debit-e.credit for e in entries if e.account==account),2)==0
    assert frappe.db.get_value('Withdrawal Slip',slip.name,'status')=='Draft'
    print('CCPC_CANCEL_GL_REVERSAL_PASS',flush=True)
    if automatic_cancel_ok:
        print('CCPC_NATIVE_CANCEL_PASS: quantity=20 rate=125 value=2500 net GL zero per account',flush=True)
    else:
        # Diagnostic recovery only: do not mark automatic cancellation as passed.
        bin_name=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'name')
        frappe.get_doc('Bin',bin_name).recalculate_values()
        frappe.db.commit()
        recovered=frappe.db.get_value('Bin',bin_name,['actual_qty','valuation_rate','stock_value'],as_dict=True)
        print('CCPC_CANCEL_NATIVE_BIN_RECOVERY: '+str(dict(recovered)),flush=True)
        assert restored(recovered),dict(recovered)
        assert last==get_last_sle_values(item.name,warehouse)
        print('CCPC_CANCEL_RECOVERY_PASS_AUTOMATIC_GATE_FAILED',flush=True)
    # Named, synthetic actors: no real employee data and no welcome email.
    from ccpcerp.setup import ensure_withdrawal_slip_workflow, ensure_withdrawal_slip_requestor_permissions, ensure_stockroom_personnel_permissions
    ensure_withdrawal_slip_requestor_permissions()
    ensure_stockroom_personnel_permissions()
    ensure_withdrawal_slip_workflow()
    frappe.db.commit()
    from frappe.model.workflow import apply_workflow, get_workflow
    assert get_workflow('Withdrawal Slip').workflow_state_field=='status'
    print('CCPC_WITHDRAWAL_WORKFLOW_READY',flush=True)
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip, _assert_independent_issuer
    for email,role in [('ci-preparer@example.invalid','Stockroom Personnel'),('ci-issuer@example.invalid','Stockroom Personnel'),('ci-outsider@example.invalid','Maintenance Supervisor')]:
        assert frappe.db.exists('Role',role)
        user=frappe.get_doc(dict(doctype='User',email=email,first_name=email.split('@')[0],enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role=r) for r in ([role,'Withdrawal Slip Requestor'] if email=='ci-preparer@example.invalid' else [role])]))
        user.insert()
        assert role in frappe.get_roles(email)
    frappe.db.commit()
    # Direct guard test using actual persisted users/roles and synthetic owner context.
    context=frappe._dict(owner='ci-preparer@example.invalid',approving_supervisor='ci-preparer@example.invalid')
    def denied(actor,action,reason):
        frappe.set_user(actor)
        try:
            action()
        except frappe.PermissionError as exc:
            assert reason in str(exc),str(exc)
        else:
            raise AssertionError('Unauthorized issue accepted: '+actor)
        finally:
            frappe.set_user('Administrator')
            frappe.db.rollback()
    denied('Administrator',lambda: _assert_independent_issuer(context),'signed-in Stockroom employee')
    denied('ci-preparer@example.invalid',lambda: _assert_independent_issuer(context),'different authorized Stockroom employee')
    denied('ci-outsider@example.invalid',lambda: issue_withdrawal_slip(slip.name),'Only Stockroom users')
    frappe.set_user('ci-issuer@example.invalid')
    try:
        _assert_independent_issuer(context)
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':slip.name})==0
    assert frappe.db.get_value('Withdrawal Slip',slip.name,'status')=='Draft'
    assert flt(frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'stock_value'),2)==2500
    print('CCPC_NAMED_ISSUER_GUARDS_PASS',flush=True)
    # Real workflow transitions on a new slip owned by a named requestor.
    from ccpcerp.ccpc_erp.bc_mapping_policy import MappingPolicyError
    frappe.set_user('ci-preparer@example.invalid')
    try:
        linked=withdrawal(3).insert()
        assert linked.owner==linked.approving_supervisor=='ci-preparer@example.invalid'
        linked=apply_workflow(linked.as_dict(),'Approve & Send to Stockroom')
        assert linked.status=='Approved'
        frappe.db.commit()
        frappe.set_user('ci-issuer@example.invalid')
        linked=apply_workflow(linked.as_dict(),'Start Review')
        assert linked.status=='Stockroom Review'
        linked.received_by='Synthetic receiver'
        linked.save()
        frappe.db.commit()
        print('CCPC_REAL_WITHDRAWAL_REVIEW_PASS',flush=True)
        assert not frappe.db.count('CCPC Expense Mapping Scope',{'company':company,'item_group':item.item_group})
        try:
            issue_withdrawal_slip(linked.name)
        except MappingPolicyError as exc:
            assert 'Expected exactly one locked CCPC Expense Mapping Scope' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Issue accepted without signed expense mapping')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==0
    assert frappe.db.get_value('Withdrawal Slip',linked.name,'status')=='Stockroom Review'
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==20
    assert flt(frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'stock_value'),2)==2500
    print('CCPC_UNSIGNED_MAPPING_ISSUE_REJECTED_PASS',flush=True)
    # Synthetic Finance actors with explicit Company-scoped permission, not Stockroom.
    from ccpcerp.ccpc_erp.bc_mapping_workflow import propose_mapping, get_mapping_review, approve_mapping
    from ccpcerp.ccpc_erp.bc_finance_evidence import sign_mapping_decision
    maker='ci-finance-maker@example.invalid'
    checker='ci-finance-checker@example.invalid'
    for email,role in [(maker,'CCPC Mapping Preparer'),(checker,'CCPC Accounting Mapping Approver')]:
        user=frappe.get_doc(dict(doctype='User',email=email,first_name=email.split('@')[0],enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role=role)]))
        user.insert()
        frappe.get_doc(dict(doctype='User Permission',user=email,allow='Company',for_value=company,apply_to_all_doctypes=1)).insert()
        assert role in frappe.get_roles(email) and 'Stockroom Personnel' not in frappe.get_roles(email)
    account=frappe.db.get_value('Company',company,'stock_adjustment_account')
    center=frappe.db.get_value('Company',company,'cost_center')
    assert account and center
    assert frappe.db.get_value('Account',account,'root_type')=='Expense'
    frappe.db.commit()
    approved={}
    for kind,source,value in [('Expense',item.item_group,account),('Center',dep,center)]:
        frappe.set_user(maker)
        try:
            proposal=propose_mapping(kind,company,source,value)
            assert proposal['state']=='Draft'
            frappe.db.commit()
            frappe.set_user(checker)
            review=get_mapping_review(kind,proposal['name'])
            assert review['owner']==maker and review['value']==value and review['company']==company and review['state']=='Draft'
            signed=sign_mapping_decision(kind,proposal['name'],review['modified'],'Approve')
            assert signed['state']=='Signed'
            frappe.db.commit()
            rev_dt='CCPC '+kind+' Mapping Revision'
            assert frappe.db.get_value(rev_dt,proposal['name'],'approval_state')=='Draft'
            assert not frappe.db.exists('CCPC Mapping Decision Use',{'decision':signed['name']})
            result=approve_mapping(kind,proposal['name'],review['modified'],signed['name'])
            assert result['state']=='Approved' and result['approved_by']==checker
            frappe.db.commit()
            assert frappe.db.count('CCPC Mapping Decision Use',{'decision':signed['name']})==1
            assert frappe.db.get_value(rev_dt,proposal['name'],'approval_reference')==signed['name']
            approved[kind]=proposal['name']
            print('CCPC_SIGNED_'+kind.upper()+'_MAPPING_PASS',flush=True)
        finally:
            frappe.set_user('Administrator')
            frappe.db.rollback()
    assert len(approved)==2
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==0
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},'actual_qty')==20
    print('CCPC_SIGNED_FINANCE_MAPPINGS_PASS',flush=True)
    # Real linked issue through original endpoint, not a manually linked native voucher.
    issuer='ci-issuer@example.invalid'
    frappe.set_user(issuer)
    try:
        result=issue_withdrawal_slip(linked.name)
        assert result['submitted']==1
        issue_name=result['name']
        frappe.db.commit()
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    posted=frappe.get_doc('Stock Entry',issue_name)
    assert posted.docstatus==1 and posted.company==company and posted.withdrawal_slip==linked.name
    print('CCPC_LINKED_POSTED_HEADER: '+str(dict(department=posted.department,expected_department=dep,issuer=posted.withdrawal_slip_issued_by,expected_issuer=issuer)),flush=True)
    assert posted.department==dep,(posted.department,dep)
    assert posted.withdrawal_slip_issued_by==issuer,(posted.withdrawal_slip_issued_by,issuer)
    assert len(posted.items)==1
    row=posted.items[0]
    assert row.withdrawal_slip_item==linked.items[0].name
    assert row.department==dep and row.expense_account==account and row.cost_center==center
    assert row.ccpc_equipment_at_issue==valid.name and row.ccpc_equipment_code_at_issue==valid.name
    assert row.ccpc_item_group_at_issue==item.item_group
    assert row.ccpc_expense_mapping_revision==approved['Expense']
    assert row.ccpc_center_mapping_revision==approved['Center']
    assert row.ccpc_center_assignment_source=='Signed Department Revision'
    assert flt(row.transfer_qty,6)==3
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==17 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2125,dict(balance)
    sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(sle)==1 and flt(sle[0].actual_qty,6)==-3 and flt(sle[0].stock_value_difference,2)==-375
    entries=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue_name,'is_cancelled':0},fields=['account','debit','credit','company','department','cost_center'])
    assert entries and all(e.company==company for e in entries)
    assert flt(sum(e.debit for e in entries),2)==375 and flt(sum(e.credit for e in entries),2)==375
    expense=[e for e in entries if e.account==account]
    assert expense and all(e.department==dep and e.cost_center==center for e in expense)
    assert flt(sum(e.debit-e.credit for e in expense),2)==375
    linked.reload()
    assert linked.status=='Fully Issued' and linked.issued_by==issuer
    assert flt(linked.items[0].issued_qty,6)==3 and flt(linked.items[0].net_used_qty,6)==3
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name,'docstatus':1})==1
    print('CCPC_LINKED_ISSUE_PASS: quantity=17 rate=125 value=2125 expense=375 department and equipment provenance',flush=True)
    frappe.set_user(issuer)
    try:
        try:
            issue_withdrawal_slip(linked.name)
        except frappe.ValidationError as exc:
            assert 'must be in Stockroom Review' in str(exc) or 'already has a submitted' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Duplicate linked issue accepted')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':linked.name})==1
    assert frappe.db.count('Stock Ledger Entry',{'voucher_no':issue_name,'is_cancelled':0})==1
    assert frappe.db.count('GL Entry',{'voucher_type':'Stock Entry','voucher_no':issue_name,'is_cancelled':0})==len(entries)
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)==balance
    print('CCPC_LINKED_ISSUE_RETRY_REJECTED_PASS',flush=True)
    # Competing independent MariaDB connections, with the winning issue held uncommitted.
    import subprocess,select,time
    peer='ci-issuer-peer@example.invalid'
    frappe.get_doc(dict(doctype='User',email=peer,first_name='Synthetic peer',enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role='Stockroom Personnel')])).insert()
    frappe.db.commit()
    frappe.set_user('ci-preparer@example.invalid')
    race=withdrawal(2).insert()
    race=apply_workflow(race.as_dict(),'Approve & Send to Stockroom')
    frappe.db.commit()
    frappe.set_user(issuer)
    race=apply_workflow(race.as_dict(),'Start Review')
    race.received_by='Synthetic race receiver'
    race.save()
    frappe.db.commit()
    child_code=chr(10).join([
        "import frappe,sys",
        "from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    frappe.set_user(sys.argv[3])",
        "    assert frappe.db.get_value('Withdrawal Slip',sys.argv[2],'status')=='Stockroom Review'",
        "    print('CCPC_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)",
        "    try:",
        "        issue_withdrawal_slip(sys.argv[2])",
        "    except frappe.QueryDeadlockError as exc:",
        "        cause=exc.__cause__",
        "        assert cause is not None and cause.args[0]==1020 and 'tabWithdrawal Slip' in str(cause),str(exc)",
        "        frappe.db.rollback()",
        "        print('CCPC_RACE_STALE_SNAPSHOT_REJECTED',flush=True)",
        "    except frappe.ValidationError as exc:",
        "        assert any(s in str(exc) for s in ('changed during issuance','must be in Stockroom Review','already has a submitted')),str(exc)",
        "        frappe.db.rollback()",
        "        print('CCPC_RACE_APPLICATION_REJECTED',flush=True)",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Competing issue unexpectedly accepted')",
        "    assert frappe.db.get_value('Withdrawal Slip',sys.argv[2],'status')=='Fully Issued'",
        "    assert frappe.db.count('Stock Entry',{'withdrawal_slip':sys.argv[2],'docstatus':1})==1",
        "    frappe.db.rollback()",
        "    try:",
        "        issue_withdrawal_slip(sys.argv[2])",
        "    except frappe.ValidationError as exc:",
        "        assert any(s in str(exc) for s in ('must be in Stockroom Review','already has a submitted')),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Fresh transaction retry unexpectedly accepted')",
        "    print('CCPC_RACE_LOSER_REJECTED',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    competitor=None
    try:
        winning=issue_withdrawal_slip(race.name)
        assert winning['submitted']==1
        # Do not commit yet: the endpoint holds the real slip row lock.
        competitor=subprocess.Popen([sys.executable,'-B','-c',child_code,sys.argv[1],race.name,peer],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+30
        connection_id=None
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith('CCPC_RACE_READY:'):
                connection_id=int(line.split(':',1)[1])
                break
            if not line:
                break
        assert connection_id is not None,'Competing session failed to reach pre-issue read'
        assert connection_id!=frappe.db.sql('SELECT CONNECTION_ID()')[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql('SHOW FULL PROCESSLIST',as_dict=True):
                query=process.get('Info') or ''
                if int(process.get('Id') or 0)==connection_id and 'tabWithdrawal Slip' in query and 'FOR UPDATE' in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,'Competing request exited before observing row lock'
            time.sleep(0.1)
        assert blocked,'Competing session did not reach actual locking query'
        print('CCPC_RACE_LOCK_CONTENTION_OBSERVED',flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        print(chr(10).join(line for line in output.splitlines() if line.startswith('CCPC_RACE_')),flush=True)
        assert competitor.returncode==0 and 'CCPC_RACE_LOSER_REJECTED' in output.splitlines(),('Competing session failed',competitor.returncode,errors[-1200:])
    finally:
        if competitor is not None and competitor.poll() is None:
            competitor.kill()
            competitor.communicate()
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':race.name})==1
    winner=frappe.get_doc('Stock Entry',winning['name'])
    assert winner.docstatus==1 and winner.withdrawal_slip_issued_by==issuer
    assert frappe.db.get_value('Withdrawal Slip',race.name,'status')=='Fully Issued'
    rs=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':winner.name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(rs)==1 and flt(rs[0].actual_qty,6)==-2 and flt(rs[0].stock_value_difference,2)==-250
    rg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':winner.name,'is_cancelled':0},fields=['debit','credit','account','department','cost_center'])
    assert flt(sum(e.debit for e in rg),2)==250 and flt(sum(e.credit for e in rg),2)==250
    assert flt(sum(e.debit-e.credit for e in rg if e.account==account and e.department==dep and e.cost_center==center),2)==250
    final_balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(final_balance.actual_qty,6)==15 and flt(final_balance.valuation_rate,6)==125 and flt(final_balance.stock_value,2)==1875,dict(final_balance)
    print('CCPC_CONCURRENT_ISSUE_PASS: one committed issue, one rejected, quantity=15 value=1875 expense=250',flush=True)
    # Inject a failure AFTER real submission, including SLE, GL and status hooks,
    # to exercise the caller-owned rollback boundary. No production code changes.
    from unittest.mock import patch
    frappe.set_user('ci-preparer@example.invalid')
    rollback_slip=withdrawal(1).insert()
    rollback_slip=apply_workflow(rollback_slip.as_dict(),'Approve & Send to Stockroom')
    frappe.db.commit()
    frappe.set_user(issuer)
    rollback_slip=apply_workflow(rollback_slip.as_dict(),'Start Review')
    rollback_slip.received_by='Synthetic rollback receiver'
    rollback_slip.save()
    frappe.db.commit()
    frappe.set_user('Administrator')
    def rollback_snapshot():
        return {
            'entries':frappe.get_all('Stock Entry',filters={'company':company},fields=['name','docstatus','withdrawal_slip'],order_by='name'),
            'details':frappe.get_all('Stock Entry Detail',fields=['name','parent','item_code','transfer_qty'],order_by='name'),
            'stock':frappe.get_all('Stock Ledger Entry',filters={'company':company},fields=['name','voucher_no','actual_qty','stock_value_difference','is_cancelled'],order_by='name'),
            'gl':frappe.get_all('GL Entry',filters={'company':company},fields=['name','voucher_no','account','debit','credit','department','cost_center','is_cancelled'],order_by='name'),
            'bin':frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True),
            'slip':frappe.get_doc('Withdrawal Slip',rollback_slip.name).as_dict()
        }
    before=rollback_snapshot()
    frappe.db.rollback()
    class InjectedPostingFailure(Exception):
        pass
    captured=[]
    stock_entry_class=type(frappe.new_doc('Stock Entry'))
    original_submit=stock_entry_class.submit
    def submit_then_fail(doc,*args,**kwargs):
        result=original_submit(doc,*args,**kwargs)
        if doc.get('withdrawal_slip')==rollback_slip.name:
            assert doc.docstatus==1
            assert frappe.db.count('Stock Ledger Entry',{'voucher_no':doc.name,'is_cancelled':0})==1
            assert frappe.db.count('GL Entry',{'voucher_type':'Stock Entry','voucher_no':doc.name,'is_cancelled':0})>0
            assert frappe.db.get_value('Withdrawal Slip',rollback_slip.name,'status')=='Fully Issued'
            captured.append(doc.name)
            print('CCPC_ROLLBACK_INJECTED_AFTER_REAL_POSTING',flush=True)
            raise InjectedPostingFailure('Synthetic failure after native posting, before commit')
        return result
    frappe.set_user(issuer)
    try:
        with patch.object(stock_entry_class,'submit',submit_then_fail):
            try:
                issue_withdrawal_slip(rollback_slip.name)
            except InjectedPostingFailure:
                frappe.db.rollback()
            else:
                raise AssertionError('Injected failure was not propagated')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert len(captured)==1
    assert not frappe.db.exists('Stock Entry',captured[0])
    assert before==rollback_snapshot(),'Rollback changed persisted transaction state'
    frappe.db.rollback()
    print('CCPC_POSTING_FAILURE_ROLLBACK_PASS',flush=True)
    frappe.set_user(issuer)
    try:
        recovered_issue=issue_withdrawal_slip(rollback_slip.name)
        assert recovered_issue['submitted']==1
        frappe.db.commit()
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':rollback_slip.name})==1
    assert frappe.db.get_value('Withdrawal Slip',rollback_slip.name,'status')=='Fully Issued'
    rb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(rb.actual_qty,6)==14 and flt(rb.valuation_rate,6)==125 and flt(rb.stock_value,2)==1750,dict(rb)
    rr=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':recovered_issue['name'],'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(rr)==1 and flt(rr[0].actual_qty,6)==-1 and flt(rr[0].stock_value_difference,2)==-125
    rgl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':recovered_issue['name'],'is_cancelled':0},fields=['debit','credit','account','department','cost_center'])
    assert flt(sum(e.debit for e in rgl),2)==125 and flt(sum(e.credit for e in rgl),2)==125
    assert flt(sum(e.debit-e.credit for e in rgl if e.account==account and e.department==dep and e.cost_center==center),2)==125
    print('CCPC_POSTING_FAILURE_RETRY_PASS: quantity=14 value=1750 expense=125',flush=True)
    # Current release allows only original linked Material Issues; no return
    # workflow is implied by the tracking fields. Verify fail-closed scope.
    from ccpcerp.ccpc_erp.withdrawal_slip_stock import validate_withdrawal_slip_stock_entry
    frappe.set_user('ci-preparer@example.invalid')
    try:
        return_probe=withdrawal(1).insert()
        return_probe=apply_workflow(return_probe.as_dict(),'Approve & Send to Stockroom')
        frappe.db.commit()
        frappe.set_user(issuer)
        return_probe=apply_workflow(return_probe.as_dict(),'Start Review')
        return_probe.received_by='Synthetic return scope receiver'
        return_probe.save()
        frappe.db.commit()
        bad=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,withdrawal_slip=return_probe.name,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=1,basic_rate=125,withdrawal_slip_item=return_probe.items[0].name)]))
        try:
            validate_withdrawal_slip_stock_entry(bad,'validate')
        except frappe.ValidationError as exc:
            assert 'must use Material Issue' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Unsupported linked receipt accepted')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert not frappe.db.count('Stock Entry',{'withdrawal_slip':return_probe.name})
    assert frappe.db.get_value('Withdrawal Slip',return_probe.name,'status')=='Stockroom Review'
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)==rb
    print('CCPC_UNSUPPORTED_LINKED_RECEIPT_REJECTED_PASS',flush=True)
    # Independent native receipt control at the original issue cost, with
    # mapped expense reversal. This is NOT a CCPC-linked physical return.
    original=frappe.get_doc('Stock Entry',recovered_issue['name'])
    assert flt(original.items[0].transfer_qty,6)==1
    assert flt(original.items[0].basic_rate,6)==125
    native_return=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,department=dep,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=1,basic_rate=125,expense_account=account,cost_center=center,department=dep)]))
    native_return.insert()
    native_return.submit()
    frappe.db.commit()
    assert not native_return.get('withdrawal_slip')
    nr=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(nr.actual_qty,6)==15 and flt(nr.valuation_rate,6)==125 and flt(nr.stock_value,2)==1875,dict(nr)
    ns=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':native_return.name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(ns)==1 and flt(ns[0].actual_qty,6)==1 and flt(ns[0].stock_value_difference,2)==125
    ng=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':native_return.name,'is_cancelled':0},fields=['debit','credit','account','department','cost_center'])
    assert flt(sum(e.debit for e in ng),2)==125 and flt(sum(e.credit for e in ng),2)==125
    assert flt(sum(e.credit-e.debit for e in ng if e.account==account and e.department==dep and e.cost_center==center),2)==125
    rollback_slip.reload()
    assert rollback_slip.status=='Fully Issued' and flt(rollback_slip.items[0].returned_qty)==0 and flt(rollback_slip.items[0].net_used_qty)==1
    print('CCPC_NATIVE_RETURN_ACCOUNTING_CONTROL_PASS: quantity=15 value=1875 expense credit=125; linked return not implemented',flush=True)
    # The existing Phase 1 release explicitly forbids cross-Company posting.
    # Use a real second-Company department and a real approved review state.
    frappe.set_user('ci-preparer@example.invalid')
    try:
        cross=withdrawal(1)
        cross.requesting_company=other
        cross.department=other_dep
        cross.equipment=None
        cross.work_for_department=other_dep
        cross.insert()
        cross=apply_workflow(cross.as_dict(),'Approve & Send to Stockroom')
        frappe.db.commit()
        frappe.set_user(issuer)
        cross=apply_workflow(cross.as_dict(),'Start Review')
        cross.received_by='Synthetic cross-company receiver'
        cross.save()
        frappe.db.commit()
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert cross.company==company and cross.requesting_company==other
    def cross_snapshot():
        return {
            'vouchers':frappe.get_all('Stock Entry',fields=['name','company','docstatus','withdrawal_slip'],order_by='name'),
            'sle':frappe.get_all('Stock Ledger Entry',fields=['name','company','voucher_no','actual_qty','stock_value_difference','is_cancelled'],order_by='name'),
            'gl':frappe.get_all('GL Entry',fields=['name','company','voucher_no','account','debit','credit','is_cancelled'],order_by='name'),
            'bins':frappe.get_all('Bin',fields=['name','item_code','warehouse','actual_qty','valuation_rate','stock_value'],order_by='name'),
            'slip':frappe.get_doc('Withdrawal Slip',cross.name).as_dict()
        }
    baseline_cross=cross_snapshot()
    frappe.db.rollback()
    frappe.set_user(issuer)
    try:
        try:
            issue_withdrawal_slip(cross.name)
        except frappe.PermissionError as exc:
            assert 'issuing and requesting Companies match' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Cross-Company issue accepted outside release scope')
        bad=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Issue',purpose='Material Issue',company=company,withdrawal_slip=cross.name,items=[dict(item_code=item.name,s_warehouse=warehouse,qty=1,withdrawal_slip_item=cross.items[0].name)]))
        try:
            validate_withdrawal_slip_stock_entry(bad,'validate')
        except frappe.PermissionError as exc:
            assert 'issuing and requesting Companies match' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Direct cross-Company voucher validation accepted')
    finally:
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert baseline_cross==cross_snapshot(),'Cross-Company rejection changed transaction state'
    assert not frappe.db.count('Stock Entry',{'withdrawal_slip':cross.name})
    from ccpcerp.ccpc_erp.phase1_release_scope import require_billing_disabled,Phase1ScopeError
    try:
        require_billing_disabled()
    except Phase1ScopeError as exc:
        assert 'intercompany material billing is disabled' in str(exc)
    else:
        raise AssertionError('Billing release gate unexpectedly open')
    print('CCPC_INTERCOMPANY_SCOPE_REJECTION_PASS: both company ledgers and stock unchanged',flush=True)
    # Test the correction against an actual linked issue, including rollback
    # of a completed cancellation before the caller commits.
    frappe.db.rollback()
    frappe.set_user('ci-preparer@example.invalid')
    cancelled_slip=withdrawal(1).insert()
    cancelled_slip=apply_workflow(cancelled_slip.as_dict(),'Approve & Send to Stockroom')
    frappe.db.commit()
    frappe.set_user(issuer)
    cancelled_slip=apply_workflow(cancelled_slip.as_dict(),'Start Review')
    cancelled_slip.received_by='Synthetic cancellation receiver'
    cancelled_slip.save()
    frappe.db.commit()
    cancelled_issue=issue_withdrawal_slip(cancelled_slip.name)['name']
    frappe.db.commit()
    frappe.set_user('Administrator')
    def cancel_snapshot():
        state=cross_snapshot()
        state['linked_slip']=frappe.get_doc('Withdrawal Slip',cancelled_slip.name).as_dict()
        state['reposts']=frappe.get_all('Repost Item Valuation',fields=['name','status','voucher_no'],order_by='name')
        return state
    before_cancel=cancel_snapshot()
    frappe.db.rollback()
    def verify_linked_cancellation():
        cb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
        assert flt(cb.actual_qty,6)==15 and flt(cb.valuation_rate,6)==125 and flt(cb.stock_value,2)==1875,dict(cb)
        assert frappe.db.get_value('Stock Entry',cancelled_issue,'docstatus')==2
        cs=frappe.get_doc('Withdrawal Slip',cancelled_slip.name)
        assert cs.status=='Stockroom Review' and not cs.issued_by and not cs.issued_on
        assert flt(cs.items[0].issued_qty)==0 and flt(cs.items[0].net_used_qty)==0
        assert not frappe.db.count('Stock Ledger Entry',{'voucher_no':cancelled_issue,'is_cancelled':0})
        cg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':cancelled_issue},fields=['account','debit','credit','company'])
        assert cg and all(g.company==company for g in cg)
        for account_name in {g.account for g in cg}:
            assert flt(sum(g.debit-g.credit for g in cg if g.account==account_name),2)==0
    frappe.get_doc('Stock Entry',cancelled_issue).cancel()
    verify_linked_cancellation()
    frappe.db.rollback()
    assert before_cancel==cancel_snapshot(),'Cancellation rollback left persisted changes'
    frappe.db.rollback()
    print('CCPC_LINKED_CANCEL_ROLLBACK_PASS',flush=True)
    frappe.get_doc('Stock Entry',cancelled_issue).cancel()
    verify_linked_cancellation()
    frappe.db.commit()
    print('CCPC_LINKED_CANCEL_IMMEDIATE_PASS',flush=True)
    pending=get_repost_item_valuation_entries()
    assert pending,'Expected linked cancellation valuation repost'
    for record in pending:
        assert frappe.db.get_value('Repost Item Valuation',record.name,'company')==company
        execute_reposting_entry(record.name)
        assert frappe.db.get_value('Repost Item Valuation',record.name,'status') in ('Completed','Skipped')
    assert not get_repost_item_valuation_entries()
    frappe.db.commit()
    verify_linked_cancellation()
    print('CCPC_LINKED_CANCEL_POST_REPOST_PASS: quantity=15 value=1875 net GL zero and review status restored',flush=True)
    # A cancelled voucher is historical evidence, not a duplicate active issue.
    # A fresh named stockroom transaction may reissue the reviewed quantity.
    def cancelled_history():
        return {
            'voucher':frappe.get_doc('Stock Entry',cancelled_issue).as_dict(),
            'sle':frappe.get_all('Stock Ledger Entry',filters={'voucher_no':cancelled_issue},fields=['name','actual_qty','stock_value_difference','is_cancelled'],order_by='name'),
            'gl':frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':cancelled_issue},fields=['name','account','debit','credit','is_cancelled','department','cost_center'],order_by='name')
        }
    historical=cancelled_history()
    frappe.db.rollback()
    frappe.set_user(peer)
    try:
        replacement=issue_withdrawal_slip(cancelled_slip.name)
        assert replacement['submitted']==1 and replacement['name']!=cancelled_issue
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert historical==cancelled_history(),'Reissue altered cancelled voucher history'
    statuses=frappe.get_all('Stock Entry',filters={'withdrawal_slip':cancelled_slip.name},fields=['name','docstatus'],order_by='name')
    assert len(statuses)==2 and {r.name:r.docstatus for r in statuses}=={cancelled_issue:2,replacement['name']:1}
    reissued=frappe.get_doc('Stock Entry',replacement['name'])
    assert reissued.withdrawal_slip_issued_by==peer and reissued.department==dep
    assert len(reissued.items)==1
    assert reissued.items[0].withdrawal_slip_item==cancelled_slip.items[0].name
    assert reissued.items[0].ccpc_expense_mapping_revision==approved['Expense']
    assert reissued.items[0].ccpc_center_mapping_revision==approved['Center']
    assert reissued.items[0].ccpc_equipment_at_issue==valid.name
    cs=frappe.get_doc('Withdrawal Slip',cancelled_slip.name)
    assert cs.status=='Fully Issued' and cs.issued_by==peer
    assert flt(cs.items[0].issued_qty)==1 and flt(cs.items[0].net_used_qty)==1
    current=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(current.actual_qty,6)==14 and flt(current.valuation_rate,6)==125 and flt(current.stock_value,2)==1750,dict(current)
    ledger=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':replacement['name'],'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(ledger)==1 and flt(ledger[0].actual_qty,6)==-1 and flt(ledger[0].stock_value_difference,2)==-125
    gl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':replacement['name'],'is_cancelled':0},fields=['account','debit','credit','department','cost_center','company'])
    assert gl and all(g.company==company for g in gl)
    assert flt(sum(g.debit for g in gl),2)==125 and flt(sum(g.credit for g in gl),2)==125
    assert flt(sum(g.debit-g.credit for g in gl if g.account==account and g.department==dep and g.cost_center==center),2)==125
    frappe.db.rollback()
    frappe.set_user(peer)
    try:
        try:
            issue_withdrawal_slip(cancelled_slip.name)
        except frappe.ValidationError as exc:
            assert 'must be in Stockroom Review' in str(exc) or 'already has a submitted' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Duplicate reissue accepted')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name})==2
    assert historical==cancelled_history()
    assert frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)==current
    print('CCPC_LINKED_REISSUE_PASS: cancelled history preserved, one active replacement, quantity=14 value=1750 expense=125',flush=True)
    # Direct scope guards: no database access or write for obviously excluded
    # voucher shapes. These are unit-style probes, not native cancellation tests.
    from ccpcerp.ccpc_erp.moving_average_cancel_bin import reconcile_latest_issue_bin
    plain=frappe._dict(item_code=item.name,s_warehouse=warehouse,t_warehouse=None)
    from types import SimpleNamespace
    cases=[SimpleNamespace(docstatus=1,purpose='Material Issue',items=[plain]),SimpleNamespace(docstatus=2,purpose='Material Receipt',items=[plain]),SimpleNamespace(docstatus=2,purpose='Material Issue',items=[plain,plain]),SimpleNamespace(docstatus=2,purpose='Material Issue',items=[frappe._dict(item_code=item.name,s_warehouse=None,t_warehouse=warehouse)])]
    with patch.object(frappe.db,'sql',side_effect=AssertionError('Excluded shape queried ledger')),patch.object(frappe.db,'set_value',side_effect=AssertionError('Excluded shape modified database')):
        for excluded in cases:
            reconcile_latest_issue_bin(excluded)
    print('CCPC_CANCEL_SHAPE_SCOPE_GUARDS_PASS: 4 direct negative cases',flush=True)
    # Real cancellation/issue overlap: the replacement voucher is cancelled
    # in the parent while a separate Stockroom connection has a stale snapshot.
    frappe.db.rollback()
    cancel_race_code=chr(10).join([
        "import frappe,sys",
        "from ccpcerp.ccpc_erp.withdrawal_slip_stock import issue_withdrawal_slip",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    frappe.set_user(sys.argv[3])",
        "    assert frappe.db.get_value('Withdrawal Slip',sys.argv[2],'status')=='Fully Issued'",
        "    print('CCPC_CANCEL_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)",
        "    try:",
        "        issue_withdrawal_slip(sys.argv[2])",
        "    except frappe.QueryDeadlockError as exc:",
        "        cause=exc.__cause__",
        "        assert cause is not None and cause.args[0]==1020 and 'tabWithdrawal Slip' in str(cause),str(exc)",
        "        frappe.db.rollback()",
        "        print('CCPC_CANCEL_RACE_STALE_READ_REJECTED',flush=True)",
        "    except frappe.ValidationError as exc:",
        "        assert 'changed during issuance' in str(exc) or 'must be in Stockroom Review' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "        print('CCPC_CANCEL_RACE_STALE_READ_REJECTED',flush=True)",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Stale issuance attempt unexpectedly succeeded')",
        "    assert frappe.db.get_value('Withdrawal Slip',sys.argv[2],'status')=='Stockroom Review'",
        "    assert not frappe.db.count('Stock Entry',{'withdrawal_slip':sys.argv[2],'docstatus':1})",
        "    frappe.db.rollback()",
        "    print('CCPC_CANCEL_RACE_FRESH_STATE_PASS',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    competitor=None
    try:
        frappe.get_doc('Stock Entry',replacement['name']).cancel()
        assert frappe.db.get_value('Withdrawal Slip',cancelled_slip.name,'status')=='Stockroom Review'
        competitor=subprocess.Popen([sys.executable,'-B','-c',cancel_race_code,sys.argv[1],cancelled_slip.name,issuer],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+30
        connection_id=None
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith('CCPC_CANCEL_RACE_READY:'):
                connection_id=int(line.split(':',1)[1])
                break
            if not line:
                break
        assert connection_id is not None,'Cancellation race peer did not reach stale read'
        assert connection_id!=frappe.db.sql('SELECT CONNECTION_ID()')[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql('SHOW FULL PROCESSLIST',as_dict=True):
                query=process.get('Info') or ''
                if int(process.get('Id') or 0)==connection_id and 'tabWithdrawal Slip' in query and 'FOR UPDATE' in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,'Peer exited before lock contention'
            time.sleep(0.1)
        assert blocked,'No observed cancellation/issuance lock contention'
        print('CCPC_CANCEL_RACE_LOCK_OBSERVED',flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        print(chr(10).join(line for line in output.splitlines() if line.startswith('CCPC_CANCEL_RACE_')),flush=True)
        assert competitor.returncode==0 and 'CCPC_CANCEL_RACE_FRESH_STATE_PASS' in output.splitlines(),('Cancellation race peer failed',competitor.returncode,errors[-1200:])
    finally:
        if competitor is not None and competitor.poll() is None:
            competitor.kill()
            competitor.communicate()
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    pending=get_repost_item_valuation_entries()
    assert pending
    for record in pending:
        assert frappe.db.get_value('Repost Item Valuation',record.name,'company')==company
        execute_reposting_entry(record.name)
        assert frappe.db.get_value('Repost Item Valuation',record.name,'status') in ('Completed','Skipped')
    assert not get_repost_item_valuation_entries()
    frappe.db.commit()
    assert frappe.db.get_value('Withdrawal Slip',cancelled_slip.name,'status')=='Stockroom Review'
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name,'docstatus':2})==2
    assert not frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name,'docstatus':1})
    assert not frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name,'docstatus':0})
    for voucher in (cancelled_issue,replacement['name']):
        assert not frappe.db.count('Stock Ledger Entry',{'voucher_no':voucher,'is_cancelled':0})
        cg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher},fields=['account','debit','credit'])
        assert cg and all(flt(sum(g.debit-g.credit for g in cg if g.account==acc),2)==0 for acc in {g.account for g in cg})
    cb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(cb.actual_qty,6)==15 and flt(cb.valuation_rate,6)==125 and flt(cb.stock_value,2)==1875,dict(cb)
    assert historical==cancelled_history()
    frappe.db.rollback()
    frappe.set_user(issuer)
    try:
        final_issue=issue_withdrawal_slip(cancelled_slip.name)
        assert final_issue['submitted']==1
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name})==3
    assert frappe.db.count('Stock Entry',{'withdrawal_slip':cancelled_slip.name,'docstatus':1})==1
    assert frappe.db.get_value('Withdrawal Slip',cancelled_slip.name,'status')=='Fully Issued'
    final_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(final_bin.actual_qty,6)==14 and flt(final_bin.valuation_rate,6)==125 and flt(final_bin.stock_value,2)==1750
    ls=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':final_issue['name'],'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(ls)==1 and flt(ls[0].actual_qty,6)==-1 and flt(ls[0].stock_value_difference,2)==-125
    lg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':final_issue['name'],'is_cancelled':0},fields=['account','debit','credit','department','cost_center'])
    assert flt(sum(g.debit for g in lg),2)==125 and flt(sum(g.credit for g in lg),2)==125
    assert flt(sum(g.debit-g.credit for g in lg if g.account==account and g.department==dep and g.cost_center==center),2)==125
    print('CCPC_CANCEL_ISSUE_CONTENTION_PASS: stale request rejected, one fresh replacement, quantity=14 value=1750 expense=125',flush=True)
    # Pure policy check against actual original posted three-unit issue evidence.
    # This does not create return vouchers or change the release gate.
    from ccpcerp.ccpc_erp.linked_return_policy import allocate_return,ReturnPolicyError
    original_sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(original_sle)==1
    from decimal import Decimal
    actual_units=-Decimal(str(original_sle[0].actual_qty))
    actual_cents=-Decimal(str(original_sle[0].stock_value_difference))*100
    assert actual_units==int(actual_units) and actual_cents==int(actual_cents)
    assert int(actual_units)==3 and int(actual_cents)==37500
    def allocate(qty,prior=0,cost=0,issued=int(actual_units),value=int(actual_cents)):
        return allocate_return(issued_qty=issued,issue_cost_cents=value,returned_qty=prior,returned_cost_cents=cost,requested_qty=qty)
    first=allocate(1)
    assert (first.value_cents,first.cumulative_quantity,first.remaining_quantity)==(12500,1,2)
    second=allocate(2,first.cumulative_quantity,first.cumulative_value_cents)
    assert (second.value_cents,second.cumulative_quantity,second.cumulative_value_cents,second.remaining_quantity)==(25000,3,37500,0)
    for args in [(4,), (0,), (-1,), (1,3,37500), (1,1,12499), (1,-1,-12500), (1,0,0,3,37501), (1,0,0,0,0), (1.5,), (True,)]:
        try:
            allocate(*args)
        except ReturnPolicyError:
            pass
        else:
            raise AssertionError('Invalid return allocation accepted: '+str(args))
    print('CCPC_LINKED_RETURN_POLICY_PASS: 2 valid allocations and 10 rejected cases; original posted cost',flush=True)
    # Read locked original issue evidence, without granting return posting access.
    from ccpcerp.ccpc_erp.linked_return_source import read_original_issue
    frappe.db.rollback()
    before_source=cross_snapshot()
    frappe.db.rollback()
    original_row=posted.items[0].name
    try:
        source=read_original_issue(linked.name,issue_name,original_row)
        assert (source.quantity,source.cost_cents)==(3,37500)
        assert (source.company,source.item,source.warehouse)==(company,item.name,warehouse)
        assert (source.department,source.expense_account,source.cost_center)==(dep,account,center)
        assert (source.equipment,source.equipment_code,source.item_group)==(valid.name,valid.name,item.item_group)
        assert (source.expense_revision,source.center_revision)==(approved['Expense'],approved['Center'])
    finally:
        frappe.db.rollback()
    for args in [(linked.name,issue_name,'nonexistent-row'),(cancelled_slip.name,cancelled_issue,original_row),(cross.name,issue_name,original_row),(linked.name,final_issue['name'],original_row)]:
        try:
            read_original_issue(*args)
        except ReturnPolicyError:
            frappe.db.rollback()
        else:
            frappe.db.rollback()
            raise AssertionError('Invalid original return source accepted')
    assert before_source==cross_snapshot(),'Source read modified accounting or inventory'
    frappe.db.rollback()
    print('CCPC_LINKED_RETURN_SOURCE_PASS: actual locked SLE and GL evidence, four invalid sources rejected, no writes',flush=True)
    # Preparation must revalidate genuine historical approvals and current
    # explicit return authority. No receipt permission or posting is granted.
    from ccpcerp.ccpc_erp.linked_return_prepare import prepare_first_return, _verify_historical_finance
    from dataclasses import replace
    return_actor='ci-return-actor@example.invalid'
    wrong_actor='ci-return-other-company@example.invalid'
    for email,granted_company in [(return_actor,company),(wrong_actor,other)]:
        frappe.get_doc(dict(doctype='User',email=email,first_name='Synthetic return actor',enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role='Stockroom Personnel')])).insert()
        frappe.get_doc(dict(doctype='User Permission',user=email,allow='Company',for_value=granted_company,apply_to_all_doctypes=1)).insert()
    frappe.get_doc(dict(doctype='User Permission',user='ci-preparer@example.invalid',allow='Company',for_value=company,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    prepared_before=cross_snapshot()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        proof,allocation=prepare_first_return(linked.name,issue_name,original_row,1)
        assert proof==source and allocation.value_cents==12500 and allocation.remaining_quantity==2
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    for actor,reason in [('Administrator','named Stockroom'),('ci-outsider@example.invalid','explicitly assigned Stockroom'),(issuer,'Explicit Company permission'),(wrong_actor,'Explicit Company permission'),('ci-preparer@example.invalid','differ from the original preparer')]:
        frappe.set_user(actor)
        try:
            try:
                prepare_first_return(linked.name,issue_name,original_row,1)
            except frappe.PermissionError as exc:
                assert reason in str(exc),str(exc)
                frappe.db.rollback()
            else:
                raise AssertionError('Unauthorized return preparation accepted: '+actor)
        finally:
            frappe.db.rollback()
            frappe.set_user('Administrator')
            frappe.db.rollback()
    for invalid_source in [replace(source,expense_revision='missing-revision'),replace(source,center_revision='missing-revision'),replace(source,expense_account='invalid-account'),replace(source,cost_center='invalid-center')]:
        try:
            _verify_historical_finance(invalid_source)
        except ReturnPolicyError:
            frappe.db.rollback()
        else:
            frappe.db.rollback()
            raise AssertionError('Invalid original financial proof accepted')
    assert prepared_before==cross_snapshot(),'Return preparation modified inventory or accounting'
    frappe.db.rollback()
    print('CCPC_LINKED_RETURN_PREPARATION_PASS: signed historical approvals, one authorized actor, five denied actors, four invalid financial references',flush=True)
    # Physical schema and server-side guards for future immutable return records.
    meta=frappe.get_meta('CCPC Material Return')
    assert meta.autoname=='field:request_id' and not meta.allow_rename
    assert not meta.permissions
    expected_return_fields=('request_id','withdrawal_slip','original_issue','original_issue_row','receipt','receipt_row','company','item_code','warehouse','department','expense_account','cost_center','equipment_at_issue','equipment_code_at_issue','item_group_at_issue','expense_revision','center_revision','returned_qty','returned_cost_cents','returned_by','returned_at')
    for fieldname in expected_return_fields:
        df=meta.get_field(fieldname)
        assert df and df.read_only and df.no_copy and frappe.db.has_column('CCPC Material Return',fieldname),fieldname
    for fieldname in ('request_id','receipt'):
        assert meta.get_field(fieldname).unique
    indexes=frappe.db.sql('SHOW INDEX FROM '+chr(96)+'tabCCPC Material Return'+chr(96),as_dict=True)
    for fieldname in ('request_id','receipt'):
        assert any(row.Column_name==fieldname and int(row.Non_unique)==0 and int(row.Seq_in_index)==1 for row in indexes),fieldname
    assert not frappe.db.count('CCPC Material Return')
    frappe.db.rollback()
    from frappe.utils import now_datetime
    record=frappe.get_doc(dict(doctype='CCPC Material Return',request_id='ci-return-record-probe',withdrawal_slip=source.slip,original_issue=source.voucher,original_issue_row=source.row,receipt=native_return.name,receipt_row=native_return.items[0].name,company=source.company,item_code=source.item,warehouse=source.warehouse,department=source.department,expense_account=source.expense_account,cost_center=source.cost_center,equipment_at_issue=source.equipment,equipment_code_at_issue=source.equipment_code,item_group_at_issue=source.item_group,expense_revision=source.expense_revision,center_revision=source.center_revision,returned_qty=1,returned_cost_cents=12500,returned_by=return_actor,returned_at=now_datetime()))
    try:
        record.insert(ignore_permissions=True)
    except frappe.ValidationError as exc:
        assert 'disabled until controlled posting' in str(exc),str(exc)
        frappe.db.rollback()
    else:
        frappe.db.rollback()
        raise AssertionError('Uncontrolled return evidence creation accepted')
    for operation,reason in [(lambda: record.before_rename('old','new'),'cannot be renamed'),(record.on_trash,'cannot be deleted')]:
        try:
            operation()
        except frappe.ValidationError as exc:
            assert reason in str(exc),str(exc)
        else:
            raise AssertionError('Uncontrolled return history operation accepted')
    assert not frappe.db.count('CCPC Material Return')
    assert prepared_before==cross_snapshot()
    frappe.db.rollback()
    print('CCPC_RETURN_RECORD_SCHEMA_PASS: 21 fields, two unique indexes, disabled record creation and history guards',flush=True)
    # Actual first linked return, with an independent Company-authorized actor.
    from ccpcerp.ccpc_erp.linked_return_posting import post_first_return
    assert 'ccpcerp.ccpc_erp.linked_return_posting.protect_return_voucher' in frappe.get_doc_hooks()['Stock Entry']['before_cancel']
    original_before=frappe.get_doc('Stock Entry',issue_name).as_dict()
    original_ledger=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name},fields=['name','actual_qty','stock_value_difference','is_cancelled'],order_by='name')
    original_gl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue_name},fields=['name','account','debit','credit','is_cancelled','department','cost_center'],order_by='name')
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        return_id=post_first_return(linked.name,issue_name,original_row,1,'ci-first-return-001')
        assert return_id=='ci-first-return-001'
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    evidence=frappe.get_doc('CCPC Material Return',return_id)
    assert evidence.withdrawal_slip==linked.name and evidence.original_issue==issue_name and evidence.original_issue_row==original_row
    assert evidence.returned_qty==1 and evidence.returned_cost_cents==12500 and evidence.returned_by==return_actor
    assert (evidence.company,evidence.item_code,evidence.warehouse,evidence.department,evidence.expense_account,evidence.cost_center)==(company,item.name,warehouse,dep,account,center)
    assert (evidence.equipment_at_issue,evidence.equipment_code_at_issue,evidence.expense_revision,evidence.center_revision)==(valid.name,valid.name,approved['Expense'],approved['Center'])
    actual_receipt=frappe.get_doc('Stock Entry',evidence.receipt)
    assert actual_receipt.docstatus==1 and actual_receipt.purpose=='Material Receipt' and actual_receipt.items[0].name==evidence.receipt_row
    assert not actual_receipt.withdrawal_slip
    return_sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':evidence.receipt,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(return_sle)==1 and flt(return_sle[0].actual_qty,6)==1 and flt(return_sle[0].stock_value_difference,2)==125
    return_gl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':evidence.receipt,'is_cancelled':0},fields=['account','debit','credit','department','cost_center','company'])
    assert return_gl and all(g.company==company for g in return_gl)
    assert flt(sum(g.debit for g in return_gl),2)==125 and flt(sum(g.credit for g in return_gl),2)==125
    assert flt(sum(g.credit-g.debit for g in return_gl if g.account==account and g.department==dep and g.cost_center==center),2)==125
    return_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(return_bin.actual_qty,6)==15 and flt(return_bin.valuation_rate,6)==125 and flt(return_bin.stock_value,2)==1875,dict(return_bin)
    linked.reload()
    assert linked.status=='Fully Issued' and linked.issued_by==issuer
    assert flt(linked.items[0].issued_qty)==3 and flt(linked.items[0].returned_qty)==1 and flt(linked.items[0].net_used_qty)==2
    assert original_before==frappe.get_doc('Stock Entry',issue_name).as_dict()
    assert original_ledger==frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name},fields=['name','actual_qty','stock_value_difference','is_cancelled'],order_by='name')
    assert original_gl==frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue_name},fields=['name','account','debit','credit','is_cancelled','department','cost_center'],order_by='name')
    print('CCPC_FIRST_LINKED_RETURN_PASS: 1 unit/125 expense credit, quantity=15 value=1875, immutable source',flush=True)
    def return_snapshot():
        state=cross_snapshot()
        state['return_slip']=frappe.get_doc('Withdrawal Slip',linked.name).as_dict()
        state['return_records']=[frappe.get_doc('CCPC Material Return',name).as_dict() for name in frappe.get_all('CCPC Material Return',pluck='name',order_by='name')]
        return state
    posted_return_state=return_snapshot()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        for duplicate in ('ci-first-return-001','ci-second-return-002'):
            try:
                post_first_return(linked.name,issue_name,original_row,1,duplicate)
            except ReturnPolicyError as exc:
                assert 'without recorded returns' in str(exc) or 'already recorded' in str(exc),str(exc)
                frappe.db.rollback()
            else:
                raise AssertionError('Additional return accepted outside first-return scope')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    for name in (issue_name,evidence.receipt):
        try:
            frappe.get_doc('Stock Entry',name).cancel()
        except frappe.ValidationError as exc:
            assert 'Material return evidence exists' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            frappe.db.rollback()
            raise AssertionError('Audited voucher cancellation accepted')
    try:
        edited=frappe.get_doc('CCPC Material Return',return_id)
        edited.returned_qty=2
        edited.save(ignore_permissions=True)
    except frappe.ValidationError as exc:
        assert 'disabled until controlled posting' in str(exc),str(exc)
        frappe.db.rollback()
    else:
        frappe.db.rollback()
        raise AssertionError('Return audit edit accepted')
    assert posted_return_state==return_snapshot()
    assert frappe.db.count('CCPC Material Return')==1
    frappe.db.rollback()
    print('CCPC_FIRST_RETURN_GUARDS_PASS: duplicate and second return, voucher cancellation and evidence edit rejected',flush=True)
    # Independent original issue with no return history: fail after real
    # receipt, audit insertion and tracking synchronization, before commit.
    from ccpcerp.ccpc_erp import linked_return_posting as return_service
    before_return_rollback=return_snapshot()
    frappe.db.rollback()
    old_sync=return_service.sync_withdrawal_slip_issue_status_for_name
    injected=[]
    class InjectedReturnFailure(Exception):
        pass
    def sync_then_fail(slip_name):
        old_sync(slip_name)
        assert slip_name==cancelled_slip.name
        record=frappe.get_doc('CCPC Material Return','ci-return-rollback-001')
        assert record.original_issue==final_issue['name']
        assert frappe.db.get_value('Stock Entry',record.receipt,'docstatus')==1
        assert frappe.db.count('Stock Ledger Entry',{'voucher_no':record.receipt,'is_cancelled':0})==1
        assert frappe.db.count('GL Entry',{'voucher_type':'Stock Entry','voucher_no':record.receipt,'is_cancelled':0})>0
        totals=frappe.db.get_value('Withdrawal Slip Item',cancelled_slip.items[0].name,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
        assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==1 and flt(totals.net_used_qty)==0
        injected.append(record.receipt)
        print('CCPC_RETURN_FAILURE_INJECTED_AFTER_RECEIPT_AUDIT_AND_TRACKING',flush=True)
        raise InjectedReturnFailure('Synthetic failure before return transaction commit')
    def rollback_return_snapshot():
        state=return_snapshot()
        state['target_slip']=frappe.get_doc('Withdrawal Slip',cancelled_slip.name).as_dict()
        state['details']=frappe.get_all('Stock Entry Detail',fields=['name','parent','item_code','transfer_qty'],order_by='name')
        return state
    baseline_return=rollback_return_snapshot()
    frappe.db.rollback()
    final_row=frappe.get_doc('Stock Entry',final_issue['name']).items[0].name
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        with patch.object(return_service,'sync_withdrawal_slip_issue_status_for_name',sync_then_fail):
            try:
                post_first_return(cancelled_slip.name,final_issue['name'],final_row,1,'ci-return-rollback-001')
            except InjectedReturnFailure:
                frappe.db.rollback()
            else:
                raise AssertionError('Injected return failure was not propagated')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert len(injected)==1
    assert not frappe.db.exists('Stock Entry',injected[0])
    assert not frappe.db.exists('CCPC Material Return','ci-return-rollback-001')
    assert baseline_return==rollback_return_snapshot(),'Return failure left persisted changes'
    assert before_return_rollback==return_snapshot()
    frappe.db.rollback()
    print('CCPC_RETURN_TRANSACTION_ROLLBACK_PASS',flush=True)
    frappe.set_user(return_actor)
    try:
        retry_id=post_first_return(cancelled_slip.name,final_issue['name'],final_row,1,'ci-return-rollback-001')
        assert retry_id=='ci-return-rollback-001'
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    rr=frappe.get_doc('CCPC Material Return',retry_id)
    assert rr.original_issue==final_issue['name'] and rr.returned_qty==1 and rr.returned_cost_cents==12500
    assert frappe.db.count('CCPC Material Return',{'original_issue':final_issue['name']})==1
    assert frappe.db.count('CCPC Material Return')==2
    totals=frappe.db.get_value('Withdrawal Slip Item',cancelled_slip.items[0].name,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==1 and flt(totals.net_used_qty)==0
    rs=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':rr.receipt,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(rs)==1 and flt(rs[0].actual_qty,6)==1 and flt(rs[0].stock_value_difference,2)==125
    rg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':rr.receipt,'is_cancelled':0},fields=['debit','credit','account','department','cost_center'])
    assert flt(sum(g.debit for g in rg),2)==125 and flt(sum(g.credit for g in rg),2)==125
    assert flt(sum(g.credit-g.debit for g in rg if g.account==account and g.department==dep and g.cost_center==center),2)==125
    rb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(rb.actual_qty,6)==16 and flt(rb.valuation_rate,6)==125 and flt(rb.stock_value,2)==2000,dict(rb)
    print('CCPC_RETURN_TRANSACTION_RETRY_PASS: one receipt and audit, net used zero, quantity=16 value=2000',flush=True)
    # Use another existing original issue (two issued units, no returns).
    # Two independently authorized Stockroom actors, same source, different IDs.
    race_peer='ci-return-race-peer@example.invalid'
    frappe.get_doc(dict(doctype='User',email=race_peer,first_name='Synthetic return race peer',enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role='Stockroom Personnel')])).insert()
    frappe.get_doc(dict(doctype='User Permission',user=race_peer,allow='Company',for_value=company,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    race_issue=winner.name
    race_row=frappe.get_doc('Stock Entry',race_issue).items[0].name
    race_child=race.items[0].name
    assert frappe.db.get_value('Withdrawal Slip Item',race_child,'returned_qty')==0
    assert frappe.db.count('CCPC Material Return',{'original_issue':race_issue})==0
    frappe.db.rollback()
    race_return_code=chr(10).join([
        "import frappe,sys",
        "from ccpcerp.ccpc_erp.linked_return_posting import post_first_return",
        "from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    frappe.set_user(sys.argv[5])",
        "    assert frappe.db.get_value('Withdrawal Slip Item',sys.argv[6],'returned_qty')==0",
        "    print('CCPC_RETURN_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)",
        "    try:",
        "        post_first_return(sys.argv[2],sys.argv[3],sys.argv[4],1,'ci-return-race-loser')",
        "    except frappe.QueryDeadlockError as exc:",
        "        cause=exc.__cause__",
        "        assert cause is not None and cause.args[0]==1020 and 'tabWithdrawal Slip' in str(cause),str(exc)",
        "        frappe.db.rollback()",
        "    except ReturnPolicyError as exc:",
        "        assert 'without recorded returns' in str(exc) or 'already recorded' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Competing return unexpectedly accepted')",
        "    assert frappe.db.count('CCPC Material Return',{'original_issue':sys.argv[3]})==1",
        "    assert frappe.db.get_value('Withdrawal Slip Item',sys.argv[6],'returned_qty')==1",
        "    frappe.db.rollback()",
        "    try:",
        "        post_first_return(sys.argv[2],sys.argv[3],sys.argv[4],1,'ci-return-race-loser')",
        "    except ReturnPolicyError as exc:",
        "        assert 'without recorded returns' in str(exc) or 'already recorded' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Fresh competing return retry unexpectedly accepted')",
        "    print('CCPC_RETURN_RACE_LOSER_AND_RETRY_REJECTED',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    competitor=None
    frappe.set_user(return_actor)
    try:
        winning_return=post_first_return(race.name,race_issue,race_row,1,'ci-return-race-winner')
        assert winning_return=='ci-return-race-winner'
        competitor=subprocess.Popen([sys.executable,'-B','-c',race_return_code,sys.argv[1],race.name,race_issue,race_row,race_peer,race_child],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+30
        connection_id=None
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith('CCPC_RETURN_RACE_READY:'):
                connection_id=int(line.split(':',1)[1])
                break
            if not line:
                break
        assert connection_id is not None,'Return race peer did not reach pre-commit read'
        assert connection_id!=frappe.db.sql('SELECT CONNECTION_ID()')[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql('SHOW FULL PROCESSLIST',as_dict=True):
                query=process.get('Info') or ''
                if int(process.get('Id') or 0)==connection_id and 'tabWithdrawal Slip' in query and 'FOR UPDATE' in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,'Return peer exited before lock contention'
            time.sleep(0.1)
        assert blocked,'No observed return row lock contention'
        print('CCPC_RETURN_RACE_LOCK_OBSERVED',flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        print(chr(10).join(line for line in output.splitlines() if line.startswith('CCPC_RETURN_RACE_')),flush=True)
        assert competitor.returncode==0 and 'CCPC_RETURN_RACE_LOSER_AND_RETRY_REJECTED' in output.splitlines(),('Return peer failed',competitor.returncode,errors[-1200:])
    finally:
        if competitor is not None and competitor.poll() is None:
            competitor.kill()
            competitor.communicate()
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('CCPC Material Return')==3
    assert frappe.db.count('CCPC Material Return',{'original_issue':race_issue})==1
    assert not frappe.db.exists('CCPC Material Return','ci-return-race-loser')
    evidence_race=frappe.get_doc('CCPC Material Return',winning_return)
    assert evidence_race.returned_qty==1 and evidence_race.returned_cost_cents==12500 and evidence_race.returned_by==return_actor
    assert frappe.db.get_value('Stock Entry',evidence_race.receipt,'docstatus')==1
    assert frappe.db.count('Stock Entry',{'remarks':'Controlled CCPC material return: ci-return-race-loser'})==0
    totals=frappe.db.get_value('Withdrawal Slip Item',race_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==2 and flt(totals.returned_qty)==1 and flt(totals.net_used_qty)==1
    race_sle=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':evidence_race.receipt,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(race_sle)==1 and flt(race_sle[0].actual_qty,6)==1 and flt(race_sle[0].stock_value_difference,2)==125
    race_gl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':evidence_race.receipt,'is_cancelled':0},fields=['account','debit','credit','department','cost_center'])
    assert flt(sum(g.debit for g in race_gl),2)==125 and flt(sum(g.credit for g in race_gl),2)==125
    assert flt(sum(g.credit-g.debit for g in race_gl if g.account==account and g.department==dep and g.cost_center==center),2)==125
    race_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(race_bin.actual_qty,6)==17 and flt(race_bin.valuation_rate,6)==125 and flt(race_bin.stock_value,2)==2125,dict(race_bin)
    print('CCPC_CONCURRENT_RETURN_PASS: one receipt/audit, competing return and retry rejected, quantity=17 value=2125',flush=True)
    # Multiple legitimate returns via the new cumulative path; retain and
    # rerun all earlier first-return service regressions unchanged.
    from ccpcerp.ccpc_erp.linked_return_posting import post_return
    first_record_before=frappe.get_doc('CCPC Material Return',return_id).as_dict()
    before_cumulative=return_snapshot()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        for qty,rid,reason in [(1,'ci-first-return-001','identifier already used'),(3,'ci-excess-return-001','within the unreturned issue quantity')]:
            try:
                post_return(linked.name,issue_name,original_row,qty,rid)
            except ReturnPolicyError as exc:
                assert reason in str(exc),str(exc)
                frappe.db.rollback()
            else:
                frappe.db.rollback()
                raise AssertionError('Invalid cumulative return accepted')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert before_cumulative==return_snapshot()
    frappe.db.rollback()
    frappe.set_user(race_peer)
    try:
        second_id=post_return(linked.name,issue_name,original_row,2,'ci-cumulative-return-002')
        assert second_id=='ci-cumulative-return-002'
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert first_record_before==frappe.get_doc('CCPC Material Return',return_id).as_dict()
    records=frappe.get_all('CCPC Material Return',filters={'original_issue':issue_name},fields=['name','receipt','returned_qty','returned_cost_cents','returned_by'],order_by='name')
    assert len(records)==2 and len({r.receipt for r in records})==2
    assert sum(r.returned_qty for r in records)==3 and sum(r.returned_cost_cents for r in records)==37500
    second_return=frappe.get_doc('CCPC Material Return',second_id)
    assert second_return.returned_qty==2 and second_return.returned_cost_cents==25000 and second_return.returned_by==race_peer
    assert second_return.expense_revision==approved['Expense'] and second_return.center_revision==approved['Center']
    total_receipt_qty=total_receipt_cost=total_credit=0
    for r in records:
        assert frappe.db.get_value('Stock Entry',r.receipt,'docstatus')==1
        sles=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':r.receipt,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
        assert len(sles)==1 and flt(sles[0].actual_qty,6)==r.returned_qty and flt(sles[0].stock_value_difference,2)==r.returned_cost_cents/100
        total_receipt_qty+=sles[0].actual_qty
        total_receipt_cost+=sles[0].stock_value_difference
        gls=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':r.receipt,'is_cancelled':0},fields=['debit','credit','account','department','cost_center','company'])
        assert gls and all(g.company==company for g in gls)
        assert flt(sum(g.debit for g in gls),2)==r.returned_cost_cents/100 and flt(sum(g.credit for g in gls),2)==r.returned_cost_cents/100
        total_credit+=sum(g.credit-g.debit for g in gls if g.account==account and g.department==dep and g.cost_center==center)
    assert flt(total_receipt_qty,6)==3 and flt(total_receipt_cost,2)==375 and flt(total_credit,2)==375
    linked.reload()
    assert linked.status=='Fully Issued' and flt(linked.items[0].issued_qty)==3 and flt(linked.items[0].returned_qty)==3 and flt(linked.items[0].net_used_qty)==0
    assert original_before==frappe.get_doc('Stock Entry',issue_name).as_dict()
    assert original_ledger==frappe.get_all('Stock Ledger Entry',filters={'voucher_no':issue_name},fields=['name','actual_qty','stock_value_difference','is_cancelled'],order_by='name')
    assert original_gl==frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':issue_name},fields=['name','account','debit','credit','is_cancelled','department','cost_center'],order_by='name')
    final_return_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(final_return_bin.actual_qty,6)==19 and flt(final_return_bin.valuation_rate,6)==125 and flt(final_return_bin.stock_value,2)==2375,dict(final_return_bin)
    completed_returns=return_snapshot()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        try:
            post_return(linked.name,issue_name,original_row,1,'ci-over-complete-001')
        except ReturnPolicyError as exc:
            assert 'within the unreturned issue quantity' in str(exc),str(exc)
            frappe.db.rollback()
        else:
            raise AssertionError('Return accepted after full quantity recovered')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert completed_returns==return_snapshot()
    assert frappe.db.count('CCPC Material Return')==4
    frappe.db.rollback()
    print('CCPC_CUMULATIVE_RETURN_PASS: 2 receipts, 3 returned, net used zero, expense credit375, quantity=19 value=2375',flush=True)
    # Compete for the last unreturned unit of the previously partially returned issue.
    first_race_record=frappe.get_doc('CCPC Material Return',winning_return).as_dict()
    assert frappe.db.get_value('Withdrawal Slip Item',race_child,'returned_qty')==1
    assert frappe.db.count('CCPC Material Return',{'original_issue':race_issue})==1
    frappe.db.rollback()
    cumulative_race_code=chr(10).join([
        "import frappe,sys",
        "from ccpcerp.ccpc_erp.linked_return_posting import post_return",
        "from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    frappe.set_user(sys.argv[5])",
        "    assert frappe.db.get_value('Withdrawal Slip Item',sys.argv[6],'returned_qty')==1",
        "    print('CCPC_CUMULATIVE_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)",
        "    try:",
        "        post_return(sys.argv[2],sys.argv[3],sys.argv[4],1,'ci-cumulative-race-loser')",
        "    except frappe.QueryDeadlockError as exc:",
        "        cause=exc.__cause__",
        "        assert cause is not None and cause.args[0]==1020 and 'tabWithdrawal Slip' in str(cause),str(exc)",
        "        frappe.db.rollback()",
        "    except ReturnPolicyError as exc:",
        "        assert 'within the unreturned issue quantity' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Competing last-unit return accepted')",
        "    assert frappe.db.count('CCPC Material Return',{'original_issue':sys.argv[3]})==2",
        "    assert frappe.db.get_value('Withdrawal Slip Item',sys.argv[6],'returned_qty')==2",
        "    frappe.db.rollback()",
        "    try:",
        "        post_return(sys.argv[2],sys.argv[3],sys.argv[4],1,'ci-cumulative-race-loser')",
        "    except ReturnPolicyError as exc:",
        "        assert 'within the unreturned issue quantity' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Fresh excess return accepted')",
        "    print('CCPC_CUMULATIVE_RACE_LOSER_AND_RETRY_REJECTED',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    competitor=None
    frappe.set_user(return_actor)
    try:
        last_return=post_return(race.name,race_issue,race_row,1,'ci-cumulative-race-winner')
        assert last_return=='ci-cumulative-race-winner'
        competitor=subprocess.Popen([sys.executable,'-B','-c',cumulative_race_code,sys.argv[1],race.name,race_issue,race_row,race_peer,race_child],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+30
        connection_id=None
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith('CCPC_CUMULATIVE_RACE_READY:'):
                connection_id=int(line.split(':',1)[1])
                break
            if not line:
                break
        assert connection_id is not None,'Cumulative return peer did not reach pre-commit read'
        assert connection_id!=frappe.db.sql('SELECT CONNECTION_ID()')[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql('SHOW FULL PROCESSLIST',as_dict=True):
                query=process.get('Info') or ''
                if int(process.get('Id') or 0)==connection_id and 'tabWithdrawal Slip' in query and 'FOR UPDATE' in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,'Cumulative return peer exited before lock contention'
            time.sleep(0.1)
        assert blocked,'No observed cumulative return lock contention'
        print('CCPC_CUMULATIVE_RACE_LOCK_OBSERVED',flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        print(chr(10).join(line for line in output.splitlines() if line.startswith('CCPC_CUMULATIVE_RACE_')),flush=True)
        assert competitor.returncode==0 and 'CCPC_CUMULATIVE_RACE_LOSER_AND_RETRY_REJECTED' in output.splitlines(),('Cumulative return peer failed',competitor.returncode,errors[-1200:])
    finally:
        if competitor is not None and competitor.poll() is None:
            competitor.kill()
            competitor.communicate()
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert first_race_record==frappe.get_doc('CCPC Material Return',winning_return).as_dict()
    assert frappe.db.count('CCPC Material Return')==5
    assert not frappe.db.exists('CCPC Material Return','ci-cumulative-race-loser')
    assert not frappe.db.count('Stock Entry',{'remarks':'Controlled CCPC material return: ci-cumulative-race-loser'})
    records=frappe.get_all('CCPC Material Return',filters={'original_issue':race_issue},fields=['name','receipt','returned_qty','returned_cost_cents'],order_by='name')
    assert len(records)==2 and len({r.receipt for r in records})==2
    assert sum(r.returned_qty for r in records)==2 and sum(r.returned_cost_cents for r in records)==25000
    for r in records:
        assert frappe.db.get_value('Stock Entry',r.receipt,'docstatus')==1
        sles=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':r.receipt,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
        assert len(sles)==1 and flt(sles[0].actual_qty,6)==1 and flt(sles[0].stock_value_difference,2)==125
        gls=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':r.receipt,'is_cancelled':0},fields=['account','debit','credit','department','cost_center','company'])
        assert gls and all(g.company==company for g in gls)
        assert flt(sum(g.debit for g in gls),2)==125 and flt(sum(g.credit for g in gls),2)==125
        assert flt(sum(g.credit-g.debit for g in gls if g.account==account and g.department==dep and g.cost_center==center),2)==125
    totals=frappe.db.get_value('Withdrawal Slip Item',race_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==2 and flt(totals.returned_qty)==2 and flt(totals.net_used_qty)==0
    final_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(final_bin.actual_qty,6)==20 and flt(final_bin.valuation_rate,6)==125 and flt(final_bin.stock_value,2)==2500,dict(final_bin)
    print('CCPC_CUMULATIVE_RETURN_CONCURRENCY_PASS: one final receipt, two total returns, net used zero, quantity=20 value=2500',flush=True)
    # A normal document save may not forge quantities maintained by posting.
    # All deliberate database corruption below is uncommitted in this disposable
    # test database and rolled back; it is never a repair procedure.
    def protection_snapshot():
        state=return_snapshot()
        state['race_slip']=frappe.get_doc('Withdrawal Slip',race.name).as_dict()
        state['all_slips']=frappe.get_all('Withdrawal Slip',fields=['name','status'],order_by='name')
        state['all_items']=frappe.get_all('Withdrawal Slip Item',fields=['name','parent','issued_qty','returned_qty','net_used_qty'],order_by='name')
        return state
    protected=protection_snapshot()
    frappe.db.rollback()
    for actor,field in [('Administrator','returned_qty'),(return_actor,'returned_qty'),('Administrator','both')]:
        frappe.set_user(actor)
        try:
            edited=frappe.get_doc('Withdrawal Slip',race.name)
            if field=='both':
                edited.items[0].issued_qty=1
            edited.items[0].returned_qty=1
            try:
                # Deliberately bypass permission checks to exercise the controller
                # even for a privileged server-side document save.
                edited.save(ignore_permissions=True)
            except frappe.ValidationError as exc:
                assert 'controlled by stock posting' in str(exc),str(exc)
            else:
                raise AssertionError('Forged persisted tracking accepted')
        finally:
            frappe.db.rollback()
            frappe.set_user('Administrator')
            frappe.db.rollback()
        assert protected==protection_snapshot()
        frappe.db.rollback()
    fabricated=withdrawal(1)
    fabricated.items[0].issued_qty=1
    fabricated.items[0].returned_qty=1
    try:
        fabricated.insert(ignore_permissions=True)
    except frappe.ValidationError as exc:
        assert 'controlled by stock posting' in str(exc),str(exc)
    else:
        raise AssertionError('Fabricated new tracking accepted')
    finally:
        frappe.db.rollback()
    assert protected==protection_snapshot()
    frappe.db.rollback()
    print('CCPC_POSTED_TRACKING_GUARD_PASS: three forged edits and one fabricated insert rejected',flush=True)
    record_name=winning_return
    receipt_name=frappe.db.get_value('CCPC Material Return',record_name,'receipt')
    sle_name=frappe.get_value('Stock Ledger Entry',{'voucher_no':receipt_name,'is_cancelled':0},'name')
    gl_name=frappe.get_value('GL Entry',{'voucher_type':'Stock Entry','voucher_no':receipt_name,'account':account,'is_cancelled':0},'name')
    assert sle_name and gl_name
    frappe.db.rollback()
    cases=[
        ('CCPC Material Return',record_name,{'returned_cost_cents':12499},'Prior return cost mismatch'),
        ('CCPC Material Return',record_name,{'department':other_dep},'Prior return source provenance mismatch'),
        ('Stock Ledger Entry',sle_name,{'stock_value_difference':124},'Return Stock Ledger mismatch'),
        ('GL Entry',gl_name,{'credit':124},'Return GL totals mismatch'),
        ('Withdrawal Slip Item',race_child,{'returned_qty':1,'net_used_qty':1},'Recorded return history does not match Withdrawal Slip tracking'),
    ]
    for dt,name,changes,reason in cases:
        try:
            frappe.db.set_value(dt,name,changes,update_modified=False)
            frappe.set_user(return_actor)
            try:
                post_return(race.name,race_issue,race_row,1,'ci-corrupt-history-probe')
            except ReturnPolicyError as exc:
                assert reason in str(exc),(reason,str(exc))
            else:
                raise AssertionError('Inconsistent return history accepted: '+dt)
        finally:
            frappe.db.rollback()
            frappe.set_user('Administrator')
            frappe.db.rollback()
        assert protected==protection_snapshot()
        frappe.db.rollback()
    print('CCPC_RETURN_HISTORY_INTEGRITY_PASS: five inconsistent history cases rejected and rolled back',flush=True)
    # Full compensating reversal of the first one-unit return, with original
    # issue and receipt remaining submitted. Reuse restored allowance once.
    from ccpcerp.ccpc_erp.linked_return_posting import reverse_return
    reversal_meta=frappe.get_meta('CCPC Material Return Reversal')
    assert not reversal_meta.permissions and not reversal_meta.allow_rename
    reversal_fields=('request_id','material_return','withdrawal_slip','original_issue','company','compensation','compensation_row','reversed_qty','reversed_cost_cents','reversed_by','reversed_at','reason')
    for fieldname in reversal_fields:
        df=reversal_meta.get_field(fieldname)
        assert df and df.read_only and df.no_copy and frappe.db.has_column('CCPC Material Return Reversal',fieldname)
    indexes=frappe.db.sql('SHOW INDEX FROM '+chr(96)+'tabCCPC Material Return Reversal'+chr(96),as_dict=True)
    for fieldname in ('request_id','material_return','compensation'):
        assert any(r.Column_name==fieldname and int(r.Non_unique)==0 and int(r.Seq_in_index)==1 for r in indexes)
    def reversal_snapshot():
        state=protection_snapshot()
        state['reversals']=[frappe.get_doc('CCPC Material Return Reversal',name).as_dict() for name in frappe.get_all('CCPC Material Return Reversal',pluck='name',order_by='name')]
        return state
    initial_reversal_state=reversal_snapshot()
    original_return_before=frappe.get_doc('CCPC Material Return',return_id).as_dict()
    original_receipt_before=frappe.get_doc('Stock Entry',evidence.receipt).as_dict()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        try:
            reverse_return(linked.name,issue_name,original_row,return_id,'ci-reversal-self-001','Synthetic same actor test')
        except ReturnPolicyError as exc:
            assert 'different authorized employee' in str(exc),str(exc)
        else:
            raise AssertionError('Original return actor reversed own transaction')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert initial_reversal_state==reversal_snapshot()
    frappe.db.rollback()
    frappe.set_user(race_peer)
    try:
        reversal_id=reverse_return(linked.name,issue_name,original_row,return_id,'ci-return-reversal-001','Synthetic corrected return')
        assert reversal_id=='ci-return-reversal-001'
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    rev=frappe.get_doc('CCPC Material Return Reversal',reversal_id)
    assert rev.material_return==return_id and rev.original_issue==issue_name and rev.withdrawal_slip==linked.name
    assert rev.reversed_qty==1 and rev.reversed_cost_cents==12500 and rev.reversed_by==race_peer
    assert rev.reason=='Synthetic corrected return'
    assert frappe.db.get_value('Stock Entry',rev.compensation,'docstatus')==1
    cs=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':rev.compensation,'is_cancelled':0},fields=['actual_qty','stock_value_difference','voucher_detail_no'])
    assert len(cs)==1 and cs[0].voucher_detail_no==rev.compensation_row and flt(cs[0].actual_qty,6)==-1 and flt(cs[0].stock_value_difference,2)==-125
    cg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':rev.compensation,'is_cancelled':0},fields=['account','debit','credit','company','department','cost_center'])
    assert cg and all(g.company==company for g in cg)
    assert flt(sum(g.debit for g in cg),2)==125 and flt(sum(g.credit for g in cg),2)==125
    assert flt(sum(g.debit-g.credit for g in cg if g.account==account and g.department==dep and g.cost_center==center),2)==125
    linked.reload()
    assert flt(linked.items[0].issued_qty)==3 and flt(linked.items[0].returned_qty)==2 and flt(linked.items[0].net_used_qty)==1
    cb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(cb.actual_qty,6)==19 and flt(cb.valuation_rate,6)==125 and flt(cb.stock_value,2)==2375,dict(cb)
    assert original_return_before==frappe.get_doc('CCPC Material Return',return_id).as_dict()
    assert original_receipt_before==frappe.get_doc('Stock Entry',evidence.receipt).as_dict()
    assert original_before==frappe.get_doc('Stock Entry',issue_name).as_dict()
    print('CCPC_RETURN_REVERSAL_POSTING_PASS: expense debit125, quantity=19 value=2375, original receipt preserved',flush=True)
    reversed_state=reversal_snapshot()
    frappe.db.rollback()
    frappe.set_user(race_peer)
    try:
        try:
            reverse_return(linked.name,issue_name,original_row,return_id,'ci-return-reversal-002','Synthetic duplicate reversal')
        except ReturnPolicyError as exc:
            assert 'already reversed' in str(exc),str(exc)
        else:
            raise AssertionError('Duplicate reversal accepted')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    try:
        frappe.get_doc('Stock Entry',rev.compensation).cancel()
    except frappe.ValidationError as exc:
        assert 'Material return evidence exists' in str(exc),str(exc)
    else:
        raise AssertionError('Compensating voucher cancellation accepted')
    finally:
        frappe.db.rollback()
    try:
        edited=frappe.get_doc('CCPC Material Return Reversal',reversal_id)
        edited.reason='Changed evidence'
        edited.save(ignore_permissions=True)
    except frappe.ValidationError as exc:
        assert 'controlled by the reversal service' in str(exc),str(exc)
    else:
        raise AssertionError('Reversal evidence edit accepted')
    finally:
        frappe.db.rollback()
    assert reversed_state==reversal_snapshot()
    frappe.db.rollback()
    frappe.set_user(return_actor)
    try:
        restored_id=post_return(linked.name,issue_name,original_row,1,'ci-restored-return-001')
        assert restored_id=='ci-restored-return-001'
        frappe.db.commit()
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    linked.reload()
    assert flt(linked.items[0].issued_qty)==3 and flt(linked.items[0].returned_qty)==3 and flt(linked.items[0].net_used_qty)==0
    assert frappe.db.count('CCPC Material Return',{'original_issue':issue_name})==3
    assert frappe.db.count('CCPC Material Return Reversal',{'original_issue':issue_name})==1
    assert frappe.db.count('CCPC Material Return')==6
    assert original_return_before==frappe.get_doc('CCPC Material Return',return_id).as_dict()
    assert original_receipt_before==frappe.get_doc('Stock Entry',evidence.receipt).as_dict()
    cb=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(cb.actual_qty,6)==20 and flt(cb.valuation_rate,6)==125 and flt(cb.stock_value,2)==2500,dict(cb)
    print('CCPC_RETURN_REVERSAL_RESTORE_ALLOWANCE_PASS: duplicate reversal blocked, restored quantity returned once',flush=True)
    # Actual native cost mismatch, deliberately uncommitted extra receipt.
    mismatch_before=reversal_snapshot()
    frappe.db.rollback()
    try:
        repriced=frappe.get_doc(dict(doctype='Stock Entry',stock_entry_type='Material Receipt',purpose='Material Receipt',company=company,department=dep,items=[dict(item_code=item.name,t_warehouse=warehouse,qty=20,basic_rate=175,expense_account=account,cost_center=center,department=dep)]))
        repriced.insert()
        repriced.submit()
        test_bin=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
        assert flt(test_bin.actual_qty,6)==40 and flt(test_bin.valuation_rate,6)==150 and flt(test_bin.stock_value,2)==6000,dict(test_bin)
        frappe.set_user(return_actor)
        try:
            reverse_return(linked.name,issue_name,original_row,second_id,'ci-return-cost-mismatch','Synthetic native cost mismatch')
        except ReturnPolicyError as exc:
            assert 'Native reversal cost differs' in str(exc),str(exc)
        else:
            raise AssertionError('Reversal at differing native valuation accepted')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert mismatch_before==reversal_snapshot()
    print('CCPC_RETURN_REVERSAL_COST_MISMATCH_PASS: native cost150 rejected against original125; full rollback',flush=True)
    # Failure after real compensation, audit and slip synchronization.
    target_return='ci-return-rollback-001'
    target_evidence=frappe.get_doc('CCPC Material Return',target_return)
    target_before=target_evidence.as_dict()
    target_slip=target_evidence.withdrawal_slip
    target_issue=target_evidence.original_issue
    target_row=target_evidence.original_issue_row
    target_child=frappe.db.get_value('Stock Entry Detail',target_row,'withdrawal_slip_item')
    reverse_id='ci-reversal-race-winner'
    def complete_reversal_snapshot():
        state=reversal_snapshot()
        state['target_slip']=frappe.get_doc('Withdrawal Slip',target_slip).as_dict()
        state['details']=frappe.get_all('Stock Entry Detail',fields=['name','parent','item_code','transfer_qty'],order_by='name')
        return state
    reversal_peer='ci-reversal-race-peer@example.invalid'
    frappe.get_doc(dict(doctype='User',email=reversal_peer,first_name='Synthetic reversal peer',enabled=1,user_type='System User',send_welcome_email=0,roles=[dict(role='Stockroom Personnel')])).insert()
    frappe.get_doc(dict(doctype='User Permission',user=reversal_peer,allow='Company',for_value=company,apply_to_all_doctypes=1)).insert()
    frappe.db.commit()
    baseline_reversal=complete_reversal_snapshot()
    frappe.db.rollback()
    injected_reversal=[]
    class InjectedReversalFailure(Exception):
        pass
    def reverse_sync_then_fail(slip_name):
        old_sync(slip_name)
        assert slip_name==target_slip
        record=frappe.get_doc('CCPC Material Return Reversal',reverse_id)
        assert record.material_return==target_return
        assert frappe.db.get_value('Stock Entry',record.compensation,'docstatus')==1
        assert frappe.db.count('Stock Ledger Entry',{'voucher_no':record.compensation,'is_cancelled':0})==1
        assert frappe.db.count('GL Entry',{'voucher_type':'Stock Entry','voucher_no':record.compensation,'is_cancelled':0})>0
        assert frappe.db.get_value('Withdrawal Slip Item',target_child,'returned_qty')==0
        injected_reversal.append(record.compensation)
        print('CCPC_REVERSAL_FAILURE_INJECTED_AFTER_POSTING_AUDIT_AND_TRACKING',flush=True)
        raise InjectedReversalFailure('Synthetic reversal failure before commit')
    frappe.set_user(race_peer)
    try:
        with patch.object(return_service,'sync_withdrawal_slip_issue_status_for_name',reverse_sync_then_fail):
            try:
                reverse_return(target_slip,target_issue,target_row,target_return,reverse_id,'Synthetic recovery rehearsal')
            except InjectedReversalFailure:
                frappe.db.rollback()
            else:
                raise AssertionError('Injected reversal failure not propagated')
    finally:
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert len(injected_reversal)==1 and not frappe.db.exists('Stock Entry',injected_reversal[0])
    assert not frappe.db.exists('CCPC Material Return Reversal',reverse_id)
    assert baseline_reversal==complete_reversal_snapshot(),'Reversal rollback left persisted changes'
    frappe.db.rollback()
    print('CCPC_REVERSAL_TRANSACTION_ROLLBACK_PASS',flush=True)
    # Retry the same ID while an independent authorized actor competes.
    reversal_race_code=chr(10).join([
        "import frappe,sys",
        "from ccpcerp.ccpc_erp.linked_return_posting import reverse_return",
        "from ccpcerp.ccpc_erp.linked_return_policy import ReturnPolicyError",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    frappe.set_user(sys.argv[6])",
        "    assert frappe.db.count('CCPC Material Return Reversal',{'material_return':sys.argv[5]})==0",
        "    print('CCPC_REVERSAL_RACE_READY:'+str(frappe.db.sql('SELECT CONNECTION_ID()')[0][0]),flush=True)",
        "    try:",
        "        reverse_return(sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5],'ci-reversal-race-loser','Synthetic competing reversal')",
        "    except frappe.QueryDeadlockError as exc:",
        "        cause=exc.__cause__",
        "        assert cause is not None and cause.args[0]==1020 and 'tabWithdrawal Slip' in str(cause),str(exc)",
        "        frappe.db.rollback()",
        "    except ReturnPolicyError as exc:",
        "        assert 'already reversed' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Competing reversal accepted')",
        "    assert frappe.db.count('CCPC Material Return Reversal',{'material_return':sys.argv[5]})==1",
        "    frappe.db.rollback()",
        "    try:",
        "        reverse_return(sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5],'ci-reversal-race-loser','Synthetic fresh retry')",
        "    except ReturnPolicyError as exc:",
        "        assert 'already reversed' in str(exc),str(exc)",
        "        frappe.db.rollback()",
        "    else:",
        "        frappe.db.rollback()",
        "        raise AssertionError('Fresh duplicate reversal accepted')",
        "    print('CCPC_REVERSAL_RACE_LOSER_AND_RETRY_REJECTED',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    competitor=None
    frappe.set_user(race_peer)
    try:
        assert reverse_return(target_slip,target_issue,target_row,target_return,reverse_id,'Synthetic successful retry')==reverse_id
        competitor=subprocess.Popen([sys.executable,'-B','-c',reversal_race_code,sys.argv[1],target_slip,target_issue,target_row,target_return,reversal_peer],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        deadline=time.monotonic()+30
        connection_id=None
        while time.monotonic()<deadline:
            if not select.select([competitor.stdout],[],[],1)[0]:
                continue
            line=competitor.stdout.readline()
            if line.startswith('CCPC_REVERSAL_RACE_READY:'):
                connection_id=int(line.split(':',1)[1])
                break
            if not line:
                break
        assert connection_id is not None,'Reversal competitor did not reach pre-commit read'
        assert connection_id!=frappe.db.sql('SELECT CONNECTION_ID()')[0][0]
        blocked=False
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            for process in frappe.db.sql('SHOW FULL PROCESSLIST',as_dict=True):
                query=process.get('Info') or ''
                if int(process.get('Id') or 0)==connection_id and 'tabWithdrawal Slip' in query and 'FOR UPDATE' in query.upper():
                    blocked=True
                    break
            if blocked:
                break
            assert competitor.poll() is None,'Reversal peer exited before lock contention'
            time.sleep(0.1)
        assert blocked,'No observed reversal row-lock contention'
        print('CCPC_REVERSAL_RACE_LOCK_OBSERVED',flush=True)
        frappe.db.commit()
        output,errors=competitor.communicate(timeout=45)
        print(chr(10).join(line for line in output.splitlines() if line.startswith('CCPC_REVERSAL_RACE_')),flush=True)
        assert competitor.returncode==0 and 'CCPC_REVERSAL_RACE_LOSER_AND_RETRY_REJECTED' in output.splitlines(),('Reversal competitor failed',competitor.returncode,errors[-1200:])
    finally:
        if competitor is not None and competitor.poll() is None:
            competitor.kill()
            competitor.communicate()
        frappe.db.rollback()
        frappe.set_user('Administrator')
        frappe.db.rollback()
    assert frappe.db.count('CCPC Material Return Reversal')==2
    assert frappe.db.count('CCPC Material Return Reversal',{'material_return':target_return})==1
    assert not frappe.db.exists('CCPC Material Return Reversal','ci-reversal-race-loser')
    assert not frappe.db.count('Stock Entry',{'remarks':'Controlled CCPC material return reversal: ci-reversal-race-loser'})
    result_reversal=frappe.get_doc('CCPC Material Return Reversal',reverse_id)
    assert result_reversal.reversed_by==race_peer and result_reversal.reversed_qty==1 and result_reversal.reversed_cost_cents==12500
    assert target_before==frappe.get_doc('CCPC Material Return',target_return).as_dict()
    assert frappe.db.get_value('Stock Entry',target_evidence.receipt,'docstatus')==1
    assert frappe.db.get_value('Stock Entry',result_reversal.compensation,'docstatus')==1
    totals=frappe.db.get_value('Withdrawal Slip Item',target_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==0 and flt(totals.net_used_qty)==1
    sl=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':result_reversal.compensation,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
    assert len(sl)==1 and flt(sl[0].actual_qty,6)==-1 and flt(sl[0].stock_value_difference,2)==-125
    gl=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':result_reversal.compensation,'is_cancelled':0},fields=['account','debit','credit','company','department','cost_center'])
    assert gl and all(g.company==company for g in gl)
    assert flt(sum(g.debit for g in gl),2)==125 and flt(sum(g.credit for g in gl),2)==125
    assert flt(sum(g.debit-g.credit for g in gl if g.account==account and g.department==dep and g.cost_center==center),2)==125
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==19 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2375,dict(balance)
    print('CCPC_REVERSAL_CONCURRENCY_AND_RETRY_PASS: one committed compensation, quantity=19 value=2375 expense debit125',flush=True)
    # Actual Frappe WSGI requests, independent request transactions and token
    # authentication. Random disposable credentials never printed or exported.
    frappe.db.rollback()
    http_code=chr(10).join([
        "import frappe,sys,secrets",
        "from frappe.utils.password import set_encrypted_password",
        "from frappe.app import application",
        "from werkzeug.test import Client",
        "from werkzeug.wrappers import Response",
        "db,slip,good,peer,wrong=sys.argv[1:]",
        "def connect():",
        "    frappe.init('ci-cross.localhost',sites_path='.')",
        "    frappe.connect()",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==db",
        "connect()",
        "try:",
        "    headers={}",
        "    for actor in (good,peer,wrong):",
        "        key=secrets.token_hex(12)",
        "        secret=secrets.token_hex(32)",
        "        frappe.db.set_value('User',actor,'api_key',key)",
        "        set_encrypted_password('User',actor,secret,'api_secret')",
        "        headers[actor]={'Host':'ci-cross.localhost','Authorization':'token '+key+':'+secret}",
        "    frappe.db.commit()",
        "finally:",
        "    frappe.destroy()",
        "prefix='/api/method/ccpcerp.ccpc_erp.linked_return_api.'",
        "def call(method,actor,payload,verb='POST'):",
        "    client=Client(application,Response,use_cookies=False)",
        "    response=client.open(prefix+method,method=verb,json=payload if verb=='POST' else None,",
        "        query_string=payload if verb=='GET' else None,",
        "        headers=headers.get(actor,{'Host':'ci-cross.localhost'}),buffered=True)",
        "    return response",
        "def denied(response,label):",
        "    assert response.status_code in (401,403,405,417), (label,response.status_code)",
        "ctx={'withdrawal_slip':slip}",
        "r=call('get_return_context',good,ctx)",
        "assert r.status_code==200,('context',r.status_code)",
        "assert r.json['message']['remaining_qty']==1",
        "payload=dict(ctx,requested_qty=1,request_id='ci-http-return-001')",
        "denied(call('submit_return',None,payload),'guest')",
        "denied(call('submit_return',wrong,payload),'wrong Company')",
        "denied(call('submit_return',good,payload,'GET'),'GET')",
        "denied(call('submit_return',good,dict(payload,requested_qty='1.5')),'fraction')",
        "r=call('submit_return',good,payload)",
        "assert r.status_code==200 and r.json['message']=={'name':'ci-http-return-001','submitted':1},('return',r.status_code)",
        "denied(call('submit_return',good,payload),'duplicate')",
        "r=call('get_return_context',peer,ctx)",
        "assert r.status_code==200",
        "result=r.json['message']",
        "assert result['remaining_qty']==0",
        "assert any(x['name']=='ci-http-return-001' and x['can_reverse'] for x in result['records'])",
        "rev=dict(ctx,material_return='ci-http-return-001',request_id='ci-http-reversal-001',reason='Synthetic HTTP reversal')",
        "denied(call('submit_reversal',good,rev),'self reversal')",
        "denied(call('submit_reversal',wrong,rev),'wrong Company reversal')",
        "denied(call('submit_reversal',peer,rev,'GET'),'GET reversal')",
        "r=call('submit_reversal',peer,rev)",
        "assert r.status_code==200 and r.json['message']=={'name':'ci-http-reversal-001','submitted':1},('reversal',r.status_code)",
        "denied(call('submit_reversal',peer,rev),'duplicate reversal')",
        "r=call('get_return_context',good,ctx)",
        "assert r.status_code==200 and r.json['message']['remaining_qty']==1",
        "assert any(x['name']=='ci-http-return-001' and x['reversed'] for x in r.json['message']['records'])",
        "print('CCPC_RETURN_HTTP_REQUESTS_PASS',flush=True)"
    ])
    http_result=subprocess.run([sys.executable,'-B','-c',http_code,sys.argv[1],target_slip,return_actor,race_peer,wrong_actor],capture_output=True,text=True,timeout=120)
    assert http_result.returncode==0 and 'CCPC_RETURN_HTTP_REQUESTS_PASS' in http_result.stdout.splitlines(),('HTTP probe failed',http_result.returncode,http_result.stderr[-1500:])
    frappe.db.rollback()
    http_record=frappe.get_doc('CCPC Material Return','ci-http-return-001')
    http_reverse=frappe.get_doc('CCPC Material Return Reversal','ci-http-reversal-001')
    assert http_record.original_issue==target_issue and http_record.returned_by==return_actor
    assert http_reverse.material_return==http_record.name and http_reverse.reversed_by==race_peer
    assert frappe.db.count('CCPC Material Return')==7 and frappe.db.count('CCPC Material Return Reversal')==3
    for voucher,qty,debit in [(http_record.receipt,1,-125),(http_reverse.compensation,-1,125)]:
        assert frappe.db.get_value('Stock Entry',voucher,'docstatus')==1
        ls=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':voucher,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
        assert len(ls)==1 and flt(ls[0].actual_qty,6)==qty and flt(ls[0].stock_value_difference,2)==qty*125
        lg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher,'is_cancelled':0},fields=['account','debit','credit','department','cost_center'])
        assert flt(sum(g.debit for g in lg),2)==125 and flt(sum(g.credit for g in lg),2)==125
        assert flt(sum(g.debit-g.credit for g in lg if g.account==account and g.department==dep and g.cost_center==center),2)==debit
    totals=frappe.db.get_value('Withdrawal Slip Item',target_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==0 and flt(totals.net_used_qty)==1
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==19 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2375
    print('CCPC_RETURN_HTTP_INTEGRATION_PASS: authenticated return/reversal committed, nine denied requests, exact stock and GL',flush=True)
    # Session-cookie WSGI requests use real login and native CSRF validation.
    # Only token bootstrap is instrumented, because Desk assets are not built.
    frappe.db.rollback()
    session_code=chr(10).join([
        "import frappe,sys,secrets",
        "import frappe.app as app",
        "from frappe.sessions import get_csrf_token",
        "from frappe.utils.password import update_password",
        "from werkzeug.test import Client",
        "from werkzeug.wrappers import Response",
        "from unittest.mock import patch",
        "db,slip,good,peer,wrong=sys.argv[1:]",
        "base='http://ci-cross.localhost'",
        "prefix='/api/method/ccpcerp.ccpc_erp.linked_return_api.'",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==db",
        "    assert not frappe.conf.ignore_csrf and not frappe.conf.get('allowed_referrers')",
        "    passwords={actor:secrets.token_hex(24) for actor in (good,peer,wrong)}",
        "    for actor,pwd in passwords.items():",
        "        update_password(actor,pwd)",
        "    frappe.db.commit()",
        "finally:",
        "    frappe.destroy()",
        "clients={}",
        "tokens={}",
        "for actor in (good,peer,wrong):",
        "    c=Client(app.application,Response,use_cookies=True)",
        "    r=c.post('/api/method/login',base_url=base,data={'usr':actor,'pwd':passwords[actor]},buffered=True)",
        "    assert r.status_code==200 and r.json['message']=='Logged In',('login',r.status_code)",
        "    sid=c.get_cookie('sid',domain='ci-cross.localhost')",
        "    assert sid is not None and sid.value not in ('','Guest')",
        "    # No Desk assets in this bench. Bootstrap native CSRF exactly as Desk",
        "    # does, within a real authenticated GET, then remove the test-only hook.",
        "    original_init=app.init_request",
        "    captured=[]",
        "    def bootstrap(request):",
        "        original_init(request)",
        "        assert request.method=='GET' and frappe.session.user==actor",
        "        assert frappe.session.sid==sid.value",
        "        captured.append(get_csrf_token())",
        "    with patch.object(app,'init_request',bootstrap):",
        "        r=c.get('/api/method/frappe.auth.get_logged_user',base_url=base,buffered=True)",
        "    assert r.status_code==200 and r.json['message']==actor",
        "    assert len(captured)==1 and captured[0]",
        "    clients[actor]=c",
        "    tokens[actor]=captured[0]",
        "assert len(set(tokens.values()))==3",
        "def call(actor,method,payload,token='valid'):",
        "    headers={'X-Requested-With':'XMLHttpRequest'}",
        "    if token=='valid':",
        "        headers['X-Frappe-CSRF-Token']=tokens[actor]",
        "    elif token is not None:",
        "        headers['X-Frappe-CSRF-Token']=token",
        "    return clients[actor].post(prefix+method,base_url=base,data=payload,headers=headers,buffered=True)",
        "def csrf_denied(response,label):",
        "    assert response.status_code==400, (label,response.status_code)",
        "    assert response.json.get('exc_type')=='CSRFTokenError',label",
        "def denied(response,label):",
        "    assert response.status_code in (403,417),(label,response.status_code)",
        "ctx={'withdrawal_slip':slip}",
        "r=call(good,'get_return_context',ctx)",
        "assert r.status_code==200 and r.json['message']['remaining_qty']==1",
        "payload=dict(ctx,requested_qty='1',request_id='ci-session-return-001')",
        "csrf_denied(call(good,'submit_return',payload,None),'missing CSRF')",
        "csrf_denied(call(good,'submit_return',payload,'invalid-token'),'wrong CSRF')",
        "csrf_denied(call(good,'submit_return',payload,tokens[peer]),'other session CSRF')",
        "denied(call(wrong,'submit_return',payload),'wrong Company')",
        "r=call(good,'get_return_context',ctx)",
        "assert r.status_code==200 and r.json['message']['remaining_qty']==1",
        "r=call(good,'submit_return',payload)",
        "assert r.status_code==200 and r.json['message']=={'name':'ci-session-return-001','submitted':1},('session return',r.status_code)",
        "rev=dict(ctx,material_return='ci-session-return-001',request_id='ci-session-reversal-001',reason='Synthetic session reversal')",
        "csrf_denied(call(peer,'submit_reversal',rev,None),'missing reversal CSRF')",
        "csrf_denied(call(peer,'submit_reversal',rev,tokens[good]),'cross-session reversal CSRF')",
        "denied(call(good,'submit_reversal',rev),'self reversal')",
        "r=call(peer,'get_return_context',ctx)",
        "assert r.status_code==200 and r.json['message']['remaining_qty']==0",
        "assert any(x['name']=='ci-session-return-001' and x['can_reverse'] for x in r.json['message']['records'])",
        "r=call(peer,'submit_reversal',rev)",
        "assert r.status_code==200 and r.json['message']=={'name':'ci-session-reversal-001','submitted':1},('session reversal',r.status_code)",
        "r=call(good,'get_return_context',ctx)",
        "assert r.status_code==200 and r.json['message']['remaining_qty']==1",
        "assert any(x['name']=='ci-session-return-001' and x['reversed'] for x in r.json['message']['records'])",
        "print('CCPC_SESSION_CSRF_REQUESTS_PASS',flush=True)"
    ])
    session_result=subprocess.run([sys.executable,'-B','-c',session_code,sys.argv[1],target_slip,return_actor,race_peer,wrong_actor],capture_output=True,text=True,timeout=120)
    assert session_result.returncode==0 and 'CCPC_SESSION_CSRF_REQUESTS_PASS' in session_result.stdout.splitlines(),('Session probe failed',session_result.returncode,session_result.stderr[-1500:])
    frappe.db.rollback()
    session_record=frappe.get_doc('CCPC Material Return','ci-session-return-001')
    session_reverse=frappe.get_doc('CCPC Material Return Reversal','ci-session-reversal-001')
    assert session_record.original_issue==target_issue and session_record.returned_by==return_actor
    assert session_reverse.material_return==session_record.name and session_reverse.reversed_by==race_peer
    assert frappe.db.count('CCPC Material Return')==8 and frappe.db.count('CCPC Material Return Reversal')==4
    for voucher,qty,debit in [(session_record.receipt,1,-125),(session_reverse.compensation,-1,125)]:
        assert frappe.db.get_value('Stock Entry',voucher,'docstatus')==1
        ls=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':voucher,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
        assert len(ls)==1 and flt(ls[0].actual_qty,6)==qty and flt(ls[0].stock_value_difference,2)==qty*125
        lg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher,'is_cancelled':0},fields=['account','debit','credit','department','cost_center'])
        assert flt(sum(g.debit for g in lg),2)==125 and flt(sum(g.credit for g in lg),2)==125
        assert flt(sum(g.debit-g.credit for g in lg if g.account==account and g.department==dep and g.cost_center==center),2)==debit
    totals=frappe.db.get_value('Withdrawal Slip Item',target_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==0 and flt(totals.net_used_qty)==1
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==19 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2375
    print('CCPC_SESSION_CSRF_INTEGRATION_PASS: 3 real logins, 5 CSRF denials, 2 permission denials, exact committed stock and GL',flush=True)
    # Real browser network and actual compiled Desk assets. Test owns a
    # loopback-only ephemeral server and never exports credentials or screenshots.
    import os
    frappe.db.rollback()
    browser_result=subprocess.run([sys.executable,'-B',os.environ['CCPC_BROWSER_PROBE'],sys.argv[1],target_slip,return_actor,race_peer],capture_output=True,text=True,timeout=300)
    for line in browser_result.stdout.splitlines():
        if line.startswith(('CCPC_BROWSER_FAILED_STAGE:','CCPC_BROWSER_DIAGNOSTIC:')):
            print(line,flush=True)
    assert browser_result.returncode==0 and 'CCPC_REAL_DESK_BROWSER_PASS' in browser_result.stdout.splitlines(),('Real browser probe failed',browser_result.returncode)
    def browser_id(prefix):
        ids=[line[len(prefix):] for line in browser_result.stdout.splitlines() if line.startswith(prefix)]
        assert len(ids)==1 and len(ids[0])==39 and ids[0].startswith('return-')
        return ids[0]
    frappe.db.rollback()
    browser_record=frappe.get_doc('CCPC Material Return',browser_id('CCPC_BROWSER_RETURN_ID:'))
    browser_reverse=frappe.get_doc('CCPC Material Return Reversal',browser_id('CCPC_BROWSER_REVERSAL_ID:'))
    assert browser_record.original_issue==target_issue and browser_record.returned_by==return_actor
    assert browser_reverse.material_return==browser_record.name and browser_reverse.reversed_by==race_peer
    assert frappe.db.count('CCPC Material Return')==9 and frappe.db.count('CCPC Material Return Reversal')==5
    for voucher,qty,debit in [(browser_record.receipt,1,-125),(browser_reverse.compensation,-1,125)]:
        assert frappe.db.get_value('Stock Entry',voucher,'docstatus')==1
        ls=frappe.get_all('Stock Ledger Entry',filters={'voucher_no':voucher,'is_cancelled':0},fields=['actual_qty','stock_value_difference'])
        assert len(ls)==1 and flt(ls[0].actual_qty,6)==qty and flt(ls[0].stock_value_difference,2)==qty*125
        lg=frappe.get_all('GL Entry',filters={'voucher_type':'Stock Entry','voucher_no':voucher,'is_cancelled':0},fields=['account','debit','credit','department','cost_center','company'])
        assert lg and all(g.company==company for g in lg)
        assert flt(sum(g.debit for g in lg),2)==125 and flt(sum(g.credit for g in lg),2)==125
        assert flt(sum(g.debit-g.credit for g in lg if g.account==account and g.department==dep and g.cost_center==center),2)==debit
    totals=frappe.db.get_value('Withdrawal Slip Item',target_child,['issued_qty','returned_qty','net_used_qty'],as_dict=True)
    assert flt(totals.issued_qty)==1 and flt(totals.returned_qty)==0 and flt(totals.net_used_qty)==1
    balance=frappe.db.get_value('Bin',{'item_code':item.name,'warehouse':warehouse},['actual_qty','valuation_rate','stock_value'],as_dict=True)
    assert flt(balance.actual_qty,6)==19 and flt(balance.valuation_rate,6)==125 and flt(balance.stock_value,2)==2375
    print('CCPC_REAL_DESK_BROWSER_INTEGRATION_PASS: native Desk return and reversal dialogs, exact stock and GL',flush=True)
    assert automatic_cancel_ok, 'Automatic cancellation leaves stale Bin value; native recovery is not acceptance'
    # Release rehearsal on the exact installed candidate, not yet an upgrade
    # from the older DEVELOPMENT application. Preserve posted financial rows
    # and immutable evidence across native schema/fixture/hook migration.
    protected_tables=('Stock Entry','Stock Entry Detail','Stock Ledger Entry','GL Entry','Bin',
        'CCPC Material Return','CCPC Material Return Reversal','CCPC Mapping Decision Use',
        'CCPC Expense Mapping Revision','CCPC Center Mapping Revision')
    def migration_business_snapshot():
        state={}
        for dt in protected_tables:
            state[dt]=frappe.get_all(dt,fields=['*'],order_by='name')
        state['Withdrawal Slip']=frappe.get_all('Withdrawal Slip',fields=['name','company','requesting_company','status','issued_by','issued_on'],order_by='name')
        state['Withdrawal Slip Item']=frappe.get_all('Withdrawal Slip Item',fields=['name','parent','item_code','requested_qty','issued_qty','returned_qty','net_used_qty'],order_by='name')
        return state
    migration_before=migration_business_snapshot()
    assert len(migration_before['CCPC Material Return'])==9
    assert len(migration_before['CCPC Material Return Reversal'])==5
    frappe.db.rollback()
    migration_code=chr(10).join([
        "import os,sys,frappe",
        "from frappe.migrate import SiteMigration",
        "assert os.environ.get('GITHUB_ACTIONS')=='true'",
        "assert os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'",
        "assert os.environ.get('GITHUB_REPOSITORY')=='ccpcerp/ccpc-frappe-deployment'",
        "assert os.environ.get('GITHUB_REF')=='refs/heads/review/production-background-processing-2026-12-11'",
        "assert sys.argv[1]=='ci_ccpc_cross_run_a'",
        "frappe.init('ci-cross.localhost',sites_path='.')",
        "frappe.connect()",
        "try:",
        "    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]",
        "    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler",
        "    assert set(frappe.get_installed_apps())=={'frappe','erpnext','ccpcerp'}",
        "    assert frappe.db.count('CCPC Material Return')==9",
        "    assert frappe.db.count('CCPC Material Return Reversal')==5",
        "    frappe.set_user('Administrator')",
        "    # Do not skip failing patches or fixture synchronization. Search indexing",
        "    # alone is excluded: it enqueues an unrelated asynchronous task.",
        "    SiteMigration(skip_failing=False,skip_search_index=True,skip_fixtures=False).run(None)",
        "    print('CCPC_NATIVE_POPULATED_MIGRATION_COMPLETED',flush=True)",
        "finally:",
        "    frappe.destroy()"
    ])
    # Release the parent connection before native migration acquires locks.
    frappe.destroy()
    migration_result=subprocess.run([sys.executable,'-B','-c',migration_code,sys.argv[1]],capture_output=True,text=True,timeout=480)
    if migration_result.returncode:
        import re
        classes=re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',migration_result.stderr)
        print('CCPC_MIGRATION_FAILURE_CLASS:'+str(classes[-1:] ),flush=True)
    assert migration_result.returncode==0 and 'CCPC_NATIVE_POPULATED_MIGRATION_COMPLETED' in migration_result.stdout.splitlines(),'Native populated migration failed'
    frappe.init('ci-cross.localhost',sites_path='.')
    frappe.connect()
    frappe.set_user('Administrator')
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    migration_after=migration_business_snapshot()
    for dt in migration_before:
        assert migration_before[dt]==migration_after[dt],'Migration changed protected records: '+dt
    for dt,fields in [('CCPC Material Return',('request_id','receipt')),('CCPC Material Return Reversal',('request_id','material_return','compensation'))]:
        assert not frappe.get_meta(dt).permissions
        indexes=frappe.db.sql('SHOW INDEX FROM '+chr(96)+'tab'+dt+chr(96),as_dict=True)
        for field in fields:
            assert any(r.Column_name==field and int(r.Non_unique)==0 and int(r.Seq_in_index)==1 for r in indexes),field
    hooks=frappe.get_doc_hooks().get('Stock Entry',{})
    assert 'ccpcerp.ccpc_erp.linked_return_posting.protect_return_voucher' in hooks.get('before_cancel',[])
    assert 'ccpcerp.ccpc_erp.linked_return_posting.protect_return_voucher' in hooks.get('before_update_after_submit',[])
    assert frappe.db.get_singles_dict('Print Settings').get('name')=='Print Settings'
    frappe.db.rollback()
    print('CCPC_POPULATED_MIGRATION_PRESERVATION_PASS: 12 protected datasets, 5 unique indexes, native hooks and print identity',flush=True)
finally:
    frappe.destroy()
"""
                    # Keep the growing integration program out of execve argv:
                    # Linux limits each individual argument even when ARG_MAX
                    # has room. Python "-" preserves the site cwd and argv[1].
                    compile(install_probe,"<ccpc-business-probe>","exec")
                    print("Executing business probe via stdin; UTF-8 bytes: "+str(len(install_probe.encode("utf-8"))),flush=True)
                    result=subprocess.run([str(bench/"env/bin/python"),"-B","-",db],input=install_probe,cwd=sites,env=child,capture_output=True,text=True,timeout=1500)
                    print('\n'.join(line for line in result.stdout.splitlines() if line.startswith('CCPC_') or line.startswith('Department ')),flush=True)
                    if result.returncode:
                        print("CCPC install exception class: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",result.stderr)[-1:]),flush=True)
                        print("CCPC install diagnostic: "+result.stderr[-4000:],flush=True)
                    need(snapshot(DATABASES[1])==second,"Second database changed during CCPC business probes")
                    print("PASS: second database remained unchanged after business probes, including failure paths",flush=True)
                    need(result.returncode==0 and "CCPC_SITE_INSTALL_PASS" in result.stdout.splitlines(),"CCPC business integration failed; inspect individual markers")
                    need(any(line.startswith("CCPC_WITHDRAWAL_SCHEMA_REPAIR_PASS:") for line in result.stdout.splitlines()),"Withdrawal schema repair probe failed")
                    need("CCPC_POST_INSTALL_DOCUMENT_HOOKS_PASS" in result.stdout.splitlines(),"Post-install hook activation probe failed")
                    need(any(line.startswith("CCPC_LINKED_REISSUE_PASS:") for line in result.stdout.splitlines()),"Linked reissue after cancellation failed")
                    need(any(line.startswith("CCPC_POPULATED_MIGRATION_PRESERVATION_PASS:") for line in result.stdout.splitlines()),"Native populated migration preservation failed")
                    need(any(line.startswith("CCPC_REAL_DESK_BROWSER_INTEGRATION_PASS:") for line in result.stdout.splitlines()),"Real Desk browser integration failed")
                    need(any(line.startswith("CCPC_SESSION_CSRF_INTEGRATION_PASS:") for line in result.stdout.splitlines()),"Session CSRF integration failed")
                    need(any(line.startswith("CCPC_RETURN_HTTP_INTEGRATION_PASS:") for line in result.stdout.splitlines()),"Return HTTP integration failed")
                    need("CCPC_REVERSAL_TRANSACTION_ROLLBACK_PASS" in result.stdout.splitlines(),"Reversal rollback failed")
                    need(any(line.startswith("CCPC_REVERSAL_CONCURRENCY_AND_RETRY_PASS:") for line in result.stdout.splitlines()),"Reversal concurrency or retry failed")
                    need(any(line.startswith("CCPC_RETURN_REVERSAL_POSTING_PASS:") for line in result.stdout.splitlines()),"Return reversal posting failed")
                    need(any(line.startswith("CCPC_RETURN_REVERSAL_RESTORE_ALLOWANCE_PASS:") for line in result.stdout.splitlines()),"Return reversal allowance failed")
                    need(any(line.startswith("CCPC_RETURN_REVERSAL_COST_MISMATCH_PASS:") for line in result.stdout.splitlines()),"Return reversal cost mismatch protection failed")
                    need(any(line.startswith("CCPC_POSTED_TRACKING_GUARD_PASS:") for line in result.stdout.splitlines()),"Posted tracking edit protection failed")
                    need(any(line.startswith("CCPC_RETURN_HISTORY_INTEGRITY_PASS:") for line in result.stdout.splitlines()),"Return history integrity checks failed")
                    need(any(line.startswith("CCPC_CUMULATIVE_RETURN_CONCURRENCY_PASS:") for line in result.stdout.splitlines()),"Cumulative return concurrency failed")
                    need(any(line.startswith("CCPC_CUMULATIVE_RETURN_PASS:") for line in result.stdout.splitlines()),"Cumulative return integration failed")
                    need(any(line.startswith("CCPC_CONCURRENT_RETURN_PASS:") for line in result.stdout.splitlines()),"Concurrent return integration failed")
                    need("CCPC_RETURN_TRANSACTION_ROLLBACK_PASS" in result.stdout.splitlines(),"Return transaction rollback failed")
                    need(any(line.startswith("CCPC_RETURN_TRANSACTION_RETRY_PASS:") for line in result.stdout.splitlines()),"Return transaction retry failed")
                    need(any(line.startswith("CCPC_FIRST_LINKED_RETURN_PASS:") for line in result.stdout.splitlines()),"First linked return posting failed")
                    need(any(line.startswith("CCPC_FIRST_RETURN_GUARDS_PASS:") for line in result.stdout.splitlines()),"First return guards failed")
                    need(any(line.startswith("CCPC_RETURN_RECORD_SCHEMA_PASS:") for line in result.stdout.splitlines()),"Persistent return record schema failed")
                    need(any(line.startswith("CCPC_LINKED_RETURN_PREPARATION_PASS:") for line in result.stdout.splitlines()),"Historical Finance and return authority verification failed")
                    need(any(line.startswith("CCPC_LINKED_RETURN_SOURCE_PASS:") for line in result.stdout.splitlines()),"Original return source verification failed")
                    need(any(line.startswith("CCPC_LINKED_RETURN_POLICY_PASS:") for line in result.stdout.splitlines()),"Linked return policy failed")
                    need(any(line.startswith("CCPC_CANCEL_ISSUE_CONTENTION_PASS:") for line in result.stdout.splitlines()),"Cancellation/issuance contention probe failed")
                    need(any(line.startswith("CCPC_CANCEL_SHAPE_SCOPE_GUARDS_PASS:") for line in result.stdout.splitlines()),"Cancellation scope guard failed")
                    need("CCPC_LINKED_CANCEL_ROLLBACK_PASS" in result.stdout.splitlines(),"Linked cancellation rollback probe failed")
                    need(any(line.startswith("CCPC_LINKED_CANCEL_POST_REPOST_PASS:") for line in result.stdout.splitlines()),"Linked cancellation integration failed")
                    need(any(line.startswith("CCPC_INTERCOMPANY_SCOPE_REJECTION_PASS:") for line in result.stdout.splitlines()),"Intercompany release boundary probe failed")
                    need("CCPC_UNSUPPORTED_LINKED_RECEIPT_REJECTED_PASS" in result.stdout.splitlines(),"Unsupported linked receipt scope probe failed")
                    need(any(line.startswith("CCPC_NATIVE_RETURN_ACCOUNTING_CONTROL_PASS:") for line in result.stdout.splitlines()),"Native return accounting control failed")
                    need("CCPC_POSTING_FAILURE_ROLLBACK_PASS" in result.stdout.splitlines(),"Posting failure rollback probe failed")
                    need(any(line.startswith("CCPC_POSTING_FAILURE_RETRY_PASS:") for line in result.stdout.splitlines()),"Posting failure recovery probe failed")
                    need(any(line.startswith("CCPC_CONCURRENT_ISSUE_PASS:") for line in result.stdout.splitlines()),"Concurrent issue probe failed")
                    need("CCPC_LINKED_ISSUE_RETRY_REJECTED_PASS" in result.stdout.splitlines(),"Linked issue retry guard failed")
                    need("CCPC_SIGNED_FINANCE_MAPPINGS_PASS" in result.stdout.splitlines(),"Signed Finance mappings probe failed")
                    need("CCPC_UNSIGNED_MAPPING_ISSUE_REJECTED_PASS" in result.stdout.splitlines(),"Unsigned mapping issue rejection probe failed")
                    need("CCPC_NAMED_ISSUER_GUARDS_PASS" in result.stdout.splitlines(),"Named issuer guard probe failed")
                    need(any(line.startswith("CCPC_NATIVE_CANCEL_PASS:") for line in result.stdout.splitlines()),"Native cancellation probe failed")
                    need(any(line.startswith("CCPC_NATIVE_ISSUE_PASS:") for line in result.stdout.splitlines()),"Native issue probe failed")
                    need(any(line.startswith("CCPC_PHP_WEIGHTED_RECEIPTS_PASS:") for line in result.stdout.splitlines()),"Weighted receipt valuation probe failed")
                    need("CCPC_WITHDRAWAL_REQUEST_PASS" in result.stdout.splitlines(),"Withdrawal request probe failed")
                    need("CCPC_EQUIPMENT_MASTER_PASS" in result.stdout.splitlines(),"Equipment master probe failed")
                    need("CCPC_DEPARTMENT_REPAIR_PASS" in result.stdout.splitlines(),"Department repair probe failed")
                    print(result.stdout[-1500:],flush=True)
                    need(snapshot(DATABASES[1])==second,"Second database changed during CCPC installation")
                    print("PASS: native CCPC site installation, business probes and independent database isolation",flush=True)

                    # Separate third restored synthetic site. Do not reuse the
                    # current-version business database or untouched control.
                    upgrade_db="ci_ccpc_cross_run_upgrade"
                    need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+upgrade_db+"'")=="0","Existing upgrade target")
                    sql("CREATE DATABASE "+upgrade_db+" CHARACTER SET utf8mb4 COLLATE "+collation)
                    created.append(upgrade_db)
                    for name in FILES:
                        with (package/name).open("rb") as stream:
                            restored=subprocess.run(cli+["--database="+upgrade_db],stdin=stream,env=env,timeout=120,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                            need(restored.returncode==0,"Upgrade restore failed: "+name)
                    for name,definition in sequences.items():
                        reported,separator,ddl=definition.partition("\t")
                        need(separator and reported==name and ddl.startswith("CREATE SEQUENCE "+quote(name)+" ") and not any(c in ddl for c in ";\n\r"),"Invalid upgrade sequence")
                        sql(ddl,upgrade_db)
                    need(snapshot(upgrade_db)==second,"Upgrade seed differs from independent control")
                    upgrade_user="ci_upgrade_"+secrets.token_hex(8)
                    upgrade_password=secrets.token_hex(32)
                    upgrade_identity="'"+upgrade_user+"'@'%'"
                    sql("CREATE USER "+upgrade_identity+" IDENTIFIED BY '"+upgrade_password+"'")
                    try:
                        sql("GRANT ALL PRIVILEGES ON "+quote(upgrade_db)+".* TO "+upgrade_identity)
                        upgrade_site=sites/"ci-upgrade.localhost"
                        upgrade_site.mkdir(mode=0o700)
                        for rel in ("public/files","private/files","private/backups","locks","logs"):
                            (upgrade_site/rel).mkdir(parents=True,exist_ok=True)
                        upgrade_config=upgrade_site/"site_config.json"
                        upgrade_config.write_text(json.dumps(dict(db_name=upgrade_db,db_user=upgrade_user,db_password=upgrade_password,db_type="mariadb",db_host="127.0.0.1",db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1)))
                        upgrade_config.chmod(0o600)
                        old="e7882b2f80e55b8b94bc6edfb13ed0381a335a90"
                        new="bf7cad04de0d21703fa2d92108604a2a12b02672"
                        app_dir=bench/"apps/ccpcerp"
                        git=["git","-C",str(app_dir)]
                        need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"Unexpected initial candidate")
                        need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Disposable app checkout is not clean")
                        subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",old],check=True,timeout=90)
                        need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==old,"Old application pin mismatch")
                        state_path=Path(os.environ["RUNNER_TEMP"])/"ccpc-synthetic-upgrade-state.json"
                        need(not state_path.exists(),"Existing upgrade state file")
                        upgrade_child=dict(child)
                        upgrade_child.pop("CI_DB_ROOT_PASSWORD",None)
                        command=[str(bench/"env/bin/python"),"-B",os.environ["CCPC_UPGRADE_PROBE"]]
                        def upgrade_stage(mode,markers):
                            stage=subprocess.run(command+[mode,str(state_path)],cwd=sites,env=upgrade_child,capture_output=True,text=True,timeout=600)
                            print("\n".join(line for line in stage.stdout.splitlines() if line.startswith("CCPC_") or line.startswith("Department ")),flush=True)
                            if stage.returncode:
                                # Only exception categories and source locations;
                                # no arbitrary stderr or credentials.
                                print("Upgrade failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",stage.stderr)[-3:]),flush=True)
                                print("Upgrade failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',stage.stderr)[-8:]),flush=True)
                            need(stage.returncode==0 and all(any(line.startswith(m) for line in stage.stdout.splitlines()) for m in markers),"Existing-site upgrade stage failed: "+mode)
                        try:
                            subprocess.run(git+["switch","--detach",old],check=True,timeout=30)
                            upgrade_stage("seed",("CCPC_OLD_VERSION_ISSUE_PASS:",))
                        finally:
                            # This is the disposable hosted checkout only.
                            subprocess.run(git+["switch","--detach",new],check=True,timeout=30)
                        need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"New application pin mismatch")
                        upgrade_stage("upgrade",("CCPC_EXISTING_SITE_UPGRADE_PRESERVATION_PASS:","CCPC_HISTORICAL_ISSUE_RETURN_REVERSAL_PASS:"))
                        need(snapshot(DATABASES[1])==second,"Upgrade changed independent control database")
                        print("PASS: separate existing-site upgrade and historical return; independent control unchanged",flush=True)
                        # Evaluate the new intercompany authority module on the
                        # isolated upgrade database; never enable billing or
                        # cross-company issuance in the accepted release.
                        authority="cf03e734be2b307249a0a15bd85a088f3d7b9777"
                        need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Disposable app checkout is not clean")
                        subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",authority],check=True,timeout=90)
                        need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==authority,"Billing authority pin mismatch")
                        def populated_fingerprint(database):
                            need(database in (upgrade_db,"ci_ccpc_recovery_failed","ci_ccpc_recovery_verified","ci_ccpc_release_rollback","ci_ccpc_release_browser"),"Unexpected fingerprint database")
                            inventory=[tuple(line.split("\t")) for line in sql(
                                "SELECT TABLE_NAME,TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+database+"' ORDER BY BINARY TABLE_NAME").splitlines()]
                            need(len(inventory)>=737 and all(kind in ("BASE TABLE","SEQUENCE") for _,kind in inventory),"Unexpected recovery table inventory")
                            # No external schema objects are silently omitted from this rehearsal.
                            for table,field in (("ROUTINES","ROUTINE_SCHEMA"),("EVENTS","EVENT_SCHEMA"),("TRIGGERS","TRIGGER_SCHEMA")):
                                need(sql("SELECT COUNT(*) FROM information_schema."+table+" WHERE "+field+"='"+database+"'")=="0","Unexpected recovery "+table)
                            columns={}
                            for line in sql("SELECT TABLE_NAME,COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+database+"' ORDER BY BINARY TABLE_NAME,ORDINAL_POSITION").splitlines():
                                table,column=line.split("\t")
                                columns.setdefault(table,[]).append(column)
                            def batches(statements):
                                group=[]
                                size=0
                                for stmt in statements:
                                    n=len(stmt.encode("utf-8"))+1
                                    need(n<48000,"Oversized recovery SQL statement")
                                    if group and size+n>48000:
                                        yield sql(";".join(group)+";",database)
                                        group=[]
                                        size=0
                                    group.append(stmt)
                                    size+=n
                                if group:
                                    yield sql(";".join(group)+";",database)
                            ddl=["SHOW CREATE "+("SEQUENCE " if kind=="SEQUENCE" else "TABLE ")+quote(table) for table,kind in inventory]
                            schemas=[hashlib.sha256(chunk.encode()).hexdigest() for chunk in batches(ddl)]
                            queries=[]
                            for table,kind in inventory:
                                fields=columns[table]
                                # Binary-safe, NULL-aware representations of each stored
                                # value; cast numbers to strings before HEX to preserve decimals.
                                projection="JSON_ARRAY("+",".join("HEX(CAST("+quote(field)+" AS BINARY))" for field in fields)+")"
                                queries.extend(["SELECT '"+table+"','C',COUNT(*) FROM "+quote(table),
                                    "SELECT '"+table+"','R',SHA2("+projection+",256) FROM "+quote(table)+" ORDER BY 3"])
                            counts={}
                            hashes={}
                            for output in batches(queries):
                                for line in output.splitlines():
                                    table,kind,value=line.split("\t")
                                    if kind=="C":
                                        need(table not in counts,"Duplicate table count")
                                        counts[table]=int(value)
                                        hashes[table]=hashlib.sha256()
                                    else:
                                        need(kind=="R" and re.fullmatch("[0-9a-f]{64}",value) is not None,"Invalid recovery row hash")
                                        hashes[table].update((value+"\n").encode())
                            need(set(counts)=={table for table,_ in inventory},"Incomplete recovery fingerprint")
                            return dict(inventory=inventory,schemas=schemas,
                                rows={table:(counts[table],hashes[table].hexdigest()) for table in counts})

                        def site_file_inventory(root):
                            entries={}
                            for rel in ("site_config.json","public/files","private/files"):
                                start=root/rel
                                need(start.exists() and not start.is_symlink(),"Missing or linked site backup path")
                                for path in [start,*sorted(start.rglob("*"))] if start.is_dir() else [start]:
                                    need(not path.is_symlink() and (path.is_dir() or path.is_file()),"Unsupported site backup entry")
                                    key=path.relative_to(root).as_posix()
                                    need(key not in entries,"Duplicate site backup entry")
                                    if path.is_dir():
                                        entries[key]=("dir",0,"")
                                    else:
                                        need(path.stat().st_size<=64*1024*1024,"Oversized site backup file")
                                        entries[key]=("file",path.stat().st_size,hashlib.sha256(path.read_bytes()).hexdigest())
                            return entries
                        release_review=os.environ.get("CCPC_RELEASE_MIGRATION_REVIEW")=="1"
                        rollback_review=os.environ.get("CCPC_RELEASE_ROLLBACK_REVIEW")=="1"
                        need(not rollback_review or release_review,"Rollback requires actual release migration")
                        bench_review=os.environ.get("CCPC_SHARED_BENCH_RECOVERY_REVIEW")=="1"
                        need(not bench_review or rollback_review,"Shared Bench recovery requires old-version rollback")
                        def private_write(path,payload):
                            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                            with os.fdopen(fd,"wb") as stream:
                                stream.write(payload)
                        def shared_inventory(directory):
                            result={}
                            for rel in ("common_site_config.json","apps.txt"):
                                path=directory/rel
                                need(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<=1024*1024,
                                     "Missing or unsupported shared Bench file")
                                result[rel]=hashlib.sha256(path.read_bytes()).hexdigest()
                            return result
                        def shared_capture(root):
                            baseline=shared_inventory(sites)
                            config=json.loads((sites/"common_site_config.json").read_bytes())
                            need(not any(config.get(k) for k in ("db_name","db_user","db_password","encryption_key","extra_config","db_socket")),
                                 "Unexpected shared Bench identity or config hook")
                            need(config.get("redis_cache")=="redis://127.0.0.1:13000" and
                                 config.get("redis_queue")==config.get("redis_socketio")=="redis://127.0.0.1:11000",
                                 "Unexpected hosted shared Redis endpoints")
                            need(set((sites/"apps.txt").read_text().split())=={"frappe","erpnext","ccpcerp"},
                                 "Unexpected shared app list")
                            backup=root/"shared-bench"
                            backup.mkdir(mode=0o700)
                            for rel in baseline:
                                private_write(backup/rel,(sites/rel).read_bytes())
                            need(shared_inventory(backup)==shared_inventory(sites)==baseline,"Shared backup digest mismatch")
                            print("CCPC_RELEASE_SHARED_BENCH_BACKUP_PASS: original common config and installed app inventory",flush=True)
                            return baseline
                        def shared_restore(root,baseline):
                            backup=root/"shared-bench"
                            need(shared_inventory(backup)==baseline==shared_inventory(sites),"Shared backup or source changed")
                            # Corrupt a disposable separate copy only, never the source.
                            failed=root/"failed-shared-bench"
                            failed.mkdir(mode=0o700)
                            for rel in baseline:
                                private_write(failed/rel,(backup/rel).read_bytes())
                            (failed/"common_site_config.json").write_text("{}")
                            (failed/"apps.txt").write_text("frappe\n")
                            need(shared_inventory(failed)!=baseline,"Simulated shared configuration corruption not detected")
                            isolated=root/"restored-bench"/"sites"
                            isolated.mkdir(parents=True,mode=0o700)
                            (isolated.parent/"logs").mkdir(mode=0o700)
                            for rel in baseline:
                                private_write(isolated/rel,(backup/rel).read_bytes())
                            need(shared_inventory(isolated)==baseline,"Shared Bench restore not exact")
                            common=isolated/"common_site_config.json"
                            original=json.loads(common.read_bytes())
                            rebound=dict(original,redis_cache="redis://127.0.0.1:13001",
                                         redis_queue="redis://127.0.0.1:11001",redis_socketio="redis://127.0.0.1:11001")
                            fd=os.open(common,os.O_WRONLY|os.O_TRUNC|os.O_NOFOLLOW)
                            with os.fdopen(fd,"w") as stream:
                                json.dump(rebound,stream)
                            need({k:v for k,v in rebound.items() if k not in ("redis_cache","redis_queue","redis_socketio")}==
                                 {k:v for k,v in original.items() if k not in ("redis_cache","redis_queue","redis_socketio")},
                                 "Unexpected shared config rebind")
                            print("CCPC_RELEASE_SHARED_BENCH_RESTORE_PASS: exact common files before isolated Redis rebind",flush=True)
                            return isolated,shared_inventory(isolated)
                        old_asset_review=os.environ.get("CCPC_OLD_ASSET_RECOVERY_REVIEW")=="1"
                        need(not old_asset_review or bench_review,"Old asset review requires shared Bench recovery")
                        def old_browser_review(root,restored_sites,baseline,rebound):
                            browser_db="ci_ccpc_release_browser"
                            browser_site=restored_sites/"ci-release-browser.localhost"
                            need(not browser_site.exists() and sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+browser_db+"'")=="0",
                                 "Browser recovery target exists")
                            need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"Old asset source mismatch")
                            # Force native compilation of the exact old source; do not
                            # use remotely downloaded/cached asset archives. This is
                            # the disposable runner Bench, not an actual live Bench.
                            import shutil
                            compiler=shutil.which("bench")
                            need(compiler is not None,"Bench executable missing")
                            assets=sites/"assets"
                            manifest=assets/"assets.json"
                            need(manifest.is_file() and not manifest.is_symlink(),"Initial asset manifest missing")
                            saved=root/"old-initial-assets.json"
                            manifest.rename(saved)
                            build=subprocess.run([compiler,"build","--production","--force"],cwd=bench,
                                env=upgrade_child,capture_output=True,text=True,timeout=720)
                            if build.returncode:
                                print("Old asset build exit code: "+str(build.returncode),flush=True)
                            need(build.returncode==0 and manifest.is_file() and manifest.stat().st_size>0,"Old asset rebuild failed")
                            need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new and
                                 not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Old asset build changed app source")
                            target=restored_sites/"assets"
                            need(not target.exists(),"Restored asset path exists")
                            target.mkdir(mode=0o700)
                            for name in ("frappe","erpnext","ccpcerp"):
                                public=assets/name
                                need(public.is_dir() and public.resolve()==(bench/"apps"/name/name/"public").resolve(),
                                     "Unexpected native app asset link")
                                # Native static directories are from the same pinned
                                # old source; use a separate manifest and explicit links.
                                (target/name).symlink_to(public.resolve(),target_is_directory=True)
                            for rel in ("assets.json","assets-rtl.json"):
                                source=assets/rel
                                if source.is_file():
                                    need(not source.is_symlink(),"Unexpected asset manifest symlink")
                                    private_write(target/rel,source.read_bytes())
                            built=json.loads((target/"assets.json").read_bytes())
                            for key in ("desk.bundle.js","desk.bundle.css"):
                                value=built[key]
                                need(isinstance(value,str) and value.startswith("/assets/") and
                                     ".." not in Path(value).parts and (restored_sites/value.lstrip("/")).is_file(),"Rebuilt Desk bundle missing")
                            print("CCPC_RELEASE_OLD_ASSET_BUILD_PASS: forced native old-source production build and restored asset manifest",flush=True)
                            sql("CREATE DATABASE "+quote(browser_db)+" CHARACTER SET utf8mb4 COLLATE "+collation)
                            created.append(browser_db)
                            with (root/"release.sql").open("rb") as stream:
                                result=subprocess.run(cli+["--database="+browser_db],stdin=stream,env=env,timeout=180,
                                    stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                            need(result.returncode==0 and populated_fingerprint(browser_db)==baseline,"Browser clone pre-upgrade restore differs")
                            browser_site.mkdir(mode=0o700)
                            config=browser_site/"site_config.json"
                            identity=None
                            try:
                                # Copy exact pre-upgrade site files to a new browser
                                # clone; only its auth/setup/session state may change.
                                for rel in ("public/files","private/files"):
                                    shutil.copytree(restored_sites/"ci-release-rollback.localhost"/rel,browser_site/rel)
                                for rel in ("private/backups","locks","logs"):
                                    (browser_site/rel).mkdir(parents=True,exist_ok=True)
                                user="ci_browser_"+secrets.token_hex(8)
                                password=secrets.token_hex(32)
                                candidate_identity="'"+user+"'@'%'"
                                sql("CREATE USER "+candidate_identity+" IDENTIFIED BY '"+password+"'")
                                identity=candidate_identity
                                sql("GRANT ALL PRIVILEGES ON "+quote(browser_db)+".* TO "+identity)
                                private_write(config,json.dumps(dict(rebound,db_name=browser_db,db_user=user,db_password=password)).encode())
                                browser_before=site_file_inventory(browser_site)
                                probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_release_rollback_browser.py")
                                stage=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),str(release_state)],
                                    cwd=restored_sites,env=upgrade_child,capture_output=True,text=True,timeout=420)
                                lines=stage.stdout.splitlines()
                                print("\n".join(line for line in lines if line.startswith("CCPC_RELEASE_OLD_ASSET_")),flush=True)
                                if stage.returncode:
                                    print("Old browser error classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",stage.stderr)[-4:]),flush=True)
                                    print("Old browser error frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',stage.stderr)[-10:]),flush=True)
                                need(stage.returncode==0 and all(any(line.startswith(m) for line in lines) for m in
                                     ("CCPC_RELEASE_OLD_ASSET_HTTP_PASS:","CCPC_RELEASE_OLD_ASSET_BROWSER_PASS:","CCPC_RELEASE_OLD_ASSET_PROTECTED_PASS:")),
                                     "Old release browser smoke failed")
                                need(site_file_inventory(browser_site)==browser_before,"Browser smoke changed protected site files or config")
                                print("CCPC_RELEASE_OLD_ASSET_CLONE_PASS: browser session isolated from exact rollback database",flush=True)
                            finally:
                                try:
                                    if identity:
                                        sql("DROP USER "+identity)
                                finally:
                                    if config.is_file() and not config.is_symlink():
                                        config.unlink()

                        rollback_temp=None
                        rollback_db="ci_ccpc_release_rollback"
                        def rollback_capture(root):
                            need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"Wrong rollback source pin")
                            baseline=populated_fingerprint(upgrade_db)
                            file_baseline=site_file_inventory(upgrade_site)
                            need(sum(n for _,n,_ in file_baseline.values())<=128*1024*1024,"Oversized rollback file inventory")
                            dump=root/"release.sql"
                            archive=root/"release-site.tar"
                            fd=os.open(dump,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                            with os.fdopen(fd,"wb") as stream:
                                result=subprocess.run(["mariadb-dump","--no-defaults","--protocol=tcp","--host=127.0.0.1",
                                    "--port=3306","--user=root","--single-transaction","--quick","--hex-blob","--skip-lock-tables",
                                    "--routines","--events","--triggers","--skip-comments","--skip-dump-date","--no-create-db",upgrade_db],
                                    env=env,stdout=stream,stderr=subprocess.PIPE,timeout=180)
                            need(result.returncode==0 and 0<dump.stat().st_size<=256*1024*1024,"Pre-upgrade SQL backup failed")
                            fd=os.open(archive,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                            with os.fdopen(fd,"wb") as stream,tarfile.open(fileobj=stream,mode="w") as tar:
                                for rel in file_baseline:
                                    tar.add(upgrade_site/rel,arcname=rel,recursive=False)
                            need(populated_fingerprint(upgrade_db)==baseline and site_file_inventory(upgrade_site)==file_baseline,
                                 "Pre-upgrade backup changed source")
                            print("CCPC_RELEASE_ROLLBACK_BACKUP_PASS: exact accepted-release database and site file backup",flush=True)
                            return baseline,file_baseline,hashlib.sha256(dump.read_bytes()).hexdigest(),hashlib.sha256(archive.read_bytes()).hexdigest()

                        def rollback_restore(root,receipt):
                            baseline,file_baseline,dump_digest,archive_digest=receipt
                            dump,archive=root/"release.sql",root/"release-site.tar"
                            candidate=populated_fingerprint(upgrade_db)
                            candidate_files=site_file_inventory(upgrade_site)
                            need(candidate!=baseline,"No migrated candidate difference")
                            need(hashlib.sha256(dump.read_bytes()).hexdigest()==dump_digest and
                                 hashlib.sha256(archive.read_bytes()).hexdigest()==archive_digest,"Pre-upgrade backup digest mismatch")
                            need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+rollback_db+"'")=="0","Rollback DB exists")
                            restored_sites,restored_shared=(shared_restore(root,shared_baseline) if bench_review else (sites,None))
                            rollback_site=restored_sites/"ci-release-rollback.localhost"
                            need(not rollback_site.exists(),"Rollback site exists")
                            sql("CREATE DATABASE "+quote(rollback_db)+" CHARACTER SET utf8mb4 COLLATE "+collation)
                            created.append(rollback_db)
                            with dump.open("rb") as stream:
                                result=subprocess.run(cli+["--database="+rollback_db],stdin=stream,env=env,timeout=180,
                                    stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                            need(result.returncode==0 and populated_fingerprint(rollback_db)==baseline,"Pre-upgrade database restore differs")
                            rollback_site.mkdir(mode=0o700)
                            config=rollback_site/"site_config.json"
                            identity=None
                            try:
                                with tarfile.open(archive,"r") as tar:
                                    members=tar.getmembers()
                                    need(len(members)==len(file_baseline) and {m.name for m in members}==set(file_baseline),"Rollback archive inventory differs")
                                    for m in members:
                                        kind,size,_=file_baseline[m.name]
                                        need((m.isdir() if kind=="dir" else m.isfile() and m.size==size),"Invalid rollback archive member")
                                    tar.extractall(rollback_site,filter="data")
                                need(site_file_inventory(rollback_site)==file_baseline,"Restored pre-upgrade files differ")
                                user="ci_rollback_"+secrets.token_hex(8)
                                password=secrets.token_hex(32)
                                identity_candidate="'"+user+"'@'%'"
                                sql("CREATE USER "+identity_candidate+" IDENTIFIED BY '"+password+"'")
                                identity=identity_candidate
                                sql("GRANT ALL PRIVILEGES ON "+quote(rollback_db)+".* TO "+identity)
                                local_cli=["mariadb","--no-defaults","--protocol=tcp","--host=127.0.0.1","--port=3306","--user="+user,"--batch","--skip-column-names"]
                                local_env=dict(upgrade_child,MYSQL_PWD=password)
                                need(subprocess.check_output(local_cli+["--database="+rollback_db,"-e","SELECT DATABASE()"],env=local_env,
                                    timeout=30,text=True).strip()==rollback_db,"Rollback credential cannot access database")
                                for forbidden in (upgrade_db,*DATABASES):
                                    denied=subprocess.run(local_cli+["--database="+forbidden,"-e","SELECT COUNT(*) FROM `tabUser`"],
                                        env=local_env,timeout=30,capture_output=True)
                                    need(denied.returncode!=0,"Rollback credential accessed another database")
                                rebound=json.loads(config.read_bytes())
                                rebound.update(db_name=rollback_db,db_user=user,db_password=password)
                                fd=os.open(config,os.O_WRONLY|os.O_TRUNC|os.O_NOFOLLOW,0o600)
                                os.fchmod(fd,0o600)
                                with os.fdopen(fd,"w") as stream:
                                    json.dump(rebound,stream)
                                for rel in ("private/backups","locks","logs"):
                                    (rollback_site/rel).mkdir(parents=True,exist_ok=True)
                                print("CCPC_RELEASE_ROLLBACK_RESTORE_PASS: exact pre-upgrade schema, rows and files with independent credentials",flush=True)
                                need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Disposable app checkout not clean")
                                try:
                                    subprocess.run(git+["switch","--detach",new],check=True,timeout=30)
                                    release_stage("rollback",("CCPC_RELEASE_ROLLBACK_NATIVE_PASS:",)+
                                        (("CCPC_RELEASE_SHARED_BENCH_NATIVE_PASS:",) if bench_review else ()),cwd=restored_sites)
                                    if old_asset_review:
                                        need(populated_fingerprint(rollback_db)==baseline,"Exact rollback DB changed before browser")
                                        old_browser_review(root,restored_sites,baseline,rebound)
                                finally:
                                    subprocess.run(git+["switch","--detach",authority],check=True,timeout=30)
                                need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==authority,"Candidate source not restored")
                                need(populated_fingerprint(rollback_db)==baseline,"Old-code smoke changed restored database")
                                restored=site_file_inventory(rollback_site)
                                need({k:v for k,v in restored.items() if k!="site_config.json"}==
                                     {k:v for k,v in file_baseline.items() if k!="site_config.json"} and
                                     json.loads(config.read_bytes())==rebound,"Old-code smoke changed restored files or config")
                                need(populated_fingerprint(upgrade_db)==candidate and site_file_inventory(upgrade_site)==candidate_files and
                                     snapshot(DATABASES[1])==second,"Rollback changed candidate or independent control")
                                if bench_review:
                                    need(shared_inventory(sites)==shared_baseline and shared_inventory(restored_sites)==restored_shared,
                                         "Native recovery changed original or restored shared Bench config")
                                    print("CCPC_RELEASE_SHARED_BENCH_ISOLATION_PASS: source unchanged, restored common files and native Redis isolated",flush=True)
                                print("CCPC_RELEASE_ROLLBACK_ISOLATION_PASS: old version verified; candidate database and source retained; control unchanged",flush=True)
                            finally:
                                try:
                                    if identity:
                                        sql("DROP USER "+identity)
                                finally:
                                    if config.is_file() and not config.is_symlink():
                                        config.unlink()

                        release_state=Path(os.environ["RUNNER_TEMP"])/"ccpc-release-migration-state.json"
                        def release_stage(mode,markers,cwd=sites):
                            probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_release_candidate_migration.py")
                            stage=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),mode,str(release_state)],
                                cwd=cwd,env=upgrade_child,capture_output=True,text=True,timeout=600)
                            print("\n".join(line for line in stage.stdout.splitlines() if line.startswith("CCPC_RELEASE_")),flush=True)
                            if stage.returncode:
                                print("Release migration failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",stage.stderr)[-3:]),flush=True)
                                print("Release migration failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',stage.stderr)[-10:]),flush=True)
                            need(stage.returncode==0 and all(any(line.startswith(m) for line in stage.stdout.splitlines()) for m in markers),
                                 "Release migration stage failed: "+mode)
                        try:
                            if release_review:
                                need(not release_state.exists(),"Existing release migration receipt")
                                need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"Accepted release pin mismatch")
                                release_stage("capture",("CCPC_RELEASE_BASELINE_PASS:",))
                                if rollback_review:
                                    rollback_temp=tempfile.TemporaryDirectory(prefix="ccpc-release-rollback-",dir=os.environ["RUNNER_TEMP"])
                                    rollback_receipt=rollback_capture(Path(rollback_temp.name))
                                    if bench_review:
                                        shared_baseline=shared_capture(Path(rollback_temp.name))
                            subprocess.run(git+["switch","--detach",authority],check=True,timeout=30)
                            if release_review:
                                try:
                                    release_stage("migrate",("CCPC_RELEASE_MIGRATION_PRESERVATION_PASS:","CCPC_RELEASE_MIGRATION_SCHEMA_PASS:"))
                                    need(snapshot(DATABASES[1])==second,"Release migration changed independent control")
                                    print("CCPC_RELEASE_MIGRATION_ISOLATION_PASS: independent control unchanged",flush=True)
                                    if rollback_review:
                                        rollback_restore(Path(rollback_temp.name),rollback_receipt)
                                finally:
                                    release_state.unlink(missing_ok=True)
                            desk_dir=app_dir/"ccpcerp/ccpc_erp/page/ccpc_intercompany_billing"
                            subprocess.run(["node","--check",str(desk_dir/"ccpc_intercompany_billing.js")],check=True,timeout=30)
                            desk_test=subprocess.run(["node",str(desk_dir/"test_ccpc_intercompany_billing.js")],check=True,capture_output=True,text=True,timeout=30)
                            need("CCPC_BILLING_DESK_ACTION_MATRIX_PASS:" in desk_test.stdout and "CCPC_BILLING_DESK_FROZEN_COLUMNS_PASS:" in desk_test.stdout,"Desk action or source column matrix missing")
                            print(desk_test.stdout.strip(),flush=True)
                            upgrade_stage("fractional-return-regression",("CCPC_FRACTIONAL_RETURN_POST_PASS:","CCPC_FRACTIONAL_RETURN_REVERSAL_PASS:"))
                            upgrade_stage("billing-authority",("CCPC_PHYSICAL_RETURN_HISTORY_CARRY_FORWARD_PASS:","CCPC_INTERCOMPANY_AUTHORITY_PASS:",))
                            upgrade_stage("cross-company-issue",("CCPC_CROSS_COMPANY_ISSUE_PASS:",))
                            upgrade_stage("billing-source",("CCPC_BILLING_SOURCE_EVIDENCE_PASS:",))
                            if os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="full-browser":
                                probe=Path(os.environ["CCPC_BILLING_BROWSER_PROBE"]).with_name("test_intercompany_full_browser.py")
                                subprocess.run([str(bench/"env/bin/python"),"-m","py_compile",str(probe)],check=True,timeout=30)
                                browser=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),str(state_path)],
                                    cwd=sites,env=upgrade_child,capture_output=True,text=True,timeout=600)
                                print("\n".join(line for line in browser.stdout.splitlines() if line.startswith("CCPC_BILLING_FULL_BROWSER_")),flush=True)
                                if browser.returncode:
                                    print("Full browser failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",browser.stderr)[-3:]),flush=True)
                                    print("Full browser failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',browser.stderr)[-8:]),flush=True)
                                actions=("prepare_batch","approve_batch","create_invoice_drafts","post_invoices",
                                         "request_correction","approve_correction","create_correction_drafts","post_correction")
                                need(browser.returncode==0 and all("CCPC_BILLING_FULL_BROWSER_ACTION_PASS:"+a in browser.stdout.splitlines() for a in actions)
                                     and "CCPC_BILLING_FULL_BROWSER_CONFIG_RESTORED" in browser.stdout.splitlines()
                                     and any(line.startswith("CCPC_BILLING_FULL_BROWSER_LEDGER_PASS:") for line in browser.stdout.splitlines()),
                                     "Complete native browser lifecycle failed")
                                upgrade_stage("billing-desk",("CCPC_BILLING_DESK_PAGE_PASS:",))
                            elif os.environ.get("CCPC_CORRECTION_FINAL_REVIEW") in ("fractional","configuration-drift"):
                                drift=os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="configuration-drift"
                                upgrade_stage("configuration-drift" if drift else "fractional",("CCPC_FRACTIONAL_ISSUES_PASS:","CCPC_FRACTIONAL_SOURCE_DENIALS_PASS:","CCPC_FRACTIONAL_BATCH_PASS:","CCPC_FRACTIONAL_DIGEST_PASS:","CCPC_MIXED_UOM_CONFIG_DENIALS_PASS:","CCPC_FRACTIONAL_INVOICE_PASS:","CCPC_FRACTIONAL_CORRECTION_PASS:")+(("CCPC_CONFIG_DRIFT_PASS:post_invoices:","CCPC_CONFIG_DRIFT_PASS:post_correction:") if drift else ())+(("CCPC_COMMITTED_PREDRAFT_PASS:create_invoice_drafts:5 committed invalid master changes rejected; exact financial and master restoration","CCPC_COMMITTED_PREDRAFT_PASS:create_correction_drafts:6 committed invalid master changes rejected; exact financial and master restoration") if drift and os.environ.get("CCPC_COMMITTED_PREDRAFT_REVIEW")=="1" else ())+tuple("CCPC_MASTER_RACE_PASS:"+action+":2" for action in ("create_invoice_drafts","post_invoices","create_correction_drafts","post_correction") if drift and os.environ.get("CCPC_MASTER_RACE_REVIEW")=="1"))
                                upgrade_stage("billing-desk",("CCPC_BILLING_DESK_PAGE_PASS:",))
                                browser=subprocess.run([str(bench/"env/bin/python"),"-B",os.environ["CCPC_BILLING_BROWSER_PROBE"],str(state_path),"fractional-posted"],
                                    cwd=sites,env=upgrade_child,capture_output=True,text=True,timeout=420)
                                print("\n".join(line for line in browser.stdout.splitlines() if line.startswith(("CCPC_BILLING_BROWSER_","CCPC_BILLING_FRACTIONAL_BROWSER_"))),flush=True)
                                if browser.returncode:
                                    print("Fractional browser failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",browser.stderr)[-3:]),flush=True)
                                    print("Fractional browser failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',browser.stderr)[-8:]),flush=True)
                                markers=("CCPC_BILLING_FRACTIONAL_BROWSER_TABLE_PASS:1440:","CCPC_BILLING_FRACTIONAL_BROWSER_TABLE_PASS:390:",
                                         "CCPC_BILLING_BROWSER_HTTP_PASS:fractional-posted:","CCPC_BILLING_BROWSER_PASS:fractional-posted:",
                                         "CCPC_BILLING_BROWSER_CONFIG_RESTORED:fractional-posted")
                                need(browser.returncode==0 and all(any(line.startswith(m) for line in browser.stdout.splitlines()) for m in markers),
                                     "Fractional browser evidence rehearsal failed")
                                if os.environ.get("CCPC_ORDINARY_ACCOUNTING_REVIEW")=="1":
                                    upgrade_stage("ordinary-accounting",("CCPC_ORDINARY_DIRECT_PASS:Sales Invoice:Payment Entry","CCPC_ORDINARY_RECONCILIATION_PASS:Sales Invoice:Payment Entry","CCPC_ORDINARY_DIRECT_PASS:Sales Invoice:Journal Entry","CCPC_ORDINARY_RECONCILIATION_PASS:Sales Invoice:Journal Entry","CCPC_ORDINARY_DIRECT_PASS:Purchase Invoice:Payment Entry","CCPC_ORDINARY_RECONCILIATION_PASS:Purchase Invoice:Payment Entry","CCPC_ORDINARY_DIRECT_PASS:Purchase Invoice:Journal Entry","CCPC_ORDINARY_RECONCILIATION_PASS:Purchase Invoice:Journal Entry","CCPC_ORDINARY_REPOST_PASS:sales:","CCPC_ORDINARY_REPOST_PASS:purchase:","CCPC_ORDINARY_ACCOUNTING_ISOLATION_PASS:"))
                                if os.environ.get("CCPC_POPULATED_MIGRATION_REVIEW")=="1":
                                    need(os.environ.get("CCPC_ORDINARY_ACCOUNTING_REVIEW")=="1","Populated migration requires ordinary accounting fixture")
                                    upgrade_stage("populated-migration",("CCPC_POPULATED_MIGRATION_BASELINE_PASS:","CCPC_POPULATED_MIGRATION_PASS:1:","CCPC_POPULATED_MIGRATION_PASS:2:","CCPC_POPULATED_MIGRATION_REPEAT_PASS:"))
                                if os.environ.get("CCPC_POPULATED_RECOVERY_REVIEW")=="1":
                                    need(os.environ.get("CCPC_POPULATED_MIGRATION_REVIEW")=="1","Recovery requires populated migration fixture")
                                    failed_db="ci_ccpc_recovery_failed"
                                    recovered_db="ci_ccpc_recovery_verified"
                                    need(upgrade_db=="ci_ccpc_cross_run_upgrade","Unexpected recovery source")
                                    files_review=os.environ.get("CCPC_POPULATED_FILES_REVIEW")=="1"
                                    probe=Path(os.environ["CCPC_UPGRADE_PROBE"]).with_name("test_populated_recovery.py")
                                    if files_review:
                                        seeded=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe),"seed-files"],cwd=sites,
                                            env=upgrade_child,capture_output=True,text=True,timeout=120)
                                        if seeded.returncode:
                                            print("Attachment seed failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",seeded.stderr)[-3:]),flush=True)
                                            print("Attachment seed failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',seeded.stderr)[-10:]),flush=True)
                                        need(seeded.returncode==0 and "CCPC_POPULATED_FILES_SEED_PASS:" in seeded.stdout,
                                             "Native recovery attachment seed failed")
                                        print("CCPC_POPULATED_FILES_SEED_PASS: two native synthetic attachments committed",flush=True)
                                    backup=Path(os.environ["RUNNER_TEMP"])/"ccpc-populated-recovery.sql"
                                    original_config=upgrade_config.read_bytes()
                                    before_recovery=populated_fingerprint(upgrade_db)
                                    fd=os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                                    recovery_site=None
                                    recovery_identity=None
                                    files_temp=None
                                    try:
                                        if files_review:
                                            source_files=site_file_inventory(upgrade_site)
                                            need(sum(n for _,n,_ in source_files.values())<=128*1024*1024,"Oversized site backup")
                                            files_temp=tempfile.TemporaryDirectory(prefix="ccpc-site-recovery-",dir=os.environ["RUNNER_TEMP"])
                                            archive=Path(files_temp.name)/"site.tar"
                                            fd_archive=os.open(archive,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                                            with os.fdopen(fd_archive,"wb") as stream, tarfile.open(fileobj=stream,mode="w") as tar:
                                                for rel in source_files:
                                                    tar.add(upgrade_site/rel,arcname=rel,recursive=False)
                                            archive_digest=hashlib.sha256(archive.read_bytes()).hexdigest()
                                            need(site_file_inventory(upgrade_site)==source_files,"File backup changed source")
                                            def restore_site_files(target):
                                                need(target.is_dir() and not target.is_symlink() and not any(target.iterdir()),"Site recovery target not empty")
                                                need(hashlib.sha256(archive.read_bytes()).hexdigest()==archive_digest,"Site archive digest mismatch")
                                                with tarfile.open(archive,"r") as tar:
                                                    members=tar.getmembers()
                                                    need(len(members)==len(source_files) and {m.name for m in members}==set(source_files),"Site archive inventory differs")
                                                    for member in members:
                                                        kind,size,_=source_files[member.name]
                                                        need((member.isdir() if kind=="dir" else member.isfile() and member.size==size),"Invalid site archive member")
                                                    tar.extractall(target,filter="data")
                                                need(site_file_inventory(target)==source_files,"Restored site files differ")
                                            failed_files=Path(files_temp.name)/"failed-site"
                                            failed_files.mkdir(mode=0o700)
                                            restore_site_files(failed_files)
                                            (failed_files/"private/files/ccpc-recovery-private.bin").unlink()
                                            (failed_files/"site_config.json").write_bytes(b"{}")
                                            need(site_file_inventory(failed_files)!=source_files,"Site failure injection not detected")
                                            print("CCPC_POPULATED_FILES_BACKUP_PASS: complete public/private file trees and site configuration archived and verified",flush=True)
                                        with os.fdopen(fd,"wb") as stream:
                                            dumped=subprocess.run(["mariadb-dump","--no-defaults","--protocol=tcp","--host=127.0.0.1",
                                                "--port=3306","--user=root","--single-transaction","--quick","--hex-blob",
                                                "--skip-lock-tables","--routines","--events","--triggers","--skip-comments","--skip-dump-date",
                                                "--no-create-db",upgrade_db],env=env,stdout=stream,stderr=subprocess.PIPE,timeout=180)
                                        need(dumped.returncode==0 and 0<backup.stat().st_size<=256*1024*1024,"Populated backup failed")
                                        digest=hashlib.sha256(backup.read_bytes()).hexdigest()
                                        need(populated_fingerprint(upgrade_db)==before_recovery,"Backup changed source database")
                                        print("CCPC_POPULATED_BACKUP_PASS: "+str(len(before_recovery["inventory"]))+" schema objects, "+
                                              str(sum(n for n,_ in before_recovery["rows"].values()))+" rows, private SQL backup and SHA256 verified",flush=True)
                                        def restore_recovery(target):
                                            need(target in (failed_db,recovered_db),"Invalid recovery target")
                                            need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+target+"'")=="0","Recovery target already exists")
                                            need(hashlib.sha256(backup.read_bytes()).hexdigest()==digest,"Recovery backup digest mismatch")
                                            sql("CREATE DATABASE "+quote(target)+" CHARACTER SET utf8mb4 COLLATE "+collation)
                                            created.append(target)
                                            with backup.open("rb") as stream:
                                                result=subprocess.run(cli+["--database="+target],stdin=stream,env=env,timeout=180,
                                                    stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                                            need(result.returncode==0,"Populated database restore failed")
                                            need(populated_fingerprint(target)==before_recovery,"Restored schema, sequence or row fingerprint differs")
                                        restore_recovery(failed_db)
                                        print("CCPC_POPULATED_FIRST_RESTORE_PASS: complete database schema and stored rows exactly match",flush=True)
                                        # Simulate a committed partial failure ONLY on a disposable clone.
                                        # Do not mutate or overwrite the original populated source.
                                        sql("UPDATE `tabCCPC Billing Correction Request` SET status='Drafted' WHERE name='ci-multi-source-correction-001'",failed_db)
                                        need(sql("SELECT status FROM `tabCCPC Billing Correction Request` WHERE name='ci-multi-source-correction-001'",failed_db)=="Drafted","Recovery failure injection missing")
                                        need(populated_fingerprint(failed_db)!=before_recovery,"Injected clone failure not detected")
                                        restore_recovery(recovered_db)
                                        need(sql("SELECT status FROM `tabCCPC Billing Correction Request` WHERE name='ci-multi-source-correction-001'",recovered_db)=="Posted","Recovered correction evidence missing")
                                        need(sql("SELECT status FROM `tabCCPC Billing Correction Request` WHERE name='ci-multi-source-correction-001'",failed_db)=="Drafted","Failed clone overwritten")
                                        print("CCPC_POPULATED_ROLLBACK_RESTORE_PASS: independent clean recovery after committed clone failure",flush=True)
                                        recovery_user="ci_recover_"+secrets.token_hex(8)
                                        recovery_password=secrets.token_hex(32)
                                        identity_candidate="'"+recovery_user+"'@'%'"
                                        sql("CREATE USER "+identity_candidate+" IDENTIFIED BY '"+recovery_password+"'")
                                        recovery_identity=identity_candidate
                                        sql("GRANT ALL PRIVILEGES ON "+quote(recovered_db)+".* TO "+recovery_identity)
                                        recovery_cli=["mariadb","--no-defaults","--protocol=tcp","--host=127.0.0.1","--port=3306",
                                                      "--user="+recovery_user,"--batch","--skip-column-names"]
                                        recovery_env=dict(upgrade_child,MYSQL_PWD=recovery_password)
                                        need(subprocess.check_output(recovery_cli+["--database="+recovered_db,"-e","SELECT DATABASE()"],
                                            env=recovery_env,timeout=30,text=True).strip()==recovered_db,"Recovery credential cannot access its database")
                                        for forbidden in (upgrade_db,failed_db,*DATABASES):
                                            denied=subprocess.run(recovery_cli+["--database="+forbidden,"-e","SELECT COUNT(*) FROM `tabUser`"],
                                                env=recovery_env,timeout=30,capture_output=True)
                                            need(denied.returncode!=0,"Recovery credential can access another database")
                                        site_candidate=sites/"ci-recovery.localhost"
                                        need(not site_candidate.exists(),"Existing recovery site")
                                        site_candidate.mkdir(mode=0o700)
                                        recovery_site=site_candidate
                                        if files_review:
                                            restore_site_files(recovery_site)
                                            need((recovery_site/"site_config.json").read_bytes()==original_config,"Restored site config differs")
                                            need(not (failed_files/"private/files/ccpc-recovery-private.bin").exists() and
                                                 (failed_files/"site_config.json").read_bytes()==b"{}","Failed file clone overwritten")
                                            print("CCPC_POPULATED_FILES_RESTORE_PASS: independent exact file and config restore after clone corruption",flush=True)
                                        for rel in ("public/files","private/files","private/backups","locks","logs"):
                                            (recovery_site/rel).mkdir(parents=True,exist_ok=True)
                                        recovery_config=json.loads(original_config)
                                        recovery_config.update(db_name=recovered_db,db_user=recovery_user,db_password=recovery_password)
                                        config_file=recovery_site/"site_config.json"
                                        fd_config=os.open(config_file,os.O_WRONLY|os.O_NOFOLLOW|(os.O_TRUNC if files_review else os.O_CREAT|os.O_EXCL),0o600)
                                        os.fchmod(fd_config,0o600)
                                        with os.fdopen(fd_config,"w") as stream:
                                            json.dump(recovery_config,stream)
                                        native=subprocess.run([str(bench/"env/bin/python"),"-B",str(probe)],cwd=sites,
                                            env=upgrade_child,capture_output=True,text=True,timeout=120)
                                        print("\n".join(line for line in native.stdout.splitlines() if line.startswith("CCPC_POPULATED_RECOVERY_")),flush=True)
                                        if native.returncode:
                                            print("Recovery failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",native.stderr)[-3:]),flush=True)
                                            print("Recovery failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',native.stderr)[-8:]),flush=True)
                                        need(native.returncode==0 and any(line.startswith("CCPC_POPULATED_RECOVERY_NATIVE_PASS:") for line in native.stdout.splitlines()),"Recovered native application verification failed")
                                        if files_review:
                                            need(any(line.startswith("CCPC_POPULATED_RECOVERY_FILES_NATIVE_PASS:") for line in native.stdout.splitlines()),"Native restored attachment verification missing")
                                            restored_files=site_file_inventory(recovery_site)
                                            need({k:v for k,v in restored_files.items() if k!="site_config.json"}==
                                                 {k:v for k,v in source_files.items() if k!="site_config.json"},"Restored attachments changed")
                                            need(json.loads(config_file.read_bytes())==recovery_config,"Recovered config binding changed")
                                            need(site_file_inventory(upgrade_site)==source_files,"Recovery changed source files")
                                            print("CCPC_POPULATED_FILES_ISOLATION_PASS: restored files exact, source unchanged, config rebound only to independent credentials",flush=True)
                                        need(populated_fingerprint(recovered_db)==before_recovery,"Read-only recovery probe changed restored database")
                                        need(populated_fingerprint(upgrade_db)==before_recovery and upgrade_config.read_bytes()==original_config,
                                             "Recovery changed populated source or site configuration")
                                        need(snapshot(DATABASES[1])==second,"Recovery changed independent control database")
                                        print("CCPC_POPULATED_RECOVERY_ISOLATION_PASS: recovered application read-only, original and control unchanged, separate credential",flush=True)
                                    finally:
                                        try:
                                            if recovery_identity:
                                                sql("DROP USER "+recovery_identity)
                                        finally:
                                            if recovery_site is not None and (recovery_site/"site_config.json").is_file():
                                                (recovery_site/"site_config.json").unlink()
                                            backup.unlink()
                                            if files_temp is not None:
                                                files_temp.cleanup()
                            elif os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="mixed-uom":
                                upgrade_stage("mixed-uom",("CCPC_MIXED_UOM_ISSUES_PASS:","CCPC_MIXED_UOM_BATCH_PASS:","CCPC_MIXED_UOM_CONFIG_DENIALS_PASS:","CCPC_MIXED_UOM_INVOICE_PASS:","CCPC_MIXED_UOM_CORRECTION_PASS:"))
                            elif os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="mixed-source":
                                upgrade_stage("mixed-source",("CCPC_MIXED_SOURCE_ISSUES_PASS:","CCPC_MIXED_SOURCE_BATCH_PASS:","CCPC_MIXED_SOURCE_INVOICE_PASS:","CCPC_MIXED_SOURCE_CORRECTION_PASS:"))
                            elif os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="multi-source":
                                upgrade_stage("multi-source",("CCPC_MULTI_SOURCE_ISSUES_PASS:","CCPC_MULTI_SOURCE_BATCH_PASS:","CCPC_MULTI_SOURCE_INVOICE_PASS:","CCPC_MULTI_SOURCE_CORRECTION_PASS:"))
                            else:
                                historical=os.environ.get("CCPC_CORRECTION_FINAL_REVIEW")=="historical-approval"
                                prefix=""
                                if historical:
                                    prior_approval_app="86462555b5e723b2ba0603c4888c429c14f1e4e4"
                                    subprocess.run(git+["fetch","--no-tags","--depth=1","https://github.com/ccpcerp/ccpcerp.git",prior_approval_app],check=True,timeout=90)
                                    need(subprocess.check_output(git+["rev-parse","FETCH_HEAD"],text=True).strip()==prior_approval_app,"Prior approval application pin mismatch")
                                    need(not subprocess.check_output(git+["status","--porcelain"],text=True).strip(),"Disposable app checkout not clean")
                                    subprocess.run(git+["switch","--detach",prior_approval_app],check=True,timeout=30)
                                    prefix="legacy-"
                                try:
                                    upgrade_stage(prefix+"billing-batch",("CCPC_BILLING_API_ACTION_PASS:prepare_batch","CCPC_MONTHLY_BILLING_DRAFT_PASS:","CCPC_MONTHLY_BILLING_CONCURRENCY_PASS:","CCPC_BATCH_RACE_LOCK_OBSERVED","CCPC_BATCH_RACE_LOSER_AND_RETRY_REJECTED"))
                                    upgrade_stage(prefix+"late-issue-fixture",("CCPC_LATE_ISSUE_FIXTURE_PASS:",))
                                    upgrade_stage(prefix+"billing-approval",("CCPC_BILLING_API_ACTION_PASS:approve_batch","CCPC_MONTHLY_FINANCE_APPROVAL_PASS:",))
                                    if historical:
                                        upgrade_stage("historical-approval-capture",("CCPC_HISTORICAL_APPROVAL_CAPTURE_PASS:",))
                                finally:
                                    if historical:
                                        subprocess.run(git+["switch","--detach",authority],check=True,timeout=30)
                                if historical:
                                    need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==authority,"Current approval application pin mismatch")
                                    upgrade_stage("historical-approval-verify",("CCPC_HISTORICAL_APPROVAL_REVALIDATION_PASS:",))
                                upgrade_stage("late-issue-guard",("CCPC_APPROVED_MONTH_LATE_ISSUE_PASS:",))
                                upgrade_stage("invoice-drafts",("CCPC_BILLING_API_ACTION_PASS:create_invoice_drafts","CCPC_PAIRED_INVOICE_DRAFTS_PASS:",))
                                upgrade_stage("invoice-posting",("CCPC_BILLING_API_ACTION_PASS:post_invoices","CCPC_PAIRED_INVOICE_POSTING_PASS:","CCPC_PAIRED_PAYMENT_LEDGER_EXACT_PASS:","CCPC_PAIRED_POSTING_CONCURRENCY_PASS:","CCPC_POST_RACE_LOCK_OBSERVED","CCPC_POST_RACE_LOSER_AND_RETRY_REJECTED"))
                                upgrade_stage("correction-preflight",("CCPC_BILLING_CORRECTION_PREFLIGHT_PASS:","CCPC_NATIVE_PAYMENT_PREFLIGHT_PASS:"))
                                upgrade_stage("correction-request",("CCPC_BILLING_API_ACTION_PASS:request_correction","CCPC_BILLING_API_ACTION_PASS:approve_correction","CCPC_BILLING_CORRECTION_APPROVAL_PASS:","CCPC_CORRECTION_REQUEST_CAUGHT_FAILURE_ROLLBACK_PASS","CCPC_CORRECTION_REQUEST_RACE_LOCK_OBSERVED","CCPC_CORRECTION_REQUEST_CONCURRENCY_PASS","CCPC_CORRECTION_REQUEST_DISTINCT_USER_PASS","CCPC_CORRECTION_APPROVAL_RACE_LOCK_OBSERVED","CCPC_CORRECTION_APPROVAL_CONCURRENCY_PASS","CCPC_CORRECTION_APPROVAL_DISTINCT_USER_PASS"))
                                upgrade_stage("correction-drafts",("CCPC_BILLING_API_ACTION_PASS:create_correction_drafts","CCPC_PAIRED_CORRECTION_DRAFTS_PASS:",))
                                final_review=os.environ.get("CCPC_CORRECTION_FINAL_REVIEW","correction-first")
                                need(final_review in ("correction-first","payment-first","browser-submit","historical-approval"),"Unknown correction final review")
                                def browser_billing(phase,markers):
                                    browser=subprocess.run([str(bench/"env/bin/python"),"-B",os.environ["CCPC_BILLING_BROWSER_PROBE"],str(state_path),phase],
                                        cwd=sites,env=upgrade_child,capture_output=True,text=True,timeout=420)
                                    print("\n".join(line for line in browser.stdout.splitlines() if line.startswith("CCPC_BILLING_BROWSER_")),flush=True)
                                    if browser.returncode:
                                        print("CCPC_BILLING_BROWSER_EXIT_CODE:"+phase+":"+str(browser.returncode),flush=True)
                                        print("Browser failure classes: "+str(re.findall(r"(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):",browser.stderr)[-3:]),flush=True)
                                        print("Browser failure frames: "+str(re.findall(r'File "[^"]*/([A-Za-z0-9_.-]+)", line (\d+), in ([A-Za-z0-9_<>]+)',browser.stderr)[-8:]),flush=True)
                                    need(browser.returncode==0 and "CCPC_BILLING_BROWSER_CONFIG_RESTORED:"+phase in browser.stdout.splitlines()
                                         and all(any(line.startswith(m) for line in browser.stdout.splitlines()) for m in markers),
                                         "Intercompany browser rehearsal failed: "+phase)
                                if final_review=="payment-first":
                                    upgrade_stage("payment-first",("CCPC_PAYMENT_FIRST_RACE_LOCK_OBSERVED","CCPC_PAYMENT_FIRST_LOSER_AND_RETRY_REJECTED","CCPC_PAYMENT_FIRST_CONCURRENCY_PASS:","CCPC_CANCELLED_NATIVE_PAYMENT_HISTORY_PASS:"))
                                elif final_review=="browser-submit":
                                    upgrade_stage("billing-desk",("CCPC_BILLING_DESK_PAGE_PASS:",))
                                    browser_billing("submit",("CCPC_BILLING_BROWSER_DRAFT_CONFIRM_PASS:","CCPC_BILLING_BROWSER_HTTP_PASS:submit:","CCPC_BILLING_BROWSER_SUBMIT_PASS:","CCPC_BILLING_BROWSER_LEDGER_PASS:","CCPC_BILLING_BROWSER_PASS:submit:"))
                                    browser_billing("posted",("CCPC_BILLING_BROWSER_HTTP_PASS:posted:","CCPC_BILLING_BROWSER_PASS:posted:"))
                                else:
                                    upgrade_stage("billing-desk",("CCPC_BILLING_DESK_PAGE_PASS:",))
                                    browser_billing("drafted",("CCPC_BILLING_BROWSER_DRAFT_CONFIRM_PASS:","CCPC_BILLING_BROWSER_HTTP_PASS:drafted:","CCPC_BILLING_BROWSER_PASS:drafted:"))
                                    upgrade_stage("correction-posting",("CCPC_BILLING_API_ACTION_PASS:post_correction","CCPC_BILLING_API_CONTEXT_PASS:","CCPC_BILLING_FROZEN_LINES_PASS:","CCPC_BILLING_PAIR_DISCOVERY_PASS:","CCPC_PAIRED_CORRECTION_POSTING_PASS:","CCPC_CORRECTION_POSTING_RACE_LOCK_OBSERVED","CCPC_CORRECTION_POSTING_CONCURRENCY_PASS","CCPC_CORRECTION_POSTING_DISTINCT_USER_PASS","CCPC_POPULATED_CORRECTION_SCHEMA_SYNC_PASS:","CCPC_NATIVE_PAYMENT_AFTER_DRAFT_PASS:","CCPC_NATIVE_PAYMENT_SALES_RACE_LOCK_OBSERVED","CCPC_NATIVE_PAYMENT_PURCHASE_RACE_LOCK_OBSERVED","CCPC_NATIVE_PAYMENT_SALES_CONCURRENCY_PASS","CCPC_NATIVE_PAYMENT_PURCHASE_CONCURRENCY_PASS","CCPC_JOURNAL_NATIVE_PARTY_TYPES_PASS","CCPC_NATIVE_JOURNAL_AFTER_DRAFT_PASS:","CCPC_NATIVE_RECONCILIATION_GUARD_PASS:","CCPC_NATIVE_REPOST_ORIGINALS_PASS:","CCPC_NATIVE_REPOST_NOTES_PASS:","CCPC_LEGACY_PAYMENT_REPOST_ORIGINALS_PASS:","CCPC_LEGACY_PAYMENT_REPOST_NOTES_PASS:","CCPC_NATIVE_JOURNAL_SALES_RACE_LOCK_OBSERVED","CCPC_NATIVE_JOURNAL_PURCHASE_RACE_LOCK_OBSERVED","CCPC_NATIVE_JOURNAL_SALES_CONCURRENCY_PASS","CCPC_NATIVE_JOURNAL_PURCHASE_CONCURRENCY_PASS"))
                                    browser_billing("posted",("CCPC_BILLING_BROWSER_HTTP_PASS:posted:","CCPC_BILLING_BROWSER_PASS:posted:"))
                                upgrade_stage("billing-desk",("CCPC_BILLING_DESK_PAGE_PASS:",))
                                if historical:
                                    upgrade_stage("historical-approval-final",("CCPC_HISTORICAL_APPROVAL_FINAL_PASS:",))
                        finally:
                            try:
                                subprocess.run(git+["switch","--detach",new],check=True,timeout=30)
                            finally:
                                if rollback_temp is not None:
                                    rollback_temp.cleanup()
                                if release_review:
                                    release_state.unlink(missing_ok=True)
                        need(subprocess.check_output(git+["rev-parse","HEAD"],text=True).strip()==new,"Accepted candidate not restored")
                        need(snapshot(DATABASES[1])==second,"Authority probe changed independent control database")
                        print("PASS: isolated intercompany authority, issue, source evidence, draft, Finance approval, late issue guard, paired invoice drafts, actual posting, correction preflight, independent correction approval, paired correction drafts and selected final correction review; accepted release and independent control preserved",flush=True)
                    finally:
                        sql("DROP USER "+upgrade_identity)


            finally:
                sql("DROP USER "+identity)

    finally:
        for db in reversed(created):
            sql("DROP DATABASE "+db)
        need(all(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+db+"'") == "0" for db in created), "Cleanup failed")


if __name__ == "__main__":
    run(Path(sys.argv[1]))
