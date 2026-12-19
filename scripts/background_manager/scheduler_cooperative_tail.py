
# Separate cooperative candidate; append to reviewed scheduler_lock.py.
# Reuse the pinned Frappe native scheduling functions, not an async
# exception, subprocess wrapper, or upstream source modification.
import sys
import signal
import time

DIRECTORY = '/ccpc-scheduler'
BENCH = '/home/frappe/frappe-bench'


def run_loop(native, stop_requested, wait, *, busy_error=RuntimeError):
    """Mirror pinned Frappe's tick/lock/enqueue loop with a stop boundary.

    The final stop check is the pass admission decision. A pass admitted
    before the stop flag is observed completes normally. No asynchronous
    exception interrupts enqueue/transaction cleanup. A hung pass remains
    a failure for the external bounded stop observer, not a forced success.
    """
    tick = native.get_scheduler_tick()
    native.set_niceness()
    lock = native.FileLock(native._get_scheduler_lock_file())
    try:
        lock.acquire(blocking=False)
    except native.Timeout as exc:
        raise busy_error('Native bench scheduler lock already held') from exc
    try:
        while not stop_requested():
            wait(native.sleep_duration(tick))
            if stop_requested():
                break
            native.enqueue_events_for_all_sites()
    finally:
        lock.release()


def main():
    if (os.getuid()!=1000 or os.getgid()!=1000 or os.getpid()!=1
            or not sys.flags.isolated or not sys.dont_write_bytecode
            or os.getcwd()!=BENCH or len(sys.argv)!=5
            or sys.argv[0]!=DIRECTORY+'/launcher.py'):
        raise RuntimeError('Wrong cooperative scheduler launch identity')
    expected=tuple(int(v) for v in sys.argv[1:])
    if list(map(str,expected))!=sys.argv[1:]:
        raise RuntimeError('Noncanonical lock identity')
    stop=False
    def request_stop(signum,frame):
        nonlocal stop
        stop=True
    # The handler only sets a flag, including during native DB/Redis calls.
    signal.signal(signal.SIGTERM,request_stop)
    signal.signal(signal.SIGINT,request_stop)
    fd=claim(DIRECTORY,expected)
    try:
        os.set_inheritable(fd,False)
        os.chdir(BENCH+'/sites')
        from frappe.utils import scheduler as native
        def wait(seconds):
            until=time.monotonic()+seconds
            while not stop:
                remaining=until-time.monotonic()
                if remaining<=0:
                    return
                time.sleep(min(.1,remaining))
        run_loop(native,lambda:stop,wait,busy_error=Busy)
    finally:
        # No further scheduling is possible on this exit path.
        os.close(fd)


if __name__=='__main__':
    try:
        main()
    except Busy:
        print('Scheduler singleton already held',flush=True)
        sys.exit(73)
    except Exception:
        print('Cooperative scheduler failed',flush=True)
        sys.exit(74)
