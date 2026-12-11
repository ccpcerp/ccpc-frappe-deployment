"""Fail-closed, hosted-only schema4 journal admission REVIEW.

No systemd, network, live permit or boot adoption. Requires authenticated
current enrollment/epoch and real runtime observation in a future adapter.
A supervisor must hold the separate transition guard across decision/action
and independently verify health/route; this predicate alone cannot revoke.
"""
import os
from pathlib import Path
import re
import stat
import json

import contract as c
import locked_enrollment as locked
from backup_set import unique
from hold_resume import journal_guard
from boot_evidence import private
from maintenance_admission import check_worker, worker_alive, kernel_boot_id


def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def pair(prefix):
    return (prefix+'_ATTEMPTED',prefix+'_PASS')


def reopen_path(enabled):
    path=('PREFLIGHT_PASS',)
    if enabled: path+=pair('STOP_SCHEDULER')
    path+=pair('HOLD')+('INGRESS_DRAINED',)
    for role in c.WORKERS:
        path+=pair('DRAIN_'+role.upper())
    for role in reversed(c.BASE[:3]):
        path+=pair('STOP_'+role.upper())
    path+=('QUEUE_CLEAR_PASS',)+pair('ACQUIRE_DB')+pair('ACQUIRE_FILES')
    path+=('CAPTURE_ATTEMPTED','CAPTURE_VERIFIED')
    path+=pair('RELEASE_FILES')+pair('RELEASE_DB')+('BOTH_BARRIERS_RELEASED',)
    for role in c.BASE[:3]+c.WORKERS:
        path+=pair('START_'+role.upper())
    path+=('WORKERS_READY',)
    if enabled: path+=pair('START_SCHEDULER')+('SCHEDULER_SINGLETON_PASS',)
    return path+('CANDIDATE_READY','REOPEN_ATTEMPTED')


def read_file(path,limit):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as f:
        s=os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid==os.geteuid()
             and stat.S_IMODE(s.st_mode)==0o600 and s.st_nlink==1
             and 0<s.st_size<=limit,'Unsafe journal file')
        data=f.read(limit+1)
        def ident(x): return (x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
        need(len(data)==s.st_size and ident(s)==ident(os.fstat(f.fileno()))==ident(path.lstat()),
             'Journal file changed')
        return data


def read_json(path):
    return json.loads(read_file(path,16384),object_pairs_hook=unique)


def receipt_ok(r,pin):
    return (type(r) is dict and set(r)=={'target','run_id','manifest','class','captured_at'}
            and r['target']==pin and c.hex64(r['manifest']) and r['class']=='daily'
            and isinstance(r['run_id'],str) and re.fullmatch('[a-f0-9]{32}',r['run_id'])
            and isinstance(r['captured_at'],str))


def snapshot(root,record,pin,epoch):
    with journal_guard(root,write=False):
        root_id=private(root)
        need(os.listdir(root)==['expanded-review-attempt'],'Missing or extra expanded attempt')
        p=root/'expanded-review-attempt'
        attempt_id=private(p)
        names=sorted(os.listdir(p))
        need(len(names)<=100,'Oversized expanded journal')
        phases=[]
        sidecars=set()
        for name in names:
            m=re.fullmatch(r'([0-9]{3})-([A-Z0-9_-]+)',name)
            if m:
                need(int(m[1])==len(phases)+1 and read_file(p/name,1)==b'\n',
                     'Invalid expanded journal marker')
                phases.append(m[2])
            else:
                sidecars.add(name)
        phases=tuple(phases)
        intent=read_json(p/'intent.json')
        enabled=intent.get('scheduler_was_running')
        need(type(enabled) is bool and intent==dict(schema=4,mode='locked-expanded-hosted-review',
                target=pin,ids=record['ids'],scheduler_was_running=enabled,epoch=epoch),
             'Expanded journal intent mismatch')
        worker=read_json(p/'admission-worker.json')
        check_worker(worker,epoch)
        need(worker['boot_id']==kernel_boot_id(),'Not current boot')
        reopen=reopen_path(enabled)
        post=reopen+('PUBLIC_RESUMED',)
        allowed_paths={reopen,post,post+('PUBLICATION_ELIGIBLE',),
                       post+('PUBLICATION_ELIGIBLE','NAS_ATTEMPTED')}
        allowed_paths.update(post+('PUBLICATION_ELIGIBLE','NAS_ATTEMPTED',end)
                        for end in ('NAS_VERIFIED','NAS_FAILED_LOCAL_PRESERVED'))
        need(phases in allowed_paths,'Unrecognized or incomplete maintenance prefix')
        if phases==reopen:
            need(worker_alive(worker),'Reopen worker no longer alive')
        expected={'intent.json','admission-worker.json','candidate-quarantine',
                  'queue-evidence.json','local-verified.json'}
        extra={}
        for role in c.WORKERS:
            names2=[role+'.term-intent',role+'.drained']
            expected.update(names2)
            i,d=(read_json(p/n) for n in names2)
            need(i==d and set(i)=={'role','id','epoch'} and i['role']==role
                 and i['id']==record['ids'][role] and isinstance(i['epoch'],str)
                 and 0<len(i['epoch'])<=128,'Worker drain receipt mismatch')
            extra[role]=i
        q=read_json(p/'queue-evidence.json')
        need(set(q)=={'counts','fingerprint'} and c.hex64(q['fingerprint']),
             'Invalid queue receipt')
        c.capture_gate(set(c.BASE[3:]),True,True,True,q['counts'])
        local=read_json(p/'local-verified.json')
        need(receipt_ok(local,pin),'Invalid local receipt')
        if 'PUBLICATION_ELIGIBLE' in phases:
            expected.add('publication-eligible.json')
            need(read_json(p/'publication-eligible.json')==local,'Publication receipt mismatch')
        need(sidecars==expected,'Unexpected journal sidecar')
        candidate=p/'candidate-quarantine'
        cid=private(candidate)
        need(os.listdir(candidate)==[local['run_id']],'Unexpected local candidate inventory')
        bid=private(candidate/local['run_id'])
        need(private(root)==root_id and private(p)==attempt_id
             and private(candidate)==cid and sorted(os.listdir(p))==names
             and os.listdir(root)==['expanded-review-attempt'],'Journal inventory changed')
        return (root_id,attempt_id,cid,bid,phases,intent,worker,q,local,extra)


def permit(root,record,pin,parent,epoch,observe):
    root=locked._hosted(root)
    locked.validate(record,pin,parent)
    need(c.hex64(epoch),'Invalid admission epoch')
    first=snapshot(root,record,pin,epoch)
    enabled=first[5]['scheduler_was_running']
    running=set(c.BASE)|set(c.WORKERS)|({c.SCHEDULER} if enabled else set())
    actual=observe()
    need(actual['running']==running and actual['scheduler_enabled'] is enabled,
         'Expanded candidate not ready')
    locked.verify(record,pin,parent,**actual)
    need(snapshot(root,record,pin,epoch)==first,'Admission evidence changed')
    return True


def allowed(*args):
    try:
        return permit(*args) is True
    except Exception:
        return False
