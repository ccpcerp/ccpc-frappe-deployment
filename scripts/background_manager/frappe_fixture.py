"""Hosted synthetic native ERPNext background test, not a live-site adapter."""
import hashlib
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
from contextlib import contextmanager

import frappe
from frappe.core.doctype.data_import.data_import import form_start_import
from frappe.utils.background_jobs import get_queue, create_job_id
from frappe.utils.scheduler import is_scheduler_inactive, toggle_scheduler
from filelock import FileLock, Timeout
from redis import Redis
from scheduler_lock import claim, Busy

SITE = 'ci-ccpc-background.localhost'
UOMS = ('CI-CCPC-BACKGROUND-A', 'CI-CCPC-BACKGROUND-B')
METHOD = 'frappe.utils.now_datetime'


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def guard():
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and os.environ.get('GITHUB_REPOSITORY') == 'ccpcerp/ccpc-frappe-deployment'
            and os.environ.get('GITHUB_REF') == 'refs/heads/review/production-background-processing-2026-12-11'
            and not os.environ.get('CI'), 'Wrong execution scope')
    bench = Path(os.environ['BENCH_DIR']).resolve()
    require(Path.cwd() == bench / 'sites', 'Wrong bench')
    require(Path(SITE).is_dir() and not Path(SITE).is_symlink(), 'Wrong site')
    cfg = json.loads((Path(SITE) / 'site_config.json').read_text())
    common = json.loads(Path('common_site_config.json').read_text())
    require(cfg['db_name'] == 'ci_ccpc_background' and cfg['db_host'] == '127.0.0.1'
            and int(cfg.get('db_port', 3306)) == 3306 and cfg['db_type'] == 'mariadb'
            and common['redis_queue'] == 'redis://127.0.0.1:11001'
            and common['redis_socketio'] == 'redis://127.0.0.1:11001'
            and common['redis_cache'] == 'redis://127.0.0.1:13000',
            'Unexpected service endpoints')
    require([p.name for p in Path('.').iterdir() if (p / 'site_config.json').is_file()] == [SITE],
            'Unexpected other sites')
    for app, expected in (
        ('frappe', '988e54f3c4c291e2077a83809663f123731abe76'),
        ('erpnext', '4048fb70e14d1843956fcdabb7c3cca75a1cbcdd')):
        require(subprocess.check_output(['git','-C',str(bench/'apps'/app),'rev-parse','HEAD'],
                text=True).strip() == expected, 'App revision drift')
    frappe.init(site=SITE, sites_path='.')
    frappe.connect()
    require(frappe.db.sql('SELECT DATABASE()')[0][0] == 'ci_ccpc_background'
            and set(frappe.get_installed_apps()) == {'frappe','erpnext'}
            and not frappe.conf.developer_mode and not frappe.in_test,
            'Wrong database or synchronous test mode')
    frappe.set_user('Administrator')
    return bench


