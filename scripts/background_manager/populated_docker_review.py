"""Hosted populated Docker runtime review, only the disposable CI site.

The native fixture must have completed first. Use its isolated service IDs
and copy only the synthetic site to a private runner directory. No Docker
socket, host network, live application data or secrets inside the app image.
Nine-service synthetic topology review; not a production capture adapter.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import secrets
import select
import subprocess
import time
import uuid

import frappe
from frappe.core.doctype.data_import.data_import import form_start_import
from frappe.utils.background_jobs import get_queue,create_job_id,enqueue
from frappe.utils.scheduler import toggle_scheduler,is_scheduler_inactive

import contract as c
import locked_enrollment as l
from scheduler_runtime_review import snapshot,rooted_executable
from queue_evidence import stable_evidence, FIELDS
from frappe_fixture import guard,require,until,queue_ids,installation_inventory,SITE,UOMS,METHOD

NEW=('CI-CCPC-DOCKER-A','CI-CCPC-DOCKER-B')
EVENT='frappe.utils.nowdate'
INFLIGHT_EVENT='frappe.utils.now'


def docker(*args):
    return subprocess.check_output(['docker','--host','unix:///var/run/docker.sock',*args],
                                   text=True,timeout=30).strip()


def inspect(cid):
    require(c.hex64(cid),'Wrong container ID')
    objects=json.loads(docker('inspect','--type','container',cid))
    require(len(objects)==1 and objects[0]['Id']==cid,'Container identity differs')
    return objects[0]


def write_json(path,value):
    path.write_text(json.dumps(value,indent=2)+'\n')


def prepare_site(bench,root):
    sites=root/'sites'
    sites.mkdir(mode=0o700)
    src=bench/'sites'/SITE
    require(not src.is_symlink() and all(not p.is_symlink() for p in src.rglob('*')),
            'Unexpected synthetic site link')
    shutil.copytree(src,sites/SITE)
    for name in ('apps.txt','apps.json','common_site_config.json'):
        p=bench/'sites'/name
        if p.exists():
            require(p.is_file() and not p.is_symlink(),'Unexpected site metadata')
            shutil.copyfile(p,sites/name)
    cfg=sites/SITE/'site_config.json'
    value=json.loads(cfg.read_text())
    require(value['db_name']=='ci_ccpc_background' and value['db_host']=='127.0.0.1',
            'Wrong disposable database')
    value.update(db_host='db',db_port=3306)
    write_json(cfg,value)
    common=sites/'common_site_config.json'
    value=json.loads(common.read_text())
    from frappe.utils import get_bench_id
    # Native RQ queue names include the bench ID; a different container path
    # must not silently select a different logical queue namespace.
    value['bench_id']=get_bench_id()
    value.update(redis_cache='redis://cache:6379',redis_queue='redis://queue:6379',
                 redis_socketio='redis://queue:6379',scheduler_tick_interval=2,
                 background_process_niceness=0)
    write_json(common,value)
    for name in ('config','logs'):
        (root/name).mkdir(mode=0o700)
    for p in (sites,*sites.rglob('*'),root/'config',root/'logs'):
        os.chown(p,1000,1000)
    cfg.chmod(0o600)
    common.chmod(0o600)


def run():
    bench=guard()
    require(os.geteuid()==0,'Hosted root inspection required')
    root=Path(os.environ['RUNNER_TEMP']).resolve()/'ccpc-populated-docker'
    require(not root.exists(),'Prior fixture directory')
    root.mkdir(mode=0o700)
    image=os.environ['CCPC_POPULATED_IMAGE']
    require(image.startswith('sha256:') and c.hex64(image[7:]),'Wrong image pin')
    data={}
    for alias,key,port,host in (
            ('db','CCPC_CI_DB_ID','3306/tcp','3306'),
            ('cache','CCPC_CI_CACHE_ID','6379/tcp','13000'),
            ('queue','CCPC_CI_QUEUE_ID','6379/tcp','11001')):
        obj=inspect(os.environ[key])
        require(obj['State']['Running'] is True and not obj['State']['Paused']
                and obj['NetworkSettings']['Ports'][port]==[dict(HostIp='127.0.0.1',HostPort=host)],
                'Wrong hosted service endpoint')
        data[alias]=obj['Id']
    require(len(set(data.values()))==3,'Service identity collision')
    old=installation_inventory()
    conn=get_queue('default').connection
    evidence_queues=tuple(get_queue(q).name for q in ('short','default','long'))
    require(conn.connection_pool.connection_kwargs['port']==11001,
            'Wrong dedicated queue endpoint')
    queue_run_id=conn.info('server')['run_id']

    def diagnose_synthetic_queue():
        # CI-only diagnostics on the already verified disposable endpoint.
        # Never read job data, result payloads, arbitrary strings or credentials.
        require(conn.info('server')['run_id']==queue_run_id,
                'Dedicated Redis epoch changed before diagnostics')
        cursor=0
        seen=set()
        for _ in range(50):
            cursor, part=conn.scan(cursor=cursor,count=100)
            seen.update(part)
            require(len(seen)<=1000,'Synthetic diagnostic key budget exceeded')
            if cursor==0:
                break
        else:
            raise RuntimeError('Incomplete synthetic diagnostic scan')
        for key in sorted(seen):
            typ=conn.type(key)
            row=dict(key=key[:512].decode('ascii','backslashreplace'),
                     type=typ.decode('ascii'),ttl=conn.ttl(key))
            if key.startswith(b'rq:job:') and typ==b'hash':
                for field in ('status','origin'):
                    value=conn.hget(key,field)
                    row[field]=None if value is None else value[:512].decode('ascii','backslashreplace')
            elif key.startswith(b'rq:worker:') and typ==b'hash':
                row['death_present']=bool(conn.hget(key,'death'))
                row['current_job_present']=bool(conn.hget(key,'current_job'))
            elif key.startswith(b'rq:finished:') and typ==b'zset':
                count=conn.zcard(key)
                row['finished_count']=count
                row['finished_ids']=[v[:512].decode('ascii','backslashreplace')
                                     for v in conn.zrange(key,0,99)]
            elif key.startswith(b'rq:results:') and typ==b'stream':
                row['result_count']=conn.xlen(key)
                row['job_hash_exists']=bool(conn.exists(b'rq:job:'+key[len(b'rq:results:'):]))
            print('Synthetic Redis diagnostic: '+json.dumps(row,sort_keys=True),flush=True)
        require(conn.info('server')['run_id']==queue_run_id,
                'Dedicated Redis epoch changed during diagnostics')

    def queue_state(label, *, review_socket_secret=False):
        require(conn.info('server')['run_id']==queue_run_id,'Dedicated Redis epoch changed')
        require(evidence_queues==tuple(get_queue(q).name for q in ('short','default','long')),
                'Exact logical evidence queue names changed')
        counts,fingerprint=stable_evidence(conn,evidence_queues,review_socket_secret=review_socket_secret)
        require(set(counts)==set(FIELDS) and c.hex64(fingerprint),
                'Incomplete queue evidence')
        print('Queue evidence '+label+': '+json.dumps(counts,sort_keys=True)+
              '; metadata_sha256='+fingerprint,flush=True)
        return counts,fingerprint
    require(is_scheduler_inactive() and not conn.smembers('rq:workers')
            and not any(queue_ids().values())
            and all(frappe.db.exists('UOM',n) for n in UOMS)
            and not any(frappe.db.exists('UOM',n) for n in NEW),
            'Native predecessor not held or fixture reused')
    # Scheduled Job Type autoname is not necessarily its method string.
    prior_names=frappe.get_all('Scheduled Job Type',filters={'method':METHOD},pluck='name')
    require(len(prior_names)==1,'Prior native scheduled job identity ambiguous')
    prior_name=prior_names[0]
    previous=frappe.db.count('Scheduled Job Log',{'scheduled_job_type':prior_name})
    require(previous==1 and frappe.db.count('Scheduled Job Log',
            {'scheduled_job_type':prior_name,'status':'Complete'})==1,
            'Prior native scheduled execution missing or incomplete')
    frappe.db.sql("UPDATE `tabScheduled Job Type` SET stopped=1")
    require(not frappe.db.exists('Scheduled Job Type',{'method':EVENT}),'Fixture event exists')
    event=frappe.get_doc(dict(doctype='Scheduled Job Type',method=EVENT,
          frequency='Yearly',last_execution='2000-01-01 00:00:00',stopped=0,create_log=1)).insert()
    di=frappe.get_doc(dict(doctype='Data Import',reference_doctype='UOM',
                          import_type='Insert New Records',mute_emails=1)).insert()
    attachment=frappe.get_doc(dict(doctype='File',file_name='ccpc-ci-docker-uom.csv',
                  content=('UOM Name\n'+'\n'.join(NEW)+'\n').encode(),
                  is_private=1,attached_to_doctype='Data Import',attached_to_name=di.name)).insert()
    di.import_file=attachment.file_url
    di.save()
    frappe.db.commit()
    require(di.payload_count==2 and di.status=='Pending','Wrong Docker import preview')
    # Change only the disposable Administrator password; never export it or
    # pass it in Docker argv/env. Actual login will use a private stdin pipe.
    from frappe.utils.password import update_password
    password=secrets.token_urlsafe(32)
    update_password('Administrator',password)
    frappe.db.commit()
    # Do not admit a job until a container has proved access to the exact site.
    prepare_site(bench,root)
    # Copy one actual built Frappe asset from the exact native bench, not
    # the whole native asset tree (which contains app symlinks).
    asset_source=bench/'apps'/'frappe'/'frappe'/'public'/'dist'/'js'
    assets=sorted(asset_source.glob('desk.bundle.*.js'))
    require(len(assets)==1 and assets[0].is_file() and not assets[0].is_symlink()
            and assets[0].resolve().parent==asset_source.resolve(),
            'Ambiguous built Frappe desk asset')
    asset=assets[0]
    require(0<asset.stat().st_size<=4*1024*1024,'Unexpected asset size')
    asset_dir=root/'sites'/'assets'/'frappe'/'dist'/'js'
    asset_dir.mkdir(parents=True)
    asset_copy=asset_dir/asset.name
    shutil.copyfile(asset,asset_copy)
    asset_hash=hashlib.sha256(asset_copy.read_bytes()).hexdigest()
    require(asset_hash==hashlib.sha256(asset.read_bytes()).hexdigest(),'Copied asset differs')
    for path in (root/'sites'/'assets',*(root/'sites'/'assets').rglob('*')):
        os.chown(path,1000,1000)
        path.chmod(0o755 if path.is_dir() else 0o444)
    frontend_image=os.environ['CCPC_FRONTEND_IMAGE']
    require(frontend_image.startswith('sha256:') and c.hex64(frontend_image[7:]),
            'Wrong frontend image pin')
    repo=Path(__file__).resolve().parents[2]
    nginx_root=root/'nginx'
    nginx_root.mkdir(mode=0o755)
    template=(repo/'resources/core/nginx/nginx-template.conf').read_text()
    values={'BACKEND':'backend:8000','SOCKETIO':'websocket:9000',
            'FRAPPE_SITE_NAME_HEADER':SITE,'UPSTREAM_REAL_IP_ADDRESS':'127.0.0.1',
            'UPSTREAM_REAL_IP_HEADER':'X-Forwarded-For','UPSTREAM_REAL_IP_RECURSIVE':'off',
            'PROXY_READ_TIMEOUT':'30','CLIENT_MAX_BODY_SIZE':'10m'}
    for key,value in values.items():
        require('${'+key+'}' in template,'Expected nginx placeholder absent')
        template=template.replace('${'+key+'}',value)
    require('${' not in template,'Unresolved nginx template placeholder')
    # Native realtime uses the proxy-rewritten Origin for its HTTP callback.
    # Add port 80 only to this disposable, unexposed nginx configuration.
    require(template.count('listen 8080;')==1,'Unexpected fixture listener')
    template=template.replace('listen 8080;','listen 8080;\n\tlisten 80;')
    (nginx_root/'site.conf').write_text(template)
    shutil.copyfile(repo/'resources/core/nginx/security_headers.conf',nginx_root/'security_headers.conf')
    (nginx_root/'nginx.conf').write_text("""worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr notice;
