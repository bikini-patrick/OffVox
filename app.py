"""A general Windows tool for timestamped voice-over, subtitles and annotations."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import winsound
from dataclasses import dataclass, replace, asdict
from pathlib import Path
from queue import Empty, Queue
from typing import Callable

import edge_tts
import imageio_ffmpeg
MALE_VOICE = "zh-CN-YunxiNeural"
FEMALE_VOICE = "zh-CN-XiaoxiaoNeural"
FONT_NAME = "Microsoft YaHei UI"
# The editor's reference grid is 1672×943.  The preview viewport is deliberately
# wider than a standard 16:9 player so it occupies the exact central canvas from
# the approved design rather than leaving a large unused side margin.
PREVIEW_WIDTH = 552
PREVIEW_HEIGHT = 310
PREVIEW_FPS = 12
PROJECT_SCHEMA_VERSION = 5
TTS_CONNECT_TIMEOUT = 12
TTS_RECEIVE_TIMEOUT = 90
TTS_MAX_ATTEMPTS = 3
NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TIME_RANGE = re.compile(
    r"(?P<start>\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*"
    r"(?P<end>\d{2}:\d{2}:\d{2}[,.]\d{3})"
)

AI_PROVIDER_DEFAULTS = {
    "本地离线": {"base_url": "", "model": "", "env": ""},
    "Gemini API": {"base_url":"https://generativelanguage.googleapis.com/v1beta/openai","model":"gemini-2.5-flash","env":"GEMINI_API_KEY"},
    "本地视觉模型": {"base_url":"http://localhost:11434/v1","model":"qwen2.5vl","env":""},
    "Qwen API": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3.8-max",
        "env": "DASHSCOPE_API_KEY",
    },
    "DeepSeek API": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
        "env": "DEEPSEEK_API_KEY",
    },
    "OpenAI API": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-5.4-mini",
        "env": "OPENAI_API_KEY",
    },
}

TTS_PROVIDER_AUTO = "自动回退（Edge → 阿里云 → OpenAI）"
TTS_PROVIDER_EDGE = "Edge TTS（免费）"
TTS_PROVIDER_QWEN = "阿里云百炼 TTS"
TTS_PROVIDER_OPENAI = "OpenAI TTS"
TTS_PROVIDER_CLONE = "本地克隆音色（ZipVoice）"
TTS_PROVIDER_LOCAL = "内置离线配音（MeloTTS）"
TTS_PROVIDER_DEFAULTS = {
    TTS_PROVIDER_EDGE: {"base_url": "", "model": "edge-tts", "env": ""},
    TTS_PROVIDER_QWEN: {
        "base_url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
        "model": "qwen3-tts-flash",
        "env": "DASHSCOPE_API_KEY",
    },
    TTS_PROVIDER_OPENAI: {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-tts",
        "env": "OPENAI_API_KEY",
    },
    TTS_PROVIDER_CLONE: {"base_url": "", "model": "zipvoice-distill-int8-v1", "env": ""},
    TTS_PROVIDER_LOCAL: {"base_url": "", "model": "melo-zh-en-int8-a0d5c6a", "env": ""},
}
QWEN_TTS_VOICES = {
    "芊悦（女 · 亲切自然）": "Cherry",
    "苏瑶（女 · 温柔）": "Serena",
    "晨煦（男 · 阳光温暖）": "Ethan",
    "千雪（女 · 二次元）": "Chelsie",
    "茉兔（女 · 活泼）": "Momo",
    "十三（女 · 可爱直率）": "Vivian",
    "月白（男 · 率性）": "Moon",
    "四月（女 · 知性温柔）": "Maia",
}
OPENAI_TTS_VOICES = {
    "Marin（推荐）": "marin",
    "Cedar（推荐）": "cedar",
    "Coral": "coral",
    "Alloy": "alloy",
    "Ash": "ash",
    "Ballad": "ballad",
    "Echo": "echo",
    "Fable": "fable",
    "Nova": "nova",
    "Onyx": "onyx",
    "Sage": "sage",
    "Shimmer": "shimmer",
    "Verse": "verse",
}


# Azure's Chinese voice identifiers are otherwise hard to scan in a dropdown.
# Keep the source voice ID internally; only the display label is localized.
CHINESE_VOICE_NAMES = {
    "Xiaoxiao": "晓晓", "Xiaoyi": "晓伊", "Yunxi": "云希", "Yunyang": "云扬",
    "Yunxia": "云夏", "Yunjian": "云健", "Yunfeng": "云枫", "Yunze": "云泽",
    "Xiaochen": "晓辰", "Xiaohan": "晓涵", "Xiaomeng": "晓梦", "Xiaomo": "晓墨",
    "Xiaoqiu": "晓秋", "Xiaorui": "晓睿", "Xiaoshuang": "晓双", "Xiaoxuan": "晓萱",
    "Xiaoyan": "晓颜", "Xiaoyou": "晓悠", "Xiaozhen": "晓甄",
}

_SIMPLIFIED_CHINESE_CONVERTER: object | None = None


class RenderCancelled(RuntimeError):
    """Raised when the user cancels a render or voice generation job."""


@dataclass(frozen=True)
class AIProviderConfig:
    provider: str = "本地离线"
    api_key: str = ""
    base_url: str = ""
    model: str = ""

    @property
    def enabled(self) -> bool:
        return self.provider != "本地离线"


@dataclass(frozen=True)
class TTSProviderConfig:
    provider: str
    voice: str
    api_key: str = ""
    base_url: str = ""
    model: str = ""


def tts_cache_root() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "ShengHua" / "tts_cache"
    base.mkdir(parents=True, exist_ok=True)
    return base


def tts_cache_key(
    text: str,
    voice: str,
    rate: str,
    volume: str,
    pitch: str,
    provider: str = TTS_PROVIDER_EDGE,
    model: str = "edge-tts",
) -> str:
    payload = {
        "provider": provider,
        "model": model,
        "edge_tts": getattr(edge_tts, "__version__", "unknown") if provider == TTS_PROVIDER_EDGE else "",
        "text": text.replace("\r\n", "\n").strip(),
        "voice": voice,
        "rate": rate,
        "volume": volume,
        "pitch": pitch,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def to_simplified_chinese(text: str) -> str:
    """Normalize automatically obtained Chinese text to Simplified Chinese."""
    if not text:
        return text
    try:
        global _SIMPLIFIED_CHINESE_CONVERTER
        if _SIMPLIFIED_CHINESE_CONVERTER is None:
            from opencc import OpenCC
            _SIMPLIFIED_CHINESE_CONVERTER = OpenCC("t2s")
        return _SIMPLIFIED_CHINESE_CONVERTER.convert(text)  # type: ignore[union-attr]
    except Exception:
        # Recognition stays usable even with a damaged manual installation.
        return text


def voice_display_name(voice: dict[str, str]) -> str:
    """Return a compact, readable label while retaining the full ID as the value."""
    voice_id = voice.get("ShortName", "")
    gender = {"Male": "男", "Female": "女"}.get(voice.get("Gender", ""), "")
    locale = voice.get("Locale", "")
    short_name = re.sub(r"^zh-CN-|Neural$", "", voice_id)
    if locale == "zh-CN" and short_name in CHINESE_VOICE_NAMES:
        return f"{CHINESE_VOICE_NAMES[short_name]}（{gender or '未知'}）"
    return f"{voice_id}（{gender or locale or '未知'}）"


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str
    translation: str = ""
    spoken: str = ""
    role: str = "自然"
    voice: str = ""
    voice_provider: str = ""

    @property
    def caption(self):
        return "\n".join(filter(None, (self.text, self.translation)))


def resource_path(relative: str) -> Path:
    """Return an asset path both from source and from a PyInstaller one-file exe."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / relative


