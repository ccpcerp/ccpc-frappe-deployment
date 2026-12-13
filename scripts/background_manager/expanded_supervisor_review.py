"""Hosted-only expanded admission supervisor; no production installation.

Reuse the previously reviewed systemd bounded checker, stop acknowledgment,
transition guard and notify/watchdog loop. A separate immutable scope and
one-use startup receipt bind this fixture to exact unit names and current boot.
The checker observes a synthetic runtime file, never a live target. A real
adapter and enrolled systemd dependencies remain release prerequisites.
"""
import os
from pathlib import Path
import re
import sys

import contract as c
import locked_enrollment as locked
from expanded_admission_review import allowed, read_json
from admission_review import supervise
from boot_evidence import private, kernel_boot_id
from hold_resume import transition_guard
from maintenance_admission import worker_receipt, worker_alive, check_worker
from recurring_capture import write_private
from capture_local import encode, syncdir


def scope(root,pin):
    root=locked._hosted(root)
    value=read_json(root/'supervisor-scope.json')
    c.need(type(value) is dict and set(value)=={
        'schema','boot','root','unit','record','record_pin','parent','epoch'}
        and type(value['schema']) is int and value['schema']==1
        and c.hex64(pin) and c.digest(value)==pin
        and value['root']==str(root) and value['boot']==kernel_boot_id()
        and re.fullmatch('ccpc-expanded-ci-[a-f0-9]{32}',value['unit'])
        and c.hex64(value['epoch']),'Invalid expanded supervisor scope')
    locked.validate(value['record'],value['record_pin'],value['parent'])
    private(root/'runs')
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
        before=receipt(root,pin)
        def observe():
            o=read_json(root/'runtime-observation.json')
            o['running']=set(o['running'])
            o['endpoints']=set(o['endpoints'])
            return o
        result=allowed(root/'runs',value['record'],value['record_pin'],
                       value['parent'],value['epoch'],observe)
        return (result is True and receipt(root,pin)==before
                and scope(root,pin)==value)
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
    return supervise(command,v['unit']+'.socket',v['unit']+'.service',
                     transition_root=root,check_timeout=2,stop_timeout=3,interval=.15)


if __name__=='__main__':
    if len(sys.argv)!=4 or sys.argv[1] not in ('check','gate'):
        raise SystemExit('Hosted review invocation only')
    if sys.argv[1]=='check':
        raise SystemExit(0 if check(Path(sys.argv[2]),sys.argv[3]) else 1)
    serve(Path(sys.argv[2]),sys.argv[3])
