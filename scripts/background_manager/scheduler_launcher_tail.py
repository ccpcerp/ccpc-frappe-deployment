
# This file is appended to the exact reviewed scheduler_lock.py bytes to make
# one self-contained launcher.py. No import from a writable bench directory.
import sys

DIRECTORY = '/ccpc-scheduler'
BENCH = '/home/frappe/frappe-bench'
PYTHON = BENCH + '/env/bin/python'
ARGV = [PYTHON, '-I', '-B', '-m', 'frappe.utils.bench_helper', 'frappe', 'schedule']


def main():
    if (os.getuid() != 1000 or os.getgid() != 1000
            or not sys.flags.isolated or not sys.dont_write_bytecode
            or os.getcwd() != BENCH or len(sys.argv) != 5
            or sys.argv[0] != DIRECTORY + '/launcher.py'):
        raise RuntimeError('Wrong scheduler launch identity')
    expected = tuple(int(v) for v in sys.argv[1:])
    if list(map(str,expected)) != sys.argv[1:]:
        raise RuntimeError('Noncanonical lock identity')
    os.chdir(BENCH + '/sites')
    exec_claimed(DIRECTORY, expected, ARGV)


if __name__ == '__main__':
    try:
        main()
    except Busy:
        print('Scheduler singleton already held', flush=True)
        sys.exit(73)
    except Exception:
        # Do not echo arbitrary environment/configuration/arguments.
        print('Scheduler launcher refused', flush=True)
        sys.exit(74)