def time_to_seconds(value: str) -> float:
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def seconds_to_time(value: float) -> str:
    value = max(0.0, value)
    hours, remaining = divmod(value, 3600)
    minutes, seconds = divmod(remaining, 60)
    return f"{int(hours):02d}:{int(minutes):02d}:{seconds:06.3f}"


def ass_time(value: float) -> str:
    hours, remaining = divmod(max(value, 0), 3600)
    minutes, remaining = divmod(remaining, 60)
    return f"{int(hours)}:{int(minutes):02d}:{int(remaining):02d}.{int((remaining % 1) * 100):02d}"


def parse_srt(path: Path) -> list[Cue]:
    content = path.read_text(encoding="utf-8-sig", errors="replace").replace("\r\n", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", content.strip()):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if len(lines) < 2:
            continue
        time_index = 1 if lines[0].isdigit() else 0
        match = TIME_RANGE.fullmatch(lines[time_index]) if time_index < len(lines) else None
        if match is None:
            raise ValueError(f"无法识别 SRT 时间行：{lines[time_index]}")
        text = "\n".join(lines[time_index + 1 :]).strip()
        if not text:
            continue
        start, end = time_to_seconds(match.group("start")), time_to_seconds(match.group("end"))
        if end <= start:
            raise ValueError("SRT 中存在结束时间早于开始时间的字幕。")
        cues.append(Cue(start, end, text))
    if not cues:
        raise ValueError("SRT 中没有可用字幕。")
    return sorted(cues, key=lambda cue: cue.start)


def write_srt(cues: list[Cue], target: Path) -> None:
    def stamp(value: float) -> str:
        return seconds_to_time(value).replace(".", ",")

    body: list[str] = []
    for index, cue in enumerate(cues, start=1):
        body.extend([str(index), f"{stamp(cue.start)} --> {stamp(cue.end)}", cue.caption, ""])
    target.write_text("\n".join(body), encoding="utf-8-sig")


def ass_escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def write_ass(
    subtitles: list[Cue],
    annotations: list[Cue],
    target: Path,
    subtitle_size: int = 42,
    annotation_size: int = 30,
    subtitle_position: tuple[float, float] = (0.5, 0.92),
    backdrop: bool = False,
) -> None:
    position_x = round(max(0.0, min(1.0, subtitle_position[0])) * 1920)
    position_y = round(max(0.0, min(1.0, subtitle_position[1])) * 1080)
    lines = [
        "[Script Info]", "Title: Video Voiceover Tool", "ScriptType: v4.00+", "PlayResX: 1920", "PlayResY: 1080",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Subtitle,{FONT_NAME},{subtitle_size},&H00FFFFFF,&H000000FF,&H00101010,&H90000000,0,0,0,0,100,100,0,0,{3 if backdrop else 1},3,1,2,110,110,44,1",
        f"Style: Note,{FONT_NAME},{annotation_size},&H00E8FFFF,&H000000FF,&H00101010,&H00000000,1,0,0,0,100,100,0,0,1,2,1,7,70,70,52,1",
        "", "[Events]", "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]
    for cue in subtitles:
        caption = ass_escape(cue.text)
        if cue.translation:
            caption += rf"\N{{\fs{int(annotation_size)}}}" + ass_escape(cue.translation)
        lines.append(f"Dialogue: 0,{ass_time(cue.start)},{ass_time(cue.end)},Subtitle,,0,0,0,,{{\\an2\\pos({position_x},{position_y})}}{caption}")
    for cue in annotations:
        lines.append(f"Dialogue: 1,{ass_time(cue.start)},{ass_time(cue.end)},Note,,0,0,0,,{ass_escape(cue.text)}")
    target.write_text("\n".join(lines), encoding="utf-8-sig")


def run(command: list[str], *, cwd: Path | None = None) -> None:
    result = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_CONSOLE,
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-1800:] or "FFmpeg 执行失败。")


def run_with_progress(
    command: list[str],
    duration: float,
    on_progress: Callable[[float], None],
    *,
    cwd: Path | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> None:
    """Run FFmpeg and report its encoded-video time as a percentage."""
    monitored = command[:1] + ["-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + command[1:]
    process = subprocess.Popen(
        monitored,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_CONSOLE,
    )
    with process:
        assert process.stdout is not None and process.stderr is not None
        for line in process.stdout:
            if cancelled is not None and cancelled():
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise RenderCancelled("已取消视频生成。")
            key, _, value = line.strip().partition("=")
            if key in {"out_time_us", "out_time_ms"} and value:
                try:
                    on_progress(min(0.99, max(0.0, float(value) / 1_000_000 / max(duration, 0.1))))
                except ValueError:
                    pass
            elif key == "progress" and value == "end":
                on_progress(1.0)
        stderr = process.stderr.read()
        if process.wait():
            raise RuntimeError(stderr.strip()[-1800:] or "FFmpeg 执行失败。")


def media_duration(ffmpeg: str, file: Path) -> float:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_CONSOLE,
    )
    match = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if match is None:
        raise RuntimeError(f"无法读取媒体时长：{file.name}")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def media_has_audio(ffmpeg: str, file: Path) -> bool:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_CONSOLE,
    )
    return "Audio:" in result.stderr


def erase_geometry(ffmpeg, video, region):
    if len(region) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) and 0 <= v <= 1 for v in region):
        raise ValueError("字幕选区无效，请重新框选。")
    x1, y1, x2, y2 = region
    # Parse the first decoded frame size, including display rotation. The PNG
    # header contains the original dimensions even for anamorphic sources.
    frame = subprocess.check_output([ffmpeg, "-v", "error", "-i", str(video), "-map", "0:v:0",
        "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-"], creationflags=NO_CONSOLE)
    if frame[:8] != bytes.fromhex("89504e470d0a1a0a"):
        raise ValueError("无法读取原视频画面尺寸。")
    w, h = (int.from_bytes(frame[n:n+4], "big") for n in (16, 20))
    x, y = math.floor(x1*w), math.floor(y1*h)
    width, height = math.ceil(x2*w)-x, math.ceil(y2*h)-y
    if width < 2 or height < 2:
        raise ValueError("选区过小，请拖动框住字幕。")
    return (w, h), (x, y, width, height)


def erase_filter(dimensions, rect):
    w, h = dimensions
    x, y, width, height = rect
    # Give delogo neighbouring pixels even when the selection touches an edge.
    return (f"format=yuv444p,pad=iw+4:ih+4:2:2,fillborders=2:2:2:2:smear,"
          f"delogo=x={x+2}:y={y+2}:w={width}:h={height},crop={w}:{h}:2:2,"
          "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p")


