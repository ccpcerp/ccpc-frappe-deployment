"""Disposable container entry point only."""
import os
import sys
from scheduler_lock import Busy, exec_claimed

if __name__ == '__main__':
    try:
        if os.getuid() != 1000 or os.getgid() != 1000 or len(sys.argv) != 5:
            raise RuntimeError('Wrong synthetic container scope')
        expected = tuple(map(int, sys.argv[1:]))
        exec_claimed('/singleton', expected, [sys.executable, '-u', '-c',
            "import os,signal,stat; "
            "fds=[int(n) for n in os.listdir('/proc/self/fd') if n.isdigit() and int(n)>2]; "
            "assert any(os.path.realpath('/proc/self/fd/'+str(n))=='/singleton/scheduler.lock' for n in fds); "
            "signal.signal(signal.SIGTERM,lambda *_: exit(0)); "
            "print('LOCK-HELD-AFTER-EXEC',flush=True); "
            "exec('while True: signal.pause()')"])
    except Busy as exc:
        print(str(exc), flush=True)
        sys.exit(73)
    except Exception as exc:
        print(type(exc).__name__ + ': ' + str(exc), flush=True)
        sys.exit(74)
