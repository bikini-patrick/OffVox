import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app


class CoreFormattingTests(unittest.TestCase):
    def test_time_round_trip(self) -> None:
        value = app.time_to_seconds("01:02:03,456")
        self.assertAlmostEqual(value, 3723.456, places=3)
        self.assertEqual(app.seconds_to_time(value), "01:02:03.456")

    def test_parse_srt_sorts_and_accepts_bom(self) -> None:
        body = "\ufeff2\n00:00:02,000 --> 00:00:03,000\n后\n\n1\n00:00:00,500 --> 00:00:01,500\n前\n"
        with tempfile.TemporaryDirectory() as name:
            source = Path(name) / "sample.srt"
            source.write_text(body, encoding="utf-8")
            cues = app.parse_srt(source)
        self.assertEqual([cue.text for cue in cues], ["前", "后"])

    def test_cache_key_changes_with_voice_parameters(self) -> None:
        first = app.tts_cache_key("你好", "voice-a", "+0%", "+0%", "+0Hz")
        same = app.tts_cache_key("你好", "voice-a", "+0%", "+0%", "+0Hz")
        changed = app.tts_cache_key("你好", "voice-b", "+0%", "+0%", "+0Hz")
        self.assertEqual(first, same)
        self.assertNotEqual(first, changed)

    def test_audio_mix_has_peak_limiter(self) -> None:
        expression = app.final_audio_filter(False, True, has_background_music=True, duration=10)
        self.assertIn("amix=inputs=3", expression)
        self.assertIn("alimiter=limit=0.95", expression)


class TtsCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_synthesis_reuses_cached_audio_and_writes_boundaries(self) -> None:
        class FakeCommunicate:
            calls = 0

            def __init__(self, *_args, **_kwargs) -> None:
                FakeCommunicate.calls += 1

            async def stream(self):
                yield {"type": "audio", "data": b"x" * 2048}
                yield {"type": "WordBoundary", "offset": 0, "duration": 10_000_000, "text": "你好"}

        cue = app.Cue(0.0, 3.0, "你好")
        with tempfile.TemporaryDirectory() as cache_name, tempfile.TemporaryDirectory() as work_name:
            cache = Path(cache_name)
            work = Path(work_name)
            with (
                mock.patch.object(app, "tts_cache_root", return_value=cache),
                mock.patch.object(app.edge_tts, "Communicate", FakeCommunicate),
                mock.patch.object(app, "media_duration", return_value=1.0),
            ):
                first = await app.synthesize_cues([cue], "voice-a", work, "ffmpeg")
                second = await app.synthesize_cues([cue], "voice-a", work, "ffmpeg")

            self.assertEqual(first, second)
            self.assertEqual(FakeCommunicate.calls, 1)
            self.assertTrue(first[0].is_file())
            metadata = first[0].with_name("metadata.jsonl").read_text(encoding="utf-8")
            self.assertIn("WordBoundary", metadata)

    async def test_edge_failure_falls_back_to_qwen(self) -> None:
        class BrokenCommunicate:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            async def stream(self):
                raise RuntimeError("403 Invalid response status")
                yield

        cloud_calls: list[str] = []

        def fake_cloud(config, text, target, **_kwargs):
            cloud_calls.append(f"{config.provider}:{text}")
            target.write_bytes(b"q" * 2048)

        def fake_run(command, **_kwargs):
            Path(command[-1]).write_bytes(b"m" * 2048)

        providers = [
            app.TTSProviderConfig(app.TTS_PROVIDER_EDGE, "zh-CN-YunxiNeural", model="edge-tts"),
            app.TTSProviderConfig(
                app.TTS_PROVIDER_QWEN,
                "Ethan",
                "secret",
                app.TTS_PROVIDER_DEFAULTS[app.TTS_PROVIDER_QWEN]["base_url"],
                "qwen3-tts-flash",
            ),
        ]
        with tempfile.TemporaryDirectory() as cache_name, tempfile.TemporaryDirectory() as work_name:
            with (
                mock.patch.object(app, "tts_cache_root", return_value=Path(cache_name)),
                mock.patch.object(app.edge_tts, "Communicate", BrokenCommunicate),
                mock.patch.object(app, "synthesize_cloud_tts", side_effect=fake_cloud),
                mock.patch.object(app, "run", side_effect=fake_run),
                mock.patch.object(app, "media_duration", return_value=1.0),
            ):
                files = await app.synthesize_cues(
                    [app.Cue(0.0, 3.0, "欢迎观看")],
                    "zh-CN-YunxiNeural",
                    Path(work_name),
                    "ffmpeg",
                    providers=providers,
                )
        self.assertEqual(cloud_calls, [f"{app.TTS_PROVIDER_QWEN}:欢迎观看"])
        self.assertEqual(len(files), 1)

    def test_qwen_tts_accepts_inline_audio(self) -> None:
        audio = b"w" * 2048
        response_body = json.dumps(
            {"output": {"audio": {"data": base64.b64encode(audio).decode("ascii"), "url": ""}}}
        ).encode("utf-8")

        class FakeResponse:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, size=-1):
                return response_body

        config = app.TTSProviderConfig(
            app.TTS_PROVIDER_QWEN,
            "Ethan",
            "secret",
            app.TTS_PROVIDER_DEFAULTS[app.TTS_PROVIDER_QWEN]["base_url"],
            "qwen3-tts-flash",
        )
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / "audio.bin"
            with mock.patch.object(app, "api_open", return_value=FakeResponse()):
                app.synthesize_cloud_tts(config, "测试", target, rate="+0%", volume="+0%", pitch="+0Hz")
            self.assertEqual(target.read_bytes(), audio)

    def test_openai_tts_uses_official_speech_endpoint(self) -> None:
        captured = {}

        class FakeResponse:
            headers = {"Content-Type": "audio/mpeg"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, size=-1):
                return b"o" * 2048

        def fake_urlopen(request, **_kwargs):
            captured["url"] = request.full_url
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse()

        config = app.TTSProviderConfig(
            app.TTS_PROVIDER_OPENAI,
            "cedar",
            "secret",
            "https://api.openai.com/v1",
            "gpt-4o-mini-tts",
        )
        with tempfile.TemporaryDirectory() as name:
            target = Path(name) / "audio.mp3"
            with mock.patch.object(app, "api_open", side_effect=fake_urlopen):
                app.synthesize_cloud_tts(config, "测试", target, rate="+10%", volume="+0%", pitch="+0Hz")
            self.assertGreater(target.stat().st_size, 1024)
        self.assertEqual(captured["url"], "https://api.openai.com/v1/audio/speech")
        self.assertEqual(captured["payload"]["model"], "gpt-4o-mini-tts")
        self.assertEqual(captured["payload"]["voice"], "cedar")
        self.assertEqual(captured["payload"]["speed"], 1.1)