def erase_picture_subtitles(ffmpeg, video, target, region, start, progress, cancelled, mode="fast"):
    """Repair a normalized rectangle in the displayed (autorotated) video frame."""
    dimensions, rect = erase_geometry(ffmpeg, video, region)
    duration = media_duration(ffmpeg, video)
    command = [ffmpeg, "-y"]
    if start is not None:
        if not math.isfinite(start):
            raise ValueError("预览时间无效。")
        start = max(0, min(start, duration - 5))
        command.extend(["-ss", str(start)])
    command.extend(["-i", str(video), "-map", "0:v:0"])
    if start is not None:
        duration = min(duration, 5)
        command.extend(["-t", str(duration)])
    if mode in ("vsr", "vsr_fast"):
        from vsr_repair import repair
        return repair(ffmpeg, command[2:], target, dimensions, rect, duration, progress, cancelled, speed_first=mode == "vsr_fast")
    if mode != "fast":
        raise ValueError("未知的字幕擦除方式。")
    vf = erase_filter(dimensions, rect)
    command.extend(["-map", "0:a?", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                    "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(target)])
    run_with_progress(command, duration, progress, cancelled=cancelled)


def strip_subtitle_streams(ffmpeg: str, video: Path, target: Path) -> None:
    """Copy video/audio streams into a new file and deliberately omit soft subtitles."""
    run([
        ffmpeg, "-y", "-i", str(video), "-map", "0:v?", "-map", "0:a?", "-c", "copy",
        "-movflags", "+faststart", str(target),
    ])


def extract_preview_audio(ffmpeg: str, video: Path, target: Path) -> bool:
    """Decode a video soundtrack to WAV so Windows can seek/play it reliably."""
    result = subprocess.run(
        [
            ffmpeg, "-y", "-i", str(video), "-vn", "-ac", "2", "-ar", "48000",
            "-c:a", "pcm_s16le", str(target),
        ],
        capture_output=True,
        creationflags=NO_CONSOLE,
    )
    return result.returncode == 0 and target.is_file() and target.stat().st_size > 4096


def _percent_factor(value: str, default: float = 1.0) -> float:
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)%", value.strip())
    if match is None:
        return default
    return max(0.25, min(4.0, 1.0 + float(match.group(1)) / 100.0))


def _pitch_factor(value: str) -> float:
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)Hz", value.strip(), flags=re.IGNORECASE)
    if match is None:
        return 1.0
    # The UI uses small absolute-Hz adjustments. Approximate them around a
    # typical 200 Hz speaking fundamental while preserving requested duration.
    return max(0.75, min(1.25, 1.0 + float(match.group(1)) / 200.0))


def _validated_https_url(value: str, label: str) -> str:
    parsed = urllib.parse.urlparse(value.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{label}必须是有效的 HTTPS 地址。")
    return value.strip()


def _openai_speech_endpoint(base_url: str) -> str:
    value = _validated_https_url(base_url, "OpenAI TTS 地址").rstrip("/")
    return value if value.endswith("/audio/speech") else f"{value}/audio/speech"


def synthesize_cloud_tts(
    config: TTSProviderConfig,
    text: str,
    target: Path,
    *,
    rate: str,
    volume: str,
    pitch: str,
) -> None:
    """Generate one speech file through an authenticated cloud TTS API."""
    if not config.api_key.strip():
        env_name = TTS_PROVIDER_DEFAULTS.get(config.provider, {}).get("env", "")
        hint = f"或设置环境变量 {env_name}" if env_name else ""
        raise ValueError(f"{config.provider} 缺少 API Key，{hint}。")
    headers = {
        "Authorization": f"Bearer {config.api_key.strip()}",
        "Content-Type": "application/json",
        "User-Agent": "OffVox/0.4",
    }
    if config.provider == TTS_PROVIDER_QWEN:
        endpoint = _validated_https_url(config.base_url, "阿里云 TTS 地址")
        payload: dict[str, object] = {
            "model": config.model,
            "input": {"text": text, "voice": config.voice, "language_type": "Chinese"},
        }
        if config.model.startswith("qwen-audio-"):
            endpoint=endpoint.split("/api/v1/")[0]+"/api/v1/services/audio/tts/SpeechSynthesizer"
            payload["input"]={"text":text,"voice":config.voice,"format":"wav","sample_rate":48000}
    elif config.provider == TTS_PROVIDER_OPENAI:
        endpoint = _openai_speech_endpoint(config.base_url)
        payload = {
            "model": config.model,
            "input": text,
            "voice": config.voice,
            "response_format": "mp3",
            "speed": _percent_factor(rate),
            "instructions": (
                "请使用自然、清晰的普通话旁白。"
                f"音量设置为 {volume}，音调设置为 {pitch}；保持客观、简洁的解说风格。"
            ),
        }
    else:
        raise ValueError(f"不支持的云端配音服务：{config.provider}")
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TTS_RECEIVE_TIMEOUT) as response:
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as error:
        detail = error.read(800).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{config.provider} 返回 HTTP {error.code}：{detail or error.reason}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"无法连接 {config.provider}：{error.reason}") from error
    if config.provider == TTS_PROVIDER_OPENAI:
        if len(body) <= 1024 or "json" in content_type.lower():
            detail = body[:800].decode("utf-8", errors="replace")
            raise RuntimeError(f"{config.provider} 未返回有效音频：{detail}")
        target.write_bytes(body)
        return
    try:
        result = json.loads(body.decode("utf-8"))
        audio = result["output"]["audio"]
        audio_data = audio.get("data", "")
        audio_url = audio.get("url", "")
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError("阿里云 TTS 返回了无法解析的响应。") from error
    if audio_data:
        try:
            target.write_bytes(base64.b64decode(audio_data, validate=True))
        except (ValueError, TypeError) as error:
            raise RuntimeError("阿里云 TTS 返回的音频数据无效。") from error
        return
    parsed = urllib.parse.urlparse(str(audio_url))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or not parsed.hostname.endswith("aliyuncs.com"):
        raise RuntimeError("阿里云 TTS 未返回可信的音频下载地址。")
    try:
        with urllib.request.urlopen(str(audio_url), timeout=TTS_RECEIVE_TIMEOUT) as response:
            target.write_bytes(response.read())
    except (urllib.error.HTTPError, urllib.error.URLError) as error:
        raise RuntimeError("阿里云 TTS 音频下载失败。") from error


def cue_rate_for(cue, rate):
    offset = {"激动": 15, "温柔": -12, "严肃": -6}.get(cue.role, 0)
    return f"{max(-50, min(100, int(rate.rstrip('%')) + offset)):+d}%"


def cue_cache_dir(text, config, rate, volume, pitch):
    model = config.model + (":clean-v2" if config.provider == TTS_PROVIDER_CLONE else "")
    return tts_cache_root() / tts_cache_key(text, config.voice, rate, volume, pitch, config.provider, model)


def cue_providers(cue, configs):
    return [replace(c, voice=cue.voice) if cue.voice and cue.voice_provider == c.provider else c for c in configs]


def cached_audio(directory):
    audio = directory / "audio.mp3"
    return audio.is_file() and audio.stat().st_size > 1024


def cue_is_cached(cue, configs, rate, volume, pitch):
    text = (cue.spoken or cue.text).replace("\n", " ").strip()
    configs = cue_providers(cue, configs)
    return all(any(cached_audio(cue_cache_dir(part.strip(), c, cue_rate_for(cue, rate), volume, pitch))
                   for c in configs) for part in text.split("[停顿]") if part.strip())


