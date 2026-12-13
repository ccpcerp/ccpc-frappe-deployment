"""Read-only scheduler runtime observation. Hosted fixture only.

Proves specific container/process/mount/descriptor ownership at two observations.
Does not claim alternate scheduler launch exclusion, continuous ownership,
Frappe readiness, queue health, enrollment authority or production admission.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import contract as c
import locked_enrollment as l

ARGV=[l.PYTHON,'-I','-B','-m','frappe.utils.bench_helper','frappe','schedule']


def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def bounded(path,limit=65536):
    with path.open('rb') as stream:
        value=stream.read(limit+1)
    need(len(value)<=limit,'Process evidence too large')
    return value


def inspect(cid):
    need(c.hex64(cid),'Wrong container ID')
    p=subprocess.run(['docker','--host','unix:///var/run/docker.sock','inspect',
                      '--type','container',cid],capture_output=True,timeout=10)
    need(p.returncode==0 and len(p.stdout)<=1024*1024,'Docker inspection failed')
    objects=json.loads(p.stdout)
    need(len(objects)==1 and objects[0]['Id']==cid,'Wrong inspected container')
    return objects[0]


def rooted_executable(root,path):
    """Resolve absolute symlinks inside the inspected container root.

    Linux openat2 IN_ROOT scopes even absolute symlinks to dirfd. No magic
    links, host-path fallback or string-only executable equivalence. Hosted
    Linux x86_64/aarch64 only; unsupported kernels fail closed.
    """
    import ctypes
    import platform
    need(platform.system()=='Linux' and platform.machine() in ('x86_64','aarch64'),
         'Unsupported rooted resolution platform')
    need(type(path) is str and path.startswith('/') and '..' not in Path(path).parts,
         'Wrong rooted executable path')
    class How(ctypes.Structure):
        _fields_=[('flags',ctypes.c_uint64),('mode',ctypes.c_uint64),
                  ('resolve',ctypes.c_uint64)]
    how=How(os.O_PATH|os.O_CLOEXEC,0,0x10|0x02) # IN_ROOT|NO_MAGICLINKS
    libc=ctypes.CDLL(None,use_errno=True)
    libc.syscall.restype=ctypes.c_long
    dfd=os.open(root,os.O_PATH|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        fd=libc.syscall(ctypes.c_long(437),ctypes.c_int(dfd),
                        ctypes.c_char_p(os.fsencode(path.lstrip('/'))),
                        ctypes.byref(how),ctypes.c_size_t(ctypes.sizeof(how)))
        if fd<0:
            err=ctypes.get_errno()
            raise OSError(err,os.strerror(err))
        try:
            st=os.fstat(fd)
            need(stat.S_ISREG(st.st_mode),'Rooted executable is not regular')
            return st
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def snapshot(cid,profile_pin,lock,*,cooperative=False):
    need(type(cooperative) is bool,'Invalid launcher mode')
    need(os.environ.get('GITHUB_ACTIONS')=='true'
         and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
         and os.environ.get('GITHUB_REPOSITORY')=='ccpcerp/ccpc-frappe-deployment'
         and os.environ.get('GITHUB_REF')=='refs/heads/review/production-background-processing-2026-12-11'
         and os.geteuid()==0,'Hosted root observation only')
    base=Path(os.environ['RUNNER_TEMP']).resolve()
    need(Path(lock['source']).is_relative_to(base)
         and c.hex64(profile_pin),'Wrong review lock scope')
    l.lock_policy(lock)
    if cooperative:
        import hashlib
        src=Path(__file__).resolve().parent
        expected=(src/'scheduler_lock.py').read_bytes()+(src/'scheduler_cooperative_tail.py').read_bytes()
        need(hashlib.sha256(expected).hexdigest()==lock['launcher_sha256'],
             'Cooperative launcher source differs')

    def once():
        obj=inspect(cid)
        need(obj['Name'].startswith('/ccpc-runtime-ci-')
             and obj['Config']['Labels'].get('ccpc.review')=='scheduler-runtime'
             and c.profile(obj)==profile_pin,'Fixture container profile changed')
        cfg=obj['Config']
        need(cfg['User']=='1000:1000' and cfg['WorkingDir']==c.BENCH
             and cfg['Entrypoint']==l.ENTRYPOINT
             and cfg['Cmd']==list(map(str,lock['directory']+lock['file']))
             and obj['Path']==l.ENTRYPOINT[0]
             and obj['Args']==l.ENTRYPOINT[1:]+cfg['Cmd'],
             'Scheduler command mismatch')
        mounts=[m for m in obj['Mounts'] if m['Destination']==l.DEST]
        need(len(mounts)==1 and mounts[0]['Type']=='bind'
             and mounts[0]['Source']==lock['source']
             and mounts[0]['RW'] is False and mounts[0]['Propagation']=='rprivate',
             'Scheduler lock mount mismatch')
        s=obj['State']
        need(s['Running'] is True and s['Paused'] is False
             and s['Restarting'] is False and s['OOMKilled'] is False
             and type(s['Pid']) is int and s['Pid']>1,'Scheduler not running')
        pid=s['Pid']
        proc=Path('/proc')/str(pid)
        raw=bounded(proc/'stat').decode()
        tail=raw.rsplit(')',1)[1].split()
        need(tail[0] not in ('Z','X','x'),'Scheduler exited')
        if cooperative:
            need(tail[0] not in ('T','t'),'Cooperative scheduler stopped or traced')
        ticks=int(tail[19])
        need(ticks>0,'Invalid scheduler start epoch')
        fields=dict(x.split(':',1) for x in bounded(proc/'status').decode().splitlines() if ':' in x)
        need(fields['NSpid'].split()[-1:] == ['1']
             and fields['Uid'].split()==['1000']*4 and fields['Gid'].split()==['1000']*4,
             'Unexpected scheduler PID namespace/user')
        root=proc/'root'
        actual=bounded(proc/'cmdline')
        expected=(l.ENTRYPOINT+cfg['Cmd']) if cooperative else ARGV
        need(actual==b'\0'.join(x.encode() for x in expected)+b'\0','Scheduler runtime arguments differ')
        if cooperative:
            term=1<<(15-1)
            need(int(fields['SigCgt'].strip(),16)&term
                 and not int(fields['SigBlk'].strip(),16)&term
                 and not int(fields['SigIgn'].strip(),16)&term,
                 'Cooperative SIGTERM handler unavailable')
        target=rooted_executable(root,l.PYTHON)
        exe=(proc/'exe').stat()
        need((target.st_dev,target.st_ino)==(exe.st_dev,exe.st_ino)
             and not os.readlink(proc/'exe').endswith(' (deleted)'),'Scheduler executable differs')
        need(l.read_host_lock(lock['source'])==lock,'Host lock bundle drift')
        mount=root/l.DEST.lstrip('/')
        need(l._read_bundle(mount,lock['source'])==lock,'Container lock bundle drift')
        mi=bounded(proc/'mountinfo',1024*1024).decode().splitlines()
        entries=[line.split() for line in mi if line.split()[4]==l.DEST]
        need(len(entries)==1 and 'ro' in entries[0][5].split(',')
             and not any(x.startswith(('shared:','master:')) for x in entries[0][6:entries[0].index('-')]),
             'Scheduler mount not private read-only')
        fds=list((proc/'fd').iterdir())
        need(len(fds)<=256,'Unexpected scheduler descriptor count')
        matching=[]
        for fd in fds:
            try:
                st=fd.stat()
            except FileNotFoundError:
                continue
            if [st.st_dev,st.st_ino]==lock['file']:
                matching.append(fd)
        need(len(matching)==1,'Missing or duplicate enrolled lock descriptor')
        fd=matching[0]
        info=bounded(proc/'fdinfo'/fd.name).decode().splitlines()
        # Linux reports actual flock ownership on this open file description.
        # Require an exclusive whole-file lock held by the exact host PID.
        locks=[x.split() for x in info if x.startswith('lock:')]
        need(len(locks)==1 and len(locks[0])==9
             and locks[0][2:6]==['FLOCK','ADVISORY','WRITE',str(pid)]
             and locks[0][7:]==['0','EOF'],
             'Kernel does not report exact exclusive flock')
        device=locks[0][6].split(':')
        need(len(device)==3 and int(device[0],16)==os.major(lock['file'][0])
             and int(device[1],16)==os.minor(lock['file'][0])
             and int(device[2])==lock['file'][1],'Kernel flock inode differs')
        # Recheck process start identity and namespace after descriptor read.
        need(int(bounded(proc/'stat').decode().rsplit(')',1)[1].split()[19])==ticks
             and inspect(cid)['State']['StartedAt']==s['StartedAt'],
             'Scheduler changed during observation')
        result=dict(id=cid,pid=pid,start_ticks=ticks,started_at=s['StartedAt'],
                    mount_namespace=os.readlink(proc/'ns/mnt'),fd=int(fd.name),
                    lock_file=lock['file'],profile=profile_pin,
                    exclusive=True,alternate_launch_excluded=False)
        if cooperative:
            native=rooted_executable(root,c.BENCH+'/config/scheduler_process')
            native_id=[native.st_dev,native.st_ino]
            need(native_id!=lock['file'],'Native lock aliases shared lock')
            native_fds=[]
            for entry in fds:
                try:
                    st=entry.stat()
                except FileNotFoundError:
                    continue
                if [st.st_dev,st.st_ino]==native_id:
                    native_fds.append(entry)
            need(len(native_fds)==1,'Native lock descriptor absent or duplicated')
            nfd=native_fds[0]
            nlocks=[x.split() for x in bounded(proc/'fdinfo'/nfd.name).decode().splitlines()
                    if x.startswith('lock:')]
            need(len(nlocks)==1 and len(nlocks[0])==9
                 and nlocks[0][2:6]==['FLOCK','ADVISORY','WRITE',str(pid)]
                 and nlocks[0][7:]==['0','EOF'],'Native kernel flock not owned')
            nd=nlocks[0][6].split(':')
            need(len(nd)==3 and int(nd[0],16)==os.major(native.st_dev)
                 and int(nd[1],16)==os.minor(native.st_dev)
                 and int(nd[2])==native.st_ino,'Native kernel flock inode differs')
            need(inspect(cid)['State']['StartedAt']==s['StartedAt'],
                 'Cooperative process epoch changed')
            result.update(cooperative=True,native_lock=native_id,native_fd=int(nfd.name))
        return result

    first=once()
    need(once()==first,'Scheduler runtime changed between observations')
    return first
