"""Offline reference-conditioned Chinese/English speech using ZipVoice."""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import threading
import urllib.request
import uuid
import wave

PACKAGE = "sherpa-onnx-zipvoice-distill-int8-zh-en-emilia"
RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
ASSETS = (
    ("tts-models/" + PACKAGE + ".tar.bz2", "77219c8b40f4ee8d73a7f902305ff6c1128ef9b54461c41b4ca6ed890b6c2803"),
    ("vocoder-models/vocos_24khz.onnx", "bcb3b970e384161c4d634f0bb9e999ff1c471b34c9bc0b1049a5014065ed3cc0"),
)
FILES = {"tokens.txt", "lexicon.txt", "encoder.int8.onnx", "decoder.int8.onnx"}
_install_lock = threading.Lock()
_inference_lock = threading.Lock()
_engine = None
_engine_dir = None


def user_root():
    return Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "ShengHua"


def model_dir():
    return user_root() / "models" / "zipvoice-distill-int8-v1"


def installed():
    root = model_dir()
    return (root / ".complete").is_file() and all((root / name).is_file() for name in FILES | {"vocos_24khz.onnx", "espeak-ng-data/phontab"})


def install(progress, sources=None, cancelled=None):
    def check():
        if cancelled and cancelled():
            from app import RenderCancelled
            raise RenderCancelled("已取消模型准备。")
    check()
    with _install_lock:
        if installed():
            return
        dest = model_dir()
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            stage = Path(temp)
            ready = stage / "ready"
            ready.mkdir()
            for remote, digest in ASSETS:
                name = remote.split("/")[-1]
                path = stage / name
                checksum = hashlib.sha256()
                source = ((sources / name).open("rb") if sources else
                          urllib.request.urlopen(RELEASE + remote, timeout=90))
                with source, path.open("wb") as out:
                    count = 0
                    interval = 4 * 1024 * 1024
                    threshold = interval
                    while chunk := source.read(256 * 1024):
                        check()
                        out.write(chunk)
                        checksum.update(chunk)
                        count += len(chunk)
                        if count >= threshold:
                            threshold += interval
                            progress(f"准备 {name}：已读取 {count // 1048576} MB")
                if checksum.hexdigest() != digest:
                    raise ValueError("模型文件校验失败，请重试。")
                if name.endswith(".onnx"):
                    path.replace(ready / name)
                    continue
                progress("正在解压本地克隆模型…")
                with tarfile.open(path, "r|bz2") as archive:
                    for member in archive:
                        check()
                        parts = Path(member.name).parts
                        if (not member.isfile() or len(parts) < 2 or parts[0] != PACKAGE
                                or ".." in parts or parts[1] not in FILES | {"espeak-ng-data"}):
                            continue
                        target = ready.joinpath(*parts[1:])
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with archive.extractfile(member) as src, target.open("wb") as dst:
                            while chunk := src.read(1024*1024):
                                check()
                                dst.write(chunk)
            if not all((ready / name).is_file() for name in FILES | {"vocos_24khz.onnx", "espeak-ng-data/phontab"}):
                raise ValueError("模型包缺少必要文件。")
            (ready / ".complete").touch()
            if not installed():
                if dest.exists():
                    dest.rename(stage / "incomplete")
                try:
                    ready.rename(dest)
                except OSError:
                    if not installed():
                        raise


def profile_dir(voice):
    if not re.fullmatch(r"zv-[0-9a-f]{32}", voice):
        raise ValueError("请选择本机已保存的克隆音色。")
    return user_root() / "clone_profiles" / voice


def voices():
    result = {}
    for path in (user_root() / "clone_profiles").glob("zv-*/profile.json"):
        try:
            info = json.loads(path.read_text(encoding="utf8"))
            if (path.parent / "ref.wav").is_file():
                result[info["name"]] = path.parent.name
        except (OSError, ValueError, KeyError):
            continue
    return result


