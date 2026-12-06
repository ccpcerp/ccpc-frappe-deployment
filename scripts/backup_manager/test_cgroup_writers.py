import unittest
from unittest.mock import patch
from boot_identity import digest
from cgroup_writers import ids,group_path,verify,verify_group_writers

class CgroupTests(unittest.TestCase):
    def setUp(self):
        self.group=dict(path="/system.slice/fixture.service",identity=[4,5],
                        processes=[[101,102,1,2]])
        self.scope=dict(schema=1,boot_id="00000000-0000-0000-0000-000000000001",
                        hierarchy=[1,2],filesystem="a"*64,groups=[self.group])
        self.pin=digest(self.scope)
        for target,value in (("kernel_boot_id",self.scope["boot_id"]),
                             ("hierarchy",[1,2]),("observe_leaf",self.group)):
            p=patch("cgroup_writers."+target,return_value=value)
            setattr(self,target,p.start())
            self.addCleanup(p.stop)
    def test_inventory_parser_and_paths(self):
        self.assertEqual(ids("9\n2\n"),[2,9])
        for raw in ("1\n1\n","0\n","bad\n"," 1\n"):
            with self.assertRaises(RuntimeError): ids(raw)
        for path in ("/","/system.slice/../escape","relative","/a//b"):
            with self.assertRaises(RuntimeError): group_path(path)
    def test_exact_membership_not_complete_exclusion(self):
        r=verify(self.scope,self.pin)
        self.assertTrue(r["enrolled_leaf_membership_verified"])
        self.assertFalse(r["complete_writer_inventory_verified"])
        self.assertFalse(r["authorized"])
        self.assertEqual(self.observe_leaf.call_count,2)
    def test_extra_process_and_replaced_group(self):
        for value in (dict(self.group,processes=self.group["processes"]+[[103,104,1,2]]),
                      dict(self.group,identity=[4,6])):
            self.observe_leaf.return_value=value
            with self.assertRaisesRegex(RuntimeError,"membership or identity"):
                verify(self.scope,self.pin)
    def test_scope_pin_and_duplicate_groups(self):
        with self.assertRaises(RuntimeError): verify(self.scope,"0"*64)
        bad=dict(self.scope,groups=[self.group,self.group])
        with self.assertRaises(RuntimeError): verify(bad,digest(bad))
        self.observe_leaf.assert_not_called()
    def test_group_writer_brackets(self):
        with patch("cgroup_writers.verify_writers",return_value={"authorized":False}) as scan:
            r=verify_group_writers(self.scope,self.pin,{},self.scope["filesystem"])
            self.assertTrue(r["enrolled_leaf_membership_verified"])
            self.assertEqual(scan.call_args.args[0]["processes"],self.group["processes"])
            self.assertEqual(self.observe_leaf.call_count,4)
        self.observe_leaf.side_effect=[self.group,self.group,dict(self.group,identity=[4,6])]
        with patch("cgroup_writers.verify_writers",return_value={"authorized":False}):
            with self.assertRaises(RuntimeError):
                verify_group_writers(self.scope,self.pin,{},self.scope["filesystem"])

if __name__=="__main__": unittest.main()
