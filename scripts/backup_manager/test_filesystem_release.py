import unittest
from pathlib import Path
from unittest.mock import patch
from boot_identity import digest
from filesystem_release import mount_view,verify

def line(mid=40,parent=31,root="/",point="/fixture",opts="rw",superopts="rw",dev="7:1",fs="ext4"):
    return f"{mid} {parent} {dev} {root} {point} {opts} - {fs} /dev/test {superopts}\n"

class FileReleaseTests(unittest.TestCase):
    def setUp(self):
        self.scope=dict(schema=1,boot_id="00000000-0000-0000-0000-000000000001",
                        namespace=[1,2],root="/fixture",protected="/",device="7:1",
                        protected_device="8:1",fstype="ext4",inode=[3,4],mount=[40,31],
                        views=[dict(process=[101,102,1,2],mount=[40,31])])
        self.pin=digest(self.scope)
    def view(self,text,mode="rw"):
        return mount_view(text,Path("/fixture"),"7:1","ext4",mode)
    def test_mount_modes_and_identity(self):
        self.assertEqual(self.view(line()),[40,31])
        self.assertEqual(self.view(line(opts="ro",superopts="ro"),"ro"),[40,31])
        for row in (line(opts="ro"),line(superopts="ro"),line(root="/subtree"),
                    line(dev="8:1"),line(fs="xfs"),line(point="/missing")):
            with self.assertRaises(RuntimeError): self.view(row)
    def test_alias_nested_stack_rejected(self):
        for row in (line()+line(mid=41,point="/alias"),
                    line()+line(mid=41,point="/fixture/private",dev="8:2"),
                    line()+line(mid=41)):
            with self.assertRaises(RuntimeError): self.view(row)
    def test_release_not_authorization(self):
        with patch("filesystem_release.observe",return_value=self.scope) as observer:
            result=verify(self.scope,self.pin)
            self.assertTrue(result["readwrite_observed"])
            self.assertTrue(result["enrolled_views_verified"])
            self.assertFalse(result["all_barriers_clear"])
            self.assertFalse(result["writers_independently_excluded"])
            self.assertFalse(result["authorized"])
            self.assertEqual(observer.call_count,2)
    def test_replacement_on_second_observation(self):
        changed=dict(self.scope,mount=[41,31])
        with patch("filesystem_release.observe",side_effect=[self.scope,changed]):
            with self.assertRaisesRegex(RuntimeError,"mount instance"): verify(self.scope,self.pin)
    def test_scope_pin_and_inventory(self):
        with patch("filesystem_release.observe") as obs:
            for scope,pin in ((self.scope,"0"*64),
                              (dict(self.scope,views=[]),None),
                              (dict(self.scope,views=self.scope["views"]*2),None),
                              (dict(self.scope,fstype="tmpfs"),None)):
                with self.assertRaises(RuntimeError): verify(scope,pin or digest(scope))
            obs.assert_not_called()

if __name__=="__main__": unittest.main()
