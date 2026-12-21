"""Hosted fresh-install schema/reference restore rehearsal, never a live backup.

No general data dump, credential/session/Redis data exported or cached.
Only a separate newly created DB on the exact hosted service is modified.
This is NOT yet a usable full ERPNext site baseline.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time

SOURCE = 'ci_ccpc_background'
TARGET = 'ci_ccpc_baseline_review'
SITE = 'ci-ccpc-background.localhost'
REFERENCE = ('tabCountry', 'tabCurrency', 'tabUOM', 'tabUOM Conversion Factor')
# Pinned Frappe core DocType JSON definitions reviewed. These are
# application metadata and role definitions, NOT user-role assignments.
METADATA = ('tabDocType', 'tabDocField', 'tabDocPerm', 'tabDocType Action',
            'tabDocType Link', 'tabDocType State', 'tabModule Def',
            'tabLanguage', 'tabRole')
EMPTY = ('__Auth', 'tabSessions', 'tabUser', 'tabEmail Queue', 'tabFile',
         'tabData Import', 'tabScheduled Job Log', 'tabHas Role',
         'tabSingles', 'tabDefaultValue', 'tabDeleted Document', 'tabSession Default',
         'tabPatch Log')
MAX_BYTES = 64 * 1024 * 1024


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def run():
    started = time.monotonic()
    need(os.environ.get('GITHUB_ACTIONS') == 'true'
         and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
         and os.environ.get('GITHUB_REPOSITORY') == 'ccpcerp/ccpc-frappe-deployment'
         and os.environ.get('GITHUB_REF') ==
         'refs/heads/review/production-background-processing-2026-12-11',
         'Hosted review scope only')
    cid = os.environ['CCPC_CI_DB_ID']
    need(re.fullmatch('[0-9a-f]{64}', cid), 'Invalid DB service identity')
    obj, = json.loads(subprocess.check_output(
        ['docker', '--host', 'unix:///var/run/docker.sock', 'inspect', '--type', 'container', cid],
        timeout=10))
    need(obj['Id'] == cid and obj['State']['Running'] and not obj['State']['Paused']
         and obj['NetworkSettings']['Ports']['3306/tcp'] ==
         [{'HostIp': '127.0.0.1', 'HostPort': '3306'}], 'Wrong hosted DB endpoint')
    bench = Path(os.environ['BENCH_DIR']).resolve()
    site = bench / 'sites' / SITE
    cfg = json.loads((site / 'site_config.json').read_text())
    need(cfg['db_name'] == SOURCE and cfg['db_host'] == '127.0.0.1'
         and cfg['db_type'] == 'mariadb' and int(cfg.get('db_port', 3306)) == 3306
         and not site.is_symlink(), 'Wrong synthetic site')
    for app, sha in (('frappe', '988e54f3c4c291e2077a83809663f123731abe76'),
                     ('erpnext', '4048fb70e14d1843956fcdabb7c3cca75a1cbcdd')):
        need(subprocess.check_output(['git', '-C', str(bench/'apps'/app),
                                      'rev-parse', 'HEAD'], text=True, timeout=10).strip() == sha,
             'Wrong source revision')
    root = Path(os.environ['RUNNER_TEMP']).resolve() / 'ccpc-baseline-review'
    root.mkdir(mode=0o700)
    env = dict(os.environ, MYSQL_PWD=os.environ['CI_DB_ROOT_PASSWORD'])
    conn = ['--no-defaults', '--protocol=tcp', '--host=127.0.0.1',
            '--port=3306', '--user=root']
    # The Ubuntu runner's mariadb-dump rejects --connect-timeout;
    # mariadb accepts it. Keep the subprocess deadlines on both clients.
    cli = ['mariadb', *conn, '--connect-timeout=5', '--batch',
           '--skip-column-names', '--raw']
    dump = ['mariadb-dump', *conn, '--skip-lock-tables', '--skip-add-locks',
            '--skip-comments', '--skip-dump-date', '--skip-triggers',
            '--skip-add-drop-table', '--hex-blob']
    for client in ('mariadb','mariadb-dump'):
        print('Hosted client: '+subprocess.check_output(
            [client,'--no-defaults','--version'],text=True,timeout=5).strip(),flush=True)
    def sql(query, db=None):
        args = cli + (['--database='+db] if db else []) + ['-e', query]
        return subprocess.check_output(args, env=env, timeout=30, text=True).rstrip('\n')
    def rows(query):
        raw = sql(query)
        return [tuple(line.split('\t')) for line in raw.splitlines()] if raw else []
    def quoted(table):
        need(re.fullmatch(r'[A-Za-z0-9_ -]{1,128}', table), 'Unexpected table name')
        return chr(96)+table+chr(96)
    need(sql('SELECT VERSION()').startswith('11.8.'), 'Wrong MariaDB series')
    need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+TARGET+"'") == '0',
         'Baseline target already exists')
    charset, collation = rows("SELECT DEFAULT_CHARACTER_SET_NAME,DEFAULT_COLLATION_NAME "
                              "FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+SOURCE+"'")[0]
    need(charset == 'utf8mb4' and re.fullmatch(r'utf8mb4_[a-z0-9_]+', collation),
         'Unexpected source charset or collation')
    def tables(db):
        return rows("SELECT TABLE_NAME,TABLE_TYPE,COALESCE(ENGINE,''),COALESCE(TABLE_COLLATION,'') "
                    "FROM information_schema.TABLES WHERE TABLE_SCHEMA='"+db+"' ORDER BY BINARY TABLE_NAME")
    def layout(db):
        col = rows("SELECT TABLE_NAME,ORDINAL_POSITION,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,"
                   "COALESCE(CHARACTER_SET_NAME,''),COALESCE(COLLATION_NAME,''),EXTRA "
                   "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+db+
                   "' ORDER BY BINARY TABLE_NAME,ORDINAL_POSITION")
        idx = rows("SELECT TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX,COALESCE(COLUMN_NAME,''),"
                   "NON_UNIQUE,INDEX_TYPE,COALESCE(SUB_PART,''),COALESCE(COLLATION,'') "
                   "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA='"+db+
                   "' ORDER BY BINARY TABLE_NAME,BINARY INDEX_NAME,SEQ_IN_INDEX")
        return tables(db), col, idx
    original = layout(SOURCE)
    objects = tuple(t[0] for t in original[0])
    names = tuple(t[0] for t in original[0] if t[1]=='BASE TABLE')
    sequences = tuple(t[0] for t in original[0] if t[1]=='SEQUENCE')
    unexpected = [(t[0],t[1]) for t in original[0]
                  if t[1] not in ('BASE TABLE','SEQUENCE')]
    missing = sorted(set(REFERENCE+METADATA+EMPTY)-set(names))
    print('Source schema metadata: '+json.dumps(dict(
        tables=len(names),sequences=list(sequences),
        unexpected_objects=unexpected,missing_required_tables=missing)),flush=True)
    need(100 < len(names) <= 2000 and len(objects) <= 2100
         and len(objects)==len(set(objects)), 'Unexpected schema object budget or duplicates')
    need(not unexpected, 'Unreviewed database object type')
    need(not missing, 'Required source base table absent')
    for name in objects:
        quoted(name)
    # Frappe's pinned database/sequence.py creates exactly scrub(doctype +
    # "_id_seq") for non-single, non-virtual autoincrement DocTypes.
    # Sequences are schema objects, not business rows. Never call NEXTVAL
    # or SETVAL on the source. Reject foreign sequence names.
    doctypes = sql("SELECT name FROM "+quoted('tabDocType')+
                   " WHERE autoname='autoincrement' AND issingle=0 AND is_virtual=0",SOURCE)
    expected = {(n+'_id_seq').replace(' ','_').replace('-','_').lower()
                for n in doctypes.splitlines()}
    need(set(sequences)==expected, 'Native autoincrement sequence inventory differs')
    def sequence_definitions(db):
        return {name:sql('SHOW CREATE SEQUENCE '+quoted(name),db) for name in sequences}
    source_sequences=sequence_definitions(SOURCE)
    for kind, column in (('TRIGGERS','TRIGGER_SCHEMA'),('ROUTINES','ROUTINE_SCHEMA'),
                         ('EVENTS','EVENT_SCHEMA')):
        need(sql("SELECT COUNT(*) FROM information_schema."+kind+" WHERE "+column+
                 "='"+SOURCE+"'") == '0', 'Unexpected database executable objects')
    def counts(db):
        result = {}
        for off in range(0,len(names),100):
            query = ' UNION ALL '.join(
                "SELECT '"+n+"',COUNT(*) FROM "+quoted(n) for n in names[off:off+100])
            result.update((n,int(count)) for n,count in
                          (line.split('\t') for line in sql(query,db).splitlines()))
        need(set(result)==set(names), 'Incomplete table counts')
        return result
    before = counts(SOURCE)
    need(before['tabUser']==2 and before['tabSessions']==0 and before['tabData Import']==0
         and before['tabScheduled Job Log']==0 and before['tabEmail Queue']==0,
         'Not a pristine installed synthetic database')
    # ERPNext's pinned setup/setup_wizard/operations/install_fixtures.py
    # add_uom_data() runs during setup, not setup/install.py after_install.
    # This site deliberately has not run the business setup wizard.
    # Country and Currency are required populated reference fixtures; UOM
    # and its conversions may both legitimately be empty at this stage.
    reference_counts={n:before[n] for n in REFERENCE}
    print('Fresh-install reference counts: '+json.dumps(reference_counts,sort_keys=True),flush=True)
    need(before['tabCountry']>0 and before['tabCurrency']>0,
         'Required Frappe geography/currency reference data missing')
    need(before['tabUOM']>0 or before['tabUOM Conversion Factor']==0,
         'Conversion records exist without UOM records')
    pattern = re.compile(r'password|passwd|secret|token|credential|api_key|private_key|session|oauth|encryption',re.I)
    candidates = sorted({(c[0],c[2]) for c in original[1] if pattern.search(c[2])})
    print('Synthetic baseline inventory: '+json.dumps({
        'tables':len(names),'nonempty':{n:v for n,v in before.items() if v},
        'credential_column_candidates':candidates},sort_keys=True),flush=True)
    # No credential-named columns may occur in the selected data tables.
    # This is a narrow fail-closed inventory check, not proof that arbitrary
    # free text, Code, defaults or options are safe to publish. No cache.
    need(not (set(REFERENCE+METADATA)&{t for t,c in candidates}),
         'Credential-related column in allowlisted data table')
    need(set(REFERENCE).isdisjoint(METADATA) and
         set(REFERENCE+METADATA).isdisjoint(EMPTY),'Conflicting export policies')
    def export(path, options, db, selected=()):
        with path.open('xb') as out:
            subprocess.run(dump+options+[db,*selected],stdout=out,env=env,timeout=60,check=True)
        need(0<path.stat().st_size<=MAX_BYTES,'Dump size outside review budget')
        path.chmod(0o600)
    # The expected row counts, including zero-row tables, must survive
    # restoration exactly. No reference rows will be synthesized here.
    schema, reference = root/'schema.sql', root/'reference.sql'
    # Export only exact base tables. Sequence definitions are restored
    # separately from SHOW CREATE SEQUENCE; do not rely on the runner's
    # older dump client's handling of sequence objects/counter state.
    export(schema,['--no-data'],SOURCE,names)
    print('PASS: schema-only base-table export; bytes='+str(schema.stat().st_size),flush=True)
    export(reference,['--no-create-info','--skip-extended-insert','--order-by-primary'],
           SOURCE,REFERENCE)
    print('PASS: exact reference-table export; bytes='+str(reference.stat().st_size),flush=True)
    # No --databases, USE or DROP. Explicit new target only. Private
    # runner-local files, never uploaded, committed or cached.
    sql('CREATE DATABASE '+TARGET+' CHARACTER SET '+charset+' COLLATE '+collation)
    for path in (schema,reference):
        with path.open('rb') as inp:
            subprocess.run(cli+['--database='+TARGET],stdin=inp,env=env,timeout=60,check=True,
                           stdout=subprocess.DEVNULL)
    # The definition (not the current counter) is the only sequence
    # metadata reused. Bind each reviewed name to its exact unqualified
    # CREATE SEQUENCE statement; reject multi-statement or foreign DDL.
    for name,definition in source_sequences.items():
        reported,separator,ddl=definition.partition('\t')
        need(separator and reported==name and
             ddl.startswith('CREATE SEQUENCE '+quoted(name)+' ') and
             ';' not in ddl and '\n' not in ddl and '\r' not in ddl,
             'Unexpected native sequence definition format')
        sql(ddl,TARGET)
    print('PASS: schema/reference import and exact native sequence definitions applied',flush=True)
    restored = layout(TARGET)
    for kind,actual,prior in zip(('objects','columns','indexes'),restored,original):
        if actual!=prior:
            # Emit only object/column/index names, not values or SQL.
            print('Schema difference '+kind+': '+json.dumps(dict(
                missing=[row[:3] for row in sorted(set(prior)-set(actual))[:20]],
                extra=[row[:3] for row in sorted(set(actual)-set(prior))[:20]])),flush=True)
        need(actual==prior,'Restored schema '+kind+' differs')
    need(sequence_definitions(TARGET)==source_sequences,
         'Native sequence definitions differ')
    after = counts(TARGET)
    need(all(after[n]==(before[n] if n in REFERENCE else 0) for n in names),
         'Restored data outside exact reference allowlist or row-count mismatch')
    compare=root/'reference-restored.sql'
    export(compare,['--no-create-info','--skip-extended-insert','--order-by-primary'],
           TARGET,REFERENCE)
    need(reference.read_bytes()==compare.read_bytes(),'Reference data exact dump mismatch')
    need(layout(SOURCE)==original and counts(SOURCE)==before
         and sequence_definitions(SOURCE)==source_sequences,
         'Original synthetic source changed during rehearsal')
    need(all(after[n]==0 for n in EMPTY),'Sensitive/non-reference rows unexpectedly restored')
    print('PASS: actual separate MariaDB schema/reference restore; tables=%d sequences=%d columns=%d indexes=%d reference_rows=%d; exact reference SHA256=%s; source metadata/counts preserved; elapsed=%.2fs' %
          (len(names),len(sequences),len(original[1]),len(original[2]),sum(after[n] for n in REFERENCE),
           hashlib.sha256(reference.read_bytes()).hexdigest(),time.monotonic()-started),flush=True)
    # Preserve the completed reference-only acceptance above, then expand
    # the SAME new target with explicitly reviewed application metadata.
    # Unknown source customizations, dangling child metadata, or missing
    # role/module definitions stop the experiment, not weaken the checks.
    def metadata_checks(db):
        result={}
        for table in ('tabDocType','tabModule Def','tabDocType Action',
                      'tabDocType Link','tabDocType State'):
            result['custom:'+table]=int(sql(
                'SELECT COUNT(*) FROM '+quoted(table)+' WHERE COALESCE(custom,0)<>0',db))
        result['custom:tabRole']=int(sql(
            'SELECT COUNT(*) FROM '+quoted('tabRole')+' WHERE COALESCE(is_custom,0)<>0',db))
        for table in ('tabDocField','tabDocPerm','tabDocType Action','tabDocType Link','tabDocType State'):
            result['orphan:'+table]=int(sql(
                'SELECT COUNT(*) FROM '+quoted(table)+' c LEFT JOIN '+quoted('tabDocType')+
                " p ON p.name=c.parent WHERE p.name IS NULL OR COALESCE(c.parenttype,'')<>'DocType'",db))
        result['missing_module']=int(sql(
            'SELECT COUNT(*) FROM '+quoted('tabDocType')+' d LEFT JOIN '+quoted('tabModule Def')+
            ' m ON d.module=m.name WHERE m.name IS NULL',db))
        result['missing_role']=int(sql(
            'SELECT COUNT(*) FROM '+quoted('tabDocPerm')+' p LEFT JOIN '+quoted('tabRole')+
            ' r ON r.name=p.role WHERE r.name IS NULL',db))
        return result
    source_meta=metadata_checks(SOURCE)
    print('Native standard metadata eligibility: '+json.dumps(source_meta,sort_keys=True),flush=True)
    need(not any(source_meta.values()),'Unexpected custom or dangling native metadata')
    need(all(before[n]>0 for n in METADATA),'Expected standard metadata table empty')
    meta=root/'metadata.sql'
    export(meta,['--no-create-info','--skip-extended-insert','--order-by-primary'],SOURCE,METADATA)
    with meta.open('rb') as inp:
        subprocess.run(cli+['--database='+TARGET],stdin=inp,env=env,timeout=60,check=True,
                       stdout=subprocess.DEVNULL)
    expanded=counts(TARGET)
    allowed=set(REFERENCE+METADATA)
    need(all(expanded[n]==(before[n] if n in allowed else 0) for n in names),
         'Expanded target contains unexpected data or count mismatch')
    need(metadata_checks(TARGET)==source_meta,'Restored metadata links or standard flags differ')
    meta_compare=root/'metadata-restored.sql'
    export(meta_compare,['--no-create-info','--skip-extended-insert','--order-by-primary'],TARGET,METADATA)
    need(meta.read_bytes()==meta_compare.read_bytes(),'Exact restored metadata differs')
    final_ref=root/'reference-final.sql'
    export(final_ref,['--no-create-info','--skip-extended-insert','--order-by-primary'],TARGET,REFERENCE)
    need(reference.read_bytes()==final_ref.read_bytes(),'Reference data changed during metadata restore')
    need(layout(TARGET)==original and sequence_definitions(TARGET)==source_sequences
         and layout(SOURCE)==original and counts(SOURCE)==before
         and sequence_definitions(SOURCE)==source_sequences,
         'Schema or source changed during metadata restore')
    need(all(expanded[n]==0 for n in EMPTY),'Sensitive/mixed-content rows restored')
    print('PASS: expanded exact native metadata and reference restore; allowed_tables=%d; metadata_rows=%d; total_rows=%d; metadata_sha256=%s; elapsed=%.2fs' %
          (len(allowed),sum(expanded[n] for n in METADATA),sum(expanded.values()),
           hashlib.sha256(meta.read_bytes()).hexdigest(),time.monotonic()-started),flush=True)
    # A separate ordinary DB login is required before native app bootstrap.
    # Never copy the source DB user/password, grant global rights, or
    # persist the generated password in a file, argv, log or cache.
    account=TARGET
    need(sql("SELECT COUNT(*) FROM mysql.user WHERE User='"+account+"'")=='0',
         'Synthetic target account already exists')
    need(any(t[0]=='tabCountry' and t[2]=='InnoDB' for t in original[0]),
         'Country probe requires transactional engine')
    password=secrets.token_hex(32)
    wrong=secrets.token_hex(32)
    need(password!=wrong,'Unexpected credential collision')
    identity="'"+account+"'@'%'"
    def root_private(statement):
        # Input may contain a freshly generated secret; never echo SQL,
        # stderr, or a CalledProcessError containing its arguments.
        result=subprocess.run(cli,input=statement,text=True,env=env,
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
        need(result.returncode==0,'Private target-account SQL failed')
    def ordinary(statement, secret=password, db=TARGET):
        args=['mariadb','--no-defaults','--protocol=tcp','--host=127.0.0.1',
              '--port=3306','--user='+account,'--connect-timeout=5',
              '--batch','--skip-column-names','--raw','--database='+db]
        return subprocess.run(args,input=statement,text=True,
                              env=dict(env,MYSQL_PWD=secret),stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,timeout=15)
    def rejected(result,codes,message):
        need(result.returncode!=0 and any(
             re.search(r'ERROR '+str(code)+r' \(',result.stderr) for code in codes),message)
    root_private('CREATE USER '+identity+" IDENTIFIED BY '"+password+"';")
    try:
        root_private('GRANT ALL PRIVILEGES ON '+quoted(TARGET)+'.* TO '+identity+';')
        result=ordinary('SELECT DATABASE(),CURRENT_USER(); SELECT COUNT(*) FROM '+quoted('tabCountry')+';')
        need(result.returncode==0 and result.stdout.splitlines()==[
             TARGET+'\t'+account+'@%',str(before['tabCountry'])],
             'Ordinary target account identity or reference read differs')
        rejected(ordinary('SELECT 1;',secret=wrong),(1045,),
                 'Wrong target password was not rejected')
        rejected(ordinary('SELECT COUNT(*) FROM '+quoted(SOURCE)+'.'+quoted('tabCountry')+';'),
                 (1044,1142),'Target account could read source or denial was unexpected')
        rejected(ordinary('SELECT COUNT(*) FROM mysql.user;'),
                 (1044,1142),'Target account could read privileged server metadata')
        grantee="''"+account+"''@''%''"
        # SQL literal for information_schema's quoted GRANTEE string.
        clause=" WHERE GRANTEE='"+grantee+"'"
        need(sql('SELECT COUNT(*) FROM information_schema.USER_PRIVILEGES'+clause+
                 " AND PRIVILEGE_TYPE<>'USAGE'")=='0',
             'Unexpected global privilege')
        scopes=rows('SELECT DISTINCT TABLE_SCHEMA,IS_GRANTABLE FROM information_schema.SCHEMA_PRIVILEGES'+
                    clause+' ORDER BY TABLE_SCHEMA,IS_GRANTABLE')
        need(scopes==[(TARGET,'NO')],'Unexpected database grant scope or grant option')
        marker='CCPC CI rollback probe '+secrets.token_hex(8)
        table=quoted('tabCountry')
        result=ordinary('START TRANSACTION; UPDATE '+table+
                        " SET country_name='"+marker+"' ORDER BY name LIMIT 1;"+
                        ' SELECT ROW_COUNT(); SELECT COUNT(*) FROM '+table+
                        " WHERE country_name='"+marker+"'; ROLLBACK; SELECT COUNT(*) FROM "+
                        table+" WHERE country_name='"+marker+"';")
        need(result.returncode==0 and result.stdout.splitlines()==['1','1','0'],
             'Target-account rollback verification failed')
        credential_ref=root/'reference-after-credential.sql'
        export(credential_ref,['--no-create-info','--skip-extended-insert','--order-by-primary'],
               TARGET,REFERENCE)
        need(reference.read_bytes()==credential_ref.read_bytes() and counts(TARGET)==expanded
             and counts(SOURCE)==before,'Credential probe changed source or target data')
        print('PASS: fresh independent target MariaDB account; target-only grant/no grant option, wrong password/source/privileged metadata rejected, actual transactional write rolled back',flush=True)
        # Native account initialization in a separate, private sites tree and
        # fresh Redis instances. No source site configuration, Redis keys or
        # credentials are copied. The existing target-only DB user is reused
        # for this bounded rehearsal and revoked by the outer finally.
        docker=['docker','--host','unix:///var/run/docker.sock']
        image=subprocess.check_output(docker+['image','inspect','redis:7-alpine',
            '--format','{{.Id}}'],text=True,timeout=10).strip()
        need(re.fullmatch(r'sha256:[0-9a-f]{64}',image),'Unexpected Redis image identity')
        redis_ids=[]
        try:
            endpoints=[]
            for purpose in ('cache','queue','restore-cache','restore-queue','repeat-cache','repeat-queue'):
                rid=subprocess.check_output(docker+['run','-d','--rm','--network','bridge',
                    '--publish','127.0.0.1::6379','--label','ccpc.ci.baseline='+purpose,
                    image,'redis-server','--save','','--appendonly','no'],
                    text=True,timeout=20).strip()
                need(re.fullmatch('[0-9a-f]{64}',rid),'Unexpected Redis container ID')
                redis_ids.append(rid)
                robj,=json.loads(subprocess.check_output(docker+['inspect',rid],timeout=10))
                port,=robj['NetworkSettings']['Ports']['6379/tcp']
                need(robj['Id']==rid and robj['Image']==image and port['HostIp']=='127.0.0.1'
                     and robj['State']['Running'] and int(port['HostPort']) not in (11000,11001,13000),
                     'Unexpected isolated Redis endpoint')
                endpoints.append('redis://127.0.0.1:'+port['HostPort'])
                for _ in range(20):
                    ping=subprocess.run(docker+['exec',rid,'redis-cli','ping'],
                        capture_output=True,text=True,timeout=5)
                    if ping.returncode==0 and ping.stdout.strip()=='PONG':
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Isolated Redis readiness failed')
                need(subprocess.check_output(docker+['exec',rid,'redis-cli','DBSIZE'],
                    text=True,timeout=5).strip()=='0','Isolated Redis not empty')
            need(len(set(endpoints))==6,'Redis endpoints overlap')
            with tempfile.TemporaryDirectory(prefix='native-site-',dir=root) as temp:
                # Frappe's bench-level logger uses ../logs relative to sites.
                # Keep both directories within the private temporary tree;
                # never use the original bench's sites or log directories.
                private_bench=Path(temp)
                (private_bench/'logs').mkdir(mode=0o700)
                sites=private_bench/'sites'
                sites.mkdir(mode=0o700)
                target_site=sites/'ci-ccpc-baseline.localhost'
                target_site.mkdir(mode=0o700)
                (sites/'apps.txt').write_text('frappe\nerpnext\n')
                for rel in ('public/files','private/files','private/backups','locks','logs'):
                    (target_site/rel).mkdir(parents=True,exist_ok=True)
                def write_config(path,data):
                    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as out:
                        json.dump(data,out)
                write_config(sites/'common_site_config.json',dict(
                    redis_cache=endpoints[0],redis_queue=endpoints[1],
                    redis_socketio=endpoints[1],developer_mode=0))
                write_config(target_site/'site_config.json',dict(
                    db_name=TARGET,db_user=account,db_password=password,db_type='mariadb',
                    db_host='127.0.0.1',db_port=3306,developer_mode=0,
                    pause_scheduler=1,disable_scheduler=1))
                child_env={k:v for k,v in os.environ.items()
                           if k not in ('CI','CI_DB_ROOT_PASSWORD','CI_ADMIN_PASSWORD','MYSQL_PWD')}
                code="import json, secrets, sys, traceback\nfrom unittest.mock import patch\n\ndef need(value, label):\n    if not value:\n        raise RuntimeError(label)\n\ndef run():\n    frappe=None\n    stage='startup'\n    try:\n        print('CCPC_BOOTSTRAP_START',flush=True)\n        source_password=sys.stdin.readline().rstrip('\\n')\n        need(bool(source_password),'Missing synthetic password')\n        stage='import frappe'\n        import frappe\n        stage='import installer'\n        from frappe.utils.install import create_user_type, install_basic_docs\n        stage='import password utilities'\n        from frappe.utils.password import update_password, check_password\n        stage='connect'\n        frappe.init('ci-ccpc-baseline.localhost', sites_path='.')\n        frappe.connect()\n        need(frappe.db.sql('SELECT DATABASE(),CURRENT_USER()')[0] ==\n             ('ci_ccpc_baseline_review','ci_ccpc_baseline_review@%'),'Wrong target')\n        need(frappe.db.count('User')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))[0][0]==0,\n             'Nonempty bootstrap target')\n        stage='pinned app registry'\n        frappe.db.set_global('installed_apps',json.dumps(['frappe','erpnext']))\n        frappe.db.commit()\n        need(frappe.get_installed_apps()==['frappe','erpnext'],'App registry mismatch')\n        # This is only the native account-creation subset of installation.\n        # Do not mark patches complete or claim that either app is installed.\n        frappe.flags.in_install='frappe'\n        stage='native System Settings preflight'\n        # Frappe post_install initializes empty singleton documents before\n        # after_install creates the standard users and ERPNext changes app_name.\n        # Reproduce only System Settings here, without replaying all installers.\n        from frappe.utils import cint\n        need(not frappe.db.get_singles_dict('System Settings'),\n             'Unexpected preexisting System Settings')\n        need(cint(frappe.conf.pause_scheduler)==1 and cint(frappe.conf.disable_scheduler)==1,\n             'Private scheduler safety config missing')\n        system_protected=('User','User Type','Has Role','Role','DocPerm','Custom DocPerm',\n            'DocShare','Property Setter','Custom Field','Scheduled Job Type','Scheduler Event',\n            'Scheduled Job Log','Version','Deleted Document','Email Queue',\n            'File','Patch Log')\n        # tabSessions is a framework SQL table with sid, not a DocType\n        # document name. Require it empty rather than reading session data.\n        need(frappe.db.count('Sessions')==0,'Nonempty initial session table')\n        system_before={}\n        for dt in system_protected:\n            stage='native System Settings snapshot '+dt\n            system_before[dt]=frappe.get_all(dt,fields=['*'],order_by='name asc')\n        stage='native System Settings preflight'\n        system_auth_before=frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))\n        system_other_before=frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype!='System Settings' ORDER BY BINARY doctype,BINARY field,BINARY value\")\n        system_default_before=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        system_fields={df.fieldname for df in frappe.get_meta('System Settings').fields}\n        def seed_system_settings():\n            if frappe.db.get_singles_dict('System Settings'):\n                return False\n            doc=frappe.new_doc('System Settings')\n            need(doc.meta.issingle and doc.app_name=='Frappe' and\n                 not any(cint(doc.get(k)) for k in ('enable_scheduler','enable_snapshot_reports',\n                   'enable_two_factor_auth','disable_user_pass_login','allow_guests_to_upload_files',\n                   'force_user_to_reset_password')) and cint(doc.enable_password_policy)==1,\n                 'Unexpected native system safety defaults')\n            doc.flags.ignore_mandatory=True\n            doc.flags.ignore_validate=True\n            doc.save()\n            return True\n        stage='native System Settings save'\n        from frappe.core.doctype.system_settings import system_settings as system_controller\n        from frappe import twofactor\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected system settings enqueue')), patch.object(system_controller,'snapshot_report_scheduler',side_effect=RuntimeError('Unexpected snapshot scheduler change')), patch.object(twofactor,'toggle_two_factor_auth',side_effect=RuntimeError('Unexpected role authentication change')), patch.object(system_controller,'update_last_reset_password_date',side_effect=RuntimeError('Unexpected user password reset')):\n            need(seed_system_settings(),'Missing native System Settings initialization')\n            frappe.db.commit()\n            system_snapshot=frappe.db.get_singles_dict('System Settings')\n            defaults_snapshot=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n            stage='native System Settings repeat'\n            need(not seed_system_settings(),'Repeated System Settings initialization attempted save')\n            frappe.db.commit()\n        stage='native System Settings readback'\n        stored_system=frappe.get_single('System Settings')\n        need(stored_system.app_name=='Frappe' and cint(stored_system.enable_password_policy)==1 and\n             not any(cint(stored_system.get(k)) for k in ('enable_scheduler','enable_snapshot_reports',\n               'enable_two_factor_auth','disable_user_pass_login','allow_guests_to_upload_files')),\n             'Unexpected persisted system safety defaults')\n        need(cint(frappe.conf.pause_scheduler)==1 and cint(frappe.conf.disable_scheduler)==1 and\n             frappe.db.get_singles_dict('System Settings')==system_snapshot and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==defaults_snapshot and\n             all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in system_before.items()) and\n             frappe.db.count('Sessions')==0 and\n             frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))==system_auth_before and\n             frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype!='System Settings' ORDER BY BINARY doctype,BINARY field,BINARY value\")==system_other_before,\n             'Unexpected System Settings side effects')\n        known_default_names={row.name for row in system_default_before}\n        need(all(row in defaults_snapshot for row in system_default_before) and\n             all(row.parent=='__default' and row.defkey in system_fields\n                 for row in defaults_snapshot if row.name not in known_default_names),\n             'Unexpected System Settings default record scope')\n        print('CCPC_SYSTEM_SETTINGS_PASS',flush=True)\n        stage='native user types'\n        create_user_type()\n        stage='native standard docs'\n        install_basic_docs()\n        stage='native Administrator roles'\n        # Frappe after_install first assigns its core roles (including\n        # automatic roles); ERPNext after_install then appends business\n        # application roles using the filtered setup-wizard helper.\n        # On this already combined metadata inventory, restore only the\n        # core automatic-role subset that helper intentionally excludes.\n        from frappe.permissions import AUTOMATIC_ROLES\n        from frappe.desk.page.setup_wizard.setup_wizard import add_all_roles_to\n        need(set(AUTOMATIC_ROLES)=={'Administrator','All','Desk User','Guest'},\n             'Unexpected pinned automatic-role declaration')\n        need(all(frappe.db.exists('Role',role) for role in AUTOMATIC_ROLES),\n             'Missing core automatic role metadata')\n        frappe.get_doc('User','Administrator').add_roles(*sorted(AUTOMATIC_ROLES))\n        add_all_roles_to('Administrator')\n        need(set(AUTOMATIC_ROLES).issubset(\n             frappe.get_all('Has Role',filters={'parenttype':'User','parent':'Administrator'},pluck='role')),\n             'Missing persisted core automatic roles')\n        need(not {'Customer','Employee','Supplier'}.intersection(\n             frappe.get_all('Has Role',filters={'parenttype':'User','parent':'Administrator'},pluck='role')),\n             'Unexpected business role on synthetic Administrator')\n        stage='fresh password'\n        fresh=secrets.token_hex(32)\n        need(fresh!=source_password,'Unexpected password collision')\n        update_password('Administrator',fresh)\n        stage='native first login default'\n        # Frappe after_install sets this default only on a fresh site\n        # whose setup wizard is not skipped. No wizard is executed.\n        need(not frappe.conf.skip_setup_wizard,'Unexpected synthetic setup wizard policy')\n        home_before=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        need(not frappe.db.get_default('desktop:home_page'),'Unexpected existing desktop home default')\n        def seed_first_login_default():\n            if not frappe.db.get_default('desktop:home_page'):\n                frappe.db.set_default('desktop:home_page','setup-wizard')\n                return True\n            return False\n        need(seed_first_login_default(),'Missing native first login default')\n        home_after=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        home_names={row.name for row in home_before}\n        home_new=[row for row in home_after if row.name not in home_names]\n        need(len(home_new)==1 and home_new[0].parent=='__default' and\n             home_new[0].defkey=='desktop:home_page' and home_new[0].defvalue=='setup-wizard' and\n             all(row in home_after for row in home_before) and\n             not seed_first_login_default() and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==home_after,\n             'Unexpected native first login default or repeated initialization')\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        stage='credential and role checks'\n        need(set(frappe.get_all('User',pluck='name'))=={'Administrator','Guest'},\n             'Wrong user inventory')\n        need(set(frappe.get_all('User Type',pluck='name'))=={'System User','Website User'},\n             'Wrong user type inventory')\n        need(set(frappe.get_roles('Guest'))=={'Guest'}\n             and 'System Manager' in frappe.get_roles('Administrator'),\n             'Wrong native user roles')\n        auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96))\n        need(tuple(auth)==(('User','Administrator','password',0),),'Unexpected auth inventory')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password rejected')\n        for wrong in (source_password,secrets.token_hex(32)):\n            try:\n                check_password('Administrator',wrong)\n            except frappe.AuthenticationError:\n                pass\n            else:\n                raise RuntimeError('Old/wrong password accepted')\n        need(frappe.db.count('Sessions')==0 and frappe.db.count('Email Queue')==0,\n             'Unexpected session or email side effects')\n        frappe.db.commit()\n        print('CCPC_BOOTSTRAP_PASS',flush=True)\n        stage='native fixture imports'\n        from frappe.desk.doctype.notification_type.notification_type import install_notification_types\n        from erpnext.setup.install import create_incoterms, make_default_operations, create_default_role_profiles\n        stage='native fixture preflight'\n        fixture_types=('Notification Type','Incoterm','Operation','Role Profile')\n        need(all(frappe.db.count(dt)==0 for dt in fixture_types),'Nonempty fixture target')\n        need(frappe.db.count('Has Role',{'parenttype':'Role Profile'})==0,'Nonempty profile roles')\n        def seed():\n            frappe.flags.in_install='frappe'\n            install_notification_types()\n            frappe.flags.in_install='erpnext'\n            create_incoterms()\n            make_default_operations()\n            create_default_role_profiles()\n            frappe.flags.in_install=False\n            frappe.db.commit()\n        def inventory():\n            return ([frappe.db.count(dt) for dt in fixture_types],\n                    frappe.db.count('Has Role',{'parenttype':'Role Profile'}))\n        stage='native fixture creation'\n        seed()\n        first=inventory()\n        need(first[0]==[5,11,1,5] and first[1]>0,'Unexpected native fixture inventory')\n        stage='native fixture repeat'\n        seed()\n        need(inventory()==first,'Native fixture repeat changed counts')\n        stage='native fixture side effects'\n        need(frappe.db.count('Sessions')==0 and frappe.db.count('Email Queue')==0\n             and frappe.db.count('Patch Log')==0,'Unexpected session email or patch rows')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_FIXTURES_PASS',flush=True)\n        stage='scheduler registration preflight'\n        from frappe.core.doctype.scheduled_job_type.scheduled_job_type import insert_events\n        from frappe.utils.background_jobs import get_redis_conn\n        from rq import Queue\n        need(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler,\n             'Scheduler must remain disabled')\n        need(frappe.db.count('Scheduled Job Type')==0 and frappe.db.count('Scheduled Job Log')==0,\n             'Nonempty scheduler target')\n        connection=get_redis_conn()\n        def queue_counts():\n            return sorted((q.name,q.count) for q in Queue.all(connection=connection))\n        queue_before=queue_counts()\n        need(all(count==0 for _,count in queue_before),'Unexpected queued work before registration')\n        stage='refresh native application hooks'\n        # The partial install sets installed_apps directly, unlike the full\n        # installer. Earlier requests may have cached the empty app registry\n        # or app_hooks before that write. Invalidate only private-site caches.\n        frappe.local.request_cache.clear()\n        frappe.client_cache.delete_value('app_hooks')\n        frappe.local.doc_events_hooks=None\n        need(frappe.get_installed_apps(_ensure_on_bench=True)==['frappe','erpnext'],\n             'Installed apps on bench differ')\n        hooks=frappe.get_hooks('scheduler_events')\n        need(isinstance(hooks,dict) and bool(hooks),'Missing native scheduler hook mapping')\n        # Independently merge the two pinned app-specific hook dictionaries\n        # using Frappe's own hook merge semantics, not a handwritten schedule.\n        combined={}\n        for app in ('frappe','erpnext'):\n            per_app=frappe.get_hooks('scheduler_events',app_name=app)\n            need(isinstance(per_app,dict) and bool(per_app),'Missing app-specific scheduler hooks')\n            frappe.append_hook(combined,'scheduler_events',per_app)\n        need(hooks==combined['scheduler_events'],'Combined scheduler hooks differ')\n        expected=set()\n        for frequency,events in hooks.items():\n            if isinstance(events,dict):\n                need(frequency=='cron','Unknown scheduled mapping')\n                for cron,methods in events.items():\n                    expected.update((method,'Cron',cron) for method in methods)\n            else:\n                expected.update((method,frequency.replace('_',' ').title(),'') for method in events)\n        need(bool(expected),'No native scheduler hooks')\n        def schedule_inventory():\n            return sorted(tuple(row) for row in frappe.db.sql(\n                'SELECT method,frequency,cron_format,stopped,create_log,server_script,scheduler_event FROM '+chr(96)+'tabScheduled Job Type'+chr(96)))\n        stage='native scheduler definitions'\n        # insert_events is the registration portion of sync_jobs. The target\n        # starts empty; avoid schema reload and deletion of existing definitions.\n        frappe.flags.in_install='erpnext'\n        insert_events(hooks)\n        frappe.db.commit()\n        first_jobs=schedule_inventory()\n        need({row[:3] for row in first_jobs}==expected and len(first_jobs)==len(expected),\n             'Native hook coverage differs')\n        need(all(row[3]==0 and not row[5] and not row[6] for row in first_jobs),\n             'Unexpected stopped or custom scheduler definitions')\n        stage='native scheduler registration repeat'\n        insert_events(hooks)\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        need(schedule_inventory()==first_jobs,'Scheduler definition repeat changed values')\n        need(queue_counts()==queue_before and frappe.db.count('Scheduled Job Log')==0,\n             'Scheduler registration produced queued or logged work')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0,'Unexpected patch session or email records')\n        print('CCPC_SCHEDULER_REGISTRATION_PASS',flush=True)\n        stage='selected native settings preflight'\n        from erpnext.setup.install import (create_default_success_action,\n            update_pegged_currencies, add_company_to_session_defaults, add_app_name)\n        need(all(frappe.db.count(dt)==0 for dt in\n             ('Success Action','Pegged Currency Details','Session Default')),\n             'Nonempty selected settings target')\n        stage='selected native settings initialization'\n        frappe.flags.in_install='erpnext'\n        create_default_success_action()\n        update_pegged_currencies()\n        add_company_to_session_defaults()\n        add_app_name()\n        frappe.db.commit()\n        stage='selected settings idempotent subset repeat'\n        # Session defaults append unconditionally upstream; call once on the\n        # empty target, and verify exactly one Company entry rather than\n        # claiming the upstream function is idempotent.\n        create_default_success_action()\n        update_pegged_currencies()\n        add_app_name()\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        need([frappe.db.count(dt) for dt in\n              ('Success Action','Pegged Currency Details','Session Default')]==[6,6,1],\n             'Unexpected selected settings counts')\n        need(frappe.db.get_single_value('System Settings','app_name')=='ERPNext',\n             'Native application name differs')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Selected settings changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0,'Unexpected patch session or email records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_SELECTED_SETTINGS_PASS',flush=True)\n        stage='native portal menu preflight'\n        need(frappe.db.count('Portal Menu Item')==0,'Nonempty portal menu')\n        portal_hooks=frappe.get_hooks('standard_portal_menu_items')\n        need(isinstance(portal_hooks,list) and bool(portal_hooks),'Missing portal hooks')\n        need(all(not item.get('role') or frappe.db.exists('Role',item['role'])\n                 for item in portal_hooks),'Portal hook role not in restored metadata')\n        stage='native portal menu registration'\n        frappe.flags.in_install='erpnext'\n        frappe.get_single('Portal Settings').sync_menu()\n        frappe.db.commit()\n        portal_fields=['parent','parenttype','parentfield','idx','title','enabled',\n                       'route','reference_doctype','role','target']\n        def portal_inventory():\n            return frappe.get_all('Portal Menu Item',fields=portal_fields,\n                                  order_by='parent asc, parentfield asc, idx asc')\n        first_portal=portal_inventory()\n        need(len(first_portal)==13,'Unexpected portal menu count')\n        stage='native portal menu repeat'\n        frappe.get_single('Portal Settings').sync_menu()\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        need(portal_inventory()==first_portal,'Portal menu repeat changed values')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Portal menu changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0,'Unexpected patch session or email records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_PORTAL_PASS',flush=True)\n        stage='read only native patch declaration inventory'\n        import hashlib\n        from frappe.modules.patch_handler import get_all_patches, get_patches_from_app, PatchType\n        patches=get_all_patches()\n        independently_declared=[p for app in ('frappe','erpnext')\n                                for p in get_patches_from_app(app)]\n        phased=get_all_patches(PatchType.pre_model_sync)+get_all_patches(PatchType.post_model_sync)\n        need(patches==independently_declared and sorted(patches)==sorted(phased)\n             and bool(patches),'Native patch declarations differ')\n        need(frappe.db.count('Patch Log')==0,'Patch rows must remain absent')\n        encoded=sorted(p.encode('utf-8').hex().upper() for p in patches)\n        digest=hashlib.sha256(('\\n'.join(encoded)).encode('ascii')).hexdigest()\n        print('CCPC_PATCH_DECLARATIONS '+str(len(encoded))+' '+digest,flush=True)\n        print('CCPC_PATCH_INVENTORY_PASS',flush=True)\n        stage='standard page report source preflight'\n        from pathlib import Path\n        import subprocess\n        from frappe.modules.import_file import import_file_by_path\n        need(frappe.db.count('Page')==0 and frappe.db.count('Report')==0,\n             'Nonempty standard page/report target')\n        need(frappe.db.count('Has Role',{'parenttype':['in',['Page','Report']]})==0,\n             'Nonempty page/report roles')\n        files=[]\n        names={'Page':set(),'Report':set()}\n        for dt,folder,standard in (('Page','page','standard'),('Report','report','is_standard')):\n            for app in ('frappe','erpnext'):\n                app_root=Path(frappe.get_app_path(app)).resolve()\n                repo=app_root.parent\n                tracked=subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                                timeout=10).decode().split(chr(0))\n                for entry in tracked:\n                    parts=Path(entry).parts\n                    if (len(parts)!=5 or parts[0]!=app or parts[2]!=folder\n                            or parts[4]!=parts[3]+'.json'):\n                        continue\n                    path=repo/entry\n                    need(path.resolve().is_relative_to(app_root) and not path.is_symlink(),\n                         'Untrusted standard document path')\n                    need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                        timeout=10).returncode==0,'Changed pinned document')\n                    doc=json.loads(path.read_text(encoding='utf-8'))\n                    need(isinstance(doc,dict) and doc.get('doctype')==dt\n                         and doc.get(standard)=='Yes','Unexpected standard document type')\n                    name=doc.get('name')\n                    need(isinstance(name,str) and bool(name) and name not in names[dt],\n                         'Duplicate or missing standard document name')\n                    names[dt].add(name)\n                    files.append((app,dt,str(path)))\n        need(len(names['Page'])==15 and len(names['Report'])==193,\n             'Pinned standard page/report inventory differs')\n        stage='native standard document import'\n        # Native source import, no report/query/script execution. The entire\n        # target is disposable; no forced replacement or schema sync.\n        for app,dt,path in files:\n            frappe.flags.in_install=app\n            need(import_file_by_path(path,ignore_version=True),\n                 'Native standard document not imported')\n            frappe.db.commit()\n        frappe.flags.in_install=False\n        need(all(set(frappe.get_all(dt,pluck='name'))==names[dt] for dt in names),\n             'Standard document names differ')\n        stage='native standard document repeat'\n        for app,dt,path in files:\n            need(not import_file_by_path(path,ignore_version=True),\n                 'Unexpected repeated standard document import')\n        need(all(set(frappe.get_all(dt,pluck='name'))==names[dt] for dt in names),\n             'Standard document repeat changed names')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Standard import changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0,'Unexpected patch session or email records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_STANDARD_DOCUMENTS_PASS',flush=True)\n        stage='standard print source preflight'\n        print_names={'Print Format':set(),'Print Style':set()}\n        print_files=[]\n        # The exact ERPNext pin contains two POS Invoice source declarations.\n        # Native sync visits Accounts before Selling and imports the newer\n        # Selling timestamp over Accounts; both have disabled=0.\n        pos_sources={\n            'erpnext/accounts/print_format/pos_invoice/pos_invoice.json':\n                ('Accounts','2020-04-29 16:35:07.043058'),\n            'erpnext/selling/print_format/pos_invoice/pos_invoice.json':\n                ('Selling','2021-04-15 15:23:28.867135'),\n        }\n        pos_seen=[]\n        regional_seen=[]\n        regional_path='erpnext/regional/print_format/irs_1099_form/irs_1099_form.json'\n        stage='standard print empty target'\n        need(all(frappe.db.count(dt)==0 for dt in print_names),'Nonempty print target')\n        for dt,folder,standard in (('Print Format','print_format','Yes'),('Print Style','print_style',1)):\n            for app in ('frappe','erpnext'):\n                app_root=Path(frappe.get_app_path(app)).resolve()\n                repo=app_root.parent\n                tracked=subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                                timeout=10).decode().split(chr(0))\n                for entry in tracked:\n                    parts=Path(entry).parts\n                    if (len(parts)!=5 or parts[0]!=app or parts[2]!=folder\n                            or parts[4]!=parts[3]+'.json'):\n                        continue\n                    path=repo/entry\n                    need(path.resolve().is_relative_to(app_root) and not path.is_symlink(),\n                         'Untrusted print definition path')\n                    need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                        timeout=10).returncode==0,'Changed pinned print definition')\n                    stage='standard print source type'\n                    doc=json.loads(path.read_text(encoding='utf-8'))\n                    need(isinstance(doc,dict) and doc.get('doctype')==dt,\n                         'Unexpected print definition type')\n                    stage='standard print source flag'\n                    # Native sync also loads this one tracked regional format\n                    # with standard=No. Preserve its flag, not a custom export.\n                    if app=='erpnext' and dt=='Print Format' and entry==regional_path:\n                        need((doc.get('name'),doc.get('module'),doc.get('doc_type'),\n                              doc.get('modified'),doc.get('standard'),doc.get('disabled'))==\n                             ('IRS 1099 Form','Regional','Supplier',\n                              '2021-01-19 07:25:16.333666','No',0),\n                             'Unexpected regional format declaration')\n                        regional_seen.append(entry)\n                    else:\n                        need(doc.get('standard')==standard,'Unexpected print standard flag')\n                    stage='standard print source name'\n                    name=doc.get('name')\n                    need(isinstance(name,str) and bool(name),'Missing print definition name')\n                    stage='standard print source duplicate'\n                    if dt=='Print Format' and name=='POS Invoice':\n                        need(app=='erpnext' and entry in pos_sources\n                             and (doc.get('module'),doc.get('modified'))==pos_sources[entry]\n                             and doc.get('disabled')==0,'Unexpected POS Invoice declaration')\n                        pos_seen.append(entry)\n                    else:\n                        need(name not in print_names[dt],'Duplicate print definition name')\n                    print_names[dt].add(name)\n                    print_files.append((app,dt,str(path)))\n        stage='standard print duplicate inventory'\n        need(pos_seen==list(pos_sources),'Unexpected POS Invoice sources or order')\n        need(regional_seen==[regional_path],'Unexpected regional format inventory')\n        stage='standard print source count'\n        need(len(print_files)==48,'Unexpected print source file count')\n        need([len(print_names[dt]) for dt in ('Print Format','Print Style')]==[43,4],\n             'Pinned standard print inventory differs')\n        stage='native print definition import'\n        # Register source definitions only. Do not render templates, generate\n        # PDFs, run raw printer commands or access any referenced attachments.\n        for app,dt,path in print_files:\n            frappe.flags.in_install=app\n            need(import_file_by_path(path,ignore_version=True),\n                 'Native print definition not imported')\n            frappe.db.commit()\n        frappe.flags.in_install=False\n        need(all(set(frappe.get_all(dt,pluck='name'))==print_names[dt] for dt in print_names),\n             'Print definition names differ')\n        stage='native print duplicate resolution'\n        need(frappe.db.get_value('Print Format','POS Invoice','module')=='Selling',\n             'Native POS Invoice winner differs')\n        need(str(frappe.db.get_value('Print Format','POS Invoice','modified'))==\n             pos_sources[pos_seen[-1]][1],'Native POS Invoice timestamp differs')\n        stage='native print regional flag'\n        need(frappe.db.get_value('Print Format','IRS 1099 Form','standard')=='No',\n             'Native regional format flag differs')\n        stage='native print definition repeat'\n        for app,dt,path in print_files:\n            need(not import_file_by_path(path,ignore_version=True),\n                 'Unexpected repeated print definition import')\n        need(all(set(frappe.get_all(dt,pluck='name'))==print_names[dt] for dt in print_names),\n             'Print definition repeat changed names')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Print import changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0 and frappe.db.count('File')==0,\n             'Unexpected patch session email or file records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_PRINT_DEFINITIONS_PASS',flush=True)\n        stage='desk definition empty target'\n        desk_types={'Dashboard Chart Source':3,'Dashboard Chart':49,\n                    'Number Card':50,'Dashboard':9,'Workspace':19}\n        desk_children={'Dashboard Chart Field':2,'Dashboard Chart Link':44,\n                       'Number Card Link':30,'Workspace Chart':13,'Workspace Link':473,\n                       'Workspace Number Card':31,'Workspace Shortcut':15,\n                       'Workspace Quick List':0,'Workspace Custom Block':0}\n        need(all(frappe.db.count(dt)==0 for dt in (*desk_types,*desk_children)),\n             'Nonempty desk target')\n        need(frappe.db.count('Has Role',{'parenttype':['in',list(desk_types)]})==0,\n             'Nonempty desk roles')\n        desk_files={dt:[] for dt in desk_types}\n        desk_names={dt:set() for dt in desk_types}\n        stage='desk definition tracked inventory'\n        for app in ('frappe','erpnext'):\n            app_root=Path(frappe.get_app_path(app)).resolve()\n            repo=app_root.parent\n            tracked=subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                            timeout=10).decode().split(chr(0))\n            modules=set(frappe.local.app_modules.get(app) or [])\n            for entry in tracked:\n                parts=Path(entry).parts\n                if len(parts)!=5 or parts[0]!=app or parts[1] not in modules or parts[4]!=parts[3]+'.json':\n                    continue\n                dt={'dashboard_chart_source':'Dashboard Chart Source','dashboard_chart':'Dashboard Chart',\n                    'number_card':'Number Card','workspace':'Workspace'}.get(parts[2])\n                if parts[2]==parts[1]+'_dashboard':\n                    dt='Dashboard'\n                if not dt:\n                    continue\n                path=repo/entry\n                need(path.resolve().is_relative_to(app_root) and not path.is_symlink(),\n                     'Untrusted desk definition path')\n                need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                    timeout=10).returncode==0,'Changed pinned desk definition')\n                doc=json.loads(path.read_text(encoding='utf-8'))\n                need(isinstance(doc,dict) and doc.get('doctype')==dt,\n                     'Unexpected desk definition type')\n                name=doc.get('name')\n                need(isinstance(name,str) and bool(name) and name not in desk_names[dt],\n                     'Duplicate or missing desk definition name')\n                if dt=='Workspace':\n                    need(not doc.get('for_user'),'Unexpected private workspace source')\n                desk_names[dt].add(name)\n                desk_files[dt].append((app,str(path)))\n        need(all(len(desk_names[dt])==count for dt,count in desk_types.items()),\n             'Pinned desk inventory differs')\n        stage='native desk definition import'\n        # Use native sync importer with definitions only, dependencies first.\n        # Do not calculate charts/cards, execute reports or create user workspaces.\n        for dt in desk_types:\n            for app,path in desk_files[dt]:\n                frappe.flags.in_install=app\n                need(import_file_by_path(path,ignore_version=True),\n                     'Native desk definition not imported')\n                frappe.db.commit()\n        frappe.flags.in_install=False\n        stage='native desk name and child inventory'\n        need(all(set(frappe.get_all(dt,pluck='name'))==desk_names[dt] for dt in desk_types),\n             'Desk definition names differ')\n        need(all(frappe.db.count(dt)==count for dt,count in desk_children.items()),\n             'Desk child inventory differs')\n        stage='native desk definition repeat'\n        for dt in desk_types:\n            for app,path in desk_files[dt]:\n                need(not import_file_by_path(path,ignore_version=True),\n                     'Unexpected repeated desk definition import')\n        need(all(set(frappe.get_all(dt,pluck='name'))==desk_names[dt] for dt in desk_types)\n             and all(frappe.db.count(dt)==count for dt,count in desk_children.items()),\n             'Desk repeat changed inventory')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Desk import changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0 and frappe.db.count('File')==0,\n             'Unexpected patch session email or file records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_DESK_DEFINITIONS_PASS',flush=True)\n        stage='navigation empty target'\n        nav_types={'Workspace Sidebar':32,'Desktop Icon':35}\n        nav_names={dt:set() for dt in nav_types}\n        nav_files={dt:[] for dt in nav_types}\n        need(all(frappe.db.count(dt)==0 for dt in (*nav_types,'Workspace Sidebar Item')),\n             'Nonempty navigation target')\n        need(frappe.db.count('Has Role',{'parenttype':['in',list(nav_types)]})==0,\n             'Nonempty navigation roles')\n        errors_before=frappe.db.count('Error Log')\n        stage='navigation tracked inventory'\n        for app in ('frappe','erpnext'):\n            app_root=Path(frappe.get_app_path(app)).resolve()\n            repo=app_root.parent\n            tracked=subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                            timeout=10).decode().split(chr(0))\n            for entry in tracked:\n                parts=Path(entry).parts\n                if len(parts)!=3 or parts[0]!=app or not parts[2].endswith('.json'):\n                    continue\n                dt={'workspace_sidebar':'Workspace Sidebar','desktop_icon':'Desktop Icon'}.get(parts[1])\n                if not dt:\n                    continue\n                path=repo/entry\n                need(path.resolve().is_relative_to(app_root) and not path.is_symlink(),\n                     'Untrusted navigation definition path')\n                need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                    timeout=10).returncode==0,'Changed pinned navigation definition')\n                doc=json.loads(path.read_text(encoding='utf-8'))\n                need(isinstance(doc,dict) and doc.get('doctype')==dt\n                     and not doc.get('for_user'),'Unexpected navigation definition type or owner')\n                name=doc.get('name')\n                need(isinstance(name,str) and bool(name) and name not in nav_names[dt],\n                     'Duplicate or missing navigation definition name')\n                nav_names[dt].add(name)\n                nav_files[dt].append((app,str(path)))\n        need(all(len(nav_names[dt])==count for dt,count in nav_types.items()),\n             'Pinned navigation inventory differs')\n        stage='native navigation tracked import'\n        for dt in nav_types:\n            for app,path in nav_files[dt]:\n                frappe.flags.in_install=app\n                need(import_file_by_path(path,ignore_version=True),\n                     'Native navigation definition not imported')\n                frappe.db.commit()\n        frappe.flags.in_install=False\n        need(all(set(frappe.get_all(dt,pluck='name'))==nav_names[dt] for dt in nav_types),\n             'Tracked navigation names differ')\n        stage='native navigation generation'\n        from frappe.desk.doctype.desktop_icon.desktop_icon import create_desktop_icons\n        from frappe.desk.doctype.workspace_sidebar.workspace_sidebar import create_workspace_sidebar_for_workspaces\n        # Native after-app-install components, without the wrapper which catches\n        # exceptions. All source definitions already exist; only missing ones\n        # may be created. No personal navigation or external link traversal.\n        need(frappe.get_hooks('app_title',app_name='frappe')==['Frappe Framework']\n             and 'Frappe Framework' not in nav_names['Desktop Icon'],\n             'Unexpected generated app icon declaration')\n        create_workspace_sidebar_for_workspaces()\n        create_desktop_icons()\n        frappe.db.commit()\n        nav_names['Desktop Icon'].add('Frappe Framework')\n        stage='native navigation final inventory'\n        need(all(set(frappe.get_all(dt,pluck='name'))==nav_names[dt] for dt in nav_types)\n             and frappe.db.count('Workspace Sidebar Item')==573,\n             'Native navigation generated inventory differs')\n        need(frappe.db.get_value('Desktop Icon','Frappe Framework','app')=='frappe'\n             and frappe.db.get_value('Desktop Icon','Frappe Framework','icon_type')=='App',\n             'Native generated app icon differs')\n        # Capture full persisted document values before repeated calls, so\n        # unchanged names alone cannot hide mutation or replacement.\n        nav_snapshot=lambda: {dt:frappe.get_all(dt,fields=['*'],order_by='name asc')\n                              for dt in (*nav_types,'Workspace Sidebar Item')}\n        first_navigation=nav_snapshot()\n        stage='native navigation repeat'\n        for dt in nav_types:\n            for app,path in nav_files[dt]:\n                need(not import_file_by_path(path,ignore_version=True),\n                     'Unexpected repeated navigation import')\n        create_workspace_sidebar_for_workspaces()\n        create_desktop_icons()\n        frappe.db.commit()\n        need(nav_snapshot()==first_navigation,'Navigation repeat changed values')\n        need(frappe.db.count('Error Log')==errors_before,'Navigation created error logs')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Navigation import changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0 and frappe.db.count('File')==0,\n             'Unexpected patch session email or file records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_NAVIGATION_PASS',flush=True)\n        stage='native print settings preflight'\n        # The ERPNext installer resets core Print Settings fields before\n        # adding its three custom fields. Keep that order: native get_valid_dict\n        # serializes Check fields even when unset, so a late save is not equivalent.\n        from frappe.utils import cint\n        need(frappe.db.count('Custom Field',{'dt':'Print Settings'})==0,\n             'Print custom fields must not yet exist')\n        print_defaults_before=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        print_properties_before=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        print_custom_before=frappe.get_all('Custom Field',fields=['*'],order_by='name asc')\n        print_permissions_before=frappe.get_all('DocPerm',fields=['*'],order_by='name asc')\n        print_roles_before=frappe.get_all('Has Role',fields=['*'],order_by='name asc')\n        print_deleted_before=frappe.db.count('Deleted Document')\n        print_protected=('Company','GL Entry','Stock Ledger Entry','Sales Invoice',\n            'Purchase Invoice','Patch Log','Sessions','Email Queue','File')\n        need(all(frappe.db.count(dt)==0 for dt in print_protected),'Unexpected print business baseline')\n        need(not frappe.db.get_singles_dict('Print Settings'),'Unexpected print settings baseline')\n        print_styles_before=frappe.get_all('Print Style',fields=['*'],order_by='name asc')\n        print_formats_before=frappe.get_all('Print Format',fields=['*'],order_by='name asc')\n        print_other_before=frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype!='Print Settings' ORDER BY BINARY doctype,BINARY field,BINARY value\")\n        print_fields=frappe.db.sql(\"SELECT fieldname,\"+chr(96)+\"default\"+chr(96)+\n            \" FROM \"+chr(96)+\"tabDocField\"+chr(96)+\" WHERE parent=%s\",'Print Settings')\n        need(bool(print_fields),'Missing core print defaults')\n        print_custom={'compact_item_print','print_uom_after_quantity','print_taxes_with_zero_amount'}\n        need(not print_custom.intersection(field for field,_ in print_fields),\n             'Unexpected print custom field declaration')\n        stage='native print settings save'\n        print_versions_before=frappe.get_all('Version',fields=['*'],order_by='name asc')\n        need(not print_versions_before,'Unexpected preexisting revision records')\n        prior_install_flag=frappe.flags.in_install\n        # Native ERPNext set_single_defaults runs under the install flag.\n        # The real Document.save_version bypasses install-time tracking.\n        frappe.flags.in_install='erpnext'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected print settings enqueue')):\n                doc=frappe.get_doc('Print Settings','Print Settings')\n                for field,value in print_fields:\n                    doc.set(field,value)\n                need(not any(doc.meta.has_field(field) for field in print_custom),\n                     'Unexpected effective print custom field')\n                doc.flags.ignore_mandatory=True\n                doc.save()\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        need(frappe.get_all('Version',fields=['*'],order_by='name asc')==print_versions_before,\n             'Unexpected revision records during native print installation')\n        stage='native print settings readback'\n        saved_print=frappe.get_single('Print Settings')\n        need(saved_print.pdf_page_size=='A4' and saved_print.print_style=='Redesign' and\n             saved_print.pdf_generator=='wkhtmltopdf' and not cint(saved_print.enable_print_server) and\n             not cint(saved_print.enable_raw_printing),'Unexpected native print policy')\n        need(frappe.get_all('Print Style',fields=['*'],order_by='name asc')==print_styles_before and\n             frappe.get_all('Print Format',fields=['*'],order_by='name asc')==print_formats_before and\n             frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype!='Print Settings' ORDER BY BINARY doctype,BINARY field,BINARY value\")==print_other_before and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==print_defaults_before and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==print_properties_before and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==print_custom_before and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==print_permissions_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==print_roles_before and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==print_deleted_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             all(frappe.db.count(dt)==0 for dt in print_protected) and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected native print settings side effects')\n        print_snapshot=frappe.db.get_singles_dict('Print Settings')\n        need(not print_custom.intersection(print_snapshot),'Unexpected persisted print custom values')\n        print('CCPC_PRINT_SETTINGS_PASS',flush=True)\n        stage='custom field empty target'\n        need(all(frappe.db.count(dt)==0 for dt in ('Custom Field','Permission Type','Navbar Item')),\n             'Nonempty custom field or navbar target')\n        from erpnext.setup.install import (create_print_setting_custom_fields,\n            create_marketing_campaign_custom_fields, create_address_and_contact_custom_fields,\n            create_custom_company_links, add_standard_navbar_items as erp_navbar)\n        stage='native permission type source'\n        # Core native sync imports this permission type before DocPerm. The\n        # restored schema already has its columns; reconstruct metadata via\n        # the native controller, never grant any impersonation permission.\n        permission_path='frappe/core/permission_type/user_impersonate/user_impersonate.json'\n        repo=Path(frappe.get_app_path('frappe')).resolve().parent\n        path=repo/permission_path\n        need(not path.is_symlink() and path.resolve().is_relative_to(repo/'frappe'),\n             'Untrusted permission type path')\n        need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',permission_path],\n                            timeout=10).returncode==0,'Changed permission type source')\n        need(subprocess.check_output(['git','-C',str(repo),'hash-object',str(path)],\n                                     timeout=10).decode().strip()=='0e00271f9625cf4a16e0f3871f66e03f5390b342',\n             'Wrong pinned permission type blob')\n        doc=json.loads(path.read_text(encoding='utf-8'))\n        need((doc.get('doctype'),doc.get('name'),doc.get('doc_type'),doc.get('perm_type'))==\n             ('Permission Type','user_impersonate','User','impersonate'),\n             'Unexpected permission type')\n        # Capture existing permission rows including their native columns.\n        # The restored standard grants must not change.\n        perm_before=frappe.get_all('DocPerm',fields=['*'],order_by='name asc')\n        need(frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Unexpected custom or shared grants')\n        stage='native permission type import'\n        frappe.flags.in_install='frappe'\n        need(import_file_by_path(str(path),ignore_version=True),'Native permission type not imported')\n        frappe.db.commit()\n        stage='native ERPNext custom field registration'\n        frappe.flags.in_install='erpnext'\n        def seed_custom_fields():\n            create_print_setting_custom_fields()\n            create_marketing_campaign_custom_fields()\n            create_address_and_contact_custom_fields()\n            create_custom_company_links()\n            frappe.db.commit()\n        seed_custom_fields()\n        frappe.flags.in_install=False\n        expected_fields={\n            ('Custom DocPerm','impersonate'),('DocPerm','impersonate'),('DocShare','impersonate'),\n            ('Print Settings','compact_item_print'),('Print Settings','print_uom_after_quantity'),\n            ('Print Settings','print_taxes_with_zero_amount'),('UTM Campaign','crm_campaign'),\n            ('Address','tax_category'),('Address','is_your_company_address'),\n            ('Contact','is_billing_contact'),('Email Account','company'),('Communication','company')}\n        stage='native custom field inventory'\n        fields=frappe.get_all('Custom Field',fields=['dt','fieldname'])\n        need(len(fields)==12 and {(row.dt,row.fieldname) for row in fields}==expected_fields,\n             'Native custom field inventory differs')\n        need(frappe.get_all('Permission Type',pluck='name')==['user_impersonate'],\n             'Native permission type inventory differs')\n        for dt,fieldname in expected_fields:\n            need(frappe.get_meta(dt,cached=False).has_field(fieldname),\n                 'Native custom field absent from effective metadata')\n            if not frappe.get_meta(dt).issingle:\n                need(frappe.db.has_column(dt,fieldname),'Native custom field physical column missing')\n        stage='native custom field repeat'\n        cf_fields=[field.fieldname for field in frappe.get_meta('Custom Field').fields\n                   if field.fieldname in frappe.db.get_table_columns('Custom Field')]\n        def custom_inventory():\n            return frappe.get_all('Custom Field',fields=['name']+cf_fields,order_by='name asc')\n        first_custom=custom_inventory()\n        need(not import_file_by_path(str(path),ignore_version=True),'Repeated permission type import')\n        frappe.flags.in_install='erpnext'\n        seed_custom_fields()\n        frappe.flags.in_install=False\n        need(custom_inventory()==first_custom,'Custom field repeat changed definitions')\n        need(frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before\n             and frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Custom field creation changed permission grants')\n        stage='native navbar app hook inventory'\n        # Fresh Frappe installation precedes ERPNext registration. The partial\n        # reconstruction already registers both apps, so using the combined\n        # hooks would insert ERPNext's migrate-time Delete Demo Data action.\n        # Reproduce Frappe's installer append/save semantics using only its\n        # own pinned hooks, without changing the installed-app registry or\n        # monkeypatching hook resolution.\n        core_settings=frappe.get_hooks('standard_navbar_items',app_name='frappe')\n        core_help=frappe.get_hooks('standard_help_items',app_name='frappe')\n        erp_settings=frappe.get_hooks('standard_navbar_items',app_name='erpnext')\n        need(not core_settings and [item.get('item_label') for item in core_help]==\n             ['About','Keyboard Shortcuts','System Health','Frappe Support'],\n             'Unexpected Frappe navbar hook inventory')\n        need(len(erp_settings)==1 and erp_settings[0].get('item_label')=='Delete Demo Data'\n             and frappe.get_hooks('standard_navbar_items')==erp_settings,\n             'Unexpected ERPNext navbar hook inventory')\n        stage='native Frappe navbar seed'\n        frappe.flags.in_install='frappe'\n        navbar=frappe.get_single('Navbar Settings')\n        need(not navbar.settings_dropdown and not navbar.help_dropdown,\n             'Nonempty navbar seed target')\n        navbar.settings_dropdown=[]\n        navbar.help_dropdown=[]\n        for item in core_settings:\n            navbar.append('settings_dropdown',item)\n        for item in core_help:\n            navbar.append('help_dropdown',item)\n        navbar.save()\n        stage='native ERPNext navbar seed'\n        frappe.flags.in_install='erpnext'\n        erp_navbar()\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        navbar_fields=['parent','parenttype','parentfield','idx','item_label','item_type',\n                       'hidden','is_standard','route','action','condition','icon']\n        def navbar_inventory():\n            return frappe.get_all('Navbar Item',fields=navbar_fields,\n                                  order_by='parent asc,parentfield asc,idx asc')\n        stage='native navbar final inventory'\n        first_navbar=navbar_inventory()\n        need(len(first_navbar)==8 and all(row.parentfield=='help_dropdown' for row in first_navbar)\n             and [row.item_label for row in first_navbar]==\n             ['Documentation','User Forum','Frappe School','Report an Issue',\n              'About','Keyboard Shortcuts','System Health','Frappe Support'],\n             'Native navbar inventory differs')\n        stage='native navbar repeat'\n        # ERPNext recreates child rows; compare functional fields, not IDs.\n        frappe.flags.in_install='erpnext'\n        erp_navbar()\n        frappe.db.commit()\n        frappe.flags.in_install=False\n        need(navbar_inventory()==first_navbar,'Navbar repeat changed definitions')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Custom fields changed scheduler state')\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0 and frappe.db.count('File')==0,\n             'Unexpected patch session email or file records')\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_CUSTOM_FIELDS_PASS',flush=True)\n        stage='selected property setter preflight'\n        from erpnext.setup.install import set_default_print_formats, toggle_hidden_fields\n        from frappe.utils import cint\n        need(frappe.db.count('Property Setter')==0,'Nonempty property setter target')\n        settings=frappe.get_single('Accounts Settings')\n        need(tuple(cint(settings.get(key)) for key in\n             ('enable_accounting_dimensions','enable_discounts_and_margin',\n              'enable_subscription','enable_loyalty_point_program'))==(0,0,1,0),\n             'Unexpected native accounting visibility defaults')\n        # Only native declarative print selection and field visibility.\n        # Do not save Accounts/Stock Settings yet: their controllers can\n        # enqueue work, change scheduled jobs or alter other defaults.\n        property_fields=['name','doc_type','doctype_or_field','field_name','row_name',\n                         'property','property_type','value','default_value','module',\n                         'is_system_generated']\n        def property_inventory():\n            return frappe.get_all('Property Setter',fields=property_fields,order_by='name asc')\n        def seed_selected_properties(accepted=None):\n            current=property_inventory()\n            if accepted is not None:\n                # Refuse partial or changed definitions. Native replacement\n                # deletes documents and enqueues dynamic-link cleanup; it is\n                # not a safe no-op on an already initialized target.\n                need(current==accepted,'Previously initialized property definitions changed')\n                return False\n            need(not current,'Nonempty property initialization target')\n            frappe.flags.in_install='erpnext'\n            try:\n                set_default_print_formats()\n                toggle_hidden_fields()\n                frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n            return True\n        stage='native selected property setter registration'\n        deleted_before=frappe.db.count('Deleted Document')\n        need(seed_selected_properties(),'Empty target was not initialized')\n        first_properties=property_inventory()\n        stage='native selected property initial queue'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Initial property creation changed scheduler state')\n        stage='native selected property initial deletion history'\n        need(frappe.db.count('Deleted Document')==deleted_before,\n             'Initial property creation replaced existing documents')\n        stage='native selected property setter inventory'\n        visibility_fields={'accounting_dimensions_section','additional_discount_section',\n                           'discount_and_margin','subscription_section','loyalty_points_redemption'}\n        print_defaults=[row for row in first_properties if row.property=='default_print_format']\n        visibility=[row for row in first_properties if row.property=='hidden']\n        need(bool(print_defaults) and bool(visibility)\n             and len(print_defaults)+len(visibility)==len(first_properties),\n             'Unexpected property setter type')\n        need(all(row.doctype_or_field=='DocType' and not row.field_name and\n                 frappe.db.exists('Print Format',row.value) and\n                 frappe.get_meta(row.doc_type,cached=False).default_print_format==row.value\n                 for row in print_defaults),'Native print default differs from effective metadata')\n        need(all(row.doctype_or_field=='DocField' and row.field_name in visibility_fields\n                 and row.property_type=='Check' and cint(row.value)==\n                 (0 if row.field_name=='subscription_section' else 1) for row in visibility),\n             'Unexpected native visibility definition')\n        # Some upstream hooks address optional fields. Verify effective\n        # metadata where a field actually exists; compare every persisted\n        # definition (including absent-field declarations) in the SQL oracle.\n        for row in visibility:\n            field=frappe.get_meta(row.doc_type,cached=False).get_field(row.field_name)\n            if field:\n                need(cint(field.hidden)==cint(row.value),'Effective visibility differs')\n        stage='guarded property repeat'\n        full_before=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        need(not seed_selected_properties(first_properties),'Guarded repeat performed writes')\n        need(property_inventory()==first_properties and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==full_before,\n             'Guarded property repeat changed records')\n        stage='guarded property changed receipt rejection'\n        # Test mismatch with an in-memory incomplete receipt, never mutate\n        # the database to exercise a destructive repair path.\n        try:\n            seed_selected_properties(first_properties[:-1])\n        except RuntimeError:\n            pass\n        else:\n            raise RuntimeError('Incomplete property receipt accepted')\n        stage='guarded property repeat queue'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0,'Property setters changed scheduler state')\n        stage='guarded property repeat deletion history'\n        need(frappe.db.count('Deleted Document')==deleted_before,\n             'Guarded repeat created deletion records')\n        stage='guarded property repeat grants'\n        need(frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before\n             and frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Property setters changed permission grants')\n        stage='guarded property repeat side effects'\n        need(frappe.db.count('Patch Log')==0 and frappe.db.count('Sessions')==0\n             and frappe.db.count('Email Queue')==0 and frappe.db.count('File')==0,\n             'Unexpected patch session email or file records')\n        stage='guarded property repeat password'\n        need(check_password('Administrator',fresh)=='Administrator','Fresh password changed')\n        print('CCPC_PROPERTY_SUBSET_PASS',flush=True)\n        stage='native letterhead and currency preflight'\n        from erpnext.setup.install import create_letter_head, setup_currency_exchange\n        default_keys=('letter_head','default_letter_head_content')\n        def letter_defaults():\n            return frappe.get_all('DefaultValue',filters={'defkey':['in',default_keys]},\n                                  fields=['*'],order_by='name asc')\n        def letter_inventory():\n            return frappe.get_all('Letter Head',fields=['*'],order_by='name asc')\n        def currency_children():\n            return tuple(frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in\n                         ('Currency Exchange Settings Details','Currency Exchange Settings Result'))\n        def currency_single():\n            return frappe.db.sql('SELECT field,value FROM '+chr(96)+'tabSingles'+chr(96)+\n                                 ' WHERE doctype=%s ORDER BY BINARY field,BINARY value',\n                                 'Currency Exchange Settings')\n        need(not letter_inventory() and not letter_defaults()\n             and not any(currency_children()),'Nonempty letterhead or currency target')\n        before_property=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        stage='native letterhead and currency initialization'\n        frappe.flags.in_install='erpnext'\n        try:\n            # Native install-mode currency validation must never use the network.\n            with patch('requests.get',side_effect=RuntimeError('Unexpected external exchange request')) as http_get:\n                setup_currency_exchange()\n                need(not http_get.called,'Currency setup attempted external request')\n            create_letter_head()\n            frappe.db.commit()\n        finally:\n            frappe.flags.in_install=False\n        stage='native letterhead content and default'\n        letters=letter_inventory()\n        expected_letters={'Company Letterhead':'company_letterhead.html',\n                          'Company Letterhead - Grey':'company_letterhead_grey.html'}\n        need({row.name for row in letters}==set(expected_letters) and len(letters)==2,\n             'Letterhead identity mismatch')\n        for row in letters:\n            need(row.source=='HTML' and not row.disabled and\n                 cint(row.is_default)==int(row.name=='Company Letterhead - Grey') and\n                 not any(row.get(key) for key in ('image','footer_image','header_script','footer_script')),\n                 'Unexpected letterhead definition')\n            need(row.content==frappe.read_file(frappe.get_app_path('erpnext','accounts','letterhead',\n                                                                  expected_letters[row.name])),\n                 'Letterhead content differs from pinned source')\n        defaults=letter_defaults()\n        grey=next(row for row in letters if row.is_default)\n        need(len(defaults)==2 and {row.defkey:row.defvalue for row in defaults}==\n             {'letter_head':grey.name,'default_letter_head_content':grey.content},\n             'Letterhead default values differ')\n        stage='native currency settings and children'\n        currency=frappe.get_single('Currency Exchange Settings')\n        need(currency.service_provider=='frankfurter.dev - v2' and\n             currency.api_endpoint=='https://api.frankfurter.dev/v2/rate/{from_currency}/{to_currency}' and\n             not currency.access_key and not currency.use_http and\n             [(row.key,row.value) for row in currency.req_params]==[('date','{transaction_date}')] and\n             [row.key for row in currency.result_key]==['rate'],\n             'Unexpected native currency settings')\n        saved_children=currency_children()\n        saved_single=currency_single()\n        stage='guarded letterhead currency repeat'\n        def verify_initialized_defaults():\n            need(letter_inventory()==letters and letter_defaults()==defaults and\n                 currency_children()==saved_children and currency_single()==saved_single,\n                 'Initialized letterhead or currency definitions changed')\n        # Letterheads skip existing names; currency native save recreates children.\n        # Do not run the latter again on already verified definitions.\n        frappe.flags.in_install='erpnext'\n        try:\n            create_letter_head()\n            frappe.db.commit()\n        finally:\n            frappe.flags.in_install=False\n        verify_initialized_defaults()\n        stage='native letterhead currency side effects'\n        need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property\n             and frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before\n             and frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Letterhead currency changed properties or grants')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and\n             frappe.db.count('Deleted Document')==deleted_before,\n             'Letterhead currency changed scheduler or deletion history')\n        need(all(frappe.db.count(dt)==0 for dt in ('Patch Log','Sessions','Email Queue','File')) and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected letterhead currency side effects')\n        print('CCPC_LETTER_CURRENCY_PASS',flush=True)\n        stage='native web template preflight'\n        need(frappe.db.count('Web Template')==0 and frappe.db.count('Web Template Field')==0,\n             'Nonempty web template target')\n        need(not frappe.conf.developer_mode,'Web template rehearsal requires nondeveloper mode')\n        app_root=Path(frappe.get_app_path('frappe')).resolve()\n        repo=app_root.parent\n        tracked=set(subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                            timeout=10).decode().split(chr(0)))\n        source_templates={}\n        source_count=0\n        # Exact reviewed JSON blobs at the pinned Frappe commit. Module\n        # presence and child count are derived from each reviewed declaration.\n        template_manifest={\n            'Cover Image':('Website',2,'f44b7974181ec855ddc766aa48673d2f4b782fd9'),\n            'Discussions':('Website',4,'c8c90e08aac5321e7d11661d984725ef976387dc'),\n            'Full Width Image':('Website',2,'840551f7914c013a3d34efcd1433dcdd11e3d77d'),\n            'Hero':('Website',7,'b4344a2fc8c30d7879931dad0a7a60e980903ce8'),\n            'Hero with Right Image':(None,8,'23a766730a75f75dbcfe6e305a8f6c774a4e72a7'),\n            'Markdown':('Website',2,'1b1e581067e701b956ff352424218151a9599945'),\n            'Primary Navbar':('Website',0,'1ccac8fcd8a07528fd3c7ade082a8e254c32d49d'),\n            'Section with Cards':('Website',48,'5501147d898bac8a2e3e4c530ef67838c241dfc0'),\n            'Section with Collapsible Content':('Website',6,'5f570d1bca7921a61e3571ca36b4dcd43aa1e648'),\n            'Section with CTA':(None,6,'05a4376913bb02af0102115a17ddc7e201c0524c'),\n            'Section with Embed':(None,3,'9611d6ff81cf53ed982d3a1a4b7dcb0c125cc3b6'),\n            'Section with Features':('Website',8,'2683e92aae85d732964d93857f35b3a0c5ce0119'),\n            'Section with Image':('Website',5,'c64bd76be6e3b290a2f9fbb74a50bab85ee2c6fd'),\n            'Section with Image Grid':(None,6,'c3fc77fa886250f2658dc15b6338e6d07c2d454c'),\n            'Section with Small CTA':(None,4,'45744f7944806c2df006e3a591c76f4cc94a6387'),\n            'Section with Tabs':(None,14,'514a6cff3ba78bac4cba2790c16ddf4169b2325c'),\n            'Section with Testimonials':('Website',9,'dd1d3bd0bd3a6aacfc9a8ec59cab694c3ba3fe73'),\n            'Section with Videos':('Website',7,'161830546c79d48f5b7eb1a1f64e60c8b7e17d5b'),\n            'Slideshow':(None,1,'ad1d3016b3d01da7fc325eb014bc25aba685ec9a'),\n            'Split Section with Image':('Website',8,'456d1d7b92947fc2456e5ca345467c637f402c74'),\n            'Standard Footer':(None,0,'c0567f8b44877ba477c01ee6cffd6f58ea635ead'),\n            'Standard Navbar':(None,0,'c1eb6324a2277dc10ec6965e9eb70b25e9947bcd'),\n            'Testimonial':(None,3,'b8e7242e2664e2028dc863965fa20a5e55ad888f'),\n        }\n        need(len(template_manifest)==23 and\n             sum(item[0] is None for item in template_manifest.values())==10 and\n             sum(item[1] for item in template_manifest.values())==153,\n             'Invalid reviewed web template manifest')\n        stage='native web template source inventory'\n        for entry in sorted(tracked):\n            parts=Path(entry).parts\n            if len(parts)!=5 or parts[:3]!=('frappe','website','web_template') or parts[4]!=parts[3]+'.json':\n                continue\n            path=repo/entry\n            html=path.with_suffix('.html')\n            html_entry=str(html.relative_to(repo))\n            need(html_entry in tracked and not path.is_symlink() and not html.is_symlink()\n                 and path.resolve().is_relative_to(app_root) and html.resolve().is_relative_to(app_root),\n                 'Untrusted web template path')\n            need(subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry,html_entry],\n                                timeout=10).returncode==0,'Changed pinned web template source')\n            doc=json.loads(path.read_text(encoding='utf-8'))\n            name=doc.get('name')\n            stage='native web template source definition'\n            need(doc.get('doctype')=='Web Template' and doc.get('standard')==1\n                 and not doc.get('template')\n                 and isinstance(name,str) and name not in source_templates and frappe.scrub(name)==parts[3],\n                 'Unexpected web template declaration')\n            stage='native web template source module'\n            need(name in template_manifest,'Unreviewed template name')\n            stage+=' '+name\n            module,child_count,blob=template_manifest[name]\n            need(subprocess.check_output(['git','-C',str(repo),'hash-object',str(path)],\n                                         timeout=10).decode().strip()==blob,\n                 'Wrong reviewed web template blob')\n            need((('module' not in doc) if module is None else doc.get('module')==module)\n                 and len(doc.get('fields',[]))==child_count,'Web template source manifest differs')\n            source_templates[name]=(path,html)\n            stage='native web template source inventory'\n            source_count+=len(doc.get('fields',[]))\n        stage='native web template source totals'\n        need(set(source_templates)==set(template_manifest) and source_count==153,\n             'Pinned web template inventory differs')\n        stage='native web template registration'\n        frappe.flags.in_install='frappe'\n        try:\n            for path,html in source_templates.values():\n                need(import_file_by_path(str(path),ignore_version=True),'Native web template not imported')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=False\n        stage='native web template persisted inventory'\n        need(set(frappe.get_all('Web Template',pluck='name'))==set(source_templates)\n             and frappe.db.count('Web Template Field')==153,'Web template inventory differs')\n        for name,(path,html) in source_templates.items():\n            doc=frappe.get_doc('Web Template',name)\n            stage='native web template persisted module '+name\n            need((not doc.module if template_manifest[name][0] is None else doc.module==template_manifest[name][0]),\n                 'Native persisted module differs from declaration')\n            stage='native web template persisted path '+name\n            need(doc.standard==1 and not doc.template\n                 and Path(doc.get_template_path()).resolve()==html.resolve(),\n                 'Native template path or standard definition differs')\n            # Native source lookup only. Never evaluate Jinja or render.\n            need(doc.get_template(standard=True)==html.read_text(encoding='utf-8'),\n                 'Native template source lookup differs')\n        def website_snapshot():\n            return tuple(frappe.get_all(dt,fields=['*'],order_by='name asc')\n                         for dt in ('Web Template','Web Template Field'))\n        web_before=website_snapshot()\n        stage='native web template repeat'\n        for path,html in source_templates.values():\n            need(not import_file_by_path(str(path),ignore_version=True),\n                 'Unexpected repeated web template import')\n        need(website_snapshot()==web_before,'Web template repeat changed records')\n        stage='native web template side effects'\n        need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property\n             and frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before\n             and frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Web templates changed properties or grants')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before\n             and frappe.db.count('Scheduled Job Log')==0 and\n             frappe.db.count('Deleted Document')==deleted_before,\n             'Web templates changed scheduler or deletion history')\n        need(all(frappe.db.count(dt)==0 for dt in ('Patch Log','Sessions','Email Queue','File','Web Page')) and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected web template side effects')\n        print('CCPC_WEB_TEMPLATE_PASS',flush=True)\n        stage='native web form theme preflight'\n        website_types=('Website Theme','Website Theme Ignore App','Web Form',\n                       'Web Form Field','Web Form List Column')\n        need(all(frappe.db.count(dt)==0 for dt in website_types),\n             'Nonempty website form or theme target')\n        need(not frappe.conf.developer_mode and frappe.conf.pause_scheduler\n             and frappe.conf.disable_scheduler,'Unsafe website fixture scope')\n        need(not cint(frappe.db.get_single_value('Website Settings','enable_google_indexing')),\n             'Unexpected website indexing configuration')\n        # Exact source identities from the pinned app trees. Preserve shipped\n        # publication/access flags; the separate target has no HTTP listener.\n        form_manifest={\n            'frappe/core/web_form/edit_profile/edit_profile.json':\n                ('1be55728f4edd9003ce934274fcd812b6b1c8eda','edit-profile','Core','User','update-profile',1,11),\n            'frappe/website/web_form/request_data/request_data.json':\n                ('2573874a9415e19476c641a766dd821eba5743fd','request-data','Website','Personal Data Download Request','request-data',0,1),\n            'frappe/website/web_form/request_to_delete_data/request_to_delete_data.json':\n                ('b3bf7d6b429350879f3f6ed0ff4187ef0ee9a630','request-to-delete-data','Website','Personal Data Deletion Request','request-for-account-deletion',0,1),\n            'erpnext/projects/web_form/tasks/tasks.json':\n                ('c646210d15b402d2c591ad4c43288eaac0cc7b5e','tasks','Projects','Task','tasks',1,7),\n            'erpnext/support/web_form/issues/issues.json':\n                ('c8a374ecc5b3a79f366a109abb2b66a915ba9c51','issues','Support','Issue','issues',1,7),\n            'erpnext/utilities/web_form/addresses/addresses.json':\n                ('74700607ff139a6db7895253b803b6c151dbd5d3','addresses','Utilities','Address','address',1,13)}\n        theme_entry='frappe/website/website_theme/standard/standard.json'\n        need(len(form_manifest)==6 and sum(item[-1] for item in form_manifest.values())==40,\n             'Invalid reviewed web form manifest')\n        web_sources={}\n        stage='native web form theme source inventory'\n        for app in ('frappe','erpnext'):\n            app_root=Path(frappe.get_app_path(app)).resolve()\n            repo=app_root.parent\n            tracked=set(subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                                timeout=10).decode().split(chr(0)))\n            selected=set()\n            for entry in tracked:\n                parts=Path(entry).parts\n                if len(parts)==5 and parts[0]==app and parts[2] in ('web_form','website_theme') and parts[4]==parts[3]+'.json':\n                    selected.add(entry)\n            expected={entry for entry in form_manifest if entry.startswith(app+'/')}\n            if app=='frappe':\n                expected.add(theme_entry)\n            need(selected==expected,'Pinned web form theme source paths differ')\n            for entry in sorted(selected):\n                path=repo/entry\n                need(not path.is_symlink() and path.resolve().is_relative_to(app_root) and\n                     subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                    timeout=10).returncode==0,'Changed or untrusted website fixture')\n                doc=json.loads(path.read_text(encoding='utf-8'))\n                actual_blob=subprocess.check_output(['git','-C',str(repo),'hash-object',str(path)],\n                                                    timeout=10).decode().strip()\n                if entry==theme_entry:\n                    need(actual_blob=='a20d01f420cd0295956f209aedf33878256a60dc'\n                         and (doc.get('doctype'),doc.get('name'),doc.get('module'),doc.get('custom'),\n                              doc.get('theme_url'))==('Website Theme','Standard','Website',0,'/assets/css/standard_style.css')\n                         and not doc.get('ignored_apps'),'Unexpected standard theme source')\n                else:\n                    blob,name,module,dt,route,login,n=form_manifest[entry]\n                    stage='native web form source '+name.replace('-',' ')\n                    need(actual_blob==blob and\n                         (doc.get('doctype'),doc.get('name'),doc.get('module'),doc.get('doc_type'),\n                          doc.get('route'),doc.get('login_required'))==('Web Form',name,module,dt,route,login)\n                         and doc.get('is_standard')==1 and doc.get('published')==1\n                         and not doc.get('key_required') and not doc.get('list_columns')\n                         and len(doc.get('web_form_fields',[]))==n,\n                         'Pinned web form definition differs')\n                web_sources[entry]=(app,path,doc)\n        need(set(web_sources)==set(form_manifest)|{theme_entry},'Incomplete website fixture manifest')\n        stage='native web form theme registration'\n        # Native non-forced sync imports the shipped theme without validation\n        # (which would compile CSS). Fail if a compiler is invoked or if a\n        # web form context or submission is invoked during this test.\n        from frappe.website.doctype.website_theme.website_theme import WebsiteTheme\n        from frappe.website.doctype.web_form.web_form import WebForm\n        with patch.object(WebsiteTheme,'generate_bootstrap_theme',side_effect=RuntimeError('Unexpected theme compilation')) as compiler, patch.object(WebForm,'get_context',side_effect=RuntimeError('Unexpected web form rendering')) as context:\n            try:\n                for entry in [theme_entry,*form_manifest]:\n                    app,path,doc=web_sources[entry]\n                    frappe.flags.in_install=app\n                    need(import_file_by_path(str(path),ignore_version=True),\n                         'Native website fixture not imported')\n                    frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n            need(not compiler.called and not context.called,'Unexpected website fixture execution')\n        stage='native web form theme inventory'\n        need([frappe.db.count(dt) for dt in website_types]==[1,0,6,40,0],\n             'Native website form or theme inventory differs')\n        theme=frappe.get_doc('Website Theme','Standard')\n        need(not theme.custom and theme.theme_url=='/assets/css/standard_style.css'\n             and theme.theme_scss==web_sources[theme_entry][2]['theme_scss'],\n             'Native standard theme differs')\n        need(set(frappe.get_all('Web Form',pluck='name'))==\n             {item[1] for item in form_manifest.values()},'Web form names differ')\n        for entry,(_,name,module,dt,route,login,n) in form_manifest.items():\n            stage='native web form metadata '+name.replace('-',' ')\n            form=frappe.get_doc('Web Form',name)\n            need((form.module,form.doc_type,form.route,cint(form.login_required))==(module,dt,route,login)\n                 and form.is_standard and form.published and not form.key_required\n                 and len(form.web_form_fields)==n and not form.list_columns,\n                 'Native web form access or child inventory differs')\n        def form_theme_snapshot():\n            return tuple(frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in website_types)\n        saved_website=form_theme_snapshot()\n        stage='native web form theme repeat'\n        for app,path,doc in web_sources.values():\n            need(not import_file_by_path(str(path),ignore_version=True),\n                 'Unexpected repeated website fixture import')\n        need(form_theme_snapshot()==saved_website,'Repeated website fixture changed records')\n        stage='native web form theme side effects'\n        need(website_snapshot()==web_before and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property\n             and frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before\n             and frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Website fixtures changed templates properties or grants')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and\n             frappe.db.count('Deleted Document')==deleted_before,\n             'Website fixtures changed scheduler or deletion history')\n        need(all(frappe.db.count(dt)==0 for dt in ('Patch Log','Sessions','Email Queue','File',\n             'Web Page','Web Form Request','Personal Data Download Request','Personal Data Deletion Request'))\n             and check_password('Administrator',fresh)=='Administrator',\n             'Unexpected website fixture side effects')\n        print('CCPC_WEB_FORM_THEME_PASS',flush=True)\n        stage='native onboarding preflight'\n        onboarding_types=('Form Tour','Form Tour Step','Onboarding Step','Module Onboarding',\n                          'Onboarding Permission','Onboarding Step Map')\n        need(all(frappe.db.count(dt)==0 for dt in onboarding_types),\n             'Nonempty onboarding target')\n        need(not frappe.conf.developer_mode and frappe.conf.pause_scheduler\n             and frappe.conf.disable_scheduler,'Unsafe onboarding scope')\n        # Exact pinned ERPNext tree manifest, including overlapping module files.\n        onboarding_manifest={\n            'erpnext/accounts/module_onboarding/accounting_onboarding/accounting_onboarding.json':'2893787e93bfbcbebbaf697185c3bf13ccff7ba5',\n            'erpnext/accounts/onboarding_step/chart_of_accounts/chart_of_accounts.json':'b9759eb336b52140fd2e9a3242250c8706ea35a6',\n            'erpnext/accounts/onboarding_step/create_payment_entry/create_payment_entry.json':'4bc723ab71a8b1db9081d134b52d3b6c50426a70',\n            'erpnext/accounts/onboarding_step/create_sales_invoice/create_sales_invoice.json':'d00db0e71f947489c6950dd15b21980f10e20b4b',\n            'erpnext/accounts/onboarding_step/review_accounts_settings/review_accounts_settings.json':'cfadb487deebe88bc9409061c7c5f5e25d4640af',\n            'erpnext/accounts/onboarding_step/setup_sales_taxes/setup_sales_taxes.json':'8e5ea84098f359eddd7882af1f06cbb8a9f0bc13',\n            'erpnext/accounts/onboarding_step/view_balance_sheet/view_balance_sheet.json':'e81c0ab2bf48bb7c4f38da5d533c1b750410a17f',\n            'erpnext/assets/module_onboarding/asset_onboarding/asset_onboarding.json':'d8a8c4ba00bc2b51c499218c624e2190f821ae61',\n            'erpnext/assets/onboarding_step/create_asset_category/create_asset_category.json':'adfa7f8555d0327ca5f9050fc8e883de37ded8c3',\n            'erpnext/assets/onboarding_step/create_asset_item/create_asset_item.json':'91757b670012681b6feba195332e9b741695abb9',\n            'erpnext/assets/onboarding_step/create_asset_location/create_asset_location.json':'015a0ff325a72b12fa92707a861bf4e6ebaa1796',\n            'erpnext/assets/onboarding_step/create_existing_asset/create_existing_asset.json':'8d6eb30ba53c821f1e363700227f8093275548e4',\n            'erpnext/assets/onboarding_step/learn_asset/learn_asset.json':'265d6759150edc921f850fb446d48f9ffe5e17be',\n            'erpnext/assets/onboarding_step/view_balance_sheet/view_balance_sheet.json':'e81c0ab2bf48bb7c4f38da5d533c1b750410a17f',\n            'erpnext/buying/form_tour/supplier_form_tour/supplier_form_tour.json':'05916bc73c7601cfe820e201e56af52a89feb177',\n            'erpnext/buying/module_onboarding/buying_onboarding/buying_onboarding.json':'814c87f27d08e300906f80595f27276d48539c68',\n            'erpnext/buying/onboarding_step/create_item/create_item.json':'8e1420e2adde826e7826af0b233e0f0903910380',\n            'erpnext/buying/onboarding_step/create_purchase_invoice/create_purchase_invoice.json':'a3c637496217b729e0799fa4d552a192096eee06',\n            'erpnext/buying/onboarding_step/create_purchase_order/create_purchase_order.json':'b743a06c0865ebe661886e7f70870c2a44a562de',\n            'erpnext/buying/onboarding_step/create_supplier/create_supplier.json':'470011efd5e7988e8af32f5d5ec08906711354d5',\n            'erpnext/buying/onboarding_step/review_buying_settings/review_buying_settings.json':'52038d11800c51b315f2d70158e036bf4cb7165e',\n            'erpnext/buying/onboarding_step/view_purchase_order_analysis/view_purchase_order_analysis.json':'9583034f3371f94bd4a2897c9f249e639e42da69',\n            'erpnext/manufacturing/module_onboarding/manufacturing_onboarding/manufacturing_onboarding.json':'be86ce22c9bdc24f4d283a4332c94a2effd7bab3',\n            'erpnext/manufacturing/onboarding_step/create_bill_of_materials/create_bill_of_materials.json':'5b0658d1dfef38092ffe28193497bd9f0d5c27a7',\n            'erpnext/manufacturing/onboarding_step/create_finished_goods/create_finished_goods.json':'40a0f5557f3e05f763bf48ec4b565efa90544c19',\n            'erpnext/manufacturing/onboarding_step/create_operations/create_operations.json':'3118781253f42cc4d9eb60c85257396f99bbc054',\n            'erpnext/manufacturing/onboarding_step/create_raw_materials/create_raw_materials.json':'79f1fa498309fc47b4cac4dfeb1dcc5f45cdc8f7',\n            'erpnext/manufacturing/onboarding_step/create_work_order/create_work_order.json':'56492a7c030bd811602d878c88fe4eafcb716da0',\n            'erpnext/manufacturing/onboarding_step/review_manufacturing_settings/review_manufacturing_settings.json':'a6663bf936598187bd2bea7cb27cef3e68e8a808',\n            'erpnext/manufacturing/onboarding_step/view_work_order_summary_report/view_work_order_summary_report.json':'16b8a54b13a26bca7c5ed39ea04fc41c530eeab4',\n            'erpnext/projects/module_onboarding/projects_onboarding/projects_onboarding.json':'1316558a0bb1c914995852ae6c9e291a5a85d07d',\n            'erpnext/projects/onboarding_step/create_project/create_project.json':'45dd6f3b56be51e1f8a55cc33e61bfc778630fac',\n            'erpnext/projects/onboarding_step/create_tasks/create_tasks.json':'a7ac4beb75280867250ebe4ec32b161f3f1fb18b',\n            'erpnext/projects/onboarding_step/create_timesheet/create_timesheet.json':'b7fc6de2c6f5e2e8dcb1ceaf81fd54cea3db9d73',\n            'erpnext/projects/onboarding_step/view_project_summary/view_project_summary.json':'c41c014c8b4bd4cf5e7c4160f9e8e8d5f55c772b',\n            'erpnext/selling/form_tour/customer_form_tour/customer_form_tour.json':'0558837f3e9a1184e46560351ff47658cdaf7bf5',\n            'erpnext/selling/module_onboarding/selling_onboarding/selling_onboarding.json':'10e7ce5b33fb0464d0f00d5e16552c5ad00fda17',\n            'erpnext/selling/module_onboarding/stock_onboarding/stock_onboarding.json':'5900d57af5eeb39a9cc44ccf89e477314714e648',\n            'erpnext/selling/onboarding_step/create_customer/create_customer.json':'bd03a710b8092d1ccdb829a3a86ce58ad1003982',\n            'erpnext/selling/onboarding_step/create_delivery_note/create_delivery_note.json':'0357d08ec690c9b682d3be37814ab5beb813a2d4',\n            'erpnext/selling/onboarding_step/create_item/create_item.json':'8e1420e2adde826e7826af0b233e0f0903910380',\n            'erpnext/selling/onboarding_step/create_sales_invoice/create_sales_invoice.json':'6d16e625d215f6719ca813f7c7e2f49e33c2b930',\n            'erpnext/selling/onboarding_step/create_sales_order/create_sales_order.json':'ed87a015aba5f541c4720d230d41b7f2fbece9a2',\n            'erpnext/selling/onboarding_step/review_selling_settings/review_selling_settings.json':'29aac361bee398059eda15711ff701a846694532',\n            'erpnext/selling/onboarding_step/view_sales_order_analysis/view_sales_order_analysis.json':'46a6a56b58e1101459f925f01abfccc4a3358220',\n            'erpnext/selling/onboarding_step/view_stock_balance_report/view_stock_balance_report.json':'3269a2b5ae2c55716dcb3919700f68b1d18c0ab9',\n            'erpnext/setup/module_onboarding/organization_onboarding/organization_onboarding.json':'c34f962ffec787405bc2feac653a080aee43763b',\n            'erpnext/setup/onboarding_step/invite_users/invite_users.json':'3ee88e4d8768d1d9e9092e6364e9fd5c469e31eb',\n            'erpnext/setup/onboarding_step/review_system_settings/review_system_settings.json':'987aeac7c9826134a82ca7a6359a7b9b9cda72df',\n            'erpnext/setup/onboarding_step/setup_company/setup_company.json':'b795c88396dd25e808fd57c4895cc582faef79e2',\n            'erpnext/setup/onboarding_step/setup_email_account/setup_email_account.json':'a8b4921a2c5a58c504e7cb720450201f49e1eb4d',\n            'erpnext/setup/onboarding_step/setup_role_permissions/setup_role_permissions.json':'e7755a8ade0c3d8cf33546f47b8006aaea64ef2f',\n            'erpnext/stock/module_onboarding/stock_onboarding/stock_onboarding.json':'a910f1a5c22e3d432725715b3fc8301a7ea63ddf',\n            'erpnext/stock/onboarding_step/create_delivery_note/create_delivery_note.json':'95ea0b623f6fe1581abe2e77ccb716c22dd9a47b',\n            'erpnext/stock/onboarding_step/create_item/create_item.json':'8e1420e2adde826e7826af0b233e0f0903910380',\n            'erpnext/stock/onboarding_step/create_purchase_receipt/create_purchase_receipt.json':'a32643bef18c29d554c36fbfed01b15906fff38d',\n            'erpnext/stock/onboarding_step/create_transfer_entry/create_transfer_entry.json':'75098f558029241c046bb292542dbcf554502f47',\n            'erpnext/stock/onboarding_step/review_stock_settings/review_stock_settings.json':'53a01b721707b3f36051b4ef84c4a81ffa8b048c',\n            'erpnext/stock/onboarding_step/setup_warehouse/setup_warehouse.json':'e40de5cb24c001543d2dc26c5cdbe06d2357249a',\n            'erpnext/stock/onboarding_step/view_stock_balance_report/view_stock_balance_report.json':'a91844b34fc04b5e131729d391beb51376b5a88a',\n            'erpnext/subcontracting/module_onboarding/subcontracting_onboarding/subcontracting_onboarding.json':'867dca4a380cb2585490a744e770620bf6aeaf06',\n            'erpnext/subcontracting/onboarding_step/create_bill_of_materials/create_bill_of_materials.json':'5b0658d1dfef38092ffe28193497bd9f0d5c27a7',\n            'erpnext/subcontracting/onboarding_step/create_raw_materials/create_raw_materials.json':'79f1fa498309fc47b4cac4dfeb1dcc5f45cdc8f7',\n            'erpnext/subcontracting/onboarding_step/create_service_item/create_service_item.json':'3737669dfd1ca542faff5fac8e79912912f94e9d',\n            'erpnext/subcontracting/onboarding_step/create_subcontracted_item/create_subcontracted_item.json':'bb91259e2b361512ea9d4fbb3cb72cb5b1c6c092',\n            'erpnext/subcontracting/onboarding_step/create_subcontracting_order/create_subcontracting_order.json':'e2421a28901090da65514099c6e8dc05f68c27cf',\n            'erpnext/subcontracting/onboarding_step/create_subcontracting_po/create_subcontracting_po.json':'617b72678bec90863ee93749ec461ac1c185f89d',\n            'erpnext/subcontracting/onboarding_step/learn_subcontracting/learn_subcontracting.json':'40099dc6b645c575a96cc0ffcfaec18c8c0a2fbd',\n        }\n        from frappe.utils import get_datetime\n        from collections import defaultdict\n        app_root=Path(frappe.get_app_path('erpnext')).resolve()\n        repo=app_root.parent\n        tracked=set(subprocess.check_output(['git','-C',str(repo),'ls-files','-z'],\n                                            timeout=10).decode().split(chr(0)))\n        kinds={'form_tour':'Form Tour','onboarding_step':'Onboarding Step',\n               'module_onboarding':'Module Onboarding'}\n        selected=set()\n        for entry in tracked:\n            parts=Path(entry).parts\n            if len(parts)==5 and parts[0]=='erpnext' and parts[2] in kinds and parts[4]==parts[3]+'.json':\n                selected.add(entry)\n        need(selected==set(onboarding_manifest),'Pinned onboarding source paths differ')\n        modules=list(frappe.local.app_modules.get('erpnext') or [])\n        need(len(modules)==len(set(modules)),'Invalid native module order')\n        groups=defaultdict(list)\n        stage='native onboarding source inventory'\n        for entry in sorted(selected):\n            parts=Path(entry).parts\n            path=repo/entry\n            need(parts[1] in modules and not path.is_symlink() and path.resolve().is_relative_to(app_root)\n                 and subprocess.run(['git','-C',str(repo),'diff','--quiet','HEAD','--',entry],\n                                    timeout=10).returncode==0,'Changed or untrusted onboarding source')\n            blob=subprocess.check_output(['git','-C',str(repo),'hash-object',str(path)],\n                                         timeout=10).decode().strip()\n            need(blob==onboarding_manifest[entry],'Wrong pinned onboarding blob')\n            doc=json.loads(path.read_text(encoding='utf-8'))\n            dt=kinds[parts[2]]\n            name=doc.get('name')\n            need(doc.get('doctype')==dt and isinstance(name,str) and frappe.scrub(name)==parts[3]\n                 and isinstance(doc.get('modified'),str),'Unexpected onboarding declaration')\n            if dt=='Form Tour':\n                need(doc.get('is_standard')==1 and not doc.get('ui_tour') and\n                     len(doc.get('steps',[]))==1,'Unexpected form tour declaration')\n            else:\n                need(not doc.get('is_complete') and not doc.get('is_skipped'),\n                     'Unexpected shipped onboarding completion state')\n            groups[(dt,name)].append((modules.index(parts[1]),entry,path,doc,blob))\n        need(len(groups)==59 and sum(len(v) for v in groups.values())==68,\n             'Onboarding source identity count differs')\n        stage='native onboarding duplicate resolution'\n        # Native sync skips same/older timestamps. Resolve final winners without\n        # deleting/replacing interim rows; identical timestamp ties must be the\n        # same blob. The independent fresh-install oracle verifies this choice.\n        winners={}\n        for key,candidates in groups.items():\n            best=None\n            for candidate in sorted(candidates,key=lambda x:(x[0],x[1])):\n                if best is None or get_datetime(candidate[3]['modified'])>get_datetime(best[3]['modified']):\n                    best=candidate\n                elif get_datetime(candidate[3]['modified'])==get_datetime(best[3]['modified']):\n                    need(candidate[4]==best[4],'Ambiguous equal-timestamp onboarding source')\n            winners[key]=best\n        duplicate_names={name for (dt,name),v in groups.items() if len(v)>1}\n        need(duplicate_names=={'Create Sales Invoice','View Balance Sheet','Create Item',\n             'Create Bill of Materials','Create Raw Materials','Create Delivery Note',\n             'View Stock Balance Report','Stock Onboarding'},'Unexpected onboarding duplicate inventory')\n        need(winners[('Module Onboarding','Stock Onboarding')][3]['module']=='Stock',\n             'Unexpected Stock Onboarding winner')\n        for dt,count in (('Form Tour',2),('Onboarding Step',48),('Module Onboarding',9)):\n            need(sum(key[0]==dt for key in winners)==count,'Onboarding parent inventory differs')\n        need(sum(len(v[3].get('allow_roles',[])) for k,v in winners.items() if k[0]=='Module Onboarding')==23\n             and sum(len(v[3].get('steps',[])) for k,v in winners.items() if k[0]=='Module Onboarding')==54,\n             'Onboarding child source inventory differs')\n        stage='native onboarding registration'\n        user_progress=frappe.get_all('User',fields=['name','onboarding_status'],order_by='name asc')\n        role_assignments=frappe.get_all('Has Role',fields=['*'],order_by='name asc')\n        from frappe.desk.doctype.module_onboarding.module_onboarding import ModuleOnboarding\n        with patch.object(ModuleOnboarding,'check_completion',side_effect=RuntimeError('Unexpected onboarding execution')) as completion:\n            frappe.flags.in_install='erpnext'\n            try:\n                for dt in ('Form Tour','Onboarding Step','Module Onboarding'):\n                    for key,(_,entry,path,doc,blob) in sorted(winners.items()):\n                        if key[0]!=dt:\n                            continue\n                        need(import_file_by_path(str(path),ignore_version=True),'Native onboarding definition not imported')\n                        frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n            need(not completion.called,'Unexpected onboarding completion routine')\n        stage='native onboarding persisted inventory'\n        need([frappe.db.count(dt) for dt in onboarding_types]==[2,2,48,9,23,54],\n             'Native onboarding persisted counts differ')\n        for (dt,name),(_,entry,path,source,blob) in winners.items():\n            doc=frappe.get_doc(dt,name)\n            need(str(doc.modified)==source['modified'],'Native onboarding source timestamp differs')\n            if dt=='Form Tour':\n                need(doc.is_standard and len(doc.steps)==1 and\n                     frappe.db.exists('DocType',doc.reference_doctype),'Native form tour differs')\n                step=doc.steps[0]\n                field=frappe.get_meta(doc.reference_doctype).get_field(step.fieldname)\n                need(field and step.fieldtype==field.fieldtype,'Form tour field metadata differs')\n            elif dt=='Onboarding Step':\n                need(not doc.is_complete and not doc.is_skipped,'Native onboarding progress changed')\n            else:\n                need(not doc.is_complete and\n                     [s.step for s in doc.steps]==[s['step'] for s in source['steps']] and\n                     [s.role for s in doc.allow_roles]==[s['role'] for s in source['allow_roles']],\n                     'Native onboarding mappings differ')\n                need(all(('Onboarding Step',s.step) in winners for s in doc.steps) and\n                     all(frappe.db.exists('Role',s.role) for s in doc.allow_roles),\n                     'Native onboarding dangling step or role')\n        def onboarding_snapshot():\n            return tuple(frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in onboarding_types)\n        saved_onboarding=onboarding_snapshot()\n        stage='native onboarding repeat'\n        # Every source, including superseded files, must be skipped on repeat.\n        for candidates in groups.values():\n            for _,entry,path,doc,blob in candidates:\n                need(not import_file_by_path(str(path),ignore_version=True),\n                     'Unexpected repeated onboarding import')\n        need(onboarding_snapshot()==saved_onboarding,'Repeated onboarding changed records')\n        stage='native onboarding side effects'\n        need(frappe.get_all('User',fields=['name','onboarding_status'],order_by='name asc')==user_progress and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             website_snapshot()==web_before and form_theme_snapshot()==saved_website and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Onboarding changed user progress or grants or prior fixtures')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and\n             frappe.db.count('Deleted Document')==deleted_before,\n             'Onboarding changed scheduler or deletion history')\n        need(all(frappe.db.count(dt)==0 for dt in ('Patch Log','Sessions','Email Queue','File')) and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected onboarding side effects')\n        print('CCPC_ONBOARDING_PASS',flush=True)\n        stage='native buying selling settings preflight'\n        # Reproduce only these two iterations of ERPNext set_single_defaults.\n        # Empty transaction/master tables are required before native naming\n        # helpers run. Accounts and Stock Settings are NOT saved here.\n        need(all(frappe.db.count(dt)==0 for dt in ('Supplier','Customer','Item',\n             'Sales Order','Sales Invoice','Delivery Note','Purchase Order','Purchase Invoice',\n             'Purchase Receipt','Company')), 'Nonempty business records in settings target')\n        need(not frappe.conf.developer_mode and frappe.conf.pause_scheduler\n             and frappe.conf.disable_scheduler,'Unsafe settings rehearsal scope')\n        need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property,\n             'Unexpected existing property setters')\n        expected_settings_keys={\n            ('Supplier','naming_series','reqd'),('Supplier','naming_series','hidden'),\n            ('Customer','naming_series','reqd'),('Customer','naming_series','hidden'),\n            ('Packed Item','rate','read_only'),\n            ('Sales Invoice Item','discount_account','hidden'),\n            ('Sales Invoice Item','discount_account','mandatory_depends_on'),\n            ('Sales Invoice','additional_discount_account','hidden'),\n            ('Sales Invoice','additional_discount_account','mandatory_depends_on')}\n        expected_settings_keys.update((dt,'tax_id',prop) for dt in\n            ('Sales Order','Sales Invoice','Delivery Note') for prop in ('hidden','print_hide'))\n        expected_settings_keys.update(('Sales Invoice',field,'hidden') for field in ('commission_section','sales_team_section'))\n        expected_settings_keys.update((dt,'utm_analytics_section','hidden') for dt in\n            ('Lead','Quotation','POS Invoice','POS Profile','Opportunity','Sales Order','Sales Invoice','Delivery Note'))\n        need(len(expected_settings_keys)==25,'Unexpected reviewed settings property count')\n        def setting_property_key(row):\n            return row.doc_type,row.field_name,row.property\n        initial_settings_keys={setting_property_key(row) for row in before_property}\n        need(not initial_settings_keys.intersection(expected_settings_keys),\n             'Settings properties overlap accepted subset')\n        from frappe.utils import cint\n        # Native settings defaults are derived from DocField declarations,\n        # not copied from the independently installed database's Singles.\n        settings_types=('Buying Settings','Selling Settings')\n        def settings_snapshot():\n            return (frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                    \" WHERE doctype IN ('Buying Settings','Selling Settings') ORDER BY doctype,field,value\"),\n                    frappe.get_all('Property Setter',fields=['*'],order_by='name asc'),\n                    frappe.get_all('DefaultValue',fields=['*'],order_by='name asc'))\n        def seed_trade_settings(accepted=None):\n            if accepted is not None:\n                need(settings_snapshot()==accepted,'Previously initialized trade settings changed')\n                return False\n            need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==before_property,\n                 'Trade settings target already changed')\n            stage_local='native defaults'\n            frappe.flags.in_install='erpnext'\n            try:\n                # Match original install routine's order and assignment;\n                # fail closed rather than swallowing native validation errors.\n                for dt in settings_types:\n                    defaults=frappe.db.sql(\"SELECT fieldname,\"+chr(96)+\"default\"+chr(96)+\n                                          \" FROM \"+chr(96)+\"tabDocField\"+chr(96)+\" WHERE parent=%s\",dt)\n                    need(bool(defaults),'Missing native settings declaration')\n                    doc=frappe.get_doc(dt,dt)\n                    for fieldname,value in defaults:\n                        doc.set(fieldname,value)\n                    doc.flags.ignore_mandatory=True\n                    doc.save()\n                    frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n            return True\n        stage='native buying selling settings save'\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')) as enqueue:\n            need(seed_trade_settings(),'Trade settings were not initialized')\n            need(not enqueue.called,'Unexpected trade settings enqueue')\n        stage='native buying selling settings properties'\n        all_settings_properties=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        existing_names={row.name for row in before_property}\n        new_settings_properties=[row for row in all_settings_properties if row.name not in existing_names]\n        stage='native trade existing properties'\n        need([row for row in all_settings_properties if row.name in existing_names]==before_property,\n             'Existing accepted property setters changed')\n        stage='native trade property count '+str(len(new_settings_properties))\n        need(len(new_settings_properties)==25 and\n             {setting_property_key(row) for row in new_settings_properties}==expected_settings_keys,\n             'Native trade settings property inventory differs')\n        for row in new_settings_properties:\n            stage='native trade property scope'\n            need(row.doctype_or_field=='DocField','Unexpected trade settings property scope')\n            field=frappe.get_meta(row.doc_type,cached=False).get_field(row.field_name)\n            if field:\n                if row.property_type=='Check':\n                    stage='native trade effective check'\n                    need(cint(field.get(row.property))==cint(row.value),'Effective trade setting property differs')\n                else:\n                    stage='native trade effective expression'\n                    need((field.get(row.property) or '')==(row.value or ''),'Effective trade setting expression differs')\n        stage='native buying selling settings defaults'\n        need(frappe.get_single('Buying Settings').supp_master_name=='Supplier Name' and\n             frappe.get_single('Selling Settings').cust_master_name=='Customer Name' and\n             not frappe.get_single('Selling Settings').hide_tax_id and\n             not frappe.get_single('Selling Settings').enable_discount_accounting and\n             not frappe.get_single('Selling Settings').editable_bundle_item_rates,\n             'Unexpected native trade settings default')\n        trade_receipt=settings_snapshot()\n        stage='guarded trade settings repeat'\n        need(not seed_trade_settings(trade_receipt) and settings_snapshot()==trade_receipt,\n             'Guarded trade settings repeat changed records')\n        try:\n            seed_trade_settings((trade_receipt[0],trade_receipt[1][:-1],trade_receipt[2]))\n        except RuntimeError:\n            pass\n        else:\n            raise RuntimeError('Incomplete trade settings receipt accepted')\n        stage='native trade settings side effects'\n        need(onboarding_snapshot()==saved_onboarding and website_snapshot()==web_before and\n             form_theme_snapshot()==saved_website and\n             frappe.get_all('User',fields=['name','onboarding_status'],order_by='name asc')==user_progress and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Trade settings changed prior fixtures or grants')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and\n             frappe.db.count('Deleted Document')==deleted_before,\n             'Trade settings changed scheduler or deletion history')\n        need(all(frappe.db.count(dt)==0 for dt in ('Patch Log','Sessions','Email Queue','File',\n             'Supplier','Customer','Item','Company','Sales Order','Sales Invoice','Delivery Note',\n             'Purchase Order','Purchase Invoice','Purchase Receipt')) and\n             check_password('Administrator',fresh)=='Administrator','Unexpected trade settings side effects')\n        print('CCPC_TRADE_SETTINGS_PASS',flush=True)\n        stage='native stock settings preflight'\n        stock_before=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        need(len(stock_before)==100 and frappe.db.count('Item')==0 and\n             frappe.db.count('Stock Ledger Entry')==0 and frappe.db.count('Stock Reservation Entry')==0,\n             'Unexpected stock baseline')\n        stock_keys={('Item',field,prop) for field in ('item_code','naming_series') for prop in ('hidden','reqd')}\n        for field,count in (('barcode',8),('barcodes',1),('scan_barcode',12)):\n            parents=frappe.get_all('DocField',filters={'fieldname':field},distinct=True,pluck='parent')\n            need(len(parents)==count,'Unexpected stock barcode declaration count')\n            stock_keys.update((dt,field,'hidden') for dt in parents)\n        need(len(stock_keys)==25 and not stock_keys.intersection(map(setting_property_key,stock_before)),\n             'Unexpected stock property scope')\n        stage='native stock settings save'\n        cleanup_method='erpnext.stock.doctype.stock_settings.stock_settings.clean_all_descriptions'\n        cleanup_calls=[]\n        def guarded_cleanup_enqueue(method,**kwargs):\n            need(method==cleanup_method and kwargs=={'now':frappe.in_test,'enqueue_after_commit':True}\n                 and not cleanup_calls,'Unexpected stock cleanup request')\n            cleanup_calls.append(method)\n        with patch.object(frappe,'enqueue',side_effect=guarded_cleanup_enqueue):\n            frappe.flags.in_install='erpnext'\n            try:\n                doc=frappe.get_doc('Stock Settings','Stock Settings')\n                defaults=frappe.db.sql(\"SELECT fieldname,\"+chr(96)+\"default\"+chr(96)+\n                                      \" FROM \"+chr(96)+\"tabDocField\"+chr(96)+\" WHERE parent=%s\",'Stock Settings')\n                for field,value in defaults:\n                    doc.set(field,value)\n                stage='native stock typed checkbox defaults'\n                # Preserve the native Select fallback when the raw DocField\n                # declaration has no explicit default. Never choose from oracle data.\n                field=doc.meta.get_field('valuation_method')\n                need(field.fieldtype=='Select' and not field.default and\n                     not dict(defaults).get('valuation_method') and\n                     field.options.splitlines()==['FIFO','Moving Average','LIFO'],\n                     'Unexpected valuation method declaration')\n                native_default=frappe.new_doc('Stock Settings').valuation_method\n                need(native_default==field.options.splitlines()[0],\n                     'Unexpected native valuation fallback')\n                doc.set('valuation_method',native_default)\n                # SQL DocField defaults are strings. Native validation uses\n                # Python truthiness before persistence coerces Check values.\n                for field in ('allow_negative_stock','enable_stock_reservation','auto_reserve_stock',\n                              'allow_to_edit_stock_uom_qty_for_sales','allow_to_edit_stock_uom_qty_for_purchase',\n                              'allow_to_edit_stock_uom_qty_for_stock_entry'):\n                    need(doc.meta.get_field(field).fieldtype=='Check' and\n                         dict(defaults).get(field)=='0','Unexpected stock checkbox declaration')\n                    need(doc.get(field) in ('0',0),'Unexpected stock checkbox value')\n                    doc.set(field,cint(doc.get(field)))\n                need(not any(doc.get(field) for field in ('allow_negative_stock','enable_stock_reservation','auto_reserve_stock')),\n                     'Unsafe stock reservation defaults')\n                stage='native stock settings save'\n                doc.flags.ignore_mandatory=True\n                doc.save()\n                frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n        stage='native stock cleanup request'\n        need(cleanup_calls==[cleanup_method] and frappe.db.count('Item')==0,\n             'Expected one native cleanup request on empty Item table')\n        # Execute the real cleanup function after commit, synchronously in this\n        # isolated target. This is not an RQ worker lifecycle acceptance.\n        frappe.get_attr(cleanup_method)()\n        frappe.db.commit()\n        stage='native stock property inventory'\n        stock_after=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        old_names={row.name for row in stock_before}\n        added=[row for row in stock_after if row.name not in old_names]\n        stage='native stock existing property preservation'\n        need([row for row in stock_after if row.name in old_names]==stock_before,\n             'Stock settings changed accepted properties')\n        stage='native stock property count '+str(len(added))\n        need(len(added)==25,'Native stock property count differs')\n        stage='native stock property keys'\n        need(set(map(setting_property_key,added))==stock_keys,\n             'Native stock property inventory differs')\n        for row in added:\n            field=frappe.get_meta(row.doc_type,cached=False).get_field(row.field_name)\n            stage='native stock property scope'\n            need(row.doctype_or_field=='DocField','Unexpected stock property scope')\n            stage='native stock effective field existence'\n            need(field is not None,'Missing effective stock field')\n            stage='native stock effective value'\n            need(cint(field.get(row.property))==cint(row.value),'Effective stock property differs')\n        stage='native stock side effects'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before,\n             'Stock settings changed scheduler or deletion history')\n        need(onboarding_snapshot()==saved_onboarding and website_snapshot()==web_before and\n             form_theme_snapshot()==saved_website and\n             frappe.get_all('User',fields=['name','onboarding_status'],order_by='name asc')==user_progress and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Stock settings changed prior fixtures or grants')\n        need(all(frappe.db.count(dt)==0 for dt in ('Item','Stock Ledger Entry','Stock Reservation Entry',\n             'Patch Log','Sessions','Email Queue','File','Company')) and\n             check_password('Administrator',fresh)=='Administrator','Unexpected stock side effects')\n        print('CCPC_STOCK_SETTINGS_PASS',flush=True)\n        stage='native global property preflight'\n        global_before=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        need(len(global_before)==125,'Unexpected global property baseline')\n        global_types=('Quotation','Sales Order','Sales Invoice','Delivery Note','Supplier Quotation',\n                      'Purchase Order','Purchase Invoice','Purchase Receipt')\n        global_fields=(('base_rounded_total','hidden'),('base_rounded_total','print_hide'),\n                       ('rounded_total','hidden'),('rounded_total','print_hide'),\n                       ('disable_rounded_total','default'),('in_words','hidden'),('in_words','print_hide'))\n        global_keys={(dt,field,prop) for dt in global_types for field,prop in global_fields}\n        need(len(global_keys)==56 and not global_keys.intersection(map(setting_property_key,global_before)),\n             'Unexpected global property scope')\n        global_singles=frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype IN ('Global Defaults','Stock Settings') ORDER BY doctype,field,value\")\n        global_defaults=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        currency_before=frappe.get_all('Currency',fields=['*'],order_by='name asc')\n        stage='native global property methods'\n        global_doc=frappe.new_doc('Global Defaults')\n        for field in ('disable_rounded_total','disable_in_words'):\n            df=global_doc.meta.get_field(field)\n            need(df.fieldtype=='Check' and df.default=='0' and cint(global_doc.get(field))==0,\n                 'Unexpected global property default declaration')\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected global property enqueue')):\n            global_doc.toggle_rounded_total()\n            global_doc.toggle_in_words()\n            frappe.db.commit()\n        stage='native global property inventory'\n        global_after=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        names={row.name for row in global_before}\n        added=[row for row in global_after if row.name not in names]\n        need([row for row in global_after if row.name in names]==global_before,\n             'Global property initialization changed accepted rows')\n        need(len(added)==56 and set(map(setting_property_key,added))==global_keys and len(global_after)==181,\n             'Unexpected global property inventory')\n        stage='native global effective properties'\n        for row in added:\n            field=frappe.get_meta(row.doc_type,cached=False).get_field(row.field_name)\n            need(row.doctype_or_field=='DocField' and field is not None and\n                 cint(field.get(row.property))==cint(row.value),'Effective global property differs')\n        stage='native global property side effects'\n        need(frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype IN ('Global Defaults','Stock Settings') ORDER BY doctype,field,value\")==global_singles and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_defaults and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==currency_before,\n             'Global property methods changed settings or currency')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             check_password('Administrator',fresh)=='Administrator','Unexpected global property side effects')\n        print('CCPC_GLOBAL_PROPERTIES_PASS',flush=True)\n        stage='native accounts settings preflight'\n        from erpnext.accounts.doctype.accounts_settings import accounts_settings as account_controller\n        from erpnext.setup.install import setup_repost_defaults\n        need(len(global_after)==181 and frappe.db.count('Repost Allowed Types')==0 and\n             all(frappe.db.count(dt)==0 for dt in ('Company','GL Entry','Payment Ledger Entry','Accounting Dimension')),\n             'Unexpected accounts settings baseline')\n        need(frappe.conf.pause_scheduler and frappe.conf.disable_scheduler and not frappe.in_test,\n             'Unsafe accounting settings scope')\n        account_before=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        account_custom_before=frappe.get_all('Custom Field',fields=['*'],order_by='name asc')\n        account_doc=frappe.get_doc('Accounts Settings','Accounts Settings')\n        account_native=frappe.new_doc('Accounts Settings')\n        defaults=frappe.db.sql(\"SELECT fieldname,\"+chr(96)+\"default\"+chr(96)+\n                              \" FROM \"+chr(96)+\"tabDocField\"+chr(96)+\" WHERE parent=%s\",'Accounts Settings')\n        need(bool(defaults),'Missing native account settings declaration')\n        # Retain native document defaults for absent SQL defaults and use typed\n        # values for explicit Check/Int declarations before validation.\n        for field,value in defaults:\n            df=account_doc.meta.get_field(field)\n            if df.fieldtype in ('Check','Int') and value not in (None,''):\n                value=cint(value)\n            elif value in (None,''):\n                value=account_native.get(field)\n            account_doc.set(field,value)\n        need(cint(account_doc.auto_reconciliation_job_trigger)==15 and\n             cint(account_doc.reconciliation_queue_size)==5 and not account_doc.auto_reconcile_payments,\n             'Unexpected default reconciliation policy')\n        need(cint(account_doc.add_taxes_from_item_tax_template)==1 and\n             not account_doc.add_taxes_from_taxes_and_charges_template,'Unexpected tax default policy')\n        stage='native accounts settings save'\n        # These settings are initialized with the native controller, but an\n        # unexpected replacement or scheduler mutation is not accepted.\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected accounts enqueue')),              patch.object(account_controller,'make_property_setter',side_effect=RuntimeError('Unexpected account property replacement')),              patch.object(account_controller,'sync_auto_reconcile_config',side_effect=RuntimeError('Unexpected account scheduler change')):\n            frappe.flags.in_install='erpnext'\n            try:\n                account_doc.flags.ignore_mandatory=True\n                account_doc.save()\n                frappe.db.commit()\n                stage='native accounts repost defaults'\n                expected_repost=['Sales Invoice','Purchase Invoice','Journal Entry','Payment Entry','Purchase Receipt']\n                need(frappe.get_hooks('repost_allowed_doctypes')==expected_repost,\n                     'Native repost hook differs')\n                setup_repost_defaults()\n                frappe.db.commit()\n            finally:\n                frappe.flags.in_install=False\n        stage='native accounts persisted defaults'\n        saved_accounts=frappe.get_single('Accounts Settings')\n        need([row.document_type for row in saved_accounts.repost_allowed_types]==expected_repost and\n             frappe.db.count('Repost Allowed Types')==5,'Native repost allowlist differs')\n        need(cint(saved_accounts.auto_reconciliation_job_trigger)==15 and\n             cint(saved_accounts.reconciliation_queue_size)==5 and not saved_accounts.auto_reconcile_payments,\n             'Persisted reconciliation defaults differ')\n        stage='native accounts side effects'\n        need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==account_before and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==account_custom_before and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before,\n             'Accounts settings changed accepted properties or scheduler')\n        need(frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             all(frappe.db.count(dt)==0 for dt in ('Company','GL Entry','Payment Ledger Entry','Accounting Dimension',\n             'Patch Log','Sessions','Email Queue','File')) and\n             check_password('Administrator',fresh)=='Administrator','Unexpected accounts settings side effects')\n        print('CCPC_ACCOUNTS_SETTINGS_PASS',flush=True)\n        stage='native operational singles preflight'\n        # Scoped reproduction of pinned frappe.installer.init_singles.\n        # All seven controllers reviewed; never invoke the global loop,\n        # external integrations, scheduler tasks or reposting functions.\n        operational_singles=('Manufacturing Settings','Projects Settings','Delivery Settings',\n            'POS Settings','Subscription Settings','Item Variant Settings','Stock Reposting Settings')\n        protected_business=('Company','Item','Work Order','Stock Entry','Stock Ledger Entry',\n            'GL Entry','Payment Ledger Entry','POS Opening Entry','POS Invoice','Sales Invoice',\n            'Repost Item Valuation','Subscription','Project','Delivery Trip','Variant Field',\n            'POS Field','POS Search Fields','Patch Log','Sessions','Email Queue','File')\n        need(all(frappe.db.count(dt)==0 for dt in protected_business),\n             'Nonempty operational settings baseline')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in operational_singles),\n             'Unexpected operational singleton baseline')\n        operational_properties=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        operational_custom=frappe.get_all('Custom Field',fields=['*'],order_by='name asc')\n        operational_defaults=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        def nonoperational_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                 \" WHERE doctype NOT IN (\"+','.join(['%s']*len(operational_singles))+\")\"\n                 \" ORDER BY BINARY doctype,BINARY field,BINARY value\",operational_singles)\n        unrelated_singles=nonoperational_singles()\n        stage='native operational singles save'\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected operational settings enqueue')):\n            for dt in operational_singles:\n                doc=frappe.new_doc(dt)\n                need(doc.meta.issingle,'Expected native singleton')\n                if dt=='Stock Reposting Settings':\n                    need(not cint(doc.repost_incorrect_valuation_entries) and\n                         not cint(doc.enable_parallel_reposting) and\n                         not cint(doc.enable_separate_reposting_for_gl),'Unsafe native repost defaults')\n                if dt=='Manufacturing Settings':\n                    need(not cint(doc.update_bom_costs_automatically),'Unexpected automatic BOM costing')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n            frappe.db.commit()\n        stage='native operational singles readback'\n        repost=frappe.get_single('Stock Reposting Settings')\n        need(cint(repost.item_based_reposting)==1 and cint(repost.no_of_parallel_reposting)==4 and\n             not any(cint(repost.get(k)) for k in ('enable_parallel_reposting',\n                'enable_separate_reposting_for_gl','repost_incorrect_valuation_entries')),\n             'Unexpected persisted stock repost policy')\n        need(not cint(frappe.get_single('Manufacturing Settings').update_bom_costs_automatically),\n             'Automatic BOM costing unexpectedly enabled')\n        # Native init_singles skips populated groups on repeat.\n        operational_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in operational_singles}\n        need(all(operational_snapshot.values()),'Missing persisted operational singleton')\n        for dt in operational_singles:\n            need(frappe.db.get_singles_dict(dt)==operational_snapshot[dt],\n                 'Operational singleton repeat preflight changed')\n        need(nonoperational_singles()==unrelated_singles and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==operational_defaults and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==operational_properties and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==operational_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             all(frappe.db.count(dt)==0 for dt in protected_business) and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected operational settings side effects')\n        print('CCPC_OPERATIONAL_SINGLES_PASS',flush=True)\n        stage='native empty tool singles preflight'\n        # Only initialize the persisted empty form. Do not invoke the tools'\n        # whitelisted reconciliation, import, reporting or update methods.\n        tool_singles=('BOM Update Tool','Bank Clearance','Bank Reconciliation Tool',\n            'Bisect Accounting Statements','Chart of Accounts Importer','Opening Invoice Creation Tool')\n        tool_tables={'BOM Update Log','BOM','Bank Transaction','Bank Account','Account',\n            'Payment Entry','Journal Entry','Sales Invoice','Purchase Invoice','Customer',\n            'Supplier','Bisect Nodes','GL Entry','Stock Ledger Entry','Company'}\n        for dt in tool_singles:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle and not frappe.db.get_singles_dict(dt),\n                 'Unexpected tool singleton baseline')\n            tool_tables.update(df.options for df in meta.get_table_fields())\n        need(all(frappe.db.count(dt)==0 for dt in tool_tables),\n             'Nonempty business or child tables before tool initialization')\n        def tool_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                 \" WHERE doctype NOT IN (\"+','.join(['%s']*len(tool_singles))+\")\"\n                 \" ORDER BY BINARY doctype,BINARY field,BINARY value\",tool_singles)\n        tool_other_before=tool_other_singles()\n        def seed_empty_tools():\n            created=[]\n            for dt in tool_singles:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Opening Invoice Creation Tool':\n                    need(not cint(doc.create_missing_party),'Unexpected party creation default')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        stage='native empty tool singles save'\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected tool enqueue')):\n            need(seed_empty_tools()==tool_singles,'Incomplete empty tool initialization')\n            frappe.db.commit()\n            tool_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in tool_singles}\n            need(all(tool_snapshot.values()),'Missing persisted tool singleton')\n            stage='native empty tool singles repeat'\n            need(seed_empty_tools()==(),'Repeated tool initialization attempted save')\n            frappe.db.commit()\n        need({dt:frappe.db.get_singles_dict(dt) for dt in tool_singles}==tool_snapshot and\n             tool_other_singles()==tool_other_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)) and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==operational_defaults and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==operational_properties and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==operational_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected empty tool initialization side effects')\n        print('CCPC_EMPTY_TOOL_SINGLES_PASS',flush=True)\n        stage='native desk singles preflight'\n        # Only empty-form/default initialization; never run export, audit,\n        # search reindex, stock report, permission edits or log clearing.\n        desk_singles=('Audit Trail','Data Export','Desktop Settings','Global Search Settings',\n            'Log Settings','Role Permission for Page and Report','Quick Stock Balance','Support Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in desk_singles),\n             'Unexpected desk singleton baseline')\n        desk_children={}\n        for dt in desk_singles:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Expected desk singleton')\n            for df in meta.get_table_fields():\n                desk_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Nonempty desk singleton child data')\n        def other_desk_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                 \" WHERE doctype NOT IN (\"+','.join(['%s']*len(desk_singles))+\")\"\n                 \" ORDER BY BINARY doctype,BINARY field,BINARY value\",desk_singles)\n        other_desk_before=other_desk_singles()\n        desk_reports=frappe.get_all('Report',fields=['*'],order_by='name asc')\n        need(frappe.db.count('Custom Role')==0 and frappe.db.count('Issue')==0,\n             'Unexpected desk business baseline')\n        def seed_desk_singles():\n            created=[]\n            for dt in desk_singles:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        stage='native desk singles save'\n        from frappe.core.doctype.log_settings.log_settings import LogSettings\n        with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected desk enqueue')), patch.object(LogSettings,'clear_logs',side_effect=RuntimeError('Unexpected log clearing')):\n            need(seed_desk_singles()==desk_singles,'Incomplete desk initialization')\n            frappe.db.commit()\n            desk_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in desk_singles}\n            need(all(desk_snapshot.values()),'Missing persisted desk singleton')\n            stage='native desk singles repeat'\n            need(seed_desk_singles()==(),'Repeated desk initialization attempted save')\n            frappe.db.commit()\n        need({dt:frappe.db.get_singles_dict(dt) for dt in desk_singles}==desk_snapshot and\n             other_desk_singles()==other_desk_before and\n             all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in desk_children.items()) and\n             frappe.get_all('Report',fields=['*'],order_by='name asc')==desk_reports and\n             frappe.db.count('Custom Role')==0 and frappe.db.count('Issue')==0 and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)) and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==operational_defaults and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==operational_properties and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==operational_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected desk singleton side effects')\n        need(frappe.db.get_singles_dict('Print Settings')==print_snapshot,\n             'Subsequent initialization changed native print settings')\n        need(frappe.get_all('Version',fields=['*'],order_by='name asc')==print_versions_before,\n             'Unexpected revision records during later initialization')\n        print('CCPC_DESK_SINGLES_PASS',flush=True)\n        stage='native Global Defaults preflight'\n        from erpnext.setup.doctype.global_defaults.global_defaults import GlobalDefaults, keydict\n        need(keydict=={'company':'default_company','currency':'default_currency','country':'country',\n             'hide_currency_symbol':'hide_currency_symbol','account_url':'account_url',\n             'disable_rounded_total':'disable_rounded_total','disable_in_words':'disable_in_words'},\n             'Unexpected native global default keys')\n        need(not frappe.db.get_singles_dict('Global Defaults') and frappe.db.count('Company')==0,\n             'Unexpected Global Defaults baseline')\n        global_prior=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n        global_other_before=frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype!='Global Defaults' ORDER BY BINARY doctype,BINARY field,BINARY value\")\n        global_currencies=frappe.get_all('Currency',fields=['*'],order_by='name asc')\n        global_props=frappe.get_all('Property Setter',fields=['*'],order_by='name asc')\n        global_custom=frappe.get_all('Custom Field',fields=['*'],order_by='name asc')\n        global_existing=[row for row in global_props if setting_property_key(row) in global_keys]\n        need(len(global_props)==181 and len(global_existing)==56,'Missing accepted global properties')\n        def verify_global_properties(doc):\n            need(not cint(doc.disable_rounded_total) and not cint(doc.disable_in_words),\n                 'Unexpected global accounting display defaults')\n            for row in global_existing:\n                field=frappe.get_meta(row.doc_type,cached=False).get_field(row.field_name)\n                need(field is not None and cint(field.get(row.property))==cint(row.value),\n                     'Existing global property mismatch')\n            need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props,\n                 'Accepted global property records changed')\n        global_native=frappe.new_doc('Global Defaults')\n        need(global_native.meta.get_field('default_currency').default=='INR' and\n             global_native.default_currency=='INR' and not global_native.default_company and\n             not global_native.country and not global_native.demo_company,\n             'Unexpected synthetic Global Defaults policy')\n        # Reference currencies are already restored in final state. Verify\n        # the native enable write is redundant; preserve reference audit data.\n        real_set_value=frappe.db.set_value\n        currency_calls=[]\n        def guard_currency_enable(*args,**kwargs):\n            if args and args[0]=='Currency':\n                need(args==('Currency',global_native.default_currency,'enabled',1) and not kwargs and\n                     cint(frappe.db.get_value('Currency',global_native.default_currency,'enabled'))==1,\n                     'Unexpected native currency mutation')\n                currency_calls.append(1)\n                return None\n            return real_set_value(*args,**kwargs)\n        def seed_global_defaults():\n            if frappe.db.get_singles_dict('Global Defaults'):\n                return False\n            global_native.flags.ignore_mandatory=True\n            global_native.flags.ignore_validate=True\n            global_native.save()\n            return True\n        stage='native Global Defaults save'\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='erpnext'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected Global Defaults enqueue')), patch.object(GlobalDefaults,'toggle_rounded_total',verify_global_properties), patch.object(GlobalDefaults,'toggle_in_words',verify_global_properties), patch.object(frappe.db,'set_value',side_effect=guard_currency_enable):\n                need(seed_global_defaults(),'Missing native Global Defaults initialization')\n                frappe.db.commit()\n                global_snapshot=frappe.db.get_singles_dict('Global Defaults')\n                global_default_snapshot=frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')\n                stage='native Global Defaults repeat'\n                need(not seed_global_defaults(),'Repeated Global Defaults initialization attempted save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native Global Defaults readback'\n        need(currency_calls==[1] and frappe.db.get_singles_dict('Global Defaults')==global_snapshot and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype!='Global Defaults' ORDER BY BINARY doctype,BINARY field,BINARY value\")==global_other_before,\n             'Unexpected Global Defaults side effects')\n        prior_names={row.name for row in global_prior}\n        new_global=[row for row in global_default_snapshot if row.name not in prior_names]\n        need(all(row in global_default_snapshot for row in global_prior) and\n             all(row.parent=='__default' and row.defkey in keydict for row in new_global),\n             'Unexpected Global Defaults default record scope')\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.get_all('Version',fields=['*'],order_by='name asc')==print_versions_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             check_password('Administrator',fresh)=='Administrator' and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Unexpected Global Defaults permissions or business side effects')\n        print('CCPC_GLOBAL_DEFAULTS_PASS',flush=True)\n        stage='native additional tool singles preflight'\n        from frappe.desk.doctype.bulk_update.bulk_update import BulkUpdate\n        from frappe.desk.doctype.system_console.system_console import SystemConsole\n        additional_tools=('Bulk Update','System Console','Ledger Health Monitor')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in additional_tools),\n             'Unexpected additional tool baseline')\n        additional_children={}\n        for dt in additional_tools:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single tool')\n            for df in meta.get_table_fields():\n                additional_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected tool child records')\n        def other_tool_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(additional_tools))+\")\"\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",additional_tools)\n        additional_other=other_tool_singles()\n        additional_protected=('Console Log','GL Entry','Payment Ledger Entry','Stock Ledger Entry',\n            'Sales Invoice','Purchase Invoice','Company','Patch Log','File','Email Queue','Version')\n        need(all(frappe.db.count(dt)==0 for dt in additional_protected),\n             'Unexpected tool operation records')\n        def seed_additional_tools():\n            created=[]\n            for dt in additional_tools:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Ledger Health Monitor':\n                    need(not cint(doc.enable_health_monitor) and not doc.companies,\n                         'Unexpected enabled ledger monitor')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        stage='native additional tool singles save'\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='erpnext'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected tool enqueue')), patch.object(BulkUpdate,'bulk_update',side_effect=RuntimeError('Unexpected bulk update')), patch.object(SystemConsole,'run',side_effect=RuntimeError('Unexpected console execution')):\n                need(seed_additional_tools()==additional_tools,'Missing additional tool settings')\n                frappe.db.commit()\n                additional_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in additional_tools}\n                need(all(additional_snapshot.values()),'Empty additional tool settings')\n                stage='native additional tool singles repeat'\n                need(seed_additional_tools()==(),'Repeated tool save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        need({dt:frappe.db.get_singles_dict(dt) for dt in additional_tools}==additional_snapshot and\n             other_tool_singles()==additional_other and\n             all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in additional_children.items()) and\n             all(frappe.db.count(dt)==0 for dt in additional_protected) and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)) and\n             frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0 and frappe.db.count('Deleted Document')==deleted_before and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0 and\n             check_password('Administrator',fresh)=='Administrator',\n             'Unexpected additional tool side effects')\n        print('CCPC_ADDITIONAL_TOOLS_PASS',flush=True)\n        stage='native naming and website settings preflight'\n        from frappe.core.doctype.document_naming_settings.document_naming_settings import DocumentNamingSettings\n        from erpnext.crm.doctype.crm_settings import crm_settings as crm_controller\n        # Contact Us on_update writes a CRM single value (and its audit fields).\n        # Seed CRM first so the native hook can update an already disabled flag\n        # without creating an incomplete singleton or changing functional values.\n        naming_website=('Document Naming Settings','About Us Settings','CRM Settings','Contact Us Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in naming_website),\n             'Unexpected naming website singleton baseline')\n        nw_children={}\n        for dt in naming_website:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single setting')\n            for df in meta.get_table_fields():\n                nw_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected naming website child data')\n        def nw_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(naming_website))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",naming_website)\n        nw_other=nw_other_singles()\n        def nw_series():\n            return frappe.db.sql(\"SELECT name,current FROM \"+chr(96)+\"tabSeries\"+chr(96)+\" ORDER BY BINARY name\")\n        nw_series_before=nw_series()\n        nw_protected=('Role','Module Def','Domain','Has Domain','User','Notification',\n            'Notification Recipient','Communication','Email Queue','File','Web Page',\n            'Website Route Meta','Version','Deleted Document','Patch Log','Lead','Opportunity','Customer','Quotation','Contact')\n        nw_before={dt:frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in nw_protected}\n        def seed_naming_website():\n            created=[]\n            for dt in naming_website:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Document Naming Settings':\n                    need(doc.default_amend_naming=='Amend Counter' and not doc.transaction_type\n                         and not doc.prefix and not doc.amend_naming_override\n                         and not cint(doc.current_value),'Unexpected naming operation')\n                elif dt=='CRM Settings':\n                    need(not cint(doc.enable_opportunity_creation_from_contact_us)\n                         and not cint(doc.enable_frappe_crm_data_synchronization)\n                         and not doc.allowed_users,'Unexpected enabled CRM integration')\n                else:\n                    need(cint(doc.is_disabled)==1,'Unexpected enabled website page')\n                    if dt=='Contact Us Settings':\n                        need(not doc.forward_to_email and not doc.email_id,\n                             'Unexpected contact recipients')\n                    else:\n                        need(not doc.team_members and not doc.company_history,\n                             'Unexpected website content')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        stage='native naming website settings save'\n        native_single_write=frappe.db.set_single_value\n        contact_crm_calls=[]\n        def guard_contact_crm_write(*args,**kwargs):\n            if args and args[0]=='CRM Settings':\n                need(args==('CRM Settings','enable_opportunity_creation_from_contact_us',0)\n                     and not kwargs and frappe.db.get_singles_dict('CRM Settings')\n                     and not cint(frappe.db.get_single_value('CRM Settings',\n                         'enable_opportunity_creation_from_contact_us',cache=False)),\n                     'Unexpected contact CRM write')\n                contact_crm_calls.append(1)\n            return native_single_write(*args,**kwargs)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected naming website enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected website mail')), patch.object(DocumentNamingSettings,'update_series',side_effect=RuntimeError('Unexpected naming series change')), patch.object(DocumentNamingSettings,'update_series_start',side_effect=RuntimeError('Unexpected naming counter change')), patch.object(DocumentNamingSettings,'update_amendment_rule',side_effect=RuntimeError('Unexpected amendment rule change')), patch.object(crm_controller,'create_custom_fields',side_effect=RuntimeError('Unexpected CRM custom fields')), patch.object(frappe.db,'set_single_value',side_effect=guard_contact_crm_write):\n                need(seed_naming_website()==naming_website,'Incomplete naming website initialization')\n                frappe.db.commit()\n                nw_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in naming_website}\n                need(all(nw_snapshot.values()),'Empty naming website settings')\n                stage='native naming website settings repeat'\n                need(seed_naming_website()==(),'Repeated naming website save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native naming website hook scope'\n        need(contact_crm_calls==[1] and\n             not cint(frappe.db.get_single_value('CRM Settings','enable_opportunity_creation_from_contact_us',cache=False))\n             and not cint(frappe.db.get_single_value('CRM Settings','enable_frappe_crm_data_synchronization',cache=False)),\n             'Unexpected contact CRM hook scope')\n        stage='native naming website replay snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in naming_website}==nw_snapshot,'Repeated singleton drift')\n        stage='native naming website unrelated singles'\n        need(nw_other_singles()==nw_other,'Unrelated singleton drift')\n        stage='native naming website counters'\n        need(nw_series()==nw_series_before,'Naming counter drift')\n        for dt,prior in nw_children.items():\n            stage='native naming website child '+dt\n            need(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior,'Child drift')\n        for dt,prior in nw_before.items():\n            stage='native naming website protected '+dt\n            need(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior,'Protected record drift')\n        stage='native naming website business'\n        need(all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),'Unexpected business rows')\n        stage='native naming website defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies,'Default or currency drift')\n        stage='native naming website metadata'\n        need(frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom,'Metadata drift')\n        stage='native naming website permissions'\n        need(frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,'Permission drift')\n        stage='native naming website scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native naming website credentials'\n        need(frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Session or credential drift')\n        print('CCPC_NAMING_WEBSITE_PASS',flush=True)\n        stage='native security integration settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        security_groups=('Security Settings','Website Script','Geolocation Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in security_groups),\n             'Unexpected security integration singleton baseline')\n        sec_children={}\n        for dt in security_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(security_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",security_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_security_groups():\n            created=[]\n            for dt in security_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Security Settings':\n                    need(not doc.public_contacts and not doc.public_languages and\n                         not doc.public_policy and not doc.public_expires,\n                         'Unexpected public security configuration')\n                elif dt=='Website Script':\n                    need(not doc.javascript,'Unexpected executable website content')\n                else:\n                    need(not cint(doc.enable_address_autocompletion) and\n                         not doc.api_key and not doc.base_url,\n                         'Unexpected geolocation integration configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native security integration settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_security_groups()==security_groups,'Incomplete security integration initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in security_groups}\n                need(all(sec_snapshot.values()),'Empty security integration settings')\n                stage='native security integration settings repeat'\n                need(seed_security_groups()==(),'Repeated security integration save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native security integration repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in security_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native security integration child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native security integration protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native security integration metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native security integration scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native security integration credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_SECURITY_INTEGRATION_PASS',flush=True)\n        stage='native disabled provider settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        provider_groups=('Google Settings','SMS Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in provider_groups),\n             'Unexpected disabled provider singleton baseline')\n        sec_children={}\n        for dt in provider_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(provider_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",provider_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_provider_groups():\n            created=[]\n            for dt in provider_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Google Settings':\n                    need(not cint(doc.enable) and not cint(doc.google_drive_picker_enabled) and\n                         not doc.client_id and not doc.client_secret and not doc.api_key and not doc.app_id,\n                         'Unexpected Google provider configuration')\n                else:\n                    need(not doc.sms_gateway_url and not doc.parameters and not doc.allowed_roles and\n                         not doc.message_parameter and not doc.receiver_parameter,\n                         'Unexpected SMS provider configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=True\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native disabled provider settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_provider_groups()==provider_groups,'Incomplete disabled provider initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in provider_groups}\n                need(all(sec_snapshot.values()),'Empty disabled provider settings')\n                stage='native disabled provider settings repeat'\n                need(seed_provider_groups()==(),'Repeated disabled provider save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native disabled provider repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in provider_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native disabled provider child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native disabled provider protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native disabled provider metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native disabled provider scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native disabled provider credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_DISABLED_PROVIDER_PASS',flush=True)\n        stage='native disabled identity relay settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        identity_groups=('LDAP Settings','Push Notification Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in identity_groups),\n             'Unexpected disabled identity relay singleton baseline')\n        sec_children={}\n        for dt in identity_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(identity_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",identity_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_identity_groups():\n            created=[]\n            for dt in identity_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='LDAP Settings':\n                    need(not cint(doc.enabled) and not doc.ldap_server_url and not doc.base_dn and\n                         not doc.password and not doc.ldap_groups and not doc.default_role and\n                         not doc.local_private_key_file and not doc.local_server_certificate_file and\n                         not doc.local_ca_certs_file,'Unexpected LDAP configuration')\n                else:\n                    need(not cint(doc.enable_push_notification_relay) and not doc.api_key and\n                         not doc.api_secret,'Unexpected push relay configuration')\n                doc.flags.ignore_mandatory=True\n                # Installation stores the unconfigured LDAP default before\n                # interactive validation fills default_user_type. Exercise the\n                # pinned validator while disabled, then preserve install state.\n                if dt=='LDAP Settings':\n                    initial_user_type=doc.default_user_type\n                    doc.validate()\n                    need(doc.default_user_type==(initial_user_type or 'Website User') and\n                         not cint(doc.enabled),'Unexpected LDAP validation behavior')\n                    doc.default_user_type=initial_user_type\n                doc.flags.ignore_validate=(dt=='LDAP Settings')\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native disabled identity relay settings save'\n        try:\n            with patch('ldap3.Connection',side_effect=RuntimeError('Unexpected LDAP connection')), patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_identity_groups()==identity_groups,'Incomplete disabled identity relay initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in identity_groups}\n                need(all(sec_snapshot.values()),'Empty disabled identity relay settings')\n                stage='native disabled identity relay settings repeat'\n                need(seed_identity_groups()==(),'Repeated disabled identity relay save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native disabled identity relay repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in identity_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native disabled identity relay child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native disabled identity relay protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native disabled identity relay metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native disabled identity relay scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native disabled identity relay credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_DISABLED_IDENTITY_PASS',flush=True)\n        stage='native website configuration settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        website_groups=('Website Settings',)\n        need(all(not frappe.db.get_singles_dict(dt) for dt in website_groups),\n             'Unexpected website configuration singleton baseline')\n        sec_children={}\n        for dt in website_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(website_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",website_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_website_groups():\n            created=[]\n            for dt in website_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                need(not cint(doc.enable_google_indexing) and not doc.indexing_refresh_token and\n                     not doc.indexing_authorization_code and not doc.google_analytics_id and\n                     not doc.subdomain and not doc.top_bar_items and not doc.footer_items and\n                     not doc.route_redirects and not doc.head_html and not doc.banner_html and\n                     not doc.brand_html and cint(doc.disable_signup)==1,\n                     'Unexpected website publication configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native website configuration settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_website_groups()==website_groups,'Incomplete website configuration initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in website_groups}\n                need(all(sec_snapshot.values()),'Empty website configuration settings')\n                stage='native website configuration settings repeat'\n                need(seed_website_groups()==(),'Repeated website configuration save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native website configuration repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in website_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native website configuration child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native website configuration protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native website configuration metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native website configuration scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native website configuration credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_WEBSITE_CONFIG_PASS',flush=True)\n        stage='native empty utilities settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        utility_groups=('Rename Tool','SMS Center','Video Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in utility_groups),\n             'Unexpected empty utilities singleton baseline')\n        sec_children={}\n        for dt in utility_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(utility_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",utility_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_utility_groups():\n            created=[]\n            for dt in utility_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Rename Tool':\n                    need(not doc.select_doctype and not doc.file_to_rename,'Unexpected rename input')\n                elif dt=='SMS Center':\n                    need(not doc.send_to and not doc.receiver_list and not doc.message and\n                         not any(doc.get(k) for k in ('customer','supplier','sales_partner','department','branch')) and\n                         not cint(doc.total_characters) and not cint(doc.total_messages),'Unexpected SMS input')\n                else:\n                    need(not cint(doc.enable_youtube_tracking) and not doc.api_key,\n                         'Unexpected video provider configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native empty utilities settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_utility_groups()==utility_groups,'Incomplete empty utilities initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in utility_groups}\n                need(all(sec_snapshot.values()),'Empty empty utilities settings')\n                stage='native empty utilities settings repeat'\n                need(seed_utility_groups()==(),'Repeated empty utilities save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native empty utilities repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in utility_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native empty utilities child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native empty utilities protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native empty utilities metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native empty utilities scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native empty utilities credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_EMPTY_UTILITIES_PASS',flush=True)\n        stage='native disabled booking banking settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        booking_groups=('Appointment Booking Settings','Plaid Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in booking_groups),\n             'Unexpected disabled booking banking singleton baseline')\n        sec_children={}\n        for dt in booking_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(booking_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",booking_groups)\n        sec_other=sec_other_singles()\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_booking_groups():\n            created=[]\n            for dt in booking_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='Appointment Booking Settings':\n                    need(not cint(doc.enable_scheduling) and not cint(doc.enable_appointment_portal) and\n                         not cint(doc.email_reminders) and not doc.agent_list and not doc.availability_of_slots and\n                         not doc.holiday_list and not doc.success_redirect_url and not cint(doc.number_of_agents),\n                         'Unexpected appointment configuration')\n                else:\n                    need(not cint(doc.enabled) and not cint(doc.automatic_sync) and\n                         not cint(doc.enable_european_access) and not doc.plaid_client_id and not doc.plaid_secret,\n                         'Unexpected bank integration configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native disabled booking banking settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_booking_groups()==booking_groups,'Incomplete disabled booking banking initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in booking_groups}\n                need(all(sec_snapshot.values()),'Empty disabled booking banking settings')\n                stage='native disabled booking banking settings repeat'\n                need(seed_booking_groups()==(),'Repeated disabled booking banking save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native disabled booking banking repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in booking_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native disabled booking banking child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native disabled booking banking protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native disabled booking banking metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native disabled booking banking scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        stage='native disabled booking banking credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_BOOKING_BANKING_PASS',flush=True)\n        stage='native authorization metadata settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        authorization_groups=('Authorization Control',)\n        need(all(not frappe.db.get_singles_dict(dt) for dt in authorization_groups),\n             'Unexpected authorization metadata singleton baseline')\n        sec_children={}\n        for dt in authorization_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(authorization_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",authorization_groups)\n        sec_other=sec_other_singles()\n        authorization_files=frappe.get_all('File',fields=['*'],order_by='name asc')\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_authorization_groups():\n            created=[]\n            for dt in authorization_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                need(not doc.meta.has_field('tc_name') and not frappe.db.count('Authorization Rule'),\n                     'Unexpected authorization rule or attachment configuration')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native authorization metadata settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_authorization_groups()==authorization_groups,'Incomplete authorization metadata initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in authorization_groups}\n                need(all(sec_snapshot.values()),'Empty authorization metadata settings')\n                stage='native authorization metadata settings repeat'\n                need(seed_authorization_groups()==(),'Repeated authorization metadata save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native authorization metadata repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in authorization_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native authorization metadata child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native authorization metadata protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native authorization metadata metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native authorization metadata scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        need(not frappe.db.count('Authorization Rule') and frappe.get_all('File',fields=['*'],order_by='name asc')==authorization_files,'Authorization rule or attachment drift')\n        stage='native authorization metadata credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_AUTHORIZATION_METADATA_PASS',flush=True)\n        stage='native oauth install metadata settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        oauth_groups=('OAuth Provider Settings','OAuth Settings')\n        need(all(not frappe.db.get_singles_dict(dt) for dt in oauth_groups),\n             'Unexpected oauth install metadata singleton baseline')\n        sec_children={}\n        for dt in oauth_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(oauth_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",oauth_groups)\n        sec_other=sec_other_singles()\n        oauth_records={dt:frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in ('OAuth Client','OAuth Bearer Token','OAuth Authorization Code','Social Login Key')}\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_oauth_groups():\n            created=[]\n            for dt in oauth_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                if dt=='OAuth Provider Settings':\n                    need(doc.skip_authorization in (None,'','Force'),'Unexpected OAuth consent policy')\n                else:\n                    need(not cint(doc.skip_authorization) and not doc.allowed_public_client_origins and\n                         not doc.scopes_supported and not doc.resource_policy_uri and not doc.resource_tos_uri and\n                         not cint(doc.show_social_login_key_as_authorization_server) and\n                         cint(doc.enable_dynamic_client_registration)==1 and\n                         cint(doc.show_auth_server_metadata)==1 and cint(doc.show_protected_resource_metadata)==1,\n                         'Unexpected OAuth installation defaults')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native oauth install metadata settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_oauth_groups()==oauth_groups,'Incomplete oauth install metadata initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in oauth_groups}\n                need(all(sec_snapshot.values()),'Empty oauth install metadata settings')\n                stage='native oauth install metadata settings repeat'\n                need(seed_oauth_groups()==(),'Repeated oauth install metadata save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native oauth install metadata repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in oauth_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native oauth install metadata child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native oauth install metadata protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native oauth install metadata metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native oauth install metadata scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in oauth_records.items()),'OAuth record drift')\n        stage='native oauth install metadata credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_OAUTH_METADATA_PASS',flush=True)\n        stage='native domain metadata settings preflight'\n        # Three pinned native controllers: security contacts, website JS, and\n        # optional geolocation. Never publish content or enable remote lookup.\n        domain_groups=('Domain Settings',)\n        need(all(not frappe.db.get_singles_dict(dt) for dt in domain_groups),\n             'Unexpected domain metadata singleton baseline')\n        sec_children={}\n        for dt in domain_groups:\n            meta=frappe.get_meta(dt)\n            need(meta.issingle,'Unexpected non-single security setting')\n            for df in meta.get_table_fields():\n                sec_children.setdefault(df.options,frappe.get_all(df.options,fields=['*'],order_by='name asc'))\n                need(not frappe.db.count(df.options,{'parenttype':dt,'parent':dt}),\n                     'Unexpected security settings child data')\n        def sec_other_singles():\n            return frappe.db.sql(\"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n                \" WHERE doctype NOT IN (\"+','.join(['%s']*len(domain_groups))+\")\"+\n                \" ORDER BY BINARY doctype,BINARY field,BINARY value\",domain_groups)\n        sec_other=sec_other_singles()\n        domain_records={dt:frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in ('Domain','Role','Module Def','Has Domain')}\n        sec_auth=frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def seed_domain_groups():\n            created=[]\n            for dt in domain_groups:\n                if frappe.db.get_singles_dict(dt):\n                    continue\n                doc=frappe.new_doc(dt)\n                need(not doc.active_domains,'Unexpected active domain configuration')\n                # Native on_update can remove roles and custom fields. The\n                # synthetic metadata-only path is permitted only with no domain hooks.\n                need(not frappe.get_hooks('domains'),'Unexpected domain hooks require dedicated review')\n                doc.flags.ignore_mandatory=True\n                doc.flags.ignore_validate=False\n                doc.save()\n                created.append(dt)\n            return tuple(created)\n        prior_install_flag=frappe.flags.in_install\n        frappe.flags.in_install='frappe'\n        stage='native domain metadata settings save'\n        try:\n            with patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected settings enqueue')), patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected settings email')), patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected external settings request')):\n                need(seed_domain_groups()==domain_groups,'Incomplete domain metadata initialization')\n                frappe.db.commit()\n                sec_snapshot={dt:frappe.db.get_singles_dict(dt) for dt in domain_groups}\n                need(all(sec_snapshot.values()),'Empty domain metadata settings')\n                stage='native domain metadata settings repeat'\n                need(seed_domain_groups()==(),'Repeated domain metadata save')\n                frappe.db.commit()\n        finally:\n            frappe.flags.in_install=prior_install_flag\n        stage='native domain metadata repeat snapshot'\n        need({dt:frappe.db.get_singles_dict(dt) for dt in domain_groups}==sec_snapshot and\n             sec_other_singles()==sec_other,'Singleton drift')\n        stage='native domain metadata child snapshot'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in sec_children.items()),'Security child drift')\n        stage='native domain metadata protected records'\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in nw_before.items()) and nw_series()==nw_series_before and\n             all(frappe.db.count(dt)==0 for dt in tool_tables|set(protected_business)),\n             'Protected record or counter drift')\n        stage='native domain metadata metadata and defaults'\n        need(frappe.get_all('DefaultValue',fields=['*'],order_by='name asc')==global_default_snapshot and\n             frappe.get_all('Currency',fields=['*'],order_by='name asc')==global_currencies and\n             frappe.get_all('Property Setter',fields=['*'],order_by='name asc')==global_props and\n             frappe.get_all('Custom Field',fields=['*'],order_by='name asc')==global_custom and\n             frappe.get_all('DocPerm',fields=['*'],order_by='name asc')==perm_before and\n             frappe.get_all('Has Role',fields=['*'],order_by='name asc')==role_assignments and\n             frappe.db.count('Custom DocPerm')==0 and frappe.db.count('DocShare')==0,\n             'Metadata default or permission drift')\n        stage='native domain metadata scheduler'\n        need(schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,'Scheduler drift')\n        need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in domain_records.items()),'Domain role or module drift')\n        stage='native domain metadata credentials'\n        need(frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==sec_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator',\n             'Authentication drift')\n        print('CCPC_DOMAIN_METADATA_PASS',flush=True)\n        stage='native installed applications preflight'\n        # Use the pinned native version controller; do not fabricate setup completion.\n        from frappe.core.doctype.installed_applications.installed_applications import InstalledApplications\n        stage='native installed applications registry'\n        need(frappe.get_installed_apps(_ensure_on_bench=True)==['frappe','erpnext'],\n             'Unexpected pinned installed app registry')\n        stage='native installed applications metadata and empty baseline'\n        need(frappe.get_meta('Installed Applications').issingle and\n             frappe.get_meta('Installed Application').istable and\n             not frappe.db.get_singles_dict('Installed Applications') and\n             frappe.db.count('Installed Application')==0,\n             'Unexpected installed applications baseline')\n        stage='native installed applications setup precondition'\n        need(not frappe.get_all('Company',limit=1) and\n             not frappe.db.exists('User',{'user_type':'System User',\n                 'name':['not in',['Administrator','Guest']]}) and\n             frappe.db.get_single_value('System Settings','setup_complete') in (None,0,'0'),\n             'Synthetic setup wizard unexpectedly completed')\n        stage='native installed applications version inventory'\n        app_details=frappe.utils.get_installed_apps_info()\n        need(len(app_details)==2 and\n             [a['app_name'] for a in app_details]==['frappe','erpnext'] and\n             all(a.get('version') for a in app_details),\n             'Missing pinned application version information')\n        app_other_singles=frappe.db.sql(\n            \"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype NOT IN ('Installed Applications','System Settings')\"+\n            \" ORDER BY BINARY doctype,BINARY field,BINARY value\")\n        app_other_system={field:value for field,value in\n            frappe.db.get_singles_dict('System Settings').items() if field not in ('setup_complete','modified','modified_by')}\n        app_protected={dt:frappe.get_all(dt,fields=['*'],order_by='name asc')\n            for dt in ('User','Has Role','Role','Module Def','Property Setter',\n                       'Custom Field','DocPerm','DefaultValue','Domain','Has Domain',\n                       'Version','Patch Log')}\n        app_auth=frappe.db.sql(\n            'SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n            ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')\n        def installed_app_counts():\n            return (frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'tabSingles'+chr(96)+' WHERE doctype=%s',('Installed Applications',))[0][0],\n                    frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'tabInstalled Application'+chr(96))[0][0])\n        def seed_installed_apps():\n            counts=installed_app_counts()\n            if counts!=(0,0):\n                need(counts[0]>0 and counts[1]==2,'Partial installed applications state')\n                return False\n            doc=frappe.get_single('Installed Applications')\n            need(isinstance(doc,InstalledApplications),'Unexpected installed applications native controller')\n            prior_install_flag=frappe.flags.in_install\n            frappe.flags.in_install='frappe'\n            try:\n                doc.update_versions()\n            finally:\n                frappe.flags.in_install=prior_install_flag\n            return True\n        stage='native installed applications version synchronization'\n        with (patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected app enqueue')),\n              patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected app email')),\n              patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected app request'))):\n            need(seed_installed_apps(),'Missing native app version initialization')\n            frappe.db.commit()\n            stage='native installed applications persisted counts'\n            counts=installed_app_counts()\n            print('CCPC_APP_COUNTS '+str(counts[0])+' '+str(counts[1]),flush=True)\n            need(counts[0]>0 and counts[1]==2,'Native app initialization did not persist complete records')\n            app_snapshot=frappe.get_all('Installed Application',fields=['*'],order_by='name asc')\n            stage='native installed applications repeat'\n            need(not seed_installed_apps(),'Repeated native installed apps mutation')\n            frappe.db.commit()\n        stage='native installed applications row identity and flags'\n        app_rows=frappe.get_all('Installed Application',\n            fields=['app_name','app_version','git_branch','has_setup_wizard',\n                    'is_setup_complete','parent','parenttype','parentfield','idx'],\n            order_by='idx asc')\n        need(len(app_rows)==2 and\n             [r.app_name for r in app_rows]==[a['app_name'] for a in app_details] and\n             all(r.parent=='Installed Applications' and\n                 r.parenttype=='Installed Applications' and\n                 r.parentfield=='installed_applications' and\n                 r.has_setup_wizard==1 and r.is_setup_complete==0\n                 for r in app_rows),\n             'Incorrect app rows or wizard completion flags')\n        stage='native installed applications version comparison'\n        need(all(r.app_version==(a.get('version') or 'UNVERSIONED') and\n                 r.git_branch==(a.get('branch') or 'UNVERSIONED')\n                 for r,a in zip(app_rows,app_details,strict=True)),\n             'Installed app versions/branches differ from bench')\n        stage='native installed applications repeat snapshot'\n        need(frappe.get_all('Installed Application',fields=['*'],order_by='name asc')==app_snapshot, 'Repeated app rows changed')\n        stage='native installed applications singleton readback'\n        need(frappe.db.get_singles_dict('Installed Applications'),'Missing installed apps singleton')\n        stage='native installed applications persisted setup flag'\n        need(frappe.db.get_single_value('System Settings','setup_complete') in (0,'0'),'Unexpected persisted setup flag')\n        stage='native installed applications computed setup flag'\n        need(not frappe.is_setup_complete(),'Unexpected computed setup flag')\n        stage='native installed applications desktop default'\n        need(frappe.db.get_default('desktop:home_page')=='setup-wizard','Unexpected desktop default')\n        stage='native installed applications other system settings'\n        need({field:value for field,value in frappe.db.get_singles_dict('System Settings').items() if field not in ('setup_complete','modified','modified_by')}==app_other_system,'Unexpected other System Settings state')\n        stage='native installed applications protected records'\n        need(frappe.db.sql(\n            \"SELECT doctype,field,value FROM \"+chr(96)+\"tabSingles\"+chr(96)+\n            \" WHERE doctype NOT IN ('Installed Applications','System Settings')\"+\n            \" ORDER BY BINARY doctype,BINARY field,BINARY value\")==app_other_singles and\n             all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior\n                 for dt,prior in app_protected.items()) and\n             frappe.db.sql('SELECT doctype,name,fieldname,encrypted FROM '+chr(96)+'__Auth'+chr(96)+\n                ' ORDER BY BINARY doctype,BINARY name,BINARY fieldname,encrypted')==app_auth and\n             frappe.db.count('Sessions')==0 and check_password('Administrator',fresh)=='Administrator' and\n             schedule_inventory()==first_jobs and queue_counts()==queue_before and\n             frappe.db.count('Scheduled Job Log')==0,\n             'Installed applications changed protected records or scheduler')\n        print('CCPC_INSTALLED_APPLICATIONS_PASS',flush=True)\n        stage='native notification definitions'\n        from frappe.email.doctype.notification.notification import install_notification_templates\n        need(frappe.db.count('Notification')==0 and frappe.db.count('Notification Recipient')==0,'Nonempty notification target')\n        notification_paths=[Path(frappe.get_app_path('erpnext',module,'notification',name,name+'.json')) for module,name in (('accounts','notification_for_new_fiscal_year'),('manufacturing','material_request_receipt_notification'))]\n        with (patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected notification enqueue')),\n              patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected notification email')),\n              patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected notification request'))):\n            prior_install_flag=frappe.flags.in_install\n            try:\n                frappe.flags.in_install='frappe'\n                install_notification_templates()\n                frappe.flags.in_install='erpnext'\n                for path in notification_paths:\n                    need(import_file_by_path(str(path),ignore_version=True),'Missing native notification import')\n            finally:\n                frappe.flags.in_install=prior_install_flag\n            frappe.db.commit()\n            need(frappe.db.count('Notification')==4 and frappe.db.count('Notification Recipient')==5,'Unexpected native notification counts')\n            notification_snapshot={dt:frappe.get_all(dt,fields=['*'],order_by='name asc') for dt in ('Notification','Notification Recipient')}\n            stage='native notification repeat'\n            install_notification_templates()\n            for path in notification_paths:\n                need(not import_file_by_path(str(path),ignore_version=True),'Repeated notification import')\n            need(all(frappe.get_all(dt,fields=['*'],order_by='name asc')==prior for dt,prior in notification_snapshot.items()),'Repeated notification mutation')\n            need(queue_counts()==queue_before and schedule_inventory()==first_jobs,'Notification queue or schedule changed')\n            frappe.db.commit()\n        print('CCPC_NOTIFICATIONS_PASS',flush=True)\n        stage='native File folders'\n        need(frappe.db.count('File')==0,'Nonempty File target')\n        with (patch.object(frappe,'enqueue',side_effect=RuntimeError('Unexpected folder enqueue')),\n              patch.object(frappe,'sendmail',side_effect=RuntimeError('Unexpected folder email')),\n              patch('requests.sessions.Session.request',side_effect=RuntimeError('Unexpected folder request'))):\n            def ensure_folders():\n                for name,values in (('Home',dict(file_name='Home',is_home_folder=1)),('Home/Attachments',dict(file_name='Attachments',folder='Home',is_attachments_folder=1))):\n                    if not frappe.db.exists('File',name):\n                        doc=frappe.get_doc(dict(doctype='File',is_folder=1,**values)).insert(ignore_permissions=True)\n                        need(doc.name==name,'Unexpected native folder name')\n                need(frappe.db.count('File')==2,'Unexpected folder count')\n                need(all(d.is_folder and not d.file_url for d in frappe.get_all('File',fields=['is_folder','file_url'])),'Unexpected physical file')\n            ensure_folders()\n            frappe.db.commit()\n            folder_snapshot=frappe.get_all('File',fields=['*'],order_by='name asc')\n            ensure_folders()\n            need(frappe.get_all('File',fields=['*'],order_by='name asc')==folder_snapshot,'Repeated folder mutation')\n            need(queue_counts()==queue_before and schedule_inventory()==first_jobs,'Folder queue or schedule changed')\n            frappe.db.commit()\n        print('CCPC_FILE_FOLDERS_PASS',flush=True)\n    except Exception as exc:\n        frame=traceback.extract_tb(exc.__traceback__)[-1]\n        if stage=='native stock settings save':\n            # Emit only fixed reviewed function names, never exception text or paths.\n            allowed={'validate','validate_warehouses','validate_stock_reservation','validate_clean_description_html','validate_serial_and_batch_no_settings','validate_pending_reposts','validate_over_delivery_receipt_allowance','validate_do_not_use_batchwise_valuation','cant_change_valuation_method','validate_auto_insert_price_list_rate_if_missing','_validate_selects','_validate_links','_validate_mandatory','_validate_data_fields','_validate_length','_validate','validate_fieldtype_change','make_property_setter','set_by_naming_series','msgprint','throw','save','_save','insert','run_method','guarded_cleanup_enqueue'}\n            names=[f.name for f in traceback.extract_tb(exc.__traceback__) if f.name in allowed]\n            stage='native stock save '+ ' / '.join(n.replace('_',' ') for n in names[-8:])\n        print('CCPC_BOOTSTRAP_STOP '+stage+' '+type(exc).__name__+' '+str(frame.lineno),flush=True)\n        if isinstance(exc,FileNotFoundError):\n            from pathlib import Path\n            filename=exc.filename\n            category='other or unavailable'\n            if isinstance(filename,str):\n                path=Path(filename).resolve()\n                for label,base in (('private bench logs',Path('../logs')),\n                                   ('private sites',Path('.'))):\n                    if path.is_relative_to(base.resolve()):\n                        category=label\n                        break\n            print('CCPC_BOOTSTRAP_MISSING '+category,flush=True)\n        sys.exit(1)\n    finally:\n        if frappe is not None:\n            frappe.destroy()\nrun()\n"
                # Linux limits each exec argument to roughly 128 KiB.
                # Keep the growing native source in the isolated private tree,
                # not argv, stdin, an environment variable or a published artifact.
                # Preserve -c import resolution and the existing password stdin.
                native_source=code.encode('utf-8')
                compile(native_source,'<native-bootstrap>','exec')
                source_path=private_bench/'native-bootstrap.py'
                with os.fdopen(os.open(source_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as out:
                    out.write(native_source)
                source_digest=hashlib.sha256(native_source).hexdigest()
                loader=("import hashlib, sys\n"
                        "from pathlib import Path\n"
                        "source=Path(sys.argv[1]).read_bytes()\n"
                        "if hashlib.sha256(source).hexdigest()!=sys.argv[2]:\n"
                        "    raise RuntimeError('Native source integrity mismatch')\n"
                        "sys.argv=['-c']\n"
                        "exec(compile(source,'<native-bootstrap>','exec'),"
                        "{'__name__':'__main__','__builtins__':__builtins__})\n")
                try:
                    result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',loader,
                                           str(source_path.resolve()),source_digest],
                        input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=sites,env=child_env,
                        text=True,capture_output=True,timeout=240)
                finally:
                    source_path.unlink()
                # Do not forward arbitrary native stdout/stderr; emit only
                # fixed PASS marker or bounded non-secret stage/class/line.
                lines=[line for line in result.stdout.splitlines()
                       if re.fullmatch(r'CCPC_BOOTSTRAP_START|CCPC_SYSTEM_SETTINGS_PASS|CCPC_BOOTSTRAP_PASS|CCPC_FIXTURES_PASS|CCPC_SCHEDULER_REGISTRATION_PASS|CCPC_SELECTED_SETTINGS_PASS|CCPC_PORTAL_PASS|CCPC_PATCH_INVENTORY_PASS|CCPC_STANDARD_DOCUMENTS_PASS|CCPC_PRINT_DEFINITIONS_PASS|CCPC_DESK_DEFINITIONS_PASS|CCPC_NAVIGATION_PASS|CCPC_CUSTOM_FIELDS_PASS|CCPC_PROPERTY_SUBSET_PASS|CCPC_LETTER_CURRENCY_PASS|CCPC_WEB_TEMPLATE_PASS|CCPC_WEB_FORM_THEME_PASS|CCPC_ONBOARDING_PASS|CCPC_TRADE_SETTINGS_PASS|CCPC_STOCK_SETTINGS_PASS|CCPC_GLOBAL_PROPERTIES_PASS|CCPC_ACCOUNTS_SETTINGS_PASS|CCPC_OPERATIONAL_SINGLES_PASS|CCPC_EMPTY_TOOL_SINGLES_PASS|CCPC_DESK_SINGLES_PASS|CCPC_GLOBAL_DEFAULTS_PASS|CCPC_ADDITIONAL_TOOLS_PASS|CCPC_NAMING_WEBSITE_PASS|CCPC_SECURITY_INTEGRATION_PASS|CCPC_DISABLED_PROVIDER_PASS|CCPC_DISABLED_IDENTITY_PASS|CCPC_WEBSITE_CONFIG_PASS|CCPC_EMPTY_UTILITIES_PASS|CCPC_BOOKING_BANKING_PASS|CCPC_AUTHORIZATION_METADATA_PASS|CCPC_OAUTH_METADATA_PASS|CCPC_DOMAIN_METADATA_PASS|CCPC_INSTALLED_APPLICATIONS_PASS|CCPC_NOTIFICATIONS_PASS|CCPC_PRINT_SETTINGS_PASS|CCPC_BOOTSTRAP_STOP [a-zA-Z0-9 /]+ [A-Za-z0-9_]+ [0-9]+',line)]
                for line in lines:
                    print(line,flush=True)
                for diagnostic in ('private bench logs','private sites','other or unavailable'):
                    if 'CCPC_BOOTSTRAP_MISSING '+diagnostic in result.stdout.splitlines():
                        print('CCPC_BOOTSTRAP_MISSING '+diagnostic,flush=True)
                if result.returncode!=0 or lines!=['CCPC_BOOTSTRAP_START','CCPC_SYSTEM_SETTINGS_PASS','CCPC_BOOTSTRAP_PASS','CCPC_FIXTURES_PASS','CCPC_SCHEDULER_REGISTRATION_PASS','CCPC_SELECTED_SETTINGS_PASS','CCPC_PORTAL_PASS','CCPC_PATCH_INVENTORY_PASS','CCPC_STANDARD_DOCUMENTS_PASS','CCPC_PRINT_DEFINITIONS_PASS','CCPC_DESK_DEFINITIONS_PASS','CCPC_NAVIGATION_PASS','CCPC_PRINT_SETTINGS_PASS','CCPC_CUSTOM_FIELDS_PASS','CCPC_PROPERTY_SUBSET_PASS','CCPC_LETTER_CURRENCY_PASS','CCPC_WEB_TEMPLATE_PASS','CCPC_WEB_FORM_THEME_PASS','CCPC_ONBOARDING_PASS','CCPC_TRADE_SETTINGS_PASS','CCPC_STOCK_SETTINGS_PASS','CCPC_GLOBAL_PROPERTIES_PASS','CCPC_ACCOUNTS_SETTINGS_PASS','CCPC_OPERATIONAL_SINGLES_PASS','CCPC_EMPTY_TOOL_SINGLES_PASS','CCPC_DESK_SINGLES_PASS','CCPC_GLOBAL_DEFAULTS_PASS','CCPC_ADDITIONAL_TOOLS_PASS','CCPC_NAMING_WEBSITE_PASS','CCPC_SECURITY_INTEGRATION_PASS','CCPC_DISABLED_PROVIDER_PASS','CCPC_DISABLED_IDENTITY_PASS','CCPC_WEBSITE_CONFIG_PASS','CCPC_EMPTY_UTILITIES_PASS','CCPC_BOOKING_BANKING_PASS','CCPC_AUTHORIZATION_METADATA_PASS','CCPC_OAUTH_METADATA_PASS','CCPC_DOMAIN_METADATA_PASS','CCPC_INSTALLED_APPLICATIONS_PASS','CCPC_NOTIFICATIONS_PASS']:
                    # Static class-name allowlist only; never relay stderr text,
                    # filenames, exception messages, SQL, config or credentials.
                    known=('ImportError','ModuleNotFoundError','SyntaxError','AttributeError',
                           'TypeError','ValueError','RuntimeError','FileNotFoundError',
                           'PermissionError','OperationalError','InterfaceError',
                           'ValidationError','AuthenticationError','ConnectionError',
                           'KeyError','AssertionError','NameError','OSError')
                    classes=[name for name in known if re.search(
                        r'(?m)^(?:[A-Za-z_][A-Za-z0-9_]*\.)*'+name+r'(?::|$)',
                        result.stderr)]
                    print('Native bootstrap diagnostic: '+json.dumps(dict(
                        returncode=result.returncode,stdout_lines=len(result.stdout.splitlines()),
                        stderr_lines=len(result.stderr.splitlines()),stderr_classes=classes)),
                        flush=True)
                    raise RuntimeError('Native standard-account bootstrap failed')
                declarations=[re.fullmatch(r'CCPC_PATCH_DECLARATIONS ([0-9]{1,5}) ([a-f0-9]{64})',line)
                              for line in result.stdout.splitlines()
                              if line.startswith('CCPC_PATCH_DECLARATIONS ')]
                need(len(declarations)==1 and declarations[0] is not None,
                     'Missing native patch declaration receipt')
                declared_count,declared_hash=declarations[0].groups()
            need(counts(SOURCE)==before and layout(SOURCE)==original,
                 'Native bootstrap changed original source metadata/counts')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabUser'),TARGET)=='2'
                 and sql('SELECT COUNT(*) FROM '+quoted('__Auth'),TARGET)=='1'
                 and sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),TARGET)=='0',
                 'Native bootstrap DB readback differs')
            native_meta=root/'metadata-after-bootstrap.sql'
            export(native_meta,['--no-create-info','--skip-extended-insert','--order-by-primary'],
                   TARGET,METADATA)
            need(meta.read_bytes()==native_meta.read_bytes(),
                 'Native bootstrap changed restored application metadata')
            print('PASS: actual native Administrator/Guest initialization, fresh password accepted, original/wrong password rejected; no copied auth/session data',flush=True)
            # Compare only reviewed functional fields, never source auth,
            # arbitrary configuration, generated names or audit timestamps.
            # The independently installed source is an oracle, not a data donor.
            projections=(
                ('Notification Type','SELECT name,type_name,enabled FROM '+quoted('tabNotification Type')+' ORDER BY BINARY name'),
                ('Incoterm','SELECT name,code,title,description FROM '+quoted('tabIncoterm')+' ORDER BY BINARY name'),
                ('Operation','SELECT name FROM '+quoted('tabOperation')+' ORDER BY BINARY name'),
                ('Role Profile','SELECT name,role_profile FROM '+quoted('tabRole Profile')+' ORDER BY BINARY name'),
                ('Profile role assignments','SELECT parent,role FROM '+quoted('tabHas Role')+
                 " WHERE parenttype='Role Profile' ORDER BY BINARY parent,BINARY role"),
                ('Workflow State','SELECT name,workflow_state_name,icon,style FROM '+quoted('tabWorkflow State')+' ORDER BY BINARY name'),
                ('Workflow Action Master','SELECT name,workflow_action_name FROM '+quoted('tabWorkflow Action Master')+' ORDER BY BINARY name'))
            for label,query in projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native fixture oracle differs: '+label)
                print('PASS: native fixture oracle '+label,flush=True)
            need(sql('SELECT COUNT(*) FROM '+quoted('tabPatch Log'),TARGET)=='0',
                 'Native fixture rehearsal must not mark patches complete')
            print('PASS: native fixture reconstruction and repeat counts; seven functional projections match independent fresh install',flush=True)
            scheduler_query=("SELECT method,frequency,cron_format,stopped,create_log,server_script,scheduler_event FROM "+
                             quoted('tabScheduled Job Type')+" ORDER BY BINARY method,BINARY frequency,BINARY cron_format")
            need(bool(sql(scheduler_query,SOURCE)) and sql(scheduler_query,TARGET)==sql(scheduler_query,SOURCE),
                 'Native scheduler definition oracle differs')
            scheduler_count=sql('SELECT COUNT(*) FROM '+quoted('tabScheduled Job Type'),TARGET)
            need(scheduler_count==str(before['tabScheduled Job Type']),
                 'Scheduler definition count differs')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabScheduled Job Log'),TARGET)=='0',
                 'Unexpected scheduled execution')
            print('PASS: native scheduler definitions match fresh install; count='+scheduler_count+
                  '; repeat values stable, no queued or logged execution',flush=True)
            settings_projections=(
                ('Success Action','SELECT ref_doctype,first_success_message,message,next_actions,action_timeout FROM '+quoted('tabSuccess Action')+' ORDER BY BINARY ref_doctype'),
                ('Pegged Currency Details','SELECT parent,parenttype,parentfield,idx,source_currency,pegged_against,pegged_exchange_rate FROM '+quoted('tabPegged Currency Details')+' ORDER BY BINARY parent,idx'),
                ('Session Default','SELECT parent,parenttype,parentfield,idx,ref_doctype FROM '+quoted('tabSession Default')+' ORDER BY BINARY parent,idx'),
                ('System Settings app_name',"SELECT value FROM "+quoted('tabSingles')+" WHERE doctype='System Settings' AND field='app_name'"))
            for label,query in settings_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native selected settings oracle differs: '+label)
                print('PASS: native selected settings oracle '+label,flush=True)
            print('PASS: selected native settings and four exact functional comparisons; no copied settings or patch rows',flush=True)
            portal_query=("SELECT parent,parenttype,parentfield,idx,title,enabled,route,reference_doctype,role,target FROM "+
                          quoted('tabPortal Menu Item')+" ORDER BY BINARY parent,BINARY parentfield,idx")
            need(bool(sql(portal_query,SOURCE)) and sql(portal_query,TARGET)==sql(portal_query,SOURCE),
                 'Native portal menu oracle differs')
            print('PASS: native portal menu values and ordering match fresh install; repeat stable',flush=True)
            # Read-only comparison: fresh install records historical patches as
            # completed by installer policy, not by running each old patch.
            # Never copy those markers or execute historical patches here.
            patch_table=quoted('tabPatch Log')
            need(sql('SELECT COUNT(*) FROM '+patch_table+' WHERE COALESCE(skipped,0)<>0',SOURCE)=='0',
                 'Fresh install has skipped patches')
            oracle=sql('SELECT HEX(patch) FROM '+patch_table+' ORDER BY BINARY HEX(patch)',SOURCE)
            oracle_lines=oracle.splitlines()
            need(bool(oracle_lines) and all(re.fullmatch(r'[0-9A-F]+',v) for v in oracle_lines),
                 'Invalid fresh-install patch declaration encoding')
            need(str(len(oracle_lines))==declared_count
                 and hashlib.sha256(oracle.encode('ascii')).hexdigest()==declared_hash,
                 'Pinned patch declaration oracle differs')
            need(sql('SELECT COUNT(*) FROM '+patch_table,TARGET)=='0',
                 'Target patch rows must remain absent')
            print('PASS: read-only pinned patch declaration oracle; count='+declared_count+
                  '; no target patch markers or historical execution',flush=True)
            # Hash JSON arrays of selected fields to preserve boundaries and
            # avoid logging code, SQL, or arbitrary multiline document content.
            def functional_projection(table,fields,order,where=''):
                # Validate the explicit functional projection against both
                # physical schemas; DocType layout fields are not SQL columns.
                # Never silently omit missing required functional fields.
                for database in (SOURCE,TARGET):
                    available={row[0] for row in rows(
                        "SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+
                        database+"' AND TABLE_NAME='"+table+"'")}
                    missing=sorted(set(fields)-available)
                    need(not missing,'Required physical projection columns absent: '+table+': '+','.join(missing))
                return ('SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+
                        '),256) FROM '+quoted(table)+where+' ORDER BY '+order)
            standard_projections=(
                ('Page',functional_projection('tabPage',
                 ('name','page_name','module','title','standard','system_page','restrict_to_domain','icon'),'BINARY name')),
                ('Report',functional_projection('tabReport',
                 ('name','report_name','ref_doctype','module','is_standard','report_type','disabled','prepared_report','add_total_row','add_translate_data','disable_prepared_report_automation','query','report_script','javascript','json','reference_report','letter_head','snapshot_report','timeout'),'BINARY name')),
                ('Page/report role assignments',functional_projection('tabHas Role',
                 ('parent','parenttype','parentfield','idx','role'),'BINARY parenttype,BINARY parent,idx'," WHERE parenttype IN ('Page','Report')")),
                ('Report filters',functional_projection('tabReport Filter',
                 ('parent','parenttype','parentfield','idx','label','fieldname','fieldtype','options','mandatory','default','wildcard_filter'),'BINARY parent,idx')),
                ('Report doctype links',functional_projection('tabDoctype To Sync',
                 ('parent','parenttype','parentfield','idx','doc_type'),'BINARY parent,idx')))
            for label,query in standard_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native standard document oracle differs: '+label)
                print('PASS: native standard document oracle '+label,flush=True)
            print('PASS: standard page/report registration and role/filter/link oracle; no report execution',flush=True)
            print_projections=(
                ('Print Format',functional_projection('tabPrint Format',
                 ('name','doc_type','module','disabled','standard','custom_format',
                  'print_format_type','raw_printing','html','raw_commands','align_labels_right',
                  'show_section_headings','line_breaks','default_print_language','font','css',
                  'format_data','print_format_builder','absolute_value','print_format_builder_beta',
                  'margin_top','margin_bottom','margin_left','margin_right','font_size',
                  'page_number','pdf_generator','print_format_for','report'),'BINARY name')),
                ('Print Style',functional_projection('tabPrint Style',
                 ('name','print_style_name','disabled','standard','css','preview'),'BINARY name')))
            for label,query in print_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native print definition oracle differs: '+label)
                print('PASS: native print definition oracle '+label,flush=True)
            print('PASS: standard print format/style registration, repeat skips and exact functional hashes; no print rendering',flush=True)
            desk_specs=(
                ('Dashboard Chart Source',('name','source_name','module','timeseries')),
                ('Dashboard Chart',('name','chart_name','chart_type','source','document_type',
                 'based_on','value_based_on','timespan','time_interval','timeseries','filters_json',
                 'type','color','group_by_based_on','group_by_type','aggregate_function_based_on',
                 'number_of_groups','from_date','to_date','x_field','report_name','custom_options',
                 'is_public','heatmap_year','is_standard','module','dynamic_filters_json',
                 'use_report_chart','parent_document_type','currency','show_values_over_chart')),
                ('Number Card',('name','document_type','function','aggregate_function_based_on',
                 'filters_json','label','color','is_public','show_percentage_stats','stats_time_interval',
                 'is_standard','module','dynamic_filters_json','type','report_name','report_field',
                 'method','filters_config','report_function','parent_document_type','currency',
                 'background_color','show_full_number')),
                ('Dashboard',('name','dashboard_name','is_default','chart_options','is_standard','module')),
                ('Workspace',('name','label','restrict_to_domain','module','for_user','hide_custom',
                 'icon','public','title','parent_page','content','sequence_id','is_hidden',
                 'indicator_color','app','type','link_type','link_to','external_link')))
            desk_child_specs=(
                ('Dashboard Chart Field',('y_field','color')),
                ('Dashboard Chart Link',('chart','width')),
                ('Number Card Link',('card',)),
                ('Workspace Chart',('chart_name','label')),
                ('Workspace Link',('type','label','icon','hidden','link_type','link_to',
                 'dependencies','only_for','onboard','is_query_report','link_count','description',
                 'report_ref_doctype')),
                ('Workspace Number Card',('number_card_name','label')),
                ('Workspace Shortcut',('type','link_to','doc_view','label','icon','restrict_to_domain',
                 'stats_filter','color','format','url','kanban_board','report_ref_doctype')),
                ('Workspace Quick List',('document_type','label','quick_list_filter')),
                ('Workspace Custom Block',('custom_block_name','label')))
            desk_projections=[(dt,functional_projection('tab'+dt,fields,'BINARY name'))
                              for dt,fields in desk_specs]
            desk_projections.extend((dt,functional_projection('tab'+dt,
                 ('parent','parenttype','parentfield','idx')+fields,
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx'))
                 for dt,fields in desk_child_specs)
            desk_projections.append(('Desk role assignments',functional_projection('tabHas Role',
                 ('parent','parenttype','parentfield','idx','role'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx',
                 " WHERE parenttype IN ('Dashboard Chart Source','Dashboard Chart','Number Card','Dashboard','Workspace')")))
            for label,query in desk_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(actual==expected,'Native desk definition oracle differs: '+label)
                print('PASS: native desk definition oracle '+label,flush=True)
            print('PASS: native desk definitions, child links and role oracle; no chart calculation or report execution',flush=True)
            nav_projections=(
                ('Desktop Icon',functional_projection('tabDesktop Icon',
                 ('name','label','standard','link','icon','idx','logo_url','icon_type','app',
                  'link_to','parent_icon','hidden','link_type','sidebar','icon_image',
                  'restrict_removal','bg_color'),'BINARY name')),
                ('Workspace Sidebar',functional_projection('tabWorkspace Sidebar',
                 ('name','title','header_icon','app','for_user','module','standard','module_onboarding'),
                 'BINARY name')),
                ('Workspace Sidebar Item',functional_projection('tabWorkspace Sidebar Item',
                 ('parent','parenttype','parentfield','idx','type','label','link_type','link_to',
                  'icon','child','indent','collapsible','keep_closed','url','show_arrow',
                  'filters','route_options','navigate_to_tab'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Navigation role assignments',functional_projection('tabHas Role',
                 ('parent','parenttype','parentfield','idx','role'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx',
                 " WHERE parenttype IN ('Desktop Icon','Workspace Sidebar')")))
            for label,query in nav_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(actual==expected,'Native navigation oracle differs: '+label)
                print('PASS: native navigation oracle '+label,flush=True)
            print('PASS: native navigation definitions, generated app icon, child order and roles',flush=True)
            custom_projections=(
                ('Permission Type',functional_projection('tabPermission Type',
                 ('name','doc_type','perm_type'),'BINARY name')),
                ('Custom Field',functional_projection('tabCustom Field',
                 ('name','dt','label','fieldname','insert_after','fieldtype','precision','options',
                  'fetch_from','fetch_if_empty','collapsible','collapsible_depends_on','default',
                  'depends_on','description','permlevel','width','columns','reqd','unique',
                  'is_virtual','read_only','ignore_user_permissions','hidden','print_hide',
                  'print_hide_if_no_value','print_width','alignment','no_copy','allow_on_submit',
                  'in_list_view','in_standard_filter','in_global_search','bold','report_hide',
                  'search_index','ignore_xss_filter','translatable','length','mandatory_depends_on',
                  'read_only_depends_on','allow_in_quick_entry','allow_bulk_edit','in_preview',
                  'hide_seconds','hide_days','hide_border','non_negative','module',
                  'is_system_generated','sort_options','link_filters','show_dashboard',
                  'placeholder','button_color','set_only_once','mask'),'BINARY name')),
                ('Navbar Item',functional_projection('tabNavbar Item',
                 ('parent','parenttype','parentfield','idx','item_label','item_type','hidden',
                  'is_standard','route','action','condition','icon'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx')))
            for label,query in custom_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native customization oracle differs: '+label)
                print('PASS: native customization oracle '+label,flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native custom field schema differs from fresh installation')
            print('PASS: native permission type, custom fields and navbar; exact physical schema and preserved grants',flush=True)
            property_fields=('name','doc_type','doctype_or_field','field_name','row_name',
                             'property','property_type','value','default_value','module',
                             'is_system_generated')
            property_specs=(
                ('Print defaults'," WHERE property='default_print_format'"),
                ('Accounting visibility'," WHERE property='hidden' AND field_name IN "
                 "('accounting_dimensions_section','additional_discount_section',"
                 "'discount_and_margin','subscription_section','loyalty_points_redemption')"))
            for label,where in property_specs:
                query=functional_projection('tabProperty Setter',property_fields,'BINARY name',where)
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native selected property oracle differs: '+label)
                print('PASS: native selected property oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native selected property schema differs from fresh installation')
            print('PASS: native selected print defaults and accounting visibility; no broad settings save',flush=True)
            letter_currency_projections=(
                ('Letter Head',functional_projection('tabLetter Head',
                 ('name','letter_head_name','source','footer_source','disabled','is_default',
                  'image','image_height','image_width','align','content','footer',
                  'footer_image','footer_image_height','footer_image_width','footer_align',
                  'header_script','footer_script'),'BINARY name')),
                ('Letter Head defaults',functional_projection('tabDefaultValue',
                 ('parent','parenttype','defkey','defvalue'),'BINARY parent,BINARY parenttype,BINARY defkey,BINARY defvalue',
                 " WHERE defkey IN ('letter_head','default_letter_head_content')")),
                ('Currency exchange settings',functional_projection('tabSingles',
                 ('doctype','field','value'),'BINARY field,BINARY value',
                 " WHERE doctype='Currency Exchange Settings' AND field NOT IN ('creation','modified')")),
                ('Currency request parameters',functional_projection('tabCurrency Exchange Settings Details',
                 ('parent','parenttype','parentfield','idx','key','value'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Currency response keys',functional_projection('tabCurrency Exchange Settings Result',
                 ('parent','parenttype','parentfield','idx','key'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx')))
            # Single documents persist audit timestamps alongside settings.
            # Independent installations must generate their own timestamps;
            # keep exact field presence/multiplicity and validate their shape.
            audit_query=("SELECT field,value FROM "+quoted('tabSingles')+
                         " WHERE doctype='Currency Exchange Settings' AND field IN ('creation','modified')"
                         " ORDER BY BINARY field")
            audit_shape=[]
            for database in (SOURCE,TARGET):
                audit=[tuple(line.split('\t')) for line in sql(audit_query,database).splitlines()]
                need(len(audit)==len({row[0] for row in audit}) and
                     any(row[0]=='modified' and row[1]!='NULL' for row in audit),
                     'Missing or duplicate currency audit timestamp')
                from datetime import datetime
                for field,value in audit:
                    need(field in ('creation','modified'),'Unexpected currency audit field')
                    if value=='NULL':
                        need(field=='creation','Null currency modification timestamp')
                    else:
                        need(bool(re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(\.\d{1,6})?',value)),
                             'Invalid currency audit timestamp format')
                        datetime.fromisoformat(value)
                audit_shape.append([(field,value=='NULL') for field,value in audit])
            need(audit_shape[0]==audit_shape[1],'Currency audit field presence differs')
            print('PASS: native currency audit timestamp shape and field presence',flush=True)
            for label,query in letter_currency_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                if label=='Currency exchange settings' and expected!=actual:
                    # Report only known schema field names, not values or hashes.
                    from collections import defaultdict
                    def per_field(database):
                        result=defaultdict(list)
                        query=("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+quoted('tabSingles')+
                               " WHERE doctype='Currency Exchange Settings' AND field NOT IN ('creation','modified')"
                               " ORDER BY BINARY field,2")
                        for line in sql(query,database).splitlines():
                            field,digest=line.split('\t')
                            result[field].append(digest)
                        return result
                    left,right=per_field(SOURCE),per_field(TARGET)
                    differing={field for field in set(left)|set(right) if left[field]!=right[field]}
                    reviewed={'name','owner','modified_by','docstatus','idx','disabled',
                              'service_provider','api_endpoint','use_http','access_key','url','_user_tags',
                              '_comments','_assign','_liked_by'}
                    print('Currency settings mismatch fields: '+json.dumps(dict(
                        known=sorted(differing & reviewed),unknown_count=len(differing-reviewed))),flush=True)
                need(bool(expected) and actual==expected,'Native letterhead currency oracle differs: '+label)
                print('PASS: native letterhead currency oracle '+label,flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native letterhead currency schema differs from fresh installation')
            print('PASS: native letterheads and exchange configuration; no rendering or external request',flush=True)
            web_template_projections=(
                ('Web Template',functional_projection('tabWeb Template',
                 ('name','type','standard','module','template'),'BINARY name')),
                ('Web Template Field',functional_projection('tabWeb Template Field',
                 ('parent','parenttype','parentfield','idx','label','fieldname','fieldtype',
                  'reqd','options','default'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')))
            for label,query in web_template_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native web template oracle differs: '+label)
                print('PASS: native web template oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native web template schema differs from fresh installation')
            print('PASS: native website template registration and source lookup; no rendering or publication',flush=True)
            web_form_theme_projections=(
                ('Website Theme',functional_projection('tabWebsite Theme',
                 ('name','theme','module','custom','theme_scss','theme_url','js','google_font','font_size',
                  'primary_color','text_color','dark_color','background_color','custom_scss','light_color',
                  'font_properties','button_rounded_corners','button_shadows','button_gradients','custom_overrides'),
                 'BINARY name')),
                ('Website Theme Ignore App',functional_projection('tabWebsite Theme Ignore App',
                 ('parent','parenttype','parentfield','idx','app'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Web Form',functional_projection('tabWeb Form',
                 ('name','title','route','doc_type','module','is_standard','published','login_required',
                  'allow_edit','allow_multiple','allow_delete','allow_print','print_format','allow_comments',
                  'show_attachments','allow_incomplete','introduction_text','max_attachment_size','client_script',
                  'button_label','success_message','success_url','show_sidebar','breadcrumbs','custom_css',
                  'apply_document_permissions','show_list','list_title','website_sidebar','success_title',
                  'banner_image','meta_title','meta_description','meta_image','anonymous','condition_json',
                  'hide_navbar','hide_footer','allowed_embedding_domains','key_required'),'BINARY name')),
                ('Web Form Field',functional_projection('tabWeb Form Field',
                 ('parent','parenttype','parentfield','idx','fieldname','fieldtype','label',
                  'allow_read_on_all_link_options','reqd','depends_on','read_only','show_in_filter','hidden',
                  'options','max_length','max_value','description','default','mandatory_depends_on',
                  'read_only_depends_on','precision','placeholder'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Web Form List Column',functional_projection('tabWeb Form List Column',
                 ('parent','parenttype','parentfield','idx','fieldname','label','fieldtype','options'),
                 'BINARY parent,BINARY parenttype,BINARY parentfield,idx')))
            for label,query in web_form_theme_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(actual==expected,'Native website form theme oracle differs: '+label)
                print('PASS: native website form theme oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native website form theme schema differs from fresh installation')
            print('PASS: native website form and standard theme definitions; no route access or rendering',flush=True)
            onboarding_projections=(
                ('Form Tour',functional_projection('tabForm Tour',
                 ('name','reference_doctype','title','save_on_complete','is_standard','module','first_document',
                  'include_name_field','ui_tour','page_route','dashboard_name','view_name','workspace_name',
                  'page_name','list_name','report_name','track_steps','new_document_form'),'BINARY name')),
                ('Form Tour Step',functional_projection('tabForm Tour Step',
                 ('parent','parenttype','parentfield','idx','title','description','fieldname','label',
                  'position','next_step_condition','has_next_condition','fieldtype','is_table_field',
                  'child_doctype','parent_fieldname','ui_tour','element_selector','parent_element_selector',
                  'next_form_tour','hide_buttons','next_on_click','popover_element','offset_x','offset_y',
                  'modal_trigger','ondemand_description'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Onboarding Step',functional_projection('tabOnboarding Step',
                 ('name','is_complete','title','action','reference_document','reference_report','video_url',
                  'report_type','is_skipped','field','value_to_validate','report_description','report_reference_doctype',
                  'is_single','path','callback_title','callback_message','validate_action','show_full_form',
                  'description','intro_video_url','action_label','show_form_tour','form_tour','route_options'),
                 'BINARY name')),
                ('Module Onboarding',functional_projection('tabModule Onboarding',
                 ('name','title','module','is_complete'),'BINARY name')),
                ('Onboarding Permission',functional_projection('tabOnboarding Permission',
                 ('parent','parenttype','parentfield','idx','role'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')),
                ('Onboarding Step Map',functional_projection('tabOnboarding Step Map',
                 ('parent','parenttype','parentfield','idx','step'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx')))
            for label,query in onboarding_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected,'Native onboarding oracle differs: '+label)
                print('PASS: native onboarding oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native onboarding schema differs from fresh installation')
            print('PASS: native onboarding definitions; no onboarding actions or completion',flush=True)
            trade_scope=(" WHERE (doc_type IN ('Supplier','Customer') AND field_name='naming_series' AND property IN ('hidden','reqd'))"
                         " OR (doc_type IN ('Sales Order','Sales Invoice','Delivery Note') AND field_name='tax_id' AND property IN ('hidden','print_hide'))"
                         " OR (doc_type='Packed Item' AND field_name='rate' AND property='read_only')"
                         " OR (doc_type='Sales Invoice Item' AND field_name='discount_account' AND property IN ('hidden','mandatory_depends_on'))"
                         " OR (doc_type='Sales Invoice' AND field_name='additional_discount_account' AND property IN ('hidden','mandatory_depends_on'))" 
                         " OR (doc_type='Sales Invoice' AND field_name IN ('commission_section','sales_team_section') AND property='hidden')"
                         " OR (doc_type IN ('Lead','Quotation','POS Invoice','POS Profile','Opportunity','Sales Order','Sales Invoice','Delivery Note') AND field_name='utm_analytics_section' AND property='hidden')")
            trade_projections=(
                ('Trade properties',functional_projection('tabProperty Setter',property_fields,'BINARY name',trade_scope),25),
                ('Trade Singles',functional_projection('tabSingles',('doctype','field','value'),
                 'BINARY doctype,BINARY field,BINARY value',
                 " WHERE doctype IN ('Buying Settings','Selling Settings') AND field NOT IN ('creation','modified')"),None),
                ('Trade generated defaults',functional_projection('tabDefaultValue',
                 ('parent','parenttype','defkey','defvalue'),'BINARY parent,BINARY parenttype,BINARY defkey,BINARY defvalue',
                 " WHERE defkey IN ('supplier_group','supp_master_name','maintain_same_rate','buying_price_list',"
                 "'cust_master_name','customer_group','territory','maintain_same_sales_rate','editable_price_list_rate','selling_price_list')"),None))
            for label,query,count in trade_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected and
                     (count is None or len(expected.splitlines())==count),'Native trade settings oracle differs: '+label)
                print('PASS: native trade settings oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            stock_scope=(" WHERE (doc_type='Item' AND field_name IN ('item_code','naming_series') AND property IN ('hidden','reqd'))"
                         " OR (field_name IN ('barcode','barcodes','scan_barcode') AND property='hidden')")
            stock_projections=(
                ('Stock properties',functional_projection('tabProperty Setter',property_fields,'BINARY name',stock_scope),25),
                ('Stock Singles',functional_projection('tabSingles',('doctype','field','value'),
                 'BINARY doctype,BINARY field,BINARY value',
                 " WHERE doctype='Stock Settings' AND field NOT IN ('creation','modified')"),None),
                ('Stock generated defaults',functional_projection('tabDefaultValue',
                 ('parent','parenttype','defkey','defvalue'),'BINARY parent,BINARY parenttype,BINARY defkey,BINARY defvalue',
                 " WHERE defkey IN ('item_naming_by','item_group','stock_uom','allow_negative_stock','default_warehouse',"
                 "'set_qty_in_transactions_based_on_serial_no_input','use_serial_batch_fields','enable_serial_and_batch_no_for_item',"
                 "'set_serial_and_batch_bundle_naming_based_on_naming_series')"),None))
            for label,query,count in stock_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                if actual!=expected and label=='Stock Singles':
                    # Report field identifiers and row multiplicities only.
                    # Keep values and hashes private, and retain exact oracle.
                    from collections import Counter
                    def stock_field_fingerprints(database):
                        result={}
                        for row in rows("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+
                                        quoted(database)+"."+quoted('tabSingles')+
                                        " WHERE doctype='Stock Settings' AND field NOT IN ('creation','modified')"):
                            field,digest=row
                            need(bool(re.fullmatch(r'[a-zA-Z0-9_]{1,140}',field)),
                                 'Unexpected stock field identifier')
                            result.setdefault(field,Counter())[digest]+=1
                        return result
                    left=stock_field_fingerprints(SOURCE)
                    right=stock_field_fingerprints(TARGET)
                    differences=[(field,sum(left.get(field,{}).values()),sum(right.get(field,{}).values()))
                                 for field in sorted(left.keys()|right.keys())
                                 if left.get(field)!=right.get(field)]
                    print('Stock Singles differing fields: '+json.dumps(differences),flush=True)
                need(bool(expected) and actual==expected and
                     (count is None or len(expected.splitlines())==count),'Native stock settings oracle differs: '+label)
                print('PASS: native stock settings oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            global_property_scope=(" WHERE doc_type IN ('Quotation','Sales Order','Sales Invoice','Delivery Note',"
                "'Supplier Quotation','Purchase Order','Purchase Invoice','Purchase Receipt') AND "
                "((field_name IN ('base_rounded_total','rounded_total','in_words') AND property IN ('hidden','print_hide'))"
                " OR (field_name='disable_rounded_total' AND property='default'))")
            for label,scope,count in (('Global properties',global_property_scope,56),('All properties','',181)):
                query=functional_projection('tabProperty Setter',property_fields,'BINARY name',scope)
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(len(expected.splitlines())==count and actual==expected,
                     'Native global property oracle differs: '+label)
                print('PASS: native global property oracle '+label+' rows='+str(count),flush=True)
            account_projections=(
                ('Accounts Singles',functional_projection('tabSingles',('doctype','field','value'),
                 'BINARY doctype,BINARY field,BINARY value',
                 " WHERE doctype='Accounts Settings' AND field NOT IN ('creation','modified')"),None),
                ('Repost allowed types',functional_projection('tabRepost Allowed Types',
                 ('parent','parenttype','parentfield','idx','document_type'),'BINARY parent,BINARY parenttype,BINARY parentfield,idx'),5))
            for label,query,count in account_projections:
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(bool(expected) and actual==expected and
                     (count is None or len(expected.splitlines())==count),'Native accounts settings oracle differs: '+label)
                print('PASS: native accounts settings oracle '+label+' rows='+str(len(expected.splitlines())),flush=True)
            operational_counts={'Manufacturing Settings':24,'Projects Settings':9,
                'Delivery Settings':9,'POS Settings':7,'Subscription Settings':8,
                'Item Variant Settings':8,'Stock Reposting Settings':16}
            for dt,count in operational_counts.items():
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(len(expected.splitlines())==count and actual==expected,
                     'Native operational singleton oracle differs: '+dt)
                print('PASS: native operational singleton oracle '+dt+' rows='+str(count),flush=True)
            empty_tool_counts={'BOM Update Tool':7,'Bank Clearance':12,
                'Bank Reconciliation Tool':15,'Bisect Accounting Statements':15,
                'Chart of Accounts Importer':7,'Opening Invoice Creation Tool':10}
            for dt,count in empty_tool_counts.items():
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(len(expected.splitlines())==count and actual==expected,
                     'Native empty tool singleton oracle differs: '+dt)
                print('PASS: native empty tool singleton oracle '+dt+' rows='+str(count),flush=True)
            desk_single_counts={'Audit Trail':9,'Data Export':8,'Desktop Settings':6,
                'Global Search Settings':5,'Log Settings':5,'Role Permission for Page and Report':9,
                'Quick Stock Balance':13,'Support Settings':19}
            for dt,count in desk_single_counts.items():
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                actual=sql(query,TARGET)
                need(len(expected.splitlines())==count and actual==expected,
                     'Native desk singleton oracle differs: '+dt)
                print('PASS: native desk singleton oracle '+dt+' rows='+str(count),flush=True)
            # Report only structural field/property categories from the
            # synthetic oracle; do not copy remaining values or patch rows.
            inventory=sql("SELECT s.property,COALESCE(s.field_name,''),COUNT(*) FROM "+
                          quoted(SOURCE)+"."+quoted('tabProperty Setter')+" s LEFT JOIN "+
                          quoted(TARGET)+"."+quoted('tabProperty Setter')+" t ON s.name=t.name"
                          " WHERE t.name IS NULL GROUP BY s.property,s.field_name ORDER BY s.property,s.field_name")
            need(sum(int(line.rsplit('\t',1)[1]) for line in inventory.splitlines())==0,
                 'Remaining property inventory differs')
            print('Remaining property categories: '+json.dumps(inventory.splitlines()),flush=True)
            # Report structural residuals only. Counts are not content acceptance.
            # The source is the untouched disposable install, never a data donor.
            residual_source=counts(SOURCE)
            residual_target=counts(TARGET)
            need(residual_source==before, 'Source counts changed during reconstruction')
            # Freeze the known residual boundary before any reuse work. This
            # is a quarantine gate, not permission to publish or restore a baseline.
            residual_expected={'tabDeleted Document':(11,0),
                
                'tabPatch Log':(771,0)}
            residual_actual={name:(residual_source[name],residual_target[name])
                for name in names if residual_source[name]!=residual_target[name]}
            need(residual_actual==residual_expected,'Unreviewed residual table inventory')
            print('PASS: exact two-table residual quarantine boundary',flush=True)
            print('Residual table counts: '+json.dumps(
                [(name,residual_source[name],residual_target[name]) for name in sorted(names)
                 if residual_source[name]!=residual_target[name]]),flush=True)
            # Compare physical column and index definitions independently of row counts.
            column_projection="SELECT TABLE_NAME,COLUMN_NAME,ORDINAL_POSITION,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<NULL>'),EXTRA,COALESCE(COLLATION_NAME,'') FROM information_schema.COLUMNS WHERE TABLE_SCHEMA="
            index_projection="SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COALESCE(COLUMN_NAME,''),COALESCE(SUB_PART,0),INDEX_TYPE FROM information_schema.STATISTICS WHERE TABLE_SCHEMA="
            for label,projection,ordering in (('columns',column_projection,'TABLE_NAME,ORDINAL_POSITION'),('indexes',index_projection,'TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX')):
                left=rows(projection+"'"+SOURCE+"' ORDER BY "+ordering)
                right=rows(projection+"'"+TARGET+"' ORDER BY "+ordering)
                need(bool(left) and left==right,'Fresh-install physical schema differs: '+label)
                print('PASS: independent physical schema '+label+' rows='+str(len(left)),flush=True)
            # Diagnose functional row differences without exporting values or hashes.
            # Audit fields are excluded; identity-dependent tables remain subject to review.
            mismatched=[]
            compared=0
            for table in sorted(names):
                if not residual_source[table] or residual_source[table]!=residual_target[table]:
                    continue
                fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION") if row[0] not in ('creation','modified')]
                need(bool(fields),'Empty functional row projection')
                query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                if sql(query,SOURCE)!=sql(query,TARGET):
                    mismatched.append(table)
                compared+=1
            print('Functional row inventory tables compared='+str(compared),flush=True)
            print('Functional row inventory differing tables='+json.dumps(mismatched),flush=True)
            # Separate generated child identifiers from functional differences.
            # Never normalize authentication records or unrelated parent identifiers.
            child_tables={row[0] for row in rows("SELECT CONCAT('tab',name) FROM "+quoted(SOURCE)+"."+quoted('tabDocType')+" WHERE istable=1")}
            normalized_matches=[]
            remaining=[]
            for table in mismatched:
                if table not in child_tables:
                    remaining.append(table)
                    continue
                fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION") if row[0] not in ('name','creation','modified')]
                need({'parent','parenttype','parentfield','idx'}.issubset(fields),'Child linkage missing')
                query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                if sql(query,SOURCE)==sql(query,TARGET):
                    normalized_matches.append(table)
                else:
                    remaining.append(table)
            print('Child identifier-only differences='+json.dumps(normalized_matches),flush=True)
            print('Remaining functional diagnostic differences='+json.dumps(remaining),flush=True)
            # Freeze the reviewed equivalence boundary before migration provenance.
            need(compared==74,'Unexpected equal-count populated table inventory')
            need(set(remaining).issubset({'__Auth','tabHas Role','tabInstalled Application','tabScheduled Job Type','tabSingles'}),'Unreviewed functional table difference')
            need(len(set(normalized_matches))==len(normalized_matches),'Duplicate normalized table classification')
            print('PASS: reviewed functional difference boundary',flush=True)

            # Compare individual column multisets for the remaining non-secret tables.
            # This is diagnostic only: independent column equality is not row equality.
            for table in ('tabHas Role','tabInstalled Application','tabScheduled Job Type'):
                fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION") if row[0] not in ('creation','modified')]
                different=[]
                for field in fields:
                    query='SELECT SHA2(JSON_ARRAY('+quoted(field)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                    if sql(query,SOURCE)!=sql(query,TARGET):
                        different.append(field)
                print('Residual column diagnostic '+table+' '+json.dumps(different),flush=True)


            # Verify whole-row equivalence, not merely independent column multisets.
            # Branch labels are provenance metadata; exact source pins are checked separately.
            residual_row_failures=[]
            for table,excluded in (('tabHas Role',('name',)),('tabScheduled Job Type',('name',)),('tabInstalled Application',('name','git_branch'))):
                fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION") if row[0] not in ('creation','modified')+excluded]
                need(bool(fields),'Empty residual functional projection')
                query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                from collections import Counter
                if table=='tabHas Role':
                    # Native setup wizard appends roles from a Python set, so User
                    # role order is not deterministic across independent processes.
                    # Preserve exact order for every other parent type.
                    user_fields=[field for field in fields if field!='idx']
                    user_query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in user_fields)+'),256) FROM '+quoted(table)+" WHERE parenttype='User' ORDER BY 1"
                    other_query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+" WHERE parenttype<>'User' ORDER BY 1"
                    need(sql(user_query,SOURCE)==sql(user_query,TARGET),'User role membership differs')
                    need(sql(other_query,SOURCE)==sql(other_query,TARGET),'Non-user role ordering differs')
                    for database in (SOURCE,TARGET):
                        need(sql("SELECT COUNT(*) FROM (SELECT parent,parenttype,parentfield FROM "+quoted(table)+" WHERE parenttype='User' GROUP BY parent,parenttype,parentfield HAVING MIN(idx)<>1 OR MAX(idx)<>COUNT(*) OR COUNT(DISTINCT idx)<>COUNT(*)) AS invalid_order",database)=='0','Invalid user role sequence')
                    print('PASS: native unordered User role membership and contiguous ordering; exact non-user roles',flush=True)
                    continue
                source_rows=Counter(sql(query,SOURCE).splitlines())
                target_rows=Counter(sql(query,TARGET).splitlines())
                if source_rows==target_rows:
                    print('PASS: residual whole-row oracle '+table,flush=True)
                else:
                    print('Residual whole-row mismatch '+table+' missing='+str(sum((source_rows-target_rows).values()))+' extra='+str(sum((target_rows-source_rows).values())),flush=True)
                    if table=='tabHas Role':
                        # Identify affected parent types without exposing role or parent names.
                        role_groups="SELECT DISTINCT parenttype FROM "+quoted('tabHas Role')+" ORDER BY BINARY parenttype"
                        for parenttype in sql(role_groups,SOURCE).splitlines():
                            need(bool(re.fullmatch(r'[A-Za-z0-9_ -]{1,140}',parenttype)),'Unexpected role parent type')
                            where=" WHERE parenttype='"+parenttype+"'"
                            group_query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+where+' ORDER BY 1'
                            group_left=Counter(sql(group_query,SOURCE).splitlines())
                            group_right=Counter(sql(group_query,TARGET).splitlines())
                            if group_left!=group_right:
                                print('Role ordering parent type '+parenttype+' missing='+str(sum((group_left-group_right).values()))+' extra='+str(sum((group_right-group_left).values())),flush=True)
                        for omit in ('idx','owner','modified_by','docstatus'):
                            if omit not in fields:
                                continue
                            diagnostic_fields=[field for field in fields if field!=omit]
                            diagnostic_query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in diagnostic_fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            print('Role diagnostic excluding '+omit+' equal='+str(sql(diagnostic_query,SOURCE)==sql(diagnostic_query,TARGET)),flush=True)
                    residual_row_failures.append(table)
            need(not residual_row_failures,'Residual whole-row oracle differences: '+','.join(residual_row_failures))
            # Preserve the patch quarantine until a separate fresh-install equivalence gate.
            need(sql('SELECT COUNT(*) FROM '+quoted('tabPatch Log'),TARGET)=='0',
                 'Patch quarantine must remain intact')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabPatch Log')+' WHERE COALESCE(skipped,0)<>0',SOURCE)=='0',
                 'Unexpected skipped source patches')
            print('PASS: patch quarantine and source skipped-state verified',flush=True)
            # Recheck provenance after all functional reconstruction, without
            # registering completion markers or executing historical patches.
            final_patch_oracle=sql('SELECT HEX(patch) FROM '+quoted('tabPatch Log')+' ORDER BY BINARY HEX(patch)',SOURCE)
            need(final_patch_oracle==oracle,'Source patch provenance changed during reconstruction')
            need(len(set(final_patch_oracle.splitlines()))==int(declared_count)==771,'Unexpected final patch declaration multiplicity')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabDeleted Document'),TARGET)=='0','Historical deleted documents must remain excluded')
            print('PASS: final pinned migration provenance and deleted history exclusion',flush=True)

            # Classify the remaining File rows without exposing names or paths.
            file_inventory=rows("SELECT is_folder,COUNT(*),SUM(CASE WHEN COALESCE(file_url,'')='' THEN 1 ELSE 0 END) FROM "+quoted(SOURCE)+"."+quoted('tabFile')+" GROUP BY is_folder ORDER BY is_folder")
            need(sum(int(row[1]) for row in file_inventory)==2,'Unexpected source File inventory')
            print('PASS: source File folder and empty URL counts '+json.dumps(file_inventory),flush=True)
            # Patch history is evidence, not seed data. Inspect counts only.
            patch_inventory=rows("SELECT COUNT(*),COUNT(DISTINCT patch) FROM "+quoted(SOURCE)+"."+quoted('tabPatch Log'))
            print('Source patch history total and distinct counts '+json.dumps(patch_inventory),flush=True)
            # Compare singleton field/value multiplicities privately; omit only
            # audit timestamps. Never emit values, hashes or arbitrary field names.
            single_query=("SELECT doctype,field,SHA2(JSON_ARRAY(value),256) FROM "+
                          quoted('tabSingles')+
                          " WHERE field NOT IN ('creation','modified')"
                          " ORDER BY BINARY doctype,BINARY field,3")
            from collections import Counter, defaultdict
            declared_singles={name for name, in rows(
                "SELECT name FROM "+quoted(SOURCE)+"."+quoted('tabDocType')+
                " WHERE issingle=1")}
            def singleton_inventory(database):
                result=defaultdict(Counter)
                for line in sql(single_query,database).splitlines():
                    doctype,field,digest=line.split('\t')
                    need(doctype in declared_singles and
                         bool(re.fullmatch(r'[A-Za-z0-9_]{1,140}',field)) and
                         bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                         'Unexpected singleton structural inventory')
                    result[doctype][(field,digest)]+=1
                return result
            left,right=singleton_inventory(SOURCE),singleton_inventory(TARGET)
            print('Residual singleton groups: '+json.dumps(
                [(doctype,sum(left[doctype].values()),sum(right[doctype].values()),
                  sum((left[doctype]-right[doctype]).values()),
                  sum((right[doctype]-left[doctype]).values()))
                 for doctype in sorted(left.keys()|right.keys())
                 if left[doctype]!=right[doctype]]),flush=True)
            # Counts distinguish missing/extra rows even when group totals match.
            # Defaults may include identity-dependent keys; do not expose them.
            default_query=("SELECT SHA2(JSON_ARRAY(parent,parenttype,defkey,defvalue),256) FROM "+
                           quoted('tabDefaultValue')+" ORDER BY 1")
            source_defaults=Counter(sql(default_query,SOURCE).splitlines())
            target_defaults=Counter(sql(default_query,TARGET).splitlines())
            print('Residual default value counts: '+json.dumps(dict(
                source=sum(source_defaults.values()),target=sum(target_defaults.values()),
                missing=sum((source_defaults-target_defaults).values()),
                extra=sum((target_defaults-source_defaults).values()))),flush=True)
            # Reconcile role multiplicity by declared parent type and default
            # multiplicity by coarse scope. Never expose default values or keys.
            role_query=("SELECT parenttype,SHA2(JSON_ARRAY(parent,parentfield,role),256) FROM "+
                        quoted('tabHas Role')+" ORDER BY BINARY parenttype,2")
            default_scope_query=("SELECT CASE WHEN parent='__global' THEN 'global' "
                "WHEN parent='__default' THEN 'system default' WHEN parent='Administrator' THEN 'Administrator' WHEN parent='Guest' THEN 'Guest' "
                "ELSE 'other' END,SHA2(JSON_ARRAY(parent,parenttype,defkey,defvalue),256) FROM "+
                quoted('tabDefaultValue')+" ORDER BY 1,2")
            declared_types={name for name, in rows("SELECT name FROM "+quoted(SOURCE)+"."+quoted('tabDocType'))}
            for label,query,allowed in (('role parent types',role_query,declared_types),
                ('default scopes',default_scope_query,{'global','system default','Administrator','Guest','other'})):
                def scoped_inventory(database):
                    result=defaultdict(Counter)
                    for line in sql(query,database).splitlines():
                        scope,digest=line.split('\t')
                        need(scope in allowed and bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                             'Unexpected residual scope')
                        result[scope][digest]+=1
                    return result
                left,right=scoped_inventory(SOURCE),scoped_inventory(TARGET)
                print('Residual '+label+': '+json.dumps(
                    [(scope,sum(left[scope].values()),sum(right[scope].values()),
                      sum((left[scope]-right[scope]).values()),sum((right[scope]-left[scope]).values()))
                     for scope in sorted(left.keys()|right.keys()) if left[scope]!=right[scope]]),flush=True)
            # Exact synthetic standard-user role diagnostics: names are limited
            # to pinned Role metadata and the two known built-in identities.
            role_names={name for name, in rows("SELECT name FROM "+quoted(SOURCE)+"."+quoted('tabRole'))}
            def builtin_roles(database):
                result=Counter()
                query="SELECT parent,parentfield,role FROM "+quoted('tabHas Role')+" WHERE parenttype='User'"
                for line in sql(query,database).splitlines():
                    parent,field,role=line.split('\t')
                    need(parent in {'Administrator','Guest'} and field=='roles' and role in role_names,
                         'Unexpected synthetic standard-user role identity')
                    result[parent,role]+=1
                return result
            source_roles,target_roles=builtin_roles(SOURCE),builtin_roles(TARGET)
            print('Residual built-in roles: '+json.dumps(dict(
                missing=sorted((parent,role,count) for (parent,role),count in (source_roles-target_roles).items()),
                extra=sorted((parent,role,count) for (parent,role),count in (target_roles-source_roles).items()))),flush=True)
            need(source_roles==target_roles and sum(source_roles.values())==46,
                 'Built-in user role oracle differs')
            role_all=functional_projection('tabHas Role',('parent','parenttype','parentfield','role'),
                'BINARY parenttype,BINARY parent,BINARY parentfield,BINARY role')
            expected=sql(role_all,SOURCE)
            need(len(expected.splitlines())==677 and sql(role_all,TARGET)==expected,
                 'All role membership oracle differs')
            print('PASS: all 677 role memberships match, including 46 built-in user memberships',flush=True)
            # Classify __default differences by pinned System Settings fields.
            # Non-field keys stay private; never emit arbitrary values/digests.
            system_fields={name for name, in rows("SELECT fieldname FROM "+quoted(SOURCE)+"."+quoted('tabDocField')+
                " WHERE parent='System Settings'")}
            global_default_keys={'company','currency','country','hide_currency_symbol','account_url','disable_rounded_total','disable_in_words'}
            def default_keys(database):
                result=defaultdict(Counter)
                query=("SELECT defkey,SHA2(JSON_ARRAY(parent,parenttype,defkey,defvalue),256) FROM "+
                       quoted('tabDefaultValue')+" WHERE parent='__default' ORDER BY BINARY defkey,2")
                for line in sql(query,database).splitlines():
                    key,digest=line.split('\t')
                    need(bool(re.fullmatch(r'[a-f0-9]{64}',digest)),'Unexpected default key projection')
                    result[key if key in system_fields|global_default_keys|{'desktop:home_page'} else 'other keys'][digest]+=1
                return result
            left,right=default_keys(SOURCE),default_keys(TARGET)
            print('Residual system default fields: '+json.dumps(
                [(key,sum(left[key].values()),sum(right[key].values()),
                  sum((left[key]-right[key]).values()),sum((right[key]-left[key]).values()))
                 for key in sorted(left.keys()|right.keys()) if left[key]!=right[key]]),flush=True)
            # System Settings rows and associated __default records must match
            # the untouched independent installation, including install-time
            # app_name handling. Emit only metadata field names and counts.
            system_projection=("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+quoted('tabSingles')+
                " WHERE doctype='System Settings' AND field NOT IN ('creation','modified') ORDER BY BINARY field,2")
            def system_inventory(database):
                result=defaultdict(Counter)
                for line in sql(system_projection,database).splitlines():
                    key,digest=line.split('\t')
                    need(key in system_fields|{'name','owner','modified_by','docstatus','idx'} and
                         bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                         'Unexpected System Settings projection field')
                    result[key][digest]+=1
                return result
            sys_left,sys_right=system_inventory(SOURCE),system_inventory(TARGET)
            print('Residual System Settings fields: '+json.dumps(
                [(key,sum(sys_left[key].values()),sum(sys_right[key].values()),
                  sum((sys_left[key]-sys_right[key]).values()),sum((sys_right[key]-sys_left[key]).values()))
                 for key in sorted(sys_left.keys()|sys_right.keys()) if sys_left[key]!=sys_right[key]]),flush=True)
            need(sum(sum(v.values()) for v in sys_left.values())==86 and sys_left==sys_right,
                 'Native System Settings singleton oracle differs')
            print('PASS: native System Settings singleton oracle rows=86',flush=True)
            need(all(left[key]==right[key] for key in system_fields),
                 'Native System Settings default record oracle differs')
            print('PASS: native System Settings default record oracle rows='+str(
                sum(sum(left[key].values()) for key in system_fields)),flush=True)
            global_query=functional_projection('tabSingles',('doctype','field','value'),
                'BINARY doctype,BINARY field,BINARY value',
                " WHERE doctype='Global Defaults' AND field NOT IN ('creation','modified')")
            expected=sql(global_query,SOURCE)
            need(len(expected.splitlines())==14 and sql(global_query,TARGET)==expected,
                 'Native Global Defaults singleton oracle differs')
            print('PASS: native Global Defaults singleton oracle rows=14',flush=True)
            for dt,count in (('Bulk Update',10),('System Console',10),('Ledger Health Monitor',9)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native additional tool singleton oracle differs: '+dt)
                print('PASS: native additional tool singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Document Naming Settings',13),('About Us Settings',12),('CRM Settings',14),('Contact Us Settings',21)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native naming website singleton oracle differs: '+dt)
                print('PASS: native naming website singleton oracle '+dt+' rows='+str(count),flush=True)
            # Diagnose only reviewed field identities and mismatch counts, never values.
            for dt in ('Security Settings','Website Script','Geolocation Settings'):
                allowed={name for name, in rows("SELECT fieldname FROM "+quoted(SOURCE)+"."+quoted('tabDocField')+
                    " WHERE parent='"+dt+"'")}|{'name','owner','modified_by','docstatus','idx'}
                projection=("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+quoted('tabSingles')+
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified') ORDER BY BINARY field,2")
                def security_inventory(database):
                    result=defaultdict(Counter)
                    for line in sql(projection,database).splitlines():
                        key,digest=line.split('\t')
                        need(key in allowed and bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                             'Unexpected security singleton projection field')
                        result[key][digest]+=1
                    return result
                a,b=security_inventory(SOURCE),security_inventory(TARGET)
                print('Residual security integration fields '+dt+': '+json.dumps(
                    [(key,sum((a[key]-b[key]).values()),sum((b[key]-a[key]).values()))
                     for key in sorted(a.keys()|b.keys()) if a[key]!=b[key]]),flush=True)
            # The pinned native security_txt property generates a UTC expiry
            # one year from save time when public_expires is unset. Compare all
            # static content exactly and validate each independent expiry.
            from datetime import datetime, timedelta, timezone
            def security_text(database):
                raw=sql("SELECT HEX(value) FROM "+quoted('tabSingles')+
                    " WHERE doctype='Security Settings' AND field='security_txt'",database)
                need(bool(re.fullmatch(r'[0-9A-F]+',raw)),'Invalid security text inventory')
                value=bytes.fromhex(raw).decode('utf-8')
                match=re.fullmatch(r'(.*\nExpires: )(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\n',value,re.DOTALL)
                need(match is not None,'Invalid native security text expiry format')
                expiry=datetime.strptime(match.group(2),'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
                now=datetime.now(timezone.utc)
                need(timedelta(days=364)<expiry-now<timedelta(days=367),
                     'Native security text expiry outside fresh fixture window')
                return match.group(1)
            need(security_text(SOURCE)==security_text(TARGET),'Native security text static content differs')
            # Final security-specific equivalence: credentials must differ, not match.
            auth_table=quoted('__Auth')
            auth_query='SELECT doctype,name,fieldname,encrypted FROM '+auth_table+' ORDER BY 1,2,3,4'
            need(sql(auth_query,SOURCE)==sql(auth_query,TARGET)=='User\tAdministrator\tpassword\t0','Unexpected final authentication identities')
            need(sql('SELECT COUNT(*) FROM '+quoted(SOURCE)+'.'+auth_table+' s JOIN '+quoted(TARGET)+'.'+auth_table+' t ON BINARY s.password=BINARY t.password')=='0','Authentication material reused')
            for database in (SOURCE,TARGET):
                need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),database)=='0','Unexpected final sessions')
            print('PASS: final independent authentication identities and distinct credential material',flush=True)
            singleton_query="SELECT SHA2(JSON_ARRAY(doctype,field,value),256) FROM "+quoted('tabSingles')+" WHERE field NOT IN ('creation','modified') AND NOT (doctype='Security Settings' AND field='security_txt') ORDER BY 1"
            need(sql(singleton_query,SOURCE)==sql(singleton_query,TARGET),'Unexpected final singleton difference')
            print('PASS: final singleton equivalence except independently validated security expiry',flush=True)

            print('PASS: native security text static content and independent expiry',flush=True)
            for dt,count in (('Security Settings',7),('Website Script',6),('Geolocation Settings',9)):
                where=" WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')"
                if dt=='Security Settings':
                    where+=" AND field!='security_txt'"
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',where)
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native security integration singleton oracle differs: '+dt)
                print('PASS: native security integration singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Google Settings',11),('SMS Settings',9)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native disabled provider singleton oracle differs: '+dt)
                print('PASS: native disabled provider singleton oracle '+dt+' rows='+str(count),flush=True)
            # Diagnose only reviewed field identities and mismatch counts, never values.
            for dt in ('LDAP Settings','Push Notification Settings'):
                allowed={name for name, in rows("SELECT fieldname FROM "+quoted(SOURCE)+"."+quoted('tabDocField')+
                    " WHERE parent='"+dt+"'")}|{'name','owner','modified_by','docstatus','idx'}
                projection=("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+quoted('tabSingles')+
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified') ORDER BY BINARY field,2")
                def identity_inventory(database):
                    result=defaultdict(Counter)
                    for line in sql(projection,database).splitlines():
                        key,digest=line.split('\t')
                        need(key in allowed and bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                             'Unexpected identity singleton projection field')
                        result[key][digest]+=1
                    return result
                a,b=identity_inventory(SOURCE),identity_inventory(TARGET)
                print('Residual disabled identity fields '+dt+': '+json.dumps(
                    [(key,sum((a[key]-b[key]).values()),sum((b[key]-a[key]).values()))
                     for key in sorted(a.keys()|b.keys()) if a[key]!=b[key]]),flush=True)
            for dt,count in (('LDAP Settings',32),('Push Notification Settings',8)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native disabled identity relay singleton oracle differs: '+dt)
                print('PASS: native disabled identity relay singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Website Settings',43),):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native website configuration singleton oracle differs: '+dt)
                print('PASS: native website configuration singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Rename Tool',7),('SMS Center',15),('Video Settings',8)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native empty utilities singleton oracle differs: '+dt)
                print('PASS: native empty utilities singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Appointment Booking Settings',15),('Plaid Settings',11)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native disabled booking banking singleton oracle differs: '+dt)
                print('PASS: native disabled booking banking singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Authorization Control',5),):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native authorization metadata singleton oracle differs: '+dt)
                print('PASS: native authorization metadata singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('OAuth Provider Settings',6),('OAuth Settings',16)):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native oauth install metadata singleton oracle differs: '+dt)
                print('PASS: native oauth install metadata singleton oracle '+dt+' rows='+str(count),flush=True)
            for dt,count in (('Domain Settings',5),):
                query=functional_projection('tabSingles',('doctype','field','value'),
                    'BINARY doctype,BINARY field,BINARY value',
                    " WHERE doctype='"+dt+"' AND field NOT IN ('creation','modified')")
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==count and sql(query,TARGET)==expected,
                     'Native domain metadata singleton oracle differs: '+dt)
                print('PASS: native domain metadata singleton oracle '+dt+' rows='+str(count),flush=True)
            app_query=functional_projection('tabSingles',('doctype','field','value'),
                'BINARY doctype,BINARY field,BINARY value',
                " WHERE doctype='Installed Applications' AND field NOT IN ('creation','modified')")
            expected=sql(app_query,SOURCE)
            need(len(expected.splitlines())==5 and sql(app_query,TARGET)==expected,
                 'Native installed applications singleton oracle differs')
            print('PASS: native installed applications singleton oracle rows=5',flush=True)
            # Native bench uses verified version-16 Git checkouts; runtime images
            # use git archive of the same pinned commits, without repository metadata.
            # Assert both provenance labels explicitly instead of inventing a branch.
            branch_query='SELECT app_name,git_branch FROM '+quoted('tabInstalled Application')+' ORDER BY BINARY app_name'
            for database,expected_branch in ((SOURCE,'version-16'),(TARGET,'UNVERSIONED')):
                expected_branches='\n'.join(app+'\t'+expected_branch for app in ('erpnext','frappe'))
                need(sql(branch_query,database)==expected_branches,'Unexpected installed application branch provenance')
            print('PASS: native checkout and archived runtime branch provenance',flush=True)
            child_query=functional_projection('tabInstalled Application',
                ('parent','parenttype','parentfield','idx','app_name','app_version',
                 'has_setup_wizard','is_setup_complete'),
                'BINARY parent,BINARY parenttype,BINARY parentfield,idx,BINARY app_name')
            source_children=sql(child_query,SOURCE)
            target_children=sql(child_query,TARGET)
            need(source_children==target_children and
                 len(source_children.splitlines())==2,
                 'Native installed application child version/status oracle differs')
            print('PASS: native installed application children rows=2',flush=True)
            for table,expected_count in (('tabNotification',4),('tabNotification Recipient',5)):
                fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION") if row[0] not in ('creation','modified','name') or (row[0]=='name' and table=='tabNotification'))
                query=functional_projection(table,fields,'1')
                expected=sql(query,SOURCE)
                need(len(expected.splitlines())==expected_count and sql(query,TARGET)==expected,'Native notification oracle differs: '+table)
                print('PASS: native notification oracle '+table+' rows='+str(expected_count),flush=True)
            file_fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+SOURCE+"' AND TABLE_NAME='tabFile' ORDER BY ORDINAL_POSITION") if row[0] not in ('creation','modified'))
            file_query=functional_projection('tabFile',file_fields,'1')
            need(len(sql(file_query,SOURCE).splitlines())==2 and sql(file_query,TARGET)==sql(file_query,SOURCE),'Native File folder oracle differs')
            print('PASS: native File folder oracle rows=2',flush=True)
            all_defaults=functional_projection('tabDefaultValue',('parent','parenttype','parentfield','defkey','defvalue'),
                'BINARY parent,BINARY parenttype,BINARY parentfield,BINARY defkey,BINARY defvalue')
            expected=sql(all_defaults,SOURCE)
            need(len(expected.splitlines())==84 and sql(all_defaults,TARGET)==expected,
                 'Complete default record oracle differs')
            print('PASS: all 84 default records match',flush=True)
            # Diagnose exact field mismatches without logging values or hashes.
            print_projection=("SELECT field,SHA2(JSON_ARRAY(value),256) FROM "+quoted('tabSingles')+
                " WHERE doctype='Print Settings' AND field NOT IN ('creation','modified') ORDER BY BINARY field,2")
            print_allowed={name for name, in rows("SELECT fieldname FROM "+quoted(SOURCE)+"."+quoted('tabDocField')+
                " WHERE parent='Print Settings'")}|{'name','owner','modified_by','docstatus','idx',
                'compact_item_print','print_uom_after_quantity','print_taxes_with_zero_amount'}
            def print_inventory(database):
                result=defaultdict(Counter)
                for line in sql(print_projection,database).splitlines():
                    key,digest=line.split('\t')
                    need(key in print_allowed and bool(re.fullmatch(r'[a-f0-9]{64}',digest)),
                         'Unexpected Print Settings projection field')
                    result[key][digest]+=1
                return result
            left,right=print_inventory(SOURCE),print_inventory(TARGET)
            print('Residual Print Settings fields: '+json.dumps(
                [(key,sum(left[key].values()),sum(right[key].values()),
                  sum((left[key]-right[key]).values()),sum((right[key]-left[key]).values()))
                 for key in sorted(left.keys()|right.keys()) if left[key]!=right[key]]),flush=True)
            print_query=functional_projection('tabSingles',('doctype','field','value'),
                'BINARY doctype,BINARY field,BINARY value',
                " WHERE doctype='Print Settings' AND field NOT IN ('creation','modified')")
            expected=sql(print_query,SOURCE)
            actual=sql(print_query,TARGET)
            need(len(expected.splitlines())==21 and actual==expected,
                 'Native Print Settings singleton oracle differs')
            print('PASS: native Print Settings singleton oracle rows=21',flush=True)
            print('PASS: read-only residual structural inventory; differences are not accepted or copied',flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,
                 'Native trade settings schema differs from fresh installation')
            print('PASS: native Buying Selling Stock Accounts Settings and Global property methods and guarded Global Defaults save; cleanup executed synchronously',flush=True)

            # Bounded sequential readiness checks: each stage must pass before
            # the next runs. No export, patch registration or live deployment.
            print('READINESS 1/3: final schema and migration boundary',flush=True)
            need(layout(TARGET)==original and layout(SOURCE)==original,'Final schema drift')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabPatch Log'),TARGET)=='0','Premature patch registration')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabDeleted Document'),TARGET)=='0','Historical deletion data present')
            print('PASS: readiness 1/3',flush=True)
            print('READINESS 2/3: publication exclusion inventory',flush=True)
            # Session Default is native ERPNext configuration, not session data.
            session_defaults='SELECT parent,parenttype,parentfield,idx,ref_doctype FROM '+quoted('tabSession Default')+' ORDER BY BINARY parent,idx'
            need(len(sql(session_defaults,SOURCE).splitlines())==1 and sql(session_defaults,SOURCE)==sql(session_defaults,TARGET),'Native session default configuration differs')
            print('PASS: native session default configuration preserved',flush=True)
            for table in ('tabSessions','tabEmail Queue','tabData Import','tabScheduled Job Log'):
                need(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET)=='0','Unexpected transient records: '+table)
            need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),TARGET)=='1','Unexpected authentication inventory')
            need(sql('SELECT COUNT(*) FROM '+quoted('tabFile')+" WHERE COALESCE(is_folder,0)<>1 OR COALESCE(file_url,'')<>''",TARGET)=='0','Unexpected physical file reference')
            print('PASS: readiness 2/3',flush=True)
            print('READINESS 3/3: independent provenance and final record counts',flush=True)
            need(sql('SELECT HEX(patch) FROM '+quoted('tabPatch Log')+' ORDER BY BINARY HEX(patch)',SOURCE)==oracle,'Final patch provenance drift')
            for table in names:
                expected_count=int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))
                actual_count=int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))
                need((expected_count,actual_count)==residual_expected[table] if table in residual_expected else expected_count==actual_count,'Final count drift: '+table)
            print('PASS: readiness 3/3; publication remains disabled',flush=True)

            # Only after all equivalence and readiness gates: native fresh-install
            # registration in the disposable target, never historical execution.
            with tempfile.TemporaryDirectory(prefix='patch-registration-',dir=root) as temp:
                private=Path(temp)
                (private/'logs').mkdir(mode=0o700)
                sites=private/'sites'
                sites.mkdir(mode=0o700)
                target_site=sites/'ci-ccpc-baseline.localhost'
                target_site.mkdir(mode=0o700)
                (sites/'apps.txt').write_text('frappe\nerpnext\n')
                for rel in ('public/files','private/files','private/backups','locks','logs'):
                    (target_site/rel).mkdir(parents=True,exist_ok=True)
                write_config(sites/'common_site_config.json',dict(redis_cache=endpoints[0],redis_queue=endpoints[1],redis_socketio=endpoints[1],developer_mode=0))
                write_config(target_site/'site_config.json',dict(db_name=TARGET,db_user=account,db_password=password,db_type='mariadb',db_host='127.0.0.1',db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1))
                registration="""import frappe
from frappe.installer import set_all_patches_as_completed
frappe.init('ci-ccpc-baseline.localhost', sites_path='.')
frappe.connect()
try:
    if frappe.conf.db_name != 'ci_ccpc_baseline_review' or frappe.db.count('Patch Log') != 0:
        raise RuntimeError('Wrong fresh registration target')
    for app in ('frappe','erpnext'):
        set_all_patches_as_completed(app)
    if frappe.db.count('Patch Log') != 771:
        raise RuntimeError('Wrong marker count')
    print('CCPC_NATIVE_PATCH_REGISTRATION_PASS',flush=True)
finally:
    frappe.destroy()
"""
                result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',registration],cwd=sites,env=child_env,text=True,capture_output=True,timeout=120)
                need(result.returncode==0 and 'CCPC_NATIVE_PATCH_REGISTRATION_PASS' in result.stdout.splitlines(),'Native fresh-install registration failed')
            need(sql('SELECT HEX(patch) FROM '+patch_table+' ORDER BY BINARY HEX(patch)',TARGET)==oracle,'Registered marker provenance differs')
            need(sql('SELECT COUNT(*) FROM '+patch_table+' WHERE COALESCE(skipped,0)<>0',TARGET)=='0','Unexpected skipped target markers')
            need(layout(TARGET)==original and layout(SOURCE)==original,'Registration schema drift')
            need(sql('SELECT HEX(patch) FROM '+patch_table+' ORDER BY BINARY HEX(patch)',SOURCE)==oracle,'Source marker drift')
            for table in names:
                expected_count=int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))
                actual_count=int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))
                need(actual_count==(0 if table=='tabDeleted Document' else expected_count),'Post-registration count drift: '+table)
            print('PASS: guarded native fresh-install patch registration; publication disabled',flush=True)

            # Rehearse a deliberately narrow, reviewed export first. Do not
            # export mixed settings, users, authentication or any other rows.
            restore='ci_ccpc_baseline_restore_review'
            need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+restore+"'")=='0','Restore target already exists')
            with tempfile.TemporaryDirectory(prefix='restore-review-',dir=root) as temp:
                data=Path(temp)/'reference.sql'
                # Narrow structural metadata batch, not mixed DocType fields,
                # user assignments, settings, or credential-bearing records.
                restore_tables=REFERENCE+('tabPatch Log',)+METADATA+('tabPage','tabReport','tabReport Filter','tabDoctype To Sync','tabPrint Format','tabPrint Style')
                desk_tables=('tabDashboard Chart Source','tabDashboard Chart','tabNumber Card','tabDashboard','tabDashboard Chart Field','tabDashboard Chart Link','tabNumber Card Link')
                restore_tables+=desk_tables
                navigation_tables=('tabWorkspace','tabWorkspace Chart','tabWorkspace Link','tabWorkspace Number Card','tabWorkspace Shortcut','tabWorkspace Quick List','tabWorkspace Custom Block','tabDesktop Icon','tabWorkspace Sidebar','tabWorkspace Sidebar Item')
                restore_tables+=navigation_tables
                onboarding_tables=('tabForm Tour','tabForm Tour Step','tabOnboarding Step','tabModule Onboarding','tabOnboarding Permission','tabOnboarding Step Map')
                restore_tables+=onboarding_tables+('tabProperty Setter',)
                restore_tables+=('tabNotification','tabNotification Recipient','tabFile','tabInstalled Application')
                restore_tables+=('tabNotification Type','tabIncoterm','tabOperation','tabRole Profile','tabSession Default')
                restore_tables+=('tabScheduled Job Type','tabSuccess Action','tabPegged Currency Details')
                # Narrow native definitions already independently compared above.
                # Mixed singletons, users, role assignments, and auth remain excluded.
                restore_tables+=('tabPermission Type','tabWorkflow State','tabWorkflow Action Master',
                                 'tabCurrency Exchange Settings Details','tabCurrency Exchange Settings Result')
                # Pinned standard web definitions; no rendering or route execution.
                restore_tables+=('tabWeb Template','tabWeb Template Field','tabWeb Form','tabWeb Form Field','tabWebsite Theme')
                # Native customization and configuration children only; no settings
                # singleton, role assignment or user data is exported.
                restore_tables+=('tabCustom Field','tabNavbar Item','tabPortal Menu Item','tabRepost Allowed Types','tabLetter Head')
                # Native domain and user-type definitions, not user accounts.
                restore_tables+=('tabDomain','tabUser Type')
                need(len(restore_tables)==73 and len(set(restore_tables))==73,'Unexpected restore allowlist')
                for table in ('tabDomain','tabUser Type'):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==2
                         and int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))==2,
                         'Native domain/user-type inventory differs: '+table)
                    need(table not in mismatched,'Native definition functional mismatch: '+table)
                    columns=rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='"+table+"'")
                    need(not any(re.search(r'password|secret|token|api_key|private_key',field,re.I) for field, in columns),
                         'Sensitive definition column: '+table)
                # User-specific notification preferences remain excluded.
                need('tabNotification Settings' not in restore_tables,'User notification preferences excluded')
                for table,count in (('tabCustom Field',12),('tabNavbar Item',8),('tabPortal Menu Item',13),
                                    ('tabRepost Allowed Types',5),('tabLetter Head',2)):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==count
                         and int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))==count,
                         'Native configuration inventory differs: '+table)
                for label,query in custom_projections+letter_currency_projections:
                    if label in ('Custom Field','Navbar Item','Letter Head'):
                        need(sql(query,TARGET)==sql(query,SOURCE),'Configuration drift before export: '+label)
                need(sql(portal_query,TARGET)==sql(portal_query,SOURCE),'Portal definition drift before export')
                for label,query,count in account_projections:
                    if label=='Repost allowed types':
                        need(sql(query,TARGET)==sql(query,SOURCE),'Repost definition drift before export')
                for table,count in (('tabWeb Template',23),('tabWeb Template Field',153),
                                    ('tabWeb Form',6),('tabWeb Form Field',40),('tabWebsite Theme',1)):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==count
                         and int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))==count,
                         'Native web definition inventory differs: '+table)
                for label,query in web_template_projections+web_form_theme_projections:
                    need(sql(query,TARGET)==sql(query,SOURCE),'Web definition drift before export: '+label)
                for table,count in (('tabPermission Type',1),('tabWorkflow State',3),
                                    ('tabWorkflow Action Master',3),('tabCurrency Exchange Settings Details',1),
                                    ('tabCurrency Exchange Settings Result',1)):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==count
                         and int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE))==count,
                         'Native small configuration inventory differs: '+table)
                for table in ('tabScheduled Job Type','tabSuccess Action','tabPegged Currency Details'):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE)),'Native configuration inventory differs: '+table)
                need(sql(scheduler_query,TARGET)==sql(scheduler_query,SOURCE),'Scheduler definition drift before export')
                need(sql('SELECT COUNT(*) FROM '+quoted('tabScheduled Job Log'),TARGET)=='0','Scheduled execution history excluded')
                # No worker or scheduler connects to this private restored database.
                for table,count in (('tabNotification Type',5),('tabIncoterm',11),('tabOperation',1),('tabRole Profile',5),('tabSession Default',1)):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==count,'Unexpected fixture inventory: '+table)
                # Session Default is configuration, never a login session.
                need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),TARGET)=='0','Live sessions excluded')
                # Role profile definitions only; mixed assignments remain excluded.
                for table,count in (('tabNotification',4),('tabNotification Recipient',5),('tabFile',2),('tabInstalled Application',2)):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==count,'Unexpected native inventory: '+table)
                need(sql('SELECT COUNT(*) FROM '+quoted('tabFile')+" WHERE COALESCE(is_folder,0)<>1 OR COALESCE(file_url,'')<>''",TARGET)=='0','Physical file references excluded')
                # Notification definitions only; no delivery or execution.
                # Installed application provenance already checked against pins.
                need(sum(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET)) for table in onboarding_tables)==138,'Unexpected onboarding inventory')
                need(sql('SELECT COUNT(*) FROM '+quoted('tabProperty Setter'),TARGET)=='181','Unexpected property inventory')
                for table in ('tabOnboarding Step','tabModule Onboarding'):
                    need(sql('SELECT COUNT(*) FROM '+quoted(table)+' WHERE COALESCE(is_complete,0)<>0',TARGET)=='0','Completed onboarding excluded: '+table)
                need(sql('SELECT COUNT(*) FROM '+quoted('tabOnboarding Step')+' WHERE COALESCE(is_skipped,0)<>0',TARGET)=='0','Skipped onboarding excluded')
                # Native synthetic definitions only; no onboarding execution.
                for table in navigation_tables:
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE)),'Navigation inventory differs: '+table)
                for table in ('tabWorkspace','tabWorkspace Sidebar'):
                    need(sql("SELECT COUNT(*) FROM "+quoted(table)+" WHERE COALESCE(for_user,'')<>''",TARGET)=='0','User-specific navigation excluded: '+table)
                # Only synthetic standard navigation; no mixed role assignments.
                for table in desk_tables:
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE)),'Desk metadata count differs: '+table)
                # Workspace/user-specific navigation and mixed role assignments
                # remain excluded. No dashboard calculations or methods run.
                # Mixed Has Role remains excluded until a separate filtered
                # export is reviewed. Report/print code is never executed here.
                for table in ('tabPage','tabReport','tabReport Filter','tabDoctype To Sync','tabPrint Format','tabPrint Style'):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))>0,'Missing standard definition: '+table)
                # These six additional tables are pinned application metadata
                # already reconstructed and compared against the native oracle.
                # Keep this runner-local: field definitions can contain defaults
                # and code, so this is not publication clearance.
                for table in ('tabDocType','tabDocField','tabDocPerm','tabDocType Action','tabDocType Link','tabDocType State'):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))==int(sql('SELECT COUNT(*) FROM '+quoted(table),SOURCE)),'Metadata inventory differs: '+table)
                for table in ('tabModule Def','tabLanguage','tabRole'):
                    need(int(sql('SELECT COUNT(*) FROM '+quoted(table),TARGET))>0,'Missing metadata: '+table)
                    columns=rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='"+table+"'")
                    need(not any(re.search(r'password|secret|token|api_key|private_key',field,re.I) for field, in columns),'Unreviewed sensitive metadata column: '+table)
                # Separate filtered export of synthetic global defaults only.
                # Never include per-user preferences or credential-like keys.
                default_table=quoted('tabDefaultValue')
                default_filter="parent IN ('__default','__global') AND defkey NOT REGEXP 'password|secret|token|api.?key|private.?key|credential|access.?key'"
                default_count=int(sql('SELECT COUNT(*) FROM '+default_table+' WHERE '+default_filter,TARGET))
                need(0<default_count<=84,'Unexpected filtered default count')
                need(sql(all_defaults,TARGET)==sql(all_defaults,SOURCE),'Default oracle drift before export')
                default_data=Path(temp)/'global-defaults.sql'
                export(default_data,['--no-create-info','--skip-extended-insert','--order-by-primary','--where='+default_filter],TARGET,('tabDefaultValue',))
                # Start with explicitly reviewed non-secret singleton fields.
                singles_table=quoted('tabSingles')
                singleton_fields={
                    'Global Defaults':('default_currency','country','disable_rounded_total','disable_in_words','hide_currency_symbol','default_company'),
                    'Print Settings':('compact_item_print','print_uom_after_quantity','print_taxes_with_zero_amount','with_letterhead','repeat_header_footer','allow_print_for_draft','allow_print_for_cancelled','print_style','font','font_size'),
                    'Stock Settings':('item_naming_by','item_group','stock_uom','allow_negative_stock','default_warehouse','set_qty_in_transactions_based_on_serial_no_input','use_serial_batch_fields','enable_serial_and_batch_no_for_item'),
                    'Buying Settings':('supplier_group','supp_master_name','maintain_same_rate','buying_price_list'),
                    'Selling Settings':('cust_master_name','customer_group','territory','maintain_same_sales_rate','editable_price_list_rate','selling_price_list'),
                    'Accounts Settings':('allow_stale', 'stale_days','allow_multi_currency_invoices_against_single_party_account','allow_cost_center_in_entry_of_bs_account','book_asset_depreciation_entry_automatically','automatically_fetch_payment_terms','unlink_payment_on_cancellation_of_invoice','unlink_advance_payment_on_cancellation_of_order','enable_immutable_ledger','enable_common_party_accounting'),
                    'System Settings':('language','time_zone','date_format','time_format','number_format','float_precision','currency_precision','first_day_of_the_week','country','rounding_method','app_name'),
                    'Manufacturing Settings':('allow_editing_of_items_and_quantities_in_work_order','allow_continuous_material_consumption','backflush_raw_materials_based_on','overproduction_percentage_for_work_order','capacity_planning_for_days','allow_overtime','allow_production_on_holidays')}
                # Freeze additional non-secret scalar fields from pinned metadata.
                # Exclude links, free text, scripts, URLs and password-like names.
                scalar_groups=('Global Defaults','Print Settings','Stock Settings','Buying Settings','Selling Settings','Accounts Settings','System Settings','Manufacturing Settings')
                scalar_groups+=('Projects Settings','Delivery Settings','POS Settings','Subscription Settings','Item Variant Settings','Stock Reposting Settings','Support Settings','CRM Settings')
                scalar_groups+=('Desktop Settings','Global Search Settings','Log Settings','Document Naming Settings')
                for doctype in scalar_groups:
                    metadata_query="SELECT fieldname FROM "+quoted('tabDocField')+" WHERE parent='"+doctype+"' AND fieldtype IN ('Check','Int','Float','Percent') ORDER BY BINARY fieldname"
                    source_fields=sql(metadata_query,SOURCE).splitlines()
                    need(source_fields==sql(metadata_query,TARGET).splitlines(),'Scalar metadata drift: '+doctype)
                    safe_fields=tuple(field for field in source_fields if re.fullmatch(r'[a-z_]+',field)
                        and not re.search(r'password|secret|token|credential|api|auth|login|session|permission|security|encrypt|otp|two_factor|access|allow|disable|enable|ignore|bypass',field,re.I))
                    singleton_fields[doctype]=tuple(sorted(set(singleton_fields.get(doctype,()))|set(safe_fields)))
                # Expand only finite-choice fields with identical pinned option metadata.
                # Values must be declared options (or empty); no arbitrary text.
                for doctype in scalar_groups:
                    option_query="SELECT fieldname,HEX(COALESCE(options,'')) FROM "+quoted('tabDocField')+" WHERE parent='"+doctype+"' AND fieldtype='Select' ORDER BY BINARY fieldname"
                    options=[line.split('\t',1) for line in sql(option_query,SOURCE).splitlines()]
                    need(options==[line.split('\t',1) for line in sql(option_query,TARGET).splitlines()],'Select metadata drift: '+doctype)
                    need(all(len(option)==2 for option in options),'Invalid option metadata projection')
                    eligible=[]
                    for field,encoded in options:
                        if not re.fullmatch(r'[a-z_]+',field) or re.search(r'password|secret|token|credential|api|auth|login|session|permission|security|encrypt|otp|two_factor|access|allow|disable|enable|ignore|bypass',field,re.I):
                            continue
                        choices=bytes.fromhex(encoded).decode('utf-8').splitlines()
                        if not choices or len(choices)>100 or any(len(choice)>120 for choice in choices):
                            continue
                        query="SELECT HEX(COALESCE(value,'')) FROM "+singles_table+" WHERE doctype='"+doctype+"' AND field='"+field+"'"
                        values=sql(query,TARGET).splitlines()
                        if values and all(bytes.fromhex(value).decode('utf-8') in choices+[''] for value in values):
                            eligible.append(field)
                    singleton_fields[doctype]=tuple(sorted(set(singleton_fields.get(doctype,()))|set(eligible)))
                # Explicitly reviewed non-secret native login protection integers.
                # Preserve the pinned fresh-install policy, never live security settings.
                login_policy={'allow_consecutive_login_attempts':'10','allow_login_after_fail':'60'}
                for field,expected in login_policy.items():
                    query="SELECT value FROM "+singles_table+" WHERE doctype='System Settings' AND field='"+field+"'"
                    need(sql(query,SOURCE)==expected and sql(query,TARGET)==expected,'Unexpected native login policy: '+field)
                singleton_fields['System Settings']=tuple(sorted(set(singleton_fields['System Settings'])|set(login_policy)))
                # Validate newly selected scalar values before export.
                # Metadata alone does not guarantee a numeric stored value.
                for doctype in scalar_groups:
                    numeric_query="SELECT fieldname,fieldtype FROM "+quoted('tabDocField')+" WHERE parent='"+doctype+"' AND fieldtype IN ('Check','Int','Float','Percent')"
                    numeric_fields=dict(line.split('\t',1) for line in sql(numeric_query,TARGET).splitlines())
                    for field in singleton_fields.get(doctype,()):
                        if field not in numeric_fields:
                            continue
                        query="SELECT HEX(COALESCE(value,'')) FROM "+singles_table+" WHERE doctype='"+doctype+"' AND field='"+field+"'"
                        for encoded in sql(query,TARGET).splitlines():
                            value=bytes.fromhex(encoded).decode('utf-8')
                            pattern={'Check':r'[01]','Int':r'[+-]?[0-9]+','Float':r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?','Percent':r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?'}[numeric_fields[field]]
                            need(value=='' or bool(re.fullmatch(pattern,value)),'Invalid stored scalar type: '+doctype+'.'+field)
                clauses=[]
                for doctype,fields in singleton_fields.items():
                    need(all(re.fullmatch(r'[a-z_]+',field) for field in fields),'Invalid selected singleton field')
                    if not fields:
                        continue
                    clause="doctype='"+doctype+"' AND field IN ("+','.join("'"+field+"'" for field in fields)+")"
                    count=int(sql('SELECT COUNT(*) FROM '+singles_table+' WHERE '+clause,TARGET))
                    need(0<=count<=len(fields),'Unexpected singleton group count: '+doctype)
                    print('Selected singleton group '+doctype+' rows='+str(count),flush=True)
                    clauses.append('('+clause+')')
                singles_filter=' OR '.join(clauses)
                singles_count=int(sql('SELECT COUNT(*) FROM '+singles_table+' WHERE '+singles_filter,TARGET))
                need(204<=singles_count<=sum(map(len,singleton_fields.values())),'Unexpected selected singleton count')
                singles_projection='SELECT SHA2(JSON_ARRAY(doctype,field,value),256) FROM '+singles_table
                need(sql(singles_projection+' WHERE '+singles_filter+' ORDER BY 1',TARGET)==sql(singles_projection+' WHERE '+singles_filter+' ORDER BY 1',SOURCE),'Selected singleton oracle differs')
                singles_data=Path(temp)/'selected-singles.sql'
                export(singles_data,['--no-create-info','--skip-extended-insert','--order-by-primary','--where='+singles_filter],TARGET,('tabSingles',))
                role_table=quoted('tabHas Role')
                role_parents=('Page','Report','Role Profile','Dashboard Chart Source','Dashboard Chart','Number Card','Dashboard','Workspace','Desktop Icon','Workspace Sidebar')
                role_filter="parenttype IN ("+','.join("'"+parent+"'" for parent in role_parents)+") AND parentfield='roles'"
                for parent in role_parents:
                    parent_filter=role_filter+" AND parenttype='"+parent+"'"
                    count=int(sql('SELECT COUNT(*) FROM '+role_table+' WHERE '+parent_filter,TARGET))
                    print('Selected standard role parent '+parent+' rows='+str(count),flush=True)
                    need(sql('SELECT COUNT(*) FROM '+role_table+' r LEFT JOIN '+quoted('tab'+parent)+' p ON r.parent=p.name WHERE r.parenttype='+ "'"+parent+"' AND r.parentfield='roles' AND p.name IS NULL",TARGET)=='0','Orphan standard role parent: '+parent)
                orphan_query='SELECT r.parenttype,r.role,COUNT(*) FROM '+role_table+' r LEFT JOIN '+quoted('tabRole')+' p ON r.role=p.name WHERE '+role_filter+' AND p.name IS NULL GROUP BY r.parenttype,r.role ORDER BY BINARY r.parenttype,BINARY r.role'
                source_orphans=sql(orphan_query,SOURCE)
                target_orphans=sql(orphan_query,TARGET)
                print('Synthetic native unresolved role inventory: '+repr(source_orphans),flush=True)
                print('Synthetic reconstructed unresolved role inventory: '+repr(target_orphans),flush=True)
                need(source_orphans==target_orphans,'Reconstruction introduced unresolved role references')
                # Quarantine only the two observed native unresolved assignments.
                # Never manufacture roles or grant privileges to repair a fixture.
                need(target_orphans=="Page\tOperator\t1\nReport\tEmployee Self Service\t1",'Native unresolved role inventory changed')
                role_filter+=" AND NOT ((parenttype='Page' AND role='Operator') OR (parenttype='Report' AND role='Employee Self Service'))"
                role_count=int(sql('SELECT COUNT(*) FROM '+role_table+' WHERE '+role_filter,TARGET))
                need(role_count==629,'Unexpected resolved standard role count')
                need(sql('SELECT COUNT(*) FROM '+role_table+' r LEFT JOIN '+quoted('tabRole')+' p ON r.role=p.name WHERE '+role_filter+' AND p.name IS NULL',TARGET)=='0','Unresolved role remains in selected scope')
                print('PASS: two known native unresolved assignments excluded from private export',flush=True)
                role_count=int(sql('SELECT COUNT(*) FROM '+role_table+' WHERE '+role_filter,TARGET))
                need(609<role_count<=677,'Unexpected standard page/report role count')
                role_projection='SELECT SHA2(JSON_ARRAY(parent,parenttype,parentfield,idx,role),256) FROM '+role_table
                need(sql(role_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET)==sql(role_projection+' WHERE '+role_filter+' ORDER BY 1',SOURCE),'Standard page/report role oracle differs')
                remaining_role_query='SELECT parenttype,parentfield,COUNT(*) FROM '+role_table+' WHERE NOT ('+role_filter+') OR parenttype IS NULL OR parentfield IS NULL GROUP BY parenttype,parentfield ORDER BY BINARY parenttype,BINARY parentfield'
                remaining_roles=sql(remaining_role_query,TARGET)
                print('Remaining synthetic role scopes: '+repr(remaining_roles),flush=True)
                need(remaining_roles==sql(remaining_role_query,SOURCE),'Remaining role scope inventory differs')
                need(sum(int(line.rsplit('\t',1)[1]) for line in remaining_roles.splitlines())==48,'Unexpected remaining role inventory')
                need(remaining_roles=="Page\troles\t1\nReport\troles\t1\nUser\troles\t46",'Unclassified residual role scope')
                role_fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='tabHas Role' ORDER BY ORDINAL_POSITION"))
                role_full_projection='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in role_fields)+'),256) FROM '+role_table
                role_data=Path(temp)/'selected-page-report-roles.sql'
                export(role_data,['--no-create-info','--skip-extended-insert','--order-by-primary','--where='+role_filter],TARGET,('tabHas Role',))
                export(data,['--no-create-info','--skip-extended-insert','--order-by-primary'],TARGET,restore_tables)
                sql('CREATE DATABASE '+restore+' CHARACTER SET '+charset+' COLLATE '+collation)
                try:
                    for path in (schema,data,default_data,singles_data,role_data):
                        with path.open('rb') as inp:
                            result=subprocess.run(cli+['--database='+restore],stdin=inp,env=env,timeout=60,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                        need(result.returncode==0,'Private reference restore failed')
                    for name,definition in source_sequences.items():
                        reported,separator,ddl=definition.partition('\t')
                        need(separator and reported==name and ddl.startswith('CREATE SEQUENCE '+quoted(name)+' ') and ';' not in ddl and '\n' not in ddl and '\r' not in ddl,'Unexpected sequence definition')
                        sql(ddl,restore)
                    need(layout(restore)==original,'Independent restore schema differs')
                    for table in names:
                        if table in restore_tables:
                            fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION"))
                            projection='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            need(sql(projection,restore)==sql(projection,TARGET),'Restored reference rows differ: '+table)
                        elif table=='tabSingles':
                            need(sql(singles_projection+' ORDER BY 1',restore)==sql(singles_projection+' WHERE '+singles_filter+' ORDER BY 1',TARGET),'Selected singleton restore differs')
                            need(int(sql('SELECT COUNT(*) FROM '+singles_table,restore))==singles_count,'Selected singleton count differs')
                            print('PASS: private selected operational and desk singleton preferences with scalar value validation; rows='+str(singles_count),flush=True)
                        elif table=='tabHas Role':
                            need(sql(role_projection+' ORDER BY 1',restore)==sql(role_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET),'Page/report role restore differs')
                            need(int(sql('SELECT COUNT(*) FROM '+role_table,restore))==role_count,'Page/report role count differs')
                            need(sql('SELECT COUNT(*) FROM '+role_table+' WHERE NOT ('+role_filter+') OR parenttype IS NULL OR parentfield IS NULL',restore)=='0','Unexpected role scope restored')
                            need(sql(role_full_projection+' ORDER BY 1',restore)==sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET),'Full restored role row differs')
                            for parent in role_parents:
                                need(sql('SELECT COUNT(*) FROM '+role_table+' r LEFT JOIN '+quoted('tab'+parent)+" p ON r.parent=p.name WHERE r.parenttype='"+parent+"' AND p.name IS NULL",restore)=='0','Restored orphan role parent: '+parent)
                            need(sql('SELECT COUNT(*) FROM '+role_table+' r LEFT JOIN '+quoted('tabRole')+' p ON r.role=p.name WHERE p.name IS NULL',restore)=='0','Restored orphan role reference')
                            print('PASS: full role row hashes and restored parent/role integrity; all residual scopes classified',flush=True)
                            print('PASS: private standard non-user role assignments; rows='+str(role_count),flush=True)
                        elif table=='tabDefaultValue':
                            fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION"))
                            projection='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+default_table
                            need(sql(projection+' ORDER BY 1',restore)==sql(projection+' WHERE '+default_filter+' ORDER BY 1',TARGET),'Filtered default rows differ')
                            need(int(sql('SELECT COUNT(*) FROM '+default_table,restore))==default_count,'Filtered default count differs')
                            print('PASS: private filtered global defaults; rows='+str(default_count),flush=True)
                        else:
                            need(sql('SELECT COUNT(*) FROM '+quoted(table),restore)=='0','Non-allowlisted rows restored: '+table)
                    need(sql('SELECT HEX(patch) FROM '+quoted('tabPatch Log')+' ORDER BY BINARY HEX(patch)',restore)==oracle,'Restored patch provenance differs')
                    need(sql('SELECT COUNT(*) FROM '+quoted('tabPatch Log')+' WHERE COALESCE(skipped,0)<>0',restore)=='0','Restored skipped patch marker')
                    print('PASS: independent schema and seventy-three allowlisted tables including 771 native patch markers; separately filtered global defaults, selected singleton fields and standard non-user roles; all other tables empty',flush=True)

                    account_code="""import sys,secrets
import frappe
from frappe.utils.install import install_basic_docs
from frappe.utils.password import update_password,check_password
from frappe.permissions import AUTOMATIC_ROLES
from frappe.desk.page.setup_wizard.setup_wizard import add_all_roles_to
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    lock_name='ccpc-restored-accounts:'+sys.argv[1]
    if frappe.db.sql('SELECT GET_LOCK(%s,10)',(lock_name,))[0][0]!=1:
        print('CCPC_ACCOUNT_LOCK_UNAVAILABLE',flush=True)
        sys.exit(23)
    users=set(frappe.get_all('User',pluck='name'))
    auth=frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))[0][0]
    if users=={'Administrator','Guest'} and auth==1:
        # A matching user count alone does not establish completed initialization.
        if (frappe.db.count('Sessions')!=0
                or frappe.db.count('Has Role',{'parenttype':'User','parentfield':'roles'})!=46
                or not frappe.db.exists('Has Role',{'parent':'Administrator','parenttype':'User','parentfield':'roles','role':'System Manager'})
                or set(frappe.get_roles('Guest'))!={'Guest'}):
            print('CCPC_ACCOUNT_PARTIAL_STATE',flush=True)
            sys.exit(24)
        print('CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED',flush=True)
        sys.exit(0)
    if users or auth!=0 or frappe.db.count('Sessions')!=0:
        print('CCPC_ACCOUNT_PARTIAL_STATE',flush=True)
        sys.exit(24)
    frappe.flags.in_install='frappe'
    install_basic_docs()
    frappe.get_doc('User','Administrator').add_roles(*sorted(AUTOMATIC_ROLES))
    add_all_roles_to('Administrator')
    fresh=secrets.token_hex(32)
    original=sys.stdin.readline().strip()
    assert original and fresh!=original
    update_password('Administrator',fresh)
    frappe.flags.in_install=False
    assert set(frappe.get_all('User',pluck='name'))=={'Administrator','Guest'}
    assert check_password('Administrator',fresh)=='Administrator'
    for wrong in (original,secrets.token_hex(32)):
        try:
            check_password('Administrator',wrong)
        except frappe.AuthenticationError:
            pass
        else:
            raise RuntimeError('Wrong password accepted')
    assert set(frappe.get_roles('Guest'))=={'Guest'}
    assert 'System Manager' in frappe.get_roles('Administrator')
    assert frappe.db.count('Sessions')==0
    frappe.db.commit()
    print('CCPC_RESTORED_ACCOUNTS_PASS',flush=True)
finally:
    frappe.destroy()
"""
                    restore_account='ci_restore_'+secrets.token_hex(8)
                    restore_password=secrets.token_hex(32)
                    restore_identity="'"+restore_account+"'@'%'"
                    need(restore_account!=account and restore_password!=password,'Restore credential collision')
                    root_private('CREATE USER '+restore_identity+" IDENTIFIED BY '"+restore_password+"';")
                    def restored_login(database,secret=restore_password):
                        return subprocess.run(['mariadb','--no-defaults','--protocol=tcp','--host=127.0.0.1','--port=3306','--user='+restore_account,'--connect-timeout=5','--batch','--skip-column-names','--database='+database],input='SELECT DATABASE();',text=True,env=dict(env,MYSQL_PWD=secret),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
                    try:
                        root_private('GRANT ALL PRIVILEGES ON '+quoted(restore)+'.* TO '+restore_identity+';')
                        login=restored_login(restore)
                        need(login.returncode==0 and login.stdout.strip()==restore,'Independent restore login failed')
                        rejected(restored_login(SOURCE),(1044,),'Restore credential accesses original database')
                        rejected(restored_login(TARGET),(1044,),'Restore credential accesses reconstruction database')
                        rejected(restored_login(restore,password),(1045,),'Reconstruction password accepted by restore account')
                        rejected(ordinary('SELECT 1;',db=restore),(1044,),'Reconstruction credential accesses restore database')
                        # Independently restore the identical private seed while A exists.
                        # This gate is SQL-only; full independent runtime/Redis is a later gate.
                        second='ci_ccpc_baseline_repeat_review'
                        need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+second+"'")=='0','Repeat schema already exists')
                        sql('CREATE DATABASE '+second+' CHARACTER SET '+charset+' COLLATE '+collation)
                        try:
                            for path in (schema,data,default_data,singles_data,role_data):
                                with path.open('rb') as inp:
                                    result=subprocess.run(cli+['--database='+second],stdin=inp,env=env,timeout=60,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                                need(result.returncode==0,'Second private seed restore failed')
                            for name,definition in source_sequences.items():
                                reported,separator,ddl=definition.partition('\t')
                                need(separator and reported==name and ddl.startswith('CREATE SEQUENCE '+quoted(name)+' ') and ';' not in ddl and '\n' not in ddl and '\r' not in ddl,'Unexpected repeat sequence definition')
                                sql(ddl,second)
                            need(layout(second)==layout(restore)==original,'Repeat schema differs')
                            for table in names:
                                fields=tuple(row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+TARGET+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION"))
                                projection='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                                need(sql(projection,second)==sql(projection,restore),'Repeat seed row mismatch: '+table)
                            second_account='ci_repeat_'+secrets.token_hex(8)
                            second_password=secrets.token_hex(32)
                            second_identity="'"+second_account+"'@'%'"
                            need(second_account not in (account,restore_account) and second_password not in (password,restore_password),'Repeat credential collision')
                            root_private('CREATE USER '+second_identity+" IDENTIFIED BY '"+second_password+"';")
                            def second_login(database):
                                return subprocess.run(['mariadb','--no-defaults','--protocol=tcp','--host=127.0.0.1','--port=3306','--user='+second_account,'--connect-timeout=5','--batch','--skip-column-names','--database='+database],input='SELECT DATABASE();',text=True,env=dict(env,MYSQL_PWD=second_password),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
                            try:
                                root_private('GRANT ALL PRIVILEGES ON '+quoted(second)+'.* TO '+second_identity+';')
                                login=second_login(second)
                                need(login.returncode==0 and login.stdout.strip()==second,'Repeat credential login failed')
                                for forbidden in (SOURCE,TARGET,restore):
                                    rejected(second_login(forbidden),(1044,),'Repeat credential crossed database boundary')
                                rejected(restored_login(second),(1044,),'First restore credential accesses second')
                                # Native read-only database connection and isolated cache exercise.
                                (Path(temp)/'logs').mkdir(mode=0o700,exist_ok=True)
                                repeat_sites=Path(temp)/'repeat-sites'
                                repeat_sites.mkdir(mode=0o700)
                                repeat_site=repeat_sites/'ci-repeat.localhost'
                                repeat_site.mkdir(mode=0o700)
                                (repeat_sites/'apps.txt').write_text('frappe\nerpnext\n')
                                for rel in ('public/files','private/files','private/backups','locks','logs'):
                                    (repeat_site/rel).mkdir(parents=True,exist_ok=True)
                                write_config(repeat_sites/'common_site_config.json',dict(redis_cache=endpoints[4],redis_queue=endpoints[5],redis_socketio=endpoints[5],developer_mode=0))
                                write_config(repeat_site/'site_config.json',dict(db_name=second,db_user=second_account,db_password=second_password,db_type='mariadb',db_host='127.0.0.1',db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1))
                                def repeat_stats(rid):
                                    raw=subprocess.check_output(docker+['exec',rid,'redis-cli','INFO','commandstats'],text=True,timeout=10)
                                    return {m.group(1):int(m.group(2)) for line in raw.splitlines() if (m:=re.fullmatch(r'cmdstat_([^:]+):calls=([0-9]+),.*',line)) and m.group(1)!='info'}
                                other_stats=[repeat_stats(rid) for rid in redis_ids[:4]]
                                probe="""import frappe,sys
stage='init'
try:
    from frappe.utils.background_jobs import get_queue
    frappe.init('ci-repeat.localhost',sites_path='.')
    stage='connect'
    frappe.connect()
    stage='identity'
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    stage='scheduler'
    assert frappe.conf.pause_scheduler and frappe.conf.disable_scheduler
    stage='empty_accounts'
    assert frappe.db.count('User')==0 and frappe.db.count('Sessions')==0
    stage='cache_write'
    frappe.cache.set_value('ccpc_repeat_probe','isolated')
    stage='cache_read'
    assert frappe.cache.get_value('ccpc_repeat_probe')=='isolated'
    stage='queue'
    assert not any(get_queue(n).count for n in ('short','default','long'))
    stage='destroy'
    frappe.destroy()
except Exception as exc:
    print('CCPC_REPEAT_DIAG '+stage+' '+type(exc).__name__,flush=True)
    sys.exit(1)
"""
                                result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',probe,second],cwd=repeat_sites,env=child_env,capture_output=True,text=True,timeout=60)
                                for line in result.stdout.splitlines():
                                    if re.fullmatch(r'CCPC_REPEAT_DIAG (?:init|connect|identity|scheduler|empty_accounts|cache_write|cache_read|queue|destroy) (?:AssertionError|AttributeError|TypeError|ValueError|OperationalError|ProgrammingError|AuthenticationError|DoesNotExistError|KeyError|ConnectionError|ModuleNotFoundError|ImportError|RuntimeError|PermissionError|FileNotFoundError)',line):
                                        print(line,flush=True)
                                need(result.returncode==0,'Second native isolated runtime probe failed')
                                need([repeat_stats(rid) for rid in redis_ids[:4]]==other_stats,'Second runtime touched another Redis endpoint')
                                need(int(subprocess.check_output(docker+['exec',redis_ids[4],'redis-cli','DBSIZE'],text=True,timeout=5).strip())>0,'Second cache not exercised')
                                print('PASS: second native database connection and independent Redis cache/queue probe',flush=True)
                                # Reuse the exact accepted native account initializer for B.
                                repeat_account_code=account_code.replace('ci-restored.localhost','ci-repeat.localhost')
                                compile(repeat_account_code,'<repeat-accounts>','exec')
                                for marker in ('CCPC_RESTORED_ACCOUNTS_PASS','CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED'):
                                    result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',repeat_account_code,second],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=repeat_sites,env=child_env,text=True,capture_output=True,timeout=120)
                                    need(result.returncode==0 and marker in result.stdout.splitlines(),'Second native account initialization or replay failed')
                                need(builtin_roles(second)==source_roles,'Second native user roles differ')
                                need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),second)=='1','Second native auth inventory differs')
                                need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='0','Second bootstrap changed first auth inventory')
                                need(sql('SELECT COUNT(*) FROM '+quoted('tabUser'),restore)=='0','Second bootstrap changed first user inventory')
                                need([repeat_stats(rid) for rid in redis_ids[:4]]==other_stats,'Second bootstrap touched another Redis endpoint')
                                print('PASS: second independent native account bootstrap and guarded replay',flush=True)
                                repeat_http_code="""import sys,secrets,os
import frappe
from frappe.utils.password import update_password
from frappe.app import application
from werkzeug.test import Client
from werkzeug.wrappers import Response
site='ci-repeat.localhost'
print('CCPC_HTTP_STAGE_INIT',flush=True)
frappe.init(site,sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    policy=frappe.get_doc('System Settings')
    assert policy.allow_consecutive_login_attempts==10
    assert policy.allow_login_after_fail==60
    fresh=secrets.token_hex(32)
    update_password('Administrator',fresh)
    frappe.db.commit()
finally:
    frappe.destroy()
print('CCPC_HTTP_STAGE_CLIENT',flush=True)
client=Client(application,Response)
base='http://'+site
# Observe only TypeError propagation coordinates, not exception values or locals.
from collections import deque
import re
type_frames=deque(maxlen=32)
def observe(frame,event,arg):
    if event=='exception' and arg[0] is TypeError:
        match=re.search(r'(?:^|/)frappe/((?:frappe/)?[A-Za-z0-9_/]+[.]py)


                            finally:
                                root_private('DROP USER '+second_identity+';')
                            rejected(second_login(second),(1045,),'Revoked repeat credential still authenticates')
                        finally:
                            sql('DROP DATABASE '+second)
                        need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+second+"'")=='0','Repeat schema cleanup failed')
                        need(restored_login(restore).returncode==0,'First restore lost access after second cleanup')
                        print('PASS: independent second private seed SQL restore, exact rows, credential isolation and teardown',flush=True)
                        # Fresh site config and native account creation, never a user/auth dump.
                        (Path(temp)/'logs').mkdir(mode=0o700,exist_ok=True)
                        restore_sites=Path(temp)/'account-sites'
                        restore_sites.mkdir(mode=0o700)
                        restore_site=restore_sites/'ci-restored.localhost'
                        restore_site.mkdir(mode=0o700)
                        (restore_sites/'apps.txt').write_text('frappe\nerpnext\n')
                        for rel in ('public/files','private/files','private/backups','locks','logs'):
                            (restore_site/rel).mkdir(parents=True,exist_ok=True)
                        # Dedicated Redis processes for the restored site; never reuse target cache/queue.
                        write_config(restore_sites/'common_site_config.json',dict(redis_cache=endpoints[2],redis_queue=endpoints[3],redis_socketio=endpoints[3],developer_mode=0))
                        for rid in redis_ids[2:4]:
                            need(subprocess.check_output(docker+['exec',rid,'redis-cli','DBSIZE'],text=True,timeout=5).strip()=='0','Restore Redis not empty before native initialization')
                        def redis_fingerprint(rid):
                            # Redis DEBUG DIGEST is disabled by default; use private
                            # key inventory only, never log key names or values.
                            return subprocess.check_output(docker+['exec',rid,'redis-cli','--scan'],timeout=10).splitlines()
                        target_keys=[sorted(redis_fingerprint(rid)) for rid in redis_ids[:2]]
                        # These dedicated synthetic target services should be idle.
                        # Track every command count except our own read-only probes.
                        def command_counts(rid):
                            raw=subprocess.check_output(docker+['exec',rid,'redis-cli','INFO','commandstats'],text=True,timeout=10)
                            result={}
                            for line in raw.splitlines():
                                match=re.fullmatch(r'cmdstat_([^:]+):calls=([0-9]+),.*',line)
                                if match and match.group(1) not in ('info','scan','dump'):
                                    result[match.group(1)]=int(match.group(2))
                            return result
                        def key_values(rid):
                            # Binary-safe Redis DUMP via Python client in the pinned bench.
                            # Only digest maps are returned to the private parent process.
                            idx=redis_ids.index(rid)
                            code="import redis,sys,hashlib,json; r=redis.Redis.from_url(sys.argv[1]); print(json.dumps({k.hex():hashlib.sha256(v).hexdigest() for k in r.scan_iter() if (v:=r.dump(k)) is not None},sort_keys=True))"
                            result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',code,endpoints[idx]],capture_output=True,text=True,timeout=30)
                            need(result.returncode==0,'Private Redis value digest failed')
                            return json.loads(result.stdout)
                        target_values=[key_values(rid) for rid in redis_ids[:2]]
                        target_commands=[command_counts(rid) for rid in redis_ids[:2]]
                        write_config(restore_site/'site_config.json',dict(db_name=restore,db_user=restore_account,db_password=restore_password,db_type='mariadb',db_host='127.0.0.1',db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1))
                        compile(account_code,'<restored-accounts>','exec')
                        # Kill a fresh initializer after acquiring its database lock and
                        # making an uncommitted native account write, before normal bootstrap.
                        interrupted_code=account_code.replace("    install_basic_docs()", """    frappe.get_doc(dict(doctype='User',email='ccpc-interrupted@example.invalid',first_name='Interrupted',enabled=0,send_welcome_email=0)).insert(ignore_permissions=True)
    print('CCPC_INTERRUPTED_WRITE_READY',flush=True)
    sys.stdin.readline()
    raise RuntimeError('Interruption fixture was not killed')""",1)
                        compile(interrupted_code,'<interrupted-accounts>','exec')
                        interruption_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        interruption_hashes={}
                        for table in interruption_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing interruption table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            interruption_hashes[table]=(query,sql(query,restore))
                        interrupted=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',interrupted_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([interrupted.stdout],[],[],60)[0]),'Interrupted initializer readiness timeout')
                            need(interrupted.stdout.readline().strip()=='CCPC_INTERRUPTED_WRITE_READY','Interrupted initializer did not reach write boundary')
                            interrupted.kill()
                            interrupted.communicate(timeout=30)
                            need(interrupted.returncode==-9,'Initializer was not forcibly interrupted')
                        finally:
                            if interrupted.poll() is None:
                                interrupted.kill()
                                interrupted.communicate()
                        for table,(query,prior) in interruption_hashes.items():
                            need(sql(query,restore)==prior,'Interrupted initializer left protected rows in '+table)
                        print('PASS: forced precommit initializer interruption rolled back protected rows',flush=True)
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        fresh_start=Barrier(3,timeout=20)
                        def fresh_attempt():
                            fresh_start.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            fresh_attempts=[pool.submit(fresh_attempt) for _ in range(2)]
                            fresh_start.wait()
                            fresh_results=[attempt.result() for attempt in fresh_attempts]
                        for result in fresh_results:
                            if result.returncode!=0:
                                print('Concurrent fresh account diagnostic: returncode='+str(result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',result.stderr)),flush=True)
                        need(all(result.returncode==0 for result in fresh_results),'Concurrent fresh account initialization failed')
                        need(sum('CCPC_RESTORED_ACCOUNTS_PASS' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one fresh initializer')
                        need(sum('CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one guarded initializer')
                        print('PASS: concurrent fresh account initialization; exactly one creator and one guarded replay',flush=True)
                        need(builtin_roles(restore)==source_roles,'Restored built-in user roles differ')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Unexpected restored auth inventory')
                        need(sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',restore)==sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET),'Account bootstrap changed standard roles')
                        print('PASS: independent restored native accounts and 46 user roles; fresh password accepted, original/wrong rejected',flush=True)
                        # Exercise native permission evaluation in the restored site.
                        permission_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    frappe.set_user('Guest')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert not frappe.has_permission(dt,ptype='write'), 'Guest write permission: '+dt
    assert not frappe.has_permission('User',ptype='create')
    frappe.set_user('Administrator')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert frappe.has_permission(dt,ptype='read'), 'Administrator read permission: '+dt
    assert frappe.db.count('Sessions')==0
    frappe.db.rollback()
    print('CCPC_RESTORED_PERMISSIONS_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        compile(permission_code,'<restored-permissions>','exec')
                        permission_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',permission_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        if permission_result.returncode!=0:
                            print('Restored permission diagnostic: returncode='+str(permission_result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',permission_result.stderr)),flush=True)
                        need(permission_result.returncode==0 and 'CCPC_RESTORED_PERMISSIONS_PASS' in permission_result.stdout.splitlines(),'Restored native permission evaluation failed')
                        need(builtin_roles(restore)==source_roles,'Permission evaluation changed user roles')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Permission evaluation changed auth inventory')
                        need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),restore)=='0','Permission evaluation created sessions')
                        print('PASS: restored native Guest write denial and Administrator read permission; no session or role changes',flush=True)
                        # Repeat-safe account initialization gate: existing accounts must
                        # never trigger password rotation or native installer replay.
                        repeat_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    def initialize_guard():
        users=set(frappe.get_all('User',pluck='name'))
        auth=frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))[0][0]
        if users=={'Administrator','Guest'} and auth==1:
            return 'already-initialized'
        if users or auth:
            raise RuntimeError('Partial account inventory')
        return 'empty'
    assert initialize_guard()=='already-initialized'
    assert initialize_guard()=='already-initialized'
    frappe.db.rollback()
    print('CCPC_REPEAT_GUARD_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        protected_account_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        account_hashes={}
                        for table in protected_account_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing protected account table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            account_hashes[table]=(query,sql(query,restore))
                        repeat_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',repeat_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(repeat_result.returncode==0 and 'CCPC_REPEAT_GUARD_PASS' in repeat_result.stdout.splitlines(),'Restored repeat account guard failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Repeat account guard changed '+table)
                        print('PASS: repeat account guard preserves full user/auth/role/session rows',flush=True)
                        for attempt in range(2):
                            replay=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Actual account initializer replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Actual initializer replay changed '+table)
                        print('PASS: actual account initializer replay preserves full protected rows',flush=True)
                        # Concurrent replay against the same restored database.
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        start_replay=Barrier(3,timeout=20)
                        def concurrent_replay():
                            start_replay.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            attempts=[pool.submit(concurrent_replay) for _ in range(2)]
                            start_replay.wait()
                            for attempt in attempts:
                                replay=attempt.result()
                                need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Concurrent account replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Concurrent initializer replay changed '+table)
                        print('PASS: two concurrent account initializer replays preserve full protected rows',flush=True)
                        lock_code="""import sys,subprocess
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    lock='ccpc-restored-accounts:'+sys.argv[1]
    assert frappe.db.sql('SELECT GET_LOCK(%s,10)',(lock,))[0][0]==1
    print('CCPC_LOCK_HELD',flush=True)
    assert sys.stdin.readline().strip()=='release'
    assert frappe.db.sql('SELECT RELEASE_LOCK(%s)',(lock,))[0][0]==1
finally:
    frappe.destroy()
"""
                        holder=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',lock_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([holder.stdout],[],[],30)[0]),'Lock holder readiness timeout')
                            need(holder.stdout.readline().strip()=='CCPC_LOCK_HELD','Lock holder failed')
                            blocked=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(blocked.returncode==23 and 'CCPC_ACCOUNT_LOCK_UNAVAILABLE' in blocked.stdout.splitlines(),'Initializer did not fail closed under lock contention')
                            holder.communicate(input='release\n',timeout=30)
                            need(holder.returncode==0,'Lock holder release failed')
                        finally:
                            if holder.poll() is None:
                                holder.kill()
                                holder.communicate()
                        recovered=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(recovered.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in recovered.stdout.splitlines(),'Initializer did not recover after lock release')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Lock contention changed '+table)
                        print('PASS: forced account lock timeout fails closed; release permits retry without protected row changes',flush=True)
                        # Temporarily rename only the synthetic Guest row to simulate an incomplete
                        # inventory without deleting credentials or changing role assignments.
                        need(sql("SELECT COUNT(*) FROM tabUser WHERE name='CCPC-PARTIAL-GUEST'",restore)=='0','Partial fixture name collision')
                        sql("UPDATE tabUser SET name='CCPC-PARTIAL-GUEST' WHERE name='Guest'",restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Partial account state not explicitly rejected')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial rejection changed '+table)
                        finally:
                            sql("UPDATE tabUser SET name='Guest' WHERE name='CCPC-PARTIAL-GUEST'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial fixture cleanup changed '+table)
                        print('PASS: partial account inventory rejected without protected row changes; fixture restored',flush=True)
                        # Simulate a committed but incomplete role inventory with both users intact.
                        role_filter="parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='System Manager'"
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE "+role_filter,restore)=='1','Expected unique System Manager assignment')
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE role='CCPC-PARTIAL-ROLE'",restore)=='0','Partial role fixture collision')
                        sql("UPDATE `tabHas Role` SET role='CCPC-PARTIAL-ROLE' WHERE "+role_filter,restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Incomplete role inventory accepted as initialized')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial role rejection changed '+table)
                        finally:
                            sql("UPDATE `tabHas Role` SET role='System Manager' WHERE parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='CCPC-PARTIAL-ROLE'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial role cleanup changed '+table)
                        print('PASS: incomplete Administrator role inventory rejected despite matching user and auth counts',flush=True)
                        # Exercise the real WSGI HTTP request stack on the private restored site.
                        # No listener, external traffic, credential export or session publication.
                        http_code="""import sys,secrets,os
import frappe
from frappe.utils.password import update_password
from frappe.app import application
from werkzeug.test import Client
from werkzeug.wrappers import Response
site='ci-restored.localhost'
print('CCPC_HTTP_STAGE_INIT',flush=True)
frappe.init(site,sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    policy=frappe.get_doc('System Settings')
    assert policy.allow_consecutive_login_attempts==10
    assert policy.allow_login_after_fail==60
    fresh=secrets.token_hex(32)
    update_password('Administrator',fresh)
    frappe.db.commit()
finally:
    frappe.destroy()
print('CCPC_HTTP_STAGE_CLIENT',flush=True)
client=Client(application,Response)
base='http://'+site
# Observe only TypeError propagation coordinates, not exception values or locals.
from collections import deque
import re
type_frames=deque(maxlen=32)
def observe(frame,event,arg):
    if event=='exception' and arg[0] is TypeError:
        match=re.search(r'(?:^|/)frappe/((?:frappe/)?[A-Za-z0-9_/]+[.]py)$',frame.f_code.co_filename)
        if match:
            path=match.group(1)
            if not path.startswith('frappe/'):
                path='frappe/'+path
            name=frame.f_code.co_name
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*|<module>',name):
                type_frames.append((path,frame.f_lineno,name))
    return observe
sys.settrace(observe)
try:
    response=client.post('/api/method/login',data={'usr':'Administrator','pwd':fresh},base_url=base)
finally:
    sys.settrace(None)
if response.status_code!=200:
    for path,line,name in dict.fromkeys(type_frames):
        print('CCPC_HTTP_FRAME '+path+' '+str(line)+' '+name,flush=True)
print('CCPC_HTTP_LOGIN_STATUS_'+str(response.status_code),flush=True)
if response.status_code!=200:
    # Frappe JSON errors expose exc_type; never print exception messages or tracebacks.
    payload=response.get_json(silent=True)
    if isinstance(payload,dict):
        import re,json
        trace=payload.get('exc')
        if isinstance(trace,str):
            try:
                trace=json.loads(trace)
            except ValueError:
                trace=[trace]
        if isinstance(trace,list):
            for entry in trace[:4]:
                if isinstance(entry,str):
                    frames=re.findall(r'File "([^"]+)", line ([0-9]+), in ([A-Za-z_][A-Za-z0-9_]*|<module>)',entry)
                    for path,line,func in frames[-12:]:
                        match=re.search(r'/apps/frappe/(frappe/[A-Za-z0-9_/]+[.]py)$',path)
                        if match:
                            print('CCPC_HTTP_FRAME '+match.group(1)+' '+line+' '+func,flush=True)
        kind=payload.get('exc_type')
        if isinstance(kind,str) and kind in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ProgrammingError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','AuthenticationError','SessionStopped','MandatoryError','LinkValidationError','InternalError','DatabaseError','DataError','IntegrityError','NotImplementedError','ValueError','SiteNotSpecifiedError','RedisConnectionError','ConnectionError'}:
            print('CCPC_HTTP_SERVER_EXCEPTION_'+kind,flush=True)
        else:
            print('CCPC_HTTP_SERVER_EXCEPTION_UNCLASSIFIED',flush=True)
    else:
        print('CCPC_HTTP_SERVER_NON_JSON',flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Logged In'
response=client.get('/api/method/frappe.auth.get_logged_user',base_url=base)
print('CCPC_HTTP_IDENTITY_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Administrator'
response=client.get('/api/resource/User/Administrator',base_url=base)
print('CCPC_HTTP_RESOURCE_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json()['data']['name']=='Administrator'
# Independent anonymous and wrong-password clients must not inherit the session.
anonymous=Client(application,Response)
denied=anonymous.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_ANONYMOUS_DENIED',flush=True)
wrong=Client(application,Response)
denied=wrong.post('/api/method/login',data={'usr':'Administrator','pwd':secrets.token_hex(32)},base_url=base)
assert denied.status_code in (401,403)
denied=wrong.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_WRONG_PASSWORD_DENIED',flush=True)
# Replay the old session cookie in a separate client after native logout.
sid=client.get_cookie('sid',domain=site)
assert sid and sid.value not in ('','Guest')
response=client.post('/api/method/logout',base_url=base)
assert response.status_code==200
denied=client.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
replay=Client(application,Response)
replay.set_cookie('sid',sid.value,domain=site)
denied=replay.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_LOGOUT_REPLAY_DENIED',flush=True)
# Exercise an actual loopback TCP listener, not just Werkzeug's in-process client.
from werkzeug.serving import make_server
import threading
import requests
server=make_server('127.0.0.1',0,application)
thread=threading.Thread(target=server.serve_forever,daemon=True)
thread.start()
try:
    url='http://127.0.0.1:'+str(server.server_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/method/frappe.auth.get_logged_user',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_LOOPBACK_PASS',flush=True)
finally:
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()
    assert not thread.is_alive()
# Real Gunicorn worker process on an inherited private loopback socket.
import socket,subprocess,time
from pathlib import Path
with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
    listener.bind(('127.0.0.1',0))
    listener.listen(128)
    port=listener.getsockname()[1]
    fd=listener.fileno()
    gunicorn=Path(sys.executable).parent/'gunicorn'
    assert gunicorn.is_file()
    with open(os.devnull,'wb') as sink:
        process=subprocess.Popen([str(gunicorn),'--bind','fd://'+str(fd),'--workers','2','--timeout','30','--max-requests','1','frappe.app:application'],pass_fds=(fd,),stdout=sink,stderr=sink)
        try:
            url='http://127.0.0.1:'+str(port)
            with requests.Session() as network:
                network.trust_env=False
                network.headers.update({'Host':site})
                for attempt in range(30):
                    assert process.poll() is None
                    try:
                        denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        break
                    except requests.exceptions.RequestException:
                        time.sleep(.25)
                else:
                    raise RuntimeError('Gunicorn readiness failed')
                assert denied.status_code in (401,403)
                response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                # Observe actual Linux child process identities, not just configuration.
                children_path=Path('/proc')/str(process.pid)/'task'/str(process.pid)/'children'
                def worker_ids():
                    return {int(pid) for pid in children_path.read_text().split()}
                observed_workers=worker_ids()
                assert observed_workers
                initial_workers=set(observed_workers)
                for _ in range(4):
                    response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                    assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                    observed_workers.update(worker_ids())
                for _ in range(40):
                    observed_workers.update(worker_ids())
                    if observed_workers-initial_workers and len(observed_workers)>=3:
                        break
                    time.sleep(.1)
                assert observed_workers-initial_workers and len(observed_workers)>=3
                print('CCPC_HTTP_GUNICORN_PID_CHANGE_PASS',flush=True)
                print('CCPC_HTTP_GUNICORN_RECYCLE_PASS',flush=True)
                response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            # Hosted Linux Docker nginx, host networking only for loopback upstream.
            # No external listener, no site files or credentials mounted.
            import tempfile
            docker=['docker','--host','unix:///var/run/docker.sock']
            image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
            with tempfile.TemporaryDirectory(prefix='ccpc-nginx-') as tmp:
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1',0))
                    proxy_port=probe.getsockname()[1]
                config=Path(tmp)/'nginx.conf'
                config.write_text('events {} http { access_log off; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(port)+'; } } }')
                config.chmod(0o644)
                rid=subprocess.check_output(docker+['run','-d','--rm','--network','host','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly',image],stderr=subprocess.DEVNULL,text=True,timeout=90).strip()
                assert re.fullmatch('[0-9a-f]{64}',rid)
                try:
                    proxy='http://127.0.0.1:'+str(proxy_port)
                    with requests.Session() as network:
                        network.trust_env=False
                        network.headers.update({'Host':site})
                        for _ in range(30):
                            try:
                                denied=network.get(proxy+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                                if denied.status_code in (401,403):
                                    break
                            except requests.exceptions.RequestException:
                                pass
                            time.sleep(.25)
                        else:
                            raise RuntimeError('Private nginx readiness failed')
                        response=network.post(proxy+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json().get('message')=='Logged In'
                        response=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                        response=network.post(proxy+'/api/method/logout',timeout=15,allow_redirects=False)
                        assert response.status_code==200
                        denied=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert denied.status_code in (401,403)
                    print('CCPC_HTTP_NGINX_PASS',flush=True)
                finally:
                    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
            print('CCPC_HTTP_GUNICORN_PASS',flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError('Gunicorn graceful shutdown failed')
            assert process.returncode==0
print('CCPC_HTTP_GUNICORN_STOP_PASS',flush=True)
# First containerized backend gate: private host loopback only.
print('CCPC_HTTP_BACKEND_STAGE_INIT',flush=True)
image=os.environ['CCPC_POPULATED_IMAGE']
assert re.fullmatch('sha256:[0-9a-f]{64}',image)
docker=['docker','--host','unix:///var/run/docker.sock']
with socket.socket() as probe:
    probe.bind(('127.0.0.1',0))
    backend_port=probe.getsockname()[1]
root=Path.cwd()
bench_root='/home/frappe/frappe-bench'
# Match the previously accepted runtime UID. Grant access only to the
# disposable restored tree, retaining private file modes.
assert os.getuid()!=0
assert root.name=='account-sites' and root.parent.name.startswith('restore-review-')
assert not any(p.is_symlink() for p in root.rglob('*'))
ownership_paths=[root,root.parent/'logs',*root.rglob('*'),*(root.parent/'logs').rglob('*')]
# ACLs preserve host ownership and grant only the known container identity.
subprocess.run(['setfacl','-m','u:1000:rwx',str(root),str(root.parent/'logs')],check=True,capture_output=True,timeout=15)
for path in ownership_paths[2:]:
    subprocess.run(['setfacl','-m','u:1000:'+('rwx' if path.is_dir() else 'rw-'),str(path)],check=True,capture_output=True,timeout=15)
print('CCPC_HTTP_BACKEND_STAGE_CREATE',flush=True)
created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','127.0.0.1:'+str(backend_port),'--workers','1','--timeout','30','frappe.app:application'],text=True,capture_output=True,timeout=30)
if created.returncode:
    print('CCPC_HTTP_BACKEND_CREATE_EXIT_'+str(created.returncode),flush=True)
    for token,kind in (('invalid mount config','MOUNT_CONFIG'),('bind source path does not exist','MOUNT_MISSING'),('permission denied','PERMISSION'),('no such file or directory','FILE_MISSING'),('unable to find user','USER'),('executable file not found','EXECUTABLE'),('address already in use','ADDRESS'),('no such image','IMAGE'),('invalid reference format','IMAGE_FORMAT'),('OCI runtime create failed','OCI'),('not a directory','NOT_DIRECTORY')):
        if token in created.stderr.lower():
            print('CCPC_HTTP_BACKEND_CREATE_DIAG_'+kind,flush=True)
    raise RuntimeError('Container backend creation failed')
rid=created.stdout.strip()
assert re.fullmatch('[0-9a-f]{64}',rid)
print('CCPC_HTTP_BACKEND_STAGE_CREATED',flush=True)
try:
    started=subprocess.run(docker+['start',rid],capture_output=True,text=True,timeout=30)
    if started.returncode:
        print('CCPC_HTTP_BACKEND_START_EXIT_'+str(started.returncode),flush=True)
        for token,kind in (('chdir','CHDIR'),('permission denied','PERMISSION'),('exec','EXEC'),('mount','MOUNT'),('OCI runtime','OCI'),('no such file','FILE_MISSING')):
            if token.lower() in started.stderr.lower():
                print('CCPC_HTTP_BACKEND_START_DIAG_'+kind,flush=True)
        raise RuntimeError('Container backend start failed')
    print('CCPC_HTTP_BACKEND_STAGE_STARTED',flush=True)
    url='http://127.0.0.1:'+str(backend_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        last_status=0
        for _ in range(40):
            try:
                denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                last_status=denied.status_code
                if denied.status_code in (401,403):
                    break
            except requests.exceptions.RequestException:
                pass
            time.sleep(.25)
        else:
            print('CCPC_HTTP_BACKEND_READY_STATUS_'+str(last_status),flush=True)
            state=subprocess.check_output(docker+['inspect','--format','{{.State.Status}} {{.State.ExitCode}}',rid],text=True,timeout=10).strip()
            if re.fullmatch(r'(?:created|running|exited|dead|restarting) [0-9]{1,3}',state):
                print('CCPC_HTTP_BACKEND_STATE '+state,flush=True)
            logs=subprocess.run(docker+['logs','--tail','100',rid],capture_output=True,text=True,timeout=10)
            for kind in ('PermissionError','ModuleNotFoundError','FileNotFoundError','OperationalError','TypeError','KeyError','Worker failed to boot','Address already in use'):
                if kind in logs.stdout or kind in logs.stderr:
                    print('CCPC_HTTP_BACKEND_DIAG '+kind,flush=True)
            raise RuntimeError('Container backend readiness failed')
        print('CCPC_HTTP_BACKEND_STAGE_READY',flush=True)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        print('CCPC_HTTP_BACKEND_LOGIN_STATUS_'+str(response.status_code),flush=True)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_CONTAINER_BACKEND_PASS',flush=True)
    # Exercise two actual containers together before moving to a private bridge.
    with tempfile.TemporaryDirectory(prefix='ccpc-restored-proxy-') as tmp:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0))
            proxy_port=probe.getsockname()[1]
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(backend_port)+'; } } }')
        config.chmod(0o644)
        proxy_image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
        proxy_created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','101:101','--read-only','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'],capture_output=True,text=True,timeout=30)
        assert proxy_created.returncode==0, 'Restored proxy creation failed'
        proxy_id=proxy_created.stdout.strip()
        assert re.fullmatch('[0-9a-f]{64}',proxy_id)
        try:
            subprocess.run(docker+['start',proxy_id],capture_output=True,check=True,timeout=30)
            proxy_url='http://127.0.0.1:'+str(proxy_port)
            with requests.Session() as via_proxy:
                via_proxy.trust_env=False
                via_proxy.headers.update({'Host':site})
                for _ in range(40):
                    try:
                        denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        if denied.status_code in (401,403):
                            break
                    except requests.exceptions.RequestException:
                        pass
                    time.sleep(.25)
                else:
                    raise RuntimeError('Restored proxy readiness failed')
                response=via_proxy.post(proxy_url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                response=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                response=via_proxy.post(proxy_url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            print('CCPC_HTTP_CONTAINER_PROXY_PASS',flush=True)
            subprocess.run(docker+['stop','-t','15',proxy_id],capture_output=True,check=True,timeout=25)
            assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',proxy_id],text=True,timeout=10).strip()=='0'
        finally:
            subprocess.run(docker+['rm','-f',proxy_id],capture_output=True,check=True,timeout=15)
        print('CCPC_HTTP_CONTAINER_PROXY_STOP_PASS',flush=True)
    subprocess.run(docker+['stop','-t','15',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25,check=True)
    assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',rid],text=True,timeout=10).strip()=='0'
finally:
    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
print('CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS',flush=True)
# Verify private bridge DNS, membership and HTTP with the same immutable images
# before attaching any database or Redis service to a new network.
import json
bridge_name='ccpc-restore-'+secrets.token_hex(8)
bridge_id=subprocess.check_output(docker+['network','create','--driver','bridge','--internal',bridge_name],text=True,timeout=20).strip()
assert re.fullmatch('[0-9a-f]{64}',bridge_id)
bridge_containers=[]
try:
    with tempfile.TemporaryDirectory(prefix='ccpc-bridge-proxy-') as tmp:
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_pass http://backend:8000; } } }')
        config.chmod(0o644)
        def bridge_create(args):
            cid=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--read-only']+args,text=True,timeout=30).strip()
            assert re.fullmatch('[0-9a-f]{64}',cid)
            bridge_containers.append(cid)
            return cid
        # No site files, credentials or service endpoints are mounted in this gate.
        backend=bridge_create(['--network-alias','backend','--user','1000:1000','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',"from http.server import BaseHTTPRequestHandler,HTTPServer; H=type('H',(BaseHTTPRequestHandler,),{'do_GET':lambda self:(self.send_response(200),self.end_headers(),self.wfile.write(b'ccpc-bridge-ok'))}); HTTPServer(('0.0.0.0',8000),H).serve_forever()"])
        subprocess.run(docker+['start',backend],capture_output=True,check=True,timeout=30)
        proxy=bridge_create(['--network-alias','frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
        subprocess.run(docker+['start',proxy],capture_output=True,check=True,timeout=30)
        net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
        assert net['Id']==bridge_id and net['Internal'] and net['Driver']=='bridge'
        assert set(net['Containers'])=={backend,proxy}
        for cid in bridge_containers:
            obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
            assert obj['State']['Running'] and set(obj['NetworkSettings']['Networks'])=={bridge_name}
            assert not obj['HostConfig']['PortBindings']
        for _ in range(30):
            check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',"import urllib.request; assert urllib.request.urlopen('http://frontend:8080/',timeout=2).read()==b'ccpc-bridge-ok'"],capture_output=True,timeout=5)
            if check.returncode==0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Private bridge HTTP failed')
        print('CCPC_HTTP_PRIVATE_BRIDGE_PASS',flush=True)
        # Attach only the exact hosted DB and dedicated restored Redis IDs.
        # The existing host endpoints remain intact; detach in reverse order.
        dependencies=[os.environ['CCPC_CI_DB_ID'],*sys.argv[2:4]]
        assert len(dependencies)==3 and len(set(dependencies))==3
        attached=[]
        originals={}
        try:
            for cid,alias in zip(dependencies,('database','restore-cache','restore-queue')):
                assert re.fullmatch('[0-9a-f]{64}',cid)
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert obj['Id']==cid and obj['State']['Running']
                originals[cid]=set(obj['NetworkSettings']['Networks'])
                assert bridge_name not in originals[cid]
                subprocess.run(docker+['network','connect','--alias',alias,bridge_id,cid],capture_output=True,check=True,timeout=20)
                attached.append(cid)
            net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
            assert set(net['Containers'])=={backend,proxy,*dependencies}
            # Read-only protocol probes: no database credentials, no Redis writes.
            probe_code="import socket,redis; s=socket.create_connection(('database',3306),5); assert len(s.recv(4))==4; s.close(); assert redis.Redis(host='restore-cache',socket_timeout=5).ping(); assert redis.Redis(host='restore-queue',socket_timeout=5).ping()"
            subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',probe_code],capture_output=True,check=True,timeout=20)
            print('CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS',flush=True)
            # Use the real restored site, with only endpoint fields changed.
            # Stop the application before restoring the original config bytes.
            common_path=root/'common_site_config.json'
            site_path=root/site/'site_config.json'
            originals_config={p:p.read_bytes() for p in (common_path,site_path)}
            app_id=None
            try:
                common=json.loads(originals_config[common_path])
                settings=json.loads(originals_config[site_path])
                assert settings['db_name']==sys.argv[1] and settings['db_host']=='127.0.0.1'
                assert settings['pause_scheduler']==1 and settings['disable_scheduler']==1
                common.update(redis_cache='redis://restore-cache:6379',redis_queue='redis://restore-queue:6379',redis_socketio='redis://restore-queue:6379')
                settings['db_host']='database'
                for path,value in ((common_path,common),(site_path,settings)):
                    path.write_text(json.dumps(value))
                app_id=subprocess.check_output(docker+['create','--network',bridge_name,'--network-alias','erpnext','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','0.0.0.0:8000','--workers','1','--timeout','30','frappe.app:application'],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',app_id)
                subprocess.run(docker+['start',app_id],capture_output=True,check=True,timeout=30)
                # Probe from the existing fixture, passing the synthetic password
                # only via stdin, never Docker argv or logs.
                auth_probe="import requests,sys,time; s=requests.Session(); s.trust_env=False; s.headers.update({'Host':'ci-restored.localhost'}); u='http://erpnext:8000'; p=sys.stdin.read(); r=s.get(u+'/api/resource/User/Administrator',timeout=5); assert r.status_code in (401,403); r=s.post(u+'/api/method/login',data={'usr':'Administrator','pwd':p},timeout=15); assert r.status_code==200 and r.json().get('message')=='Logged In'; r=s.get(u+'/api/resource/User/Administrator',timeout=15); assert r.status_code==200 and r.json()['data']['name']=='Administrator'; assert s.post(u+'/api/method/logout',timeout=15).status_code==200; assert s.get(u+'/api/resource/User/Administrator',timeout=5).status_code in (401,403)"
                ready_probe="import requests; r=requests.get('http://erpnext:8000/api/resource/User/Administrator',headers={'Host':'ci-restored.localhost'},timeout=2); assert r.status_code in (401,403)"
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored backend readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS',flush=True)
                # Route the same authenticated requests through a separate
                # nonroot nginx container on the internal network.
                ingress_config=Path(tmp)/'restored-nginx.conf'
                ingress_config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_set_header Host $http_host; proxy_pass http://erpnext:8000; } } }')
                ingress_config.chmod(0o644)
                ingress=bridge_create(['--network-alias','restored-frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(ingress_config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
                subprocess.run(docker+['start',ingress],capture_output=True,check=True,timeout=30)
                net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
                assert net['Internal'] and set(net['Containers'])=={backend,proxy,app_id,ingress,*dependencies}
                for cid in (app_id,ingress):
                    obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                    assert set(obj['NetworkSettings']['Networks'])=={bridge_name} and not obj['HostConfig']['PortBindings']
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored ingress readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',ingress],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',ingress],text=True,timeout=10).strip()=='0'
                subprocess.run(docker+['rm',ingress],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(ingress)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS',flush=True)
                # Exercise the restored site's actual RQ connection with a
                # unique isolated queue and a harmless deterministic job.
                # Burst mode exits after processing; no scheduler is started.
                queue_name='ccpc-restore-probe-'+secrets.token_hex(8)
                rq_probe="import redis,sys; from rq import Queue,SimpleWorker; from rq.job import Job; from rq.registry import FinishedJobRegistry; from operator import add; conn=redis.Redis(host='restore-queue',socket_timeout=5); q=Queue(sys.argv[1],connection=conn); assert q.count==0; job=q.enqueue(add,19,23,result_ttl=60); assert q.count==1; w=SimpleWorker([q],connection=conn); assert w.work(burst=True,with_scheduler=False); job.refresh(); assert job.is_finished and job.return_value()==42 and q.count==0; FinishedJobRegistry(queue=q).remove(job,delete_job=True); assert q.count==0"
                subprocess.run(docker+['exec',app_id,bench_root+'/env/bin/python','-B','-c',rq_probe,queue_name],capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS',flush=True)
                # Native Frappe enqueue and a separate containerized RQ
                # worker, using the restored site's own database credentials.
                def native_checked(args,stage):
                    result=subprocess.run(args,capture_output=True,text=True,timeout=30)
                    for marker in ('CCPC_AUTO_DB','CCPC_AUTO_INACTIVE','CCPC_AUTO_FIXTURE','CCPC_AUTO_EMPTY','CCPC_AUTO_SINGLE','CCPC_SCHED_INACTIVE_FAIL','CCPC_SCHED_QUEUE_CHANGED','CCPC_ENABLED_INITIAL','CCPC_ENABLED_METHOD','CCPC_ENABLED_STOPPED','CCPC_ENABLED_FLAGS','CCPC_ENABLED_GUARD','CCPC_ENABLED_ELIGIBLE','CCPC_ENABLED_EMPTY','CCPC_ENABLED_SELECT','CCPC_ENABLED_DUPLICATE','CCPC_ENABLED_QUEUE','CCPC_ENABLED_RESTORE'):
                        if any(line.strip() == 'AssertionError: '+marker for line in result.stderr.splitlines()):
                            print('CCPC_HTTP_NATIVE_DIAG_'+marker,flush=True)
                    for line in result.stdout.splitlines():
                        if re.fullmatch(r'CCPC_SCHED_(?:PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                            print('CCPC_HTTP_NATIVE_DIAG_'+line,flush=True)
                    if result.returncode:
                        for kind in ('ValidationError','PermissionError','AuthenticationError','AssertionError','KeyError','TypeError','ValueError','ImportError','ModuleNotFoundError','AttributeError','NoSuchJobError','ConnectionError','OperationalError'):
                            if kind in result.stderr or kind in result.stdout:
                                print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                        print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_FAIL',flush=True)
                        raise RuntimeError('Native job stage failed')
                    print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_PASS',flush=True)
                    return result.stdout
                native_queue='short'
                native_job='ccpc-native-job-'+secrets.token_hex(8)
                submit_code="import frappe,sys; from frappe.utils.background_jobs import enqueue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert __import__('frappe.utils.background_jobs',fromlist=['get_queue']).get_queue(sys.argv[2]).count==0; frappe.set_user('Administrator'); enqueue('frappe.db.get_value',doctype='User',filters='Administrator',fieldname='name',queue=sys.argv[2],job_id=sys.argv[3],timeout=30); frappe.db.commit(); frappe.destroy()"
                # Use a public module-level Frappe function rather than a
                # dynamically bound database method as the queued callable.
                submit_code=submit_code.replace('frappe.db.get_value','frappe.client.get_value')
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',submit_code,site,native_queue,native_job],'SUBMIT')
                worker_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); assert q.count==1; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                if subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()!='0':
                    print('CCPC_HTTP_NATIVE_STAGE_WORKER_FAIL',flush=True)
                    raise RuntimeError('Native worker failed')
                print('CCPC_HTTP_NATIVE_STAGE_WORKER_PASS',flush=True)
                verify_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1]; assert j.is_finished and j.return_value()=={'name':'Administrator'} and q.count==0; FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',verify_code,site,native_queue,native_job],'VERIFY')
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS',flush=True)
                # A synthetic ToDo is the only business-document write.
                # Duplicate enqueue is checked before any worker can consume it.
                write_job='ccpc-native-write-'+secrets.token_hex(8)
                description='CCPC disposable probe '+write_job
                write_submit="import frappe,sys; from frappe.utils.background_jobs import enqueue,get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); assert q.count==0; assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); doc={'doctype':'ToDo','description':sys.argv[4],'status':'Open'}; enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); assert q.count==1; frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_submit,site,native_queue,write_job,description],'SUBMIT')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                write_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.is_finished and q.count==0; rows=frappe.get_all('ToDo',filters={'description':sys.argv[4]},pluck='name'); assert len(rows)==1 and j.return_value()['name']==rows[0]; print('CCPC_TODO_ID_'+rows[0],flush=True); frappe.delete_doc('ToDo',rows[0]); frappe.db.commit(); assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); registry.remove(j,delete_job=True); frappe.destroy()"
                write_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_verify,site,native_queue,write_job,description],'VERIFY')
                todo_ids=[line[len('CCPC_TODO_ID_'):] for line in write_output.splitlines() if line.startswith('CCPC_TODO_ID_')]
                assert len(todo_ids)==1 and re.fullmatch(r'[A-Za-z0-9_-]{1,140}',todo_ids[0])
                deleted_todo=todo_ids[0]
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS',flush=True)
                # Read-only native scheduler eligibility check on restored site.
                # Do not enable the scheduler or enqueue periodic business jobs.
                scheduler_probe="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert is_scheduler_inactive(); assert frappe.db.count('Scheduled Job Type')>0; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_probe,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS',flush=True)
                # Invoke the real scheduler's guarded enqueue path while
                # disabled. Compare all standard queue counts before/after.
                scheduler_negative="import frappe,sys; from frappe.utils.scheduler import enqueue_events_for_site,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); before={n:tuple(get_queue(n).job_ids) for n in ('short','default','long')}; print('CCPC_SCHED_PREEXISTING_'+str(sum(map(len,before.values()))),flush=True); frappe.destroy(); enqueue_events_for_site(sys.argv[1]); frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(), 'CCPC_SCHED_INACTIVE_FAIL'; after={n:tuple(get_queue(n).job_ids) for n in before}; assert after==before, 'CCPC_SCHED_QUEUE_CHANGED'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_negative,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS',flush=True)
                # Inspect pending job metadata without executing or deleting it.
                # Emit only fixed categories, never job payloads or identifiers.
                inventory_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert all(j.kwargs.get('site')==sys.argv[1] for j in jobs); methods=[j.kwargs.get('method') for j in jobs]; allowed={'frappe.utils.global_search.update_global_search':'SEARCH_UPDATE','frappe.utils.global_search.delete_global_search':'SEARCH_DELETE','frappe.utils.global_search.sync_global_search':'SEARCH_SYNC','frappe.model.delete_doc.delete_dynamic_links':'DYNAMIC_LINK_CLEANUP','frappe.utils.global_search.remove_global_search':'SEARCH_REMOVE'}; [print('CCPC_SCHED_JOB_'+allowed.get(m,'UNKNOWN') if isinstance(m,str) else 'CCPC_SCHED_JOB_UNKNOWN',flush=True) for m in methods]; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',inventory_code,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PENDING_SITE_PASS',flush=True)
                # Verify the cleanup target against the exact synthetic record
                # removed by the preceding write test, without running the job.
                target_probe="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert len(jobs)==1; j=jobs[0]; assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo'; assert payload.get('name')==sys.argv[2]; assert not frappe.db.exists('ToDo',sys.argv[2]); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',target_probe,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS',flush=True)
                # Drain only the previously verified synthetic cleanup job.
                cleanup_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; from rq.registry import FinishedJobRegistry,FailedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); queues=[get_queue(n) for n in ('short','default','long')]; pending=[(q,i) for q in queues for i in q.job_ids]; assert len(pending)==1; q,i=pending[0]; j=Job.fetch(i,connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo' and payload.get('name')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1); j.refresh(); assert j.is_finished and i in FinishedJobRegistry(queue=q).get_job_ids() and i not in FailedJobRegistry(queue=q).get_job_ids(); assert not any(x.count for x in queues); FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',cleanup_worker,site,deleted_todo],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                drain_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('ToDo',sys.argv[2]); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS',flush=True)
                # Explicitly enqueue one synthetic scheduled document; never
                # activate the global scheduler or run unrelated periodic tasks.
                scheduled_submit="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',{'method':'frappe.utils.now_datetime'}); assert not any(get_queue(n).count for n in ('short','default','long')); d=frappe.get_doc({'doctype':'Scheduled Job Type','method':'frappe.utils.now_datetime','frequency':'Hourly','stopped':1}); d.insert(); frappe.db.commit(); assert d.enqueue(force=True); assert not d.enqueue(force=True); assert get_queue('default').count==1; print('CCPC_SCHEDULED_ID_'+d.name,flush=True); frappe.destroy()"
                scheduled_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_submit,site],'SUBMIT')
                scheduled_ids=[line[len('CCPC_SCHEDULED_ID_'):] for line in scheduled_output.splitlines() if line.startswith('CCPC_SCHEDULED_ID_')]
                assert len(scheduled_ids)==1 and re.fullmatch(r'[A-Za-z0-9_. -]{1,140}',scheduled_ids[0])
                scheduled_id=scheduled_ids[0]
                scheduled_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); q=get_queue('default'); assert q.count==1; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                scheduled_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.last_execution; assert frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},pluck='status')==['Complete']; q=get_queue('default'); reg=FinishedJobRegistry(queue=q); jobs=[Job.fetch(i,connection=q.connection) for i in reg.get_job_ids()]; matches=[j for j in jobs if j.kwargs.get('kwargs',{}).get('scheduled_job_type')==d.name]; assert len(matches)==1 and matches[0].is_finished; assert not any(get_queue(n).count for n in ('short','default','long')); reg.remove(matches[0],delete_job=True); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS',flush=True)
                # Exercise the native periodic selection path with an exact
                # temporary stopped-state snapshot; keep global scheduling off.
                periodic_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and before[d.name]==1; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name]; assert not any(get_queue(n).count for n in ('short','default','long')); assert enqueue_events()==[d.method]; assert enqueue_events()==[]; assert get_queue('default').count==1; frappe.db.rollback(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before; assert is_scheduler_inactive(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_probe,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS',flush=True)
                # Execute the periodically selected job in a separate worker.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                periodic_verify=scheduled_verify.replace("==['Complete']","==['Complete','Complete']")
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS',flush=True)
                # Exercise the enabled-site guard in a single transaction.
                # No global scheduler process runs during this probe.
                enabled_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(), 'CCPC_ENABLED_INITIAL'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime', 'CCPC_ENABLED_METHOD'; assert before[d.name]==1, 'CCPC_ENABLED_STOPPED'; original={k:frappe.conf.get(k) for k in ('pause_scheduler','disable_scheduler','maintenance_mode')}; frappe.conf.update({k:0 for k in original}); frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert not is_scheduler_inactive(), 'CCPC_ENABLED_GUARD'; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name], 'CCPC_ENABLED_ELIGIBLE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_ENABLED_EMPTY'; assert enqueue_events()==[d.method], 'CCPC_ENABLED_SELECT'; assert enqueue_events()==[], 'CCPC_ENABLED_DUPLICATE'; assert get_queue('default').count==1, 'CCPC_ENABLED_QUEUE'; frappe.db.rollback(); frappe.conf.update(original); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(), 'CCPC_ENABLED_RESTORE'; assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before, 'CCPC_ENABLED_FLAGS'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',enabled_probe,site,scheduled_id],'VERIFY')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS',flush=True)
                # Share a dedicated lock directory between two independent
                # scheduler containers; no live scheduler configuration is used.
                lock_dir=root/'ccpc-scheduler-lock-probe'
                lock_dir.mkdir(mode=0o777)
                lock_dir.chmod(0o777)
                holder_code="import os,time; from filelock import FileLock; from pathlib import Path; p=Path('/ccpc-lock'); lock=FileLock(str(p/'scheduler_process')); lock.acquire(blocking=False); (p/'ready').touch(); time.sleep(90)"
                contender_code="import frappe.utils.scheduler as s; from pathlib import Path; from filelock import FileLock,Timeout; p=Path('/ccpc-lock/scheduler_process'); s._get_scheduler_lock_file=lambda:str(p); assert s.is_schduler_process_running(); s.start_scheduler(); assert s.is_schduler_process_running()"
                lock_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                holder_id=subprocess.check_output(docker+['create']+lock_args+[holder_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',holder_id)
                bridge_containers.append(holder_id)
                subprocess.run(docker+['start',holder_id],capture_output=True,check=True,timeout=30)
                for attempt in range(50):
                    if (lock_dir/'ready').exists(): break
                    time.sleep(0.2)
                assert (lock_dir/'ready').exists()
                contender_id=subprocess.check_output(docker+['create']+lock_args+[contender_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',contender_id)
                bridge_containers.append(contender_id)
                subprocess.run(docker+['start',contender_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',contender_id],text=True,timeout=20).strip()=='0'
                subprocess.run(docker+['rm',contender_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(contender_id)
                subprocess.run(docker+['stop','--time','2',holder_id],capture_output=True,check=True,timeout=15)
                subprocess.run(docker+['rm',holder_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(holder_id)
                release_code="from filelock import FileLock; lock=FileLock('/ccpc-lock/scheduler_process'); lock.acquire(blocking=False); lock.release()"
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS',flush=True)
                # Run the actual native scheduler loop with a bounded tick
                # and a disabled restored site; no other sites are mounted.
                loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; s.enqueue_events_for_all_sites=lambda:(original(),(p/'tick').touch()); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                loop_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                loop_id=subprocess.check_output(docker+['create']+loop_args+[loop_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',loop_id)
                bridge_containers.append(loop_id)
                subprocess.run(docker+['start',loop_id],capture_output=True,check=True,timeout=30)
                for attempt in range(100):
                    if (lock_dir/'tick').exists(): break
                    time.sleep(0.2)
                if not (lock_dir/'tick').exists():
                    state=json.loads(subprocess.check_output(docker+['inspect',loop_id],text=True,timeout=15))[0]['State']
                    print('CCPC_HTTP_NATIVE_DIAG_LOOP_'+('RUNNING' if state['Running'] else 'EXITED'),flush=True)
                    log=subprocess.run(docker+['logs',loop_id],capture_output=True,text=True,timeout=15)
                    for kind in ('SyntaxError','NameError','PermissionError','FileNotFoundError','ModuleNotFoundError','RuntimeError','AttributeError','OperationalError'):
                        if kind in log.stderr: print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                    raise AssertionError('scheduler tick not observed')
                print('CCPC_HTTP_BRIDGE_LOOP_TICK_PASS',flush=True)
                subprocess.run(docker+['run','--rm']+lock_args+[contender_code],capture_output=True,check=True,timeout=20)
                subprocess.run(docker+['stop','--time','10',loop_id],capture_output=True,check=True,timeout=20)
                assert subprocess.check_output(docker+['wait',loop_id],text=True,timeout=15).strip()=='0'
                subprocess.run(docker+['rm',loop_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(loop_id)
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS',flush=True)
                # Native automatic enabled-site scheduling. The only discoverable
                # site is the disposable restored site; the only eligible job is
                # our exact harmless fixture. Persist temporary DB settings so
                # the separate native scheduler process can actually observe them.
                assert sorted(x.name for x in root.iterdir() if x.is_dir() and not x.is_symlink() and (x/'site_config.json').exists())==[site]
                auto_exec=docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c']
                auto_snapshot="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.conf.db_name==sys.argv[3] and frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[3], 'CCPC_AUTO_DB'; assert is_scheduler_inactive(), 'CCPC_AUTO_INACTIVE'; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped==1 and d.last_execution, 'CCPC_AUTO_FIXTURE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_AUTO_EMPTY'; rows=frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\"); assert len(rows)<=1 and all(v is None or isinstance(v,str) for (v,) in rows), 'CCPC_AUTO_SINGLE'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; print('CCPC_AUTO_SNAPSHOT_'+json.dumps({'enabled_rows':[v for (v,) in rows],'stopped':before,'last':str(d.last_execution)}),flush=True); frappe.destroy()"
                snap_output=native_checked(auto_exec+[auto_snapshot,site,scheduled_id,sys.argv[1]],'VERIFY')
                snap_lines=[x[len('CCPC_AUTO_SNAPSHOT_'):] for x in snap_output.splitlines() if x.startswith('CCPC_AUTO_SNAPSHOT_')]
                assert len(snap_lines)==1
                auto_saved=json.loads(snap_lines[0])
                assert auto_saved['stopped'][scheduled_id]==1 and len(auto_saved['enabled_rows'])<=1
                auto_config=site_path.read_bytes()
                auto_settings=json.loads(auto_config)
                assert auto_settings['db_name']==sys.argv[1] and auto_settings['pause_scheduler']==1 and auto_settings['disable_scheduler']==1
                auto_prepare="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.set_value('Scheduled Job Type',{'name':['!=',sys.argv[2]]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',sys.argv[2],{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; frappe.destroy()"
                auto_restore="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); current={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; assert set(current)==set(before['stopped']); [frappe.db.set_value('Scheduled Job Type',k,'stopped',v,update_modified=False) for k,v in before['stopped'].items() if current[k]!=v]; frappe.db.set_value('Scheduled Job Type',sys.argv[2],'last_execution',before['last'],update_modified=False); frappe.db.delete('Singles',{'doctype':'System Settings','field':'enable_scheduler'}); [frappe.db.sql(\\\"INSERT INTO tabSingles (doctype,field,value) VALUES (%s,%s,%s)\\\",('System Settings','enable_scheduler',v)) for v in before['enabled_rows']]; frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert str(frappe.db.get_value('Scheduled Job Type',sys.argv[2],'last_execution'))==before['last']; assert [v for (v,) in frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\")]==before['enabled_rows']; frappe.destroy()"
                auto_ready="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import get_sites; assert get_sites('.')==[sys.argv[1]]; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                auto_queued="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); q=get_queue('default'); assert q.count==1 and not get_queue('short').count and not get_queue('long').count; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; frappe.destroy()"
                auto_loop_id=None
                try:
                    native_checked(auto_exec+[auto_prepare,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                    auto_settings.update(pause_scheduler=0,disable_scheduler=0,maintenance_mode=0)
                    site_path.write_text(json.dumps(auto_settings))
                    native_checked(auto_exec+[auto_ready,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_READY_PASS',flush=True)
                    # Observe completed native ticks, without replacing selection,
                    # site discovery, scheduler guard or enqueue implementation.
                    auto_loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; marker=p/'auto_ticks'; s.enqueue_events_for_all_sites=lambda:(original(),marker.write_text(str(int(marker.read_text())+1 if marker.exists() else 1))); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                    auto_loop_id=subprocess.check_output(docker+['create']+loop_args+[auto_loop_code],text=True,timeout=30).strip()
                    assert re.fullmatch('[0-9a-f]{64}',auto_loop_id)
                    bridge_containers.append(auto_loop_id)
                    subprocess.run(docker+['start',auto_loop_id],capture_output=True,check=True,timeout=30)
                    for _ in range(100):
                        ticks=(lock_dir/'auto_ticks').read_text().strip() if (lock_dir/'auto_ticks').exists() else ''
                        if ticks.isdigit() and int(ticks)>=2:
                            break
                        time.sleep(.2)
                    else:
                        raise AssertionError('automatic scheduler ticks not observed')
                    subprocess.run(docker+['stop','--time','10',auto_loop_id],capture_output=True,check=True,timeout=20)
                    assert subprocess.check_output(docker+['wait',auto_loop_id],text=True,timeout=15).strip()=='0'
                    subprocess.run(docker+['rm',auto_loop_id],capture_output=True,check=True,timeout=15)
                    bridge_containers.remove(auto_loop_id)
                    auto_loop_id=None
                    subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                    native_checked(auto_exec+[auto_queued,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS',flush=True)
                finally:
                    if auto_loop_id is not None:
                        subprocess.run(docker+['rm','-f',auto_loop_id],capture_output=True,check=True,timeout=15)
                        bridge_containers.remove(auto_loop_id)
                    site_path.write_bytes(auto_config)
                    assert site_path.read_bytes()==auto_config
                    native_checked(auto_exec+[auto_restore,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS',flush=True)
                # Drain exactly the automatically queued job after disabling
                # scheduling again, then require a fourth successful DB log.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(auto_exec+[scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS',flush=True)
                # Remove only the synthetic scheduler definition and its four
                # verified logs; preserve every other scheduled definition.
                cleanup_schedule="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped; before=set(frappe.get_all('Scheduled Job Type',pluck='name')); logs=frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},fields=['name','status']); assert len(logs)==4 and all(x.status=='Complete' for x in logs); frappe.db.delete('Scheduled Job Log',{'scheduled_job_type':d.name}); frappe.db.delete('Scheduled Job Type',{'name':d.name,'method':d.method}); assert set(frappe.get_all('Scheduled Job Type',pluck='name'))==before-{d.name}; assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':d.name}); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule,site,scheduled_id],'VERIFY')
                cleanup_schedule_verify="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',sys.argv[2]); assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':sys.argv[2]}); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',app_id],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',app_id],text=True,timeout=10).strip()=='0'
            finally:
                if app_id is not None:
                    subprocess.run(docker+['rm','-f',app_id],capture_output=True,check=True,timeout=15)
                for path,value in originals_config.items():
                    path.write_bytes(value)
                    assert path.read_bytes()==value
            print('CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS',flush=True)
        finally:
            for cid in reversed(attached):
                subprocess.run(docker+['network','disconnect',bridge_id,cid],capture_output=True,check=True,timeout=20)
            for cid in attached:
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert set(obj['NetworkSettings']['Networks'])==originals[cid] and obj['State']['Running']
        print('CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS',flush=True)
finally:
    for cid in reversed(bridge_containers):
        subprocess.run(docker+['rm','-f',cid],capture_output=True,check=True,timeout=15)
    subprocess.run(docker+['network','rm',bridge_id],capture_output=True,check=True,timeout=15)
print('CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS',flush=True)
print('CCPC_RESTORED_HTTP_AUTH_PASS',flush=True)
"""
                        compile(http_code,'<restored-http-auth>','exec')
                        http_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',http_code,restore,*redis_ids[2:4]],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=540)
                        for line in http_result.stdout.splitlines():
                            if re.fullmatch(r'CCPC_HTTP_(?:STAGE_(?:INIT|CLIENT)|(?:LOGIN|IDENTITY|RESOURCE)_STATUS_[1-5][0-9]{2})',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_START_(?:EXIT_[0-9]{1,3}|DIAG_(?:CHDIR|PERMISSION|EXEC|MOUNT|OCI|FILE_MISSING))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_CREATE_(?:EXIT_[0-9]{1,3}|DIAG_(?:MOUNT_CONFIG|MOUNT_MISSING|PERMISSION|FILE_MISSING|USER|EXECUTABLE|ADDRESS|IMAGE|IMAGE_FORMAT|OCI|NOT_DIRECTORY))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_(?:STAGE_(?:INIT|CREATE|CREATED|STARTED|READY)|(?:READY|LOGIN)_STATUS_[0-9]{1,3}|STATE (?:created|running|exited|dead|restarting) [0-9]{1,3}|DIAG (?:PermissionError|ModuleNotFoundError|FileNotFoundError|OperationalError|TypeError|KeyError|Worker failed to boot|Address already in use))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_DIAG_CCPC_SCHED_(?:INACTIVE_FAIL|QUEUE_CHANGED|PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_(?:STAGE_(?:SUBMIT|WORKER|VERIFY)_(?:PASS|FAIL)|DIAG_(?:CCPC_AUTO_DB|CCPC_AUTO_INACTIVE|CCPC_AUTO_FIXTURE|CCPC_AUTO_EMPTY|CCPC_AUTO_SINGLE|CCPC_ENABLED_INITIAL|CCPC_ENABLED_METHOD|CCPC_ENABLED_STOPPED|CCPC_ENABLED_FLAGS|CCPC_ENABLED_GUARD|CCPC_ENABLED_ELIGIBLE|CCPC_ENABLED_EMPTY|CCPC_ENABLED_SELECT|CCPC_ENABLED_DUPLICATE|CCPC_ENABLED_QUEUE|CCPC_ENABLED_RESTORE|LOOP_RUNNING|LOOP_EXITED|SyntaxError|NameError|FileNotFoundError|RuntimeError|ValidationError|PermissionError|AuthenticationError|AssertionError|KeyError|TypeError|ValueError|ImportError|ModuleNotFoundError|AttributeError|NoSuchJobError|ConnectionError|OperationalError))',line):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS','CCPC_HTTP_BRIDGE_PENDING_SITE_PASS','CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS','CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS','CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS','CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS','CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS','CCPC_HTTP_BRIDGE_LOOP_TICK_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS'):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_ANONYMOUS_DENIED','CCPC_HTTP_WRONG_PASSWORD_DENIED','CCPC_HTTP_LOGOUT_REPLAY_DENIED','CCPC_HTTP_LOOPBACK_PASS','CCPC_HTTP_GUNICORN_PASS','CCPC_HTTP_GUNICORN_STOP_PASS','CCPC_HTTP_GUNICORN_RECYCLE_PASS','CCPC_HTTP_GUNICORN_PID_CHANGE_PASS','CCPC_HTTP_NGINX_PASS','CCPC_HTTP_CONTAINER_BACKEND_PASS','CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS','CCPC_HTTP_CONTAINER_PROXY_PASS','CCPC_HTTP_CONTAINER_PROXY_STOP_PASS','CCPC_HTTP_PRIVATE_BRIDGE_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS','CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS','CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS'):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_FRAME frappe/[A-Za-z0-9_/]+[.]py [0-9]{1,6} (?:[A-Za-z_][A-Za-z0-9_]*|<module>)',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_SERVER_(?:NON_JSON|EXCEPTION_(?:AssertionError|ModuleNotFoundError|ImportError|FileNotFoundError|OperationalError|ProgrammingError|ValidationError|AttributeError|TypeError|KeyError|RuntimeError|PermissionError|DoesNotExistError|AuthenticationError|SessionStopped|MandatoryError|LinkValidationError|InternalError|DatabaseError|DataError|IntegrityError|NotImplementedError|ValueError|SiteNotSpecifiedError|RedisConnectionError|ConnectionError|UNCLASSIFIED))',line):
                                print(line,flush=True)
                        # Report only a bounded exception class, never traceback text or response data.
                        for line in http_result.stderr.splitlines():
                            match=re.fullmatch(r'(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Expired))(?::.*)?',line)
                            if match and match.group(1) in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','CalledProcessError','TimeoutExpired'}:
                                print('CCPC_HTTP_EXCEPTION_'+match.group(1),flush=True)
                        need(http_result.returncode==0 and 'CCPC_RESTORED_HTTP_AUTH_PASS' in http_result.stdout.splitlines(),'Restored HTTP authentication failed; private response withheld')
                        print('PASS: restored site WSGI login, authenticated identity and User resource read',flush=True)
                        required_http_markers = {'CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_RESTORED_HTTP_AUTH_PASS'}
                        need(required_http_markers.issubset(set(http_result.stdout.splitlines())), 'Required restored runtime acceptance marker missing')
                        print('PASS: complete restored runtime acceptance markers',flush=True)
                        # Existing target key inventory must not acquire restore keys.
                        for rid,prior in zip(redis_ids[:2],target_keys):
                            need(set(redis_fingerprint(rid)).issubset(set(prior)),'Unexpected target Redis keys during restore')
                        # Check command counters before opening another digest client.
                        for rid,prior in zip(redis_ids[:2],target_commands):
                            need(command_counts(rid)==prior,'Unexpected target Redis command activity during restore')
                        for rid,prior in zip(redis_ids[:2],target_values):
                            after=key_values(rid)
                            need(all(key in prior and prior[key]==value for key,value in after.items()),'Target Redis value changed during restore')
                        print('PASS: target Redis command counters unchanged and surviving value digests identical',flush=True)
                        need(bool(redis_fingerprint(redis_ids[2])),'Restored cache was not exercised')
                        print('PASS: dedicated restored Redis endpoints, empty initial state and no new target keys',flush=True)
                    finally:
                        root_private('DROP USER '+restore_identity+';')
                    rejected(restored_login(restore),(1045,),'Revoked restore credential still authenticates')
                    print('PASS: independent restore credentials, cross-database denial and revocation',flush=True)

                finally:
                    sql('DROP DATABASE '+restore)
                need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+restore+"'")=='0','Restored database cleanup failed')
            print('PASS: private reference restore cleanup; no artifact publication',flush=True)



        finally:
            for rid in reversed(redis_ids):
                subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=15,check=True)
    finally:
        # Only this exact newly created hosted account, never the source.
        root_private('DROP USER '+identity+';')
    need(sql("SELECT COUNT(*) FROM mysql.user WHERE User='"+account+"'")=='0',
         'Fresh target-account cleanup failed')
    rejected(ordinary('SELECT 1;'),(1045,),'Removed account still authenticates')
    print('PASS: exact temporary target DB credential revoked and subsequent authentication denied',flush=True)
    print('HOLD: hosted synthetic reference restore and runtime checks only; no reusable database publication, existing-site migration or live deployment; no original site config, auth/session/user or user role assignment rows or Redis contents exported',flush=True)


if __name__ == '__main__':
    run()
,frame.f_code.co_filename)
        if match:
            path=match.group(1)
            if not path.startswith('frappe/'):
                path='frappe/'+path
            name=frame.f_code.co_name
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*|<module>',name):
                type_frames.append((path,frame.f_lineno,name))
    return observe
sys.settrace(observe)
try:
    response=client.post('/api/method/login',data={'usr':'Administrator','pwd':fresh},base_url=base)
finally:
    sys.settrace(None)
if response.status_code!=200:
    for path,line,name in dict.fromkeys(type_frames):
        print('CCPC_HTTP_FRAME '+path+' '+str(line)+' '+name,flush=True)
print('CCPC_HTTP_LOGIN_STATUS_'+str(response.status_code),flush=True)
if response.status_code!=200:
    # Frappe JSON errors expose exc_type; never print exception messages or tracebacks.
    payload=response.get_json(silent=True)
    if isinstance(payload,dict):
        import re,json
        trace=payload.get('exc')
        if isinstance(trace,str):
            try:
                trace=json.loads(trace)
            except ValueError:
                trace=[trace]
        if isinstance(trace,list):
            for entry in trace[:4]:
                if isinstance(entry,str):
                    frames=re.findall(r'File "([^"]+)", line ([0-9]+), in ([A-Za-z_][A-Za-z0-9_]*|<module>)',entry)
                    for path,line,func in frames[-12:]:
                        match=re.search(r'/apps/frappe/(frappe/[A-Za-z0-9_/]+[.]py)


                            finally:
                                root_private('DROP USER '+second_identity+';')
                            rejected(second_login(second),(1045,),'Revoked repeat credential still authenticates')
                        finally:
                            sql('DROP DATABASE '+second)
                        need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+second+"'")=='0','Repeat schema cleanup failed')
                        need(restored_login(restore).returncode==0,'First restore lost access after second cleanup')
                        print('PASS: independent second private seed SQL restore, exact rows, credential isolation and teardown',flush=True)
                        # Fresh site config and native account creation, never a user/auth dump.
                        (Path(temp)/'logs').mkdir(mode=0o700,exist_ok=True)
                        restore_sites=Path(temp)/'account-sites'
                        restore_sites.mkdir(mode=0o700)
                        restore_site=restore_sites/'ci-restored.localhost'
                        restore_site.mkdir(mode=0o700)
                        (restore_sites/'apps.txt').write_text('frappe\nerpnext\n')
                        for rel in ('public/files','private/files','private/backups','locks','logs'):
                            (restore_site/rel).mkdir(parents=True,exist_ok=True)
                        # Dedicated Redis processes for the restored site; never reuse target cache/queue.
                        write_config(restore_sites/'common_site_config.json',dict(redis_cache=endpoints[2],redis_queue=endpoints[3],redis_socketio=endpoints[3],developer_mode=0))
                        for rid in redis_ids[2:4]:
                            need(subprocess.check_output(docker+['exec',rid,'redis-cli','DBSIZE'],text=True,timeout=5).strip()=='0','Restore Redis not empty before native initialization')
                        def redis_fingerprint(rid):
                            # Redis DEBUG DIGEST is disabled by default; use private
                            # key inventory only, never log key names or values.
                            return subprocess.check_output(docker+['exec',rid,'redis-cli','--scan'],timeout=10).splitlines()
                        target_keys=[sorted(redis_fingerprint(rid)) for rid in redis_ids[:2]]
                        # These dedicated synthetic target services should be idle.
                        # Track every command count except our own read-only probes.
                        def command_counts(rid):
                            raw=subprocess.check_output(docker+['exec',rid,'redis-cli','INFO','commandstats'],text=True,timeout=10)
                            result={}
                            for line in raw.splitlines():
                                match=re.fullmatch(r'cmdstat_([^:]+):calls=([0-9]+),.*',line)
                                if match and match.group(1) not in ('info','scan','dump'):
                                    result[match.group(1)]=int(match.group(2))
                            return result
                        def key_values(rid):
                            # Binary-safe Redis DUMP via Python client in the pinned bench.
                            # Only digest maps are returned to the private parent process.
                            idx=redis_ids.index(rid)
                            code="import redis,sys,hashlib,json; r=redis.Redis.from_url(sys.argv[1]); print(json.dumps({k.hex():hashlib.sha256(v).hexdigest() for k in r.scan_iter() if (v:=r.dump(k)) is not None},sort_keys=True))"
                            result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',code,endpoints[idx]],capture_output=True,text=True,timeout=30)
                            need(result.returncode==0,'Private Redis value digest failed')
                            return json.loads(result.stdout)
                        target_values=[key_values(rid) for rid in redis_ids[:2]]
                        target_commands=[command_counts(rid) for rid in redis_ids[:2]]
                        write_config(restore_site/'site_config.json',dict(db_name=restore,db_user=restore_account,db_password=restore_password,db_type='mariadb',db_host='127.0.0.1',db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1))
                        compile(account_code,'<restored-accounts>','exec')
                        # Kill a fresh initializer after acquiring its database lock and
                        # making an uncommitted native account write, before normal bootstrap.
                        interrupted_code=account_code.replace("    install_basic_docs()", """    frappe.get_doc(dict(doctype='User',email='ccpc-interrupted@example.invalid',first_name='Interrupted',enabled=0,send_welcome_email=0)).insert(ignore_permissions=True)
    print('CCPC_INTERRUPTED_WRITE_READY',flush=True)
    sys.stdin.readline()
    raise RuntimeError('Interruption fixture was not killed')""",1)
                        compile(interrupted_code,'<interrupted-accounts>','exec')
                        interruption_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        interruption_hashes={}
                        for table in interruption_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing interruption table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            interruption_hashes[table]=(query,sql(query,restore))
                        interrupted=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',interrupted_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([interrupted.stdout],[],[],60)[0]),'Interrupted initializer readiness timeout')
                            need(interrupted.stdout.readline().strip()=='CCPC_INTERRUPTED_WRITE_READY','Interrupted initializer did not reach write boundary')
                            interrupted.kill()
                            interrupted.communicate(timeout=30)
                            need(interrupted.returncode==-9,'Initializer was not forcibly interrupted')
                        finally:
                            if interrupted.poll() is None:
                                interrupted.kill()
                                interrupted.communicate()
                        for table,(query,prior) in interruption_hashes.items():
                            need(sql(query,restore)==prior,'Interrupted initializer left protected rows in '+table)
                        print('PASS: forced precommit initializer interruption rolled back protected rows',flush=True)
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        fresh_start=Barrier(3,timeout=20)
                        def fresh_attempt():
                            fresh_start.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            fresh_attempts=[pool.submit(fresh_attempt) for _ in range(2)]
                            fresh_start.wait()
                            fresh_results=[attempt.result() for attempt in fresh_attempts]
                        for result in fresh_results:
                            if result.returncode!=0:
                                print('Concurrent fresh account diagnostic: returncode='+str(result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',result.stderr)),flush=True)
                        need(all(result.returncode==0 for result in fresh_results),'Concurrent fresh account initialization failed')
                        need(sum('CCPC_RESTORED_ACCOUNTS_PASS' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one fresh initializer')
                        need(sum('CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one guarded initializer')
                        print('PASS: concurrent fresh account initialization; exactly one creator and one guarded replay',flush=True)
                        need(builtin_roles(restore)==source_roles,'Restored built-in user roles differ')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Unexpected restored auth inventory')
                        need(sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',restore)==sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET),'Account bootstrap changed standard roles')
                        print('PASS: independent restored native accounts and 46 user roles; fresh password accepted, original/wrong rejected',flush=True)
                        # Exercise native permission evaluation in the restored site.
                        permission_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    frappe.set_user('Guest')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert not frappe.has_permission(dt,ptype='write'), 'Guest write permission: '+dt
    assert not frappe.has_permission('User',ptype='create')
    frappe.set_user('Administrator')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert frappe.has_permission(dt,ptype='read'), 'Administrator read permission: '+dt
    assert frappe.db.count('Sessions')==0
    frappe.db.rollback()
    print('CCPC_RESTORED_PERMISSIONS_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        compile(permission_code,'<restored-permissions>','exec')
                        permission_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',permission_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        if permission_result.returncode!=0:
                            print('Restored permission diagnostic: returncode='+str(permission_result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',permission_result.stderr)),flush=True)
                        need(permission_result.returncode==0 and 'CCPC_RESTORED_PERMISSIONS_PASS' in permission_result.stdout.splitlines(),'Restored native permission evaluation failed')
                        need(builtin_roles(restore)==source_roles,'Permission evaluation changed user roles')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Permission evaluation changed auth inventory')
                        need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),restore)=='0','Permission evaluation created sessions')
                        print('PASS: restored native Guest write denial and Administrator read permission; no session or role changes',flush=True)
                        # Repeat-safe account initialization gate: existing accounts must
                        # never trigger password rotation or native installer replay.
                        repeat_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    def initialize_guard():
        users=set(frappe.get_all('User',pluck='name'))
        auth=frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))[0][0]
        if users=={'Administrator','Guest'} and auth==1:
            return 'already-initialized'
        if users or auth:
            raise RuntimeError('Partial account inventory')
        return 'empty'
    assert initialize_guard()=='already-initialized'
    assert initialize_guard()=='already-initialized'
    frappe.db.rollback()
    print('CCPC_REPEAT_GUARD_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        protected_account_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        account_hashes={}
                        for table in protected_account_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing protected account table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            account_hashes[table]=(query,sql(query,restore))
                        repeat_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',repeat_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(repeat_result.returncode==0 and 'CCPC_REPEAT_GUARD_PASS' in repeat_result.stdout.splitlines(),'Restored repeat account guard failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Repeat account guard changed '+table)
                        print('PASS: repeat account guard preserves full user/auth/role/session rows',flush=True)
                        for attempt in range(2):
                            replay=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Actual account initializer replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Actual initializer replay changed '+table)
                        print('PASS: actual account initializer replay preserves full protected rows',flush=True)
                        # Concurrent replay against the same restored database.
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        start_replay=Barrier(3,timeout=20)
                        def concurrent_replay():
                            start_replay.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            attempts=[pool.submit(concurrent_replay) for _ in range(2)]
                            start_replay.wait()
                            for attempt in attempts:
                                replay=attempt.result()
                                need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Concurrent account replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Concurrent initializer replay changed '+table)
                        print('PASS: two concurrent account initializer replays preserve full protected rows',flush=True)
                        lock_code="""import sys,subprocess
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    lock='ccpc-restored-accounts:'+sys.argv[1]
    assert frappe.db.sql('SELECT GET_LOCK(%s,10)',(lock,))[0][0]==1
    print('CCPC_LOCK_HELD',flush=True)
    assert sys.stdin.readline().strip()=='release'
    assert frappe.db.sql('SELECT RELEASE_LOCK(%s)',(lock,))[0][0]==1
finally:
    frappe.destroy()
"""
                        holder=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',lock_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([holder.stdout],[],[],30)[0]),'Lock holder readiness timeout')
                            need(holder.stdout.readline().strip()=='CCPC_LOCK_HELD','Lock holder failed')
                            blocked=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(blocked.returncode==23 and 'CCPC_ACCOUNT_LOCK_UNAVAILABLE' in blocked.stdout.splitlines(),'Initializer did not fail closed under lock contention')
                            holder.communicate(input='release\n',timeout=30)
                            need(holder.returncode==0,'Lock holder release failed')
                        finally:
                            if holder.poll() is None:
                                holder.kill()
                                holder.communicate()
                        recovered=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(recovered.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in recovered.stdout.splitlines(),'Initializer did not recover after lock release')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Lock contention changed '+table)
                        print('PASS: forced account lock timeout fails closed; release permits retry without protected row changes',flush=True)
                        # Temporarily rename only the synthetic Guest row to simulate an incomplete
                        # inventory without deleting credentials or changing role assignments.
                        need(sql("SELECT COUNT(*) FROM tabUser WHERE name='CCPC-PARTIAL-GUEST'",restore)=='0','Partial fixture name collision')
                        sql("UPDATE tabUser SET name='CCPC-PARTIAL-GUEST' WHERE name='Guest'",restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Partial account state not explicitly rejected')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial rejection changed '+table)
                        finally:
                            sql("UPDATE tabUser SET name='Guest' WHERE name='CCPC-PARTIAL-GUEST'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial fixture cleanup changed '+table)
                        print('PASS: partial account inventory rejected without protected row changes; fixture restored',flush=True)
                        # Simulate a committed but incomplete role inventory with both users intact.
                        role_filter="parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='System Manager'"
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE "+role_filter,restore)=='1','Expected unique System Manager assignment')
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE role='CCPC-PARTIAL-ROLE'",restore)=='0','Partial role fixture collision')
                        sql("UPDATE `tabHas Role` SET role='CCPC-PARTIAL-ROLE' WHERE "+role_filter,restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Incomplete role inventory accepted as initialized')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial role rejection changed '+table)
                        finally:
                            sql("UPDATE `tabHas Role` SET role='System Manager' WHERE parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='CCPC-PARTIAL-ROLE'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial role cleanup changed '+table)
                        print('PASS: incomplete Administrator role inventory rejected despite matching user and auth counts',flush=True)
                        # Exercise the real WSGI HTTP request stack on the private restored site.
                        # No listener, external traffic, credential export or session publication.
                        http_code="""import sys,secrets,os
import frappe
from frappe.utils.password import update_password
from frappe.app import application
from werkzeug.test import Client
from werkzeug.wrappers import Response
site='ci-restored.localhost'
print('CCPC_HTTP_STAGE_INIT',flush=True)
frappe.init(site,sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    policy=frappe.get_doc('System Settings')
    assert policy.allow_consecutive_login_attempts==10
    assert policy.allow_login_after_fail==60
    fresh=secrets.token_hex(32)
    update_password('Administrator',fresh)
    frappe.db.commit()
finally:
    frappe.destroy()
print('CCPC_HTTP_STAGE_CLIENT',flush=True)
client=Client(application,Response)
base='http://'+site
# Observe only TypeError propagation coordinates, not exception values or locals.
from collections import deque
import re
type_frames=deque(maxlen=32)
def observe(frame,event,arg):
    if event=='exception' and arg[0] is TypeError:
        match=re.search(r'(?:^|/)frappe/((?:frappe/)?[A-Za-z0-9_/]+[.]py)$',frame.f_code.co_filename)
        if match:
            path=match.group(1)
            if not path.startswith('frappe/'):
                path='frappe/'+path
            name=frame.f_code.co_name
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*|<module>',name):
                type_frames.append((path,frame.f_lineno,name))
    return observe
sys.settrace(observe)
try:
    response=client.post('/api/method/login',data={'usr':'Administrator','pwd':fresh},base_url=base)
finally:
    sys.settrace(None)
if response.status_code!=200:
    for path,line,name in dict.fromkeys(type_frames):
        print('CCPC_HTTP_FRAME '+path+' '+str(line)+' '+name,flush=True)
print('CCPC_HTTP_LOGIN_STATUS_'+str(response.status_code),flush=True)
if response.status_code!=200:
    # Frappe JSON errors expose exc_type; never print exception messages or tracebacks.
    payload=response.get_json(silent=True)
    if isinstance(payload,dict):
        import re,json
        trace=payload.get('exc')
        if isinstance(trace,str):
            try:
                trace=json.loads(trace)
            except ValueError:
                trace=[trace]
        if isinstance(trace,list):
            for entry in trace[:4]:
                if isinstance(entry,str):
                    frames=re.findall(r'File "([^"]+)", line ([0-9]+), in ([A-Za-z_][A-Za-z0-9_]*|<module>)',entry)
                    for path,line,func in frames[-12:]:
                        match=re.search(r'/apps/frappe/(frappe/[A-Za-z0-9_/]+[.]py)$',path)
                        if match:
                            print('CCPC_HTTP_FRAME '+match.group(1)+' '+line+' '+func,flush=True)
        kind=payload.get('exc_type')
        if isinstance(kind,str) and kind in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ProgrammingError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','AuthenticationError','SessionStopped','MandatoryError','LinkValidationError','InternalError','DatabaseError','DataError','IntegrityError','NotImplementedError','ValueError','SiteNotSpecifiedError','RedisConnectionError','ConnectionError'}:
            print('CCPC_HTTP_SERVER_EXCEPTION_'+kind,flush=True)
        else:
            print('CCPC_HTTP_SERVER_EXCEPTION_UNCLASSIFIED',flush=True)
    else:
        print('CCPC_HTTP_SERVER_NON_JSON',flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Logged In'
response=client.get('/api/method/frappe.auth.get_logged_user',base_url=base)
print('CCPC_HTTP_IDENTITY_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Administrator'
response=client.get('/api/resource/User/Administrator',base_url=base)
print('CCPC_HTTP_RESOURCE_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json()['data']['name']=='Administrator'
# Independent anonymous and wrong-password clients must not inherit the session.
anonymous=Client(application,Response)
denied=anonymous.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_ANONYMOUS_DENIED',flush=True)
wrong=Client(application,Response)
denied=wrong.post('/api/method/login',data={'usr':'Administrator','pwd':secrets.token_hex(32)},base_url=base)
assert denied.status_code in (401,403)
denied=wrong.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_WRONG_PASSWORD_DENIED',flush=True)
# Replay the old session cookie in a separate client after native logout.
sid=client.get_cookie('sid',domain=site)
assert sid and sid.value not in ('','Guest')
response=client.post('/api/method/logout',base_url=base)
assert response.status_code==200
denied=client.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
replay=Client(application,Response)
replay.set_cookie('sid',sid.value,domain=site)
denied=replay.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_LOGOUT_REPLAY_DENIED',flush=True)
# Exercise an actual loopback TCP listener, not just Werkzeug's in-process client.
from werkzeug.serving import make_server
import threading
import requests
server=make_server('127.0.0.1',0,application)
thread=threading.Thread(target=server.serve_forever,daemon=True)
thread.start()
try:
    url='http://127.0.0.1:'+str(server.server_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/method/frappe.auth.get_logged_user',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_LOOPBACK_PASS',flush=True)
finally:
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()
    assert not thread.is_alive()
# Real Gunicorn worker process on an inherited private loopback socket.
import socket,subprocess,time
from pathlib import Path
with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
    listener.bind(('127.0.0.1',0))
    listener.listen(128)
    port=listener.getsockname()[1]
    fd=listener.fileno()
    gunicorn=Path(sys.executable).parent/'gunicorn'
    assert gunicorn.is_file()
    with open(os.devnull,'wb') as sink:
        process=subprocess.Popen([str(gunicorn),'--bind','fd://'+str(fd),'--workers','2','--timeout','30','--max-requests','1','frappe.app:application'],pass_fds=(fd,),stdout=sink,stderr=sink)
        try:
            url='http://127.0.0.1:'+str(port)
            with requests.Session() as network:
                network.trust_env=False
                network.headers.update({'Host':site})
                for attempt in range(30):
                    assert process.poll() is None
                    try:
                        denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        break
                    except requests.exceptions.RequestException:
                        time.sleep(.25)
                else:
                    raise RuntimeError('Gunicorn readiness failed')
                assert denied.status_code in (401,403)
                response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                # Observe actual Linux child process identities, not just configuration.
                children_path=Path('/proc')/str(process.pid)/'task'/str(process.pid)/'children'
                def worker_ids():
                    return {int(pid) for pid in children_path.read_text().split()}
                observed_workers=worker_ids()
                assert observed_workers
                initial_workers=set(observed_workers)
                for _ in range(4):
                    response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                    assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                    observed_workers.update(worker_ids())
                for _ in range(40):
                    observed_workers.update(worker_ids())
                    if observed_workers-initial_workers and len(observed_workers)>=3:
                        break
                    time.sleep(.1)
                assert observed_workers-initial_workers and len(observed_workers)>=3
                print('CCPC_HTTP_GUNICORN_PID_CHANGE_PASS',flush=True)
                print('CCPC_HTTP_GUNICORN_RECYCLE_PASS',flush=True)
                response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            # Hosted Linux Docker nginx, host networking only for loopback upstream.
            # No external listener, no site files or credentials mounted.
            import tempfile
            docker=['docker','--host','unix:///var/run/docker.sock']
            image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
            with tempfile.TemporaryDirectory(prefix='ccpc-nginx-') as tmp:
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1',0))
                    proxy_port=probe.getsockname()[1]
                config=Path(tmp)/'nginx.conf'
                config.write_text('events {} http { access_log off; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(port)+'; } } }')
                config.chmod(0o644)
                rid=subprocess.check_output(docker+['run','-d','--rm','--network','host','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly',image],stderr=subprocess.DEVNULL,text=True,timeout=90).strip()
                assert re.fullmatch('[0-9a-f]{64}',rid)
                try:
                    proxy='http://127.0.0.1:'+str(proxy_port)
                    with requests.Session() as network:
                        network.trust_env=False
                        network.headers.update({'Host':site})
                        for _ in range(30):
                            try:
                                denied=network.get(proxy+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                                if denied.status_code in (401,403):
                                    break
                            except requests.exceptions.RequestException:
                                pass
                            time.sleep(.25)
                        else:
                            raise RuntimeError('Private nginx readiness failed')
                        response=network.post(proxy+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json().get('message')=='Logged In'
                        response=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                        response=network.post(proxy+'/api/method/logout',timeout=15,allow_redirects=False)
                        assert response.status_code==200
                        denied=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert denied.status_code in (401,403)
                    print('CCPC_HTTP_NGINX_PASS',flush=True)
                finally:
                    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
            print('CCPC_HTTP_GUNICORN_PASS',flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError('Gunicorn graceful shutdown failed')
            assert process.returncode==0
print('CCPC_HTTP_GUNICORN_STOP_PASS',flush=True)
# First containerized backend gate: private host loopback only.
print('CCPC_HTTP_BACKEND_STAGE_INIT',flush=True)
image=os.environ['CCPC_POPULATED_IMAGE']
assert re.fullmatch('sha256:[0-9a-f]{64}',image)
docker=['docker','--host','unix:///var/run/docker.sock']
with socket.socket() as probe:
    probe.bind(('127.0.0.1',0))
    backend_port=probe.getsockname()[1]
root=Path.cwd()
bench_root='/home/frappe/frappe-bench'
# Match the previously accepted runtime UID. Grant access only to the
# disposable restored tree, retaining private file modes.
assert os.getuid()!=0
assert root.name=='account-sites' and root.parent.name.startswith('restore-review-')
assert not any(p.is_symlink() for p in root.rglob('*'))
ownership_paths=[root,root.parent/'logs',*root.rglob('*'),*(root.parent/'logs').rglob('*')]
# ACLs preserve host ownership and grant only the known container identity.
subprocess.run(['setfacl','-m','u:1000:rwx',str(root),str(root.parent/'logs')],check=True,capture_output=True,timeout=15)
for path in ownership_paths[2:]:
    subprocess.run(['setfacl','-m','u:1000:'+('rwx' if path.is_dir() else 'rw-'),str(path)],check=True,capture_output=True,timeout=15)
print('CCPC_HTTP_BACKEND_STAGE_CREATE',flush=True)
created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','127.0.0.1:'+str(backend_port),'--workers','1','--timeout','30','frappe.app:application'],text=True,capture_output=True,timeout=30)
if created.returncode:
    print('CCPC_HTTP_BACKEND_CREATE_EXIT_'+str(created.returncode),flush=True)
    for token,kind in (('invalid mount config','MOUNT_CONFIG'),('bind source path does not exist','MOUNT_MISSING'),('permission denied','PERMISSION'),('no such file or directory','FILE_MISSING'),('unable to find user','USER'),('executable file not found','EXECUTABLE'),('address already in use','ADDRESS'),('no such image','IMAGE'),('invalid reference format','IMAGE_FORMAT'),('OCI runtime create failed','OCI'),('not a directory','NOT_DIRECTORY')):
        if token in created.stderr.lower():
            print('CCPC_HTTP_BACKEND_CREATE_DIAG_'+kind,flush=True)
    raise RuntimeError('Container backend creation failed')
rid=created.stdout.strip()
assert re.fullmatch('[0-9a-f]{64}',rid)
print('CCPC_HTTP_BACKEND_STAGE_CREATED',flush=True)
try:
    started=subprocess.run(docker+['start',rid],capture_output=True,text=True,timeout=30)
    if started.returncode:
        print('CCPC_HTTP_BACKEND_START_EXIT_'+str(started.returncode),flush=True)
        for token,kind in (('chdir','CHDIR'),('permission denied','PERMISSION'),('exec','EXEC'),('mount','MOUNT'),('OCI runtime','OCI'),('no such file','FILE_MISSING')):
            if token.lower() in started.stderr.lower():
                print('CCPC_HTTP_BACKEND_START_DIAG_'+kind,flush=True)
        raise RuntimeError('Container backend start failed')
    print('CCPC_HTTP_BACKEND_STAGE_STARTED',flush=True)
    url='http://127.0.0.1:'+str(backend_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        last_status=0
        for _ in range(40):
            try:
                denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                last_status=denied.status_code
                if denied.status_code in (401,403):
                    break
            except requests.exceptions.RequestException:
                pass
            time.sleep(.25)
        else:
            print('CCPC_HTTP_BACKEND_READY_STATUS_'+str(last_status),flush=True)
            state=subprocess.check_output(docker+['inspect','--format','{{.State.Status}} {{.State.ExitCode}}',rid],text=True,timeout=10).strip()
            if re.fullmatch(r'(?:created|running|exited|dead|restarting) [0-9]{1,3}',state):
                print('CCPC_HTTP_BACKEND_STATE '+state,flush=True)
            logs=subprocess.run(docker+['logs','--tail','100',rid],capture_output=True,text=True,timeout=10)
            for kind in ('PermissionError','ModuleNotFoundError','FileNotFoundError','OperationalError','TypeError','KeyError','Worker failed to boot','Address already in use'):
                if kind in logs.stdout or kind in logs.stderr:
                    print('CCPC_HTTP_BACKEND_DIAG '+kind,flush=True)
            raise RuntimeError('Container backend readiness failed')
        print('CCPC_HTTP_BACKEND_STAGE_READY',flush=True)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        print('CCPC_HTTP_BACKEND_LOGIN_STATUS_'+str(response.status_code),flush=True)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_CONTAINER_BACKEND_PASS',flush=True)
    # Exercise two actual containers together before moving to a private bridge.
    with tempfile.TemporaryDirectory(prefix='ccpc-restored-proxy-') as tmp:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0))
            proxy_port=probe.getsockname()[1]
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(backend_port)+'; } } }')
        config.chmod(0o644)
        proxy_image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
        proxy_created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','101:101','--read-only','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'],capture_output=True,text=True,timeout=30)
        assert proxy_created.returncode==0, 'Restored proxy creation failed'
        proxy_id=proxy_created.stdout.strip()
        assert re.fullmatch('[0-9a-f]{64}',proxy_id)
        try:
            subprocess.run(docker+['start',proxy_id],capture_output=True,check=True,timeout=30)
            proxy_url='http://127.0.0.1:'+str(proxy_port)
            with requests.Session() as via_proxy:
                via_proxy.trust_env=False
                via_proxy.headers.update({'Host':site})
                for _ in range(40):
                    try:
                        denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        if denied.status_code in (401,403):
                            break
                    except requests.exceptions.RequestException:
                        pass
                    time.sleep(.25)
                else:
                    raise RuntimeError('Restored proxy readiness failed')
                response=via_proxy.post(proxy_url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                response=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                response=via_proxy.post(proxy_url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            print('CCPC_HTTP_CONTAINER_PROXY_PASS',flush=True)
            subprocess.run(docker+['stop','-t','15',proxy_id],capture_output=True,check=True,timeout=25)
            assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',proxy_id],text=True,timeout=10).strip()=='0'
        finally:
            subprocess.run(docker+['rm','-f',proxy_id],capture_output=True,check=True,timeout=15)
        print('CCPC_HTTP_CONTAINER_PROXY_STOP_PASS',flush=True)
    subprocess.run(docker+['stop','-t','15',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25,check=True)
    assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',rid],text=True,timeout=10).strip()=='0'
finally:
    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
print('CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS',flush=True)
# Verify private bridge DNS, membership and HTTP with the same immutable images
# before attaching any database or Redis service to a new network.
import json
bridge_name='ccpc-restore-'+secrets.token_hex(8)
bridge_id=subprocess.check_output(docker+['network','create','--driver','bridge','--internal',bridge_name],text=True,timeout=20).strip()
assert re.fullmatch('[0-9a-f]{64}',bridge_id)
bridge_containers=[]
try:
    with tempfile.TemporaryDirectory(prefix='ccpc-bridge-proxy-') as tmp:
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_pass http://backend:8000; } } }')
        config.chmod(0o644)
        def bridge_create(args):
            cid=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--read-only']+args,text=True,timeout=30).strip()
            assert re.fullmatch('[0-9a-f]{64}',cid)
            bridge_containers.append(cid)
            return cid
        # No site files, credentials or service endpoints are mounted in this gate.
        backend=bridge_create(['--network-alias','backend','--user','1000:1000','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',"from http.server import BaseHTTPRequestHandler,HTTPServer; H=type('H',(BaseHTTPRequestHandler,),{'do_GET':lambda self:(self.send_response(200),self.end_headers(),self.wfile.write(b'ccpc-bridge-ok'))}); HTTPServer(('0.0.0.0',8000),H).serve_forever()"])
        subprocess.run(docker+['start',backend],capture_output=True,check=True,timeout=30)
        proxy=bridge_create(['--network-alias','frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
        subprocess.run(docker+['start',proxy],capture_output=True,check=True,timeout=30)
        net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
        assert net['Id']==bridge_id and net['Internal'] and net['Driver']=='bridge'
        assert set(net['Containers'])=={backend,proxy}
        for cid in bridge_containers:
            obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
            assert obj['State']['Running'] and set(obj['NetworkSettings']['Networks'])=={bridge_name}
            assert not obj['HostConfig']['PortBindings']
        for _ in range(30):
            check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',"import urllib.request; assert urllib.request.urlopen('http://frontend:8080/',timeout=2).read()==b'ccpc-bridge-ok'"],capture_output=True,timeout=5)
            if check.returncode==0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Private bridge HTTP failed')
        print('CCPC_HTTP_PRIVATE_BRIDGE_PASS',flush=True)
        # Attach only the exact hosted DB and dedicated restored Redis IDs.
        # The existing host endpoints remain intact; detach in reverse order.
        dependencies=[os.environ['CCPC_CI_DB_ID'],*sys.argv[2:4]]
        assert len(dependencies)==3 and len(set(dependencies))==3
        attached=[]
        originals={}
        try:
            for cid,alias in zip(dependencies,('database','restore-cache','restore-queue')):
                assert re.fullmatch('[0-9a-f]{64}',cid)
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert obj['Id']==cid and obj['State']['Running']
                originals[cid]=set(obj['NetworkSettings']['Networks'])
                assert bridge_name not in originals[cid]
                subprocess.run(docker+['network','connect','--alias',alias,bridge_id,cid],capture_output=True,check=True,timeout=20)
                attached.append(cid)
            net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
            assert set(net['Containers'])=={backend,proxy,*dependencies}
            # Read-only protocol probes: no database credentials, no Redis writes.
            probe_code="import socket,redis; s=socket.create_connection(('database',3306),5); assert len(s.recv(4))==4; s.close(); assert redis.Redis(host='restore-cache',socket_timeout=5).ping(); assert redis.Redis(host='restore-queue',socket_timeout=5).ping()"
            subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',probe_code],capture_output=True,check=True,timeout=20)
            print('CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS',flush=True)
            # Use the real restored site, with only endpoint fields changed.
            # Stop the application before restoring the original config bytes.
            common_path=root/'common_site_config.json'
            site_path=root/site/'site_config.json'
            originals_config={p:p.read_bytes() for p in (common_path,site_path)}
            app_id=None
            try:
                common=json.loads(originals_config[common_path])
                settings=json.loads(originals_config[site_path])
                assert settings['db_name']==sys.argv[1] and settings['db_host']=='127.0.0.1'
                assert settings['pause_scheduler']==1 and settings['disable_scheduler']==1
                common.update(redis_cache='redis://restore-cache:6379',redis_queue='redis://restore-queue:6379',redis_socketio='redis://restore-queue:6379')
                settings['db_host']='database'
                for path,value in ((common_path,common),(site_path,settings)):
                    path.write_text(json.dumps(value))
                app_id=subprocess.check_output(docker+['create','--network',bridge_name,'--network-alias','erpnext','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','0.0.0.0:8000','--workers','1','--timeout','30','frappe.app:application'],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',app_id)
                subprocess.run(docker+['start',app_id],capture_output=True,check=True,timeout=30)
                # Probe from the existing fixture, passing the synthetic password
                # only via stdin, never Docker argv or logs.
                auth_probe="import requests,sys,time; s=requests.Session(); s.trust_env=False; s.headers.update({'Host':'ci-restored.localhost'}); u='http://erpnext:8000'; p=sys.stdin.read(); r=s.get(u+'/api/resource/User/Administrator',timeout=5); assert r.status_code in (401,403); r=s.post(u+'/api/method/login',data={'usr':'Administrator','pwd':p},timeout=15); assert r.status_code==200 and r.json().get('message')=='Logged In'; r=s.get(u+'/api/resource/User/Administrator',timeout=15); assert r.status_code==200 and r.json()['data']['name']=='Administrator'; assert s.post(u+'/api/method/logout',timeout=15).status_code==200; assert s.get(u+'/api/resource/User/Administrator',timeout=5).status_code in (401,403)"
                ready_probe="import requests; r=requests.get('http://erpnext:8000/api/resource/User/Administrator',headers={'Host':'ci-restored.localhost'},timeout=2); assert r.status_code in (401,403)"
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored backend readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS',flush=True)
                # Route the same authenticated requests through a separate
                # nonroot nginx container on the internal network.
                ingress_config=Path(tmp)/'restored-nginx.conf'
                ingress_config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_set_header Host $http_host; proxy_pass http://erpnext:8000; } } }')
                ingress_config.chmod(0o644)
                ingress=bridge_create(['--network-alias','restored-frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(ingress_config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
                subprocess.run(docker+['start',ingress],capture_output=True,check=True,timeout=30)
                net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
                assert net['Internal'] and set(net['Containers'])=={backend,proxy,app_id,ingress,*dependencies}
                for cid in (app_id,ingress):
                    obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                    assert set(obj['NetworkSettings']['Networks'])=={bridge_name} and not obj['HostConfig']['PortBindings']
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored ingress readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',ingress],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',ingress],text=True,timeout=10).strip()=='0'
                subprocess.run(docker+['rm',ingress],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(ingress)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS',flush=True)
                # Exercise the restored site's actual RQ connection with a
                # unique isolated queue and a harmless deterministic job.
                # Burst mode exits after processing; no scheduler is started.
                queue_name='ccpc-restore-probe-'+secrets.token_hex(8)
                rq_probe="import redis,sys; from rq import Queue,SimpleWorker; from rq.job import Job; from rq.registry import FinishedJobRegistry; from operator import add; conn=redis.Redis(host='restore-queue',socket_timeout=5); q=Queue(sys.argv[1],connection=conn); assert q.count==0; job=q.enqueue(add,19,23,result_ttl=60); assert q.count==1; w=SimpleWorker([q],connection=conn); assert w.work(burst=True,with_scheduler=False); job.refresh(); assert job.is_finished and job.return_value()==42 and q.count==0; FinishedJobRegistry(queue=q).remove(job,delete_job=True); assert q.count==0"
                subprocess.run(docker+['exec',app_id,bench_root+'/env/bin/python','-B','-c',rq_probe,queue_name],capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS',flush=True)
                # Native Frappe enqueue and a separate containerized RQ
                # worker, using the restored site's own database credentials.
                def native_checked(args,stage):
                    result=subprocess.run(args,capture_output=True,text=True,timeout=30)
                    for marker in ('CCPC_AUTO_DB','CCPC_AUTO_INACTIVE','CCPC_AUTO_FIXTURE','CCPC_AUTO_EMPTY','CCPC_AUTO_SINGLE','CCPC_SCHED_INACTIVE_FAIL','CCPC_SCHED_QUEUE_CHANGED','CCPC_ENABLED_INITIAL','CCPC_ENABLED_METHOD','CCPC_ENABLED_STOPPED','CCPC_ENABLED_FLAGS','CCPC_ENABLED_GUARD','CCPC_ENABLED_ELIGIBLE','CCPC_ENABLED_EMPTY','CCPC_ENABLED_SELECT','CCPC_ENABLED_DUPLICATE','CCPC_ENABLED_QUEUE','CCPC_ENABLED_RESTORE'):
                        if any(line.strip() == 'AssertionError: '+marker for line in result.stderr.splitlines()):
                            print('CCPC_HTTP_NATIVE_DIAG_'+marker,flush=True)
                    for line in result.stdout.splitlines():
                        if re.fullmatch(r'CCPC_SCHED_(?:PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                            print('CCPC_HTTP_NATIVE_DIAG_'+line,flush=True)
                    if result.returncode:
                        for kind in ('ValidationError','PermissionError','AuthenticationError','AssertionError','KeyError','TypeError','ValueError','ImportError','ModuleNotFoundError','AttributeError','NoSuchJobError','ConnectionError','OperationalError'):
                            if kind in result.stderr or kind in result.stdout:
                                print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                        print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_FAIL',flush=True)
                        raise RuntimeError('Native job stage failed')
                    print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_PASS',flush=True)
                    return result.stdout
                native_queue='short'
                native_job='ccpc-native-job-'+secrets.token_hex(8)
                submit_code="import frappe,sys; from frappe.utils.background_jobs import enqueue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert __import__('frappe.utils.background_jobs',fromlist=['get_queue']).get_queue(sys.argv[2]).count==0; frappe.set_user('Administrator'); enqueue('frappe.db.get_value',doctype='User',filters='Administrator',fieldname='name',queue=sys.argv[2],job_id=sys.argv[3],timeout=30); frappe.db.commit(); frappe.destroy()"
                # Use a public module-level Frappe function rather than a
                # dynamically bound database method as the queued callable.
                submit_code=submit_code.replace('frappe.db.get_value','frappe.client.get_value')
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',submit_code,site,native_queue,native_job],'SUBMIT')
                worker_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); assert q.count==1; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                if subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()!='0':
                    print('CCPC_HTTP_NATIVE_STAGE_WORKER_FAIL',flush=True)
                    raise RuntimeError('Native worker failed')
                print('CCPC_HTTP_NATIVE_STAGE_WORKER_PASS',flush=True)
                verify_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1]; assert j.is_finished and j.return_value()=={'name':'Administrator'} and q.count==0; FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',verify_code,site,native_queue,native_job],'VERIFY')
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS',flush=True)
                # A synthetic ToDo is the only business-document write.
                # Duplicate enqueue is checked before any worker can consume it.
                write_job='ccpc-native-write-'+secrets.token_hex(8)
                description='CCPC disposable probe '+write_job
                write_submit="import frappe,sys; from frappe.utils.background_jobs import enqueue,get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); assert q.count==0; assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); doc={'doctype':'ToDo','description':sys.argv[4],'status':'Open'}; enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); assert q.count==1; frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_submit,site,native_queue,write_job,description],'SUBMIT')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                write_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.is_finished and q.count==0; rows=frappe.get_all('ToDo',filters={'description':sys.argv[4]},pluck='name'); assert len(rows)==1 and j.return_value()['name']==rows[0]; print('CCPC_TODO_ID_'+rows[0],flush=True); frappe.delete_doc('ToDo',rows[0]); frappe.db.commit(); assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); registry.remove(j,delete_job=True); frappe.destroy()"
                write_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_verify,site,native_queue,write_job,description],'VERIFY')
                todo_ids=[line[len('CCPC_TODO_ID_'):] for line in write_output.splitlines() if line.startswith('CCPC_TODO_ID_')]
                assert len(todo_ids)==1 and re.fullmatch(r'[A-Za-z0-9_-]{1,140}',todo_ids[0])
                deleted_todo=todo_ids[0]
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS',flush=True)
                # Read-only native scheduler eligibility check on restored site.
                # Do not enable the scheduler or enqueue periodic business jobs.
                scheduler_probe="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert is_scheduler_inactive(); assert frappe.db.count('Scheduled Job Type')>0; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_probe,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS',flush=True)
                # Invoke the real scheduler's guarded enqueue path while
                # disabled. Compare all standard queue counts before/after.
                scheduler_negative="import frappe,sys; from frappe.utils.scheduler import enqueue_events_for_site,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); before={n:tuple(get_queue(n).job_ids) for n in ('short','default','long')}; print('CCPC_SCHED_PREEXISTING_'+str(sum(map(len,before.values()))),flush=True); frappe.destroy(); enqueue_events_for_site(sys.argv[1]); frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(), 'CCPC_SCHED_INACTIVE_FAIL'; after={n:tuple(get_queue(n).job_ids) for n in before}; assert after==before, 'CCPC_SCHED_QUEUE_CHANGED'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_negative,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS',flush=True)
                # Inspect pending job metadata without executing or deleting it.
                # Emit only fixed categories, never job payloads or identifiers.
                inventory_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert all(j.kwargs.get('site')==sys.argv[1] for j in jobs); methods=[j.kwargs.get('method') for j in jobs]; allowed={'frappe.utils.global_search.update_global_search':'SEARCH_UPDATE','frappe.utils.global_search.delete_global_search':'SEARCH_DELETE','frappe.utils.global_search.sync_global_search':'SEARCH_SYNC','frappe.model.delete_doc.delete_dynamic_links':'DYNAMIC_LINK_CLEANUP','frappe.utils.global_search.remove_global_search':'SEARCH_REMOVE'}; [print('CCPC_SCHED_JOB_'+allowed.get(m,'UNKNOWN') if isinstance(m,str) else 'CCPC_SCHED_JOB_UNKNOWN',flush=True) for m in methods]; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',inventory_code,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PENDING_SITE_PASS',flush=True)
                # Verify the cleanup target against the exact synthetic record
                # removed by the preceding write test, without running the job.
                target_probe="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert len(jobs)==1; j=jobs[0]; assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo'; assert payload.get('name')==sys.argv[2]; assert not frappe.db.exists('ToDo',sys.argv[2]); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',target_probe,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS',flush=True)
                # Drain only the previously verified synthetic cleanup job.
                cleanup_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; from rq.registry import FinishedJobRegistry,FailedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); queues=[get_queue(n) for n in ('short','default','long')]; pending=[(q,i) for q in queues for i in q.job_ids]; assert len(pending)==1; q,i=pending[0]; j=Job.fetch(i,connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo' and payload.get('name')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1); j.refresh(); assert j.is_finished and i in FinishedJobRegistry(queue=q).get_job_ids() and i not in FailedJobRegistry(queue=q).get_job_ids(); assert not any(x.count for x in queues); FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',cleanup_worker,site,deleted_todo],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                drain_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('ToDo',sys.argv[2]); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS',flush=True)
                # Explicitly enqueue one synthetic scheduled document; never
                # activate the global scheduler or run unrelated periodic tasks.
                scheduled_submit="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',{'method':'frappe.utils.now_datetime'}); assert not any(get_queue(n).count for n in ('short','default','long')); d=frappe.get_doc({'doctype':'Scheduled Job Type','method':'frappe.utils.now_datetime','frequency':'Hourly','stopped':1}); d.insert(); frappe.db.commit(); assert d.enqueue(force=True); assert not d.enqueue(force=True); assert get_queue('default').count==1; print('CCPC_SCHEDULED_ID_'+d.name,flush=True); frappe.destroy()"
                scheduled_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_submit,site],'SUBMIT')
                scheduled_ids=[line[len('CCPC_SCHEDULED_ID_'):] for line in scheduled_output.splitlines() if line.startswith('CCPC_SCHEDULED_ID_')]
                assert len(scheduled_ids)==1 and re.fullmatch(r'[A-Za-z0-9_. -]{1,140}',scheduled_ids[0])
                scheduled_id=scheduled_ids[0]
                scheduled_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); q=get_queue('default'); assert q.count==1; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                scheduled_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.last_execution; assert frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},pluck='status')==['Complete']; q=get_queue('default'); reg=FinishedJobRegistry(queue=q); jobs=[Job.fetch(i,connection=q.connection) for i in reg.get_job_ids()]; matches=[j for j in jobs if j.kwargs.get('kwargs',{}).get('scheduled_job_type')==d.name]; assert len(matches)==1 and matches[0].is_finished; assert not any(get_queue(n).count for n in ('short','default','long')); reg.remove(matches[0],delete_job=True); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS',flush=True)
                # Exercise the native periodic selection path with an exact
                # temporary stopped-state snapshot; keep global scheduling off.
                periodic_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and before[d.name]==1; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name]; assert not any(get_queue(n).count for n in ('short','default','long')); assert enqueue_events()==[d.method]; assert enqueue_events()==[]; assert get_queue('default').count==1; frappe.db.rollback(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before; assert is_scheduler_inactive(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_probe,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS',flush=True)
                # Execute the periodically selected job in a separate worker.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                periodic_verify=scheduled_verify.replace("==['Complete']","==['Complete','Complete']")
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS',flush=True)
                # Exercise the enabled-site guard in a single transaction.
                # No global scheduler process runs during this probe.
                enabled_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(), 'CCPC_ENABLED_INITIAL'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime', 'CCPC_ENABLED_METHOD'; assert before[d.name]==1, 'CCPC_ENABLED_STOPPED'; original={k:frappe.conf.get(k) for k in ('pause_scheduler','disable_scheduler','maintenance_mode')}; frappe.conf.update({k:0 for k in original}); frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert not is_scheduler_inactive(), 'CCPC_ENABLED_GUARD'; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name], 'CCPC_ENABLED_ELIGIBLE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_ENABLED_EMPTY'; assert enqueue_events()==[d.method], 'CCPC_ENABLED_SELECT'; assert enqueue_events()==[], 'CCPC_ENABLED_DUPLICATE'; assert get_queue('default').count==1, 'CCPC_ENABLED_QUEUE'; frappe.db.rollback(); frappe.conf.update(original); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(), 'CCPC_ENABLED_RESTORE'; assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before, 'CCPC_ENABLED_FLAGS'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',enabled_probe,site,scheduled_id],'VERIFY')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS',flush=True)
                # Share a dedicated lock directory between two independent
                # scheduler containers; no live scheduler configuration is used.
                lock_dir=root/'ccpc-scheduler-lock-probe'
                lock_dir.mkdir(mode=0o777)
                lock_dir.chmod(0o777)
                holder_code="import os,time; from filelock import FileLock; from pathlib import Path; p=Path('/ccpc-lock'); lock=FileLock(str(p/'scheduler_process')); lock.acquire(blocking=False); (p/'ready').touch(); time.sleep(90)"
                contender_code="import frappe.utils.scheduler as s; from pathlib import Path; from filelock import FileLock,Timeout; p=Path('/ccpc-lock/scheduler_process'); s._get_scheduler_lock_file=lambda:str(p); assert s.is_schduler_process_running(); s.start_scheduler(); assert s.is_schduler_process_running()"
                lock_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                holder_id=subprocess.check_output(docker+['create']+lock_args+[holder_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',holder_id)
                bridge_containers.append(holder_id)
                subprocess.run(docker+['start',holder_id],capture_output=True,check=True,timeout=30)
                for attempt in range(50):
                    if (lock_dir/'ready').exists(): break
                    time.sleep(0.2)
                assert (lock_dir/'ready').exists()
                contender_id=subprocess.check_output(docker+['create']+lock_args+[contender_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',contender_id)
                bridge_containers.append(contender_id)
                subprocess.run(docker+['start',contender_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',contender_id],text=True,timeout=20).strip()=='0'
                subprocess.run(docker+['rm',contender_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(contender_id)
                subprocess.run(docker+['stop','--time','2',holder_id],capture_output=True,check=True,timeout=15)
                subprocess.run(docker+['rm',holder_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(holder_id)
                release_code="from filelock import FileLock; lock=FileLock('/ccpc-lock/scheduler_process'); lock.acquire(blocking=False); lock.release()"
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS',flush=True)
                # Run the actual native scheduler loop with a bounded tick
                # and a disabled restored site; no other sites are mounted.
                loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; s.enqueue_events_for_all_sites=lambda:(original(),(p/'tick').touch()); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                loop_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                loop_id=subprocess.check_output(docker+['create']+loop_args+[loop_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',loop_id)
                bridge_containers.append(loop_id)
                subprocess.run(docker+['start',loop_id],capture_output=True,check=True,timeout=30)
                for attempt in range(100):
                    if (lock_dir/'tick').exists(): break
                    time.sleep(0.2)
                if not (lock_dir/'tick').exists():
                    state=json.loads(subprocess.check_output(docker+['inspect',loop_id],text=True,timeout=15))[0]['State']
                    print('CCPC_HTTP_NATIVE_DIAG_LOOP_'+('RUNNING' if state['Running'] else 'EXITED'),flush=True)
                    log=subprocess.run(docker+['logs',loop_id],capture_output=True,text=True,timeout=15)
                    for kind in ('SyntaxError','NameError','PermissionError','FileNotFoundError','ModuleNotFoundError','RuntimeError','AttributeError','OperationalError'):
                        if kind in log.stderr: print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                    raise AssertionError('scheduler tick not observed')
                print('CCPC_HTTP_BRIDGE_LOOP_TICK_PASS',flush=True)
                subprocess.run(docker+['run','--rm']+lock_args+[contender_code],capture_output=True,check=True,timeout=20)
                subprocess.run(docker+['stop','--time','10',loop_id],capture_output=True,check=True,timeout=20)
                assert subprocess.check_output(docker+['wait',loop_id],text=True,timeout=15).strip()=='0'
                subprocess.run(docker+['rm',loop_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(loop_id)
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS',flush=True)
                # Native automatic enabled-site scheduling. The only discoverable
                # site is the disposable restored site; the only eligible job is
                # our exact harmless fixture. Persist temporary DB settings so
                # the separate native scheduler process can actually observe them.
                assert sorted(x.name for x in root.iterdir() if x.is_dir() and not x.is_symlink() and (x/'site_config.json').exists())==[site]
                auto_exec=docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c']
                auto_snapshot="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.conf.db_name==sys.argv[3] and frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[3], 'CCPC_AUTO_DB'; assert is_scheduler_inactive(), 'CCPC_AUTO_INACTIVE'; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped==1 and d.last_execution, 'CCPC_AUTO_FIXTURE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_AUTO_EMPTY'; rows=frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\"); assert len(rows)<=1 and all(v is None or isinstance(v,str) for (v,) in rows), 'CCPC_AUTO_SINGLE'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; print('CCPC_AUTO_SNAPSHOT_'+json.dumps({'enabled_rows':[v for (v,) in rows],'stopped':before,'last':str(d.last_execution)}),flush=True); frappe.destroy()"
                snap_output=native_checked(auto_exec+[auto_snapshot,site,scheduled_id,sys.argv[1]],'VERIFY')
                snap_lines=[x[len('CCPC_AUTO_SNAPSHOT_'):] for x in snap_output.splitlines() if x.startswith('CCPC_AUTO_SNAPSHOT_')]
                assert len(snap_lines)==1
                auto_saved=json.loads(snap_lines[0])
                assert auto_saved['stopped'][scheduled_id]==1 and len(auto_saved['enabled_rows'])<=1
                auto_config=site_path.read_bytes()
                auto_settings=json.loads(auto_config)
                assert auto_settings['db_name']==sys.argv[1] and auto_settings['pause_scheduler']==1 and auto_settings['disable_scheduler']==1
                auto_prepare="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.set_value('Scheduled Job Type',{'name':['!=',sys.argv[2]]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',sys.argv[2],{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; frappe.destroy()"
                auto_restore="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); current={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; assert set(current)==set(before['stopped']); [frappe.db.set_value('Scheduled Job Type',k,'stopped',v,update_modified=False) for k,v in before['stopped'].items() if current[k]!=v]; frappe.db.set_value('Scheduled Job Type',sys.argv[2],'last_execution',before['last'],update_modified=False); frappe.db.delete('Singles',{'doctype':'System Settings','field':'enable_scheduler'}); [frappe.db.sql(\\\"INSERT INTO tabSingles (doctype,field,value) VALUES (%s,%s,%s)\\\",('System Settings','enable_scheduler',v)) for v in before['enabled_rows']]; frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert str(frappe.db.get_value('Scheduled Job Type',sys.argv[2],'last_execution'))==before['last']; assert [v for (v,) in frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\")]==before['enabled_rows']; frappe.destroy()"
                auto_ready="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import get_sites; assert get_sites('.')==[sys.argv[1]]; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                auto_queued="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); q=get_queue('default'); assert q.count==1 and not get_queue('short').count and not get_queue('long').count; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; frappe.destroy()"
                auto_loop_id=None
                try:
                    native_checked(auto_exec+[auto_prepare,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                    auto_settings.update(pause_scheduler=0,disable_scheduler=0,maintenance_mode=0)
                    site_path.write_text(json.dumps(auto_settings))
                    native_checked(auto_exec+[auto_ready,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_READY_PASS',flush=True)
                    # Observe completed native ticks, without replacing selection,
                    # site discovery, scheduler guard or enqueue implementation.
                    auto_loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; marker=p/'auto_ticks'; s.enqueue_events_for_all_sites=lambda:(original(),marker.write_text(str(int(marker.read_text())+1 if marker.exists() else 1))); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                    auto_loop_id=subprocess.check_output(docker+['create']+loop_args+[auto_loop_code],text=True,timeout=30).strip()
                    assert re.fullmatch('[0-9a-f]{64}',auto_loop_id)
                    bridge_containers.append(auto_loop_id)
                    subprocess.run(docker+['start',auto_loop_id],capture_output=True,check=True,timeout=30)
                    for _ in range(100):
                        ticks=(lock_dir/'auto_ticks').read_text().strip() if (lock_dir/'auto_ticks').exists() else ''
                        if ticks.isdigit() and int(ticks)>=2:
                            break
                        time.sleep(.2)
                    else:
                        raise AssertionError('automatic scheduler ticks not observed')
                    subprocess.run(docker+['stop','--time','10',auto_loop_id],capture_output=True,check=True,timeout=20)
                    assert subprocess.check_output(docker+['wait',auto_loop_id],text=True,timeout=15).strip()=='0'
                    subprocess.run(docker+['rm',auto_loop_id],capture_output=True,check=True,timeout=15)
                    bridge_containers.remove(auto_loop_id)
                    auto_loop_id=None
                    subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                    native_checked(auto_exec+[auto_queued,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS',flush=True)
                finally:
                    if auto_loop_id is not None:
                        subprocess.run(docker+['rm','-f',auto_loop_id],capture_output=True,check=True,timeout=15)
                        bridge_containers.remove(auto_loop_id)
                    site_path.write_bytes(auto_config)
                    assert site_path.read_bytes()==auto_config
                    native_checked(auto_exec+[auto_restore,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS',flush=True)
                # Drain exactly the automatically queued job after disabling
                # scheduling again, then require a fourth successful DB log.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(auto_exec+[scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS',flush=True)
                # Remove only the synthetic scheduler definition and its four
                # verified logs; preserve every other scheduled definition.
                cleanup_schedule="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped; before=set(frappe.get_all('Scheduled Job Type',pluck='name')); logs=frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},fields=['name','status']); assert len(logs)==4 and all(x.status=='Complete' for x in logs); frappe.db.delete('Scheduled Job Log',{'scheduled_job_type':d.name}); frappe.db.delete('Scheduled Job Type',{'name':d.name,'method':d.method}); assert set(frappe.get_all('Scheduled Job Type',pluck='name'))==before-{d.name}; assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':d.name}); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule,site,scheduled_id],'VERIFY')
                cleanup_schedule_verify="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',sys.argv[2]); assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':sys.argv[2]}); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',app_id],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',app_id],text=True,timeout=10).strip()=='0'
            finally:
                if app_id is not None:
                    subprocess.run(docker+['rm','-f',app_id],capture_output=True,check=True,timeout=15)
                for path,value in originals_config.items():
                    path.write_bytes(value)
                    assert path.read_bytes()==value
            print('CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS',flush=True)
        finally:
            for cid in reversed(attached):
                subprocess.run(docker+['network','disconnect',bridge_id,cid],capture_output=True,check=True,timeout=20)
            for cid in attached:
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert set(obj['NetworkSettings']['Networks'])==originals[cid] and obj['State']['Running']
        print('CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS',flush=True)
finally:
    for cid in reversed(bridge_containers):
        subprocess.run(docker+['rm','-f',cid],capture_output=True,check=True,timeout=15)
    subprocess.run(docker+['network','rm',bridge_id],capture_output=True,check=True,timeout=15)
print('CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS',flush=True)
print('CCPC_RESTORED_HTTP_AUTH_PASS',flush=True)
"""
                        compile(http_code,'<restored-http-auth>','exec')
                        http_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',http_code,restore,*redis_ids[2:4]],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=540)
                        for line in http_result.stdout.splitlines():
                            if re.fullmatch(r'CCPC_HTTP_(?:STAGE_(?:INIT|CLIENT)|(?:LOGIN|IDENTITY|RESOURCE)_STATUS_[1-5][0-9]{2})',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_START_(?:EXIT_[0-9]{1,3}|DIAG_(?:CHDIR|PERMISSION|EXEC|MOUNT|OCI|FILE_MISSING))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_CREATE_(?:EXIT_[0-9]{1,3}|DIAG_(?:MOUNT_CONFIG|MOUNT_MISSING|PERMISSION|FILE_MISSING|USER|EXECUTABLE|ADDRESS|IMAGE|IMAGE_FORMAT|OCI|NOT_DIRECTORY))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_(?:STAGE_(?:INIT|CREATE|CREATED|STARTED|READY)|(?:READY|LOGIN)_STATUS_[0-9]{1,3}|STATE (?:created|running|exited|dead|restarting) [0-9]{1,3}|DIAG (?:PermissionError|ModuleNotFoundError|FileNotFoundError|OperationalError|TypeError|KeyError|Worker failed to boot|Address already in use))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_DIAG_CCPC_SCHED_(?:INACTIVE_FAIL|QUEUE_CHANGED|PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_(?:STAGE_(?:SUBMIT|WORKER|VERIFY)_(?:PASS|FAIL)|DIAG_(?:CCPC_AUTO_DB|CCPC_AUTO_INACTIVE|CCPC_AUTO_FIXTURE|CCPC_AUTO_EMPTY|CCPC_AUTO_SINGLE|CCPC_ENABLED_INITIAL|CCPC_ENABLED_METHOD|CCPC_ENABLED_STOPPED|CCPC_ENABLED_FLAGS|CCPC_ENABLED_GUARD|CCPC_ENABLED_ELIGIBLE|CCPC_ENABLED_EMPTY|CCPC_ENABLED_SELECT|CCPC_ENABLED_DUPLICATE|CCPC_ENABLED_QUEUE|CCPC_ENABLED_RESTORE|LOOP_RUNNING|LOOP_EXITED|SyntaxError|NameError|FileNotFoundError|RuntimeError|ValidationError|PermissionError|AuthenticationError|AssertionError|KeyError|TypeError|ValueError|ImportError|ModuleNotFoundError|AttributeError|NoSuchJobError|ConnectionError|OperationalError))',line):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS','CCPC_HTTP_BRIDGE_PENDING_SITE_PASS','CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS','CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS','CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS','CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS','CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS','CCPC_HTTP_BRIDGE_LOOP_TICK_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS'):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_ANONYMOUS_DENIED','CCPC_HTTP_WRONG_PASSWORD_DENIED','CCPC_HTTP_LOGOUT_REPLAY_DENIED','CCPC_HTTP_LOOPBACK_PASS','CCPC_HTTP_GUNICORN_PASS','CCPC_HTTP_GUNICORN_STOP_PASS','CCPC_HTTP_GUNICORN_RECYCLE_PASS','CCPC_HTTP_GUNICORN_PID_CHANGE_PASS','CCPC_HTTP_NGINX_PASS','CCPC_HTTP_CONTAINER_BACKEND_PASS','CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS','CCPC_HTTP_CONTAINER_PROXY_PASS','CCPC_HTTP_CONTAINER_PROXY_STOP_PASS','CCPC_HTTP_PRIVATE_BRIDGE_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS','CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS','CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS'):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_FRAME frappe/[A-Za-z0-9_/]+[.]py [0-9]{1,6} (?:[A-Za-z_][A-Za-z0-9_]*|<module>)',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_SERVER_(?:NON_JSON|EXCEPTION_(?:AssertionError|ModuleNotFoundError|ImportError|FileNotFoundError|OperationalError|ProgrammingError|ValidationError|AttributeError|TypeError|KeyError|RuntimeError|PermissionError|DoesNotExistError|AuthenticationError|SessionStopped|MandatoryError|LinkValidationError|InternalError|DatabaseError|DataError|IntegrityError|NotImplementedError|ValueError|SiteNotSpecifiedError|RedisConnectionError|ConnectionError|UNCLASSIFIED))',line):
                                print(line,flush=True)
                        # Report only a bounded exception class, never traceback text or response data.
                        for line in http_result.stderr.splitlines():
                            match=re.fullmatch(r'(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Expired))(?::.*)?',line)
                            if match and match.group(1) in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','CalledProcessError','TimeoutExpired'}:
                                print('CCPC_HTTP_EXCEPTION_'+match.group(1),flush=True)
                        need(http_result.returncode==0 and 'CCPC_RESTORED_HTTP_AUTH_PASS' in http_result.stdout.splitlines(),'Restored HTTP authentication failed; private response withheld')
                        print('PASS: restored site WSGI login, authenticated identity and User resource read',flush=True)
                        required_http_markers = {'CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_RESTORED_HTTP_AUTH_PASS'}
                        need(required_http_markers.issubset(set(http_result.stdout.splitlines())), 'Required restored runtime acceptance marker missing')
                        print('PASS: complete restored runtime acceptance markers',flush=True)
                        # Existing target key inventory must not acquire restore keys.
                        for rid,prior in zip(redis_ids[:2],target_keys):
                            need(set(redis_fingerprint(rid)).issubset(set(prior)),'Unexpected target Redis keys during restore')
                        # Check command counters before opening another digest client.
                        for rid,prior in zip(redis_ids[:2],target_commands):
                            need(command_counts(rid)==prior,'Unexpected target Redis command activity during restore')
                        for rid,prior in zip(redis_ids[:2],target_values):
                            after=key_values(rid)
                            need(all(key in prior and prior[key]==value for key,value in after.items()),'Target Redis value changed during restore')
                        print('PASS: target Redis command counters unchanged and surviving value digests identical',flush=True)
                        need(bool(redis_fingerprint(redis_ids[2])),'Restored cache was not exercised')
                        print('PASS: dedicated restored Redis endpoints, empty initial state and no new target keys',flush=True)
                    finally:
                        root_private('DROP USER '+restore_identity+';')
                    rejected(restored_login(restore),(1045,),'Revoked restore credential still authenticates')
                    print('PASS: independent restore credentials, cross-database denial and revocation',flush=True)

                finally:
                    sql('DROP DATABASE '+restore)
                need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+restore+"'")=='0','Restored database cleanup failed')
            print('PASS: private reference restore cleanup; no artifact publication',flush=True)



        finally:
            for rid in reversed(redis_ids):
                subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=15,check=True)
    finally:
        # Only this exact newly created hosted account, never the source.
        root_private('DROP USER '+identity+';')
    need(sql("SELECT COUNT(*) FROM mysql.user WHERE User='"+account+"'")=='0',
         'Fresh target-account cleanup failed')
    rejected(ordinary('SELECT 1;'),(1045,),'Removed account still authenticates')
    print('PASS: exact temporary target DB credential revoked and subsequent authentication denied',flush=True)
    print('HOLD: hosted synthetic reference restore and runtime checks only; no reusable database publication, existing-site migration or live deployment; no original site config, auth/session/user or user role assignment rows or Redis contents exported',flush=True)


if __name__ == '__main__':
    run()
,path)
                        if match:
                            print('CCPC_HTTP_FRAME '+match.group(1)+' '+line+' '+func,flush=True)
        kind=payload.get('exc_type')
        if isinstance(kind,str) and kind in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ProgrammingError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','AuthenticationError','SessionStopped','MandatoryError','LinkValidationError','InternalError','DatabaseError','DataError','IntegrityError','NotImplementedError','ValueError','SiteNotSpecifiedError','RedisConnectionError','ConnectionError'}:
            print('CCPC_HTTP_SERVER_EXCEPTION_'+kind,flush=True)
        else:
            print('CCPC_HTTP_SERVER_EXCEPTION_UNCLASSIFIED',flush=True)
    else:
        print('CCPC_HTTP_SERVER_NON_JSON',flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Logged In'
response=client.get('/api/method/frappe.auth.get_logged_user',base_url=base)
print('CCPC_HTTP_IDENTITY_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Administrator'
response=client.get('/api/resource/User/Administrator',base_url=base)
print('CCPC_HTTP_RESOURCE_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json()['data']['name']=='Administrator'
# Independent anonymous and wrong-password clients must not inherit the session.
anonymous=Client(application,Response)
denied=anonymous.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_ANONYMOUS_DENIED',flush=True)
wrong=Client(application,Response)
denied=wrong.post('/api/method/login',data={'usr':'Administrator','pwd':secrets.token_hex(32)},base_url=base)
assert denied.status_code in (401,403)
denied=wrong.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_WRONG_PASSWORD_DENIED',flush=True)
# Replay the old session cookie in a separate client after native logout.
sid=client.get_cookie('sid',domain=site)
assert sid and sid.value not in ('','Guest')
response=client.post('/api/method/logout',base_url=base)
assert response.status_code==200
denied=client.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
replay=Client(application,Response)
replay.set_cookie('sid',sid.value,domain=site)
denied=replay.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_LOGOUT_REPLAY_DENIED',flush=True)
# Exercise an actual loopback TCP listener, not just Werkzeug's in-process client.
from werkzeug.serving import make_server
import threading
import requests
server=make_server('127.0.0.1',0,application)
thread=threading.Thread(target=server.serve_forever,daemon=True)
thread.start()
try:
    url='http://127.0.0.1:'+str(server.server_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/method/frappe.auth.get_logged_user',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_LOOPBACK_PASS',flush=True)
finally:
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()
    assert not thread.is_alive()
"""
                                compile(repeat_http_code,'<repeat-http>','exec')
                                result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',repeat_http_code,second],cwd=repeat_sites,env=child_env,text=True,capture_output=True,timeout=120)
                                for line in result.stdout.splitlines():
                                    if re.fullmatch(r'CCPC_HTTP_(?:STAGE_[A-Z]+|[A-Z_]+STATUS_[0-9]+|[A-Z_]+_DENIED|LOOPBACK_PASS|SERVER_EXCEPTION_[A-Za-z]+)',line):
                                        print('REPEAT '+line,flush=True)
                                need(result.returncode==0 and 'CCPC_HTTP_LOOPBACK_PASS' in result.stdout.splitlines(),'Second native HTTP authentication failed')
                                need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),restore)=='0','Second HTTP changed first sessions')
                                need([repeat_stats(rid) for rid in redis_ids[:4]]==other_stats,'Second HTTP touched another Redis endpoint')
                                print('PASS: second independent native HTTP authentication and logout',flush=True)



                            finally:
                                root_private('DROP USER '+second_identity+';')
                            rejected(second_login(second),(1045,),'Revoked repeat credential still authenticates')
                        finally:
                            sql('DROP DATABASE '+second)
                        need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+second+"'")=='0','Repeat schema cleanup failed')
                        need(restored_login(restore).returncode==0,'First restore lost access after second cleanup')
                        print('PASS: independent second private seed SQL restore, exact rows, credential isolation and teardown',flush=True)
                        # Fresh site config and native account creation, never a user/auth dump.
                        (Path(temp)/'logs').mkdir(mode=0o700,exist_ok=True)
                        restore_sites=Path(temp)/'account-sites'
                        restore_sites.mkdir(mode=0o700)
                        restore_site=restore_sites/'ci-restored.localhost'
                        restore_site.mkdir(mode=0o700)
                        (restore_sites/'apps.txt').write_text('frappe\nerpnext\n')
                        for rel in ('public/files','private/files','private/backups','locks','logs'):
                            (restore_site/rel).mkdir(parents=True,exist_ok=True)
                        # Dedicated Redis processes for the restored site; never reuse target cache/queue.
                        write_config(restore_sites/'common_site_config.json',dict(redis_cache=endpoints[2],redis_queue=endpoints[3],redis_socketio=endpoints[3],developer_mode=0))
                        for rid in redis_ids[2:4]:
                            need(subprocess.check_output(docker+['exec',rid,'redis-cli','DBSIZE'],text=True,timeout=5).strip()=='0','Restore Redis not empty before native initialization')
                        def redis_fingerprint(rid):
                            # Redis DEBUG DIGEST is disabled by default; use private
                            # key inventory only, never log key names or values.
                            return subprocess.check_output(docker+['exec',rid,'redis-cli','--scan'],timeout=10).splitlines()
                        target_keys=[sorted(redis_fingerprint(rid)) for rid in redis_ids[:2]]
                        # These dedicated synthetic target services should be idle.
                        # Track every command count except our own read-only probes.
                        def command_counts(rid):
                            raw=subprocess.check_output(docker+['exec',rid,'redis-cli','INFO','commandstats'],text=True,timeout=10)
                            result={}
                            for line in raw.splitlines():
                                match=re.fullmatch(r'cmdstat_([^:]+):calls=([0-9]+),.*',line)
                                if match and match.group(1) not in ('info','scan','dump'):
                                    result[match.group(1)]=int(match.group(2))
                            return result
                        def key_values(rid):
                            # Binary-safe Redis DUMP via Python client in the pinned bench.
                            # Only digest maps are returned to the private parent process.
                            idx=redis_ids.index(rid)
                            code="import redis,sys,hashlib,json; r=redis.Redis.from_url(sys.argv[1]); print(json.dumps({k.hex():hashlib.sha256(v).hexdigest() for k in r.scan_iter() if (v:=r.dump(k)) is not None},sort_keys=True))"
                            result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',code,endpoints[idx]],capture_output=True,text=True,timeout=30)
                            need(result.returncode==0,'Private Redis value digest failed')
                            return json.loads(result.stdout)
                        target_values=[key_values(rid) for rid in redis_ids[:2]]
                        target_commands=[command_counts(rid) for rid in redis_ids[:2]]
                        write_config(restore_site/'site_config.json',dict(db_name=restore,db_user=restore_account,db_password=restore_password,db_type='mariadb',db_host='127.0.0.1',db_port=3306,developer_mode=0,pause_scheduler=1,disable_scheduler=1))
                        compile(account_code,'<restored-accounts>','exec')
                        # Kill a fresh initializer after acquiring its database lock and
                        # making an uncommitted native account write, before normal bootstrap.
                        interrupted_code=account_code.replace("    install_basic_docs()", """    frappe.get_doc(dict(doctype='User',email='ccpc-interrupted@example.invalid',first_name='Interrupted',enabled=0,send_welcome_email=0)).insert(ignore_permissions=True)
    print('CCPC_INTERRUPTED_WRITE_READY',flush=True)
    sys.stdin.readline()
    raise RuntimeError('Interruption fixture was not killed')""",1)
                        compile(interrupted_code,'<interrupted-accounts>','exec')
                        interruption_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        interruption_hashes={}
                        for table in interruption_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing interruption table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            interruption_hashes[table]=(query,sql(query,restore))
                        interrupted=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',interrupted_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([interrupted.stdout],[],[],60)[0]),'Interrupted initializer readiness timeout')
                            need(interrupted.stdout.readline().strip()=='CCPC_INTERRUPTED_WRITE_READY','Interrupted initializer did not reach write boundary')
                            interrupted.kill()
                            interrupted.communicate(timeout=30)
                            need(interrupted.returncode==-9,'Initializer was not forcibly interrupted')
                        finally:
                            if interrupted.poll() is None:
                                interrupted.kill()
                                interrupted.communicate()
                        for table,(query,prior) in interruption_hashes.items():
                            need(sql(query,restore)==prior,'Interrupted initializer left protected rows in '+table)
                        print('PASS: forced precommit initializer interruption rolled back protected rows',flush=True)
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        fresh_start=Barrier(3,timeout=20)
                        def fresh_attempt():
                            fresh_start.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            fresh_attempts=[pool.submit(fresh_attempt) for _ in range(2)]
                            fresh_start.wait()
                            fresh_results=[attempt.result() for attempt in fresh_attempts]
                        for result in fresh_results:
                            if result.returncode!=0:
                                print('Concurrent fresh account diagnostic: returncode='+str(result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',result.stderr)),flush=True)
                        need(all(result.returncode==0 for result in fresh_results),'Concurrent fresh account initialization failed')
                        need(sum('CCPC_RESTORED_ACCOUNTS_PASS' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one fresh initializer')
                        need(sum('CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in result.stdout.splitlines() for result in fresh_results)==1,'Expected exactly one guarded initializer')
                        print('PASS: concurrent fresh account initialization; exactly one creator and one guarded replay',flush=True)
                        need(builtin_roles(restore)==source_roles,'Restored built-in user roles differ')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Unexpected restored auth inventory')
                        need(sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',restore)==sql(role_full_projection+' WHERE '+role_filter+' ORDER BY 1',TARGET),'Account bootstrap changed standard roles')
                        print('PASS: independent restored native accounts and 46 user roles; fresh password accepted, original/wrong rejected',flush=True)
                        # Exercise native permission evaluation in the restored site.
                        permission_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    frappe.set_user('Guest')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert not frappe.has_permission(dt,ptype='write'), 'Guest write permission: '+dt
    assert not frappe.has_permission('User',ptype='create')
    frappe.set_user('Administrator')
    for dt in ('User','Role','System Settings','Accounts Settings'):
        assert frappe.has_permission(dt,ptype='read'), 'Administrator read permission: '+dt
    assert frappe.db.count('Sessions')==0
    frappe.db.rollback()
    print('CCPC_RESTORED_PERMISSIONS_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        compile(permission_code,'<restored-permissions>','exec')
                        permission_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',permission_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        if permission_result.returncode!=0:
                            print('Restored permission diagnostic: returncode='+str(permission_result.returncode)+' stderr_classes='+repr(re.findall(r'(?m)^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)):',permission_result.stderr)),flush=True)
                        need(permission_result.returncode==0 and 'CCPC_RESTORED_PERMISSIONS_PASS' in permission_result.stdout.splitlines(),'Restored native permission evaluation failed')
                        need(builtin_roles(restore)==source_roles,'Permission evaluation changed user roles')
                        need(sql('SELECT COUNT(*) FROM '+quoted('__Auth'),restore)=='1','Permission evaluation changed auth inventory')
                        need(sql('SELECT COUNT(*) FROM '+quoted('tabSessions'),restore)=='0','Permission evaluation created sessions')
                        print('PASS: restored native Guest write denial and Administrator read permission; no session or role changes',flush=True)
                        # Repeat-safe account initialization gate: existing accounts must
                        # never trigger password rotation or native installer replay.
                        repeat_code="""import sys
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    def initialize_guard():
        users=set(frappe.get_all('User',pluck='name'))
        auth=frappe.db.sql('SELECT COUNT(*) FROM '+chr(96)+'__Auth'+chr(96))[0][0]
        if users=={'Administrator','Guest'} and auth==1:
            return 'already-initialized'
        if users or auth:
            raise RuntimeError('Partial account inventory')
        return 'empty'
    assert initialize_guard()=='already-initialized'
    assert initialize_guard()=='already-initialized'
    frappe.db.rollback()
    print('CCPC_REPEAT_GUARD_PASS',flush=True)
finally:
    frappe.destroy()
"""
                        protected_account_tables=('tabUser','__Auth','tabHas Role','tabSessions')
                        account_hashes={}
                        for table in protected_account_tables:
                            fields=[row[0] for row in rows("SELECT COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='"+restore+"' AND TABLE_NAME='"+table+"' ORDER BY ORDINAL_POSITION")]
                            need(bool(fields),'Missing protected account table columns')
                            query='SELECT SHA2(JSON_ARRAY('+','.join(quoted(field) for field in fields)+'),256) FROM '+quoted(table)+' ORDER BY 1'
                            account_hashes[table]=(query,sql(query,restore))
                        repeat_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',repeat_code,restore],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(repeat_result.returncode==0 and 'CCPC_REPEAT_GUARD_PASS' in repeat_result.stdout.splitlines(),'Restored repeat account guard failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Repeat account guard changed '+table)
                        print('PASS: repeat account guard preserves full user/auth/role/session rows',flush=True)
                        for attempt in range(2):
                            replay=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Actual account initializer replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Actual initializer replay changed '+table)
                        print('PASS: actual account initializer replay preserves full protected rows',flush=True)
                        # Concurrent replay against the same restored database.
                        from concurrent.futures import ThreadPoolExecutor
                        from threading import Barrier
                        start_replay=Barrier(3,timeout=20)
                        def concurrent_replay():
                            start_replay.wait()
                            return subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        with ThreadPoolExecutor(max_workers=2) as pool:
                            attempts=[pool.submit(concurrent_replay) for _ in range(2)]
                            start_replay.wait()
                            for attempt in attempts:
                                replay=attempt.result()
                                need(replay.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in replay.stdout.splitlines(),'Concurrent account replay failed')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Concurrent initializer replay changed '+table)
                        print('PASS: two concurrent account initializer replays preserve full protected rows',flush=True)
                        lock_code="""import sys,subprocess
import frappe
frappe.init('ci-restored.localhost',sites_path='.')
frappe.connect()
try:
    lock='ccpc-restored-accounts:'+sys.argv[1]
    assert frappe.db.sql('SELECT GET_LOCK(%s,10)',(lock,))[0][0]==1
    print('CCPC_LOCK_HELD',flush=True)
    assert sys.stdin.readline().strip()=='release'
    assert frappe.db.sql('SELECT RELEASE_LOCK(%s)',(lock,))[0][0]==1
finally:
    frappe.destroy()
"""
                        holder=subprocess.Popen([str(bench/'env/bin/python'),'-B','-c',lock_code,restore],cwd=restore_sites,env=child_env,text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                        try:
                            import select
                            need(bool(select.select([holder.stdout],[],[],30)[0]),'Lock holder readiness timeout')
                            need(holder.stdout.readline().strip()=='CCPC_LOCK_HELD','Lock holder failed')
                            blocked=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(blocked.returncode==23 and 'CCPC_ACCOUNT_LOCK_UNAVAILABLE' in blocked.stdout.splitlines(),'Initializer did not fail closed under lock contention')
                            holder.communicate(input='release\n',timeout=30)
                            need(holder.returncode==0,'Lock holder release failed')
                        finally:
                            if holder.poll() is None:
                                holder.kill()
                                holder.communicate()
                        recovered=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                        need(recovered.returncode==0 and 'CCPC_RESTORED_ACCOUNTS_ALREADY_INITIALIZED' in recovered.stdout.splitlines(),'Initializer did not recover after lock release')
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Lock contention changed '+table)
                        print('PASS: forced account lock timeout fails closed; release permits retry without protected row changes',flush=True)
                        # Temporarily rename only the synthetic Guest row to simulate an incomplete
                        # inventory without deleting credentials or changing role assignments.
                        need(sql("SELECT COUNT(*) FROM tabUser WHERE name='CCPC-PARTIAL-GUEST'",restore)=='0','Partial fixture name collision')
                        sql("UPDATE tabUser SET name='CCPC-PARTIAL-GUEST' WHERE name='Guest'",restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Partial account state not explicitly rejected')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial rejection changed '+table)
                        finally:
                            sql("UPDATE tabUser SET name='Guest' WHERE name='CCPC-PARTIAL-GUEST'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial fixture cleanup changed '+table)
                        print('PASS: partial account inventory rejected without protected row changes; fixture restored',flush=True)
                        # Simulate a committed but incomplete role inventory with both users intact.
                        role_filter="parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='System Manager'"
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE "+role_filter,restore)=='1','Expected unique System Manager assignment')
                        need(sql("SELECT COUNT(*) FROM `tabHas Role` WHERE role='CCPC-PARTIAL-ROLE'",restore)=='0','Partial role fixture collision')
                        sql("UPDATE `tabHas Role` SET role='CCPC-PARTIAL-ROLE' WHERE "+role_filter,restore)
                        try:
                            partial_hashes={table:sql(query,restore) for table,(query,prior) in account_hashes.items()}
                            partial=subprocess.run([str(bench/'env/bin/python'),'-B','-c',account_code,restore],input=os.environ['CI_ADMIN_PASSWORD']+'\n',cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=120)
                            need(partial.returncode==24 and 'CCPC_ACCOUNT_PARTIAL_STATE' in partial.stdout.splitlines(),'Incomplete role inventory accepted as initialized')
                            for table,(query,prior) in account_hashes.items():
                                need(sql(query,restore)==partial_hashes[table],'Partial role rejection changed '+table)
                        finally:
                            sql("UPDATE `tabHas Role` SET role='System Manager' WHERE parent='Administrator' AND parenttype='User' AND parentfield='roles' AND role='CCPC-PARTIAL-ROLE'",restore)
                        for table,(query,prior) in account_hashes.items():
                            need(sql(query,restore)==prior,'Partial role cleanup changed '+table)
                        print('PASS: incomplete Administrator role inventory rejected despite matching user and auth counts',flush=True)
                        # Exercise the real WSGI HTTP request stack on the private restored site.
                        # No listener, external traffic, credential export or session publication.
                        http_code="""import sys,secrets,os
import frappe
from frappe.utils.password import update_password
from frappe.app import application
from werkzeug.test import Client
from werkzeug.wrappers import Response
site='ci-restored.localhost'
print('CCPC_HTTP_STAGE_INIT',flush=True)
frappe.init(site,sites_path='.')
frappe.connect()
try:
    assert frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[1]
    assert frappe.conf.pause_scheduler==1 and frappe.conf.disable_scheduler==1
    policy=frappe.get_doc('System Settings')
    assert policy.allow_consecutive_login_attempts==10
    assert policy.allow_login_after_fail==60
    fresh=secrets.token_hex(32)
    update_password('Administrator',fresh)
    frappe.db.commit()
finally:
    frappe.destroy()
print('CCPC_HTTP_STAGE_CLIENT',flush=True)
client=Client(application,Response)
base='http://'+site
# Observe only TypeError propagation coordinates, not exception values or locals.
from collections import deque
import re
type_frames=deque(maxlen=32)
def observe(frame,event,arg):
    if event=='exception' and arg[0] is TypeError:
        match=re.search(r'(?:^|/)frappe/((?:frappe/)?[A-Za-z0-9_/]+[.]py)$',frame.f_code.co_filename)
        if match:
            path=match.group(1)
            if not path.startswith('frappe/'):
                path='frappe/'+path
            name=frame.f_code.co_name
            if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*|<module>',name):
                type_frames.append((path,frame.f_lineno,name))
    return observe
sys.settrace(observe)
try:
    response=client.post('/api/method/login',data={'usr':'Administrator','pwd':fresh},base_url=base)
finally:
    sys.settrace(None)
if response.status_code!=200:
    for path,line,name in dict.fromkeys(type_frames):
        print('CCPC_HTTP_FRAME '+path+' '+str(line)+' '+name,flush=True)
print('CCPC_HTTP_LOGIN_STATUS_'+str(response.status_code),flush=True)
if response.status_code!=200:
    # Frappe JSON errors expose exc_type; never print exception messages or tracebacks.
    payload=response.get_json(silent=True)
    if isinstance(payload,dict):
        import re,json
        trace=payload.get('exc')
        if isinstance(trace,str):
            try:
                trace=json.loads(trace)
            except ValueError:
                trace=[trace]
        if isinstance(trace,list):
            for entry in trace[:4]:
                if isinstance(entry,str):
                    frames=re.findall(r'File "([^"]+)", line ([0-9]+), in ([A-Za-z_][A-Za-z0-9_]*|<module>)',entry)
                    for path,line,func in frames[-12:]:
                        match=re.search(r'/apps/frappe/(frappe/[A-Za-z0-9_/]+[.]py)$',path)
                        if match:
                            print('CCPC_HTTP_FRAME '+match.group(1)+' '+line+' '+func,flush=True)
        kind=payload.get('exc_type')
        if isinstance(kind,str) and kind in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ProgrammingError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','AuthenticationError','SessionStopped','MandatoryError','LinkValidationError','InternalError','DatabaseError','DataError','IntegrityError','NotImplementedError','ValueError','SiteNotSpecifiedError','RedisConnectionError','ConnectionError'}:
            print('CCPC_HTTP_SERVER_EXCEPTION_'+kind,flush=True)
        else:
            print('CCPC_HTTP_SERVER_EXCEPTION_UNCLASSIFIED',flush=True)
    else:
        print('CCPC_HTTP_SERVER_NON_JSON',flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Logged In'
response=client.get('/api/method/frappe.auth.get_logged_user',base_url=base)
print('CCPC_HTTP_IDENTITY_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json().get('message')=='Administrator'
response=client.get('/api/resource/User/Administrator',base_url=base)
print('CCPC_HTTP_RESOURCE_STATUS_'+str(response.status_code),flush=True)
assert response.status_code==200 and response.get_json()['data']['name']=='Administrator'
# Independent anonymous and wrong-password clients must not inherit the session.
anonymous=Client(application,Response)
denied=anonymous.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_ANONYMOUS_DENIED',flush=True)
wrong=Client(application,Response)
denied=wrong.post('/api/method/login',data={'usr':'Administrator','pwd':secrets.token_hex(32)},base_url=base)
assert denied.status_code in (401,403)
denied=wrong.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_WRONG_PASSWORD_DENIED',flush=True)
# Replay the old session cookie in a separate client after native logout.
sid=client.get_cookie('sid',domain=site)
assert sid and sid.value not in ('','Guest')
response=client.post('/api/method/logout',base_url=base)
assert response.status_code==200
denied=client.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
replay=Client(application,Response)
replay.set_cookie('sid',sid.value,domain=site)
denied=replay.get('/api/resource/User/Administrator',base_url=base)
assert denied.status_code in (401,403)
print('CCPC_HTTP_LOGOUT_REPLAY_DENIED',flush=True)
# Exercise an actual loopback TCP listener, not just Werkzeug's in-process client.
from werkzeug.serving import make_server
import threading
import requests
server=make_server('127.0.0.1',0,application)
thread=threading.Thread(target=server.serve_forever,daemon=True)
thread.start()
try:
    url='http://127.0.0.1:'+str(server.server_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/method/frappe.auth.get_logged_user',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json().get('message')=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_LOOPBACK_PASS',flush=True)
finally:
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()
    assert not thread.is_alive()
# Real Gunicorn worker process on an inherited private loopback socket.
import socket,subprocess,time
from pathlib import Path
with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
    listener.bind(('127.0.0.1',0))
    listener.listen(128)
    port=listener.getsockname()[1]
    fd=listener.fileno()
    gunicorn=Path(sys.executable).parent/'gunicorn'
    assert gunicorn.is_file()
    with open(os.devnull,'wb') as sink:
        process=subprocess.Popen([str(gunicorn),'--bind','fd://'+str(fd),'--workers','2','--timeout','30','--max-requests','1','frappe.app:application'],pass_fds=(fd,),stdout=sink,stderr=sink)
        try:
            url='http://127.0.0.1:'+str(port)
            with requests.Session() as network:
                network.trust_env=False
                network.headers.update({'Host':site})
                for attempt in range(30):
                    assert process.poll() is None
                    try:
                        denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        break
                    except requests.exceptions.RequestException:
                        time.sleep(.25)
                else:
                    raise RuntimeError('Gunicorn readiness failed')
                assert denied.status_code in (401,403)
                response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                # Observe actual Linux child process identities, not just configuration.
                children_path=Path('/proc')/str(process.pid)/'task'/str(process.pid)/'children'
                def worker_ids():
                    return {int(pid) for pid in children_path.read_text().split()}
                observed_workers=worker_ids()
                assert observed_workers
                initial_workers=set(observed_workers)
                for _ in range(4):
                    response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                    assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                    observed_workers.update(worker_ids())
                for _ in range(40):
                    observed_workers.update(worker_ids())
                    if observed_workers-initial_workers and len(observed_workers)>=3:
                        break
                    time.sleep(.1)
                assert observed_workers-initial_workers and len(observed_workers)>=3
                print('CCPC_HTTP_GUNICORN_PID_CHANGE_PASS',flush=True)
                print('CCPC_HTTP_GUNICORN_RECYCLE_PASS',flush=True)
                response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            # Hosted Linux Docker nginx, host networking only for loopback upstream.
            # No external listener, no site files or credentials mounted.
            import tempfile
            docker=['docker','--host','unix:///var/run/docker.sock']
            image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
            with tempfile.TemporaryDirectory(prefix='ccpc-nginx-') as tmp:
                with socket.socket() as probe:
                    probe.bind(('127.0.0.1',0))
                    proxy_port=probe.getsockname()[1]
                config=Path(tmp)/'nginx.conf'
                config.write_text('events {} http { access_log off; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(port)+'; } } }')
                config.chmod(0o644)
                rid=subprocess.check_output(docker+['run','-d','--rm','--network','host','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly',image],stderr=subprocess.DEVNULL,text=True,timeout=90).strip()
                assert re.fullmatch('[0-9a-f]{64}',rid)
                try:
                    proxy='http://127.0.0.1:'+str(proxy_port)
                    with requests.Session() as network:
                        network.trust_env=False
                        network.headers.update({'Host':site})
                        for _ in range(30):
                            try:
                                denied=network.get(proxy+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                                if denied.status_code in (401,403):
                                    break
                            except requests.exceptions.RequestException:
                                pass
                            time.sleep(.25)
                        else:
                            raise RuntimeError('Private nginx readiness failed')
                        response=network.post(proxy+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json().get('message')=='Logged In'
                        response=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                        response=network.post(proxy+'/api/method/logout',timeout=15,allow_redirects=False)
                        assert response.status_code==200
                        denied=network.get(proxy+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                        assert denied.status_code in (401,403)
                    print('CCPC_HTTP_NGINX_PASS',flush=True)
                finally:
                    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
            print('CCPC_HTTP_GUNICORN_PASS',flush=True)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                raise RuntimeError('Gunicorn graceful shutdown failed')
            assert process.returncode==0
print('CCPC_HTTP_GUNICORN_STOP_PASS',flush=True)
# First containerized backend gate: private host loopback only.
print('CCPC_HTTP_BACKEND_STAGE_INIT',flush=True)
image=os.environ['CCPC_POPULATED_IMAGE']
assert re.fullmatch('sha256:[0-9a-f]{64}',image)
docker=['docker','--host','unix:///var/run/docker.sock']
with socket.socket() as probe:
    probe.bind(('127.0.0.1',0))
    backend_port=probe.getsockname()[1]
root=Path.cwd()
bench_root='/home/frappe/frappe-bench'
# Match the previously accepted runtime UID. Grant access only to the
# disposable restored tree, retaining private file modes.
assert os.getuid()!=0
assert root.name=='account-sites' and root.parent.name.startswith('restore-review-')
assert not any(p.is_symlink() for p in root.rglob('*'))
ownership_paths=[root,root.parent/'logs',*root.rglob('*'),*(root.parent/'logs').rglob('*')]
# ACLs preserve host ownership and grant only the known container identity.
subprocess.run(['setfacl','-m','u:1000:rwx',str(root),str(root.parent/'logs')],check=True,capture_output=True,timeout=15)
for path in ownership_paths[2:]:
    subprocess.run(['setfacl','-m','u:1000:'+('rwx' if path.is_dir() else 'rw-'),str(path)],check=True,capture_output=True,timeout=15)
print('CCPC_HTTP_BACKEND_STAGE_CREATE',flush=True)
created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','127.0.0.1:'+str(backend_port),'--workers','1','--timeout','30','frappe.app:application'],text=True,capture_output=True,timeout=30)
if created.returncode:
    print('CCPC_HTTP_BACKEND_CREATE_EXIT_'+str(created.returncode),flush=True)
    for token,kind in (('invalid mount config','MOUNT_CONFIG'),('bind source path does not exist','MOUNT_MISSING'),('permission denied','PERMISSION'),('no such file or directory','FILE_MISSING'),('unable to find user','USER'),('executable file not found','EXECUTABLE'),('address already in use','ADDRESS'),('no such image','IMAGE'),('invalid reference format','IMAGE_FORMAT'),('OCI runtime create failed','OCI'),('not a directory','NOT_DIRECTORY')):
        if token in created.stderr.lower():
            print('CCPC_HTTP_BACKEND_CREATE_DIAG_'+kind,flush=True)
    raise RuntimeError('Container backend creation failed')
rid=created.stdout.strip()
assert re.fullmatch('[0-9a-f]{64}',rid)
print('CCPC_HTTP_BACKEND_STAGE_CREATED',flush=True)
try:
    started=subprocess.run(docker+['start',rid],capture_output=True,text=True,timeout=30)
    if started.returncode:
        print('CCPC_HTTP_BACKEND_START_EXIT_'+str(started.returncode),flush=True)
        for token,kind in (('chdir','CHDIR'),('permission denied','PERMISSION'),('exec','EXEC'),('mount','MOUNT'),('OCI runtime','OCI'),('no such file','FILE_MISSING')):
            if token.lower() in started.stderr.lower():
                print('CCPC_HTTP_BACKEND_START_DIAG_'+kind,flush=True)
        raise RuntimeError('Container backend start failed')
    print('CCPC_HTTP_BACKEND_STAGE_STARTED',flush=True)
    url='http://127.0.0.1:'+str(backend_port)
    with requests.Session() as network:
        network.trust_env=False
        network.headers.update({'Host':site})
        last_status=0
        for _ in range(40):
            try:
                denied=network.get(url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                last_status=denied.status_code
                if denied.status_code in (401,403):
                    break
            except requests.exceptions.RequestException:
                pass
            time.sleep(.25)
        else:
            print('CCPC_HTTP_BACKEND_READY_STATUS_'+str(last_status),flush=True)
            state=subprocess.check_output(docker+['inspect','--format','{{.State.Status}} {{.State.ExitCode}}',rid],text=True,timeout=10).strip()
            if re.fullmatch(r'(?:created|running|exited|dead|restarting) [0-9]{1,3}',state):
                print('CCPC_HTTP_BACKEND_STATE '+state,flush=True)
            logs=subprocess.run(docker+['logs','--tail','100',rid],capture_output=True,text=True,timeout=10)
            for kind in ('PermissionError','ModuleNotFoundError','FileNotFoundError','OperationalError','TypeError','KeyError','Worker failed to boot','Address already in use'):
                if kind in logs.stdout or kind in logs.stderr:
                    print('CCPC_HTTP_BACKEND_DIAG '+kind,flush=True)
            raise RuntimeError('Container backend readiness failed')
        print('CCPC_HTTP_BACKEND_STAGE_READY',flush=True)
        response=network.post(url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
        print('CCPC_HTTP_BACKEND_LOGIN_STATUS_'+str(response.status_code),flush=True)
        assert response.status_code==200 and response.json().get('message')=='Logged In'
        response=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert response.status_code==200 and response.json()['data']['name']=='Administrator'
        response=network.post(url+'/api/method/logout',timeout=15,allow_redirects=False)
        assert response.status_code==200
        denied=network.get(url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
        assert denied.status_code in (401,403)
    print('CCPC_HTTP_CONTAINER_BACKEND_PASS',flush=True)
    # Exercise two actual containers together before moving to a private bridge.
    with tempfile.TemporaryDirectory(prefix='ccpc-restored-proxy-') as tmp:
        with socket.socket() as probe:
            probe.bind(('127.0.0.1',0))
            proxy_port=probe.getsockname()[1]
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 127.0.0.1:'+str(proxy_port)+'; location / { proxy_set_header Host $http_host; proxy_pass http://127.0.0.1:'+str(backend_port)+'; } } }')
        config.chmod(0o644)
        proxy_image='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'
        proxy_created=subprocess.run(docker+['create','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--user','101:101','--read-only','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'],capture_output=True,text=True,timeout=30)
        assert proxy_created.returncode==0, 'Restored proxy creation failed'
        proxy_id=proxy_created.stdout.strip()
        assert re.fullmatch('[0-9a-f]{64}',proxy_id)
        try:
            subprocess.run(docker+['start',proxy_id],capture_output=True,check=True,timeout=30)
            proxy_url='http://127.0.0.1:'+str(proxy_port)
            with requests.Session() as via_proxy:
                via_proxy.trust_env=False
                via_proxy.headers.update({'Host':site})
                for _ in range(40):
                    try:
                        denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=2,allow_redirects=False)
                        if denied.status_code in (401,403):
                            break
                    except requests.exceptions.RequestException:
                        pass
                    time.sleep(.25)
                else:
                    raise RuntimeError('Restored proxy readiness failed')
                response=via_proxy.post(proxy_url+'/api/method/login',data={'usr':'Administrator','pwd':fresh},timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json().get('message')=='Logged In'
                response=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert response.status_code==200 and response.json()['data']['name']=='Administrator'
                response=via_proxy.post(proxy_url+'/api/method/logout',timeout=15,allow_redirects=False)
                assert response.status_code==200
                denied=via_proxy.get(proxy_url+'/api/resource/User/Administrator',timeout=15,allow_redirects=False)
                assert denied.status_code in (401,403)
            print('CCPC_HTTP_CONTAINER_PROXY_PASS',flush=True)
            subprocess.run(docker+['stop','-t','15',proxy_id],capture_output=True,check=True,timeout=25)
            assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',proxy_id],text=True,timeout=10).strip()=='0'
        finally:
            subprocess.run(docker+['rm','-f',proxy_id],capture_output=True,check=True,timeout=15)
        print('CCPC_HTTP_CONTAINER_PROXY_STOP_PASS',flush=True)
    subprocess.run(docker+['stop','-t','15',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25,check=True)
    assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',rid],text=True,timeout=10).strip()=='0'
finally:
    subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)
print('CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS',flush=True)
# Verify private bridge DNS, membership and HTTP with the same immutable images
# before attaching any database or Redis service to a new network.
import json
bridge_name='ccpc-restore-'+secrets.token_hex(8)
bridge_id=subprocess.check_output(docker+['network','create','--driver','bridge','--internal',bridge_name],text=True,timeout=20).strip()
assert re.fullmatch('[0-9a-f]{64}',bridge_id)
bridge_containers=[]
try:
    with tempfile.TemporaryDirectory(prefix='ccpc-bridge-proxy-') as tmp:
        config=Path(tmp)/'nginx.conf'
        config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_pass http://backend:8000; } } }')
        config.chmod(0o644)
        def bridge_create(args):
            cid=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--read-only']+args,text=True,timeout=30).strip()
            assert re.fullmatch('[0-9a-f]{64}',cid)
            bridge_containers.append(cid)
            return cid
        # No site files, credentials or service endpoints are mounted in this gate.
        backend=bridge_create(['--network-alias','backend','--user','1000:1000','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',"from http.server import BaseHTTPRequestHandler,HTTPServer; H=type('H',(BaseHTTPRequestHandler,),{'do_GET':lambda self:(self.send_response(200),self.end_headers(),self.wfile.write(b'ccpc-bridge-ok'))}); HTTPServer(('0.0.0.0',8000),H).serve_forever()"])
        subprocess.run(docker+['start',backend],capture_output=True,check=True,timeout=30)
        proxy=bridge_create(['--network-alias','frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
        subprocess.run(docker+['start',proxy],capture_output=True,check=True,timeout=30)
        net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
        assert net['Id']==bridge_id and net['Internal'] and net['Driver']=='bridge'
        assert set(net['Containers'])=={backend,proxy}
        for cid in bridge_containers:
            obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
            assert obj['State']['Running'] and set(obj['NetworkSettings']['Networks'])=={bridge_name}
            assert not obj['HostConfig']['PortBindings']
        for _ in range(30):
            check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',"import urllib.request; assert urllib.request.urlopen('http://frontend:8080/',timeout=2).read()==b'ccpc-bridge-ok'"],capture_output=True,timeout=5)
            if check.returncode==0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('Private bridge HTTP failed')
        print('CCPC_HTTP_PRIVATE_BRIDGE_PASS',flush=True)
        # Attach only the exact hosted DB and dedicated restored Redis IDs.
        # The existing host endpoints remain intact; detach in reverse order.
        dependencies=[os.environ['CCPC_CI_DB_ID'],*sys.argv[2:4]]
        assert len(dependencies)==3 and len(set(dependencies))==3
        attached=[]
        originals={}
        try:
            for cid,alias in zip(dependencies,('database','restore-cache','restore-queue')):
                assert re.fullmatch('[0-9a-f]{64}',cid)
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert obj['Id']==cid and obj['State']['Running']
                originals[cid]=set(obj['NetworkSettings']['Networks'])
                assert bridge_name not in originals[cid]
                subprocess.run(docker+['network','connect','--alias',alias,bridge_id,cid],capture_output=True,check=True,timeout=20)
                attached.append(cid)
            net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
            assert set(net['Containers'])=={backend,proxy,*dependencies}
            # Read-only protocol probes: no database credentials, no Redis writes.
            probe_code="import socket,redis; s=socket.create_connection(('database',3306),5); assert len(s.recv(4))==4; s.close(); assert redis.Redis(host='restore-cache',socket_timeout=5).ping(); assert redis.Redis(host='restore-queue',socket_timeout=5).ping()"
            subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',probe_code],capture_output=True,check=True,timeout=20)
            print('CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS',flush=True)
            # Use the real restored site, with only endpoint fields changed.
            # Stop the application before restoring the original config bytes.
            common_path=root/'common_site_config.json'
            site_path=root/site/'site_config.json'
            originals_config={p:p.read_bytes() for p in (common_path,site_path)}
            app_id=None
            try:
                common=json.loads(originals_config[common_path])
                settings=json.loads(originals_config[site_path])
                assert settings['db_name']==sys.argv[1] and settings['db_host']=='127.0.0.1'
                assert settings['pause_scheduler']==1 and settings['disable_scheduler']==1
                common.update(redis_cache='redis://restore-cache:6379',redis_queue='redis://restore-queue:6379',redis_socketio='redis://restore-queue:6379')
                settings['db_host']='database'
                for path,value in ((common_path,common),(site_path,settings)):
                    path.write_text(json.dumps(value))
                app_id=subprocess.check_output(docker+['create','--network',bridge_name,'--network-alias','erpnext','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root,'--entrypoint',bench_root+'/env/bin/python',image,'-m','gunicorn','--chdir',bench_root+'/sites','--bind','0.0.0.0:8000','--workers','1','--timeout','30','frappe.app:application'],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',app_id)
                subprocess.run(docker+['start',app_id],capture_output=True,check=True,timeout=30)
                # Probe from the existing fixture, passing the synthetic password
                # only via stdin, never Docker argv or logs.
                auth_probe="import requests,sys,time; s=requests.Session(); s.trust_env=False; s.headers.update({'Host':'ci-restored.localhost'}); u='http://erpnext:8000'; p=sys.stdin.read(); r=s.get(u+'/api/resource/User/Administrator',timeout=5); assert r.status_code in (401,403); r=s.post(u+'/api/method/login',data={'usr':'Administrator','pwd':p},timeout=15); assert r.status_code==200 and r.json().get('message')=='Logged In'; r=s.get(u+'/api/resource/User/Administrator',timeout=15); assert r.status_code==200 and r.json()['data']['name']=='Administrator'; assert s.post(u+'/api/method/logout',timeout=15).status_code==200; assert s.get(u+'/api/resource/User/Administrator',timeout=5).status_code in (401,403)"
                ready_probe="import requests; r=requests.get('http://erpnext:8000/api/resource/User/Administrator',headers={'Host':'ci-restored.localhost'},timeout=2); assert r.status_code in (401,403)"
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored backend readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS',flush=True)
                # Route the same authenticated requests through a separate
                # nonroot nginx container on the internal network.
                ingress_config=Path(tmp)/'restored-nginx.conf'
                ingress_config.write_text('pid /tmp/nginx.pid; error_log stderr; events {} http { access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; server { listen 8080; location / { proxy_set_header Host $http_host; proxy_pass http://erpnext:8000; } } }')
                ingress_config.chmod(0o644)
                ingress=bridge_create(['--network-alias','restored-frontend','--user','101:101','--tmpfs','/tmp:rw,noexec,nosuid,nodev,mode=1777','--mount','type=bind,src='+str(ingress_config)+',dst=/etc/nginx/nginx.conf,readonly','--entrypoint','/usr/sbin/nginx',proxy_image,'-g','daemon off;'])
                subprocess.run(docker+['start',ingress],capture_output=True,check=True,timeout=30)
                net,=json.loads(subprocess.check_output(docker+['network','inspect',bridge_id],timeout=10))
                assert net['Internal'] and set(net['Containers'])=={backend,proxy,app_id,ingress,*dependencies}
                for cid in (app_id,ingress):
                    obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                    assert set(obj['NetworkSettings']['Networks'])=={bridge_name} and not obj['HostConfig']['PortBindings']
                for _ in range(40):
                    check=subprocess.run(docker+['exec',backend,bench_root+'/env/bin/python','-B','-c',ready_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],capture_output=True,timeout=5)
                    if check.returncode==0:
                        break
                    time.sleep(.25)
                else:
                    raise RuntimeError('Private restored ingress readiness failed')
                subprocess.run(docker+['exec','-i',backend,bench_root+'/env/bin/python','-B','-c',auth_probe.replace('http://erpnext:8000','http://restored-frontend:8080')],input=fresh,text=True,capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',ingress],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',ingress],text=True,timeout=10).strip()=='0'
                subprocess.run(docker+['rm',ingress],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(ingress)
                print('CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS',flush=True)
                # Exercise the restored site's actual RQ connection with a
                # unique isolated queue and a harmless deterministic job.
                # Burst mode exits after processing; no scheduler is started.
                queue_name='ccpc-restore-probe-'+secrets.token_hex(8)
                rq_probe="import redis,sys; from rq import Queue,SimpleWorker; from rq.job import Job; from rq.registry import FinishedJobRegistry; from operator import add; conn=redis.Redis(host='restore-queue',socket_timeout=5); q=Queue(sys.argv[1],connection=conn); assert q.count==0; job=q.enqueue(add,19,23,result_ttl=60); assert q.count==1; w=SimpleWorker([q],connection=conn); assert w.work(burst=True,with_scheduler=False); job.refresh(); assert job.is_finished and job.return_value()==42 and q.count==0; FinishedJobRegistry(queue=q).remove(job,delete_job=True); assert q.count==0"
                subprocess.run(docker+['exec',app_id,bench_root+'/env/bin/python','-B','-c',rq_probe,queue_name],capture_output=True,check=True,timeout=60)
                print('CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS',flush=True)
                # Native Frappe enqueue and a separate containerized RQ
                # worker, using the restored site's own database credentials.
                def native_checked(args,stage):
                    result=subprocess.run(args,capture_output=True,text=True,timeout=30)
                    for marker in ('CCPC_AUTO_DB','CCPC_AUTO_INACTIVE','CCPC_AUTO_FIXTURE','CCPC_AUTO_EMPTY','CCPC_AUTO_SINGLE','CCPC_SCHED_INACTIVE_FAIL','CCPC_SCHED_QUEUE_CHANGED','CCPC_ENABLED_INITIAL','CCPC_ENABLED_METHOD','CCPC_ENABLED_STOPPED','CCPC_ENABLED_FLAGS','CCPC_ENABLED_GUARD','CCPC_ENABLED_ELIGIBLE','CCPC_ENABLED_EMPTY','CCPC_ENABLED_SELECT','CCPC_ENABLED_DUPLICATE','CCPC_ENABLED_QUEUE','CCPC_ENABLED_RESTORE'):
                        if any(line.strip() == 'AssertionError: '+marker for line in result.stderr.splitlines()):
                            print('CCPC_HTTP_NATIVE_DIAG_'+marker,flush=True)
                    for line in result.stdout.splitlines():
                        if re.fullmatch(r'CCPC_SCHED_(?:PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                            print('CCPC_HTTP_NATIVE_DIAG_'+line,flush=True)
                    if result.returncode:
                        for kind in ('ValidationError','PermissionError','AuthenticationError','AssertionError','KeyError','TypeError','ValueError','ImportError','ModuleNotFoundError','AttributeError','NoSuchJobError','ConnectionError','OperationalError'):
                            if kind in result.stderr or kind in result.stdout:
                                print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                        print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_FAIL',flush=True)
                        raise RuntimeError('Native job stage failed')
                    print('CCPC_HTTP_NATIVE_STAGE_'+stage+'_PASS',flush=True)
                    return result.stdout
                native_queue='short'
                native_job='ccpc-native-job-'+secrets.token_hex(8)
                submit_code="import frappe,sys; from frappe.utils.background_jobs import enqueue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert __import__('frappe.utils.background_jobs',fromlist=['get_queue']).get_queue(sys.argv[2]).count==0; frappe.set_user('Administrator'); enqueue('frappe.db.get_value',doctype='User',filters='Administrator',fieldname='name',queue=sys.argv[2],job_id=sys.argv[3],timeout=30); frappe.db.commit(); frappe.destroy()"
                # Use a public module-level Frappe function rather than a
                # dynamically bound database method as the queued callable.
                submit_code=submit_code.replace('frappe.db.get_value','frappe.client.get_value')
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',submit_code,site,native_queue,native_job],'SUBMIT')
                worker_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); assert q.count==1; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                if subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()!='0':
                    print('CCPC_HTTP_NATIVE_STAGE_WORKER_FAIL',flush=True)
                    raise RuntimeError('Native worker failed')
                print('CCPC_HTTP_NATIVE_STAGE_WORKER_PASS',flush=True)
                verify_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1]; assert j.is_finished and j.return_value()=={'name':'Administrator'} and q.count==0; FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',verify_code,site,native_queue,native_job],'VERIFY')
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS',flush=True)
                # A synthetic ToDo is the only business-document write.
                # Duplicate enqueue is checked before any worker can consume it.
                write_job='ccpc-native-write-'+secrets.token_hex(8)
                description='CCPC disposable probe '+write_job
                write_submit="import frappe,sys; from frappe.utils.background_jobs import enqueue,get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); assert q.count==0; assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); doc={'doctype':'ToDo','description':sys.argv[4],'status':'Open'}; enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); enqueue('frappe.client.insert',doc=doc,queue=sys.argv[2],job_id=sys.argv[3],deduplicate=True,timeout=30); assert q.count==1; frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_submit,site,native_queue,write_job,description],'SUBMIT')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',worker_code,site,native_queue],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                write_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); q=get_queue(sys.argv[2]); registry=FinishedJobRegistry(queue=q); ids=[i for i in registry.get_job_ids() if i.endswith(sys.argv[3])]; assert len(ids)==1; j=Job.fetch(ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.is_finished and q.count==0; rows=frappe.get_all('ToDo',filters={'description':sys.argv[4]},pluck='name'); assert len(rows)==1 and j.return_value()['name']==rows[0]; print('CCPC_TODO_ID_'+rows[0],flush=True); frappe.delete_doc('ToDo',rows[0]); frappe.db.commit(); assert not frappe.db.exists('ToDo',{'description':sys.argv[4]}); registry.remove(j,delete_job=True); frappe.destroy()"
                write_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',write_verify,site,native_queue,write_job,description],'VERIFY')
                todo_ids=[line[len('CCPC_TODO_ID_'):] for line in write_output.splitlines() if line.startswith('CCPC_TODO_ID_')]
                assert len(todo_ids)==1 and re.fullmatch(r'[A-Za-z0-9_-]{1,140}',todo_ids[0])
                deleted_todo=todo_ids[0]
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                print('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS',flush=True)
                # Read-only native scheduler eligibility check on restored site.
                # Do not enable the scheduler or enqueue periodic business jobs.
                scheduler_probe="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.db.sql('SELECT DATABASE()')[0][0]==frappe.conf.db_name; assert is_scheduler_inactive(); assert frappe.db.count('Scheduled Job Type')>0; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_probe,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS',flush=True)
                # Invoke the real scheduler's guarded enqueue path while
                # disabled. Compare all standard queue counts before/after.
                scheduler_negative="import frappe,sys; from frappe.utils.scheduler import enqueue_events_for_site,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); before={n:tuple(get_queue(n).job_ids) for n in ('short','default','long')}; print('CCPC_SCHED_PREEXISTING_'+str(sum(map(len,before.values()))),flush=True); frappe.destroy(); enqueue_events_for_site(sys.argv[1]); frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(), 'CCPC_SCHED_INACTIVE_FAIL'; after={n:tuple(get_queue(n).job_ids) for n in before}; assert after==before, 'CCPC_SCHED_QUEUE_CHANGED'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduler_negative,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS',flush=True)
                # Inspect pending job metadata without executing or deleting it.
                # Emit only fixed categories, never job payloads or identifiers.
                inventory_code="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert all(j.kwargs.get('site')==sys.argv[1] for j in jobs); methods=[j.kwargs.get('method') for j in jobs]; allowed={'frappe.utils.global_search.update_global_search':'SEARCH_UPDATE','frappe.utils.global_search.delete_global_search':'SEARCH_DELETE','frappe.utils.global_search.sync_global_search':'SEARCH_SYNC','frappe.model.delete_doc.delete_dynamic_links':'DYNAMIC_LINK_CLEANUP','frappe.utils.global_search.remove_global_search':'SEARCH_REMOVE'}; [print('CCPC_SCHED_JOB_'+allowed.get(m,'UNKNOWN') if isinstance(m,str) else 'CCPC_SCHED_JOB_UNKNOWN',flush=True) for m in methods]; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',inventory_code,site],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PENDING_SITE_PASS',flush=True)
                # Verify the cleanup target against the exact synthetic record
                # removed by the preceding write test, without running the job.
                target_probe="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); jobs=[Job.fetch(i,connection=get_queue(n).connection) for n in ('short','default','long') for i in get_queue(n).job_ids]; assert len(jobs)==1; j=jobs[0]; assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo'; assert payload.get('name')==sys.argv[2]; assert not frappe.db.exists('ToDo',sys.argv[2]); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',target_probe,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS',flush=True)
                # Drain only the previously verified synthetic cleanup job.
                cleanup_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; from rq.registry import FinishedJobRegistry,FailedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); queues=[get_queue(n) for n in ('short','default','long')]; pending=[(q,i) for q in queues for i in q.job_ids]; assert len(pending)==1; q,i=pending[0]; j=Job.fetch(i,connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.model.delete_doc.delete_dynamic_links'; payload=j.kwargs.get('kwargs',{}); assert payload.get('doctype')=='ToDo' and payload.get('name')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1); j.refresh(); assert j.is_finished and i in FinishedJobRegistry(queue=q).get_job_ids() and i not in FailedJobRegistry(queue=q).get_job_ids(); assert not any(x.count for x in queues); FinishedJobRegistry(queue=q).remove(j,delete_job=True)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',cleanup_worker,site,deleted_todo],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                drain_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('ToDo',sys.argv[2]); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS',flush=True)
                # Explicitly enqueue one synthetic scheduled document; never
                # activate the global scheduler or run unrelated periodic tasks.
                scheduled_submit="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',{'method':'frappe.utils.now_datetime'}); assert not any(get_queue(n).count for n in ('short','default','long')); d=frappe.get_doc({'doctype':'Scheduled Job Type','method':'frappe.utils.now_datetime','frequency':'Hourly','stopped':1}); d.insert(); frappe.db.commit(); assert d.enqueue(force=True); assert not d.enqueue(force=True); assert get_queue('default').count==1; print('CCPC_SCHEDULED_ID_'+d.name,flush=True); frappe.destroy()"
                scheduled_output=native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_submit,site],'SUBMIT')
                scheduled_ids=[line[len('CCPC_SCHEDULED_ID_'):] for line in scheduled_output.splitlines() if line.startswith('CCPC_SCHEDULED_ID_')]
                assert len(scheduled_ids)==1 and re.fullmatch(r'[A-Za-z0-9_. -]{1,140}',scheduled_ids[0])
                scheduled_id=scheduled_ids[0]
                scheduled_worker="import frappe,sys; from frappe.utils.background_jobs import get_queue; from rq import Worker; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); q=get_queue('default'); assert q.count==1; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; assert Worker([q],connection=q.connection).work(burst=True,with_scheduler=False,max_jobs=1)"
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                scheduled_verify="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; from rq.job import Job; from rq.registry import FinishedJobRegistry; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.last_execution; assert frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},pluck='status')==['Complete']; q=get_queue('default'); reg=FinishedJobRegistry(queue=q); jobs=[Job.fetch(i,connection=q.connection) for i in reg.get_job_ids()]; matches=[j for j in jobs if j.kwargs.get('kwargs',{}).get('scheduled_job_type')==d.name]; assert len(matches)==1 and matches[0].is_finished; assert not any(get_queue(n).count for n in ('short','default','long')); reg.remove(matches[0],delete_job=True); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS',flush=True)
                # Exercise the native periodic selection path with an exact
                # temporary stopped-state snapshot; keep global scheduling off.
                periodic_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and before[d.name]==1; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name]; assert not any(get_queue(n).count for n in ('short','default','long')); assert enqueue_events()==[d.method]; assert enqueue_events()==[]; assert get_queue('default').count==1; frappe.db.rollback(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before; assert is_scheduler_inactive(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_probe,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS',flush=True)
                # Execute the periodically selected job in a separate worker.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                periodic_verify=scheduled_verify.replace("==['Complete']","==['Complete','Complete']")
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',periodic_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS',flush=True)
                # Exercise the enabled-site guard in a single transaction.
                # No global scheduler process runs during this probe.
                enabled_probe="import frappe,sys; from frappe.utils.scheduler import enqueue_events,is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(), 'CCPC_ENABLED_INITIAL'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime', 'CCPC_ENABLED_METHOD'; assert before[d.name]==1, 'CCPC_ENABLED_STOPPED'; original={k:frappe.conf.get(k) for k in ('pause_scheduler','disable_scheduler','maintenance_mode')}; frappe.conf.update({k:0 for k in original}); frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert not is_scheduler_inactive(), 'CCPC_ENABLED_GUARD'; frappe.db.set_value('Scheduled Job Type',{'name':['!=',d.name]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',d.name,{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[d.name], 'CCPC_ENABLED_ELIGIBLE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_ENABLED_EMPTY'; assert enqueue_events()==[d.method], 'CCPC_ENABLED_SELECT'; assert enqueue_events()==[], 'CCPC_ENABLED_DUPLICATE'; assert get_queue('default').count==1, 'CCPC_ENABLED_QUEUE'; frappe.db.rollback(); frappe.conf.update(original); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(), 'CCPC_ENABLED_RESTORE'; assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before, 'CCPC_ENABLED_FLAGS'; frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',enabled_probe,site,scheduled_id],'VERIFY')
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS',flush=True)
                # Share a dedicated lock directory between two independent
                # scheduler containers; no live scheduler configuration is used.
                lock_dir=root/'ccpc-scheduler-lock-probe'
                lock_dir.mkdir(mode=0o777)
                lock_dir.chmod(0o777)
                holder_code="import os,time; from filelock import FileLock; from pathlib import Path; p=Path('/ccpc-lock'); lock=FileLock(str(p/'scheduler_process')); lock.acquire(blocking=False); (p/'ready').touch(); time.sleep(90)"
                contender_code="import frappe.utils.scheduler as s; from pathlib import Path; from filelock import FileLock,Timeout; p=Path('/ccpc-lock/scheduler_process'); s._get_scheduler_lock_file=lambda:str(p); assert s.is_schduler_process_running(); s.start_scheduler(); assert s.is_schduler_process_running()"
                lock_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                holder_id=subprocess.check_output(docker+['create']+lock_args+[holder_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',holder_id)
                bridge_containers.append(holder_id)
                subprocess.run(docker+['start',holder_id],capture_output=True,check=True,timeout=30)
                for attempt in range(50):
                    if (lock_dir/'ready').exists(): break
                    time.sleep(0.2)
                assert (lock_dir/'ready').exists()
                contender_id=subprocess.check_output(docker+['create']+lock_args+[contender_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',contender_id)
                bridge_containers.append(contender_id)
                subprocess.run(docker+['start',contender_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',contender_id],text=True,timeout=20).strip()=='0'
                subprocess.run(docker+['rm',contender_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(contender_id)
                subprocess.run(docker+['stop','--time','2',holder_id],capture_output=True,check=True,timeout=15)
                subprocess.run(docker+['rm',holder_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(holder_id)
                release_code="from filelock import FileLock; lock=FileLock('/ccpc-lock/scheduler_process'); lock.acquire(blocking=False); lock.release()"
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS',flush=True)
                # Run the actual native scheduler loop with a bounded tick
                # and a disabled restored site; no other sites are mounted.
                loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; s.enqueue_events_for_all_sites=lambda:(original(),(p/'tick').touch()); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                loop_args=['--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(lock_dir)+',dst=/ccpc-lock','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c']
                loop_id=subprocess.check_output(docker+['create']+loop_args+[loop_code],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',loop_id)
                bridge_containers.append(loop_id)
                subprocess.run(docker+['start',loop_id],capture_output=True,check=True,timeout=30)
                for attempt in range(100):
                    if (lock_dir/'tick').exists(): break
                    time.sleep(0.2)
                if not (lock_dir/'tick').exists():
                    state=json.loads(subprocess.check_output(docker+['inspect',loop_id],text=True,timeout=15))[0]['State']
                    print('CCPC_HTTP_NATIVE_DIAG_LOOP_'+('RUNNING' if state['Running'] else 'EXITED'),flush=True)
                    log=subprocess.run(docker+['logs',loop_id],capture_output=True,text=True,timeout=15)
                    for kind in ('SyntaxError','NameError','PermissionError','FileNotFoundError','ModuleNotFoundError','RuntimeError','AttributeError','OperationalError'):
                        if kind in log.stderr: print('CCPC_HTTP_NATIVE_DIAG_'+kind,flush=True)
                    raise AssertionError('scheduler tick not observed')
                print('CCPC_HTTP_BRIDGE_LOOP_TICK_PASS',flush=True)
                subprocess.run(docker+['run','--rm']+lock_args+[contender_code],capture_output=True,check=True,timeout=20)
                subprocess.run(docker+['stop','--time','10',loop_id],capture_output=True,check=True,timeout=20)
                assert subprocess.check_output(docker+['wait',loop_id],text=True,timeout=15).strip()=='0'
                subprocess.run(docker+['rm',loop_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(loop_id)
                subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',drain_verify,site,deleted_todo],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS',flush=True)
                # Native automatic enabled-site scheduling. The only discoverable
                # site is the disposable restored site; the only eligible job is
                # our exact harmless fixture. Persist temporary DB settings so
                # the separate native scheduler process can actually observe them.
                assert sorted(x.name for x in root.iterdir() if x.is_dir() and not x.is_symlink() and (x/'site_config.json').exists())==[site]
                auto_exec=docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c']
                auto_snapshot="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert frappe.conf.db_name==sys.argv[3] and frappe.db.sql('SELECT DATABASE()')[0][0]==sys.argv[3], 'CCPC_AUTO_DB'; assert is_scheduler_inactive(), 'CCPC_AUTO_INACTIVE'; d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped==1 and d.last_execution, 'CCPC_AUTO_FIXTURE'; assert not any(get_queue(n).count for n in ('short','default','long')), 'CCPC_AUTO_EMPTY'; rows=frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\"); assert len(rows)<=1 and all(v is None or isinstance(v,str) for (v,) in rows), 'CCPC_AUTO_SINGLE'; before={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; print('CCPC_AUTO_SNAPSHOT_'+json.dumps({'enabled_rows':[v for (v,) in rows],'stopped':before,'last':str(d.last_execution)}),flush=True); frappe.destroy()"
                snap_output=native_checked(auto_exec+[auto_snapshot,site,scheduled_id,sys.argv[1]],'VERIFY')
                snap_lines=[x[len('CCPC_AUTO_SNAPSHOT_'):] for x in snap_output.splitlines() if x.startswith('CCPC_AUTO_SNAPSHOT_')]
                assert len(snap_lines)==1
                auto_saved=json.loads(snap_lines[0])
                assert auto_saved['stopped'][scheduled_id]==1 and len(auto_saved['enabled_rows'])<=1
                auto_config=site_path.read_bytes()
                auto_settings=json.loads(auto_config)
                assert auto_settings['db_name']==sys.argv[1] and auto_settings['pause_scheduler']==1 and auto_settings['disable_scheduler']==1
                auto_prepare="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import add_to_date,now_datetime; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.set_value('Scheduled Job Type',{'name':['!=',sys.argv[2]]},'stopped',1,update_modified=False); frappe.db.set_value('Scheduled Job Type',sys.argv[2],{'stopped':0,'last_execution':add_to_date(now_datetime(),hours=-2)},update_modified=False); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; frappe.db.set_single_value('System Settings','enable_scheduler',1); frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; frappe.destroy()"
                auto_restore="import frappe,sys,json; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); before=json.loads(sys.argv[3]); current={x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}; assert set(current)==set(before['stopped']); [frappe.db.set_value('Scheduled Job Type',k,'stopped',v,update_modified=False) for k,v in before['stopped'].items() if current[k]!=v]; frappe.db.set_value('Scheduled Job Type',sys.argv[2],'last_execution',before['last'],update_modified=False); frappe.db.delete('Singles',{'doctype':'System Settings','field':'enable_scheduler'}); [frappe.db.sql(\\\"INSERT INTO tabSingles (doctype,field,value) VALUES (%s,%s,%s)\\\",('System Settings','enable_scheduler',v)) for v in before['enabled_rows']]; frappe.db.commit(); frappe.clear_document_cache('System Settings','System Settings'); from frappe.core.doctype.system_settings.system_settings import clear_system_settings_cache; clear_system_settings_cache(); frappe.local.system_settings=None; assert is_scheduler_inactive(); assert {x.name:x.stopped for x in frappe.get_all('Scheduled Job Type',fields=['name','stopped'])}==before['stopped']; assert str(frappe.db.get_value('Scheduled Job Type',sys.argv[2],'last_execution'))==before['last']; assert [v for (v,) in frappe.db.sql(\\\"SELECT value FROM tabSingles WHERE doctype='System Settings' AND field='enable_scheduler'\\\")]==before['enabled_rows']; frappe.destroy()"
                auto_ready="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from frappe.utils import get_sites; assert get_sites('.')==[sys.argv[1]]; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); assert frappe.get_all('Scheduled Job Type',filters={'stopped':0},pluck='name')==[sys.argv[2]]; assert not any(get_queue(n).count for n in ('short','default','long')); frappe.destroy()"
                auto_queued="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; from frappe.utils.background_jobs import get_queue; from rq.job import Job; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert not is_scheduler_inactive(); q=get_queue('default'); assert q.count==1 and not get_queue('short').count and not get_queue('long').count; j=Job.fetch(q.job_ids[0],connection=q.connection); assert j.kwargs.get('site')==sys.argv[1] and j.kwargs.get('method')=='frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job' and j.kwargs.get('kwargs',{}).get('scheduled_job_type')==sys.argv[2]; frappe.destroy()"
                auto_loop_id=None
                try:
                    native_checked(auto_exec+[auto_prepare,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                    auto_settings.update(pause_scheduler=0,disable_scheduler=0,maintenance_mode=0)
                    site_path.write_text(json.dumps(auto_settings))
                    native_checked(auto_exec+[auto_ready,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_READY_PASS',flush=True)
                    # Observe completed native ticks, without replacing selection,
                    # site discovery, scheduler guard or enqueue implementation.
                    auto_loop_code="import signal,sys; from pathlib import Path; import frappe.utils.scheduler as s; p=Path('/ccpc-lock'); s._get_scheduler_lock_file=lambda:str(p/'scheduler_process'); s.get_scheduler_tick=lambda:1; original=s.enqueue_events_for_all_sites; marker=p/'auto_ticks'; s.enqueue_events_for_all_sites=lambda:(original(),marker.write_text(str(int(marker.read_text())+1 if marker.exists() else 1))); signal.signal(signal.SIGTERM,lambda *_:sys.exit(0)); s.start_scheduler()"
                    auto_loop_id=subprocess.check_output(docker+['create']+loop_args+[auto_loop_code],text=True,timeout=30).strip()
                    assert re.fullmatch('[0-9a-f]{64}',auto_loop_id)
                    bridge_containers.append(auto_loop_id)
                    subprocess.run(docker+['start',auto_loop_id],capture_output=True,check=True,timeout=30)
                    for _ in range(100):
                        ticks=(lock_dir/'auto_ticks').read_text().strip() if (lock_dir/'auto_ticks').exists() else ''
                        if ticks.isdigit() and int(ticks)>=2:
                            break
                        time.sleep(.2)
                    else:
                        raise AssertionError('automatic scheduler ticks not observed')
                    subprocess.run(docker+['stop','--time','10',auto_loop_id],capture_output=True,check=True,timeout=20)
                    assert subprocess.check_output(docker+['wait',auto_loop_id],text=True,timeout=15).strip()=='0'
                    subprocess.run(docker+['rm',auto_loop_id],capture_output=True,check=True,timeout=15)
                    bridge_containers.remove(auto_loop_id)
                    auto_loop_id=None
                    subprocess.run(docker+['run','--rm']+lock_args+[release_code],capture_output=True,check=True,timeout=20)
                    native_checked(auto_exec+[auto_queued,site,scheduled_id],'VERIFY')
                    print('CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS',flush=True)
                finally:
                    if auto_loop_id is not None:
                        subprocess.run(docker+['rm','-f',auto_loop_id],capture_output=True,check=True,timeout=15)
                        bridge_containers.remove(auto_loop_id)
                    site_path.write_bytes(auto_config)
                    assert site_path.read_bytes()==auto_config
                    native_checked(auto_exec+[auto_restore,site,scheduled_id,json.dumps(auto_saved)],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS',flush=True)
                # Drain exactly the automatically queued job after disabling
                # scheduling again, then require a fourth successful DB log.
                worker_id=subprocess.check_output(docker+['create','--network',bridge_name,'--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:1000','--env','HOME=/tmp','--mount','type=bind,src='+str(root)+',dst='+bench_root+'/sites','--mount','type=bind,src='+str(root.parent/'logs')+',dst='+bench_root+'/logs','--workdir',bench_root+'/sites','--entrypoint',bench_root+'/env/bin/python',image,'-B','-c',scheduled_worker,site,scheduled_id],text=True,timeout=30).strip()
                assert re.fullmatch('[0-9a-f]{64}',worker_id)
                bridge_containers.append(worker_id)
                subprocess.run(docker+['start',worker_id],capture_output=True,check=True,timeout=30)
                assert subprocess.check_output(docker+['wait',worker_id],text=True,timeout=60).strip()=='0'
                subprocess.run(docker+['rm',worker_id],capture_output=True,check=True,timeout=15)
                bridge_containers.remove(worker_id)
                native_checked(auto_exec+[scheduled_verify.replace("==['Complete']","==['Complete','Complete','Complete','Complete']"),site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS',flush=True)
                # Remove only the synthetic scheduler definition and its four
                # verified logs; preserve every other scheduled definition.
                cleanup_schedule="import frappe,sys; from frappe.utils.background_jobs import get_queue; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); frappe.set_user('Administrator'); assert is_scheduler_inactive(); d=frappe.get_doc('Scheduled Job Type',sys.argv[2]); assert d.method=='frappe.utils.now_datetime' and d.stopped; before=set(frappe.get_all('Scheduled Job Type',pluck='name')); logs=frappe.get_all('Scheduled Job Log',filters={'scheduled_job_type':d.name},fields=['name','status']); assert len(logs)==4 and all(x.status=='Complete' for x in logs); frappe.db.delete('Scheduled Job Log',{'scheduled_job_type':d.name}); frappe.db.delete('Scheduled Job Type',{'name':d.name,'method':d.method}); assert set(frappe.get_all('Scheduled Job Type',pluck='name'))==before-{d.name}; assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':d.name}); assert not any(get_queue(n).count for n in ('short','default','long')); frappe.db.commit(); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule,site,scheduled_id],'VERIFY')
                cleanup_schedule_verify="import frappe,sys; from frappe.utils.scheduler import is_scheduler_inactive; frappe.init(sys.argv[1],sites_path='.'); frappe.connect(); assert is_scheduler_inactive(); assert not frappe.db.exists('Scheduled Job Type',sys.argv[2]); assert not frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':sys.argv[2]}); frappe.destroy()"
                native_checked(docker+['exec','--workdir',bench_root+'/sites',app_id,bench_root+'/env/bin/python','-B','-c',cleanup_schedule_verify,site,scheduled_id],'VERIFY')
                print('CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS',flush=True)
                subprocess.run(docker+['stop','-t','15',app_id],capture_output=True,check=True,timeout=25)
                assert subprocess.check_output(docker+['inspect','--format','{{.State.ExitCode}}',app_id],text=True,timeout=10).strip()=='0'
            finally:
                if app_id is not None:
                    subprocess.run(docker+['rm','-f',app_id],capture_output=True,check=True,timeout=15)
                for path,value in originals_config.items():
                    path.write_bytes(value)
                    assert path.read_bytes()==value
            print('CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS',flush=True)
        finally:
            for cid in reversed(attached):
                subprocess.run(docker+['network','disconnect',bridge_id,cid],capture_output=True,check=True,timeout=20)
            for cid in attached:
                obj,=json.loads(subprocess.check_output(docker+['inspect',cid],timeout=10))
                assert set(obj['NetworkSettings']['Networks'])==originals[cid] and obj['State']['Running']
        print('CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS',flush=True)
finally:
    for cid in reversed(bridge_containers):
        subprocess.run(docker+['rm','-f',cid],capture_output=True,check=True,timeout=15)
    subprocess.run(docker+['network','rm',bridge_id],capture_output=True,check=True,timeout=15)
print('CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS',flush=True)
print('CCPC_RESTORED_HTTP_AUTH_PASS',flush=True)
"""
                        compile(http_code,'<restored-http-auth>','exec')
                        http_result=subprocess.run([str(bench/'env/bin/python'),'-B','-c',http_code,restore,*redis_ids[2:4]],cwd=restore_sites,env=child_env,text=True,capture_output=True,timeout=540)
                        for line in http_result.stdout.splitlines():
                            if re.fullmatch(r'CCPC_HTTP_(?:STAGE_(?:INIT|CLIENT)|(?:LOGIN|IDENTITY|RESOURCE)_STATUS_[1-5][0-9]{2})',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_START_(?:EXIT_[0-9]{1,3}|DIAG_(?:CHDIR|PERMISSION|EXEC|MOUNT|OCI|FILE_MISSING))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_CREATE_(?:EXIT_[0-9]{1,3}|DIAG_(?:MOUNT_CONFIG|MOUNT_MISSING|PERMISSION|FILE_MISSING|USER|EXECUTABLE|ADDRESS|IMAGE|IMAGE_FORMAT|OCI|NOT_DIRECTORY))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_BACKEND_(?:STAGE_(?:INIT|CREATE|CREATED|STARTED|READY)|(?:READY|LOGIN)_STATUS_[0-9]{1,3}|STATE (?:created|running|exited|dead|restarting) [0-9]{1,3}|DIAG (?:PermissionError|ModuleNotFoundError|FileNotFoundError|OperationalError|TypeError|KeyError|Worker failed to boot|Address already in use))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_DIAG_CCPC_SCHED_(?:INACTIVE_FAIL|QUEUE_CHANGED|PREEXISTING_[0-9]{1,6}|JOB_(?:SEARCH_UPDATE|SEARCH_DELETE|SEARCH_SYNC|DYNAMIC_LINK_CLEANUP|SEARCH_REMOVE|UNKNOWN))',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_NATIVE_(?:STAGE_(?:SUBMIT|WORKER|VERIFY)_(?:PASS|FAIL)|DIAG_(?:CCPC_AUTO_DB|CCPC_AUTO_INACTIVE|CCPC_AUTO_FIXTURE|CCPC_AUTO_EMPTY|CCPC_AUTO_SINGLE|CCPC_ENABLED_INITIAL|CCPC_ENABLED_METHOD|CCPC_ENABLED_STOPPED|CCPC_ENABLED_FLAGS|CCPC_ENABLED_GUARD|CCPC_ENABLED_ELIGIBLE|CCPC_ENABLED_EMPTY|CCPC_ENABLED_SELECT|CCPC_ENABLED_DUPLICATE|CCPC_ENABLED_QUEUE|CCPC_ENABLED_RESTORE|LOOP_RUNNING|LOOP_EXITED|SyntaxError|NameError|FileNotFoundError|RuntimeError|ValidationError|PermissionError|AuthenticationError|AssertionError|KeyError|TypeError|ValueError|ImportError|ModuleNotFoundError|AttributeError|NoSuchJobError|ConnectionError|OperationalError))',line):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_BRIDGE_NATIVE_WRITE_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_GUARD_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_NO_ENQUEUE_PASS','CCPC_HTTP_BRIDGE_PENDING_SITE_PASS','CCPC_HTTP_BRIDGE_CLEANUP_TARGET_PASS','CCPC_HTTP_BRIDGE_CLEANUP_DRAIN_PASS','CCPC_HTTP_BRIDGE_SCHEDULED_JOB_PASS','CCPC_HTTP_BRIDGE_PERIODIC_SELECTION_PASS','CCPC_HTTP_BRIDGE_PERIODIC_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOCK_PASS','CCPC_HTTP_BRIDGE_SCHEDULER_LOOP_STOP_PASS','CCPC_HTTP_BRIDGE_LOOP_TICK_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS'):
                                print(line,flush=True)
                            elif line in ('CCPC_HTTP_ANONYMOUS_DENIED','CCPC_HTTP_WRONG_PASSWORD_DENIED','CCPC_HTTP_LOGOUT_REPLAY_DENIED','CCPC_HTTP_LOOPBACK_PASS','CCPC_HTTP_GUNICORN_PASS','CCPC_HTTP_GUNICORN_STOP_PASS','CCPC_HTTP_GUNICORN_RECYCLE_PASS','CCPC_HTTP_GUNICORN_PID_CHANGE_PASS','CCPC_HTTP_NGINX_PASS','CCPC_HTTP_CONTAINER_BACKEND_PASS','CCPC_HTTP_CONTAINER_BACKEND_STOP_PASS','CCPC_HTTP_CONTAINER_PROXY_PASS','CCPC_HTTP_CONTAINER_PROXY_STOP_PASS','CCPC_HTTP_PRIVATE_BRIDGE_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_BRIDGE_RESTORED_AUTH_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_PASS','CCPC_HTTP_BRIDGE_RESTORED_INGRESS_STOP_PASS','CCPC_HTTP_BRIDGE_RESTORED_RQ_PASS','CCPC_HTTP_BRIDGE_NATIVE_JOB_PASS'):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_FRAME frappe/[A-Za-z0-9_/]+[.]py [0-9]{1,6} (?:[A-Za-z_][A-Za-z0-9_]*|<module>)',line):
                                print(line,flush=True)
                            elif re.fullmatch(r'CCPC_HTTP_SERVER_(?:NON_JSON|EXCEPTION_(?:AssertionError|ModuleNotFoundError|ImportError|FileNotFoundError|OperationalError|ProgrammingError|ValidationError|AttributeError|TypeError|KeyError|RuntimeError|PermissionError|DoesNotExistError|AuthenticationError|SessionStopped|MandatoryError|LinkValidationError|InternalError|DatabaseError|DataError|IntegrityError|NotImplementedError|ValueError|SiteNotSpecifiedError|RedisConnectionError|ConnectionError|UNCLASSIFIED))',line):
                                print(line,flush=True)
                        # Report only a bounded exception class, never traceback text or response data.
                        for line in http_result.stderr.splitlines():
                            match=re.fullmatch(r'(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Expired))(?::.*)?',line)
                            if match and match.group(1) in {'AssertionError','ModuleNotFoundError','ImportError','FileNotFoundError','OperationalError','ValidationError','AttributeError','TypeError','KeyError','RuntimeError','PermissionError','DoesNotExistError','CalledProcessError','TimeoutExpired'}:
                                print('CCPC_HTTP_EXCEPTION_'+match.group(1),flush=True)
                        need(http_result.returncode==0 and 'CCPC_RESTORED_HTTP_AUTH_PASS' in http_result.stdout.splitlines(),'Restored HTTP authentication failed; private response withheld')
                        print('PASS: restored site WSGI login, authenticated identity and User resource read',flush=True)
                        required_http_markers = {'CCPC_HTTP_BRIDGE_ENABLED_SELECTION_PASS','CCPC_HTTP_BRIDGE_AUTO_READY_PASS','CCPC_HTTP_BRIDGE_AUTO_QUEUE_PASS','CCPC_HTTP_BRIDGE_AUTO_RESTORE_PASS','CCPC_HTTP_BRIDGE_AUTO_EXECUTION_PASS','CCPC_HTTP_BRIDGE_SCHEDULE_FIXTURE_CLEANUP_PASS','CCPC_HTTP_BRIDGE_RESTORED_CONFIG_PASS','CCPC_HTTP_BRIDGE_DEPENDENCIES_DETACHED_PASS','CCPC_HTTP_PRIVATE_BRIDGE_CLEANUP_PASS','CCPC_RESTORED_HTTP_AUTH_PASS'}
                        need(required_http_markers.issubset(set(http_result.stdout.splitlines())), 'Required restored runtime acceptance marker missing')
                        print('PASS: complete restored runtime acceptance markers',flush=True)
                        # Existing target key inventory must not acquire restore keys.
                        for rid,prior in zip(redis_ids[:2],target_keys):
                            need(set(redis_fingerprint(rid)).issubset(set(prior)),'Unexpected target Redis keys during restore')
                        # Check command counters before opening another digest client.
                        for rid,prior in zip(redis_ids[:2],target_commands):
                            need(command_counts(rid)==prior,'Unexpected target Redis command activity during restore')
                        for rid,prior in zip(redis_ids[:2],target_values):
                            after=key_values(rid)
                            need(all(key in prior and prior[key]==value for key,value in after.items()),'Target Redis value changed during restore')
                        print('PASS: target Redis command counters unchanged and surviving value digests identical',flush=True)
                        need(bool(redis_fingerprint(redis_ids[2])),'Restored cache was not exercised')
                        print('PASS: dedicated restored Redis endpoints, empty initial state and no new target keys',flush=True)
                    finally:
                        root_private('DROP USER '+restore_identity+';')
                    rejected(restored_login(restore),(1045,),'Revoked restore credential still authenticates')
                    print('PASS: independent restore credentials, cross-database denial and revocation',flush=True)

                finally:
                    sql('DROP DATABASE '+restore)
                need(sql("SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='"+restore+"'")=='0','Restored database cleanup failed')
            print('PASS: private reference restore cleanup; no artifact publication',flush=True)



        finally:
            for rid in reversed(redis_ids):
                subprocess.run(docker+['rm','-f',rid],stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,timeout=15,check=True)
    finally:
        # Only this exact newly created hosted account, never the source.
        root_private('DROP USER '+identity+';')
    need(sql("SELECT COUNT(*) FROM mysql.user WHERE User='"+account+"'")=='0',
         'Fresh target-account cleanup failed')
    rejected(ordinary('SELECT 1;'),(1045,),'Removed account still authenticates')
    print('PASS: exact temporary target DB credential revoked and subsequent authentication denied',flush=True)
    print('HOLD: hosted synthetic reference restore and runtime checks only; no reusable database publication, existing-site migration or live deployment; no original site config, auth/session/user or user role assignment rows or Redis contents exported',flush=True)


if __name__ == '__main__':
    run()
