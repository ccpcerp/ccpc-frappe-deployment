"""Synthetic transfer regression. No real backup, guest or credentials."""
import hashlib
import os
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import restore_delivery as d


class DeliveryTests(unittest.TestCase):
    def test_actual_openssl_roundtrip_and_wrong_plaintext(self):
        plain=b"synthetic data only"*31
        secret=b"x"*48
        cipher=d.crypt(plain,secret)
        self.assertNotIn(plain,cipher)
        self.assertEqual(d.crypt(cipher,secret,True),plain)
        with patch.object(d,"SIZE",len(plain)),patch.object(d,"SHA",d.digest(plain)):
            d.exact_plain(plain)
            d.cipher_receipt(cipher,d.digest(cipher),len(cipher))
            with self.assertRaises(RuntimeError):
                d.exact_plain(plain[:-1]+b"x")
            with self.assertRaises(RuntimeError):
                d.cipher_receipt(cipher,"a"*64,len(cipher))

    def test_private_file_exclusive_and_symlink(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root)
            p=root/"test"
            d.write_private(p,b"fixture")
            self.assertEqual(d.read_private(p,10),b"fixture")
            with self.assertRaises(FileExistsError):
                d.write_private(p,b"other")
            (root/"link").symlink_to(p)
            with self.assertRaises(OSError):
                d.read_private(root/"link",10)

    def test_framed_stream_and_guest_ack(self):
        data=b"Salted__"+b"ciphertext fixture"*190
        sha=d.digest(data)
        nonce="a"*32
        a,b=socket.socketpair()
        errors=[]
        with a,b,patch.object(d,"SIZE",len(data)-16):
            def recv():
                try:
                    wire=d.Wire(b.fileno(),5)
                    self.assertEqual(d.receive_stream(wire,nonce,sha,len(data)),data)
                    wire.put(d.PREFIX+"COMPLETE "+nonce+" "+d.SHA)
                except Exception as exc:
                    errors.append(exc)
                    b.shutdown(socket.SHUT_RDWR)
            t=threading.Thread(target=recv)
            t.start()
            d.send_stream(d.Wire(a.fileno(),5),data,nonce,sha,len(data))
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(errors,[])

    def test_wrong_sequence_and_hello_rejected(self):
        a,b=socket.socketpair()
        with a,b,patch.object(d,"SIZE",16):
            wire=d.Wire(b.fileno(),1)
            a.sendall(b"#CCPC7C HELLO wrong\n")
            with self.assertRaises(RuntimeError):
                d.receive_stream(wire,"a"*32,"b"*64,32)

    def test_no_uncommented_wire_output(self):
        a,b=socket.socketpair()
        with a,b:
            wire=d.Wire(a.fileno(),1)
            for bad in ("not a comment","#CCPC7C a\nbad","#CCPC7C a\r"):
                with self.assertRaises(RuntimeError):
                    wire.put(bad)

    def test_wrong_scope_stops_before_host(self):
        with patch.object(d,"guard_root") as guard:
            with self.assertRaises(RuntimeError):
                d.release("wrong")
            guard.assert_not_called()
        with patch.object(d,"guest_guard") as guard:
            with self.assertRaises(RuntimeError):
                d.receive("wrong","a"*64,d.SIZE)
            guard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
