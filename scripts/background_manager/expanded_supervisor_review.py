"""Hosted-only expanded admission supervisor; no production installation.

Reuse the previously reviewed systemd bounded checker, stop acknowledgment,
transition guard and notify/watchdog loop. A separate immutable scope and
one-use startup receipt bind this fixture to exact unit names and current boot.
Schema 1 observes a synthetic runtime file. Schema 2 additionally requires
exact real Docker scheduler evidence from a separate hosted fixture. It does
not promote the synthetic enrollment to a real nine-service target or claim
alternate launch exclusion. Schema 3 selects the exact cooperative launcher
and latches any observed denial for that boot/scope. No automatic rearm.
Production adapters remain release prerequisites.
"""
import os
from pathlib import Path
import re
import sys

import contract as c
import locked_enrollment as locked
from expanded_admission_review import allowed, read_json
from admission_review import supervise, bounded_check, _supervise
from boot_evidence import private, kernel_boot_id
from hold_resume import transition_guard
from maintenance_admission import worker_receipt, worker_alive, check_worker
from recurring_capture import write_private
from capture_local import encode, syncdir


def scope(root,pin):
    root=locked._hosted(root)
    value=read_json(root/'supervisor-scope.json')
    keys={'schema','boot','root','unit','record','record_pin','parent','epoch'}
    c.need(type(value) is dict and type(value.get('schema')) is int
        and value['schema'] in (1,2,3)
        and set(value)==(keys | ({'scheduler_probe'} if value['schema'] in (2,3) else set()))
        and c.hex64(pin) and c.digest(value)==pin
        and value['root']==str(root) and value['boot']==kernel_boot_id()
        and re.fullmatch('ccpc-expanded-ci-[a-f0-9]{32}',value['unit'])
        and c.hex64(value['epoch']),'Invalid expanded supervisor scope')
    locked.validate(value['record'],value['record_pin'],value['parent'])
    private(root/'runs')
    if value['schema'] in (2,3):
        p=value['scheduler_probe']
        c.need(type(p) is dict and set(p)=={'id','profile','lock','expected'}
               and c.hex64(p['id']) and c.hex64(p['profile'])
               and type(p['expected']) is dict
               and p['expected'].get('id')==p['id']
               and p['expected'].get('profile')==p['profile']
               and p['expected'].get('exclusive') is True
               and p['expected'].get('alternate_launch_excluded') is False,
               'Invalid hosted scheduler probe')
        locked.lock_policy(p['lock'])
        if value['schema']==3:
            c.need(p['expected'].get('cooperative') is True,'Cooperative evidence required')
        else:
            c.need('cooperative' not in p['expected'],'Wrong direct-exec evidence')
    return value


def receipt(root,pin):
    w=read_json(root/'supervisor-started.json')
    check_worker(w,pin)
    c.need(worker_alive(w),'Supervisor identity no longer alive')
    return w


def check(root,pin):
    try:
        root=Path(root)
        value=scope(root,pin)
        if value['schema']==3 and os.path.lexists(root/'supervisor-revoked.json'):
            return False
        before=receipt(root,pin)
        def observe():
            o=read_json(root/'runtime-observation.json')
            o['running']=set(o['running'])
            o['endpoints']=set(o['endpoints'])
            return o
        if value['schema'] in (2,3):
            # Separate actual fixture predicate; never copy it into the synthetic
            # nine-service record or assert alternate scheduler exclusion.
            from scheduler_runtime_review import snapshot
            p=value['scheduler_probe']
            if snapshot(p['id'],p['profile'],p['lock'],cooperative=value['schema']==3)!=p['expected']:
                return False
        result=allowed(root/'runs',value['record'],value['record_pin'],
                       value['parent'],value['epoch'],observe)
        return (result is True and receipt(root,pin)==before
                and scope(root,pin)==value
                and (value['schema']!=3 or not os.path.lexists(root/'supervisor-revoked.json')))
    except Exception:
        return False


def serve(root,pin):
    root=Path(root)
    v=scope(root,pin)
    ident=private(root)
    with transition_guard(root):
        c.need(private(root)==ident and scope(root,pin)==v,'Supervisor scope changed')
        # A crash after receipt creation consumes this startup. No automatic
        # rearm or unlink; a fresh authorized enrollment is a separate task.
        write_private(root/'supervisor-started.json',encode(worker_receipt(pin)))
        syncdir(root)
    command=('/usr/bin/python3','-B',str(Path(__file__).resolve()),'check',str(root),pin)
    if v['schema']==3:
        # _supervise invokes the checker inside the transition guard, including
        # timeout/exception denial. Record the irreversible decision before
        # stopping the units. A persistence failure exits the gate; BindsTo
        # revokes ingress and the one-use startup receipt prevents replay.
        revoked=False
        def latched_check():
            nonlocal revoked
            if revoked or os.path.lexists(root/'supervisor-revoked.json'):
                return False
            if bounded_check(command,2):
                return True
            revoked=True
            write_private(root/'supervisor-revoked.json',encode(dict(scope=pin,gate=receipt(root,pin))))
            syncdir(root)
            return False
        return _supervise(latched_check,v['unit']+'.socket',v['unit']+'.service',root,3,.15)
    return supervise(command,v['unit']+'.socket',v['unit']+'.service',
                     transition_root=root,check_timeout=2,stop_timeout=3,interval=.15)


if __name__=='__main__':
    if len(sys.argv)!=4 or sys.argv[1] not in ('check','gate'):
        raise SystemExit('Hosted review invocation only')
    if sys.argv[1]=='check':
        raise SystemExit(0 if check(Path(sys.argv[2]),sys.argv[3]) else 1)
    serve(Path(sys.argv[2]),sys.argv[3])
