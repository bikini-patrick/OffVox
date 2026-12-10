"""Segmented visual analysis and resumable timed narration for OffVox."""
from concurrent.futures import Future
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import app as core
from scene_writer import adapt, options


class CaptionControl:
    def __init__(self, cancelled):
        self.cancelled = cancelled
        self.paused = threading.Event()
        self.paused_seconds = 0.0
        self.warnings = set()

    def check(self):
        if self.cancelled.is_set():
            raise core.RenderCancelled("已取消解析")

    def checkpoint(self):
        self.check()
        if self.paused.is_set():
            start = time.monotonic()
            while self.paused.is_set():
                self.cancelled.wait(.15)
                self.check()
            self.paused_seconds += time.monotonic() - start

    def request(self, send):
        # urllib cannot interrupt a blocking read. Discard its late result on
        # cancellation and prevent any further retries or checkpoint writes.
        future = Future()

        def worker():
            try:
                future.set_result(send())
            except Exception as error:
                future.set_exception(error)

        self.checkpoint()
        threading.Thread(target=worker, daemon=True).start()
        deadline = time.monotonic() + 180
        while not future.done():
            self.cancelled.wait(.15)
            self.check()
            if time.monotonic() >= deadline:
                raise TimeoutError("当前解析请求超过 180 秒")
        return future.result()


class Status:
    def __init__(self, progress, report, control):
        self.progress = progress
        self.report = report
        self.control = control
        self.warnings = control.warnings
        self.label = ""
        self.percent = self.initial = 0.0
        self.start = time.monotonic()

    def __call__(self, message):
        self.control.checkpoint()
        if not message:
            return
        elapsed = time.monotonic() - self.start - self.control.paused_seconds
        delta = self.percent - self.initial
        eta = ""
        if delta > 0 and self.percent < 100 and elapsed > 0:
            remaining = math.ceil(elapsed * (100-self.percent) / delta)
            eta = f" · 约剩 {remaining//60}分{remaining%60:02d}秒"
        text = f"{self.label} · {message}{eta}"
        if self.report:
            self.report(text, self.percent)
        else:
            self.progress(text)


def checkpoint_path(video, config, rate, duration, preferences=None):
    stat = video.stat()
    identity = [4, options(preferences), str(video.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ino,
                duration, config.provider, config.model, config.base_url, rate]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return core.tts_cache_root().parent / "caption_resume" / (key + ".json")


def write_checkpoint(path, completed, observations, cursor=0, edited=()):
    def rows(cues):
        return [[c.start, c.end, c.text] for c in cues]

    state = dict(completed=completed, observations=rows(observations),
                 cursor=cursor, edited=rows(edited))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, allow_nan=False), encoding="utf8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_checkpoint(path, count, duration):
    if not path.is_file():
        return 0, [], 0, []
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        completed, cursor = data["completed"], data["cursor"]
        observed = [core.Cue(*row) for row in data["observations"]]
        edited = [core.Cue(*row) for row in data["edited"]]
        if not (isinstance(completed, int) and 0 <= completed <= count
                and isinstance(cursor, int) and 0 <= cursor <= len(observed)
                and (not cursor or completed == count)):
            raise ValueError
        for cues in (observed, edited):
            end = 0
            for cue in cues:
                if not end <= cue.start < cue.end <= duration or not isinstance(cue.text, str):
                    raise ValueError
                end = cue.end
        return completed, observed, cursor, edited
    except (ValueError, TypeError, KeyError):
        return 0, [], 0, []


def analyze_video(video, config, progress, rate, report, control, preferences=None):
    status = Status(progress, report, control or CaptionControl(threading.Event()))
    duration = core.media_duration(core.imageio_ffmpeg.get_ffmpeg_exe(), video)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("视频时长无效。")
    status.preferences = options(preferences)
    status.short_video = duration<=60
    count = math.ceil(duration/60)
    # Balance chunks to avoid a very short tail and round-off between cuts.
    edges = [duration*i/count for i in range(count)] + [duration]
    direct = status.preferences["mode"]=="自动" and config.provider == "Qwen API" and re.match(
        r"^qwen(?:[234](?:[.]\d+)?-vl|3[.][5678]|4-max|-vl)", config.model.lower())
    path = checkpoint_path(video, config, rate, duration, status.preferences)
    completed, observations, cursor, edited = read_checkpoint(path, count, duration)
    status.initial = 65*completed/count + 30*cursor/max(1,len(observations))
    status.percent = status.initial
    if completed:
        status.label = f"已恢复 {completed}/{count} 段"
        status("继续上次解析")
    for index in range(completed, count):
        left, right = edges[index:index+2]
        status.label = f"1/3 视觉场记 · 第 {index+1}/{count} 段"
        # Extract representative prior lines plus the exact ending. Never
        # include credentials, frames or video bytes in the saved state.
        stride = max(1, math.ceil(len(observations)/5))
        summary = [c.text[:48] for c in observations[:-2:stride]]
        context = summary + [c.text for c in observations[-2:]]
        if direct and right-left >= 2:
            segment = core.video_observations(video, config, status, left, right-left, context)
        else:
            segment = core.frame_observations(video, config, rate, status, left, right-left, context)
        observations.extend(replace(c, start=left+c.start, end=min(right,left+c.end)) for c in segment)
        write_checkpoint(path, index+1, observations)
        status.percent = 65*(index+1)/count
        status("已保存进度")

    if not observations:
        path.unlink(missing_ok=True)
        raise ValueError("未识别到有效画面内容，请更换视觉模型后重试。")
    status.label = "2/3 全片统稿"

    def save_review(stop, lines):
        write_checkpoint(path, count, observations, stop, lines)
        status.percent = 65 + 30*stop/len(observations)
        status("已校对旁白时长")

    result = core.narrate_events(observations, config, rate, status, force=True,
                                 resume=(cursor, edited), save=save_review)
    status.label = "3/3 时间轴适配"
    status("校准口播时长，保留画面留白")
    result = adapt(result, rate, core.caption_limits, status.preferences["density"])
    if not result:
        path.unlink(missing_ok=True)
        raise ValueError("没有可用的旁白内容，请尝试其他模型或分析方式。")
    status.percent = 100
    status("字幕已完成")
    path.unlink(missing_ok=True)
    return result
