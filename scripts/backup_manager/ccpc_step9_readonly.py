"""Step 9A: point-in-time production feasibility. No service or mount mutation."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

STAGE = Path('/home/ccpcadmin/.ccpc-active-probe-9002d46')
PIN = '63eea92578fda118a5f80f9ee686340d95d01800'
EXPECTED = 'e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb'
RUN_ID = 'c6f5696a5c403f456aeb56e7d993a779'
SET_ID = 'b8233230eba346c38f202b0ec5f923af'
MANIFEST = '84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69'
SCOPE = 'READ-ONLY-STEP9-FEASIBILITY'


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


def host_guard():
    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid() == 0
         and os.environ.get('SUDO_USER') == 'ccpcadmin'
         and socket.gethostname().split('.')[0] == 'ccpcerp-prod', 'Wrong host/operator')


def load():
    p = STAGE / 'preflight_active_backup.py'
    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and 0 < s.st_size < 65536, 'Invalid staged source')
        b = f.read(65536)
    need(hashlib.sha1(b'blob ' + str(len(b)).encode() + b'\0' + b).hexdigest() == PIN,
         'Pinned prior preflight source mismatch')
    env = {'__name__': 'step9_prior_library', '__file__': str(p)}
    exec(compile(b, str(p), 'exec'), env)
    return env['load']()


def command(*args, timeout=20):
    p = subprocess.run(args, capture_output=True, timeout=timeout,
                       env=dict(os.environ, LC_ALL='C'))
    need(p.returncode == 0, 'Read-only command failed: ' + args[0])
    return p.stdout.decode().strip()


def emit(label, value):
    print(label + ': ' + json.dumps(value, sort_keys=True), flush=True)


def device(path):
    d = Path(path).stat().st_dev
    return '%d:%d' % (os.major(d), os.minor(d))


def decode(value):
    return re.sub(r'\\(040|011|012|134)', lambda m: chr(int(m[1], 8)), value)


def mounts(text):
    result = []
    for line in text.splitlines():
        f = line.split()
        i = f.index('-')
        need(i >= 6 and len(f) == i + 4 and re.fullmatch(r'[0-9]+:[0-9]+', f[2]),
             'Malformed mountinfo')
        result.append(dict(device=f[2], root=Path(decode(f[3])), point=Path(decode(f[4])),
                           fs=f[i+1], mode=f[5].split(','), supermode=f[i+3].split(',')))
    return result


def storage(rows, paths, devices):
    sites = paths['sites']
    d = devices['sites']
    exact = [r for r in rows if r['point'] == sites]
    covering = [r for r in rows if r['device'] == d and
                (r['point'] == sites or r['point'] in sites.parents)]
    need(bool(covering), 'No covering sites mount')
    longest = max(len(r['point'].parts) for r in covering)
    covering = [r for r in covering if len(r['point'].parts) == longest]
    need(len(covering) == 1, 'Ambiguous sites mount')
    m = covering[0]
    shared = sorted(n for n, dev in devices.items() if n != 'sites' and dev == d)
    nested = sum(sites in r['point'].parents for r in rows)
    aliases = sum(r['device'] == d for r in rows)
    topology = (len(exact) == 1 and m['point'] == sites and m['root'] == Path('/')
                and m['fs'] in ('ext4', 'xfs') and not shared and not nested and aliases == 1)
    return dict(filesystem=m['fs'], device=d, exact_mount=len(exact) == 1,
                whole_filesystem=m['root'] == Path('/'), shared_with=shared,
                nested_mounts=nested, same_device_mounts=aliases,
                dedicated_topology_candidate=topology, remount_authorized=False)


def receipt_metadata(t, backup):
    runs = t.RUN / 'managed-backup-runs'
    sets = t.RUN / 'managed-backup-sets'
    for p in (runs, sets, runs / RUN_ID, sets / SET_ID):
        t.private_dir(p)
    r = runs / RUN_ID
    local = json.loads(t.trusted_file(r / 'local-receipt.json'))
    nas = json.loads(t.trusted_file(r / 'nas-receipt.json'))
    need(local == nas and local['target'] == EXPECTED and local['run_id'] == SET_ID
         and local['manifest'] == MANIFEST, 'Prior receipt identity changed')
    p = sets / SET_ID
    need({x.name for x in p.iterdir()} == backup.FILES | {'manifest.json', 'COMPLETE'},
         'Prior backup members changed')
    _, digest, raw = backup.read_file(p / 'manifest.json', 65536)
    need(digest == MANIFEST and backup.read_file(p / 'COMPLETE', 128)[2] == (MANIFEST+'\n').encode(),
         'Prior manifest/marker changed')
    m = json.loads(raw)
    for name in backup.FILES:
        s = (p / name).lstat()
        need(stat.S_ISREG(s.st_mode) and s.st_size == m['files'][name]['bytes'],
             'Prior artifact metadata changed')
    j = r / 'journal'
    t.private_dir(j)
    phases = ['PREFLIGHT_PASS','HOLD_ATTEMPTED','INGRESS_HELD']
    for n in reversed(t.APPS):
        phases += ['STOP_'+n.upper()+'_ATTEMPTED','STOP_'+n.upper()+'_PASS']
    phases += ['LOCAL_CAPTURE_PASS']
    for n in t.APPS:
        phases += ['START_'+n.upper()+'_ATTEMPTED','START_'+n.upper()+'_PASS']
    phases += ['CANDIDATE_READY','REOPEN_ATTEMPTED','PUBLIC_RESUMED','NAS_ATTEMPTED','NAS_VERIFIED']
    names = ['%03d-%s' % (i,n) for i,n in enumerate(phases,1)]
    need(sorted(x.name for x in j.iterdir()) == names and
         all(t.trusted_file(j/n) == b'\n' for n in names), 'Prior journal differs')
    emit('PRIOR BACKUP METADATA', dict(local_nas_receipts_match=True, journal_complete=True,
         manifest_marker_and_sizes_match=True, artifact_bytes_rehashed=False,
         nas_live_rechecked=False, other_run_entries=len(list(runs.iterdir()))-1,
         other_set_entries=len(list(sets.iterdir()))-1))
    return sets


def main():
    need(sys.argv[1:] == [SCOPE], 'Wrong read-only scope')
    host_guard()
    sc, nas, _, backup = load()
    t = sc.target
    with sc.exclusive_lock(sc.LOCK):
        record = sc.load_record()
        need(sc.record_id(record) == EXPECTED and t.probe() == record, 'Enrolled target changed')
        print('PASS: Exact enrolled production target, six services, proxy, DB/Redis and existing lock', flush=True)
        sets = receipt_metadata(t, backup)
        paths = {n: Path(p) for n,p in record['volumes'].items()}
        paths.update(host=Path('/'), docker=Path(t.docker('info','--format','{{.DockerRootDir}}')),
                     backup=sets)
        rows = mounts(Path('/proc/self/mountinfo').read_text())
        devices = {n:device(p) for n,p in paths.items()}
        result = storage(rows, paths, devices)
        emit('SITES STORAGE', result)
        emit('STORAGE DEVICES', devices)
        emit('LOCAL CAPACITY', {n: {'available_bytes':s.f_bavail*s.f_frsize,
                    'available_inodes':s.f_favail} for n,p in paths.items() if n in ('sites','backup','docker')
                    for s in [os.statvfs(p)]})
        # Apparent byte size for planning only; active DB can change during read.
        sizes = command('du','-sx','--apparent-size','--block-size=1',str(paths['sites']),
                        str(paths['db-data']), timeout=45).splitlines()
        need(len(sizes)==2 and all(line.split()[0].isdigit() for line in sizes), 'Size inventory unavailable')
        emit('SIZE SNAPSHOT', dict(sites_bytes=int(sizes[0].split()[0]), db_bytes=int(sizes[1].split()[0])))
        blocks = json.loads(command('lsblk','-b','-J','-o','KNAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS'))
        def block_list(entries):
            for x in entries:
                yield dict(device=x['kname'],type=x['type'],bytes=x['size'],fs=x['fstype'],
                           mounted=any(x.get('mountpoints') or []))
                yield from block_list(x.get('children',[]))
        emit('BLOCK INVENTORY', list(block_list(blocks['blockdevices'])))
        runtime = {}
        for name, receipt in record['services'].items():
            cid = receipt['id']
            o = json.loads(t.docker('inspect', cid))[0]
            need(t.identity(o,name,cid)==receipt, 'Service identity changed')
            h, c = o['HostConfig'], o['Config']
            n = o['NetworkSettings']['Networks'][t.NET]
            runtime[name] = dict(image=o['Image'],init=h.get('Init'),restart=h['RestartPolicy']['Name'],
                 static_ip=bool((n.get('IPAMConfig') or {}).get('IPv4Address')),
                 alias_count=len(n.get('Aliases') or []),paused=o['State']['Paused'])
            if name == 'websocket':
                cfg=[o['Image'],c['Cmd'],c['Entrypoint'],c['User'],c['WorkingDir']]
                runtime[name]['launch_profile_sha256']=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest()
                runtime[name]['full_config_hostconfig_sha256']=hashlib.sha256(json.dumps([c,h],sort_keys=True).encode()).hexdigest()
                pid=o['State']['Pid']
                need(type(pid) is int and pid>1,'Invalid websocket PID')
                proc=Path('/proc')/str(pid)
                runtime[name]['pid1_executable']= (proc/'exe').readlink().name
                runtime[name]['argv_sha256']=hashlib.sha256((proc/'cmdline').read_bytes()).hexdigest()
                again=json.loads(t.docker('inspect',cid))[0]
                need(again['State']['Pid']==pid and again['State']['StartedAt']==o['State']['StartedAt'],
                     'Websocket process changed during inspection')
        emit('RUNTIME',runtime)
        emit('BOOT UNITS',{u:{k:t.prop(u,k) for k in ('ActiveState','UnitFileState')}
             for u in ('docker.service','caddy.service',t.SOCKET,t.UNIT.name)})
        timers=command('systemctl','list-unit-files','--type=timer','--no-legend','--no-pager').splitlines()
        emit('BACKUP RELATED TIMER FILES',[l.split()[:2] for l in timers if re.search(r'ccpc|erpnext|frappe|backup',l,re.I)])
        counts={}
        for user in ('root','ccpcadmin'):
            p=subprocess.run(('crontab','-u',user,'-l'),capture_output=True,timeout=10,env=dict(os.environ,LC_ALL='C'))
            need(p.returncode==0 or (p.returncode==1 and b'no crontab for' in p.stderr),'Crontab inventory unavailable')
            counts[user]=sum(bool(re.search(rb'ccpc|erpnext|frappe|backup',l,re.I)) for l in p.stdout.splitlines()
                             if l.strip() and not l.lstrip().startswith(b'#'))
        emit('USER CRON MATCH COUNTS',counts)
        cred=nas.CREDENTIALS
        s=cred.lstat()
        emit('NAS PREREQUISITES',dict(credential_metadata_ok=cred.resolve()==cred and stat.S_ISREG(s.st_mode)
             and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600,
             mounted_here=any(r['source']==nas.SHARE for r in nas.records()),
             live_capacity_checked=False))
        need(t.probe()==record and sc.load_record()==record,'Enrolled target changed during inspection')
        need(storage(mounts(Path('/proc/self/mountinfo').read_text()),paths,
                     {n:device(p) for n,p in paths.items()})==result,'Sites storage changed during inspection')
        print('PASS: Enrolled target and sites topology unchanged',flush=True)
        print('HOLD: Read-only evidence only; no NAS mount, service action, backup, storage change or timer activation',flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('STOP:', type(exc).__name__, str(exc) if type(exc) is RuntimeError else '', flush=True)
        raise SystemExit(1)
