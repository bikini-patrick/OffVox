import subprocess
import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import app
from desktop_app import Api, FF, webview
from media_server import StudioServer


class BridgeWindow:
    def __init__(self):
        self.events = []
        self.finished = threading.Event()

    def evaluate_js(self, script):
        event = json.loads(script.removeprefix("window.studioEvent(").removesuffix(")"))
        self.events.append(event)
        if event["status"] != "progress":
            self.finished.set()


class WebStudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = StudioServer(Path(__file__).resolve().parents[1])
        self.addCleanup(self.server.close)
        self.api = Api(self.server, self.root)
        self.window = BridgeWindow()
        self.api._window = self.window

    def test_novel(self):
        path=self.root/"book.txt"
        path.write_bytes("第一章 晨光\n小院的门开了。".encode("gb18030"))
        with patch.object(self.api,"_dialog",return_value=[path]):
            text=self.api.novel_text()["text"]
        self.assertTrue(text.startswith("第一章"))
        out=self.root/"chapter.mp3"
        tts=dict(provider=app.TTS_PROVIDER_LOCAL,voice="melo-zh-en",rate="+0%",volume="+0%",pitch="+0Hz")
        with patch.object(self.api,"_dialog",return_value=[out]),patch.object(app,"tts_cache_root",return_value=self.root/"cache"):
            for preview in (True,False):
                self.window.finished.clear()
                self.api.novel_audio("novel",text,tts,preview)
                self.assertTrue(self.window.finished.wait(90))
                event=self.window.events[-1]
                self.assertEqual(event["status"],"done",event)
                if preview:
                    with urllib.request.urlopen(event["result"]) as stream:
                        self.assertGreater(len(stream.read()),100)
        self.assertGreater(app.media_duration(FF,out),1)

    def test_range_and_private_routes(self):
        source = self.root / "clip.mp4"
        source.write_bytes(b"0123456789")
        url = self.server.register(source)
        for spec, expected in [("bytes=0-2", b"012"), ("bytes=7-", b"789"), ("bytes=-2", b"89")]:
            with urllib.request.urlopen(urllib.request.Request(url,headers={"Range":spec})) as response:
                self.assertEqual(response.status,206)
                self.assertEqual(response.read(),expected)
        with urllib.request.urlopen(urllib.request.Request(url,method="HEAD")) as response:
            self.assertEqual(response.headers["Content-Length"],"10")
        with self.assertRaises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(urllib.request.Request(url,headers={"Range":"bytes=100-"}))
        self.assertEqual(exc.exception.code,416)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.server.base+"desktop_app.py")

    def run_job(self,kind,data):
        self.window.finished.clear()
        self.api.task(kind,kind,data)
        self.assertTrue(self.window.finished.wait(35))
        event = self.window.events[-1]
        self.assertEqual(event["status"],"done",event)
        return event["result"]

    def test_silent_video_caption_synthesis_and_export(self):
        source = self.root/"silent.mp4"
        app.run([FF,"-f","lavfi","-i","color=c=blue:s=160x90:r=10","-t","2",str(source)])
        self.assertFalse(app.media_has_audio(FF,source))
        asset = self.api._video(source)
        requests = []
        class Vision(BaseHTTPRequestHandler):
            def log_message(self,*_):
                pass
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body=json.dumps({"choices":[{"message":{"content":json.dumps({"items":[{"index":0,"text":"蓝色画面"}]})}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        vision=HTTPServer(("127.0.0.1",0),Vision)
        threading.Thread(target=vision.serve_forever,daemon=True).start()
        self.addCleanup(vision.server_close)
        self.addCleanup(vision.shutdown)
        data={"mediaId":asset["id"],"ai":{"provider":"本地视觉模型","model":"test","base_url":f"http://127.0.0.1:{vision.server_port}/v1"}}
        data["rows"]=self.run_job("captions",data)
        self.assertEqual(data["rows"][0]["text"],"蓝色画面")
        self.assertIn("data:image/jpeg;base64,", json.dumps(requests))
        params={"provider":app.TTS_PROVIDER_EDGE,"voice":app.MALE_VOICE,"rate":"+0%","volume":"+0%","pitch":"+0Hz"}
        data.update(tts=params,studio={"resolution":"原始","container":"MP4","natural":False,"duck":False,"backdrop":True},
                    audio={"generate_voiceover":True,"mute_original":True,"background_volume":0.2},
                    subtitles={"size":42,"annotation_size":30,"burn":True})
        cache=self.root/"cache"
        cache_file=cache/app.tts_cache_key("蓝色画面",params["voice"],"+0%","+0%","+0Hz",app.TTS_PROVIDER_EDGE,"edge-tts")/"audio.mp3"
        cache_file.parent.mkdir(parents=True)
        app.run([FF,"-f","lavfi","-i","sine=frequency=440:duration=0.8",str(cache_file)])
        target=self.root/"film.mp4"
        with patch.object(app,"tts_cache_root",return_value=cache),patch.object(self.api,"_dialog",return_value=[target]):
            track=self.run_job("track",data)
            self.assertTrue(track["peaks"])
            self.run_job("export",data)
        self.assertTrue(app.media_has_audio(FF,target))
        self.assertAlmostEqual(app.media_duration(FF,target),2,delta=.1)

    def test_manual_rate_survives_short_slot_retake_track_and_export(self):
        import array
        import offline_voice
        source = self.root / "rate.mp4"
        app.run([FF, "-f", "lavfi", "-i", "color=s=160x90:r=10", "-t", "10", str(source)])
        asset = self.api._video(source)
        sample = self.root / "sample.wav"
        offline_voice.synthesize("欢迎使用画外声。", sample)
        audio = sample.read_bytes()
        tts = dict(provider=app.TTS_PROVIDER_LOCAL, voice="melo-zh-en", volume="+0%", pitch="+0Hz")
        data = dict(mediaId=asset["id"], rows=[dict(start=0, end=.45, text="欢迎使用画外声。")],
                    tts=tts, studio=dict(natural=True, container="MP4", resolution="原始", backdrop=True, duck=False),
                    audio=dict(generate_voiceover=True, mute_original=True, background_volume=0),
                    subtitles=dict(burn=True, size=42, annotation_size=30))

        def audible_end(path):
            pcm = subprocess.check_output([FF,"-v","error","-i",str(path),"-ac","1","-ar","8000",
                                           "-f","s16le","-"],creationflags=app.NO_CONSOLE)
            samples = array.array("h",pcm)
            return max(i for i,x in enumerate(samples) if abs(x)>180)/8000

        def listen(kind):
            result=self.run_job(kind,data)
            return audible_end(self.api._path(result["id"],"track"))

        with patch.object(offline_voice,"synthesize",side_effect=lambda text,path:path.write_bytes(audio)), \
             patch.object(app,"tts_cache_root",return_value=self.root/"rate-cache"):
            durations=[]
            for rate in ("-30%","+30%"):
                tts["rate"]=rate
                self.assertEqual(self.api.cue_plan(data),[False])
                single=listen("retake")
                self.assertEqual(self.api.cue_plan(data),[True])
                track=listen("track")
                output=self.root/("film"+rate+".mp4")
                with patch.object(self.api,"_dialog",return_value=[output]):
                    self.run_job("export",data)
                exported=audible_end(output)
                self.assertAlmostEqual(single,track,delta=.10)
                self.assertAlmostEqual(track,exported,delta=.10)
                durations.append(exported)
            self.assertGreater(durations[0],durations[1]*1.5)
            data["studio"]["natural"]=False
            self.assertLess(listen("track"),.56)
            data["studio"]["natural"]=True
            tts.update(rate="-50%",pitch="+20Hz")
            data["rows"][0].update(start=9.55,end=10)
            self.assertGreater(self.run_job("track",data)["overrun"],.1)

    def test_music_only_export_follows_source_directory(self):
        source_dir = self.root / "素材"
        source_dir.mkdir()
        source = source_dir / "clip.mp4"
        music = self.root / "music.wav"
        app.run([FF, "-f", "lavfi", "-i", "color=s=160x90:r=10", "-t", "1", str(source)])
        app.run([FF, "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", str(music)])
        self.api._directory = self.root
        output = self.root / "mix.mp4"
        data = dict(mediaId=self.api._video(source)["id"], bgm=self.api._asset(music,"bgm")["id"],
                    rows=[], output_directory="", studio=dict(container="MP4", resolution="原始", natural=False,
                    duck=False, backdrop=True), subtitles=dict(burn=True, size=42, annotation_size=30),
                    audio=dict(generate_voiceover=False, mute_original=False, background_volume=.5),
                    tts=dict(voice="", rate="+10%", volume="+0%", pitch="+0Hz"))
        with patch.object(self.api, "_dialog", return_value=[output]) as dialog:
            self.run_job("export", data)
        self.assertEqual(dialog.call_args.kwargs["directory"], source_dir)
        self.assertTrue(app.media_has_audio(FF, output))
        pcm = subprocess.check_output([FF,"-loglevel","error","-i",str(output),
                                                   "-map","0:a","-f","s16le","-"])
        self.assertTrue(any(pcm))

    def test_local_retake_plan_dictionary_and_export(self):
        source=self.root/"silent.mp4"
        app.run([FF,"-f","lavfi","-i","color=s=160x90:r=10","-t","3",str(source)])
        import offline_voice
        calls=[]
        real_synthesize=offline_voice.synthesize
        def counted(text, path):
            calls.append(text)
            real_synthesize(text, path)
        synth=patch.object(offline_voice,"synthesize",side_effect=counted)
        synth.start()
        self.addCleanup(synth.stop)
        rows=[dict(start=i,end=i+1,text=t) for i,t in enumerate(["打开UI","API设置","UI测试"])]
        rows[2]["spoken"]="指定读法"
        data=dict(mediaId=self.api._video(source)["id"],rows=rows,
                  tts=dict(provider=app.TTS_PROVIDER_LOCAL,voice="melo-zh-en",rate="+0%",volume="+0%",pitch="+0Hz"),
                  studio=dict(pronunciations={"UI":"优艾","API":"接口","API设置":"接口设置"},resolution="原始",container="MP4",natural=False,duck=False,backdrop=True),
                  subtitles=dict(size=42,annotation_size=30,burn=True),
                  audio=dict(generate_voiceover=True,mute_original=True,background_volume=0))
        output=self.root/"result.mp4"
        with patch.object(app,"tts_cache_root",return_value=self.root/"cache"),patch.object(self.api,"_dialog",return_value=[output]):
            self.assertEqual(self.api.cue_plan(data),[False]*3)
            self.run_job("track",data)
            self.assertEqual(calls,["打开优艾","接口设置","指定读法"])
            self.assertEqual(self.api.cue_plan(data),[True]*3)
            data["studio"]["pronunciations"]["UI"]="界面"
            self.assertEqual(self.api.cue_plan(data),[False,True,True])
            self.run_job("track",data)
            self.assertEqual(len(calls),4)
            self.run_job("retake",{**data,"rows":rows[1:2]})
            self.assertEqual(len(calls),5)
            self.run_job("export",data)
            self.assertEqual(len(calls),5)
            self.assertTrue(app.media_has_audio(FF,output))
            self.assertEqual(self.api._spoken_cues(rows,data["studio"])[0].caption,"打开UI")
            old_project={**data,"studio":{}}
            self.assertEqual(self.api._spoken_cues(rows,old_project["studio"])[0].spoken,"")
            data["tts"]["pitch"]="+8Hz"
            self.assertEqual(self.api.cue_plan(data),[False]*3)

    def test_cloud_clone_keeps_aliyun_enrollment(self):
        import io
        wav=self.root/"reference.wav"
        app.run([FF,"-f","lavfi","-i","sine=frequency=300:duration=2.2",str(wav)])
        sample=self.api._asset(wav,"sample")
        self.api._voices=self.root/"cloud-voices.json"
        with patch.object(self.api,"_key",return_value="test-only"),patch("app.api_open",return_value=io.BytesIO(b'{"output":{"voice_id":"test-voice"}}')) as remote:
            result=self.run_job("clone",dict(sampleId=sample["id"],mode="cloud",name="cloud",ai={"provider":"Qwen API","base_url":"https://dashscope.aliyuncs.com"}))
        self.assertEqual(result["provider"],app.TTS_PROVIDER_QWEN)
        self.assertEqual(json.loads(remote.call_args.args[0].data)["model"],"voice-enrollment")

    def test_local_clone_roundtrip(self):
        import local_clone
        import offline_voice
        if not local_clone.installed():
            self.skipTest("Optional ZipVoice model is not installed")
        model=local_clone.model_dir()
        text="你好，欢迎使用画外声。现在我们来录制一段清晰自然的中文旁白。"
        wav=self.root/"reference.wav"
        offline_voice.synthesize(text,wav)
        sample=self.api._asset(wav,"sample")
        with patch.object(local_clone,"user_root",return_value=self.root/"test-profile"),patch.object(local_clone,"model_dir",return_value=model),patch("app.api_open",side_effect=AssertionError("unexpected network access")),patch.object(app,"tts_cache_root",return_value=self.root/"cache"):
            result=self.run_job("clone",dict(mode="local",name="demo",sampleId=sample["id"],transcript=text))
            self.assertIn(result["voice"],Api(self.server,self.root).bootstrap()["voices"][app.TTS_PROVIDER_CLONE].values())
            data=dict(tts=dict(provider=result["provider"],voice=result["voice"],rate="+0%",volume="+0%",pitch="+0Hz"),rows=[dict(start=0,end=3,text="这是一段新的测试旁白。")],studio=dict(natural=False,container="MP4",resolution="原始",backdrop=True,duck=False),audio=dict(generate_voiceover=True,mute_original=True,background_volume=0),subtitles=dict(burn=True,size=42,annotation_size=30))
            preview=self.run_job("preview",data)
            self.assertGreater(app.media_duration(FF,self.api._path(preview["id"],"track")),0.3)
            self.assertEqual(self.api.cue_plan(data),[True])
            video=self.root/"silent.mp4"
            app.run([FF,"-f","lavfi","-i","color=s=160x90:d=3",str(video)])
            data["mediaId"]=self.api._video(video)["id"]
            self.assertTrue(self.run_job("track",data)["peaks"])
            output=self.root/"cloned.mp4"
            with patch.object(self.api,"_dialog",return_value=[output]):
                self.run_job("export",data)
            self.assertTrue(app.media_has_audio(FF,output))

    def test_project_roundtrip_without_credentials(self):
        source=self.root/"clip.mp4"
        source.write_bytes(b"fixture")
        asset=self.api._asset(source,"video")
        second=self.root/"second.mp4"
        second.write_bytes(b"fixture")
        other=self.api._asset(second,"video")
        path=self.root/"studio.offvox.json"
        data={"active":asset["id"],"media":{asset["id"]:[{"start":0,"end":1,"text":"片段"}]},
              "ai":{"provider":"Qwen API","api_key":"never-persist-this"},"tts":{"provider":app.TTS_PROVIDER_LOCAL,"local_model":"omnivoice","local_voice":"guide",
              "local_url":"http://localhost:3900/v1","api_key":"never-persist-this"},"studio":{"pronunciations":{"UI":"优艾"}},"audio":{},"subtitles":{}}
        data["media"][other["id"]]=[{"start":0.25,"end":1.5,"text":"第二段字幕","spoken":"第二段旁白"}]
        with patch.object(self.api,"_dialog",return_value=[path]),patch.object(app,"media_duration",return_value=2),patch.object(app,"media_has_audio",return_value=False):
            self.api.save_project(data)
            self.assertNotIn("never-persist-this",path.read_text(encoding="utf8"))
            legacy=path.rename(self.root/"legacy.shenghua.json")
            with patch.object(self.api,"_dialog",return_value=[legacy]):
                self.api.open_project("open")
            self.assertTrue(self.window.finished.wait(5))
            result=self.window.events[-1]["result"]
            self.assertEqual(len(result["media"]),2)
            restored={m["active"]:m["cues"] for m in result["media"]}
            self.assertEqual(restored[True],data["media"][asset["id"]])
            self.assertEqual(restored[False],data["media"][other["id"]])
            self.assertNotIn("local_voice",result["project"]["tts"])
            self.assertNotIn("local_url",result["project"]["tts"])
            self.assertEqual(result["project"]["studio"]["pronunciations"],{"UI":"优艾"})