events { worker_connections 128; }
http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    access_log /dev/stdout;
    client_body_temp_path /tmp/client;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    include /etc/nginx/conf.d/default.conf;
}
""")
    for path in nginx_root.iterdir():
        path.chmod(0o444)
    bundle=root/'lock'
    bundle.mkdir(mode=0o755)
    bundle.chmod(0o755)
    src=Path(__file__).resolve().parent
    for name,raw in [('scheduler.lock',b''),('launcher.py',(src/'scheduler_lock.py').read_bytes()+
                    (src/'scheduler_cooperative_tail.py').read_bytes())]:
        p=bundle/name
        with p.open('xb') as out: out.write(raw)
        p.chmod(0o444)
    lock=l.read_host_lock(bundle)
    prefix='ccpc-runtime-ci-'+uuid.uuid4().hex
    net=docker('network','create','--internal','--driver','bridge',prefix)
    require(c.hex64(net),'Wrong fixture network ID')
    attached=[]
    ids=[]
    profiles={}
    def network():
        obj=json.loads(docker('network','inspect',net))[0]
        require(obj['Id']==net and obj['Internal'] is True and obj['Driver']=='bridge',
                'Wrong internal network')
        return set(obj['Containers'] or {})
    def launch(role,command=None):
        args=['create','--name',prefix+'-'+role,'--hostname',role,
              '--label','ccpc.review=scheduler-runtime','--network',net,
              '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
              '--user','1000:1000','--workdir',c.BENCH if command is None else c.BENCH+'/sites',
              '--tmpfs','/tmp:rw,nosuid,nodev,noexec,uid=1000,gid=1000,mode=0700']
        selected_image=image
        if role=='frontend':
            require(command==['nginx'],'Wrong frontend fixture command')
            selected_image=frontend_image
            # Never mount site configs or credentials into nginx. Read-only
            # static and private file directories support protected routing.
            for part in ('assets',SITE+'/public',SITE+'/private'):
                source=root/'sites'/part
                require(source.is_dir() and not source.is_symlink(),'Wrong frontend mount source')
                args+=['--mount',f'type=bind,src={source},dst={c.BENCH}/sites/{part},readonly']
            for name,dest in (('nginx.conf','/etc/nginx/nginx.conf'),
                              ('site.conf','/etc/nginx/conf.d/default.conf'),
                              ('security_headers.conf','/etc/nginx/snippets/security_headers.conf')):
                args+=['--mount',f'type=bind,src={nginx_root/name},dst={dest},readonly']
            args+=['--network-alias','frontend','--network-alias',SITE,
                   '--sysctl','net.ipv4.ip_unprivileged_port_start=0',
                   '--entrypoint','/usr/sbin/nginx',
                   selected_image,'-g','daemon off;']
        else:
            for name in ('sites','config','logs'):
                args+=['--mount',f'type=bind,src={root/name},dst={c.BENCH}/{name}']
        if role=='frontend':
            pass
        elif role=='backend':
            require(command==['http'],'Wrong backend fixture command')
            args+=['--network-alias','backend','--entrypoint',c.BENCH+'/env/bin/gunicorn',
                   image,'--bind','0.0.0.0:8000','--workers','1','--threads','2',
                   '--timeout','30','--graceful-timeout','15','--worker-tmp-dir','/tmp',
                   'frappe.app:application']
        elif role=='websocket':
            require(command==['realtime'],'Wrong realtime fixture command')
            # Docker's init forwards TERM to the actual Node child rather
            # than depending on default signal disposition in namespace PID1.
            args+=['--init','--network-alias','websocket','--entrypoint','/usr/local/bin/node',
                   image,c.BENCH+'/apps/frappe/socketio.js']
        elif command is None:
            args+=['--mount',f'type=bind,src={bundle},dst={l.DEST},readonly',
                   image,*map(str,lock['directory']+lock['file'])]
        else:
            args+=['--entrypoint',l.PYTHON,image,'-I','-B','-m','frappe.utils.bench_helper','frappe',*command]
        cid=docker(*args)
        require(c.hex64(cid),'Wrong new fixture ID')
        ids.append(cid)
        docker('start',cid)
        obj=inspect(cid)
        require(obj['Image']==selected_image and obj['Config']['User']=='1000:1000'
                and obj['State']['Running'] and not obj['HostConfig']['PortBindings'],
                'New fixture identity mismatch')
        require(bool(obj['HostConfig'].get('Init'))==(role=='websocket'),
                'Unexpected fixture init wrapper')
        profiles[cid]=c.profile(obj)
        return cid
    def realtime_process(cid):
        obj=inspect(cid)
        require(obj['State']['Running'] and not obj['State']['Paused']
                and obj['HostConfig']['Init'] is True
                and c.profile(obj)==profiles[cid], 'Realtime init identity differs')
        pid=obj['State']['Pid']
        require(type(pid) is int and pid>1,'Invalid realtime init host PID')
        init=Path('/proc')/str(pid)
        def fields(proc):
            return dict(x.split(':',1) for x in (proc/'status').read_text().splitlines() if ':' in x)
        require(fields(init)['NSpid'].split()[-1]=='1','Realtime init not namespace PID1')
        args=(init/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')
        expected=[b'/usr/local/bin/node',(c.BENCH+'/apps/frappe/socketio.js').encode()]
        require(len(args)==4 and Path(os.fsdecode(args[0])).name=='docker-init'
                and args[1:]==[b'--']+expected,'Unexpected init command')
        children=(init/'task'/str(pid)/'children').read_text().split()
        require(len(children)==1 and children[0].isdigit(),'Unexpected realtime child set')
        child=Path('/proc')/children[0]
        meta=fields(child)
        require(meta['PPid'].strip()==str(pid) and meta['NSpid'].split()[-1]!='1'
                and meta['Uid'].split()==['1000']*4 and meta['Gid'].split()==['1000']*4
                and (child/'cmdline').read_bytes().rstrip(b'\0').split(b'\0')==expected,
                'Actual Node child command or identity differs')
        st=rooted_executable(child/'root','/usr/local/bin/node')
        exe=(child/'exe').stat()
        require((st.st_dev,st.st_ino)==(exe.st_dev,exe.st_ino),'Realtime Node executable differs')
        ticks=int((child/'stat').read_text().rsplit(')',1)[1].split()[19])
        require(ticks>0 and inspect(cid)['State']['Pid']==pid,'Realtime process changed during observation')
        return (pid,int(children[0]),ticks,obj['State']['StartedAt'],obj['RestartCount'])
    def stop(cid):
        obj=inspect(cid)
        require(obj['State']['Running'] and c.profile(obj)==profiles[cid],'Stop identity drift')
        docker('kill','--signal=TERM',cid)
        require(docker('wait',cid)=='0','Fixture did not exit cleanly')
        obj=inspect(cid)
        require(not obj['State']['Running'] and not obj['State']['OOMKilled']
                and obj['State']['ExitCode']==0,'Clean stop not observed')
    def warm_stop(cid,key,queue):
        # Only the synthetic CI producer below is admitted; no live-site adapter.
        require(is_scheduler_inactive() and not any(queue_ids().values()),
                'Unexpected producer or pending job before warm stop')
        before=inspect(cid)
        require(before['State']['Running'] and c.profile(before)==profiles[cid]
                and conn.sismember('rq:workers',key)
                and conn.hget(key,'pid')==b'1' and conn.hget(key,'state')==b'idle'
                and not conn.hexists(key,'shutdown_requested_date'),
                'Wrong warm-stop worker identity or state')
        epoch=before['State']['StartedAt']
        restart=before['RestartCount']
        name=get_queue(queue).name
        local_id='ccpc-ci-warm-drain-'+queue
        jid=create_job_id(local_id)
        job_key='rq:job:'+jid
        require(not conn.exists(job_key),'Prior synthetic warm-drain job')
        started=time.monotonic()
        job=enqueue('frappe.utils.background_jobs.test_job',queue=queue,
                    job_id=local_id,timeout=45,s=12)
        require(job.id==jid,'Wrong synthetic job identity')
        def busy():
            obj=inspect(cid)
            require(obj['State']['Running'] and obj['State']['StartedAt']==epoch
                    and obj['RestartCount']==restart and c.profile(obj)==profiles[cid],
                    'Warm-stop container epoch or profile changed')
            return (conn.hget(job_key,'status')==b'started'
                    and conn.hget(job_key,'origin')==name.encode()
                    and conn.hget(key,'state')==b'busy'
                    and conn.hget(key,'current_job')==jid.encode()
                    and conn.sismember('rq:workers',key)
                    and conn.zcard('rq:wip:'+name)==1)
        until(busy,'Exact synthetic job did not become busy',timeout=10)
        require(not conn.hexists(key,'shutdown_requested_date'),
                'Prior shutdown request exists; no second TERM')
        docker('kill','--signal=TERM',cid)  # single warm signal; never retry
        until(lambda:conn.hexists(key,'shutdown_requested_date'),
              'Busy worker did not acknowledge warm shutdown',timeout=5)
        time.sleep(1)
        require(busy(),'Worker did not remain busy after warm acknowledgement')
        require(docker('wait',cid)=='0','Warm worker did not exit cleanly')
        after=inspect(cid)
        require(not after['State']['Running'] and not after['State']['OOMKilled']
                and after['State']['ExitCode']==0 and after['State']['StartedAt']==epoch
                and after['RestartCount']==restart and c.profile(after)==profiles[cid],
                'Warm worker final identity or exit differs')
        require(time.monotonic()-started>=12 and conn.hget(job_key,'status')==b'finished'
                and conn.zscore('rq:finished:'+name,jid) is not None
                and conn.zcard('rq:wip:'+name)==0
                and not conn.sismember('rq:workers',key)
                and conn.hexists(key,'death') and not conn.hget(key,'current_job')
                and not any(queue_ids().values()),
                'Warm job completion, registry or worker evidence unresolved')
        print('PASS: actual Docker '+queue+' worker busy, single TERM acknowledged, '+
              'job continued and finished, same-epoch exit0, no pending execution',flush=True)
    def registered():
        keys=conn.smembers('rq:workers')
        return {conn.hget(k,'hostname'):k for k in keys}
    try:
        require(not network(),'New network not empty')
        for alias,cid in data.items():
            docker('network','connect','--alias',alias,net,cid)
            attached.append(cid)
        require(network()==set(data.values()),'Unexpected data network members')
        # Short-lived, read-only DB/queue identity probe; no worker or job
        # execution. The app uses its ordinary site-scoped account, not root.
        probe_code=(
            "import frappe; from frappe.utils.background_jobs import get_queue; "
            "frappe.init(site='ci-ccpc-background.localhost',sites_path='.'); "
            "frappe.connect(); "
            "assert frappe.db.sql('SELECT DATABASE()')[0][0]=='ci_ccpc_background'; "
            "assert set(frappe.get_installed_apps())=={'frappe','erpnext'}; "
            "assert get_queue('default').connection.ping(); "
            "print('QUEUE='+get_queue('default').name); frappe.destroy()")
        proof=docker('run','--rm','--name',prefix+'-preflight','--network',net,
              '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
              '--user','1000:1000','--workdir',c.BENCH+'/sites',
              '--tmpfs','/tmp:rw,nosuid,nodev,noexec,uid=1000,gid=1000,mode=0700',
              '--mount',f'type=bind,src={root/"sites"},dst={c.BENCH}/sites',
              '--mount',f'type=bind,src={root/"logs"},dst={c.BENCH}/logs',
              '--entrypoint',l.PYTHON,image,'-I','-B','-c',probe_code)
        require(proof.splitlines()[-1]=='QUEUE='+get_queue('default').name
                and network()==set(data.values()),'Container site or queue identity differs')
        print('PASS: populated Docker ordinary site account, exact database and logical queue preflight',flush=True)
        toggle_scheduler(True)
        frappe.db.commit()
        frappe.clear_cache(doctype='System Settings')
        require(form_start_import(di.name) is True,'Docker import did not enqueue')
        frappe.db.commit()
        jid=create_job_id('data_import||'+di.name)
        require(queue_ids()=={'short':[],'default':[jid],'long':[]},'Unexpected import queue')
        require(form_start_import(di.name) is False,'Duplicate Docker import accepted')
        require(queue_ids()['default']==[jid],'Duplicate import queue changed')
        pending=queue_state('before-workers')
        require(pending[0]['queued']>=1,'Actual queued import missing from conservative evidence')
        require(not any(pending[0][k] for k in ('started','deferred','scheduled','failed','unknown')),
                'Unexpected unresolved queue state before workers; preserve')
        short=launch('short-worker',['worker','--queue','short,default'])
        long=launch('long-worker',['worker','--queue','long,default,short'])
        until(lambda: set(registered())=={b'short-worker',b'long-worker'}
              and all(conn.hget(k,'pid')==b'1' for k in registered().values()),
              'Exact Docker worker registration missing')
        keys=registered()
        for name,routing_queues in [(b'short-worker',('short','default')),
                            (b'long-worker',('long','default','short'))]:
            expected=','.join(get_queue(q).name for q in routing_queues).encode()
            require(conn.hget(keys[name],'queues')==expected,'Worker queue routing differs')
        until(lambda: frappe.db.get_value('Data Import',di.name,'status')=='Success',
              'Docker native import failed')
        require(all(frappe.db.get_value('UOM',n,'uom_name')==n for n in NEW),
                'Missing actual Docker imported UOM rows')
        logs=frappe.get_all('Data Import Log',filters={'data_import':di.name},fields=['success','docname'])
        require(len(logs)==2 and all(x.success for x in logs)
                and {x.docname for x in logs}==set(NEW),'Wrong Docker import logs')
        # Native user creation runs its ordinary after-commit Contact jobs.
        # Workers are already available; no bypass of hooks, role validation
        # or queued operations. The addresses are reserved synthetic identities.
        names=('ci-realtime-a@example.com','ci-realtime-b@example.com')
        require(not any(frappe.db.exists('User',name) for name in names)
                and frappe.db.get_value('Role','Stock User','desk_access')==1,
                'Unexpected named-user baseline or missing Stock User role')
        email_count=frappe.db.count('Email Queue')
        named_accounts={}
        for index,name in enumerate(names):
            account=frappe.get_doc(dict(doctype='User',email=name,
                first_name='CI Realtime '+str(index+1),enabled=1,
                user_type='System User',send_welcome_email=0,
                roles=[dict(role='Stock User')])).insert()
            require(account.name==name and account.user_type=='System User'
                    and 'Stock User' in frappe.get_roles(name)
                    and 'System Manager' not in frappe.get_roles(name),
                    'Unexpected native named-user role')
            named_accounts[name]=secrets.token_urlsafe(32)
            update_password(name,named_accounts[name])
        frappe.db.commit()
        until(lambda: all(frappe.db.exists('Contact',{'user':name}) for name in names)
              and not any(queue_ids().values()) and registered()==keys
              and all(conn.hget(k,'state')==b'idle' for k in keys.values()),
              'Native named-user Contact jobs not completed')
        require(frappe.db.count('Email Queue')==email_count,
                'Unexpected synthetic user email queue change')
        print('PASS: two native non-administrator Stock User identities and their queued Contact jobs; no email queue growth',flush=True)
        backend=launch('backend',['http'])
        subscribers=conn.pubsub_numsub('events')[0][1]
        require(subscribers==0,'Unexpected prior realtime subscriber')
        websocket=launch('websocket',['realtime'])
        until(lambda:conn.pubsub_numsub('events')[0][1]==subscribers+1,
              'Actual realtime Redis subscription missing',timeout=15)
        frontend=launch('frontend',['nginx'])
        scheduler=launch('scheduler')
        def locked():
            try:
                return snapshot(scheduler,profiles[scheduler],lock,cooperative=True)
            except (RuntimeError,OSError,ValueError):
                return None
        until(locked,'Actual populated Docker scheduler dual lock unavailable')
        proof=locked()
        require(proof and network()==set(data.values())|{short,long,scheduler,backend,websocket,frontend},
                'Unexpected nine-service network membership')
        # Separate network client, no site mount, no credentials or published
        # application ports. Use only the synthetic site's known private File.
        require(di.import_file.startswith('/private/files/'),'Unexpected private fixture URL')
        backend_probe='''import http.client,json,sys,time
site,path=sys.argv[1:]
assert site=='ci-ccpc-background.localhost' and path.startswith('/private/files/')
headers={'Host':site,'X-Frappe-Site-Name':site,'Accept':'application/json'}
def get(path):
    conn=http.client.HTTPConnection('backend',8000,timeout=3)
    try:
        conn.request('GET',path,headers=headers)
        resp=conn.getresponse()
        body=resp.read(65537)
        assert len(body)<=65536,'Unexpected synthetic response size'
        return resp.status,body
    finally:
        conn.close()
deadline=time.monotonic()+20
while True:
    try:
        code,body=get('/api/method/frappe.ping')
        break
    except (OSError,http.client.HTTPException):
        if time.monotonic()>=deadline: raise
        time.sleep(.2)
assert code==200 and json.loads(body)=={'message':'pong'}, 'Backend ping failed'
code,body=get(path)
assert code==403 and b'CI-CCPC-DOCKER-A' not in body and b'CI-CCPC-DOCKER-B' not in body, 'Guest private file denial failed'
print('HTTP-PING-AND-PRIVATE-FILE-DENIAL',flush=True)
'''
        reply=docker('run','--rm','--name',prefix+'-backend-probe','--network',net,
                     '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                     '--user','1000:1000','--entrypoint',l.PYTHON,image,'-I','-B','-c',backend_probe,
                     SITE,di.import_file)
        require(reply=='HTTP-PING-AND-PRIVATE-FILE-DENIAL' and
                network()==set(data.values())|{short,long,scheduler,backend,websocket,frontend},
                'Backend HTTP or nine-service topology evidence differs')
        require(c.profile(inspect(backend))==profiles[backend],'Backend identity changed')
        print('PASS: nine concurrent actual Docker services; Gunicorn Frappe ping and guest private File denial',flush=True)
        # Real WebSocket transport and dynamic site namespace middleware.
        # No login, socket secret creation, room join or queue payload read.
        realtime_probe="""const {io}=require('/home/frappe/frappe-bench/apps/frappe/node_modules/socket.io-client');