async def synthesize_cues(
    cues: list[Cue],
    voice: str,
    work_dir: Path,
    ffmpeg: str,
    allow_overflow: bool = False,
    rate: str = "+10%",
    volume: str = "+0%",
    pitch: str = "+0Hz",
    progress: Callable[[str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    providers: list[TTSProviderConfig] | None = None,
    force: bool = False,
) -> list[Path]:
    """Synthesize cues with provider fallback and a content-addressed cache."""
    provider_configs = providers or [TTSProviderConfig(TTS_PROVIDER_EDGE, voice, model="edge-tts")]
    if not provider_configs:
        raise ValueError("没有可用的配音服务。请配置阿里云或 OpenAI API Key。")
    files: list[Path] = []
    active_provider_index = 0
    for index, cue in enumerate(cues):
        if cancelled is not None and cancelled():
            raise RenderCancelled("已取消配音生成。")
        text = (cue.spoken or cue.text).replace("\n", " ").strip()
        cue_rate = cue_rate_for(cue, rate)
        if "[停顿]" in text:
            segments = text.split("[停顿]")
            inputs, labels = [], []
            for part_index, part in enumerate(segments):
                if part.strip():
                    directory = work_dir / f"part_{index}_{part_index}"
                    directory.mkdir(exist_ok=True)
                    part_cue = replace(cue,text=part,spoken=part)
                    paths = await synthesize_cues([part_cue],voice,directory,ffmpeg,True,rate,volume,pitch,progress,cancelled,providers,force)
                    inputs.extend(["-i",str(paths[0])])
                    labels.append(f"[{len(labels)}:a]")
                if part_index+1<len(segments):
                    inputs.extend(["-f","lavfi","-t","0.5","-i","anullsrc=r=48000:cl=mono"])
                    labels.append(f"[{len(labels)}:a]")
            joined = work_dir/f"paused_{index}.mp3"
            run([ffmpeg,"-y",*inputs,"-filter_complex","".join(labels)+f"concat=n={len(labels)}:v=0:a=1[a]","-map","[a]",str(joined)])
            if not allow_overflow:
                joined = fit_speech(ffmpeg,joined,cue.end-cue.start,work_dir/f"fit_{index}.mp3")
            files.append(joined)
            continue
        target: Path | None = None
        provider_errors: list[str] = []
        configs = cue_providers(cue, provider_configs)
        order = list(range(active_provider_index, len(configs)))
        if not force:
            hits = [i for i, c in enumerate(configs) if cached_audio(cue_cache_dir(text, c, cue_rate, volume, pitch))]
            order = list(dict.fromkeys(hits + order))
        for provider_index in order:
            config = configs[provider_index]
            cache_dir = cue_cache_dir(text, config, cue_rate, volume, pitch)
            cache_audio = cache_dir / "audio.mp3"
            cache_metadata = cache_dir / "metadata.jsonl"
            if not force and cached_audio(cache_dir):
                target = cache_audio
                active_provider_index = provider_index
                if progress is not None:
                    progress(f"正在复用第 {index + 1}/{len(cues)} 条配音缓存（{config.provider}）…")
                break
            cache_dir.mkdir(parents=True, exist_ok=True)
            download = work_dir / f"voice_{index:03d}_{provider_index}.download"
            normalized = work_dir / f"voice_{index:03d}_{provider_index}.mp3"
            metadata_target = work_dir / f"voice_{index:03d}_{provider_index}.metadata.jsonl"
            last_error: Exception | None = None
            for attempt in range(1, TTS_MAX_ATTEMPTS + 1):
                if cancelled is not None and cancelled():
                    raise RenderCancelled("已取消配音生成。")
                for temporary in (download, normalized, metadata_target):
                    temporary.unlink(missing_ok=True)
                if progress is not None:
                    suffix = f"，第 {attempt} 次尝试" if attempt > 1 else ""
                    progress(
                        f"正在用 {config.provider} 生成第 {index + 1}/{len(cues)} 条配音{suffix}…"
                    )
                try:
                    if config.provider == TTS_PROVIDER_EDGE:
                        communicate = edge_tts.Communicate(
                            text,
                            voice=config.voice,
                            rate=cue_rate,
                            volume=volume,
                            pitch=pitch,
                            boundary="WordBoundary",
                            connect_timeout=TTS_CONNECT_TIMEOUT,
                            receive_timeout=TTS_RECEIVE_TIMEOUT,
                        )
                        with download.open("wb") as audio, metadata_target.open("w", encoding="utf-8") as metadata:
                            async for chunk in communicate.stream():
                                if cancelled is not None and cancelled():
                                    raise RenderCancelled("已取消配音生成。")
                                if chunk["type"] == "audio":
                                    audio.write(chunk["data"])
                                elif chunk["type"] in {"WordBoundary", "SentenceBoundary"}:
                                    json.dump(chunk, metadata, ensure_ascii=False)
                                    metadata.write("\n")
                        if download.stat().st_size <= 1024:
                            raise RuntimeError("Edge TTS 没有返回有效音频。")
                        os.replace(download, cache_audio)
                        if metadata_target.is_file():
                            os.replace(metadata_target, cache_metadata)
                    else:
                        if config.provider == TTS_PROVIDER_CLONE:
                            from local_clone import synthesize as clone_speech
                            await asyncio.to_thread(clone_speech, text, download, config.voice)
                        elif config.provider == TTS_PROVIDER_LOCAL:
                            from offline_voice import synthesize
                            await asyncio.to_thread(synthesize, text, download)
                        else:
                            await asyncio.to_thread(synthesize_cloud_tts, config, text, download,
                                                    rate=cue_rate, volume=volume, pitch=pitch)
                        if not download.is_file() or download.stat().st_size <= 1024:
                            raise RuntimeError(f"{config.provider} 没有返回有效音频。")
                        audio_filters: list[str] = []
                        if config.provider in (TTS_PROVIDER_QWEN, TTS_PROVIDER_LOCAL, TTS_PROVIDER_CLONE):
                            pitch_factor = _pitch_factor(pitch)
                            audio_filters.extend(
                                [
                                    "aresample=48000", f"asetrate=48000*{pitch_factor:.4f}",
                                    "aresample=48000",
                                    f"atempo={_percent_factor(cue_rate) / pitch_factor:.4f}",
                                ]
                            )
                        audio_filters.append(f"volume={_percent_factor(volume):.3f}")
                        if config.provider == TTS_PROVIDER_CLONE:
                            audio_filters.append("afftdn=nr=5:nf=-52,alimiter=limit=0.94:level=0:latency=1")
                        run(
                            [
                                ffmpeg,
                                "-y",
                                "-i",
                                str(download),
                                "-filter:a",
                                ",".join(audio_filters),
                                "-c:a",
                                "libmp3lame",
                                "-b:a",
                                "192k",
                                str(normalized),
                            ]
                        )
                        os.replace(normalized, cache_audio)
                        cache_metadata.write_text(
                            json.dumps({"provider": config.provider, "model": config.model}, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    target = cache_audio
                    active_provider_index = provider_index
                    break
                except RenderCancelled:
                    raise
                except Exception as error:
                    last_error = error
                    for temporary in (download, normalized, metadata_target):
                        temporary.unlink(missing_ok=True)
                    if isinstance(error, (TypeError, ValueError)) or "403" in str(error):
                        break
                    if attempt < TTS_MAX_ATTEMPTS:
                        await asyncio.sleep(2 ** (attempt - 1))
            if target is not None:
                break
            provider_errors.append(f"{config.provider}：{last_error}")
            if progress is not None and provider_index + 1 < len(provider_configs):
                progress(f"{config.provider} 不可用，正在切换备用配音服务…")
        if target is None:
            raise RuntimeError(
                f"第 {index + 1} 条配音生成失败：" + "；".join(provider_errors)
            )
        if index + 1 < len(cues):
            await asyncio.sleep(0.15)
        if not allow_overflow:
            target = fit_speech(ffmpeg,target,cue.end-cue.start,work_dir/f"fit_{index}.mp3")
        files.append(target)
    return files


def fit_speech(ffmpeg, source, slot, target):
    if slot <= 0:
        raise ValueError("字幕时长必须大于零。")
    speed = media_duration(ffmpeg,source)/slot
    if speed <= 1:
        return source
    filters = []
    while speed>2:
        filters.append("atempo=2")
        speed/=2
    run([ffmpeg,"-y","-i",str(source),"-af",",".join(filters+[f"atempo={speed:.6f}"]),str(target)])
    return target


def build_tts_audio(
    ffmpeg: str,
    video_duration: float,
    cues: list[Cue],
    voice_files: list[Path],
    target: Path,
    sequentialize: bool = False,
) -> None:
    command = [ffmpeg, "-y"]
    for file in voice_files:
        command.extend(["-i", str(file)])
    parts = [f"anullsrc=r=48000:cl=mono,atrim=duration={video_duration:.3f}[silence]"]
    inputs = ["[silence]"]
    next_available = 0.0
    for index, cue in enumerate(cues):
        start = max(cue.start, next_available) if sequentialize else cue.start
        if sequentialize:
            next_available = start + media_duration(ffmpeg, voice_files[index])
        delay = round(start * 1000)
        parts.append(f"[{index}:a]aresample=48000,adelay={delay}|{delay}[voice{index}]")
        inputs.append(f"[voice{index}]")
    parts.append("".join(inputs) + f"amix=inputs={len(inputs)}:duration=longest:normalize=0[mixed]")
    parts.append(f"[mixed]atrim=duration={video_duration:.3f}[voice]")
    command.extend(["-filter_complex", ";".join(parts), "-map", "[voice]", "-c:a", "libmp3lame", "-b:a", "192k", str(target)])
    run(command)


def final_audio_filter(
    mute_original_audio: bool,
    source_has_audio: bool,
    *,
    has_background_music: bool = False,
    background_volume: float = 0.18,
    duration: float = 0.0,
) -> str:
    """Mix voice-over with optional source audio and looping background music."""
    parts = ["[1:a]anull[voice]"]
    inputs = ["[voice]"]
    if not mute_original_audio and source_has_audio:
        parts.append("[0:a]volume=0.18[bed]")
        inputs.append("[bed]")
    if has_background_music:
        parts.append(
            f"[2:a]aresample=48000,volume={max(0.0, min(1.0, background_volume)):.3f},"
            f"atrim=duration={max(duration, 0.1):.3f}[music]"
        )
        inputs.append("[music]")
    if len(inputs) == 1:
        parts.append(f"{inputs[0]}alimiter=limit=0.95[a]")
    else:
        parts.append("".join(inputs) + f"amix=inputs={len(inputs)}:duration=longest:normalize=0,alimiter=limit=0.95[a]")
    return ";".join(parts)


def ai_chat_endpoint(base_url: str) -> str:
    """Return the OpenAI-compatible Chat Completions endpoint for a provider."""
    value = base_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(value)
    is_local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme not in ({"https"} if not is_local else {"http", "https"}) or not parsed.netloc:
        raise ValueError("API 地址必须是 HTTPS；仅本机 localhost 可使用 HTTP。")
    if value.endswith("/chat/completions"):
        return value
    return f"{value}/chat/completions"


def api_chat_completion(
    config: AIProviderConfig,
    messages: list[dict[str, object]],
    *,
    json_output: bool = False,
    timeout: float = 90.0,
    caption_progress: Callable[[str], None] | None = None,
    adaptive: bool = False,
) -> str:
    """Call an OpenAI-compatible chat/vision endpoint without an SDK dependency."""
    if not config.enabled:
        raise ValueError("当前使用本地离线模式，无需调用 API。")
    if not config.api_key.strip():
        env_name = AI_PROVIDER_DEFAULTS.get(config.provider, {}).get("env", "")
        hint = f"，或设置环境变量 {env_name}" if env_name else ""
        raise ValueError(f"请填写 {config.provider} 的 API Key{hint}。")
    if not config.model.strip():
        raise ValueError("请填写 API 模型名称。")
    payload: dict[str, object] = {
        "model": config.model.strip(),
        "messages": messages,
        "stream": False,
        "temperature": 0.1,
    }
    if json_output:
        payload["response_format"] = {"type": "json_object"}
    retry_caption = caption_progress is not None
    if (retry_caption and config.provider == "DeepSeek API" and urllib.parse.urlsplit(config.base_url).hostname == "api.deepseek.com"
            and config.model.strip().lower() in {"deepseek-flash","deepseek-v4-flash","deepseek-v4-flash-vision-exp"}):
        payload["thinking"] = {"type": "disabled"}
    request = urllib.request.Request(
        ai_chat_endpoint(config.base_url),
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key.strip()}",
            "Content-Type": "application/json",
            "User-Agent": "OffVox/0.3",
        },
        method="POST",
    )
    def send():
        with urllib.request.urlopen(request, timeout=max(timeout, 180) if retry_caption else timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    control = getattr(caption_progress, "control", None)
    attempts = 4 if retry_caption and not adaptive else 1
    for attempt in range(attempts):
        if retry_caption:
            caption_progress("")
        try:
            data = control.request(send) if control is not None else send()
            # A gateway can report a timeout in JSON after sending HTTP 200.
            if retry_caption and isinstance(data, dict) and isinstance(data.get("error"), dict):
                info = data["error"]
                detail = str(info.get("message") or info.get("code") or "")
                if re.search(r"timed?[_ -]?out|超时", detail, re.I):
                    raise TimeoutError(detail)
                raise RuntimeError(f"{config.provider} 返回错误：{detail[:240]}")
            break
        except urllib.error.HTTPError as error:
            if not retry_caption or error.code not in (408, 502, 503, 504):
                detail = error.read(800).decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"{config.provider} 返回 HTTP {error.code}：{detail or error.reason}") from error
            error.close()
            cause = error
        except urllib.error.URLError as error:
            if not isinstance(error.reason, TimeoutError):
                raise RuntimeError(f"无法连接 {config.provider}：{error.reason}") from error
            cause = error
        except TimeoutError as error:
            cause = error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise RuntimeError(f"{config.provider} 返回了无法解析的响应。") from error
        if adaptive:
            raise TimeoutError(f"{config.provider} 解析超时或网关不可用") from cause
        if attempt + 1 == attempts:
            hint = "，当前步骤重试后仍无响应，请稍后重试。" if retry_caption else "，请稍后重试。"
            raise RuntimeError(f"{config.provider} 请求超时{hint}") from cause
        caption_progress(f"{config.provider} 请求超时，重试 {attempt+1}/3…")
        time.sleep(2**attempt)
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"{config.provider} 返回了无法解析的响应。") from error
    if isinstance(content, list):
        content = "".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"{config.provider} 未返回有效文本。")
    return content.strip()


