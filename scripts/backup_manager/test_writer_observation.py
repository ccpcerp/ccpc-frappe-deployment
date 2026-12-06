import os
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from boot_identity import digest
from writer_observation import flags,writable,shared_maps,verify

class WriterTests(unittest.TestCase):
    def setUp(self):
        self.fs={"device":"7:1"}
        self.fs_pin=digest(self.fs)
        self.ident=[101,102,1,2]
        self.scope={"schema":1,"filesystem":self.fs_pin,"processes":[self.ident]}
        self.pin=digest(self.scope)
        self.clear=((tuple(self.ident),((tuple(self.ident),0,0),)),)
    def test_fd_flags_and_device(self):
        file=SimpleNamespace(st_dev=os.makedev(7,1),st_mode=stat.S_IFREG,st_rdev=0)
        block=SimpleNamespace(st_dev=os.makedev(8,1),st_mode=stat.S_IFBLK,st_rdev=os.makedev(7,1))
        self.assertEqual(flags("pos:\t0\nflags:\t0100002\n"),0o100002)
        self.assertTrue(writable(file,os.O_RDWR,(7,1)))
        self.assertTrue(writable(block,os.O_WRONLY,(7,1)))
        self.assertFalse(writable(file,os.O_RDONLY,(7,1)))
        self.assertFalse(writable(file,os.O_PATH,(7,1)))
        self.assertFalse(writable(file,os.O_RDWR,(8,1)))
        with self.assertRaises(RuntimeError): flags("flags: 8")
    def test_maps_shared_deleted_and_private(self):
        text="1000-2000 rw-s 00000000 07:01 9 /deleted (deleted)\n"
        self.assertEqual(shared_maps(text,(7,1)),1)
        self.assertEqual(shared_maps(text.replace("rw-s","rw-p"),(7,1)),0)
        self.assertEqual(shared_maps(text.replace("rw-s","r--s"),(7,1)),0)
        self.assertEqual(shared_maps(text,(8,1)),0)
        with self.assertRaises(RuntimeError): shared_maps("bad",(7,1))
    def test_clean_is_not_authority(self):
        with patch("writer_observation.verify_filesystem") as fs,patch(
                "writer_observation.observe",return_value=self.clear) as scan:
            r=verify(self.scope,self.pin,self.fs,self.fs_pin)
            self.assertTrue(r["writable_handles_absent_in_observations"])
            self.assertFalse(r["complete_writer_inventory_verified"])
            self.assertFalse(r["writers_independently_excluded"])
            self.assertFalse(r["authorized"])
            self.assertEqual(fs.call_count,2)
            self.assertEqual(scan.call_count,2)
    def test_writer_or_changed_observation_denied(self):
        for fd,maps in ((1,0),(0,1)):
            bad=((tuple(self.ident),((tuple(self.ident),fd,maps),)),)
            with patch("writer_observation.verify_filesystem"),patch(
                    "writer_observation.observe",return_value=bad):
                with self.assertRaisesRegex(RuntimeError,"Writable descriptor"):
                    verify(self.scope,self.pin,self.fs,self.fs_pin)
            with patch("writer_observation.verify_filesystem"),patch(
                    "writer_observation.observe",side_effect=[self.clear,bad]):
                with self.assertRaisesRegex(RuntimeError,"observations changed"):
                    verify(self.scope,self.pin,self.fs,self.fs_pin)
    def test_wrong_pin_or_duplicate_inventory(self):
        with patch("writer_observation.verify_filesystem") as fs:
            with self.assertRaises(RuntimeError): verify(self.scope,"0"*64,self.fs,self.fs_pin)
            bad=dict(self.scope,processes=[self.ident,self.ident])
            with self.assertRaises(RuntimeError): verify(bad,digest(bad),self.fs,self.fs_pin)
            fs.assert_not_called()

if __name__=="__main__": unittest.main()