const site=process.argv[1];
if(site!=='ci-ccpc-background.localhost') process.exit(2);
const socket=io('http://websocket:9000/'+site,{
    transports:['websocket'],reconnection:false,timeout:5000,autoConnect:false,
    extraHeaders:{Host:site,Origin:'http://'+site,'X-Frappe-Site-Name':site}
});
let transport=false;
const timer=setTimeout(()=>{socket.close();process.exit(3)},8000);
socket.io.on('open',()=>{transport=socket.io.engine.transport.name==='websocket'});
socket.on('connect',()=>{socket.close();process.exit(4)});
socket.on('connect_error',err=>{
    const ok=transport && err.message==='Missing cookie and authorization header. Either one needed for authentication.';
    clearTimeout(timer);socket.close();
    if(!ok){console.error('Unexpected namespace error: '+err.message);process.exit(5)}
    console.log('WEBSOCKET-TRANSPORT-AND-NAMESPACE-DENIAL');
});
socket.connect();
"""
        reply=docker('run','--rm','--name',prefix+'-realtime-probe','--network',net,
                     '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                     '--user','1000:1000','--entrypoint','/usr/local/bin/node',image,
                     '-e',realtime_probe,SITE)
        require(reply=='WEBSOCKET-TRANSPORT-AND-NAMESPACE-DENIAL'
                and conn.pubsub_numsub('events')[0][1]==subscribers+1
                and network()==set(data.values())|{short,long,scheduler,backend,websocket,frontend}
                and c.profile(inspect(websocket))==profiles[websocket],
                'Actual realtime transport, subscriber or identity evidence differs')
        # Probe the repository nginx template over real HTTP. The proxy
        # must supply its own exact site header and keep private routes closed.
        proxy_probe="""import hashlib,http.client,json,sys,time
