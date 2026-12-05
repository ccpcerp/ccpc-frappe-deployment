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

    def test_modified_source_rejected(self):
        original=Path(__file__).with_name("restore_managed_guest.py").read_bytes()
        with self.assertRaisesRegex(RuntimeError,"blob mismatch"):
            m.transformed(original+b"\n")


if __name__=="__main__":
    unittest.main()
