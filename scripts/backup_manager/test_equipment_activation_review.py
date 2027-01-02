"""Synthetic source and launch contract checks, no live service access."""
import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
import equipment_activation_admission as admission
import equipment_activation_execute as execute
import equipment_activation_native as native
import equipment_activation_import_native as import_native
import equipment_activation_runtime as runtime
import equipment_successor_identity as successor
import equipment_activation_recovery_review as recovery
import equipment_activation_successor_review as successor_review

class ActivationReview(unittest.TestCase):
    def fixture(self):
        t=SimpleNamespace(BENCH="/bench",PREFIX="synthetic",NET="synthetic_data",RUN=Path("/tmp/synthetic"))
        s={"RELEASE":successor.RELEASE,"IMAGE":successor.IMAGE,"NAME":"synthetic-candidate"}
        base={"release":s["RELEASE"],"image":s["IMAGE"],
              "addresses":dict(zip(runtime.APPS,("172.22.0.5","172.22.0.6","172.22.0.7"))),
              "old_apps":{}}
        commands=(["start.sh"],["node","/bench/apps/frappe/socketio.js"],["nginx-entrypoint.sh"])
        for n,cmd in zip(runtime.APPS,commands):
            base["old_apps"][n]={"profile":{"command":cmd,"entrypoint":["/usr/local/bin/entrypoint.sh"],"user":"1000:1000","workdir":"/bench"}}
        return t,s,base

    def test_exact_pins(self):
        root=Path(__file__).parent
        names={"admission":"equipment_activation_admission.py","successor":"equipment_successor_identity.py",
               "runtime":"equipment_activation_runtime.py","native":"equipment_activation_native.py"}
        for k,path in names.items():
            data=(root/path).read_bytes()
            self.assertEqual(hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest(),execute.PINS[k])
            compile(data,path,"exec")

    def test_native_phases_compile_and_are_separate(self):
        for name in ("METADATA","PATCH","VERIFY","OBSERVE"):
            compile(getattr(native,name),name,"exec")
        self.assertIn('PASS: Native metadata baseline read only',native.METADATA)
        self.assertNotIn('patch_handler.run_single(patchmodule=PATCH)',native.METADATA)
        self.assertIn('PASS: Scoped metadata commit accepted',native.METADATA)
        self.assertIn('PASS: Scoped authentic patch accepted',native.PATCH)
        self.assertNotIn('db.set_value("DocType",DT',native.PATCH)
        self.assertIn('SET SESSION TRANSACTION READ ONLY',native.VERIFY)
        self.assertNotIn('db.commit()',native.VERIFY)

    def test_only_three_services_and_exact_nocopy_mounts(self):
        t,s,base=self.fixture()
        for name in runtime.APPS:
            plan=runtime.launch_plan(t,s,base,name)
            self.assertEqual(plan[0],"create")
            self.assertIn("--pull=never",plan)
            self.assertIn("--restart=no",plan)
            self.assertIn("--network-alias",plan)
            self.assertIn("phase1-"+name,plan)
            self.assertIn(base["addresses"][name],plan)
            self.assertNotIn("--privileged",plan)
            self.assertNotIn("-p",plan)
            mounts=[plan[i+1] for i,v in enumerate(plan) if v=="--mount"]
            self.assertEqual(len(mounts),2)
            self.assertTrue(all(x.endswith("volume-nocopy") for x in mounts))
            self.assertIn(s["IMAGE"],plan)
        for name in ("db","redis-cache","redis-queue","worker","scheduler"):
            with self.assertRaises(RuntimeError):
                runtime.launch_plan(t,s,base,name)

    def test_changed_source_and_command_refused(self):
        t,s,base=self.fixture()
        base["release"]="unexpected"
        with self.assertRaises(RuntimeError):
            runtime.launch_plan(t,s,base,"backend")
        t,s,base=self.fixture()
        base["old_apps"]["backend"]["profile"]["command"]=["other"]
        with self.assertRaises(RuntimeError):
            runtime.launch_plan(t,s,base,"backend")

    def test_network_status_counter_changes_only(self):
        net={"Internal":True,"Driver":"bridge","IPAM":{"Config":[{"Subnet":"172.22.0.0/16"}]},
             "Containers":{},"Status":{"IPAM":{"Subnets":{"172.22.0.0/16":{"IPsInUse":7,"DynamicIPsAvailable":65520}}}}}
        baseline=successor.stable_network(net)
        net["Status"]["IPAM"]["Subnets"]["172.22.0.0/16"]["IPsInUse"]=8
        self.assertEqual(successor.stable_network(net),baseline)
        net["Status"]["IPAM"]["Subnets"]["172.22.0.0/16"]["IPsInUse"]=-1
        with self.assertRaises(RuntimeError):
            successor.stable_network(net)

    def test_dump_normalization_does_not_ignore_data(self):
        x=b"INSERT INTO synthetic VALUES (1);\n-- Dump completed on 2026-12-29  8:00:00\n"
        y=b"INSERT INTO synthetic VALUES (1);\n-- Dump completed on 2026-12-29  8:01:00\n"
        self.assertEqual(admission.normalized(x),admission.normalized(y))
        self.assertNotEqual(admission.normalized(x),admission.normalized(y.replace(b"(1)",b"(2)")))
        with self.assertRaises(RuntimeError):
            admission.normalized(b"no footer")

    def test_oom_default_equivalence_only(self):
        original={"OomKillDisable":None,"Privileged":False,"PortBindings":{},"RestartPolicy":{"Name":"no"}}
        candidate=dict(original,OomKillDisable=False)
        self.assertTrue(runtime.equivalent_host_config(original,candidate))
        self.assertTrue(runtime.equivalent_host_config(candidate,original))
        for changed in (dict(candidate,OomKillDisable=True),dict(candidate,OomKillDisable=0),
                        dict(candidate,Privileged=True),dict(candidate,PortBindings={"80/tcp":[]}),
                        dict(candidate,RestartPolicy={"Name":"always"}),dict(candidate,Extra=True)):
            self.assertFalse(runtime.equivalent_host_config(original,changed))
        self.assertFalse(runtime.equivalent_host_config(original,{k:v for k,v in candidate.items() if k!="OomKillDisable"}))

    def test_start_profile_equivalence_only(self):
        before={"OomKillDisable":False,"Privileged":False}
        after=dict(before,OomKillDisable=None)
        p={"host_sha256":"before","aliases":["phase1-backend"],"mounts":["sites","logs"]}
        q=dict(p,host_sha256="after")
        self.assertTrue(runtime.start_profile_equivalent(p,q,before,after))
        self.assertFalse(runtime.start_profile_equivalent(p,dict(q,aliases=[]),before,after))
        self.assertFalse(runtime.start_profile_equivalent(p,q,before,dict(after,Privileged=True)))
        self.assertFalse(runtime.start_profile_equivalent(p,q,before,dict(after,OomKillDisable=True)))

    def test_production_import_native_scope(self):
        source=import_native.PROBE
        tree=ast.parse(source)
        compile(tree,"production-import-native","exec")
        self.assertIn('mode in ("check","apply","verify")',source)
        self.assertNotIn('CCPC-INVALID-DEPARTMENT-REHEARSAL',source)
        self.assertNotIn('insert(rows[0])',source)
        self.assertIn('db.sql("SET SESSION TRANSACTION READ ONLY")',source)
        self.assertIn('db.sql("SET SESSION TRANSACTION READ WRITE")',source)
        self.assertIn('with patch.object(db,"commit",side_effect=refuse_commit)',source)
        self.assertIn('need(count==1998',source)
        self.assertIn('need(len(original)==2',source)
        self.assertIn('need(len(found)==113',source)
        self.assertIn('socket.gethostbyname(c.db_host)==sys.argv[3]',source)
        self.assertIn('follow_engine==engines',source)
        self.assertIn('doc.insert()',source)
        self.assertNotIn('ignore_permissions',source)
        commits=[node for node in ast.walk(tree) if isinstance(node,ast.Call)
                 and isinstance(node.func,ast.Attribute) and node.func.attr=="commit"]
        self.assertEqual(len(commits),1)
        self.assertIn("Fresh duplicate batch admission refused",source)

    def test_import_reconciliation_requires_independent_baseline(self):
        source=import_native.PROBE
        tree=ast.parse(source)
        functions={node.name:node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef)}
        for name in ("fingerprint","baseline_state","verify_baseline"):
            self.assertIn(name,functions)
        self.assertIn('set(payload)=={"rows","baseline"}',source)
        self.assertIn('(baseline is None)==(mode=="check")',source)
        self.assertIn('need(baseline_state()==baseline',source)
        self.assertIn('PRIVATE BASELINE: ',source)
        self.assertIn('not old-now',source)
        self.assertIn('r.name not in tags',source)
        self.assertIn('fingerprint(schema_state())==baseline["schema"]',source)
        # Independent verify and post-commit checks both call the same
        # original-record reconciliation helper.
        calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call)
               and isinstance(n.func,ast.Name) and n.func.id=="verify_baseline"]
        self.assertEqual(len(calls),2)
        compile(tree,"production-import-native","exec")

    def test_import_original_record_reconciliation_behavior(self):
        # Exercise the actual pure reconciliation functions extracted from
        # the pinned probe, using synthetic records; no Frappe or database.
        tree=ast.parse(import_native.PROBE)
        names={"ident","need","fingerprint","baseline_state","verify_baseline"}
        nodes=[n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in nodes},names)
        class Row(dict):
            __getattr__=dict.__getitem__
        original=[Row(name="existing-a",description="A"),Row(name="existing-b",description="B")]
        old_follows=[Row(name="prior-follow",ref_doctype="Equipment Registry",ref_docname="existing-a",user="manager")]
        state={"equipment":list(original),"follows":list(old_follows),"schema":["columns"],"queues":{"default":[]}}
        scope={"hashlib":hashlib,"json":json,"equipment":lambda:state["equipment"],
               "follows":lambda:state["follows"],"schema_state":lambda:state["schema"],
               "queue_state":lambda:state["queues"],"tags":["new-a"],"manager":"manager","DT":"Equipment Registry"}
        exec(compile(ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[])),"synthetic-reconciliation","exec"),scope)
        scope["baseline"]=scope["baseline_state"]()
        added=Row(name="new-a",description="new")
        follow=Row(name="new-follow",ref_doctype="Equipment Registry",ref_docname="new-a",user="manager")
        state["equipment"]=original+[added]
        state["follows"]=old_follows+[follow]
        scope["verify_baseline"]()
        cases=[
            ("equipment",[Row(name="existing-a",description="changed"),original[1],added]),
            ("equipment",[original[0],added]),
            ("follows",[follow]),
            ("follows",old_follows+[Row(name="unexpected",ref_doctype="Company",ref_docname="new-a",user="manager")]),
            ("follows",old_follows+[Row(name="wrong-user",ref_doctype="Equipment Registry",ref_docname="new-a",user="other")]),
            ("schema",["changed"]),
            ("queues",{"default":["unexpected"]})
        ]
        for key,value in cases:
            with self.subTest(key=key,value=value):
                before=state[key]
                state[key]=value
                with self.assertRaises(RuntimeError):
                    scope["verify_baseline"]()
                state[key]=before

    def test_activation_scope(self):
        self.assertRegex(execute.ACTIVATION,r"^[0-9a-f]{32}$")
        self.assertIn("FRESH NAS BACKUP IF NEEDED",execute.CONFIRM)
        self.assertIn("NO IMPORT",execute.CONFIRM)
        self.assertEqual(set(execute.CHANGED),{"tabDocType","tabDocPerm","tabCustom DocPerm","tabPatch Log"})
        tree=ast.parse(Path(execute.__file__).read_text())
        self.assertTrue(tree.body)

    def test_recovery_classification_all_journal_prefixes(self):
        for sequence in recovery.SEQUENCES:
            for index in range(1,len(sequence)+1):
                phases=sequence[:index]
                names=["%03d-%s"%(i,p) for i,p in enumerate(phases,1)]
                receipts={"predecessor.json","baseline.json"}
                if any(p in phases for p in ("EXISTING_CHECKPOINT_MATCH","CONDITIONAL_CHECKPOINT_NAS_PASS")):
                    receipts.add("cutover-checkpoint.json")
                for name in recovery.APPS:
                    if "CREATE_"+name.upper()+"_ATTEMPTED" in phases:
                        receipts.add(name+".id")
                if "METADATA_APPLY_ATTEMPTED" in phases:
                    receipts.add("protected-sha256")
                if "SUCCESSOR_RECORDED" in phases:
                    receipts.update(("successor.json","successor-binding.json"))
                if "PUBLIC_RESUMED" in phases:
                    receipts.add("PASS")
                if "REOPEN_ATTEMPTED" in phases: expected="PUBLIC_ADMISSION_REVIEW"
                elif "SUCCESSOR_RECORDED" in phases: expected="SUCCESSOR_HELD_REVIEW"
                elif "PATCH_ATTEMPTED" in phases: expected="PATCH_OUTCOME_REVIEW"
                elif "METADATA_APPLY_ATTEMPTED" in phases: expected="METADATA_OUTCOME_REVIEW"
                elif "CREATE_BACKEND_ATTEMPTED" in phases: expected="PREWRITE_REPLACEMENT_REVIEW"
                elif "HOLD_ATTEMPTED" in phases: expected="PRE_REPLACEMENT_REVIEW"
                else: expected="PREFLIGHT_ONLY_REVIEW"
                self.assertEqual(recovery.classify(names,receipts)["category"],expected)

    def test_recovery_holds_ambiguous_receipts_and_order(self):
        seq=recovery.SEQUENCES[0]
        names=lambda phases:["%03d-%s"%(i,p) for i,p in enumerate(phases,1)]
        base={"predecessor.json","baseline.json"}
        for journal,files in [
            ([],base),(["002-PREFLIGHT_PASS"],base),
            (["001-PREFLIGHT_PASS","001-PREFLIGHT_PASS"],base),
            (names(("PREFLIGHT_PASS","INGRESS_HELD")),base),
            (names(seq[:1]),set()),
            (names(seq[:1]),base|{"backend.id"}),
            (names(seq[:1]),base|{"PASS"}),
            (names(seq[:seq.index("CREATE_BACKEND_ATTEMPTED")+1]),base|{"cutover-checkpoint.json"}),
            (names(seq[:seq.index("CREATE_BACKEND_ATTEMPTED")+1]),base|{"backend.id"}),
            (names(seq[:seq.index("METADATA_APPLY_ATTEMPTED")+1]),base|{"backend.id","websocket.id","frontend.id","cutover-checkpoint.json"}),
            (names(seq[:seq.index("SUCCESSOR_RECORDED")+1]),base|{"backend.id","websocket.id","frontend.id","cutover-checkpoint.json","protected-sha256"}),
        ]:
            self.assertEqual(recovery.classify(journal,files)["category"],"HOLD_UNRECONCILED")

    def test_metadata_recovery_evidence(self):
        scope={"hashlib":hashlib,"json":json,"normalize":lambda x:json.loads(json.dumps(x)),
               "PATCH":"synthetic.patch","DT":"Equipment Registry",
               "need":lambda ok,msg: None if ok else (_ for _ in ()).throw(RuntimeError(msg))}
        exec(native.RECOVERY_HELPERS,scope)
        snapshot={"DocType":[{"name":"Equipment Registry","allow_import":0}],
                  "DocPerm":[{"name":"std","import":0},{"name":"other","import":0}],
                  "Custom DocPerm":[{"name":"custom","import":0}],
                  "Patch Log":[{"name":"previous","patch":"prior.patch","skipped":0}]}
        baseline=scope["recovery_expected"](snapshot,"std","custom")
        compare=native.compare_metadata_evidence
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"ORIGINAL_METADATA")
        snapshot["DocType"][0]["allow_import"]=1
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"UNRECONCILED")
        snapshot["DocPerm"][0]["import"]=snapshot["Custom DocPerm"][0]["import"]=1
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"METADATA_COMMITTED_PATCH_ABSENT")
        snapshot["Patch Log"].append({"name":"new","patch":"synthetic.patch","skipped":0})
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"METADATA_COMMITTED_PATCH_PRESENT")
        snapshot["Patch Log"][-1]["skipped"]=1
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"UNRECONCILED")
        snapshot["Patch Log"][-1]["skipped"]=0
        snapshot["DocPerm"][1]["import"]=1
        self.assertEqual(compare(baseline,scope["recovery_state"](snapshot)),"UNRECONCILED")
        self.assertEqual(compare(baseline,{}),"UNRECONCILED")

    def test_metadata_observation_read_only_and_evidence_before_writes(self):
        self.assertIn("SET SESSION TRANSACTION READ ONLY",native.OBSERVE)
        self.assertNotIn("db.commit(",native.OBSERVE)
        self.assertNotIn("db.set_value(",native.OBSERVE)
        self.assertNotIn("run_single(",native.OBSERVE)
        source=Path(execute.__file__).read_text()
        self.assertLess(source.index('write("metadata-recovery.json"'),source.index('mark("METADATA_APPLY_ATTEMPTED")'))
        self.assertIn('n["compare_metadata_evidence"]',source)
        self.assertIn("HOLD: Observation only; actual writer boundary and supported recovery require review",source)
        self.assertIn("HOLD: Missing independent prewrite evidence; metadata outcome not reconciled",source)

    def test_successor_cutover_binding(self):
        # Synthetic evidence only, no live host or DB.
        record={k:"retained" for k in ("database","site","network_id","config_sha256","proxy_unit_sha256","proxy_override_sha256","volumes")}
        record["services"]={n:{"id":n} for n in successor.DATA}
        base={"predecessor":successor.OLD_RECORD}
        s={k:getattr(successor,k) for k in ("OLD_RECORD","RELEASE","BACKUP","MANIFEST","APPS","DATA")}
        s["digest"]=lambda obj: successor_review.BASELINE if obj==base else successor.digest(obj)
        saved={**{k:record[k] for k in record if k!="services"},
               "predecessor":successor.OLD_RECORD,"baseline_sha256":successor_review.BASELINE,
               "release":successor.RELEASE,"backup":successor.BACKUP,"manifest":successor.MANIFEST,
               "services":{**record["services"],**{n:{"id":n} for n in successor.APPS}}}
        original={"manifest":"1"*64,"target":successor.OLD_RECORD,"run_id":"2"*32,
                  "class":"daily","captured_at":"2026-12-29T08:22:23.587255+00:00"}
        cutover={"receipt":original,"normalized_sql":"3"*64}
        binding={"predecessor":successor.OLD_RECORD,"baseline":successor_review.BASELINE,
                 "successor":s["digest"](saved),"cutover_checkpoint":original,"post_metadata_sql":"4"*64}
        validate=successor_review.validate_binding
        phases=recovery.SEQUENCES[0]
        self.assertEqual(validate(s,record,base,saved,binding,cutover,phases,original),"EXISTING")
        new=dict(original,**{"class":"pre-upgrade"},run_id="5"*32,manifest="6"*64,captured_at="2027-01-02T03:00:00+00:00")
        self.assertEqual(validate(s,record,base,saved,dict(binding,cutover_checkpoint=new),
            dict(cutover,receipt=new),recovery.SEQUENCES[1],original),"CONDITIONAL")
        for bad_binding,bad_cutover,bad_phases in [
            (dict(binding,successor="0"*64),cutover,phases),
            (dict(binding,post_metadata_sql="bad"),cutover,phases),
            (binding,dict(cutover,normalized_sql="bad"),phases),
            (binding,dict(cutover,receipt=new),phases),
            (dict(binding,cutover_checkpoint=new),dict(cutover,receipt=new),phases),
            (dict(binding,cutover_checkpoint=dict(new,**{"class":"daily"})),
             dict(cutover,receipt=dict(new,**{"class":"daily"})),recovery.SEQUENCES[1]),
            (binding,cutover,phases[:-1]),
            (binding,cutover,recovery.SEQUENCES[1]),
        ]:
            with self.assertRaises(RuntimeError):
                validate(s,record,base,saved,bad_binding,bad_cutover,bad_phases,original)

    def test_successor_admission_is_review_only(self):
        source=Path(successor_review.__file__).read_text()
        self.assertIn('record["database"],"check",dbip',source)
        self.assertNotIn('record["database"],"apply",dbip',source)
        self.assertNotIn("db.commit(",source)
        self.assertNotIn('systemctl',source)
        self.assertIn('"import_authorized":False',source)
        self.assertIn('"current_backup_freshness":"NOT_ESTABLISHED"',source)


    def test_fresh_successor_checkpoint_evidence(self):
        old={"manifest":"1"*64,"target":"2"*64,"run_id":"3"*32,
             "class":"daily","captured_at":"2026-12-29T08:22:23.587255+00:00"}
        fresh=dict(old,**{"class":"pre-upgrade"},manifest="4"*64,target="5"*64,run_id="6"*32,
                   captured_at="2027-01-02T04:02:00+00:00")
        state={k:"7"*64 for k in ("normalized_sql","configuration","public_files","private_files")}
        args=dict(successor_id=fresh["target"],cutover=old,local=fresh,nas=dict(fresh),
                  held_since="2027-01-02T04:01:00+00:00",observed_at="2027-01-02T04:03:00+00:00",
                  backup_state=state,live_state=dict(state))
        check=successor_review.validate_fresh_checkpoint
        self.assertEqual(check(**args),{"checkpoint_evidence":"MATCH","import_authorized":False})
        for changes in (
            {"local":old,"nas":old},
            {"local":dict(fresh,**{"class":"daily"}),"nas":dict(fresh,**{"class":"daily"})},
            {"nas":dict(fresh,manifest="8"*64)},
            {"local":dict(fresh,target=old["target"]),"nas":dict(fresh,target=old["target"])},
            {"local":dict(fresh,run_id=old["run_id"]),"nas":dict(fresh,run_id=old["run_id"])},
            {"held_since":"2027-01-02T04:02:01+00:00"},
            {"observed_at":"2027-01-02T04:01:59+00:00"},
            {"observed_at":"2027-01-02T04:03:00"},
            {"live_state":dict(state,normalized_sql="8"*64)},
            {"live_state":dict(state,private_files="8"*64)},
            {"live_state":dict(state,configuration="8"*64)},
            {"backup_state":{"normalized_sql":"7"*64}},
        ):
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                check(**dict(args,**changes))

    def test_interrupted_import_observation_never_authorizes_retry(self):
        before={"equipment":["1"*64,"2"*64],"follows":["3"*64],"schema":"4"*64,"queues":"5"*64}
        check=successor_review.classify_import_observation
        for observed,verified,held,expected in (
            (dict(before),False,True,"ORIGINAL_BASELINE_MATCH"),
            (None,True,True,"FINAL_BATCH_VERIFIED"),
            (None,False,True,"HOLD_UNRECONCILED"),
            (dict(before),True,True,"HOLD_UNRECONCILED"),
            (dict(before,queues="6"*64),False,True,"HOLD_UNRECONCILED"),
            (dict(before),False,False,"HOLD_UNRECONCILED"),
            (None,True,False,"HOLD_UNRECONCILED"),
        ):
            with self.subTest(expected=expected,verified=verified,held=held):
                self.assertEqual(check(before=before,observed=observed,final_verified=verified,
                                       writer_hold_verified=held),
                                 {"category":expected,"retry_authorized":False,"restore_authorized":False})
        self.assertEqual(check(before={},observed=None,final_verified=True,writer_hold_verified=True)["category"],
                         "HOLD_UNRECONCILED")


    def test_prewrite_recovery_sequence_and_failure_boundaries(self):
        originals={n:str(i+1)*64 for i,n in enumerate(recovery.APPS)}
        candidates={n:str(i+4)*64 for i,n in enumerate(recovery.APPS)}
        seq=recovery.SEQUENCES[0]
        phases=seq[:seq.index("START_FRONTEND_PASS")+1]
        names=["%03d-%s"%(i,p) for i,p in enumerate(phases,1)]
        files={"predecessor.json","baseline.json","cutover-checkpoint.json"}|{n+".id" for n in candidates}
        class Adapter:
            def __init__(self,fail=None):
                self.running=set(candidates.values())
                self.calls=[]; self.fail=fail
            def admit(self,old,new,active):
                assert old==originals and new==candidates and active==self.running
            def assert_held(self,active):
                assert active==self.running
            def stop_candidate(self,n,cid):
                assert cid==candidates[n] and cid in self.running
                self.calls.append(("stop",n))
                self.running.remove(cid)
                if self.fail==("stop",n):
                    raise RuntimeError("Interrupted stop after effect")
            def start_original(self,n,cid):
                assert cid==originals[n] and not self.running&set(candidates.values())
                self.calls.append(("start",n))
                self.running.add(cid)
                if self.fail==("start",n):
                    raise RuntimeError("Interrupted start after effect")
            def verify_original_held(self,old,new):
                assert self.running==set(old.values()) and new==candidates
        expected=[("stop",n) for n in reversed(recovery.APPS)]+[("start",n) for n in recovery.APPS]
        def run(adapter,marks,**changes):
            args=dict(journal_names=names,receipts=files,originals=originals,candidates=candidates,
                      running=set(candidates.values()),adapter=adapter,mark=marks.append)
            return recovery.recover_prewrite_held(**dict(args,**changes))
        a=Adapter();marks=[]
        self.assertEqual(run(a,marks),{"state":"ORIGINAL_READY_HELD","public_reopen_authorized":False,
                                      "database_restore_authorized":False})
        self.assertEqual(a.calls,expected)
        self.assertEqual(marks[-1],"ORIGINAL_READY_HELD")
        for index,fail in enumerate(expected):
            a=Adapter(fail);marks=[]
            with self.subTest(fail=fail),self.assertRaises(RuntimeError):
                run(a,marks)
            self.assertEqual(a.calls,expected[:index+1])
            self.assertTrue(marks[-1].endswith("_ATTEMPTED"))
        for changes in (
            {"running":set(originals.values())},
            {"candidates":dict(candidates,backend=originals["backend"])},
            {"receipts":files-{"frontend.id"}},
            {"journal_names":names+["%03d-METADATA_APPLY_ATTEMPTED"%(len(names)+1)],
             "receipts":files|{"protected-sha256"}},
        ):
            a=Adapter();marks=[]
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                run(a,marks,**changes)
            self.assertEqual(a.calls,[])
            self.assertEqual(marks,[])


    def test_prewrite_recovery_exact_inventory(self):
        original={n:str(i+1)*64 for i,n in enumerate(recovery.APPS)}
        candidate={n:str(i+4)*64 for i,n in enumerate(recovery.APPS)}
        fixed={str(i)*64 for i in (7,8,9)}|{"a"*64}
        data={str(i)*64 for i in (7,8,9)}
        active=data|{candidate["backend"]}
        objects={cid:cid in active for cid in set(original.values())|set(candidate.values())|fixed}
        args=dict(originals=original,candidates=candidate,fixed=fixed,observed=objects,
                  endpoints=active,data=data)
        check=recovery.reconcile_prewrite_inventory
        self.assertEqual(check(**args),{candidate["backend"]})
        for changes in (
            {"observed":dict(objects,**{"b"*64:False})},
            {"observed":{cid:v for cid,v in objects.items() if cid!=candidate["frontend"]}},
            {"observed":dict(objects,**{original["backend"]:True})},
            {"observed":dict(objects,**{"a"*64:True})},
            {"endpoints":active|{candidate["websocket"]}},
            {"endpoints":active-{candidate["backend"]}},
            {"candidates":dict(candidate,backend=original["backend"])},
        ):
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                check(**dict(args,**changes))


    def test_bounded_candidate_stop_scope_and_outcome(self):
        cid="4"*64
        candidates={"backend":cid}
        initial={"Id":cid,"Image":"candidate","RestartCount":0,
                 "State":{"Running":True,"OOMKilled":False,"StartedAt":"epoch"}}
        final=dict(initial,State=dict(initial["State"],Running=False,ExitCode=137))
        def exercise(**changes):
            calls=[];attempted=set()
            seen=[]
            def inspect(v):
                self.assertEqual(v,cid)
                seen.append(v)
                return initial if len(seen)==1 else final
            def run(command,timeout):
                calls.append((command,timeout))
            args=dict(docker=("docker","--host","unix:///var/run/docker.sock"),name="backend",
                      cid=cid,candidates=candidates,running={cid},inspect=inspect,
                      run=run,guard=lambda:None,attempted=attempted)
            return recovery.bounded_candidate_stop(**dict(args,**changes)),calls,attempted
        code,calls,attempted=exercise()
        self.assertEqual(code,137)
        self.assertEqual(calls,[(("docker","--host","unix:///var/run/docker.sock","stop","--time","20",cid),45)])
        self.assertEqual(attempted,{cid})
        for changes in ({"name":"db"},{"cid":"5"*64},{"running":set()},
                        {"attempted":{cid}},{"docker":("docker",)}):
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                exercise(**changes)
        def fail(command,timeout):
            raise RuntimeError("uncertain stop")
        with self.assertRaises(RuntimeError):
            exercise(run=fail)
        for state in (dict(final["State"],OOMKilled=True),
                      dict(final["State"],Running=True),
                      dict(final["State"],ExitCode=1)):
            bad=dict(final,State=state)
            seen=[]
            def inspect(v):
                seen.append(v)
                return initial if len(seen)==1 else bad
            with self.assertRaises(RuntimeError):
                exercise(inspect=inspect)


    def test_completed_recovery_journal_exactness(self):
        candidates={n:str(i+4)*64 for i,n in enumerate(recovery.APPS)}
        active={candidates["backend"],candidates["websocket"]}
        markers,stopped=recovery.completed_recovery_sequence(candidates,active)
        self.assertEqual(stopped,{"backend","websocket"})
        self.assertEqual(markers,[
            "001-PREWRITE_RECOVERY_ATTEMPTED",
            "002-STOP_CANDIDATE_WEBSOCKET_ATTEMPTED","003-STOP_CANDIDATE_WEBSOCKET_PASS",
            "004-STOP_CANDIDATE_BACKEND_ATTEMPTED","005-STOP_CANDIDATE_BACKEND_PASS",
            "006-START_ORIGINAL_BACKEND_ATTEMPTED","007-START_ORIGINAL_BACKEND_PASS",
            "008-START_ORIGINAL_WEBSOCKET_ATTEMPTED","009-START_ORIGINAL_WEBSOCKET_PASS",
            "010-START_ORIGINAL_FRONTEND_ATTEMPTED","011-START_ORIGINAL_FRONTEND_PASS",
            "012-ORIGINAL_READY_HELD"])
        exits={"backend":0,"websocket":137}
        check=recovery.validate_completed_recovery_files
        self.assertTrue(check(candidates,active,markers,exits))
        for bad_markers,bad_exits in (
            (markers[:-1],exits),(markers[::-1],exits),
            (markers+["013-REOPEN_ATTEMPTED"],exits),
            (markers,{"backend":0}),(markers,dict(exits,frontend=0)),
            (markers,dict(exits,websocket=1)),(markers,dict(exits,backend=False)),
        ):
            with self.subTest(markers=bad_markers,exits=bad_exits),self.assertRaises(RuntimeError):
                check(candidates,active,bad_markers,bad_exits)
        with self.assertRaises(RuntimeError):
            recovery.completed_recovery_sequence(candidates,{"9"*64})


    def test_activation_recovery_consumption_binding(self):
        receipt={"run_id":"1"*32,"container_id":"2"*64,
                 "approved_at":"2027-01-02T03:00:00+00:00",
                 "expires_at":"2027-01-02T04:00:00+00:00"}
        marker={"receipt_sha256":"3"*64,"run_id":"1"*32,"container_id":"2"*64,
                "attempted_at":"2027-01-02T03:05:00+00:00"}
        check=recovery.validate_consumed_activation
        args=dict(receipt_sha256="3"*64,run_id="1"*32,container_id="2"*64)
        self.assertTrue(check(receipt,marker,**args))
        for changes in ({"receipt_sha256":"4"*64},{"run_id":"5"*32},
                        {"container_id":"6"*64},{"attempted_at":"2027-01-02T04:00:00+00:00"},
                        {"attempted_at":"2027-01-02T02:59:59+00:00"},
                        {"attempted_at":"2027-01-02T03:05:00"},
                        {"attempted_at":None},{"extra":True}):
            with self.subTest(changes=changes),self.assertRaises(RuntimeError):
                check(receipt,dict(marker,**changes),**args)


    def test_recovered_public_sequence_failure_and_approval_boundaries(self):
        names=["held","confirm","held","RECOVERED_PUBLIC_ADMISSION_ATTEMPTED",
               "REOPEN_ATTEMPTED","open","https","HTTPS_PASS","login","identity",
               "NAMED_LOGIN_CONFIRMED","RECOVERED_PUBLIC_RESUMED"]
        def exercise(fail=None,hold_fails=False):
            events=[]
            def event(name):
                events.append(name)
                if name==fail or (name=="hold" and hold_fails):
                    raise RuntimeError(name)
            kwargs=dict(verify_held=lambda:event("held"),confirm=lambda:event("confirm"),
                open_ingress=lambda:event("open"),verify_public=lambda:event("https"),
                confirm_login=lambda:event("login"),verify_identity=lambda:event("identity"),
                hold_on_failure=lambda:event("hold"),mark=event)
            if fail is None:
                result=recovery.recovered_public_sequence(**kwargs)
                self.assertEqual(result,{"state":"RECOVERED_PUBLIC_RESUMED",
                    "database_restore_authorized":False,"import_authorized":False})
                self.assertEqual(events,names)
            else:
                with self.assertRaises(RuntimeError) as error:
                    recovery.recovered_public_sequence(**kwargs)
                i=names.index(fail)
                self.assertEqual(events,names[:i+1]+(["hold"] if i>=5 else []))
                if hold_fails:
                    self.assertIn("ingress hold unverified",str(error.exception))
        exercise()
        for fail in ("held","confirm","RECOVERED_PUBLIC_ADMISSION_ATTEMPTED",
                     "REOPEN_ATTEMPTED","open","https","HTTPS_PASS","login",
                     "identity","NAMED_LOGIN_CONFIRMED","RECOVERED_PUBLIC_RESUMED"):
            with self.subTest(fail=fail):
                exercise(fail)
        exercise("https",True)


    def test_metadata_recovery_schema_comparison_scope(self):
        local=__import__("capture_local")
        cmd=execute.comparison_dump_command(local,"1"*64,"fixture",exclude=execute.CHANGED)
        for table in execute.CHANGED:
            self.assertIn("--ignore-table='fixture."+table+"'",cmd[7])
        ddl=execute.comparison_dump_command(local,"1"*64,"fixture",schema_only=True)
        self.assertIn("--no-data",ddl[7])
        self.assertNotIn("--ignore-table",ddl[7])
        for kwargs in ({"exclude":("tabUser",)},{"exclude":("tabDocType","tabDocType")},
                       {"exclude":execute.CHANGED,"schema_only":True}):
            with self.assertRaises(RuntimeError):
                execute.comparison_dump_command(local,"1"*64,"fixture",**kwargs)
        source=Path(execute.__file__).read_text()
        self.assertLess(source.index('write("schema-sha256"'),source.index('mark("METADATA_APPLY_ATTEMPTED")'))


    def test_recovery_caller_pin_and_route(self):
        raw=(Path(__file__).parent/"equipment_activation_recovery_review.py").read_bytes()
        self.assertEqual(hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest(),
                         execute.RECOVERY_PIN)
        category="PREWRITE_REPLACEMENT_REVIEW"
        clean={"predecessor.json","baseline.json","cutover-checkpoint.json","backend.id"}
        recovered=clean|{"prewrite-recovery"}
        route=execute.recovery_route
        self.assertEqual(route("review-prewrite",category,clean,False),"admit_prewrite_recovery")
        self.assertEqual(route("recover-prewrite-held",category,clean,False),"execute_prewrite_recovery_held")
        self.assertEqual(route("review-recovered-original",category,recovered,True),"review_recovered_original")
        self.assertEqual(route("resume-recovered-public",category,recovered,True),"resume_recovered_original_public")
        for mode in execute.RECOVERY_MODES:
            appropriate=recovered if mode in execute.RECOVERY_MODES[2:] else clean
            done=appropriate==recovered
            for bad in ("metadata-recovery.json","protected-sha256","schema-sha256",
                        "successor.json","recovered-public-admission","PASS"):
                with self.assertRaises(RuntimeError):
                    route(mode,category,appropriate|{bad},done)
            for other in ("METADATA_OUTCOME_REVIEW","PATCH_OUTCOME_REVIEW",
                          "PUBLIC_ADMISSION_REVIEW","HOLD_UNRECONCILED"):
                with self.assertRaises(RuntimeError):
                    route(mode,other,appropriate,done)
        for mode,files,done in (("recover-prewrite-held",recovered,False),
                                ("resume-recovered-public",recovered,False),
                                ("resume-recovered-public",clean,False)):
            with self.assertRaises(RuntimeError):
                route(mode,category,files,done)

    def test_exact_embedded_recovery_lock_contract(self):
        # Fresh isolated process: load the exact historical embedded modules,
        # not the similarly named standalone modules imported by the suite.
        code=r"""
import ast
import hashlib
import os
from pathlib import Path
import runpy
import sys
import tempfile

root=Path(sys.argv[1])
def git_blob(p):
    b=p.read_bytes()
    return hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest()

bundle=root/"first_capture_bundle.py"
assert git_blob(bundle)=="f3029ee076daf6879491ac9d7051b401c3c696f1"
b=runpy.run_path(str(bundle),run_name="review_bundle")
modules=b["load_modules"]()
e=runpy.run_path(str(root/"equipment_activation_execute.py"),run_name="review_executor")
helper=root/"hold_resume.py"
assert git_blob(helper)==e["RECOVERY_LOCK_PIN"]
embedded=next(s for n,p,s in b["SOURCES"] if n=="hold_resume")
def lock_ast(source):
    return next(n for n in ast.parse(source).body
                if isinstance(n,ast.FunctionDef) and n.name=="exclusive_lock")
old_ast=lock_ast(embedded)
new_ast=lock_ast(helper.read_text())
yields=[n for n in ast.walk(old_ast) if isinstance(n,ast.Yield)]
assert len(yields)==1 and yields[0].value is None
yields[0].value=ast.Name(id="fd",ctx=ast.Load())
assert ast.dump(old_ast)==ast.dump(new_ast), "Lock checks changed beyond returned descriptor"
sc=modules["service_control"]
old=sc.exclusive_lock
select=e["select_maintenance_lock"]
assert select("check",None,modules) is old
for mode in e["RECOVERY_MODES"]:
    lock=select(mode,str(helper),modules)
    assert sc.exclusive_lock is old
    assert lock.__module__=="activation_library"
    with tempfile.TemporaryDirectory(prefix="ccpc-lock-review-") as d:
        path=Path(d)/"maintenance.lock"
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        os.close(fd)
        def rejects(fn, target, exception):
            try:
                with fn(target):
                    raise AssertionError("Unexpected lock admission")
            except exception:
                pass
        with old(path) as historic:
            assert historic is None
            rejects(lock,path,BlockingIOError)
        with lock(path) as held:
            assert type(held) is int
            s=os.fstat(held)
            p=path.lstat()
            assert (s.st_dev,s.st_ino)==(p.st_dev,p.st_ino)
            rejects(old,path,BlockingIOError)
            rejects(lock,path,BlockingIOError)
        try:
            os.fstat(held)
        except OSError:
            pass
        else:
            raise AssertionError("Descriptor leaked")
        with lock(path) as held2:
            assert type(held2) is int
        path.chmod(0o644)
        rejects(lock,path,RuntimeError)
        path.chmod(0o600)
        alias=Path(d)/"alias"
        alias.symlink_to(path)
        rejects(lock,alias,OSError)
        wrong=Path(d)/"wrong.py"
        wrong.write_text("raise AssertionError('unreviewed source executed')")
        for kind, source in (("review-prewrite",str(wrong)),("review-prewrite",None),
                             ("check",str(helper))):
            try:
                select(kind,source,modules)
            except RuntimeError:
                pass
            else:
                raise AssertionError("Unexpected recovery source admission")
print("PASS: Exact historical embedded lock and pinned recovery descriptor interoperate")
"""
        p=subprocess.run([sys.executable,"-I","-B","-c",code,str(Path(__file__).parent)],
                         capture_output=True,text=True,timeout=30)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertIn("PASS: Exact historical embedded lock",p.stdout)


    def test_held_metadata_journal_and_outcome(self):
        end=recovery.END
        for sequence in recovery.SEQUENCES:
            for index,phase in enumerate(end[:6]):
                prefix=sequence[:sequence.index("METADATA_APPLY_ATTEMPTED")+index+1]
                markers=["%03d-%s"%(i,n) for i,n in enumerate(prefix,1)]
                self.assertEqual(execute.held_metadata_phase(markers),phase)
                with self.assertRaises(RuntimeError):
                    execute.held_metadata_phase(markers[1:])
            with self.assertRaises(RuntimeError):
                execute.held_metadata_phase(["%03d-%s"%(i,n) for i,n in enumerate(sequence,1)])
        expected={
            "METADATA_APPLY_ATTEMPTED":("ORIGINAL_METADATA","METADATA_COMMITTED_PATCH_ABSENT"),
            "METADATA_APPLY_PASS":("METADATA_COMMITTED_PATCH_ABSENT",),
            "PATCH_ATTEMPTED":("METADATA_COMMITTED_PATCH_ABSENT","METADATA_COMMITTED_PATCH_PRESENT"),
            "PATCH_PASS":("METADATA_COMMITTED_PATCH_PRESENT",),
            "CANDIDATE_READY":("METADATA_COMMITTED_PATCH_PRESENT",),
            "SUCCESSOR_RECORDED":("METADATA_COMMITTED_PATCH_PRESENT",),
        }
        for phase,allowed in expected.items():
            for observation in ("ORIGINAL_METADATA","METADATA_COMMITTED_PATCH_ABSENT",
                                "METADATA_COMMITTED_PATCH_PRESENT","UNRECONCILED"):
                if observation in allowed:
                    self.assertEqual(execute.held_metadata_outcome(phase,observation),observation)
                else:
                    with self.assertRaises(RuntimeError):
                        execute.held_metadata_outcome(phase,observation)

    def test_guarded_metadata_evidence_order_and_drift(self):
        def run(fail=None,drift=False):
            calls=[]
            state={"fingerprint":"a"}
            def event(name):
                calls.append(name)
                if name==fail:
                    raise RuntimeError("synthetic stop")
            def observe():
                event("observe")
                return dict(state)
            def compare():
                event("compare")
                if drift:
                    state["fingerprint"]="b"
            kwargs=dict(guard=lambda:event("guard"),observe=observe,compare_sql=compare,
                        classify=lambda _: "METADATA_COMMITTED_PATCH_PRESENT",phase="PATCH_PASS")
            if fail or drift:
                with self.assertRaises(RuntimeError):
                    execute.guarded_metadata_evidence(**kwargs)
            else:
                self.assertEqual(execute.guarded_metadata_evidence(**kwargs),"METADATA_COMMITTED_PATCH_PRESENT")
            return calls
        self.assertEqual(run(),["guard","observe","guard","compare","guard","observe","guard"])
        self.assertEqual(run(fail="guard"),["guard"])
        self.assertEqual(run(fail="compare"),["guard","observe","guard","compare"])
        self.assertEqual(run(drift=True),["guard","observe","guard","compare","guard","observe","guard"])


if __name__=="__main__":
    unittest.main()
