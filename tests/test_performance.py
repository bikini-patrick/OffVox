import asyncio
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch, Mock
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import app
import cache_manager
import desktop_app


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.cache=self.root/"tts_cache"
        self.cache.mkdir()
        self.enterContext(patch.object(app,"tts_cache_root",return_value=self.cache))

    def test_order_and_concurrency(self):
        active=peak=0
        calls=[]
        class Voice:
            def __init__(self,text,**kwargs):
                self.text=text
            async def stream(self):
                nonlocal active,peak
                active+=1
                peak=max(peak,active)
                calls.append(self.text)
                try:
                    await asyncio.sleep(.025 if self.text=="0" else .005)
                    yield {"type":"audio","data":self.text.encode()*2048}
                finally:
                    active-=1
        cues=[app.Cue(i,i+1,str(i%7)) for i in range(12)]
        with patch.object(app.edge_tts,"Communicate",Voice):
            results=asyncio.run(app.synthesize_cues(cues,"voice",self.root,"ffmpeg",True))
        self.assertEqual(peak,3)
        self.assertEqual(len(calls),7)
        self.assertEqual([p.read_bytes()[:1].decode() for p in results],[c.text for c in cues])
        with patch.object(app,"align_voice",side_effect=lambda ff,p,rows,i,out,timing:out) as align:
            asyncio.run(app.synthesize_cues(cues,"voice",self.root,"ffmpeg"))
        self.assertEqual([c.args[3] for c in align.call_args_list],list(range(12)))

    def test_failed_lane_drains_before_return(self):
        running=0
        class Voice:
            def __init__(self,text,**kwargs):
                self.text=text
            async def stream(self):
                nonlocal running
                running+=1
                try:
                    await asyncio.sleep(.005 if self.text=="2" else .02)
                    if self.text=="2":
                        raise ValueError("rejected")
                    yield {"type":"audio","data":b"z"*2048}
                finally:
                    running-=1
        with patch.object(app.edge_tts,"Communicate",Voice),self.assertRaisesRegex(RuntimeError,"第 3 条"):
            asyncio.run(app.synthesize_cues([app.Cue(i,i+1,str(i)) for i in range(9)],"voice",self.root,"ff",True))
        self.assertEqual(running,0)

    def test_idle_cleanup(self):
        old=time.time()-8*86400
        def make(path,expired=False):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(bytes(2048))
            if expired:os.utime(path,(old,old))
            return path
        a=make(self.cache/("a"*64)/"audio.mp3",True)
        b=make(self.cache/("b"*64)/"audio.mp3")
        keep=make(a.parent/"user.mp3")
        other=make(self.cache/"not-a-key"/"audio.mp3")
        resume=self.root/"caption_resume"
        expired=make(resume/("c"*64+".json"),True)
        new=make(resume/("d"*64+".json"))
        self.assertEqual(cache_manager.maintain(self.cache,limit=2048)["freed"],2048)
        self.assertFalse(a.exists() or expired.exists())
        api=desktop_app.Api(None,self.root)
        api._jobs["active"]=threading.Event()
        with self.assertRaises(ValueError):api.clear_cache()
        self.assertTrue(b.exists())
        api._jobs.clear()
        self.assertEqual(api.clear_cache()["size"],0)
        self.assertTrue(all(p.exists() for p in (new,keep,other)))

    def test_session_files_only(self):
        server=Mock()
        api=desktop_app.Api(server,self.root)
        original=self.root/"video.mp4"
        original.touch()
        derived=api._target(".mp3")
        derived.touch()
        server.unregister.side_effect=[original,derived]
        api.release_media([],["original","derived"])
        self.assertTrue(original.exists())
        self.assertFalse(derived.exists())

    def test_sse_and_json_fallback(self):
        class Body(io.BytesIO):
            headers={"Content-Type":"text/event-stream"}
        cfg=app.AIProviderConfig("OpenAI API","dummy","https://api.openai.com/v1","test")
        data=': heartbeat\n\ndata: {"choices":[{"delta":{"reasoning_content":"hidden"}}]}\n\ndata: {"choices":[{"delta":{"content":"你"}}]}\n\ndata: {"choices":[{"delta":{"content":"好"}}]}\n\ndata: [DONE]\n\n'
        parts=[]
        with patch.object(app,"api_open",return_value=Body(data.encode())) as send:
            self.assertEqual(app.api_chat_completion(cfg,[],on_delta=parts.append),"你好")
            self.assertTrue(json.loads(send.call_args.args[0].data)["stream"])
        self.assertEqual(parts,["你","好"])
        error=urllib.error.HTTPError("https://example.invalid",400,"bad",{},io.BytesIO(b"unsupported stream"))
        body=Body(b'{"choices":[{"message":{"content":"normal"}}]}')
        with patch.object(app,"api_open",side_effect=[error,body]) as send:
            self.assertEqual(app.api_chat_completion(cfg,[],on_delta=parts.append),"normal")
            self.assertFalse(json.loads(send.call_args.args[0].data)["stream"])
        with self.assertRaisesRegex(RuntimeError,"中断"):
            app.read_chat_stream(Body(data.split("data: [DONE]")[0].encode()),parts.append,app.ChatStop())

    def test_cancel_stalled_sse_read(self):
        hit=threading.Event()
        end=threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n')
                self.wfile.flush()
                end.wait(6)
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cfg=app.AIProviderConfig("OpenAI API","dummy",f"http://127.0.0.1:{server.server_port}/v1","test")
        api=desktop_app.Api(None,self.root)
        api._window=Mock()
        api._window.evaluate_js.side_effect=lambda script:hit.set()
        def request():
            try:api.stream_chat("session",{},[],"Hello")
            except (RuntimeError,ValueError):pass
        try:
            with patch.object(api,"_vision",return_value=cfg),patch.dict(os.environ,{"NO_PROXY":"127.0.0.1"}):
                worker=threading.Thread(target=request)
                worker.start()
                self.assertTrue(hit.wait(3))
                api.cancel_job("session")
                worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertNotIn("session",api._jobs)
        finally:
            end.set()
            server.shutdown()
            server.server_close()
