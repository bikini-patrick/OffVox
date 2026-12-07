import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from PIL import Image
import app
import scene_writer as sw
import caption_pipeline as pipeline


class WriterTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = app.AIProviderConfig("OpenAI API","dummy","http://localhost","vision")
        self.control = pipeline.CaptionControl(threading.Event())
        self.status = pipeline.Status(lambda _:None,None,self.control)
        self.status.preferences = sw.options()
        self.enterContext(patch.object(app,"tts_cache_root",return_value=self.root/"tts"))

    def test_cut_grid_and_single_image_retry(self):
        for i in range(32):
            Image.new("RGB",(160,90),("red" if i<2 else "blue")).save(self.root/f"frame-{i:03}.jpg")
        frames = sw.pick_frames(self.root,16,lambda _:None)
        self.assertEqual(frames.cuts[1],1)
        self.assertEqual(sw.stamp(64.5),"01:04.5")
        with Image.open(io.BytesIO(sw.sheet(frames,0,0))) as img:
            self.assertEqual(img.size,(1440,810))
        self.status.preferences=sw.options(dict(style="软件操作教程"))
        seen=[]
        def respond(cfg,msgs,**kw):
            images=[p for p in msgs[1]["content"] if p["type"]=="image_url"]
            seen.append(len(images))
            if len(images)>1:
                raise RuntimeError("HTTP 400: only one image supported")
            return json.dumps(dict(items=[dict(index=0,end_index=len(frames)-1,text="观察")]))
        with patch.object(app,"sample_video_frames",return_value=(16,frames)),patch.object(app,"api_chat_completion",side_effect=respond):
            result=app.frame_observations(None,self.cfg,"+0%",self.status,0,16,[])
        self.assertEqual(seen,[len(frames),1])
        self.assertEqual(result,[app.Cue(0,16,"观察")])

    def test_draft_modes_and_fallback(self):
        source=self.root/"a.mp4"
        source.touch()
        ids=set()
        for density in sw.DENSITY:
            opts=sw.options(dict(style="自定义提示词",custom="按步骤",density=density))
            self.status.preferences=opts
            ids.add(pipeline.checkpoint_path(source,self.cfg,"+0%",10,opts))
            with patch.object(app,"api_chat_completion",return_value="bad") as send:
                cues=[app.Cue(0,5,"按下按钮")]
                result=app.narrate_events(cues,self.cfg,"+0%",self.status,force=True)
                self.assertEqual(result,cues)
                data=json.loads(send.call_args.args[1][1]["content"])
                self.assertEqual(data["style"],"按步骤")
                self.assertEqual(data["observations"][0]["target"],round(16*sw.DENSITY[density][0]))
                self.assertTrue(self.control.warnings)
        self.assertEqual(len(ids),3)
        with self.assertRaises(ValueError):
            sw.options(dict(style="自定义提示词",custom=" "))

    def test_timing_and_text(self):
        raw=[app.Cue(0,2,"**抬头**"),app.Cue(2,5,"随后转身。"),
             app.Cue(6,16,"穿过草地；穿过草地；远处出现了一条河。")]
        lines=sw.adapt(raw,"+0%",app.caption_limits)
        self.assertEqual(lines[0],app.Cue(0,5,"抬头，随后转身。"))
        self.assertEqual(len(lines),3)
        self.assertEqual(lines[1].end,lines[2].start)
        self.assertEqual(lines[1].text+lines[2].text,"穿过草地。远处出现了一条河。")
        self.assertEqual(lines[-1].end,16)

    def test_actual_duration_borrows_unoccupied_time_only(self):
        ff=app.imageio_ffmpeg.get_ffmpeg_exe()
        voice=self.root/"speech.mp3"
        app.run([ff,"-f","lavfi","-i","anullsrc=r=48000:cl=mono","-t","1.6",str(voice)])
        lines=[app.Cue(0,1,"甲"),app.Cue(2,3,"乙")]
        timing=dict(ends=[1,None],duration=4)
        paths=[app.align_voice(ff,voice,lines,i,self.root/f"{i}.mp3",timing) for i in range(2)]
        self.assertEqual(paths[0],voice)
        self.assertTrue(1.6<lines[0].end<2)
        self.assertEqual(lines[1].end,3)
        self.assertEqual(timing["fast"],[2])
        self.assertLess(app.media_duration(ff,paths[1]),1.15)
