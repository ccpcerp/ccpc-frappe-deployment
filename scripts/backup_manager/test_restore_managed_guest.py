import gzip
import hashlib
import io
import json
import tarfile
import unittest
from unittest.mock import patch

import restore_managed_guest as m


def tar(rows):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w") as t:
        for name,data in rows:
            x=tarfile.TarInfo(name)
            if data is None:
                x.type=tarfile.DIRTYPE
                t.addfile(x)
            else:
                x.size=len(data)
                t.addfile(x,io.BytesIO(data))
    return out.getvalue()


class RestoreTests(unittest.TestCase):
    def test_attachment_safe(self):
        rows=[("files",None),("files/a",None),("files/a/b",b"data")]
        self.assertEqual(m.attachment_inventory(tar(rows)),dict(rows))

    def test_attachment_unsafe(self):
        for rows in ([("files",None),("files/../x",b"x")],
                     [("files",None),("files/a/b",b"x")],
                     [("files",None),("files/a",b"x"),("files/a",b"y")],
                     [("files",None),("files/a\\b",b"x")]):
            with self.subTest(rows=rows),self.assertRaises(RuntimeError):
                m.attachment_inventory(tar(rows))

    def test_transfer_exact_members(self):
        rows=[(n,b"data") for n in m.MEMBERS]
        self.assertEqual(m.members(tar(rows)),dict(rows))
        for bad in (rows[:-1],rows+[rows[0]],rows+[("../x",b"x")]):
            with self.assertRaises(RuntimeError):
                m.members(tar(bad))

    def test_duplicate_json(self):
        with self.assertRaises(RuntimeError):
            m.json_unique(b'{"x":1,"x":2}')

    def test_manifest_tamper(self):
        with self.assertRaisesRegex(RuntimeError,"Manifest receipt"):
            m.validate(tar([(n,b"data") for n in m.MEMBERS]))

    def test_approval_before_docker(self):
        with patch.object(m.sys,"argv",["restore","wrong"]),patch.object(m,"isolation") as guard:
            with self.assertRaisesRegex(RuntimeError,"Wrong approved"):
                m.main()
            guard.assert_not_called()


if __name__=="__main__":
    unittest.main()
