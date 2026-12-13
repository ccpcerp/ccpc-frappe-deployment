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
import subprocess
import time

SOURCE = 'ci_ccpc_background'
TARGET = 'ci_ccpc_baseline_review'
SITE = 'ci-ccpc-background.localhost'
REFERENCE = ('tabCountry', 'tabCurrency', 'tabUOM', 'tabUOM Conversion Factor')
EMPTY = ('__Auth', 'tabSessions', 'tabUser', 'tabEmail Queue', 'tabFile',
         'tabData Import', 'tabScheduled Job Log')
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
    missing = sorted(set(REFERENCE+EMPTY)-set(names))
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
    print('HOLD: schema/reference clone only; no full site restore or cache publication; no site config, auth/session rows or Redis contents exported',flush=True)


if __name__ == '__main__':
    run()
