"""Production Phase 2 read-only release preflight; no private CSV transfer.

Reuse enrolled target and existing lock; never execute prior step9 main.
Ordinary framework cache population possible. No SQL/business writes, service
operation, new backup, NAS mount, source checkout or import. Point-in-time only.
"""
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys

SCOPE = "READ-ONLY-PRODUCTION-PHASE2-RELEASE"
FOLLOWUP = "READ-ONLY-PRODUCTION-PHASE2-WORKER-FOLLOWUP"
PRIOR_BLOB = "96a2c4d2dfb34828a316761c66d534685ddc13fb"
PRIOR = "\"\"\"Step 9A: point-in-time production feasibility. No service or mount mutation.\"\"\"\nimport hashlib\nimport json\nimport os\nfrom pathlib import Path\nimport re\nimport socket\nimport stat\nimport subprocess\nimport sys\n\nSTAGE = Path('/home/ccpcadmin/.ccpc-active-probe-9002d46')\nPIN = '63eea92578fda118a5f80f9ee686340d95d01800'\nEXPECTED = 'e75ef076e75c64fdb6584c3a3ecffac7a6be092b063c5db811638e7c57e974fb'\nRUN_ID = 'c6f5696a5c403f456aeb56e7d993a779'\nSET_ID = 'b8233230eba346c38f202b0ec5f923af'\nMANIFEST = '84d38fb12e6d3f5ef3e6b056875f24225339ed6c4e79b553e676408c1d2aaf69'\nSCOPE = 'READ-ONLY-STEP9-FEASIBILITY'\n\n\ndef need(ok, message):\n    if not ok:\n        raise RuntimeError(message)\n\n\ndef host_guard():\n    need(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid() == 0\n         and os.environ.get('SUDO_USER') == 'ccpcadmin'\n         and socket.gethostname().split('.')[0] == 'ccpcerp-prod', 'Wrong host/operator')\n\n\ndef load():\n    p = STAGE / 'preflight_active_backup.py'\n    with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:\n        s = os.fstat(f.fileno())\n        need(stat.S_ISREG(s.st_mode) and 0 < s.st_size < 65536, 'Invalid staged source')\n        b = f.read(65536)\n    need(hashlib.sha1(b'blob ' + str(len(b)).encode() + b'\\0' + b).hexdigest() == PIN,\n         'Pinned prior preflight source mismatch')\n    env = {'__name__': 'step9_prior_library', '__file__': str(p)}\n    exec(compile(b, str(p), 'exec'), env)\n    return env['load']()\n\n\ndef command(*args, timeout=20):\n    p = subprocess.run(args, capture_output=True, timeout=timeout,\n                       env=dict(os.environ, LC_ALL='C'))\n    need(p.returncode == 0, 'Read-only command failed: ' + args[0])\n    return p.stdout.decode().strip()\n\n\ndef emit(label, value):\n    print(label + ': ' + json.dumps(value, sort_keys=True), flush=True)\n\n\ndef device(path):\n    d = Path(path).stat().st_dev\n    return '%d:%d' % (os.major(d), os.minor(d))\n\n\ndef decode(value):\n    return re.sub(r'\\\\(040|011|012|134)', lambda m: chr(int(m[1], 8)), value)\n\n\ndef mounts(text):\n    result = []\n    for line in text.splitlines():\n        f = line.split()\n        i = f.index('-')\n        need(i >= 6 and len(f) == i + 4 and re.fullmatch(r'[0-9]+:[0-9]+', f[2]),\n             'Malformed mountinfo')\n        result.append(dict(device=f[2], root=Path(decode(f[3])), point=Path(decode(f[4])),\n                           fs=f[i+1], mode=f[5].split(','), supermode=f[i+3].split(',')))\n    return result\n\n\ndef storage(rows, paths, devices):\n    sites = paths['sites']\n    d = devices['sites']\n    exact = [r for r in rows if r['point'] == sites]\n    covering = [r for r in rows if r['device'] == d and\n                (r['point'] == sites or r['point'] in sites.parents)]\n    need(bool(covering), 'No covering sites mount')\n    longest = max(len(r['point'].parts) for r in covering)\n    covering = [r for r in covering if len(r['point'].parts) == longest]\n    need(len(covering) == 1, 'Ambiguous sites mount')\n    m = covering[0]\n    shared = sorted(n for n, dev in devices.items() if n != 'sites' and dev == d)\n    nested = sum(sites in r['point'].parents for r in rows)\n    aliases = sum(r['device'] == d for r in rows)\n    topology = (len(exact) == 1 and m['point'] == sites and m['root'] == Path('/')\n                and m['fs'] in ('ext4', 'xfs') and not shared and not nested and aliases == 1)\n    return dict(filesystem=m['fs'], device=d, exact_mount=len(exact) == 1,\n                whole_filesystem=m['root'] == Path('/'), shared_with=shared,\n                nested_mounts=nested, same_device_mounts=aliases,\n                dedicated_topology_candidate=topology, remount_authorized=False)\n\n\ndef receipt_metadata(t, backup):\n    runs = t.RUN / 'managed-backup-runs'\n    sets = t.RUN / 'managed-backup-sets'\n    for p in (runs, sets, runs / RUN_ID, sets / SET_ID):\n        t.private_dir(p)\n    r = runs / RUN_ID\n    local = json.loads(t.trusted_file(r / 'local-receipt.json'))\n    nas = json.loads(t.trusted_file(r / 'nas-receipt.json'))\n    need(local == nas and local['target'] == EXPECTED and local['run_id'] == SET_ID\n         and local['manifest'] == MANIFEST, 'Prior receipt identity changed')\n    p = sets / SET_ID\n    need({x.name for x in p.iterdir()} == backup.FILES | {'manifest.json', 'COMPLETE'},\n         'Prior backup members changed')\n    _, digest, raw = backup.read_file(p / 'manifest.json', 65536)\n    need(digest == MANIFEST and backup.read_file(p / 'COMPLETE', 128)[2] == (MANIFEST+'\\n').encode(),\n         'Prior manifest/marker changed')\n    m = json.loads(raw)\n    for name in backup.FILES:\n        s = (p / name).lstat()\n        need(stat.S_ISREG(s.st_mode) and s.st_size == m['files'][name]['bytes'],\n             'Prior artifact metadata changed')\n    j = r / 'journal'\n    t.private_dir(j)\n    phases = ['PREFLIGHT_PASS','HOLD_ATTEMPTED','INGRESS_HELD']\n    for n in reversed(t.APPS):\n        phases += ['STOP_'+n.upper()+'_ATTEMPTED','STOP_'+n.upper()+'_PASS']\n    phases += ['LOCAL_CAPTURE_PASS']\n    for n in t.APPS:\n        phases += ['START_'+n.upper()+'_ATTEMPTED','START_'+n.upper()+'_PASS']\n    phases += ['CANDIDATE_READY','REOPEN_ATTEMPTED','PUBLIC_RESUMED','NAS_ATTEMPTED','NAS_VERIFIED']\n    names = ['%03d-%s' % (i,n) for i,n in enumerate(phases,1)]\n    need(sorted(x.name for x in j.iterdir()) == names and\n         all(t.trusted_file(j/n) == b'\\n' for n in names), 'Prior journal differs')\n    emit('PRIOR BACKUP METADATA', dict(local_nas_receipts_match=True, journal_complete=True,\n         manifest_marker_and_sizes_match=True, artifact_bytes_rehashed=False,\n         nas_live_rechecked=False, other_run_entries=len(list(runs.iterdir()))-1,\n         other_set_entries=len(list(sets.iterdir()))-1))\n    return sets\n\n\ndef main():\n    need(sys.argv[1:] == [SCOPE], 'Wrong read-only scope')\n    host_guard()\n    sc, nas, _, backup = load()\n    t = sc.target\n    with sc.exclusive_lock(sc.LOCK):\n        record = sc.load_record()\n        need(sc.record_id(record) == EXPECTED and t.probe() == record, 'Enrolled target changed')\n        print('PASS: Exact enrolled production target, six services, proxy, DB/Redis and existing lock', flush=True)\n        sets = receipt_metadata(t, backup)\n        paths = {n: Path(p) for n,p in record['volumes'].items()}\n        paths.update(host=Path('/'), docker=Path(t.docker('info','--format','{{.DockerRootDir}}')),\n                     backup=sets)\n        rows = mounts(Path('/proc/self/mountinfo').read_text())\n        devices = {n:device(p) for n,p in paths.items()}\n        result = storage(rows, paths, devices)\n        emit('SITES STORAGE', result)\n        emit('STORAGE DEVICES', devices)\n        emit('LOCAL CAPACITY', {n: {'available_bytes':s.f_bavail*s.f_frsize,\n                    'available_inodes':s.f_favail} for n,p in paths.items() if n in ('sites','backup','docker')\n                    for s in [os.statvfs(p)]})\n        # Apparent byte size for planning only; active DB can change during read.\n        sizes = command('du','-sx','--apparent-size','--block-size=1',str(paths['sites']),\n                        str(paths['db-data']), timeout=45).splitlines()\n        need(len(sizes)==2 and all(line.split()[0].isdigit() for line in sizes), 'Size inventory unavailable')\n        emit('SIZE SNAPSHOT', dict(sites_bytes=int(sizes[0].split()[0]), db_bytes=int(sizes[1].split()[0])))\n        blocks = json.loads(command('lsblk','-b','-J','-o','KNAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS'))\n        def block_list(entries):\n            for x in entries:\n                yield dict(device=x['kname'],type=x['type'],bytes=x['size'],fs=x['fstype'],\n                           mounted=any(x.get('mountpoints') or []))\n                yield from block_list(x.get('children',[]))\n        emit('BLOCK INVENTORY', list(block_list(blocks['blockdevices'])))\n        runtime = {}\n        for name, receipt in record['services'].items():\n            cid = receipt['id']\n            o = json.loads(t.docker('inspect', cid))[0]\n            need(t.identity(o,name,cid)==receipt, 'Service identity changed')\n            h, c = o['HostConfig'], o['Config']\n            n = o['NetworkSettings']['Networks'][t.NET]\n            runtime[name] = dict(image=o['Image'],init=h.get('Init'),restart=h['RestartPolicy']['Name'],\n                 static_ip=bool((n.get('IPAMConfig') or {}).get('IPv4Address')),\n                 alias_count=len(n.get('Aliases') or []),paused=o['State']['Paused'])\n            if name == 'websocket':\n                cfg=[o['Image'],c['Cmd'],c['Entrypoint'],c['User'],c['WorkingDir']]\n                runtime[name]['launch_profile_sha256']=hashlib.sha256(json.dumps(cfg,sort_keys=True).encode()).hexdigest()\n                runtime[name]['full_config_hostconfig_sha256']=hashlib.sha256(json.dumps([c,h],sort_keys=True).encode()).hexdigest()\n                pid=o['State']['Pid']\n                need(type(pid) is int and pid>1,'Invalid websocket PID')\n                proc=Path('/proc')/str(pid)\n                runtime[name]['pid1_executable']= (proc/'exe').readlink().name\n                runtime[name]['argv_sha256']=hashlib.sha256((proc/'cmdline').read_bytes()).hexdigest()\n                again=json.loads(t.docker('inspect',cid))[0]\n                need(again['State']['Pid']==pid and again['State']['StartedAt']==o['State']['StartedAt'],\n                     'Websocket process changed during inspection')\n        emit('RUNTIME',runtime)\n        emit('BOOT UNITS',{u:{k:t.prop(u,k) for k in ('ActiveState','UnitFileState')}\n             for u in ('docker.service','caddy.service',t.SOCKET,t.UNIT.name)})\n        timers=command('systemctl','list-unit-files','--type=timer','--no-legend','--no-pager').splitlines()\n        emit('BACKUP RELATED TIMER FILES',[l.split()[:2] for l in timers if re.search(r'ccpc|erpnext|frappe|backup',l,re.I)])\n        counts={}\n        for user in ('root','ccpcadmin'):\n            p=subprocess.run(('crontab','-u',user,'-l'),capture_output=True,timeout=10,env=dict(os.environ,LC_ALL='C'))\n            need(p.returncode==0 or (p.returncode==1 and b'no crontab for' in p.stderr),'Crontab inventory unavailable')\n            counts[user]=sum(bool(re.search(rb'ccpc|erpnext|frappe|backup',l,re.I)) for l in p.stdout.splitlines()\n                             if l.strip() and not l.lstrip().startswith(b'#'))\n        emit('USER CRON MATCH COUNTS',counts)\n        cred=nas.CREDENTIALS\n        s=cred.lstat()\n        emit('NAS PREREQUISITES',dict(credential_metadata_ok=cred.resolve()==cred and stat.S_ISREG(s.st_mode)\n             and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600,\n             mounted_here=any(r['source']==nas.SHARE for r in nas.records()),\n             live_capacity_checked=False))\n        need(t.probe()==record and sc.load_record()==record,'Enrolled target changed during inspection')\n        need(storage(mounts(Path('/proc/self/mountinfo').read_text()),paths,\n                     {n:device(p) for n,p in paths.items()})==result,'Sites storage changed during inspection')\n        print('PASS: Enrolled target and sites topology unchanged',flush=True)\n        print('HOLD: Read-only evidence only; no NAS mount, service action, backup, storage change or timer activation',flush=True)\n\n\nif __name__ == '__main__':\n    try:\n        main()\n    except Exception as exc:\n        print('STOP:', type(exc).__name__, str(exc) if type(exc) is RuntimeError else '', flush=True)\n        raise SystemExit(1)\n"
PROBE = "import gzip\nimport hashlib\nimport json\nfrom pathlib import Path\nimport socket\nimport sys\nimport tarfile\nimport frappe\nfrom erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_doctypes_with_dimensions\n\nSITE = \"ccpcerp.local\"\nBENCH = Path(\"/home/frappe/frappe-bench\")\nDT = \"Equipment Registry\"\nPATCH = \"ccpcerp.patches.v1_0.create_department_accounting_dimension\"\nIDENTITY = {\"name\":\"Department\", \"label\":\"Department\", \"fieldname\":\"department\",\n            \"document_type\":\"Department\", \"disabled\":0}\n\ndef need(ok, label):\n    if not ok:\n        raise RuntimeError(label)\n\nexpected = json.loads(sys.argv[1])\nfrappe.init(site=SITE, sites_path=str(BENCH/\"sites\"))\ntry:\n    need(frappe.local.site == SITE and frappe.conf.db_name == expected[\"schema\"], \"Wrong site\")\n    host = frappe.conf.db_host or \"localhost\"\n    port = int(frappe.conf.db_port or 3306)\n    resolved = {x[4][0] for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}\n    need(port == 3306 and resolved and resolved.issubset(set(expected[\"db_ips\"])),\n         \"Configured database endpoint not enrolled DEVELOPMENT DB\")\n    frappe.connect()\n    frappe.db.sql(\"START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY\")\n    need(frappe.db.sql(\"SELECT DATABASE()\")[0][0] == frappe.conf.db_name,\n         \"Connected database mismatch\")\n    need({\"frappe\",\"erpnext\",\"ccpcerp\"}.issubset(set(frappe.get_installed_apps())),\n         \"Required apps missing\")\n    print(\"PASS: exact enrolled PRODUCTION site and local DB endpoint; read-only transaction\", flush=True)\n\n    count = frappe.db.count(DT)\n    print(\"EQUIPMENT:\", json.dumps({\"unrestricted_count\":count,\"empty_registry\":count==0,\n          \"exact_candidate_collision_check\":False},sort_keys=True),flush=True)\n    rights = [\"name\",\"role\",\"permlevel\",\"if_owner\",\"read\",\"create\",\"write\",\"import\"]\n    def permissions(kind):\n        return frappe.get_all(kind, filters={\"parent\":DT}, fields=rights)\n    def summarize(rows):\n        managers = [r for r in rows if r.role == \"System Manager\" and\n                    not r.permlevel and not r.if_owner]\n        return {\"rows\":len(rows), \"canonical_managers\":len(managers),\n                \"manager_read_create_write_import\":len(managers)==1 and\n                all(bool(managers[0].get(x)) for x in (\"read\",\"create\",\"write\",\"import\")),\n                \"other_import_grants\":sum(bool(r.get(\"import\")) for r in rows\n                                         if not managers or r.name != managers[0].name)}\n    standard = summarize(permissions(\"DocPerm\"))\n    custom = summarize(permissions(\"Custom DocPerm\"))\n    setters = frappe.get_all(\"Property Setter\", filters={\"doc_type\":DT,\"property\":\"allow_import\"},\n                            fields=[\"name\"])\n    print(\"IMPORT METADATA:\", json.dumps({\"allow_import\":bool(frappe.get_meta(DT,cached=False).allow_import),\n          \"standard\":standard,\"custom\":custom,\"allow_import_property_setters\":len(setters)},sort_keys=True), flush=True)\n\n    candidates = [r for r in frappe.get_all(\"Accounting Dimension\", fields=list(IDENTITY))\n                  if any(r.get(k)==v for k,v in IDENTITY.items() if k!=\"disabled\")]\n    exact = len(candidates)==1 and all(candidates[0].get(k)==v for k,v in IDENTITY.items())\n    defaults = len(frappe.get_doc(\"Accounting Dimension\", candidates[0].name).get(\"dimension_defaults\") or []) if exact else None\n    targets = sorted(set(get_doctypes_with_dimensions()))\n    missing, conflicts = [], []\n    for dt in targets:\n        meta = frappe.get_meta(dt,cached=False)\n        fields = [f for f in meta.get(\"fields\") if f.fieldname==\"department\"]\n        physical = not meta.issingle and not meta.get(\"is_virtual\")\n        columns = frappe.db.sql(\"\"\"SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH\n             FROM information_schema.COLUMNS\n             WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME='department'\"\"\",\n             (\"tab\"+dt,)) if physical else []\n        if not fields:\n            (conflicts if columns else missing).append(dt)\n        elif (len(fields)!=1 or fields[0].fieldtype!=\"Link\" or fields[0].options!=\"Department\"\n              or (physical and (len(columns)!=1 or columns[0][0]!=\"varchar\" or (columns[0][1] or 0)<140))):\n            conflicts.append(dt)\n    budget = frappe.get_meta(\"Budget\",cached=False).get_field(\"budget_against\")\n    count = (budget.options or \"\").splitlines().count(\"Department\") if budget else None\n    logs = frappe.get_all(\"Patch Log\",filters={\"patch\":PATCH},fields=[\"skipped\"])\n    print(\"DEPARTMENT:\", json.dumps({\"identity_candidates\":len(candidates),\"exact_identity\":exact,\n          \"dimension_defaults\":defaults,\"targets\":len(targets),\"required_targets_present\":\n          {\"Stock Entry\",\"Stock Entry Detail\",\"GL Entry\",\"Budget\"}.issubset(targets),\n          \"missing\":missing,\"conflicts\":conflicts,\"budget_option_count\":count,\n          \"patch_logs\":len(logs),\"skipped_patch_logs\":sum(bool(x.skipped) for x in logs)},sort_keys=True), flush=True)\n\n    # Master eligibility inventory, not full private CSV link reconciliation.\n    company=\"Ricor Mills Corporation\"\n    department=\"Glucose Plant - RMC\"\n    d=frappe.db.get_value(\"Department\",department,[\"company\",\"disabled\",\"is_group\"],as_dict=True)\n    sections=frappe.get_all(\"CCPC Section\",filters={\"department\":department},\n                            fields=[\"company\",\"disabled\"])\n    statuses=frappe.db.sql(\"\"\"SELECT status, COUNT(*) FROM `tabData Import`\n                      WHERE reference_doctype=%s GROUP BY status\"\"\",(DT,))\n    print(\"ORGANIZATION:\",json.dumps({\"company_exists\":bool(frappe.db.exists(\"Company\",company)),\n          \"department_eligible\":bool(d and d.company==company and not d.disabled and not d.is_group),\n          \"section_count\":len(sections),\"enabled_same_company_sections\":\n          sum(r.company==company and not r.disabled for r in sections),\n          \"exact_candidate_section_match\":False},sort_keys=True),flush=True)\n    print(\"IMPORT HISTORY:\",json.dumps({str(k):n for k,n in statuses},sort_keys=True),flush=True)\n    print(\"JOB CONFIG:\",json.dumps({\"pause_scheduler\":bool(frappe.conf.pause_scheduler),\n          \"disable_scheduler\":bool(frappe.conf.disable_scheduler),\n          \"worker_ready\":None},sort_keys=True),flush=True)\n    frappe.db.rollback()\nfinally:\n    frappe.db.rollback()\n    frappe.destroy()\n"
BASE_BLOBS = {
 "ccpcerp/ccpcerp/setup.py":"818ba064c535c54064a4bd8a3286c4dd1f11f293",
 "ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.json":"956fc17244eca20c50ef093170822e48e7c933a9",
 "ccpcerp/ccpcerp/ccpc_erp/doctype/equipment_registry/equipment_registry.py":"a44f94a54f8f5db3d170df5f3c6870d231acf6f6",
 "ccpcerp/ccpcerp/ccpc_erp/equipment_costing.py":"be1201e880874135e1be3527beb7c1b24253d673",
 "frappe/frappe/core/doctype/data_import/importer.py":"93732b01bed701d8cfc6b4d549b3bb73f98532d3",
}
PINS={"frappe":"988e54f3c4c291e2077a83809663f123731abe76",
      "erpnext":"4048fb70e14d1843956fcdabb7c3cca75a1cbcdd",
      "ccpcerp":"8b05ebe6d71e57eea7e4c401b93dc9ab57e417e2"}