def reference(path):
    import numpy as np
    with wave.open(str(path)) as stream:
        if stream.getnchannels() != 1 or stream.getsampwidth() != 2:
            raise ValueError("参考录音需要转换为单声道 16 位 PCM。")
        rate = stream.getframerate()
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if not 2 <= len(samples) / rate <= 30.1 or not np.any(abs(samples) > 0.002):
        raise ValueError("请选择 2 至 30 秒、能听清人声的录音，并填写对应原文。")
    return rate, samples


def save_profile(wav, transcript, name):
    reference(wav)
    transcript = transcript.strip()
    if not transcript or len(transcript) > 1000:
        raise ValueError("请输入与参考录音一致的原文（最多 1000 字）。")
    voice = "zv-" + uuid.uuid4().hex
    target = profile_dir(voice)
    target.parent.mkdir(parents=True, exist_ok=True)
    label = (name.strip()[:64] or "本地音色") + " · " + voice[-6:]
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "profile"
        stage.mkdir()
        shutil.copyfile(wav, stage / "ref.wav")
        (stage / "profile.json").write_text(json.dumps({"name":label,"text":transcript}, ensure_ascii=False), encoding="utf8")
        stage.rename(target)
    return voice, label


@lru_cache(maxsize=3)
def _filtered_reference(ref, mtime_ns, size):
    import numpy as np
    # Process at inference time so previously saved voices also benefit.
    import subprocess
    import imageio_ffmpeg
    rate, _ = reference(ref)
    filtered = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(ref),
        "-af", "highpass=f=65,afftdn=nr=8:nf=-48:tn=1", "-f", "f32le", "-"],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    samples = np.frombuffer(filtered.stdout, dtype="<f4").copy()
    if not samples.size or np.max(np.abs(samples)) < .002:
        raise ValueError("参考录音中没有足够清晰的人声，请换一段近距离录音。")
    return rate,samples


def synthesize(text, target, voice):
    import numpy as np
    import sherpa_onnx
    global _engine, _engine_dir
    profile = profile_dir(voice)
    if not (profile / "profile.json").is_file():
        raise ValueError("此音色保存在创建它的电脑上，请重新选择或创建本地音色。")
    if not installed():
        raise ValueError("缺少 ZipVoice 模型，请在「克隆音色」中下载。")
    transcript = json.loads((profile / "profile.json").read_text(encoding="utf8"))["text"]
    ref = profile / "ref.wav"
    stat = ref.stat()
    rate, samples = _filtered_reference(ref,stat.st_mtime_ns,stat.st_size)
    root = model_dir()
    with _inference_lock:
        if _engine is None or _engine_dir != root:
            cfg = sherpa_onnx.OfflineTtsZipvoiceModelConfig(
                tokens=str(root/"tokens.txt"), encoder=str(root/"encoder.int8.onnx"),
                decoder=str(root/"decoder.int8.onnx"), vocoder=str(root/"vocos_24khz.onnx"),
                data_dir=str(root/"espeak-ng-data"), lexicon=str(root/"lexicon.txt"))
            model = sherpa_onnx.OfflineTtsModelConfig(zipvoice=cfg,num_threads=2,provider="cpu")
            _engine = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(model=model))
            _engine_dir = root
        config = sherpa_onnx.GenerationConfig()
        config.reference_audio = samples
        config.reference_sample_rate = rate
        config.reference_text = transcript
        config.num_steps = 8
        audio = _engine.generate(text, config)
    pcm = np.asarray(audio.samples, dtype=np.float32)
    if not pcm.size or not np.isfinite(pcm).all() or not np.any(pcm):
        raise ValueError("本地克隆未生成有效语音，请检查参考录音和原文。")
    pcm = pcm - np.mean(pcm)
    pcm *= min(1., .94 / max(float(np.max(np.abs(pcm))), 1e-8))
    fade = min(len(pcm)//2, round(audio.sample_rate * .008))
    if fade:
        ramp = np.linspace(0, 1, fade, dtype=np.float32)
        pcm[:fade] *= ramp
        pcm[-fade:] *= ramp[::-1]
    with wave.open(str(target),"wb") as stream:
        stream.setparams((1,2,audio.sample_rate,0,"NONE","not compressed"))
        stream.writeframes((np.clip(pcm,-1,1)*32767).astype("<i2").tobytes())