class AIProviderTests(unittest.TestCase):
    def test_chat_endpoint_accepts_https_and_local_http(self) -> None:
        self.assertEqual(
            app.ai_chat_endpoint("https://api.deepseek.com"),
            "https://api.deepseek.com/chat/completions",
        )
        self.assertEqual(
            app.ai_chat_endpoint("http://127.0.0.1:8000/v1"),
            "http://127.0.0.1:8000/v1/chat/completions",
        )
        with self.assertRaises(ValueError):
            app.ai_chat_endpoint("http://example.com/v1")

    def test_visual_items_create_timed_cues_and_merge_duplicates(self) -> None:
        result = app.visual_items_to_cues(
            [1.0, 4.0, 7.0],
            9.0,
            [
                {"index": 0, "text": "一名男子走进厨房"},
                {"index": 1, "text": "一名男子走进厨房"},
                {"index": 2, "text": "他打开冰箱"},
            ],
        )
        self.assertEqual(
            [(cue.start, cue.end, cue.text) for cue in result],
            [(0.0, 5.5, "一名男子走进厨房"), (5.5, 9.0, "他打开冰箱")],
        )

    def test_visual_items_ignore_empty_and_invalid_entries(self) -> None:
        result = app.visual_items_to_cues(
            [1.0, 3.0],
            4.0,
            [{"index": 0, "text": ""}, {"index": 1, "text": "汽车驶离停车场"}, {"index": 9, "text": "无效"}],
        )
        self.assertEqual([(cue.start, cue.end, cue.text) for cue in result], [(2.0, 4.0, "汽车驶离停车场")])

    def test_observations_keep_full_detail_before_timed_review(self):
        from json import dumps, loads
        frames = [0.5, 2.5, 6.0]
        bounds = app.visual_caption_boundaries(frames, 8.0)
        self.assertEqual(bounds, [0, 1.5, 4.25, 8.0])
        self.assertEqual(app.caption_limits(bounds, "+10%"), [4, 8, 12])
        self.assertEqual(app.caption_limits(bounds, "-50%"), [2, 4, 6])
        def reply(_config, messages, **_kwargs):
            body = messages[-1]["content"]
            if isinstance(body, list):
                labels = [part["text"] for part in body if part["type"] == "text"]
                self.assertNotIn("最多", labels[1])
                self.assertIn("4.250至8.000", labels[-1])
                texts = ["穿着蓝色衣服的男子打开了大门", "男子进屋", ""]
                return dumps({"items": [{"index": i, "text": t} for i, t in enumerate(texts)]})
            records=loads(body)["observations"]
            self.assertIn("蓝色衣服",records[0]["text"])
            self.assertEqual([r["limit"] for r in records],[4,8])
            return dumps({"items":[{"index":0,"text":"男子开门"},{"index":1,"text":"男子进屋"}]})
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder)/"frame.jpg"
            image.write_bytes(b"frame")
            with mock.patch.object(app,"media_duration",return_value=8), mock.patch.object(app, "sample_video_frames", return_value=(8, [(t,image) for t in frames])), mock.patch.object(app, "api_chat_completion", side_effect=reply) as chat:
                cues = app.generate_visual_caption_cues(image, app.AIProviderConfig("本地视觉模型", "local", "http://localhost", "test"), lambda _: None)
        self.assertEqual(chat.call_count, 2)
        self.assertEqual([(c.start,c.end,c.text) for c in cues], [(0,1.5,"男子开门"),(1.5,4.25,"男子进屋")])

    def test_continuous_action_uses_one_cue_and_carries_context(self):
        import json

        line = "打开设置后，进入字幕面板调整字号。"
        responses = [
            [{"index": 0, "end_index": 2, "text": line},
             {"index": 3, "end_index": 5, "text": ""}],
            [{"index": 6, "text": "保存修改。"}],
            [{"index":0,"text":line},{"index":1,"text":"保存修改。"}],
        ]
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "frame.jpg"
            image.write_bytes(b"frame")
            frames = [(1.5 + i*3, image) for i in range(7)]
            with mock.patch.object(app,"media_duration",return_value=21), mock.patch.object(app, "sample_video_frames", return_value=(21, frames)), mock.patch.object(
                app, "api_chat_completion", side_effect=[json.dumps({"items": value}) for value in responses]
            ) as chat:
                cues = app.generate_visual_caption_cues(image, app.AIProviderConfig(
                    "本地视觉模型", "local", "http://localhost", "test"), lambda _: None, preferences={"style":"软件操作教程"})
        self.assertEqual(len(cues),2)
        self.assertEqual(cues[0].text,line)
        self.assertEqual((cues[0].start,cues[1].start,cues[1].end),(0,18,21))
        self.assertLess(cues[0].end,9)
        self.assertGreaterEqual(app.caption_limits([0,cues[0].end],"+0%")[0],len(line))
        self.assertIn(line, chat.call_args_list[1].args[1][-1]["content"][0]["text"])

    def test_video_input_and_continuity_edit(self):
        import base64
        import json

        config = app.AIProviderConfig("Qwen API", "test", "http://localhost", "qwen3-vl-plus")
        observations = [{"start":0,"end":2,"text":"狐狸低头。"},
                        {"start":2,"end":4,"text":"狐狸看向草丛。"},
                        {"start":4,"end":6,"text":"草中有蛇。"}]
        sequence = "狐狸低头望向草丛，一条蛇探出头来。"
        def respond(_config, messages, **kwargs):
            content = messages[-1]["content"]
            if isinstance(content, list):
                video = base64.b64decode(content[0]["video_url"]["url"].split(",",1)[1])
                self.assertEqual(video[4:8], b"ftyp")
                return json.dumps({"items":observations})
            self.assertEqual(len(json.loads(content)["observations"]),3)
            return json.dumps({"items":[{"index":0,"end_index":2,"text":sequence}]})
        with tempfile.TemporaryDirectory() as folder:
            video=Path(folder)/"test.mp4"
            app.run([app.imageio_ffmpeg.get_ffmpeg_exe(),"-f","lavfi","-i","color=s=160x90:d=6",str(video)])
            with mock.patch.object(app,"api_chat_completion",side_effect=respond):
                cues=app.generate_visual_caption_cues(video,config,lambda _:None)
        self.assertEqual([(c.start,c.end,c.text) for c in cues],[(0,6,sequence)])

    def test_deepseek_caption_timeout_retries_only_current_request(self):
        import io
        import json
        import urllib.error
        config = app.AIProviderConfig("DeepSeek API","test","https://api.deepseek.com","deepseek-flash")
        success = io.BytesIO(b'{"choices":[{"message":{"content":"ok"}}]}')
        progress = []
        with mock.patch("app.api_open", side_effect=[TimeoutError(),success]) as send:
            self.assertEqual(app.api_chat_completion(config,[],caption_progress=progress.append),"ok")
            self.assertEqual(send.call_count,2)
            self.assertEqual(json.loads(send.call_args.args[0].data)["thinking"]["type"],"disabled")
            self.assertEqual(len([msg for msg in progress if msg]),1)
        with mock.patch("time.sleep"), mock.patch("app.api_open",side_effect=urllib.error.URLError(TimeoutError())) as send:
            with self.assertRaisesRegex(RuntimeError,"重试后仍无响应"):
                app.api_chat_completion(config,[],caption_progress=progress.append)
            self.assertEqual(send.call_count,4)
        denied = urllib.error.HTTPError(config.base_url,401,"unauthorized",{},io.BytesIO(b"denied"))
        with mock.patch("app.api_open",side_effect=denied) as send:
            with self.assertRaisesRegex(RuntimeError,"401"):
                app.api_chat_completion(config,[],caption_progress=progress.append)
            self.assertEqual(send.call_count,1)

    def test_visual_caption_request_contains_images_and_timestamps(self) -> None:
        config = app.AIProviderConfig("DeepSeek API", "secret", "https://api.deepseek.com", "deepseek-flash")
        with tempfile.TemporaryDirectory() as name:
            frame_a = Path(name) / "a.jpg"
            frame_b = Path(name) / "b.jpg"
            frame_a.write_bytes(b"jpeg-a")
            frame_b.write_bytes(b"jpeg-b")
            captured: list[dict[str, object]] = []

            def fake_chat(_config, messages, **_kwargs):
                captured.extend(messages)
                return '{"items":[{"index":0,"text":"一只猫坐在窗边"},{"index":1,"text":"猫跳下窗台"}]}'

            with (
                mock.patch.object(app,"media_duration",return_value=6), mock.patch.object(app, "sample_video_frames", return_value=(6.0, [(1.5, frame_a), (4.5, frame_b)])),
                mock.patch.object(app, "api_chat_completion", side_effect=fake_chat),
            ):
                result = app.generate_visual_caption_cues(frame_a, config, lambda _message: None)

        user_content = captured[1]["content"]
        self.assertIsInstance(user_content, list)
        image_parts = [item for item in user_content if item.get("type") == "image_url"]
        self.assertEqual(len(image_parts), 2)
        self.assertTrue(image_parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertEqual([cue.text for cue in result], ["一只猫坐在窗边", "猫跳下窗台"])


if __name__ == "__main__":
    unittest.main()
