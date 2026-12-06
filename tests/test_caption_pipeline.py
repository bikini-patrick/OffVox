import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
import caption_pipeline as pipeline


class LongVideoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.video = self.root / "test.mp4"
        self.video.touch()
        self.cfg = app.AIProviderConfig("OpenAI API", "dummy-key", "http://localhost", "vision")
        self.enterContext(patch.object(app, "tts_cache_root", return_value=self.root / "tts"))

    def test_six_character_limit_at_frame_thirteen_does_not_abort(self):
        frames = [(1 + 2*i, self.video) for i in range(14)]
        calls = []
        def reply(cfg, messages, **kwargs):
            calls.append(messages)
            if isinstance(messages[1]["content"], list):
                ids = [int(part["text"].split("，")[0][6:]) for part in
                       messages[1]["content"][1:] if part["type"] == "text"]
                rows = [dict(index=i, text=f"动作{i}" if i<12 else
                             ("小动物警觉地站在草地上" if i==12 else "离开")) for i in ids]
            elif messages[1]["content"].startswith("["):
                rows = [dict(index=12, text="小动物警觉地站立")]
            else:
                rows = json.loads(messages[1]["content"])["observations"]
                self.assertEqual(rows[12]["limit"], 6)
                if len(messages)>2:
                    self.assertIn("最多 6 字", messages[-1]["content"])
            return json.dumps(dict(items=rows))
        with patch.object(app, "media_duration", return_value=28), \
             patch.object(app, "sample_video_frames", return_value=(28, frames)), \
             patch.object(app, "api_chat_completion", side_effect=reply):
            cues = app.generate_visual_caption_cues(self.video, self.cfg, lambda _: None)
        self.assertEqual(len(calls), 6)
        self.assertEqual(len(cues), 14)
        self.assertEqual(cues[12], app.Cue(24, 26, "小动物警觉地站立"))
        self.assertEqual(cues[13], app.Cue(26, 28, "离开"))

    def test_complete_clause_and_invalid_second_review(self):
        self.assertEqual(app.fit_caption(6, "狐獴抬起头来。"), "狐獴抬起头来")
        self.assertEqual(app.fit_caption(6, "狐獴抬头，环顾四周。"), "狐獴抬头")
        cues = [app.Cue(0, 2, "狐獴站在远处的草地中"), app.Cue(2, 5, "转身")]
        answer = json.dumps(dict(items=[dict(index=0, text="狐獴警觉地站在原地"),
                                       dict(index=1, text="转身离开")]))
        with patch.object(app, "api_chat_completion", side_effect=[answer, "{}"]):
            result = app.narrate_events(cues, self.cfg, "+0%", lambda _: None)
        self.assertEqual(result[1], app.Cue(2, 5, "转身离开"))
        self.assertEqual(result[0].start, 0)
        self.assertEqual(result[0].end, 2)

    def test_resume_after_interruption_and_review(self):
        self.enterContext(patch.object(app, "media_duration", return_value=121))
        logs, offsets = [], []

        def observe(video, cfg, rate, status, offset, length, context):
            offsets.append(offset)
            if len(offsets) == 2:
                raise app.RenderCancelled()
            if offset:
                self.assertIn("开门", context)
            return [app.Cue(0, length, "开门")]

        self.enterContext(patch.object(app, "frame_observations", side_effect=observe))
        with self.assertRaises(app.RenderCancelled):
            app.generate_visual_caption_cues(self.video, self.cfg, logs.append)
        saved = next((self.root / "caption_resume").glob("*.json"))
        self.assertNotIn("dummy-key", saved.read_text("utf8"))
        self.assertNotEqual(saved, pipeline.checkpoint_path(self.video, self.cfg, "+10%", 121))
        with patch.object(app, "api_chat_completion", return_value=json.dumps(
                dict(items=[dict(index=i, text="动作") for i in range(3)]))):
            result = app.generate_visual_caption_cues(self.video, self.cfg, logs.append)
        self.assertEqual(offsets, [0, 121/3, 121/3, 242/3])
        self.assertEqual(result[-1].end, 121)
        self.assertTrue(any("已恢复" in msg for msg in logs))
        self.assertFalse(saved.exists())

    def test_resume_review_without_repeating_analysis(self):
        cues = [app.Cue(i*3, i*3+3, "测试") for i in range(39)]
        saved = []
        def review(cfg, messages, **kwargs):
            rows = json.loads(messages[1]["content"])["observations"]
            return json.dumps(dict(items=rows))
        def save(cursor, lines):
            saved.append((cursor, lines.copy()))
            raise app.RenderCancelled()
        with patch.object(app, "api_chat_completion", side_effect=review) as send:
            with self.assertRaises(app.RenderCancelled):
                app.narrate_events(cues, self.cfg, "+0%", lambda _: None, save=save)
            self.assertEqual(saved[0][0], 36)
            self.assertEqual(app.narrate_events(cues, self.cfg, "+0%", lambda _: None, resume=saved[0]), cues)
            self.assertEqual(send.call_count, 2)

    @patch("app.time.sleep")
    def test_adaptive_retries(self, sleep):
        calls, completed = [], []
        def process(start, stop):
            calls.append((start, stop))
            if stop-start > 2:
                raise TimeoutError()
            completed.extend(range(start, stop))
        app.process_ranges(13, 6, process, lambda msg: None)
        self.assertEqual(completed, list(range(13)))
        self.assertEqual(calls[:3], [(0,6), (0,3), (0,2)])
        self.assertEqual(sleep.call_count, 2)
        with self.assertRaisesRegex(RuntimeError, "重试 3 次"):
            app.process_ranges(1, 1, lambda *_: self.fail_timeout(), lambda msg: None)
        self.assertEqual(sleep.call_count, 5)

    def fail_timeout(self):
        raise TimeoutError()

    def test_cancel_while_paused_and_inflight(self):
        for paused in [True, False]:
            ctrl = pipeline.CaptionControl(threading.Event())
            started, release = threading.Event(), threading.Event()
            if paused:
                ctrl.paused.set()
            def send():
                started.set()
                release.wait(3)
            errors = []
            def work():
                try:
                    ctrl.request(send)
                except app.RenderCancelled:
                    errors.append(True)
            thread = threading.Thread(target=work)
            thread.start()
            self.assertEqual(started.wait(.25), not paused)
            ctrl.cancelled.set()
            thread.join(1)
            release.set()
            self.assertEqual(errors, [True])

    def test_130_second_silent_video_all_routes(self):
        app.run([app.imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                 "color=blue:s=128x96:r=2:d=130", "-an", str(self.video)])
        for provider, model in [("Qwen API","qwen3-vl-plus"), ("OpenAI API","vision"),
                                ("Gemini API","gemini-2.5-flash"),
                                ("DeepSeek API","deepseek-flash"), ("本地视觉模型","local")]:
            cfg = app.AIProviderConfig(provider, "dummy", "http://localhost", model)
            batches, percentages = [], []
            def send(cfg, messages, **kwargs):
                content = messages[1 if len(messages)>1 else 0]["content"]
                if isinstance(content, str):
                    return json.dumps(dict(items=json.loads(content)["observations"]))
                if content[0]["type"] == "video_url":
                    batches.append(0)
                    return json.dumps(dict(items=[dict(start=0, end=43, text="测试")]))
                indices = [int(re.match(r"index=(\d+)", part["text"])[1])
                           for part in content[1:] if part["type"]=="text"]
                batches.append(len(indices))
                return json.dumps(dict(items=[dict(index=i,text=f"第{i}") for i in indices]))
            with patch.object(app, "api_chat_completion", side_effect=send):
                results = app.generate_visual_caption_cues(self.video, cfg, print,
                    report=lambda msg, percent: percentages.append(percent))
            self.assertEqual(percentages, sorted(percentages))
            self.assertEqual(percentages[-1], 100)
            self.assertTrue(all(a.end<=b.start for a,b in zip(results,results[1:])))
            self.assertGreater(results[-1].end, 129)
            if provider=="Qwen API":
                self.assertEqual(batches, [0,0,0])
            else:
                self.assertGreater(sum(batches), 24)
                self.assertLessEqual(max(batches), 3 if provider=="DeepSeek API" else 6)