def test_vision_connection(config: AIProviderConfig) -> str:
    from secrets import choice
    from PIL import Image

    colors = {"红": "red", "绿": "lime", "蓝": "blue", "黄": "yellow"}
    expected = "".join(choice(tuple(colors)) for _ in range(3))
    image = Image.new("RGB", (288, 96))
    for index, color in enumerate(expected):
        image.paste(colors[color], (96 * index, 0, 96 * (index + 1), 96))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    content = [{"type": "text", "text": "图片从左到右分为三等份。依次写出每份的颜色，用红绿蓝黄中的三个汉字回答，颜色可重复。"},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}}]
    result = api_chat_completion(config, [{"role": "user", "content": content}])
    if "".join(c for c in result if c in colors) != expected:
        raise ValueError("模型已响应，但未正确识别测试画面。请核对视觉模型或重试。")
    return "模型已正确识别测试画面。"


def _parse_json_object(value: str) -> dict[str, object]:
    cleaned = value.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise RuntimeError("AI 内容字幕结果不是有效 JSON。") from error
    if not isinstance(result, dict):
        raise RuntimeError("AI 内容字幕结果必须是 JSON 对象。")
    return result


def sample_video_frames(video, work_dir, progress, *, offset, duration):
    """Decode once per segment. Keep motion at 2 s intervals and stills at 5 s."""
    from PIL import Image, ImageChops, ImageStat
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    progress("分析画面变化")
    command = [ffmpeg, "-nostdin", "-y", "-ss", str(offset), "-t", str(duration),
               "-i", str(video), "-map", "0:v:0", "-an", "-vf",
               "fps=1:round=up,scale=w='min(768,iw)':h='min(768,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
               "-q:v", "5", str(work_dir / "frame-%03d.jpg")]
    run(command)
    frames = []
    previous = None
    for index, path in enumerate(sorted(work_dir.glob("frame-*.jpg"))):
        if index >= duration:
            break
        if frames and index - last < 2:
            continue
        with Image.open(path) as image:
            thumb = image.convert("L").resize((96, 54))
        if previous is not None and index - last < 5:
            diff = ImageStat.Stat(ImageChops.difference(thumb, previous))
            if diff.rms[0] < 10:
                continue
        frames.append((min(index + 0.5, duration), path))
        previous, last = thumb, index
    if not frames:
        raise RuntimeError(f"无法抽取 {seconds_to_time(offset)} 的视频画面。")
    return duration, frames


