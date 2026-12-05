"""Pure command planner for separate Phase 1 data services. Never executes commands.
No credentials, Docker access, filesystem access, or live authorization.
"""
from pathlib import PurePosixPath

PREFIX = 'ccpc_phase1_20261203'
NETWORK = PREFIX + '_data'
DB_IMAGE = 'sha256:efb4959ef2c835cd735dbc388eb9ad6aab0c78dd64febcd51bc17481111890c4'
REDIS_IMAGE = 'sha256:2cc044fc5a07c9b701f8f1255a309ae9ad7856e694ac03513bf3648c01e40763'
VOLUMES = tuple(PREFIX + '_' + x for x in ('db-data', 'redis-queue-data', 'sites', 'logs'))
LABEL = 'ccpc.release=phase1-20261203'


def plan(root_secret_path):
    """Return argv only; caller must separately validate fresh resources and secret file."""
    p = PurePosixPath(root_secret_path)
    if (not p.is_absolute() or '..' in p.parts or p.name != 'mariadb-root-password'
            or p.parent.parent != PurePosixPath('/var/lib/ccpc-phase1-private')
            or not p.parent.name.startswith('run-') or ',' in str(p) or '\n' in str(p)):
        raise ValueError('Require private run-specific secret path')
    commands = [('docker', 'network', 'create', '--internal', '--driver', 'bridge', '--label', LABEL, NETWORK)]
    commands += [('docker', 'volume', 'create', '--label', LABEL, v) for v in VOLUMES]
    def service(name, alias, image, options, args):
        return ('docker', 'create', '--pull=never', '--restart', 'no', '--label', LABEL,
                '--name', PREFIX + '-' + name, '--network', NETWORK, '--network-alias', alias,
                *options, image, *args)
    commands.append(service('db', 'phase1-db', DB_IMAGE, (
        '--mount', 'type=volume,src=' + VOLUMES[0] + ',dst=/var/lib/mysql,volume-nocopy',
        '--mount', 'type=bind,src=' + str(p) + ',dst=/run/secrets/mariadb-root-password,readonly',
        '--env', 'MARIADB_ROOT_PASSWORD_FILE=/run/secrets/mariadb-root-password',
        '--env', 'MARIADB_ROOT_HOST=localhost',
    ), ('--event-scheduler=OFF',)))
    commands.append(service('redis-cache', 'phase1-cache', REDIS_IMAGE, (
        '--tmpfs', '/data:rw,nosuid,nodev',
    ), ('redis-server', '--port', '6379', '--appendonly', 'no', '--save', '')))
    commands.append(service('redis-queue', 'phase1-queue', REDIS_IMAGE, (
        '--mount', 'type=volume,src=' + VOLUMES[1] + ',dst=/data,volume-nocopy',
    ), ('redis-server', '--port', '6379', '--appendonly', 'yes')))
    return tuple(commands)


def self_test():
    commands = plan('/var/lib/ccpc-phase1-private/run-synthetic/mariadb-root-password')
    assert len(commands) == 8 and '--internal' in commands[0]
    assert tuple(c[-1] for c in commands[1:5]) == VOLUMES
    for c in commands[5:]:
        assert c[1] == 'create' and c[c.index('--network') + 1] == NETWORK
        assert '--pull=never' in c and not any(x in c for x in ('--publish', '-p', '--privileged'))
        assert not any('ccpc_prod_erpnext' in x for x in c)
    assert commands[5][-1] == '--event-scheduler=OFF'
    assert commands[6][-4:] == ('--appendonly', 'no', '--save', '')
    assert commands[7][-2:] == ('--appendonly', 'yes')
    for path in ('/tmp/mariadb-root-password', 'relative', '/var/lib/ccpc-phase1-private/run-a/../mariadb-root-password', '/var/lib/ccpc-phase1-private/run-a,x/mariadb-root-password'):
        try:
            plan(path)
        except ValueError:
            continue
        raise AssertionError('Unsafe secret path accepted')
    print('PASS: 8 command structures and 4 invalid path cases; no Docker operations')


if __name__ == '__main__':
    self_test()
