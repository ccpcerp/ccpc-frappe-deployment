"""Schema 3 locked-scheduler enrollment review; never a live deployment permit.

The schema 2 contract remains a distinct historical review. Only an independently
reviewed launcher and authenticated host/container observations may satisfy
schema 3. Candidate paths below are design choices, not installed production paths.
"""
import copy
import hashlib
import os
from pathlib import Path
import stat

import contract as c
from capture_local import encode, syncdir, private_dir
from recurring_capture import write_private
from backup_set import unique
import json

DEST = '/ccpc-scheduler'
PYTHON = c.BENCH + '/env/bin/python'
ENTRYPOINT = [PYTHON, '-I', '-B', DEST + '/launcher.py']


def lock_policy(lock):
    c.need(type(lock) is dict and set(lock)=={
        'source','directory','file','launcher','launcher_sha256'}, 'Wrong lock schema')
    source=lock['source']
    c.need(type(source) is str and source.startswith('/') and source!='/'
           and str(Path(source))==source and '..' not in Path(source).parts,
           'Noncanonical lock source')
    for k in ('directory','file','launcher'):
        v=lock[k]
        c.need(type(v) is list and len(v)==2
               and all(type(n) is int and n>0 for n in v), 'Invalid inode identity')
    c.need(len({tuple(lock[k]) for k in ('directory','file','launcher')})==3
           and c.hex64(lock['launcher_sha256']), 'Invalid lock/launcher pins')
    return lock


def enrollment(parent, parent_pin, ids, profiles, held_config, enabled_config, lock, approval):
    c.need(approval=='REVIEW-LOCKED-BACKGROUND-IDENTITY','Wrong locked review scope')
    c.need(lock_policy(lock) is lock,'Invalid lock policy')
    record=c.enrollment(parent,parent_pin,ids,profiles,held_config,enabled_config,
                        'REVIEW-EXPANDED-BACKGROUND-IDENTITY')
    record.update(schema=3,lock=copy.deepcopy(lock))
    return record


def validate(record,pin,parent):
    c.need(type(record) is dict and type(record.get('schema')) is int
           and record['schema']==3 and c.hex64(pin) and c.digest(record)==pin,
           'Locked enrollment pin mismatch')
    c.need(record==enrollment(parent,record['parent'],record['ids'],record['profiles'],
                              record['held_config'],record['enabled_config'],
                              record['lock'],'REVIEW-LOCKED-BACKGROUND-IDENTITY'),
           'Inconsistent locked enrollment')
    return True


def scheduler_policy(obj,role,image,network,volumes,lock):
    if role!=c.SCHEDULER:
        return c.background_policy(obj,role,image,network,volumes)
    # Validate the exact new mount and command before reusing the common
    # schema2 semantic restrictions. No profile normalization for the pin.
    cfg=obj['Config']
    c.need(cfg.get('Entrypoint')==ENTRYPOINT
           and cfg['Cmd']==[str(x) for x in lock['directory']+lock['file']]
           and obj['Path']==ENTRYPOINT[0]
           and obj['Args']==ENTRYPOINT[1:]+cfg['Cmd'],
           'Scheduler launcher command differs')
    mounts=[m for m in obj['Mounts'] if m['Destination']==DEST]
    c.need(len(mounts)==1 and len(obj['Mounts'])==3,'Missing or extra lock mount')
    m=mounts[0]
    c.need(m['Type']=='bind' and m['Source']==lock['source'] and m['RW'] is False
           and m.get('Propagation')=='rprivate','Unsafe shared lock mount')
    c.need(not obj['HostConfig'].get('Init'),'Unexpected scheduler init wrapper')
    candidate=copy.deepcopy(obj)
    candidate['Config']['Cmd']=c.COMMANDS[role]
    candidate['Mounts']=[m for m in candidate['Mounts'] if m['Destination']!=DEST]
    return c.background_policy(candidate,role,image,network,volumes)