def process_ranges(total, size, process, progress, *, seconds=False, start=0):
    """Advance only after a successful request. Retry a smaller prefix on timeout."""
    while start < total:
        end = min(total, start + size)
        for attempt in range(4):
            progress("")
            try:
                process(start, end)
                break
            except TimeoutError as error:
                if attempt == 3:
                    raise RuntimeError("解析重试 3 次后仍超时，请稍后再试。") from error
                if seconds:
                    if end - start >= 4:
                        end = (start + end) / 2
                    unit = f"{end-start:.1f} 秒"
                else:
                    end = start + math.ceil((end-start)/2)
                    unit = f"{end-start} 项"
                progress(f"请求超时，按 {unit} 重试 {attempt+1}/3")
                control = getattr(progress, "control", None)
                if control:
                    control.cancelled.wait(2**attempt)
                    control.checkpoint()
                else:
                    time.sleep(2**attempt)
        if attempt:
            size = end - start
        start = end


def visual_caption_boundaries(frame_times: list[float], duration: float) -> list[float]:
    return [0.0, *((left + right) / 2 for left, right in zip(frame_times, frame_times[1:])), duration]


def caption_limits(boundaries: list[float], rate: str) -> list[int]:
    # Allow a quarter second for a pause. Faster TTS should not invite denser copy.
    speed = max(0.5, min(1.0, 1 + int(rate.rstrip("%")) / 100))
    return [max(0, min(36, math.floor((end - start - 0.25) * 3.5 * speed)))
            for start, end in zip(boundaries, boundaries[1:])]


def validate_caption_batch(content: str, expected: set[int]) -> dict[int, str]:
    items = _parse_json_object(content).get("items")
    if not isinstance(items, list):
        raise RuntimeError("AI 内容字幕结果缺少 items 数组。")
    texts = {}
    for item in items:
        if not isinstance(item, dict) or not str(item.get("index", "")).isdigit():
            raise RuntimeError("AI 内容字幕返回了无效的画面索引。")
        index = int(item["index"])
        if index in texts or not isinstance(item.get("text"), str):
            raise RuntimeError("AI 内容字幕索引重复或缺少正文。")
        texts[index] = to_simplified_chinese(" ".join(item["text"].split()))
    if texts.keys() != expected:
        raise RuntimeError("AI 内容字幕返回的画面索引不完整，请重试或更换视觉模型。")
    return texts


def caption_spans(content: str, start: int, count: int):
    """Accept individual frames or adjacent groups, keeping every slot accounted for."""
    items = _parse_json_object(content).get("items")
    if not isinstance(items, list):
        raise RuntimeError("AI 字幕缺少 items 数组。")
    spans = {}
    covered = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise RuntimeError("AI 字幕段格式错误。")
        first = item.get("index")
        last = item.get("end_index", first)
        if not all(str(v).isdigit() for v in (first, last)):
            raise RuntimeError("AI 字幕段的起止索引无效。")
        first, last = int(first), int(last)
        if not start <= first <= last < start + count:
            raise RuntimeError("AI 字幕段超出本组画面范围。")
        slots = set(range(first, last + 1))
        if slots & covered:
            raise RuntimeError("AI 字幕段重复覆盖了同一画面。")
        covered.update(slots)
        spans[first] = (last, to_simplified_chinese(" ".join(item["text"].split())))
    if len(covered) != count:
        raise RuntimeError("AI 字幕段遗漏了画面，请重试。")
    return dict(sorted(spans.items()))


def visual_items_to_cues(
    frame_times: list[float],
    duration: float,
    items: list[object],
) -> list[Cue]:
    """Map model descriptions back onto deterministic, non-overlapping time ranges."""
    if not frame_times or duration <= 0:
        return []
    texts: dict[int, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item["index"])
            text = to_simplified_chinese(str(item.get("text", "")).strip())
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= index < len(frame_times):
            texts[index] = text
    boundaries = visual_caption_boundaries(frame_times, duration)
    cues: list[Cue] = []
    for index in range(len(frame_times)):
        text = texts.get(index, "")
        if not text:
            continue
        start = max(0.0, min(duration, boundaries[index]))
        end = max(start, min(duration, boundaries[index + 1]))
        if end - start < 0.15:
            continue
        if cues and cues[-1].text == text and abs(cues[-1].end - start) < 0.02:
            previous = cues[-1]
            cues[-1] = Cue(previous.start, end, previous.text)
        else:
            cues.append(Cue(start, end, text))
    return cues


def fit_caption(limit, *candidates):
    """Prefer complete lines, then a clause. Keep unresolved text for manual review."""
    options = [t.strip() for t in candidates if t and t.strip()]
    for text in options:
        if len(text) <= limit:
            return text
        plain = text.rstrip("。！？!?.，,；;…")
        if plain and len(plain) <= limit:
            return plain
    for text in options:
        clause = re.split(r"[，,。！？!?；;]", text, maxsplit=1)[0].strip()
        if 2 <= len(clause) <= limit:
            return clause
    return min(options, key=len) if options else ""


def narrate_events(cues, config, rate, progress, *, force=False, resume=None, save=None):
    """Edit the observed events together, retaining source intervals and real pauses."""
    if len(cues) < 3 and not force and all(len(c.text)<=caption_limits([c.start,c.end],rate)[0] for c in cues):
        return cues
    progress("正在串联动作、合并重复描述并校对旁白时长…")
    cursor, result = resume or (0, [])
    outline = [c.text[:60] for c in cues[::max(1, math.ceil(len(cues)/16))]]

    def review(start, stop):
        progress(f"全文润色 {start+1}–{stop}/{len(cues)}")
        batch = cues[start:stop]
        records = [dict(index=i, start=c.start, end=c.end, text=c.text,
                        limit=caption_limits([c.start, c.end], rate)[0]) for i,c in enumerate(batch)]
        prompt = (
            "为无声视频撰写可以从头连读的中文旁白。输入是按时间排列的观察记录。先找出主体和动作发展的顺序，"
            "将同一动作的铺垫、变化、结果合写成自然句，保留重要转折。不要连续重复主语，也不要逐项罗列背景。"
            "不补造动机、对白、物种或因果。不同场景分开，超过一秒的空档不要跨越。"
            "outline、previous 和 following 仅作衔接参考，只改写 observations。避免复述上段。"
            "单条不得超过 limit 字，短时段可与相邻连续动作合写，按合并时长计算字数。每项用 index 和 end_index 引用一段连续记录，所有记录均须覆盖，无意义的背景可用空 text。"
            f"含标点每秒最多 {3.5*max(.5,min(1.,1+int(rate.rstrip('%'))/100)):.2f} 字，每段留约0.25秒停顿且最多36字。"
            '返回 JSON {"items":[{"index":0,"end_index":1,"text":"…"}]}。'
        )
        history = [c.text for c in result[-2:]]
        messages = [{"role":"system","content":prompt},{"role":"user","content":
                     json.dumps(dict(outline=outline, previous=history, observations=records,
                                     following=[c.text for c in cues[stop:stop+2]]),ensure_ascii=False)}]
        fallback = None
        for attempt in range(2):
            reply = api_chat_completion(config,messages,json_output=True,timeout=180,caption_progress=progress,adaptive=True)
            try:
                spans = caption_spans(reply, 0, len(batch))
                edited, issues = [], []
                for first, (last, text) in spans.items():
                    left, right = batch[first].start, batch[last].end
                    if any(batch[k].start - batch[k-1].end > 1 for k in range(first+1, last+1)):
                        issues.append(f"索引 {first}–{last} 跨过空档，请拆开")
                        edited.extend(batch[first:last+1])
                        continue
                    if not text:
                        continue
                    limit = caption_limits([left, right], rate)[0]
                    original = batch[first].text if first == last else ""
                    line = fit_caption(limit, text, original) if len(text) > limit else text
                    if len(line) > limit:
                        issues.append(f"索引 {first}–{last} 最多 {limit} 字")
                    edited.append(Cue(left, right, line))
                if not edited:
                    raise ValueError("请保留可见的主要动作。")
                if fallback is None or len(issues) <= fallback[0]:
                    fallback = (len(issues), edited)
                if not issues:
                    break
                feedback = "；".join(issues) + "。仅修改上述问题，可合并连续动作。返回完整 items。"
            except (RuntimeError, ValueError) as exc:
                feedback = str(exc)
            if not attempt:
                messages.extend([{"role":"assistant","content":reply},{"role":"user","content":feedback}])
        # Never discard a whole batch because one line still needs editing.
        result.extend(fallback[1] if fallback else batch)
        if save:
            save(stop, result)

    process_ranges(len(cues), 36, review, progress, start=cursor)
    return result


