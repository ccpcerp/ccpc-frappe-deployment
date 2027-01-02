"""Actual systemd revocation using synthetic nine-service observation/journal.

Unique disposable loopback units only. No production routes or server access.
"""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
import uuid

import contract as c
from test_expanded_capture_review import ExpandedTests
from expanded_supervisor_review import check
from admission_review import admission_dependencies
from boot_evidence import kernel_boot_id
from hold_resume import transition_guard, journal_guard
from recurring_capture import write_private
from capture_local import encode
from test_admission_actual import run,probe,closed,wait


def persistent_serve():
    """Socket-activated disposable service retaining real established sessions."""
    if (os.geteuid()!=0 or os.environ.get('GITHUB_ACTIONS')!='true'
            or os.environ.get('RUNNER_ENVIRONMENT')!='github-hosted'
            or os.environ.get('GITHUB_REPOSITORY')!='ccpcerp/ccpc-frappe-deployment'
            or os.environ.get('GITHUB_REF')!='refs/heads/review/production-background-processing-2026-12-11'
            or os.environ.get('LISTEN_PID')!=str(os.getpid())
            or os.environ.get('LISTEN_FDS')!='1'):
        raise RuntimeError('Hosted socket-activated fixture only')
    with socket.socket(fileno=3) as listener:
        if listener.getsockname()[0]!='127.0.0.1':
            raise RuntimeError('Loopback fixture only')
        while True:
            conn,_=listener.accept()
            with conn:
                conn.sendall(b'fixture ready\n')
                while True:
                    data=conn.recv(4096)
                    if not data:
                        break
                    conn.sendall(data)


def read_exact(conn,length):
    data=b''
    while len(data)<length:
        part=conn.recv(length-len(data))
        if not part:
            raise AssertionError('Unexpected early peer closure')
        data+=part
    return data


def assert_peer_terminated(conn):
    # EOF or explicit reset proves this previously established session is
    # no longer usable. Timeout is not evidence of termination.
    conn.settimeout(2)
    try:
        data=conn.recv(1)
    except ConnectionResetError:
        return
    if data!=b'':
        raise AssertionError('Unexpected data after revocation')


