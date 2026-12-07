import unittest, tempfile, threading, hashlib, json
from pathlib import Path
from unittest.mock import patch, Mock
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.exceptions import InvalidSignature
import offvox_update as u
import update_helper as h

class Updates(unittest.TestCase):
    def test_versions(self):
        self.assertGreater(u.number("1.10.0"),u.number("1.9.11"))
        for v in ("1.2.3-beta","1.2","1.02.3","../../1"):
            with self.assertRaises(ValueError):u.number(v)
        for url in ("http://gitee.com","https://gitee.com.evil.test","https://evil.com@gitee.com"):
            with self.assertRaises(ValueError):list(u.stream(url,4))

    def test_download(self):
        key=Ed25519PrivateKey.generate()
        def item(name):
            return dict(filename="OffVox-v1.3.1-"+name+".zip",size=3,sha256=hashlib.sha256(b"abc").hexdigest())
        data=dict(app="OffVox",version="1.3.1",platform="windows",arch="x64",model=item("Models"),**item("Windows-x64"))
        data["signature"]=key.sign(u.canonical(data)).hex()
        with patch.object(u,"PUBLIC",key.public_key().public_bytes_raw().hex()),patch.object(u,"stream",return_value=[b"abc"]):
            with self.assertRaises(InvalidSignature):u.verify(dict(data,size=4),"1.3.1")
            with self.assertRaises(ValueError):u.verify(data,"1.3.2")
            cancel=threading.Event()
            with tempfile.TemporaryDirectory() as f:
                self.assertEqual(len(u.fetch(data,Path(f),cancel,Mock())),2)
            with tempfile.TemporaryDirectory() as f:
                cancel.set()
                with self.assertRaises(InterruptedError):u.fetch(data,Path(f),cancel,Mock())
            with tempfile.TemporaryDirectory() as f,patch.object(u,"stream",return_value=[b"xyz"]):
                cancel.clear()
                with self.assertRaises(ValueError):u.fetch(data,Path(f),cancel,Mock())

    def test_prefs(self):
        with tempfile.TemporaryDirectory() as f,patch.object(u,"CONFIG",Path(f)/"prefs.json"):
            u.UpdateBridge().update_preferences(False,"1.5.0")
            state=u.UpdateBridge().update_ready()
            self.assertFalse(state["auto"])
            self.assertEqual(state["skip"],"1.5.0")

    def test_swap(self):
        for healthy in (True,False):
            with tempfile.TemporaryDirectory() as f,patch.object(h.subprocess,"Popen") as launch:
                root=Path(f)
                work=root/".ov-test"
                work.mkdir()
                for d,version in ((root,"old"),(work,"new")):
                    (d/"OffVox.exe").write_text(version)
                    (d/"_internal").mkdir()
                    (d/"_internal/version").write_text(version)
                (root/"user").write_text("keep")
                if healthy:(work/"ready").touch()
                launch.return_value.poll.return_value=None if healthy else 1
                self.assertEqual(h.swap(root,work,1),healthy)
                for name in ("OffVox.exe","_internal/version"):
                    self.assertEqual((root/name).read_text(),"new" if healthy else "old")
                self.assertEqual((root/"user").read_text(),"keep")