def video_observations(video, config, progress, offset, duration, context):
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    cues = []
    with tempfile.TemporaryDirectory(prefix="offvox-video-") as folder:
        clip = Path(folder) / "clip.mp4"

        def analyze(start, stop):
            length = stop - start
            progress("分析无声视频")
            run([ffmpeg,"-y","-ss",str(offset+start),"-i",str(video),"-t",str(length),"-map","0:v:0",
                 "-an","-sn","-dn","-map_metadata","-1","-vf",
                 "fps=4,scale=768:768:force_original_aspect_ratio=decrease:force_divisible_by=2",
                 "-c:v","libx264","-pix_fmt","yuv420p","-crf","24","-maxrate","480k","-bufsize","480k",
                 "-movflags","+faststart",str(clip)])
            encoded=base64.b64encode(clip.read_bytes()).decode("ascii")
            prompt=(f"完整观看这段{length:.3f}秒无声视频，按动作发展写成可连续朗读的旁白。"
                    "记录场景或动作发生变化的起止秒数，用片段内时间。同一动作写成一句，背景不单列，允许留白。"
                    "仅描述确实可见的事，不提及视频中的声音。每秒约3个汉字，最多36字。"
                    '返回 JSON {"items":[{"start":0,"end":4.2,"text":"…"}]}。'
                    +"前段末尾仅用于衔接："+json.dumps(context + [c.text for c in cues[-2:]],ensure_ascii=False))
            messages=[{"role":"user","content":[{"type":"video_url","video_url":{"url":"data:video/mp4;base64,"+encoded},"fps":4},
                                                 {"type":"text","text":prompt}]}]
            reply=api_chat_completion(config,messages,json_output=True,timeout=180,caption_progress=progress,adaptive=True)
            items=_parse_json_object(reply).get("items")
            if not isinstance(items,list):
                raise ValueError("视频模型没有返回带时间的观察记录。")
            prev=0.
            for row in items:
                left,right=float(row["start"]),float(row["end"])
                if not all(map(math.isfinite,(left,right))) or left<prev-.05 or right>length+.1:
                    raise ValueError("视频模型返回的时间不在当前片段内。")
                left,right=max(prev,left),min(length,right)
                if right<=left:
                    raise ValueError("视频模型返回了无效的动作时长。")
                prev=right
                if not isinstance(row["text"],str):
                    raise ValueError("视频模型返回的字幕正文无效。")
                text=to_simplified_chinese(row["text"].strip())
                if text:
                    cues.append(Cue(start+left,start+right,text))

        process_ranges(duration, duration, analyze, progress, seconds=True)
    return cues


def generate_visual_caption_cues(video, config, progress, *, rate="+0%", report=None, control=None):
    from caption_pipeline import analyze_video
    if not config.enabled:
        raise ValueError("请先选择支持视觉输入的模型。")
    return analyze_video(video, config, progress, rate, report, control)


def frame_observations(video, config, rate, progress, offset, duration, context):
    system = (
        "你是无声视频的中文内容字幕编写器。根据按时间顺序提供的视频画面，描述观众实际能看到的"
        "场景、人物动作和明显变化。文字应客观、简洁、自然，适合直接作为屏幕字幕和旁白。"
        "不得虚构对话、声音、身份、因果或画面外信息；不要使用‘画面中’‘镜头里’等套话。"
        "先通览整组图片，写一段可以连续朗读的解说，再按动作或话题的自然停顿划分字幕。"
        "采样点只用于观察；同一操作或连续动作可以跨相邻画面写成一句。切换场景时另起一句。"
        "例如连续出现设置页、字幕面板和字号变化，可写‘打开设置后，进入字幕面板调整字号。’"
        "示例仅说明写法，正文必须以输入画面为准。承接上文省略重复主语，不逐帧报幕，不要每句都用‘然后’。"
        "单帧按所示字数限制，多帧合并可使用合并时段的朗读预算，每段最多36字，含标点。"
        "不为凑数添加背景描述，无新信息可留空。覆盖本组全部索引，各段连续且不重叠。"
        '返回 JSON，例如 {"items":[{"index":0,"end_index":2,"text":"…"},{"index":3,"text":""}]}。'
    )
    with tempfile.TemporaryDirectory(prefix="shenghua-vision-") as temp_name:
        duration, frames = sample_video_frames(video, Path(temp_name), progress, offset=offset, duration=duration)
        boundaries = visual_caption_boundaries([t for t, _ in frames], duration)
        limits = caption_limits(boundaries, rate)
        all_items: list[object] = []
        previous_lines = []
        batch_size = 3 if config.provider == "DeepSeek API" else 6
        def analyze(start, stop):
            batch = frames[start:stop]
            user_content: list[dict[str, object]] = [
                {
                    "type": "text",
                    "text": (
                        f"视频总时长 {seconds_to_time(duration)}。以下是本段第 {start+1} 至 {stop} 张"
                        "按时间顺序采样的画面。为本组撰写连贯的简体中文旁白，只输出约定 JSON。"
                        + ("上组已写的台词仅供衔接，不要复述：" + json.dumps(context + previous_lines[-2:], ensure_ascii=False) if context or previous_lines else "")
                    ),
                }
            ]
            for index, (timestamp, frame_path) in enumerate(batch, start):
                encoded = base64.b64encode(frame_path.read_bytes()).decode("ascii")
                user_content.append(
                    {"type": "text", "text": (
                        f"index={index}，采样时间={seconds_to_time(timestamp)}，"
                        f"字幕区间={boundaries[index]:.3f}至{boundaries[index+1]:.3f}秒，"
                        f"可用时长={boundaries[index+1]-boundaries[index]:.3f}秒，最多{limits[index]}字。"
                    )}
                )
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{encoded}", "detail": "low"},
                    }
                )
            progress(f"正在用 {config.provider} 理解视频画面（{stop}/{len(frames)}）…")
            content = api_chat_completion(
                config,
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
                ],
                json_output=True,
                timeout=180, caption_progress=progress, adaptive=True,
            )
            spans = caption_spans(content, start, len(batch))
            texts = {}
            span_limits = {}
            overlong = []
            for index, (last, text) in spans.items():
                limit = caption_limits([boundaries[index], boundaries[last+1]], rate)[0]
                span_limits[index] = limit
                texts[index] = text if limit >= 2 else ""
                if len(texts[index]) > limit:
                    overlong.append({"index": index, "limit": limit, "text": text,
                                     "context": (previous_lines + list(texts.values())[:-1])[-2:]})
            # Keep action details for the continuity pass before shortening a
            # dense sequence to fit isolated frame intervals.
            if sum(bool(text) for text in texts.values()) >= 3:
                overlong.clear()
            def shorten(first, last):
                group = overlong[first:last]
                progress(f"正在按配音时长精简 {len(group)} 条字幕…")
                revised = api_chat_completion(config, [
                    {"role": "system", "content": "只压缩提供的字幕，每句保留核心事实，保留与 context 的衔接，写成自然短句。"
                     "每条 text 含标点不得超过 limit，不得添加说明。返回 JSON 对象 items，每项含原 index 和 text。"},
                    {"role": "user", "content": json.dumps(group, ensure_ascii=False)},
                ], json_output=True, timeout=180, caption_progress=progress, adaptive=True)
                try:
                    short = validate_caption_batch(revised, {r["index"] for r in group})
                except (RuntimeError, ValueError):
                    # Keep the original observations for the continuity pass.
                    return
                for index, text in short.items():
                    texts[index] = fit_caption(span_limits[index], text, texts[index])

            if overlong:
                process_ranges(len(overlong), len(overlong), shorten, progress)
            for index, text in texts.items():
                if text:
                    previous_lines.append(text)
                # Identical entries within a span become one cue and one TTS request.
                all_items.extend({"index": slot, "text": text}
                                 for slot in range(index, spans[index][0] + 1))
        process_ranges(len(frames), batch_size, analyze, progress)
    return visual_items_to_cues([timestamp for timestamp, _ in frames], duration, all_items)