site,path,asset,expected=sys.argv[1:]
assert site=='ci-ccpc-background.localhost'
headers={'Host':site,'X-Frappe-Site-Name':'wrong-ci-site.localhost','Accept':'application/json'}
def get(path):
    c=http.client.HTTPConnection('frontend',8080,timeout=4)
    try:
        c.request('GET',path,headers=headers)
        r=c.getresponse()
        data=r.read(4*1024*1024+1)
        assert len(data)<=4*1024*1024
        return r.status,data,r.getheader('X-Content-Type-Options')
    finally:
        c.close()
deadline=time.monotonic()+15
while True:
    try:
        code,data,header=get('/api/method/frappe.ping')
        if code!=502: break
    except (OSError,http.client.HTTPException):
        if time.monotonic()>=deadline: raise
    if time.monotonic()>=deadline: raise RuntimeError('Frontend readiness timeout')
    time.sleep(.2)
assert code==200 and json.loads(data)=={'message':'pong'} and header=='nosniff','Proxy ping/site/header failed'
code,data,header=get('/assets/frappe/dist/js/'+asset)
assert code==200 and hashlib.sha256(data).hexdigest()==expected and header=='nosniff','Built asset differs'
code,data,_=get(path)
assert code==403 and b'CI-CCPC-DOCKER-A' not in data and b'CI-CCPC-DOCKER-B' not in data,'Guest file denial failed'
code,data,_=get('/protected'+path)
assert code==404 and b'CI-CCPC-DOCKER-A' not in data and b'CI-CCPC-DOCKER-B' not in data,'Internal path exposed'
print('NGINX-PROXY-STATIC-PROTECTED-PASS',flush=True)
"""
        reply=docker('run','--rm','--name',prefix+'-frontend-probe','--network',net,
                     '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                     '--user','1000:1000','--entrypoint',l.PYTHON,image,'-I','-B','-c',proxy_probe,
                     SITE,di.import_file,asset.name,asset_hash)
        require(reply=='NGINX-PROXY-STATIC-PROTECTED-PASS','Frontend HTTP evidence differs')
        # Same real transport and middleware denial, now THROUGH nginx.
        proxy_realtime=realtime_probe.replace('http://websocket:9000/','http://frontend:8080/')
        require(proxy_realtime!=realtime_probe,'Proxy transport target not substituted')
        reply=docker('run','--rm','--name',prefix+'-frontend-realtime-probe','--network',net,
                     '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                     '--user','1000:1000','--entrypoint','/usr/local/bin/node',image,
                     '-e',proxy_realtime,SITE)
        require(reply=='WEBSOCKET-TRANSPORT-AND-NAMESPACE-DENIAL'
                and network()==set(data.values())|{short,long,scheduler,backend,websocket,frontend}
                and c.profile(inspect(frontend))==profiles[frontend],
                'Frontend realtime or nine-service membership evidence differs')
        print('PASS: actual nginx repository template HTTP routing, exact built asset, guest/private/internal denial and WebSocket upgrade',flush=True)
        # Authenticate through real nginx, native login and Node callback.
        # The native persistent socket secret is infrastructure metadata, not
        # a queue job; do not read/log it or delete it to obtain a green gate.
        require(not conn.exists('socketio_auth_secret'),'Unexpected prior socket secret')
        from frappe.realtime import get_socketio_secret,publish_realtime
        get_socketio_secret()
        require(conn.type('socketio_auth_secret')==b'string'
                and conn.strlen('socketio_auth_secret')==32
                and conn.ttl('socketio_auth_secret')==-1,'Native socket metadata differs')
        authenticated_probe="""const {io}=require('/home/frappe/frappe-bench/apps/frappe/node_modules/socket.io-client');
