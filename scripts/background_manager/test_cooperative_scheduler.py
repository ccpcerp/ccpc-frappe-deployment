"""Deterministic stop-boundary tests; native scheduling calls are fake."""
import unittest
from types import SimpleNamespace
from scheduler_cooperative_tail import run_loop

class CooperativeTests(unittest.TestCase):
    def exercise(self,mode):
        state=dict(stop=False,held=False,passes=0)
        events=[]
        class Lock:
            def acquire(self,blocking):
                assert blocking is False and not state['held']
                state['held']=True
                events.append('acquire')
            def release(self):
                assert state['held']
                state['held']=False
                events.append('release')
        def wait(tick):
            self.assertEqual(tick,2)
            self.assertTrue(state['held'])
            events.append('wait')
            if mode=='idle':
                state['stop']=True
        def enqueue():
            self.assertTrue(state['held'])
            events.append('pass-start')
            state['passes']+=1
            state['stop']=True
            self.assertTrue(state['held'])
            if mode=='failure':
                raise RuntimeError('synthetic native failure')
            events.append('pass-finished')
        native=SimpleNamespace(get_scheduler_tick=lambda:2,set_niceness=lambda:None,
                FileLock=lambda path:Lock(),_get_scheduler_lock_file=lambda:'fixture',
                Timeout=TimeoutError,sleep_duration=lambda tick:tick,
                enqueue_events_for_all_sites=enqueue)
        if mode=='failure':
            with self.assertRaisesRegex(RuntimeError,'synthetic native failure'):
                run_loop(native,lambda:state['stop'],wait)
        else:
            run_loop(native,lambda:state['stop'],wait)
        self.assertFalse(state['held'])
        expected=['acquire','wait']
        if mode!='idle':
            expected+=['pass-start']
            if mode!='failure':
                expected+=['pass-finished']
        expected+=['release']
        self.assertEqual(events,expected)
        self.assertEqual(state['passes'],int(mode!='idle'))

    def test_idle_stop(self): self.exercise('idle')
    def test_inflight_pass_finishes_without_second_pass(self): self.exercise('inflight')
    def test_native_exception_propagates(self): self.exercise('failure')

    def test_native_lock_contention_fails_before_any_pass(self):
        from scheduler_lock import Busy
        class Lock:
            def acquire(self,blocking):
                raise TimeoutError('fixture already owns native lock')
            def release(self):
                raise AssertionError('Must not release unowned lock')
        def unexpected(*args):
            raise AssertionError('Must not start a scheduling pass')
        native=SimpleNamespace(get_scheduler_tick=lambda:2,set_niceness=lambda:None,
                FileLock=lambda path:Lock(),_get_scheduler_lock_file=lambda:'fixture',
                Timeout=TimeoutError,sleep_duration=unexpected,
                enqueue_events_for_all_sites=unexpected)
        with self.assertRaises(Busy):
            run_loop(native,lambda:False,unexpected,busy_error=Busy)