OVERLAY={
 "banking/yarn.lock":"267d9f2306b991e414608760b78929512f4b98ac14be9880e28aac5eac958433",
 "erpnext/stock/doctype/item/item.json":"df22435e3bc652d5cfa8a981e58ef1d1451128c2f3034a07d022f3957e455b38",
 "erpnext/stock/doctype/item/item.py":"0a470e78a97cbee0d72700cb7348abc0f7edaffc98eb0aec49a1094e9b1dff5e",
}


def need(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def blob(b):
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()


def main():
    need(sys.argv[1:] in ([SCOPE],[FOLLOWUP]) and sys.flags.isolated and sys.dont_write_bytecode,
         "Wrong read-only scope or Python isolation")
    need(blob(PRIOR.encode())==PRIOR_BLOB,"Prior Step9 source mismatch")
    env={"__name__":"phase2_prior_library","__file__":__file__}
    exec(compile(PRIOR,"pinned-step9-library","exec"),env)
    env["host_guard"]()
    sc,nas,_,backup=env["load"]()
    t=sc.target
    with sc.exclusive_lock(sc.LOCK):
        record=sc.load_record()
        need(sc.record_id(record)==env["EXPECTED"] and t.probe()==record,
             "Exact enrolled production target changed")
        print("PASS: exact enrolled six-service production target and existing maintenance lock",flush=True)
        if sys.argv[1]==SCOPE:
            # Prior immutable receipt metadata only; no NAS access or full rehash.
            env["receipt_metadata"](t,backup)
        root=Path(record["volumes"]["sites"])
        before=(root.stat().st_dev,root.stat().st_ino)
        mounts=env["mounts"](Path("/proc/self/mountinfo").read_text())
        paths={n:Path(p) for n,p in record["volumes"].items()}
        paths.update(host=Path("/"),docker=Path(t.docker("info","--format","{{.DockerRootDir}}")))
        topology=env["storage"](mounts,paths,{n:env["device"](p) for n,p in paths.items()})
        env["emit"]("SITES STORAGE",topology)
        if sys.argv[1]==SCOPE:
            cid=record["services"]["backend"]["id"]
            dbid=record["services"]["db"]["id"]
            db=json.loads(t.docker("inspect",dbid))[0]
            net=db["NetworkSettings"]["Networks"][t.NET]
            ips=[net[k] for k in ("IPAddress","GlobalIPv6Address") if net.get(k)]
            need(ips,"No enrolled DB network endpoint")
            bench=t.BENCH
            def call(*args,data=None,required=True):
                p=subprocess.run(t.D+("exec","-i","-w",bench+"/sites",cid)+args,
                                 input=data,capture_output=True,timeout=90)
                if required:
                    need(p.returncode==0,"Backend read-only inspection failed")
                return p
            # No Git checkout or fallback to a different container.
            checks={}
            for name,sha in PINS.items():
                r=call("git","--no-optional-locks","-C",bench+"/apps/"+name,"rev-parse","HEAD",required=False)
                if r.returncode:
                    checks[name]={"git_available":False,"head_matches":None,"status_matches":None}
                    continue
                s=call("git","--no-optional-locks","-C",bench+"/apps/"+name,"status","--porcelain=v1","--untracked-files=all")
                allowed=sorted((" M "+p).encode() for p in OVERLAY) if name=="erpnext" else []
                checks[name]={"git_available":True,"head_matches":r.stdout.decode().strip()==sha,
                              "status_matches":sorted(s.stdout.splitlines())==allowed,
                              "status_entries":len(s.stdout.splitlines())}
            env["emit"]("SOURCE GIT",checks)
            source={p:blob(call("cat",bench+"/apps/"+p).stdout)==want for p,want in BASE_BLOBS.items()}
            overlay={p:hashlib.sha256(call("cat",bench+"/apps/erpnext/"+p).stdout).hexdigest()==want
                     for p,want in OVERLAY.items()}
            env["emit"]("BASE SOURCE BLOBS",source)
            env["emit"]("ERPNext HISTORICAL OVERLAY",overlay)
            # Report drift without writing; do not load unexpected controller or framework.
            need(all(source.values()) and all(overlay.values()) and
                 not any(v["head_matches"] is False for v in checks.values()),
                 "Unexpected source bytes or revision; review before DB probe")
            result=call(bench+"/env/bin/python","-B","-",json.dumps(
                         {"db_ips":ips,"schema":record["database"]}),data=PROBE.encode())
            print(result.stdout.decode(),end="",flush=True)
        # Worker process inventory only, not a job health assertion. No RQ calls.
        workers=0
        failed=[]
        for name in t.APPS:
            # Docker top is optional inventory, not an identity gate. Try the
            # default ps format once if the custom selector is unsupported.
            cid=record["services"][name]["id"]
            try:
                result=subprocess.run(t.D+("top",cid,"-eo","args"),
                    capture_output=True,timeout=20)
                if result.returncode:
                    result=subprocess.run(t.D+("top",cid),capture_output=True,timeout=20)
                if result.returncode:
                    failed.append(name)
                    continue
                workers+=sum(bool("bench worker" in line or "rq worker" in line)
                             for line in result.stdout.decode(errors="replace").splitlines()[1:])
            except (OSError,subprocess.TimeoutExpired):
                failed.append(name)
        env["emit"]("WORKER INVENTORY",{"worker_command_matches_in_enrolled_apps":workers if not failed else None,
                   "failed_service_inspections":failed,"job_execution_verified":False,
                   "dedicated_worker_services_enrolled":False})
        # Always complete final identity checks even if optional inventory fails.
        need(t.probe()==record and sc.load_record()==record and
             (root.stat().st_dev,root.stat().st_ino)==before,"Target/storage identity drift")
        after=env["storage"](env["mounts"](Path("/proc/self/mountinfo").read_text()),paths,
                            {n:env["device"](p) for n,p in paths.items()})
        need(after==topology,"Sites mount topology changed")
        print("PASS: enrolled production identity and sites inode unchanged",flush=True)
        print("HOLD: inspection only; current recovery, exact CSV links/collisions and named-user/job path not verified",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as e:
        print("STOP:",type(e).__name__+(": "+str(e) if type(e) is RuntimeError else ""),file=sys.stderr)
        sys.exit(1)