const readline=require('node:readline');
const assert=require('node:assert/strict');
const site=process.argv[1],base='http://'+site;
let stage='input';
const clients=[];
const deadline=setTimeout(()=>{console.error('Realtime probe timeout: '+stage);process.exit(3)},35000);
async function request(path,options={}){
    return fetch(base+path,{...options,signal:AbortSignal.timeout(5000)});
}
async function login(user,password){
    stage='login';
    const res=await request('/api/method/login',{
        method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},
        body:new URLSearchParams({usr:user,pwd:password})});
    assert.equal(res.status,200);
    const sid=res.headers.getSetCookie().find(x=>x.startsWith('sid='));
    assert(sid && !sid.startsWith('sid=Guest;'));
    const cookie=sid.split(';',1)[0];
    stage='identity';
    const identity=await request('/api/method/frappe.auth.get_logged_user',{headers:{Cookie:cookie}});
    assert.equal(identity.status,200);
    assert.equal((await identity.json()).message,user);
    const socket=io(base+'/'+site,{
        transports:['websocket'],reconnection:false,timeout:5000,autoConnect:false,
        extraHeaders:{Host:site,Origin:base,Cookie:cookie}});
    const events=[];
    socket.on('ccpc_ci_realtime',message=>events.push(message));
    const entry={user,cookie,socket,events};
    clients.push(entry);
    return entry;
}
async function connect(entry){
    const {socket}=entry;
    await new Promise((resolve,reject)=>{
        socket.once('connect',resolve);
        socket.once('connect_error',()=>reject(new Error('namespace')));
        socket.connect();
    });
    assert.equal(socket.io.engine.transport.name,'websocket');
    await new Promise(resolve=>{socket.once('pong',resolve);socket.emit('ping')});
}
async function main(){
    assert.equal(site,'ci-ccpc-background.localhost');
    const {users,nonce}=JSON.parse(await new Promise(resolve=>{
        const input=readline.createInterface({input:process.stdin,terminal:false});
        input.once('line',line=>{input.close();resolve(line)});
    }));
    const ids=Object.keys(users);
    assert(ids.length===1 && ids[0]==='Administrator' ||
        ids.length===2 && ids[0]==='ci-realtime-a@example.com' && ids[1]==='ci-realtime-b@example.com');
    for(const user of ids) await login(user,users[user]);
    assert.equal(new Set(clients.map(c=>c.cookie)).size,ids.length);
    stage='socket-and-pong';
    await Promise.all(clients.map(connect));
    assert(clients.every(c=>c.socket.connected));
    stage='delivery';
    console.log('AUTHENTICATED-READY');
    const until=Date.now()+5000;
    while(clients.some(c=>c.events.length===0) && Date.now()<until)
        await new Promise(r=>setTimeout(r,25));
    await new Promise(r=>setTimeout(r,800));
    for(const {user,events,socket} of clients){
        assert(socket.connected);
        assert.deepEqual(events,[{nonce,recipient:user}]);
    }
    stage='disconnect';
    for(const {socket} of clients){socket.close();assert(!socket.connected);}
    stage='logout';
    for(const {cookie} of clients){
        const logout=await request('/api/method/logout',{method:'POST',headers:{Cookie:cookie}});
        assert.equal(logout.status,200);
    }
    stage='session-invalidated';
    for(const {cookie} of clients){
        const after=await request('/api/method/frappe.auth.get_logged_user',{headers:{Cookie:cookie}});
        assert([401,403].includes(after.status));
    }
    const health=await request('/api/method/frappe.ping');
    assert.equal(health.status,200);
    assert.equal((await health.json()).message,'pong');
    clearTimeout(deadline);
    console.log('AUTHENTICATED-DELIVERY-PASS');
}
main().catch(()=>{for(const {socket} of clients)socket.close();clearTimeout(deadline);
    console.error('Realtime probe failed: '+stage);process.exit(2)});
