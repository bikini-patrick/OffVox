import array
import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error

import app
import desktop_app
import offvox_update
import update_helper


class Stability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ff = app.imageio_ffmpeg.get_ffmpeg_exe()

    def test_untrusted_project_gateway_never_silent(self):
        with patch.object(app,"tts_cache_root",return_value=self.root/"cache"):
            api = desktop_app.Api(None,self.root)
        api._window = Mock()
        api._window.create_confirmation_dialog.return_value=False
        settings=dict(provider="OpenAI API",base_url="https://untrusted.invalid/v1")
        project=self.root/"sample.offvox.json"
        project.write_text(json.dumps(dict(ai=settings)))
        with patch.object(api,"_dialog",return_value=[project]),patch.object(
                api,"_job",side_effect=lambda kind,token,load:load()):
            self.assertNotIn("base_url",api.open_project("test")["project"]["ai"])
        with patch.object(api,"_key",return_value="dummy") as key:
            api.save_vision_preference("OpenAI API","model",settings["base_url"])
            with self.assertRaises(ValueError):
                api._vision(settings)
            key.assert_not_called()
            api._window.create_confirmation_dialog.return_value=True
            api._vision(settings)
            api._vision(settings)
            self.assertEqual(api._window.create_confirmation_dialog.call_count,2)
            api._window.create_confirmation_dialog.return_value=False
            with self.assertRaises(ValueError):
                api._vision(dict(settings,base_url="https://untrusted.invalid:8443/v1"))

    def test_cloud_download_and_secrets(self):
        for url in ("http://a.aliyuncs.com","https://evilaliyuncs.com","https://a@x.aliyuncs.com",
                    "https://x.aliyuncs.com:444","https://a.aliyuncs.com.bad.invalid"):
            with self.assertRaises(ValueError):
                app.aliyun_origin(url,audio=True)
        redirect=urllib.error.HTTPError("https://a.aliyuncs.com",302,"redirect",
                                        {"Location":"https://bad.invalid"},io.BytesIO())
        with patch.object(app,"api_open",side_effect=redirect) as opened:
            with self.assertRaises(ValueError):
                app.download_aliyun_audio("https://a.aliyuncs.com/audio?signature=example",self.root/"audio")
            self.assertEqual(opened.call_count,1)
        with self.assertRaises(ValueError):
            app.read_limited(io.BytesIO(b"12345"),4)
        cfg=app.AIProviderConfig("OpenAI API","dummy-secret","https://api.openai.com","model")
        error=urllib.error.HTTPError(cfg.base_url,401,"denied",{},io.BytesIO(b"dummy-secret"))
        with patch.object(app,"api_open",side_effect=error):
            with self.assertRaises(RuntimeError) as caught:
                app.api_chat_completion(cfg,[])
            self.assertNotIn("dummy-secret",str(caught.exception))

    def test_ffmpeg_stderr_and_silent_cancel(self):
        popen=subprocess.Popen
        for body,cancel in [("import sys;sys.stderr.write('x'*2000000);print('progress=end')",False),
                            ("import time;time.sleep(20)",True)]:
            def fake(command,**options):
                return popen([sys.executable,"-c",body],**options)
            start=time.monotonic()
            events=[]
            with patch.object(subprocess,"Popen",side_effect=fake):
                try:
                    app.run_with_progress(["ffmpeg"],1,events.append,
                        cancelled=lambda:time.monotonic()-start>(.25 if cancel else 5))
                    self.assertFalse(cancel)
                    self.assertEqual(events,[1.0])
                except app.RenderCancelled:
                    self.assertTrue(cancel)
            self.assertLess(time.monotonic()-start,6)

    def test_mix_300_real_inputs(self):
        sample=self.root/("c"*64)
        sample.mkdir()
        audio=sample/"audio.mp3"
        app.run([self.ff,"-f","lavfi","-i","sine=frequency=660:duration=0.1",str(audio)])
        cues=[app.Cue(i*.25,i*.25+.2,str(i)) for i in range(300)]
        output=self.root/"mixed.mp3"
        with patch.object(app,"run_with_progress",wraps=app.run_with_progress) as calls:
            app.build_tts_audio(self.ff,75,cues,[audio]*300,output)
            for call in calls.call_args_list:
                self.assertLessEqual(call.args[0].count("-i"),24)
                self.assertLess(len(subprocess.list2cmdline(call.args[0])),32000)
        raw=subprocess.check_output([self.ff,"-v","error","-i",str(output),"-ar","8000","-f","s16le","-"],
                                    creationflags=app.NO_CONSOLE)
        pcm=array.array("h",raw)
        self.assertAlmostEqual(len(pcm)/8000,75,delta=.05)
        for i in range(300):
            self.assertGreater(max(pcm[i*2000:i*2000+800]),100)
            self.assertLess(max(pcm[i*2000+1300:i*2000+1800]),100)

    def test_cross_volume_and_cached_speech(self):
        source=self.root/"temp"
        source.write_bytes(b"x"*2048)
        config=app.TTSProviderConfig(app.TTS_PROVIDER_EDGE,"voice",model="edge-tts")
        original=os.replace
        def same_volume(src,dst):
            self.assertEqual(Path(src).parent,Path(dst).parent)
            original(src,dst)
        with patch.object(app,"tts_cache_root",return_value=self.root),patch.object(
                os,"replace",side_effect=same_volume),patch.object(asyncio,"sleep") as sleep:
            cache=app.cue_cache_dir("a",config,"+10%","+0%","+0Hz")
            cache.mkdir()
            app.publish_cache(source,cache/"audio.mp3")
            rows=[app.Cue(i,i+1,"a") for i in range(100)]
            paths=asyncio.run(app.synthesize_cues(rows,"voice",self.root,self.ff,allow_overflow=True))
            self.assertEqual(len(paths),100)
            sleep.assert_not_called()

    def test_recovery_ack_and_busy_file(self):
        with patch.object(offvox_update,"CONFIG",self.root/"updates.json"):
            draft=self.root/"novel-recovery.txt"
            draft.write_text("测试","utf8")
            api=offvox_update.UpdateBridge()
            state=api.update_ready()
            self.assertEqual(state["novel"],"测试")
            api.acknowledge_novel(state["digest"])
            self.assertEqual(api.update_ready()["novel"],"")
        source=Mock()
        source.rename.side_effect=[PermissionError(),PermissionError(),None]
        with patch.object(update_helper.time,"sleep"):
            update_helper.move_part(source,self.root/"target")
        self.assertEqual(source.rename.call_count,3)

    def test_cleanup_preserves_unresolved_recoveries(self):
        current=self.root/".ov-current"
        for slug in ("old","current","failed"):
            work=self.root/(".ov-"+slug)
            (work/"backup/_internal").mkdir(parents=True)
            (work/"backup/OffVox.exe").touch()
            (work/"update_helper.exe").touch()
            if slug!="failed":
                (work/"ready").touch()
        update_helper.prune_backups(self.root,current)
        self.assertFalse((self.root/".ov-old").exists())
        for name in (current,self.root/".ov-failed"):
            self.assertTrue((name/"backup/OffVox.exe").exists())

    def test_incomplete_restore_does_not_launch(self):
        work=self.root/".ov-restore"
        work.mkdir()
        for parent in (self.root,work):
            (parent/"OffVox.exe").touch()
            (parent/"_internal").mkdir()
        def locked(src,dst):
            if src.parent==work or src.parent==work/"backup":
                raise PermissionError()
            src.rename(dst)
        with patch.object(update_helper,"move_part",side_effect=locked),patch.object(
                update_helper.subprocess,"Popen") as launch,patch.object(update_helper,"ctypes"):
            self.assertFalse(update_helper.swap(self.root,work))
            launch.assert_not_called()
        self.assertTrue((work/"backup/OffVox.exe").exists())
        self.assertIn("OffVox.exe",(work/"restore-required.txt").read_text("utf8"))

    def test_download_progress_and_cancel_irregular_chunks(self):
        import local_clone
        class Fragmented(io.BytesIO):
            def read(self,n):
                return super().read(min(n,190001))
        progress=[]
        with patch.object(local_clone,"model_dir",return_value=self.root/"model"),patch.object(
                local_clone.urllib.request,"urlopen",return_value=Fragmented(bytes(5*1024**2))):
            with self.assertRaises(app.RenderCancelled):
                local_clone.install(progress.append,cancelled=lambda:bool(progress))
        self.assertEqual(len(progress),1)
        self.assertFalse((self.root/"model").exists())