def until(check, message, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        frappe.db.rollback()  # fresh read snapshot of independent worker commits
        if check():
            return
        time.sleep(.15)
    raise RuntimeError(message)


@contextmanager
def process(bench, name, *args, shared=False):
    logfile = Path(os.environ['RUNNER_TEMP']) / ('ccpc-' + name + '.log')
    with logfile.open('x+') as out:
        argv = [str(bench/'env/bin/python'), '-B', '-m',
                'frappe.utils.bench_helper', 'frappe', *args]
        if shared:
            require(args == ('schedule',), 'Wrong shared fixture command')
            argv = [str(bench/'env/bin/python'), '-B',
                    str(Path(__file__).with_name('native_scheduler_fixture.py')),'cooperative']
        p = subprocess.Popen(argv,
                              stdout=out, stderr=subprocess.STDOUT,
                              start_new_session=True)
        try:
            yield p
        except BaseException:
            out.seek(0)
            print(out.read()[-10000:], flush=True)
            raise
        finally:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    # Disposable hosted process group cleanup only, not production.
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait(timeout=5)


def shared_identity():
    directory = os.environ['CCPC_NATIVE_LOCK_DIR']
    require(Path(directory) == Path(os.environ['RUNNER_TEMP']) / 'ccpc-native-singleton-view',
            'Unexpected native lock path')
    expected = tuple(map(int, os.environ['CCPC_NATIVE_LOCK_ID'].split()))
    require(len(expected) == 4, 'Wrong lock identity')
    return directory, expected


def check_shared_held(scheduler):
    directory, expected = shared_identity()
    require(scheduler.poll() is None, 'Scheduler exited')
    matching = []
    for p in Path('/proc/%s/fd' % scheduler.pid).iterdir():
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        if (st.st_dev, st.st_ino) == expected[2:]:
            matching.append(p)
    require(len(matching) == 1, 'Native scheduler did not retain exact lock descriptor')
    try:
        fd = claim(directory, expected)
    except Busy:
        return
    os.close(fd)
    raise RuntimeError('Native scheduler no longer owns shared lock')


def queue_ids():
    return {q: get_queue(q).get_job_ids() for q in ('short','default','long')}


def installation_inventory():
    """Raw, read-only list inventory of the separate CI installation queue.

    This does not deserialize job payloads, delete, replay or migrate jobs.
    It is not a production recovery policy or a complete Redis snapshot.
    """
    with Redis(host='127.0.0.1', port=11000, socket_connect_timeout=3,
               socket_timeout=3) as original:
        require(original.ping(), 'Installation queue unavailable')
        keys = sorted(original.scan_iter(match='rq:queue:*'))
        require(len(keys) <= 100, 'Unexpected fixture queue inventory')
        inventory = []
        for key in keys:
            require(original.type(key) == b'list', 'Unexpected fixture queue key type')
            count = original.llen(key)
            require(count <= 1000, 'Unexpected fixture backlog size')
            ids = original.lrange(key, 0, -1)
            require(len(ids) == count, 'Installation queue changed during inventory')
            inventory.append((key.decode(), count, hashlib.sha256(b'\x00'.join(ids)).hexdigest()))
        require(not original.smembers('rq:workers'), 'Unexpected installation worker')
        print('Installation queue inventory (names, counts, ID hashes):',
              json.dumps(inventory), flush=True)
        return inventory


def run():
    bench = guard()
    original = installation_inventory()
    test_conn = get_queue('default').connection
    require(test_conn.connection_pool.connection_kwargs['port'] == 11001
            and not test_conn.smembers('rq:workers')
            and not any(queue_ids().values()), 'New fixture queue not isolated and empty')
    require(not any(frappe.db.exists('UOM', name) for name in UOMS), 'Fixture already exists')
    require(not frappe.db.exists('Scheduled Job Type', {'method': METHOD}), 'Fixture job exists')
    # Stop every built-in job before enabling the scheduler. No scheduler runs yet.
    frappe.db.sql("UPDATE `tabScheduled Job Type` SET stopped=1")
    toggle_scheduler(False)
    frappe.db.commit()
    frappe.clear_cache(doctype='System Settings')
    require(is_scheduler_inactive(), 'Scheduler not held')
    event = frappe.get_doc(dict(doctype='Scheduled Job Type', method=METHOD,
        frequency='Yearly', last_execution='2000-01-01 00:00:00', stopped=0,
        create_log=1)).insert()
    event_name = event.name
    frappe.db.commit()
    require(frappe.get_all('Scheduled Job Type', filters={'stopped':0}, pluck='name') == [event_name],
            'Unexpected enabled schedule')
    # Use an actual private File through the standard controller.
    di = frappe.get_doc(dict(doctype='Data Import', reference_doctype='UOM',
        import_type='Insert New Records', mute_emails=1)).insert()
    attachment = frappe.get_doc(dict(doctype='File', file_name='ccpc-ci-uom.csv',
        content=('UOM Name\n' + '\n'.join(UOMS) + '\n').encode(),
        is_private=1, attached_to_doctype='Data Import', attached_to_name=di.name)).insert()
    di.import_file = attachment.file_url
    di.save()
    frappe.db.commit()
    require(di.payload_count == 2 and di.status == 'Pending', 'Unexpected import preview')
    require(not any(queue_ids().values()), 'Unexpected setup backlog; preserve and investigate')
    try:
        form_start_import(di.name)
    except frappe.ValidationError:
        require(is_scheduler_inactive(), 'Wrong inactive gate failure')
    else:
        raise RuntimeError('Inactive scheduler permitted import')
    require(not any(queue_ids().values()), 'Inactive gate queued a job')
    print('PASS: inactive scheduler blocks native import without queue mutation', flush=True)
    toggle_scheduler(True)
    frappe.db.commit()
    frappe.clear_cache(doctype='System Settings')
    require(not is_scheduler_inactive(), 'Scheduler flag not enabled')
    require(form_start_import(di.name) is True, 'Native enqueue failed')
    frappe.db.commit()
    job_id = create_job_id('data_import||' + di.name)
    require(queue_ids() == {'short':[], 'default':[job_id], 'long':[]},
            'Native import did not enqueue exactly one default job')
    require(form_start_import(di.name) is False, 'Duplicate queued import not rejected')
    require(queue_ids()['default'] == [job_id] and
            not any(frappe.db.exists('UOM', n) for n in UOMS),
            'Duplicate or synchronous import')
    print('PASS: native form endpoint queued once, duplicate blocked, no synchronous writes', flush=True)

    conn = get_queue('default').connection
    with process(bench, 'native-worker', 'worker', '--queue', 'short,default') as worker:
        until(lambda: worker.poll() is None and any(
            conn.hget(k,'pid') == str(worker.pid).encode() for k in conn.smembers('rq:workers')),
            'Native worker registration absent')
        # Partial Success can be visible before the worker commits its final status.
        # Wait for the exact synthetic RQ job to finish, not an intermediate document state.
        from rq.job import Job, JobStatus
        until(lambda: Job.fetch(job_id, connection=conn).get_status(refresh=True) in
              (JobStatus.FINISHED, JobStatus.FAILED, JobStatus.STOPPED, JobStatus.CANCELED),
              'Native import job did not finish')
        require(Job.fetch(job_id, connection=conn).get_status(refresh=True) == JobStatus.FINISHED,
                'Native import RQ job did not finish successfully')
        frappe.db.rollback()
        status = frappe.db.get_value('Data Import', di.name, 'status')
        if status != 'Success':
            # Hosted synthetic fixture only: report bounded structural diagnostics.
            # Do not print raw traceback messages, arguments, row values or locals.
            failures = frappe.get_all('Data Import Log',
                filters={'data_import': di.name, 'success': 0},
                fields=['exception'], limit_page_length=3)
            diagnostics = []
            for failure in failures:
                trace = failure.exception or ''
                frames = re.findall(
                    r'File "[^"\n]*/([A-Za-z0-9_.-]+\.py)", line ([0-9]+), in ([A-Za-z0-9_<>.]+)',
                    trace)
                types = re.findall(
                    r'^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Warning))(?::|$)',
                    trace, re.MULTILINE)
                diagnostics.append({'frames': frames[-8:],
                    'exception_type': types[-1] if types else 'unclassified'})
            print('Native import failure evidence:', json.dumps({
                'status': status,
                'log_count': frappe.db.count('Data Import Log', {'data_import': di.name}),
                'failed_rows': diagnostics}), flush=True)
        require(status == 'Success', 'Native Data Import failed')
        logs = frappe.get_all('Data Import Log',filters={'data_import':di.name},
                              fields=['success','docname'])
        require(len(logs)==2 and all(x.success for x in logs)
                and {x.docname for x in logs} == set(UOMS), 'Unexpected import logs')
        require(all(frappe.db.get_value('UOM',n,'uom_name')==n for n in UOMS),
                'Missing actual UOM rows')
        print('PASS: actual native worker committed two ERPNext UOM rows and two success logs',flush=True)

        lock = FileLock(str(bench/'config/scheduler_process'))
        with process(bench, 'native-scheduler', 'schedule', shared=True) as scheduler:
            def locked():
                try:
                    with lock.acquire(timeout=0):
                        return False
                except Timeout:
                    return scheduler.poll() is None
            until(locked, 'Native scheduler lock not held')
            check_shared_held(scheduler)
            with process(bench, 'shared-duplicate-scheduler', 'schedule', shared=True) as duplicate:
                require(duplicate.wait(timeout=12)==73, 'Shared lock did not reject competing scheduler')
            check_shared_held(scheduler)
            with process(bench, 'duplicate-scheduler', 'schedule') as duplicate:
                require(duplicate.wait(timeout=12)==0 and scheduler.poll() is None,
                        'Duplicate native scheduler did not exit')
            until(lambda: frappe.db.exists('Scheduled Job Log', {
                  'scheduled_job_type':event_name,'status':'Complete'}),
                  'Benign scheduled job did not complete')
            time.sleep(5)  # multiple actual scheduler ticks
            frappe.db.rollback()
            require(frappe.db.count('Scheduled Job Log', {'scheduled_job_type':event_name})==1,
                    'Scheduled job repeated')
            require(frappe.db.count('Scheduled Job Log', {'scheduled_job_type': ['!=',event_name]})==0,
                    'Unexpected other scheduled job ran')
            print('PASS: same-bench duplicate scheduler refused; one benign scheduled execution',flush=True)
            check_shared_held(scheduler)
            print('PASS: native scheduler retained shared descriptor across ticks; shared contender rejected',flush=True)
            scheduler.send_signal(signal.SIGTERM)
            require(scheduler.wait(timeout=15)==0, 'Cooperative native scheduler did not exit cleanly')
        require(scheduler.poll() is not None, 'Scheduler still running')
        with lock.acquire(timeout=0):
            pass
        fd = claim(*shared_identity())
        os.close(fd)
        print('PASS: populated-site cooperative scheduler clean exit0; both native and shared locks reacquired',flush=True)
        toggle_scheduler(False)
        frappe.db.commit()
        frappe.clear_cache(doctype='System Settings')
        require(is_scheduler_inactive(), 'Scheduler hold not restored')
        until(lambda: worker.poll() is None and any(
            conn.hget(k,'pid')==str(worker.pid).encode() and conn.hget(k,'state')==b'idle'
            for k in conn.smembers('rq:workers')), 'Worker not idle')
        worker.send_signal(signal.SIGTERM)
        require(worker.wait(timeout=15)==0, 'Worker did not exit cleanly')
        require(not conn.smembers('rq:workers') and not any(queue_ids().values()),
                'Unresolved worker or queue state')
        frappe.db.rollback()
        require(frappe.db.count('Scheduled Job Log',{'scheduled_job_type':event_name})==1
                and frappe.db.count('Scheduled Job Log',{'scheduled_job_type':['!=',event_name]})==0,
                'Unexpected scheduled execution during cooperative shutdown')
        require(all(frappe.db.get_value('UOM',n,'uom_name')==n for n in UOMS),
                'Imported UOM records lost during drain')
        print('PASS: cooperative populated-site shutdown preserves imported records and single scheduled execution; worker drained',flush=True)
    require(installation_inventory() == original, 'Original installation queue changed')
    print('PASS: original installation queue list inventory preserved', flush=True)
    print('PASS: native worker/scheduler test complete; fixture held', flush=True)


if __name__ == '__main__':
    try:
        run()
    finally:
        frappe.destroy()