"""
        def verify_authenticated(accounts,tag):
            nonce=uuid.uuid4().hex
            probe_id=docker('create','-i','--name',prefix+'-authenticated-'+tag,'--network',net,
                            '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
                            '--user','1000:1000','--entrypoint','/usr/local/bin/node',image,
                            '-e',authenticated_probe,SITE)
            require(c.hex64(probe_id),'Wrong authenticated probe ID')
            ids.append(probe_id)
            proc=subprocess.Popen(['docker','--host','unix:///var/run/docker.sock','start','-ai',probe_id],
                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                  text=True)
            try:
                proc.stdin.write(json.dumps(dict(users=accounts,nonce=nonce))+'\n')
                proc.stdin.close()
                proc.stdin=None
                require(select.select([proc.stdout],[],[],22)[0],'Authenticated client readiness timeout')
                require(proc.stdout.readline().strip()=='AUTHENTICATED-READY',
                        'Authenticated clients did not establish identity and pong')
                publish_realtime('ccpc_ci_realtime',dict(nonce=nonce,recipient='unrelated'),
                                 user='ccpc-nonrecipient@example.invalid')
                for name in accounts:
                    publish_realtime('ccpc_ci_realtime',dict(nonce=nonce,recipient=name),user=name)
                output,errors=proc.communicate(timeout=20)
                require(proc.returncode==0 and output.strip()=='AUTHENTICATED-DELIVERY-PASS',
                        'Authenticated event delivery/disconnect/logout failed')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            require(inspect(probe_id)['State']['ExitCode']==0
                    and network()==set(data.values())|{short,long,scheduler,backend,websocket,frontend},
                    'Authenticated probe exit or topology differs')
            frappe.db.rollback()
            require(not frappe.db.count('Sessions',{'user':['in',list(accounts)]}),
                    'Native authenticated session remains after logout')
        verify_authenticated({'Administrator':password},'admin')
        print('PASS: native Administrator cookie login, internal realtime callback, WebSocket pong, exact user-room event, unrelated-room non-delivery, disconnect and logout',flush=True)
        verify_authenticated(named_accounts,'pair')
        require(frappe.db.count('Email Queue')==email_count,
                'Unexpected email queue change during authenticated probes')
        print('PASS: simultaneous authenticated non-admin Stock User sessions; exact bidirectional recipient isolation, unrelated-room non-delivery, native logout and DB session absence',flush=True)
        realtime_identity=realtime_process(websocket)
        print('PASS: actual Node24 Frappe realtime WebSocket transport, Redis subscription and unauthenticated namespace rejection; exact init and Node child verified',flush=True)
        until(lambda:frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':event.name,'status':'Complete'}),
              'Docker scheduled job did not complete')
        time.sleep(5)
        frappe.db.rollback()
        require(locked()==proof and frappe.db.count('Scheduled Job Log',{'scheduled_job_type':event.name})==1,
                'Docker scheduler identity or execution count changed')
        # Stop ingress first with nginx's documented graceful QUIT, not
        # a forced kill. Both authenticated probes disconnected and logged out.
        before_front=inspect(frontend)
        require(before_front['State']['Running'] and c.profile(before_front)==profiles[frontend],
                'Frontend stop identity drift')
        docker('kill','--signal=QUIT',frontend)
        require(docker('wait',frontend)=='0','Frontend did not exit cleanly')
        after_front=inspect(frontend)
        require(not after_front['State']['Running'] and not after_front['State']['OOMKilled']
                and after_front['State']['ExitCode']==0
                and after_front['State']['StartedAt']==before_front['State']['StartedAt']
                and after_front['RestartCount']==before_front['RestartCount']
                and c.profile(after_front)==profiles[frontend]
                and network()==set(data.values())|{short,long,scheduler,backend,websocket},
                'Frontend shutdown identity or endpoint differs')
        print('PASS: actual nginx QUIT exit0 and frontend endpoint removed before realtime/backend drain',flush=True)
        # The authenticated client disconnected before shutdown. The Node entry
        # point has no cooperative drain handler; init forwards TERM to Node.
        # Record its actual TERM exit,
        # not a fabricated graceful-shutdown receipt.
        require(realtime_process(websocket)==realtime_identity,'Realtime process changed before TERM')
        before=inspect(websocket)
        require(before['State']['Running'] and c.profile(before)==profiles[websocket],
                'Realtime stop identity drift')
        docker('kill','--signal=TERM',websocket)
        code=docker('wait',websocket)
        after=inspect(websocket)
        require(code in ('0','143') and after['State']['ExitCode']==int(code)
                and not after['State']['Running'] and not after['State']['OOMKilled']
                and after['State']['StartedAt']==before['State']['StartedAt']
                and after['RestartCount']==before['RestartCount']
                and c.profile(after)==profiles[websocket],
                'Realtime TERM exit identity differs')
        until(lambda:conn.pubsub_numsub('events')[0][1]==subscribers,
              'Realtime subscription remains after stop',timeout=10)
        require(network()==set(data.values())|{short,long,scheduler,backend},
                'Realtime endpoint remains after stop')
        print('PASS: actual realtime TERM exit '+code+' and Redis subscriber removed; authenticated client disconnected earlier',flush=True)
        stop(backend)
        require(network()==set(data.values())|{short,long,scheduler},
                'Backend endpoint remains after stop')
        stop(scheduler)
        require(locked() is None,'Old scheduler evidence accepted after stop')
        # A second, distinct due job exercises the real native scheduling pass
        # while its SELECT is blocked by a separate disposable DB session.
        require(not frappe.db.exists('Scheduled Job Type',{'method':INFLIGHT_EVENT}),
                'In-flight scheduler fixture already exists')
        inflight=frappe.get_doc(dict(doctype='Scheduled Job Type',method=INFLIGHT_EVENT,
              frequency='Yearly',last_execution='2000-01-01 00:00:00',stopped=0,create_log=1)).insert()
        frappe.db.commit()
        inflight_jid=create_job_id(inflight.rq_job_id)
        require(not conn.exists('rq:job:'+inflight_jid),'Prior in-flight job exists')
        require(not any(queue_ids().values()),'Unexpected pending job before scheduler lock')
        # Separate site-scoped connection, not root. No changes to grants,
        # global DB settings, native source or launcher. Close releases lock.
        blocker=frappe.db.create_connection()
        try:
            blocker.autocommit(True)
            with blocker.cursor() as cursor:
                cursor.execute('SELECT DATABASE()')
                require(cursor.fetchone()[0]=='ci_ccpc_background','Wrong blocker DB')
                cursor.execute('SET SESSION lock_wait_timeout=5')
                cursor.execute('LOCK TABLES `tabScheduled Job Type` WRITE')
                try:
                    scheduler=launch('scheduler-inflight')
                    until(locked,'In-flight scheduler dual lock unavailable',timeout=10)
                    proof=locked()
                    obj=inspect(scheduler)
                    network_info=obj['NetworkSettings']['Networks']
                    require(len(network_info)==1,'Unexpected in-flight scheduler network')
                    address=next(iter(network_info.values()))['IPAddress']
                    require(address and network()==set(data.values())|{short,long,scheduler},
                            'In-flight scheduler network identity differs')
                    def blocked_query():
                        cursor.execute('SHOW FULL PROCESSLIST')
                        rows=[row for row in cursor.fetchall()
                              if row[2].rsplit(':',1)[0]==address
                              and row[3]=='ci_ccpc_background' and row[4]=='Query'
                              and row[6] in ('Waiting for table metadata lock','Waiting for table level lock')
                              and row[7] and row[7].lstrip().lower().startswith('select')
                              and 'tabScheduled Job Type' in row[7]]
                        require(len(rows)<=1,'Ambiguous scheduler blocked DB query')
                        return rows[0][0] if rows else None
                    until(blocked_query,'Actual scheduler SELECT did not block',timeout=12)
                    query_id=blocked_query()
                    require(query_id and locked()==proof and not conn.exists('rq:job:'+inflight_jid),
                            'In-flight scheduler evidence changed before TERM')
                    docker('kill','--signal=TERM',scheduler)
                    time.sleep(1)
                    require(blocked_query()==query_id and locked()==proof
                            and not conn.exists('rq:job:'+inflight_jid),
                            'Scheduler did not preserve active pass and both locks after TERM')
                    print('PASS: actual native scheduler SELECT blocked in MariaDB; single TERM preserves query and both locks',flush=True)
                finally:
                    cursor.execute('UNLOCK TABLES')
        finally:
            blocker.close()
        require(docker('wait',scheduler)=='0','In-flight scheduler did not exit cleanly')
        obj=inspect(scheduler)
        require(not obj['State']['Running'] and not obj['State']['OOMKilled']
                and obj['State']['ExitCode']==0 and obj['State']['StartedAt']==proof['started_at']
                and c.profile(obj)==profiles[scheduler] and locked() is None,
                'In-flight scheduler exit identity or stale lock evidence differs')
        # The permanent shared lock and native FileLock have different
        # lifecycles. FileLock 3.20.4 unlinks the native path on release.
        # Never require a persistent native inode or recreate the shared lock.
        require(l.read_host_lock(bundle)==lock,'Scheduler lock bundle drift after exit')
        native_path=root/'config'/'scheduler_process'
        require(not os.path.lexists(native_path),'Native lock path remains after exit')
        require(network()==set(data.values())|{short,long},'Unexpected scheduler network member')
        reacquire_code=(
            "import os,runpy,sys,stat,fcntl; from filelock import FileLock,__version__; "
            "assert __version__=='3.20.4', 'Unaudited native FileLock version'; "
            "assert os.getuid()==os.getgid()==1000 and os.getpid()==1; "
            "ns=runpy.run_path('/ccpc-scheduler/launcher.py',run_name='ccpc_lock_probe'); "
            "fd=ns['claim']('/ccpc-scheduler',tuple(map(int,sys.argv[1:5]))); "
            "p='/home/frappe/frappe-bench/config/scheduler_process'; "
            "assert not os.path.lexists(p); "
            "native=FileLock(p); native.acquire(timeout=0); "
            "st=os.stat(p,follow_symlinks=False); "
            "assert stat.S_ISREG(st.st_mode) and st.st_uid==1000 and st.st_nlink==1; "
            "other=os.open(p,os.O_RDONLY|os.O_NOFOLLOW); "
            "assert (os.fstat(other).st_dev,os.fstat(other).st_ino)==(st.st_dev,st.st_ino); "
            "exec('try:\\n fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)\\nexcept BlockingIOError:\\n pass\\nelse:\\n raise RuntimeError(\"Native contender unexpectedly acquired lock\")\\nfinally:\\n os.close(other)'); "
            "assert native.is_locked and (os.stat(p).st_dev,os.stat(p).st_ino)==(st.st_dev,st.st_ino); "
            "native.release(); assert not os.path.lexists(p); "
            "os.close(fd); print('EXACT-DUAL-LOCK-REACQUIRED',flush=True)")
        result=docker('run','--rm','--name',prefix+'-lock-reacquire','--network','none',
              '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
              '--user','1000:1000',
              '--mount',f'type=bind,src={bundle},dst={l.DEST},readonly',
              '--mount',f'type=bind,src={root/"config"},dst={c.BENCH}/config',
              '--entrypoint',l.PYTHON,image,'-I','-B','-c',reacquire_code,
              *map(str,lock['directory']+lock['file']))
        require(result=='EXACT-DUAL-LOCK-REACQUIRED' and l.read_host_lock(bundle)==lock
                and not os.path.lexists(native_path),'Independent dual lock reacquisition failed')
        until(lambda: frappe.db.exists('Scheduled Job Log',{'scheduled_job_type':inflight.name,'status':'Complete'})
              and conn.hget('rq:job:'+inflight_jid,'status')==b'finished',
              'Admitted in-flight scheduling pass did not finish its job')
        require(frappe.db.count('Scheduled Job Log',{'scheduled_job_type':inflight.name})==1,
                'In-flight scheduler job repeated')
        print('PASS: actual admitted scheduler pass finished after DB release; one job completed, exit0, both locks reacquired',flush=True)
        toggle_scheduler(False)
        frappe.db.commit()
        frappe.clear_cache(doctype='System Settings')
        require(is_scheduler_inactive(),'Scheduler hold not restored')
        until(lambda: registered()==keys and all(conn.hget(k,'state')==b'idle' for k in keys.values()),
              'Docker workers not idle')
        # Long queue is exclusive to long worker. After it exits, only the
        # short worker can consume the short-queue synthetic job.
        warm_stop(long,keys[b'long-worker'],'long')
        require(registered()=={b'short-worker':keys[b'short-worker']},
                'Unexpected surviving worker after long warm stop')
        warm_stop(short,keys[b'short-worker'],'short')
        require(not conn.smembers('rq:workers') and not any(queue_ids().values()),
                'Unresolved registered workers or queue lists')
        frappe.db.rollback()
        require(frappe.db.count('Scheduled Job Log',{'scheduled_job_type':event.name})==1
                and frappe.db.count('Scheduled Job Log',{'scheduled_job_type':prior_name})==previous
                and frappe.db.count('Scheduled Job Log',{'scheduled_job_type':inflight.name})==1
                and frappe.db.count('Scheduled Job Log',{'scheduled_job_type':['not in',[event.name,prior_name,inflight.name]]})==0
                and all(frappe.db.exists('UOM',n) for n in UOMS+NEW),
                'Data or schedule log drift during Docker drain')
        require(installation_inventory()==old,'Original installation queue changed')
        require(network()==set(data.values()),'Background endpoint still attached')
        # Preserve strict default evidence and show exactly the one native
        # infrastructure key remains blocked by the unmodified default policy.
        strict=queue_state('after-workers-strict')
        require(strict[0]['unknown']==1 and not any(strict[0][k] for k in FIELDS if k!='unknown'),
                'Unexpected strict metadata state; preserve all keys')
        drained=queue_state('after-workers',review_socket_secret=True)
        if any(drained[0].values()):
            diagnose_synthetic_queue()
        require(all(v==0 for v in drained[0].values()),
                'Unresolved queue metadata after worker drain; preserve, no backup eligibility')
        require(queue_state('after-workers-recheck',review_socket_secret=True)==drained,
                'Queue evidence changed after drain; no backup eligibility')
        print('PASS: real populated Docker queued job detected, all six review queue categories clear after drain with exact native socket metadata; default still blocks; stable evidence without payload reads or cleanup',flush=True)
        print('PASS: actual populated Docker Frappe/ERPNext scheduler PID1, two worker PID1 registrations/routing, two native UOM imports, one execution per synthetic schedule, in-flight scheduler pass and worker TERM drain, installation queue preservation',flush=True)
    finally:
        for cid in reversed(ids):
            obj=inspect(cid)
            if obj['State']['Running'] or obj['State']['ExitCode']!=0:
                print('Fixture role '+obj['Name']+' state '+obj['State']['Status'],flush=True)
                print(docker('logs','--tail','20',cid)[-3000:],flush=True)
            docker('rm','-f',cid)
        for cid in reversed(attached):
            docker('network','disconnect',net,cid)
        docker('network','rm',net)


if __name__=='__main__':
    try:
        run()
    finally:
        frappe.destroy()
