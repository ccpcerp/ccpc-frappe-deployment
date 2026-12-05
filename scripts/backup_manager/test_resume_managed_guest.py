import ast
from pathlib import Path
import unittest
import resume_managed_guest as m


class ResumeTests(unittest.TestCase):
    def test_exact_transform_compiles(self):
        original=Path(__file__).with_name("restore_managed_guest.py").read_bytes()
        s=m.transformed(original)
        compile(s,"resume","exec")
        self.assertIn('write(WORK/"resume-started"',s)
        self.assertIn("Existing application account; preserve",s)
        self.assertIn("Original lab fingerprint changed",s)
        self.assertNotIn('docker("network","create"',s)
        self.assertNotIn('docker("volume","create"',s)
        self.assertNotIn('create("db",DB',s)
        self.assertEqual(s.count("    sqlroot(sql)\n"),1)
        self.assertLess(s.index('write(WORK/"resume-started"'),s.index("    sqlroot(sql)\n"))
        self.assertIn("New DB instance not empty",s)
        ast.parse(s)

    def test_mount_order_only_is_ignored(self):
        import json
        from copy import deepcopy
        original=Path(__file__).with_name("restore_managed_guest.py").read_bytes()
        s=m.transformed(original)
        node=next(n for n in ast.parse(s).body if isinstance(n,ast.FunctionDef) and n.name=="old_state")
        mounts=[{"Source":"/a","Destination":"/x","RW":True},{"Source":"/b","Destination":"/y","RW":False}]
        obj={"Name":"/lab","Id":"id","Image":"img","State":{"StartedAt":"start","Running":False},"Mounts":mounts}
        def need(ok,msg):
            if not ok:
                raise RuntimeError(msg)
        g={"OLD":["lab"],"inspect":lambda n:obj,"need":need,"json":json}
        exec(compile(ast.Module(body=[node],type_ignores=[]),"fingerprint","exec"),g)
        baseline=g["old_state"]()
        obj["Mounts"]=list(reversed(mounts))
        self.assertEqual(g["old_state"](),baseline)
        obj["Mounts"]=deepcopy(mounts)
        obj["Mounts"][0]["RW"]=False
        self.assertNotEqual(g["old_state"](),baseline)
        obj["Mounts"]=mounts+[mounts[0]]
        self.assertNotEqual(g["old_state"](),baseline)
        obj["Mounts"]=mounts
        obj["State"]["StartedAt"]="changed"
        self.assertNotEqual(g["old_state"](),baseline)
        obj["State"]["StartedAt"]="start"
        obj["State"]["Running"]=True
        with self.assertRaisesRegex(RuntimeError,"not stopped"):
            g["old_state"]()
        self.assertIn('row[3]=sorted(row[3],key=lambda m:json.dumps(m,sort_keys=True))',s)
        self.assertIn('need(recorded==json.loads(json.dumps(old))',s)
        self.assertIn('need(old_state()==old',s)

    def test_modified_source_rejected(self):
        original=Path(__file__).with_name("restore_managed_guest.py").read_bytes()
        with self.assertRaisesRegex(RuntimeError,"blob mismatch"):
            m.transformed(original+b"\n")


if __name__=="__main__":
    unittest.main()
