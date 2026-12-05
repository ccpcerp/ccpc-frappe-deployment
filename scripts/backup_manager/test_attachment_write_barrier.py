import unittest
from pathlib import Path
from attachment_write_barrier import check_mounts,parse_mountinfo,BoundaryError


def line(point="/fixture",options="ro",super_options="ro",root="/",device="7:1",fstype="ext4"):
    return "40 31 "+device+" "+root+" "+point+" "+options+" - "+fstype+" /dev/test "+super_options+"\n"


class BoundaryTests(unittest.TestCase):
    def check(self,text):
        return check_mounts(parse_mountinfo(text),Path("/fixture"),"7:1","8:1")

    def test_whole_filesystem_readonly(self):
        self.assertEqual(self.check(line()+line("/alias",options="rw")).device,"7:1")

    def test_bind_only_rejected(self):
        with self.assertRaisesRegex(BoundaryError,"Whole filesystem"):
            self.check(line(super_options="rw"))

    def test_nested_and_shared_rejected(self):
        with self.assertRaisesRegex(BoundaryError,"Nested"):
            self.check(line()+line("/fixture/private",device="7:2"))
        with self.assertRaisesRegex(BoundaryError,"dedicated"):
            check_mounts(parse_mountinfo(line()),"/fixture","7:1","7:1")

    def test_subtree_and_writable_alias_rejected(self):
        with self.assertRaises(BoundaryError):
            self.check(line(root="/subtree"))
        with self.assertRaisesRegex(BoundaryError,"alias"):
            self.check(line()+line("/alias",super_options="rw"))

    def test_escaped_mountpoint(self):
        self.assertEqual(parse_mountinfo(line(r"/fixture\040path"))[0].point,Path("/fixture path"))


if __name__=="__main__":
    unittest.main()