def verify(record,pin,parent,objects,running,endpoints,config,scheduler_enabled,lock_view):
    validate(record,pin,parent)
    lock=record['lock']
    # These observations must come from a separately authenticated adapter.
    # Do not infer producer exclusion or singleton ownership from mount metadata.
    c.need(type(lock_view) is dict and set(lock_view)=={
           'host','container','descriptor','exclusive','alternate_launch_excluded'}
           and lock_view['host']==lock and lock_view['container']==lock
           and lock_view['alternate_launch_excluded'] is True,
           'Unverified host/container lock identity or alternate launch')
    if c.SCHEDULER in running:
        c.need(lock_view['descriptor']==lock['file'] and lock_view['exclusive'] is True,
               'Scheduler does not own enrolled lock')
    else:
        c.need(lock_view['descriptor'] is None and lock_view['exclusive'] is False,
               'Unexpected held lock')
    return c._verify_observation(record,parent,objects,running,endpoints,config,
                scheduler_enabled,lambda obj,role,image,network,volumes:
                    scheduler_policy(obj,role,image,network,volumes,lock))


def read_host_lock(source):
    """Read exact root-owned lock bundle without modifying or acquiring lock."""
    source=Path(source)
    c.need(source.is_absolute() and source.resolve()==source,'Unsafe lock source path')
    return _read_bundle(source,str(source))


def _read_bundle(path,source):
    # Internal proc-root caller must independently authenticate the PID/mount.
    path=Path(path)
    dfd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        d=os.fstat(dfd)
        c.need(d.st_uid==d.st_gid==0 and stat.S_IMODE(d.st_mode)==0o755
               and sorted(os.listdir(dfd))==['launcher.py','scheduler.lock'],
               'Unexpected lock bundle')
        def read(name,limit):
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=dfd)
            with os.fdopen(fd,'rb') as stream:
                s=os.fstat(stream.fileno())
                c.need(stat.S_ISREG(s.st_mode) and s.st_uid==s.st_gid==0
                       and s.st_nlink==1 and stat.S_IMODE(s.st_mode)==0o444
                       and 0<=s.st_size<=limit,'Unsafe lock bundle file')
                raw=stream.read(limit+1)
                def ident(x): return (x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
                c.need(len(raw)==s.st_size and ident(s)==ident(os.fstat(stream.fileno()))
                       ==ident(os.stat(name,dir_fd=dfd,follow_symlinks=False)),
                       'Lock bundle file changed')
                return [s.st_dev,s.st_ino],raw
        f,empty=read('scheduler.lock',0)
        launcher,raw=read('launcher.py',65536)
        now=path.lstat()
        c.need(not empty and raw and (now.st_dev,now.st_ino)==(d.st_dev,d.st_ino)
               and now.st_uid==now.st_gid==0 and stat.S_IMODE(now.st_mode)==0o755
               and sorted(os.listdir(dfd))==['launcher.py','scheduler.lock'],
               'Lock bundle changed')
        return lock_policy(dict(source=source,directory=[d.st_dev,d.st_ino],
                 file=f,launcher=launcher,launcher_sha256=hashlib.sha256(raw).hexdigest()))
    finally:
        os.close(dfd)


def _hosted(root):
    c.need(os.environ.get('GITHUB_ACTIONS')=='true'
           and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
           and os.environ.get('GITHUB_REPOSITORY')=='ccpcerp/ccpc-frappe-deployment'
           and os.environ.get('GITHUB_REF')=='refs/heads/review/production-background-processing-2026-12-11',
           'Hosted enrollment review only')
    root=Path(root)
    base=Path(os.environ['RUNNER_TEMP']).resolve()
    c.need(root.is_absolute() and root.resolve()==root and root!=base
           and root.is_relative_to(base),'Wrong enrollment review root')
    private_dir(root)
    return root


def store_review(root,record,pin,parent):
    """Exclusive fsynced candidate record only; pin must be retained separately."""
    root=_hosted(root)
    validate(record,pin,parent)
    c.need(not list(root.iterdir()),'Prior enrollment candidate; no replacement')
    write_private(root/'locked-enrollment.json',encode(record))
    syncdir(root)
    return load_review(root,pin,parent)


def load_review(root,pin,parent):
    root=_hosted(root)
    c.need(sorted(os.listdir(root))==['locked-enrollment.json'],'Unexpected enrollment inventory')
    path=root/'locked-enrollment.json'
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        s=os.fstat(f.fileno())
        c.need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
               and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
               and 0<s.st_size<=16384,'Unsafe enrollment candidate')
        raw=f.read(16385)
        def ident(x): return (x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
        c.need(len(raw)==s.st_size and ident(s)==ident(os.fstat(f.fileno()))==ident(path.lstat()),
               'Enrollment candidate changed')
    record=json.loads(raw,object_pairs_hook=unique)
    validate(record,pin,parent)
    return record