def render(
    video: Path,
    subtitles: list[Cue],
    annotations: list[Cue],
    output: Path,
    progress: Callable[[str], None],
    subtitle_size: int = 42,
    annotation_size: int = 30,
    subtitle_position: tuple[float, float] = (0.5, 0.92),
    burn_subtitles: bool = True,
    mute_original_audio: bool = False,
    background_music: Path | None = None,
    background_volume: float = 0.18,
    progress_percent: Callable[[float], None] | None = None,
    voice_id: str = MALE_VOICE,
    tts_rate: str = "+10%",
    tts_volume: str = "+0%",
    tts_pitch: str = "+0Hz",
    tts_providers: list[TTSProviderConfig] | None = None,
    generate_voiceover: bool = True,
    cancelled: Callable[[], bool] | None = None,
    resolution: str = "原始",
    natural: bool = False,
    duck: bool = False,
    backdrop: bool = False,
    separated_music: bool = False,
    erasure: dict | None = None,
) -> Path:
    if not video.is_file():
        raise ValueError("请选择有效的视频文件。")
    if generate_voiceover and not subtitles and not erasure and not background_music:
        raise ValueError("请至少添加一条字幕与配音。")
    generate_voiceover = generate_voiceover and bool(subtitles)
    use_background_music = background_music is not None and background_volume > 0.002
    if use_background_music and (not background_music.is_file() or not media_has_audio(imageio_ffmpeg.get_ffmpeg_exe(), background_music)):
        raise ValueError("背景音乐文件无效，或文件中不包含可用音频。")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    video_duration = media_duration(ffmpeg, video)
    if max((cue.end for cue in subtitles + annotations), default=0) > video_duration + 0.1:
        raise ValueError("字幕或注释的结束时间超过视频时长。")
    output = output.with_suffix(".mov" if output.suffix.lower()==".mov" else ".mp4")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial_output = output.with_name(f"{output.stem}.partial{output.suffix}")
    partial_output.unlink(missing_ok=True)
    report_percent = progress_percent or (lambda _value: None)
    report_percent(0.02)

    try:
        with tempfile.TemporaryDirectory(prefix="video_voiceover_") as temp_name:
            temp = Path(temp_name)
            write_ass(subtitles if burn_subtitles else [], annotations, temp / "subtitles.ass", subtitle_size, annotation_size, subtitle_position, backdrop)
            voice_file = temp / "voiceover.mp3"
            if generate_voiceover:
                progress("正在生成 AI 配音…" if burn_subtitles else "正在生成 AI 配音；较长旁白会自动顺延…")
                voice_files = asyncio.run(
                    synthesize_cues(
                        subtitles, voice_id, temp, ffmpeg, allow_overflow=natural,
                        rate=tts_rate, volume=tts_volume, pitch=tts_pitch,
                        progress=progress, cancelled=cancelled, providers=tts_providers,
                    )
                )
                if cancelled is not None and cancelled():
                    raise RenderCancelled("已取消视频生成。")
                build_tts_audio(ffmpeg, video_duration, subtitles, voice_files, voice_file, sequentialize=natural)
            else:
                progress("正在按混音设置处理原声与配乐…")
            report_percent(0.35)
            progress("正在烧录字幕、注释和配音…" if generate_voiceover else "正在烧录字幕和注释…")
            audio_filter = final_audio_filter(
                mute_original_audio if generate_voiceover or separated_music else False,
                media_has_audio(ffmpeg, video),
                has_background_music=use_background_music,
                background_volume=background_volume,
                duration=video_duration,
            )
            command = [ffmpeg, "-y", "-i", str(video)]
            if generate_voiceover:
                command.extend(["-i", str(voice_file)])
            else:
                command.extend(["-f", "lavfi", "-t", f"{video_duration:.3f}", "-i", "anullsrc=r=48000:cl=stereo"])
            if use_background_music and background_music is not None:
                command.extend(["-stream_loop", "-1", "-i", str(background_music)])
            if duck and use_background_music and generate_voiceover:
                audio_filter = audio_filter.replace("[1:a]anull[voice]", "[1:a]asplit[voice][side]").replace("[music];","[musicbed];[musicbed][side]sidechaincompress=threshold=0.025:ratio=8:release=350[music];")
            scale = "" if resolution == "原始" else f"scale=-2:{int(resolution[:-1])},"
            codec = ["-c:v","prores_ks","-profile:v","3","-pix_fmt","yuv422p10le","-c:a","pcm_s16le"] if output.suffix == ".mov" else ["-c:v","libx264","-preset","medium","-crf","20","-c:a","aac","-b:a","192k"]
            clean = ""
            if erasure:
                mode = erasure["mode"]
                if mode not in ("fast", "vsr", "vsr_fast"):
                    raise ValueError("未知的字幕擦除方式。")
                dimensions, rect = erase_geometry(ffmpeg, video, erasure["region"])
                progress("正在擦除原字幕并合成视频…")
                if mode == "fast":
                    clean = erase_filter(dimensions, rect) + ","
            command.extend([
                "-filter_complex", f"[0:v]{clean}{scale}ass=subtitles.ass[v];{audio_filter}", "-map", "[v]", "-map", "[a]",
                *codec,
                "-movflags", "+faststart", str(partial_output),
            ])
            def render_progress(value):
                report_percent(0.35 + value * 0.65)

            if erasure and mode != "fast":
                from vsr_repair import repair
                repair(ffmpeg, ["-i", str(video), "-map", "0:v:0"], partial_output,
                       dimensions, rect, video_duration, render_progress, cancelled or (lambda: False),
                       speed_first=mode == "vsr_fast", render_command=command, render_dir=temp)
            else:
                run_with_progress(command, video_duration, render_progress, cwd=temp, cancelled=cancelled)
        os.replace(partial_output, output)
    except Exception:
        partial_output.unlink(missing_ok=True)
        raise
    report_percent(1.0)
    progress("完成")
    return output


if __name__ == "__main__":
    from desktop_app import main
    main()
