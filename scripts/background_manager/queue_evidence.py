"""Conservative raw RQ 2.6.1 queue metadata evidence, review only.

No RQ Job/Worker instantiation, cleanup, payload reads or deserialization.
This is NOT a producer fence, Redis snapshot, recovery policy, or capture
authorization. Caller must authenticate the dedicated endpoint/DB and hold
the maintenance lock and independent writer exclusion throughout capture.
Counts are blocking evidence occurrences, not unique job counts.
"""
import hashlib
import json

FIELDS = ('queued','started','deferred','scheduled','failed','unknown')
MAX_KEYS = 10000
MAX_MEMBERS = 50000
MAX_ATOM = 4096


def need(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def snapshot(client, queues, *, review_socket_secret=False):
    need(type(review_socket_secret) is bool, 'Explicit review metadata policy required')
    need(type(queues) is tuple and len(queues) == len(set(queues)) == 3
         and all(type(q) is str and q and len(q) <= 256 for q in queues),
         'Expected three exact queue names')
    qs = {q.encode() for q in queues}
    need(client.connection_pool.connection_kwargs.get('db',0) == 0,
         'Wrong Redis database')
    run_id = client.info('server')['run_id']
    need(not any(k.startswith('db') and k != 'db0' for k in client.info('keyspace')),
         'Unexpected Redis database')
    size = client.dbsize()
    need(size <= MAX_KEYS, 'Queue key budget exceeded')
    keys = set()
    cursor = 0
    for _ in range(500):
        cursor, part = client.scan(cursor=cursor,count=200)
        keys.update(part)
        need(len(keys) <= MAX_KEYS, 'Queue key budget exceeded')
        if cursor == 0:
            break
    else:
        raise RuntimeError('Incomplete queue scan')
    need(len(keys) == size, 'Queue keyspace changed')
    counts = dict.fromkeys(FIELDS,0)
    rows = []
    budget = MAX_MEMBERS
    finished_refs = set()
    result_refs = set()
    finished_jobs = set()
    valid_jobs = {}
    registered_queues = set()

    def atom(v):
        need(type(v) is bytes and len(v) <= MAX_ATOM, 'Unexpected queue metadata atom')
        return v.hex()

    def members(key, typ):
        nonlocal budget
        count = {b'list':client.llen,b'zset':client.zcard,b'set':client.scard}[typ](key)
        need(0 < count <= budget, 'Queue member budget or key drift')
        budget -= count
        if typ == b'list':
            values = [atom(v) for v in client.lrange(key,0,-1)]
        elif typ == b'zset':
            values = [(atom(v),str(score)) for v,score in client.zrange(key,0,-1,withscores=True)]
        else:
            values = sorted(atom(v) for v in client.smembers(key))
        need(len(values)==count, 'Queue membership changed')
        return values

    def meta(key, field):
        value = client.hget(key,field)
        return None if value is None else atom(value)

    exact = {}
    for q in qs:
        exact[b'rq:queue:'+q] = (b'list','queued')
        exact[b'rq:queue:'+q+b':intermediate'] = (b'list','started')
        for prefix,category in [(b'wip','started'),(b'deferred','deferred'),
                                (b'scheduled','scheduled'),(b'failed','failed'),
                                (b'canceled','failed'),(b'finished',None)]:
            exact[b'rq:'+prefix+b':'+q] = (b'zset',category)
        exact[b'rq:workers:'+q] = (b'set','started')
    exact[b'rq:workers'] = (b'set','started')

    for key in sorted(keys):
        row = [atom(key)]
        typ = client.type(key)
        need(typ != b'none', 'Queue key disappeared')
        row.append(atom(typ))
        if key in exact and typ == exact[key][0]:
            values = members(key,typ)
            row.append(values)
            category = exact[key][1]
            if category:
                counts[category] += len(values)
            else:
                finished_refs.update(v for v,_ in values)
        elif key == b'rq:queues' and typ == b'set':
            values = members(key,typ)
            registered_queues.update(bytes.fromhex(v) for v in values)
            row.append(values)
        elif key.startswith(b'rq:job:') and typ == b'hash':
            status = meta(key,'status')
            origin = meta(key,'origin')
            row.extend([status,origin])
            job_id = key[len(b'rq:job:'):]
            valid_jobs[atom(job_id)] = status
            if origin is None or bytes.fromhex(origin) not in qs:
                counts['unknown'] += 1
            elif status == b'finished'.hex():
                finished_jobs.add(atom(job_id))
            elif status in (b'queued'.hex(),b'started'.hex(),b'deferred'.hex(),b'scheduled'.hex()):
                counts[bytes.fromhex(status).decode()] += 1
            elif status in (b'failed'.hex(),b'stopped'.hex(),b'canceled'.hex()):
                counts['failed'] += 1
            else:
                counts['unknown'] += 1
        elif key.startswith(b'rq:results:') and typ == b'stream':
            # Do not inspect serialized result payloads. Orphan streams block.
            count = client.xlen(key)
            need(0 < count <= budget,'Result stream budget or drift')
            budget -= count
            row.append(count)
            result_refs.add(atom(key[len(b'rq:results:'):]))
        elif key.startswith(b'rq:worker:') and typ == b'hash':
            death = meta(key,'death')
            current = meta(key,'current_job')
            row.extend([death,current])
            if not death or current:
                counts['started'] += 1
        elif key.startswith(b'rq:execution:') or key.startswith(b'rq:executions:'):
            counts['started'] += 1
        elif key in {b'rq:clean_registries:'+q for q in qs} and typ == b'string':
            # Benign RQ registry maintenance lease, not job data.
            pass
        elif (review_socket_secret and key == b'socketio_auth_secret'
              and typ == b'string'):
            # Exact pinned Frappe realtime infrastructure metadata only.
            # Never read/hash the secret itself. Default callers still block.
            length,ttl=client.strlen(key),client.ttl(key)
            row.extend([length,ttl==-1])
            if length!=32 or ttl!=-1:
                counts['unknown'] += 1
        else:
            # Includes dependency sets, groups, suspension, scheduler locks,
            # intermediate first_seen markers, foreign queues and wrong types.
            counts['unknown'] += 1
        rows.append(row)
    counts['unknown'] += len(registered_queues - {b'rq:queue:'+q for q in qs})
    counts['unknown'] += len((finished_refs | result_refs) - finished_jobs)
    need(client.dbsize() == size and client.info('server')['run_id'] == run_id
         and not any(k.startswith('db') and k != 'db0' for k in client.info('keyspace')),
         'Queue endpoint or keyspace changed')
    fingerprint = hashlib.sha256(json.dumps([run_id,rows],separators=(',',':')).encode()).hexdigest()
    return counts, fingerprint


def stable_evidence(client, queues, *, review_socket_secret=False):
    first = snapshot(client,queues,review_socket_secret=review_socket_secret)
    second = snapshot(client,queues,review_socket_secret=review_socket_secret)
    need(first == second,'Queue metadata changed between observations')
    return second