class ActualSupervisor(unittest.TestCase):
    def exercise(self,mode):
        scheduler=None
        cooperative=mode in ('cooperative-loss','cooperative-pause')
        actual=cooperative or mode=='actual-scheduler-loss'
        self.assertEqual(os.geteuid(),0)
        self.assertEqual(os.environ['RUNNER_ENVIRONMENT'],'github-hosted')
        f=ExpandedTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.prepare_locked()
        root=f.runs.parent
        unit='ccpc-expanded-ci-'+uuid.uuid4().hex
        g,s,a=unit+'-gate.service',unit+'.socket',unit+'.service'
        self.assertEqual(f.run_locked()['status'],'COMPLETE')
        # Actual completed coordinator journal, not invented marker prefix.
        observed=f.a.observe()
        observed.update(running=sorted(observed['running']),endpoints=sorted(observed['endpoints']))
        write_private(root/'runtime-observation.json',encode(observed))
        v=dict(schema=1,boot=kernel_boot_id(),root=str(root),unit=unit,
               record=f.f.record,record_pin=f.f.pin,parent=f.f.parent,epoch=f.epoch)
        if actual:
            from test_scheduler_runtime_review import RuntimeTests, ActualFrappeLauncher
            from scheduler_runtime_review import snapshot
            if cooperative:
                import json
                native=ActualFrappeLauncher()
                self.addCleanup(native.doCleanups)
                native.setUp()
                scheduler=native.fixture
                cid=scheduler.launch('supervised-native',native=True)
                profile=c.profile(json.loads(scheduler.docker('inspect',cid))[0])
                evidence=native.native_ready(cid,profile)
            else:
                scheduler=RuntimeTests()
                self.addCleanup(scheduler.doCleanups)
                scheduler.setUp()
                cid=scheduler.launch('supervised')
                profile=scheduler.ready(cid)
                evidence=snapshot(cid,profile,scheduler.lock)
            self.assertTrue(evidence['exclusive'])
            self.assertFalse(evidence['alternate_launch_excluded'])
            v.update(schema=3 if cooperative else 2,scheduler_probe=dict(id=cid,profile=profile,
                     lock=scheduler.lock,expected=evidence))
        pin=c.digest(v)
        write_private(root/'supervisor-scope.json',encode(v))
        script=Path(__file__).with_name('expanded_supervisor_review.py').resolve()
        backup=script.parent.parent/'backup_manager'
        fixture=Path(__file__).resolve()
        for path in (root,script,backup,fixture):
            self.assertFalse(any(x.isspace() for x in str(path)))
        self.assertFalse(check(root,pin))  # cannot admit before supervisor receipt
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1',0));port=reserve.getsockname()[1]
        dep=admission_dependencies(g,s)
        env={k:os.environ[k] for k in ('GITHUB_ACTIONS','RUNNER_ENVIRONMENT','GITHUB_REPOSITORY','GITHUB_REF','RUNNER_TEMP')}
        env['PYTHONPATH']=str(backup)
        envlines=''.join('Environment='+k+'='+val+'\n' for k,val in env.items())
        cmd='/usr/bin/python3 -B '+str(script)
        args=str(root)+' '+pin
        files={
            g:'[Service]\nType=notify\nNotifyAccess=main\nRestart=no\nTimeoutStartSec=8\nWatchdogSec=8\n'+envlines+'ExecStart='+cmd+' gate '+args+'\n',
            s:dep['socket']+'[Socket]\n'+envlines+'ExecStartPre='+cmd+' check '+args+'\nListenStream=127.0.0.1:'+str(port)+'\nTimeoutSec=8\n',
            a:dep['service']+'[Service]\n'+envlines+'ExecStartPre='+cmd+' check '+args+'\nExecStart=/usr/bin/python3 -B '+str(fixture)+' persistent-serve\nRestart=no\nKillMode=control-group\nTimeoutStopSec=2\nTimeoutStartSec=8\n'}
        created=[]
        client=None
        paused=False
        def held():
            return closed(port) and all(run('systemctl','is-active',u,check=False).returncode!=0 for u in (s,a))
        try:
            for name,content in files.items():
                path=Path('/run/systemd/system')/name
                with path.open('x') as stream: stream.write(content)
                created.append(path)
            run('systemctl','daemon-reload')
            self.assertTrue(closed(port))
            run('systemctl','start',s)
            wait(lambda:probe(port))
            self.assertTrue(check(root,pin))
            before=(root/'supervisor-started.json').read_bytes()
            client=socket.create_connection(('127.0.0.1',port),timeout=2)
            self.assertEqual(read_exact(client,len(b'fixture ready\n')),b'fixture ready\n')
            challenge=uuid.uuid4().hex.encode('ascii')
            client.sendall(challenge)
            self.assertEqual(read_exact(client,len(challenge)),challenge)
            self.assertTrue(check(root,pin))
            if actual:
                # Do not alter any synthetic observation or journal marker.
                unchanged=(root/'runtime-observation.json').read_bytes()
                if mode=='cooperative-pause':
                    scheduler.docker('pause',cid)
                    paused=True
                else:
                    scheduler.docker('kill','--signal=TERM',cid)
                    self.assertEqual(scheduler.docker('wait',cid),'0')
            elif mode=='runtime':
                observed['lock_view']['exclusive']=False
                # Atomic replacement only of the disposable observation file.
                new=root/'next-observation.json'
                write_private(new,encode(observed))
                os.replace(new,root/'runtime-observation.json')
            elif mode=='journal':
                with transition_guard(root),journal_guard(f.runs,write=True):
                    marks=sorted(f.directory.glob('[0-9][0-9][0-9]-*'))
                    write_private(f.directory/('%03d-UNREVIEWED'%(len(marks)+1)),b'\n')
            elif mode=='kill':
                run('systemctl','kill','--kill-whom=main','--signal=KILL',g)
            elif mode=='watchdog':
                run('systemctl','kill','--kill-whom=main','--signal=STOP',g)
            elif mode=='contention':
                with transition_guard(root,timeout=1):
                    wait(held)
            else:
                raise AssertionError('Unknown fixture mode')
            wait(held)
            assert_peer_terminated(client)
            if mode in ('runtime','journal') or actual:
                wait(lambda:b'INGRESS STOP: exact units inactive; no pending jobs observed' in
                     run('journalctl','-u',g,'--no-pager','-o','cat').stdout)
            if cooperative:
                from expanded_admission_review import read_json
                from expanded_supervisor_review import receipt
                revoked=root/'supervisor-revoked.json'
                self.assertEqual(read_json(revoked),dict(scope=pin,gate=receipt(root,pin)))
                latch=revoked.read_bytes()
            if mode=='cooperative-pause':
                scheduler.docker('unpause',cid)
                paused=False
                self.assertEqual(native.native_ready(cid,profile),evidence)
                self.assertFalse(check(root,pin))
                self.assertTrue(closed(port))
                self.assertEqual((root/'runtime-observation.json').read_bytes(),unchanged)
            elif actual:
                # Even restarting the exact same container must not revive
                # the old admission epoch. Observe new process and lock proof.
                scheduler.docker('start',cid)
                deadline=time.monotonic()+10
                while True:
                    try:
                        fresh=snapshot(cid,profile,scheduler.lock,cooperative=cooperative)
                        break
                    except (RuntimeError,OSError,ValueError):
                        if time.monotonic()>=deadline:
                            raise
                        time.sleep(.1)
                self.assertEqual(fresh['id'],evidence['id'])
                self.assertNotEqual(fresh['started_at'],evidence['started_at'])
                self.assertTrue(fresh['exclusive'])
                self.assertFalse(check(root,pin))
                self.assertEqual((root/'runtime-observation.json').read_bytes(),unchanged)
                self.assertTrue(closed(port))
            if mode=='watchdog':
                self.assertEqual(run('systemctl','show',g,'-p','Result','--value').stdout.strip(),b'watchdog')
            self.assertNotEqual(run('systemctl','start',s,check=False).returncode,0)
            self.assertNotEqual(run('systemctl','start',a,check=False).returncode,0)
            self.assertTrue(closed(port))
            self.assertEqual((root/'supervisor-started.json').read_bytes(),before)
            if cooperative:
                self.assertEqual(revoked.read_bytes(),latch)
            print('PASS: actual expanded supervisor '+mode+' revokes listener and established TCP session; denies direct replay',flush=True)
        except BaseException:
            for u in (g,s,a):
                if Path('/run/systemd/system',u) in created:
                    print(u,run('systemctl','show',u,'-p','ActiveState','-p','SubState','-p','Result',check=False).stdout.decode()[:1000],flush=True)
                    print(run('journalctl','-u',u,'-n','15','--no-pager',check=False).stdout.decode()[-3000:],flush=True)
            raise
        finally:
            if paused:
                scheduler.docker('unpause',cid)
            if client is not None:
                client.close()
            run('systemctl','stop',s,a,g,check=False)
            for path in created: path.unlink()
            run('systemctl','daemon-reload')

    def test_runtime_drift(self): self.exercise('runtime')
    def test_unknown_journal(self): self.exercise('journal')
    def test_supervisor_kill(self): self.exercise('kill')
    def test_watchdog_expiry(self): self.exercise('watchdog')
    def test_transition_guard_contention(self): self.exercise('contention')


class ActualSchedulerSupervisor(unittest.TestCase):
    # Explicitly selected only by the hosted Docker runtime workflow.
    exercise=ActualSupervisor.exercise

    def test_actual_scheduler_loss_and_same_id_restart(self):
        self.exercise('actual-scheduler-loss')


class ActualCooperativeSupervisor(unittest.TestCase):
    exercise=ActualSupervisor.exercise

    def test_real_frappe_loss_and_restart(self):
        self.exercise('cooperative-loss')

    def test_real_frappe_pause_resume_latched(self):
        self.exercise('cooperative-pause')


if __name__=='__main__':
    if sys.argv[1:]==['persistent-serve']:
        persistent_serve()
    else:
        unittest.main()
