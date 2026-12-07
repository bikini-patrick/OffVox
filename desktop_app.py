"""WebView2 desktop entry point and the bridge used by the studio page."""
import asyncio
import base64
import json
import math
import os
import re
import subprocess
import shutil
import sqlite3
from contextlib import closing
import tempfile
import threading
import uuid
import urllib.request
from dataclasses import asdict, replace
from pathlib import Path
from urllib.parse import urlsplit

import webview
import local_clone
from caption_pipeline import CaptionControl
import app as core
from media_server import StudioServer

FF = core.imageio_ffmpeg.get_ffmpeg_exe()
VIDEO = ("视频 (*.mp4;*.mov;*.mkv;*.avi;*.webm;*.m4v)",)
AUDIO = ("音频 (*.wav;*.mp3;*.m4a;*.aac;*.flac;*.ogg;*.wma)",)
PROJECT_SAVE = ("画外声项目 (*.offvox.json)",)
PROJECT_OPEN = ("画外声项目 (*.offvox.json;*.shenghua.json)", "JSON 文件 (*.json)")
VOICE = {"云希 · 男声":core.MALE_VOICE, "晓晓 · 女声":core.FEMALE_VOICE,
         "云扬 · 男声":"zh-CN-YunyangNeural", "晓伊 · 女声":"zh-CN-XiaoyiNeural"}


def atomic_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        except Exception:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def cues_from(rows):
    cues = []
    for row in rows:
        cue = core.Cue(float(row["start"]),float(row["end"]),str(row["text"]).strip(),
                       row.get("translation",""),row.get("spoken",""),row.get("role","自然"),
                       row.get("voice",""),row.get("voice_provider",""))
        if not all(map(math.isfinite,(cue.start,cue.end))) or cue.start<0 or cue.end<=cue.start or not cue.text:
            raise ValueError("请检查片段的起止时间和台词。")
        cues.append(cue)
    return cues


from offvox_update import UpdateBridge

class Api(UpdateBridge):
    def __init__(self, server, temp):
        super().__init__()
        self._server, self._temp = server, Path(temp)
        self._media, self._jobs = {}, {}
        self._caption_controls = {}
        self._window = self._directory = None
        self._filename=""
        self._lock = threading.RLock()
        self._microphone = None
        self._mic_lock = threading.Lock()
        self._reading_lock = threading.Lock()
        self._reading_urls = {}
        self._workspace_shown = False
        self._allow_close = False
        self._closing = False
        self._dirty = False
        self._draft = core.tts_cache_root().parent / "自动保存.shenghua.json"
        self._key_db = self._draft.with_name("credentials.sqlite3")
        self._voices = self._draft.with_name("voices.json")
        self._clones = json.loads(self._voices.read_text(encoding="utf8")) if self._voices.exists() else {}

    def minimize_window(self):
        self._window.minimize()

    def toggle_maximize_window(self):
        # Window.maximized is the startup option. Read the current WinForms state.
        if str(self._window.native.WindowState) == "Maximized":
            self._window.restore()
        else:
            self._window.maximize()

    def close_window(self):
        if self._workspace_shown:
            self._window.run_js("window.requestAppExit()")
        else:
            self.force_close_window()

    def _on_window_closing(self):
        if self._allow_close or not self._workspace_shown:
            return True
        # WinForms waits for this callback on its UI thread. Dispatch JS after
        # vetoing the close so WebView2 can process the request.
        threading.Thread(target=self.close_window, daemon=True).start()
        return False

    def force_close_window(self):
        with self._lock:
            if self._allow_close:
                return
            self._allow_close = self._closing = True
            for event in self._jobs.values():
                event.set()
        self._window.destroy()

    def _dialog(self, mode, types=(), multiple=False, name="", directory=None):
        result = self._window.create_file_dialog(mode,allow_multiple=multiple,file_types=types,
                                                  save_filename=name,directory=str(directory if directory is not None else self._directory or ""))
        if not result:
            return []
        return [Path(x) for x in ([result] if isinstance(result,str) else result)]

    def _asset(self,path,kind):
        path=Path(path).resolve()
        if not path.is_file():
            raise ValueError(f"找不到文件：{path.name}")
        extensions={"video":{".mp4",".mov",".mkv",".avi",".webm",".m4v"},"bgm":{".wav",".mp3",".m4a",".aac",".flac",".ogg",".wma"},"sample":{".wav",".mp3",".m4a",".aac",".flac",".ogg",".wma"},"track":{".mp3"}}
        if path.suffix.lower() not in extensions[kind]:
            raise ValueError("不支持的媒体格式："+path.suffix)
        key=uuid.uuid4().hex
        self._media[key]=(path,kind)
        asset = dict(id=key,name=path.name,url=self._server.register(path))
        if kind == "sample":
            asset["duration"] = core.media_duration(FF, path)
            from array import array
            raw = subprocess.check_output([FF, "-v", "error", "-i", str(path), "-t", "30",
                                           "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                                          creationflags=core.NO_CONSOLE)
            samples = array("h", raw)
            step = max(1, (len(samples)+47)//48)
            asset["peaks"] = [max(abs(x) for x in samples[i:i+step])/32768
                              for i in range(0, len(samples), step)]
        return asset

    def _path(self,key,kind):
        item=self._media.get(key)
        if not item or item[1]!=kind:
            raise ValueError("请重新选择素材。")
        return item[0]

    def _video(self,path):
        asset=self._asset(path,"video")
        asset.update(duration=core.media_duration(FF,path),hasAudio=core.media_has_audio(FF,path))
        poster=self._target(".jpg")
        probe=subprocess.run([FF,"-hide_banner","-ss","0","-i",str(path),"-frames:v","1","-vf","scale=192:-2","-y",str(poster)],capture_output=True,text=True,encoding="utf8",errors="replace",creationflags=core.NO_CONSOLE)
        line=next((line for line in probe.stderr.splitlines() if "Video:" in line),"")
        dims=re.search(r"\b(\d{2,5})x(\d{2,5})\b",line)
        fps=re.search(r"([\d.]+) fps",line)
        asset["details"]=("×".join(dims.groups()) if dims else "")+(" · "+fps[1]+"fps" if fps else "")
        if poster.is_file():
            asset["poster"]=self._server.register(poster)
        return asset

    def _event(self,event):
        if not self._closing:
            self._window.evaluate_js("window.studioEvent("+json.dumps(event,ensure_ascii=True,allow_nan=False)+")")

    def _job(self,kind,token,fn):
        cancel=threading.Event()
        with self._lock:
            if self._closing:
                return None
            self._jobs[token]=cancel
            if kind=="captions":
                self._caption_controls[token]=CaptionControl(cancel)
        def notify(status,**data):
            self._event(dict(job=token,kind=kind,status=status,**data))
        def progress(message="",percent=None):
            if cancel.is_set():
                raise core.RenderCancelled("任务已取消")
            notify("progress",message=message,percent=percent)
        def worker():
            try:
                with tempfile.TemporaryDirectory(dir=self._temp) as work:
                    result=fn(Path(work),progress,cancel)
                if cancel.is_set():
                    raise core.RenderCancelled("任务已取消")
                notify("done",result=result)
            except core.RenderCancelled:
                notify("cancelled",message="已取消")
            except Exception as exc:
                notify("error",message=str(exc))
            finally:
                with self._lock:
                    self._jobs.pop(token,None)
                    self._caption_controls.pop(token,None)
        threading.Thread(target=worker,daemon=True).start()
        return token

    def set_dirty(self,dirty):
        self._dirty=bool(dirty)

    def cancel_job(self,token):
        with self._lock:
            if token in self._jobs:
                self._jobs[token].set()

    def pause_captions(self,token,paused):
        with self._lock:
            control = self._caption_controls.get(token)
            if not control:
                return False
            if paused:
                control.paused.set()
            else:
                control.paused.clear()
            return True

    def bootstrap(self):
        saved = []
        preferences = {}
        selected = None
        theme = None
        if self._key_db.exists():
            with closing(sqlite3.connect(self._key_db)) as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "appearance" in tables:
                    row = db.execute("SELECT mode FROM appearance WHERE id=1").fetchone()
                    theme = row[0] if row else None
                if "credentials" in tables:
                    saved = [row[0] for row in db.execute("SELECT provider FROM credentials")]
                if "vision_preferences" in tables:
                    for provider, model, base_url in db.execute(
                        "SELECT provider, model, base_url FROM vision_preferences ORDER BY rowid DESC"
                    ):
                        if provider in core.AI_PROVIDER_DEFAULTS:
                            preferences[provider] = {"model": model, "base_url": base_url}
        configured = [p for p in core.AI_PROVIDER_DEFAULTS if p in saved]
        configured.extend(p for p, d in core.AI_PROVIDER_DEFAULTS.items()
                          if p not in configured and d["env"] and os.getenv(d["env"]))
        for provider in preferences:
            if provider in configured or not core.AI_PROVIDER_DEFAULTS[provider]["env"]:
                selected = provider
                break
        selected = selected or next(iter(configured), next(iter(preferences), "本地离线"))
        return dict(theme=theme, envVision=[p for p,d in core.AI_PROVIDER_DEFAULTS.items() if d["env"] and os.getenv(d["env"])], savedKeys=saved, selectedVision=selected, visionPreferences=preferences, vision=core.AI_PROVIDER_DEFAULTS,edgeTts=core.TTS_PROVIDER_EDGE,tts=list(core.TTS_PROVIDER_DEFAULTS),
                    voices={core.TTS_PROVIDER_EDGE:VOICE,core.TTS_PROVIDER_QWEN:{
                        **core.QWEN_TTS_VOICES,**{info["name"]:k for k,info in self._clones.items()}},
                        core.TTS_PROVIDER_OPENAI:core.OPENAI_TTS_VOICES,core.TTS_PROVIDER_CLONE:local_clone.voices(),core.TTS_PROVIDER_LOCAL:{"中文旁白 · 中英双语":"melo-zh-en"}},
                    localTts=core.TTS_PROVIDER_LOCAL,cloneTts=core.TTS_PROVIDER_CLONE,cloudCloneTts=core.TTS_PROVIDER_QWEN,cloneInstalled=local_clone.installed(),draft=self._draft.exists())

    def save_vision_preference(self, provider, model, base_url):
        if provider not in core.AI_PROVIDER_DEFAULTS:
            raise ValueError("未知的推理服务")
        with self._lock, closing(sqlite3.connect(self._key_db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS vision_preferences("
                       "provider TEXT UNIQUE, model TEXT NOT NULL, base_url TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO vision_preferences VALUES (?, ?, ?)",
                       (provider, model.strip(), base_url.strip()))

    def save_theme(self, mode):
        if mode not in ("dark", "light", "auto"):
            raise ValueError("未知主题")
        with self._lock, closing(sqlite3.connect(self._key_db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS appearance(id INTEGER PRIMARY KEY, mode TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO appearance VALUES (1, ?)", (mode,))

    def show_workspace(self):
        self._workspace_shown = True
        self._window.show()

    def set_key(self,provider,value):
        if provider not in {*core.AI_PROVIDER_DEFAULTS, core.TTS_PROVIDER_QWEN, core.TTS_PROVIDER_OPENAI}:
            raise ValueError("未知的密钥服务")
        value = value.strip()
        protected = self._protect_key(value.encode("utf8")) if value else None
        with self._lock, closing(sqlite3.connect(self._key_db)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS credentials(provider TEXT PRIMARY KEY, secret BLOB NOT NULL)")
            if protected is None:
                db.execute("DELETE FROM credentials WHERE provider = ?", (provider,))
            else:
                db.execute("INSERT OR REPLACE INTO credentials VALUES (?, ?)", (provider, protected))

    @staticmethod
    def _protect_key(data, decrypt=False):
        import clr
        clr.AddReference("System.Security")
        from System import Array, Byte
        from System.Security.Cryptography import ProtectedData, DataProtectionScope
        operation = ProtectedData.Unprotect if decrypt else ProtectedData.Protect
        return bytes(operation(Array[Byte](data), None, DataProtectionScope.CurrentUser))

    def _key(self,provider,defaults):
        alternate={core.TTS_PROVIDER_QWEN:"Qwen API",core.TTS_PROVIDER_OPENAI:"OpenAI API"}.get(provider)
        if self._key_db.exists():
            with self._lock, closing(sqlite3.connect(self._key_db)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='credentials'").fetchone():
                    return os.getenv(defaults["env"], "")
                for name in (provider, alternate):
                    row = db.execute("SELECT secret FROM credentials WHERE provider = ?", (name,)).fetchone()
                    if row:
                        return self._protect_key(row[0], decrypt=True).decode("utf8")
        return os.getenv(defaults["env"],"")

    def _vision(self,s):
        p=s["provider"]
        d=core.AI_PROVIDER_DEFAULTS[p]
        return core.AIProviderConfig(p,self._key(p,d) or ("local" if p=="本地视觉模型" else ""),
                                     s.get("base_url") or d["base_url"],s.get("model") or d["model"])

    def chat(self, ai, history, question, script=""):
        cfg = self._vision(ai)
        if not cfg.enabled:
            raise ValueError("请先在「AI 引擎」选择大模型服务并填写模型名称。")
        question = question.strip()
        if not question or len(question) > 4000:
            raise ValueError("每条消息请输入 1 至 4000 个字符。")
        messages = [{"role": "system", "content": "你是画外声的配音助手。用用户的语言回答，可以协助改写旁白、解释操作、调整语气。用户附带的字幕是参考素材。只根据提供的信息回答，不声称看过视频或已经修改项目。如果给出可以直接替换字幕的成稿，每条候选单独占一行，以「字幕正文：」开头，随后只写最终台词，不加外层引号、编号或 Markdown。说明和版本标题另起一行。普通问答不要使用这个前缀。"}]
        for turn in history[-12:]:
            if turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str):
                messages.append({"role": turn["role"], "content": turn["content"][:4000]})
        if script:
            question = "当前脚本摘录：\n" + script[:6000] + "\n\n用户提问：\n" + question
        messages.append({"role": "user", "content": question})
        try:
            return core.api_chat_completion(cfg, messages)
        except RuntimeError as error:
            detail = str(error)
            if cfg.api_key and len(cfg.api_key) > 5:
                detail = detail.replace(cfg.api_key, "••••")
            raise ValueError(detail) from None

    def prepare_chat_voice(self):
        import offline_voice
        offline_voice.prepare()

    def read_chat_reply(self, text):
        import offline_voice
        text = text.strip()
        if not text or len(text) > 4000:
            raise ValueError("朗读支持 1 至 4000 个字符。")
        with self._reading_lock:
            if text not in self._reading_urls:
                target = self._target(".wav")
                offline_voice.synthesize(text, target)
                self._reading_urls[text] = self._server.register(target)
            return self._reading_urls[text]

    def _providers(self,s):
        provider = s.get("provider") or core.TTS_PROVIDER_EDGE
        if provider == core.TTS_PROVIDER_AUTO:  # Older project files
            provider = core.TTS_PROVIDER_EDGE
        defaults = core.TTS_PROVIDER_DEFAULTS[provider]
        voice = s.get("voice") or ""
        if provider == core.TTS_PROVIDER_CLONE:
            if not local_clone.profile_dir(voice).is_dir():
                raise ValueError("请先创建或选择本机已有的克隆音色。")
        elif provider == core.TTS_PROVIDER_LOCAL:
            voice = "melo-zh-en"
        elif provider == core.TTS_PROVIDER_EDGE:
            voice = voice or core.MALE_VOICE
        else:
            clone = self._clones.get(voice, {}) if provider == core.TTS_PROVIDER_QWEN else {}
            return [core.TTSProviderConfig(provider, voice, self._key(provider, defaults),
                                           clone.get("base", defaults["base_url"]),
                                           clone.get("model", defaults["model"]))]
        return [core.TTSProviderConfig(provider, voice, model=defaults["model"])]

    def _spoken_cues(self, rows, studio):
        cues = cues_from(rows)
        entries = studio.get("pronunciations", {})
        if entries:
            words = sorted((word for word in entries if word and entries[word]), key=len, reverse=True)
            if words:
                pattern = re.compile("|".join(map(re.escape, words)))
                cues = [c if c.spoken else replace(c, spoken=pattern.sub(lambda m: entries[m.group()], c.text)) for c in cues]
        return cues

    def cue_plan(self, data):
        configs = self._providers(data["tts"])
        tts = data["tts"]
        return [core.cue_is_cached(c, configs, tts["rate"], tts["volume"], tts["pitch"])
                for c in self._spoken_cues(data["rows"], data["studio"])]

    def import_videos(self,token):
        files=self._dialog(webview.FileDialog.OPEN,VIDEO,True)
        return self._job("import",token,lambda *_:[self._video(p) for p in files]) if files else None

    def choose_audio(self,kind):
        if kind not in ("bgm","sample"):
            raise ValueError("不支持的音频类型")
        paths=self._dialog(webview.FileDialog.OPEN,AUDIO)
        return self._asset(paths[0],kind) if paths else None

    def microphone_devices(self):
        import sounddevice as sd
        host = sd.query_hostapis(sd.default.hostapi)
        return [{"id": i, "name": sd.query_devices(i)["name"]} for i in host["devices"]
                if sd.query_devices(i)["max_input_channels"] > 0]

    def start_microphone(self, device=None):
        import sounddevice as sd
        with self._mic_lock:
            if self._microphone is not None:
                raise ValueError("已有录音正在进行。")
            stream = None
            try:
                info = sd.query_devices(device, "input")
                rate = int(info["default_samplerate"])
                audio = bytearray()
                limit = rate * 30 * 2
                def capture(data, frames, timestamp, status):
                    audio.extend(bytes(data)[:limit-len(audio)])
                    if len(audio) >= limit:
                        raise sd.CallbackStop
                stream = sd.RawInputStream(device=device, samplerate=rate, channels=1,
                                           dtype="int16", callback=capture)
                stream.start()
                self._microphone = (stream, audio, rate)
                return info["name"]
            except Exception as exc:
                if stream is not None:
                    stream.close()
                raise ValueError("无法打开麦克风。请检查所选输入设备，以及 Windows 隐私设置中的桌面应用麦克风权限。") from exc

    def microphone_level(self):
        from array import array
        with self._mic_lock:
            if not self._microphone:
                return 0
            block = self._microphone[1][-4096:]
        return min(1, max((abs(n) for n in array("h", block)), default=0)/32768)

    def sample_preview(self, sample_id):
        path = self._path(sample_id, "sample")
        wav = self._target(".wav")
        core.run([FF, "-y", "-i", str(path), "-t", "30", "-vn", "-ar", "24000", "-ac", "1", str(wav)])
        return self._server.register(wav)

    def finish_microphone(self, discard=False):
        import wave
        from array import array
        with self._mic_lock:
            session = self._microphone
            if session is None:
                return None
            stream, audio, rate = session
            try:
                stream.abort()
            finally:
                try:
                    stream.close()
                finally:
                    self._microphone = None
        if discard:
            return None
        duration = len(audio) / (rate * 2)
        if duration < 2:
            raise ValueError("录音不足 2 秒，请重新录制并说出参考原文。")
        if max((abs(v) for v in array("h", audio)), default=0) < 12:
            raise ValueError("未检测到有效声音，请确认麦克风已解除静音，或切换输入设备。")
        wav = self._target(".wav")
        with wave.open(str(wav), "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            out.writeframes(audio)
        asset = self._asset(wav, "sample")
        asset["name"] = f"麦克风录音 · {duration:.1f} 秒"
        return asset

    def choose_directory(self):
        paths=self._dialog(webview.FileDialog.FOLDER)
        if paths:
            self._directory=paths[0]
            return str(self._directory)
        return ""

    def subtitles(self,mode,rows=None):
        if mode=="import":
            paths=self._dialog(webview.FileDialog.OPEN,("字幕 (*.srt;*.ass)",))
            if not paths:
                return None
            with tempfile.TemporaryDirectory(dir=self._temp) as folder:
                source=paths[0]
                if source.suffix.lower()==".ass":
                    target=Path(folder)/"converted.srt"
                    core.run([FF,"-i",str(source),str(target)])
                    source=target
                return [asdict(c) for c in core.parse_srt(source)]
        paths=self._dialog(webview.FileDialog.SAVE,("字幕 (*.srt)",),name="offvox_subtitles.srt")
        if paths:
            core.write_srt(cues_from(rows),paths[0])
            return str(paths[0])

    def save_project(self,data,draft=False):
        entries={str(self._path(i,"video")):rows for i,rows in data["media"].items()}
        video=str(self._path(data["active"],"video")) if data.get("active") else ""
        bgm=str(self._path(data["bgm"],"bgm")) if data.get("bgm") else ""
        out=dict(schema_version=core.PROJECT_SCHEMA_VERSION,video=video,media=entries,cues=entries.get(video,[]),
                 background_music=bgm,output_directory=data.get("output_directory",str(self._directory or "")),output_filename=self._filename,
                 **{k:data[k] for k in ("tts","ai","audio","subtitles","studio")})
        out["media_erasure"]={str(self._path(i,"video")):setting for i,setting in data.get("eraseByMedia",{}).items() if i in data["media"]}
        out["media_music"]={str(self._path(i,"video")):{"path":str(self._path(m["bgm"],"bgm")),"separated":bool(m.get("separated"))} for i,m in data.get("musicByMedia",{}).items() if m.get("bgm")}
        out["ai"]={k:out["ai"].get(k,"") for k in ("provider","model","base_url")}
        out["tts"]={k:v for k,v in out["tts"].items() if k in ("provider","voice","rate","volume","pitch")}
        target=self._draft if draft else next(iter(self._dialog(webview.FileDialog.SAVE,PROJECT_SAVE,name="画外声.offvox.json")),None)
        if target:
            if not draft and not target.name.lower().endswith(".offvox.json"):
                stem = target.name
                for suffix in (".shenghua.json", ".json", ".offvox"):
                    if stem.lower().endswith(suffix):
                        stem = stem[:-len(suffix)]
                        break
                target = target.with_name(stem + ".offvox.json")
                if target.exists() and not self._window.create_confirmation_dialog("覆盖项目", f"是否替换 {target.name}？"):
                    return None
            with self._lock:
                atomic_json(target,out)
            return target.name

    def open_project(self,token,draft=False):
        path=self._draft if draft else next(iter(self._dialog(webview.FileDialog.OPEN,PROJECT_OPEN)),None)
        if not path:
            return None
        def load(*_):
            doc=json.loads(path.read_text(encoding="utf-8-sig"))
            if int(doc.get("schema_version",1))>core.PROJECT_SCHEMA_VERSION:
                raise ValueError("项目版本较新，请升级客户端。")
            entries=dict(doc.get("media",{}))
            if doc.get("video"):
                entries[doc["video"]]=doc.get("cues",[])
            media=[]
            for name,rows in entries.items():
                asset=self._video(Path(name))
                asset.update(cues=rows or [],active=name==doc.get("video"), erasure=doc.get("media_erasure",{}).get(name))
                music=doc.get("media_music",{}).get(name,{})
                if music.get("path"):
                    asset.update(bgm=self._asset(music["path"],"bgm"),separated=music.get("separated",False))
                media.append(asset)
            bgm=self._asset(doc["background_music"],"bgm") if doc.get("background_music") else None
            self._filename=Path(str(doc.get("output_filename",""))).name
            self._directory=Path(doc["output_directory"]) if doc.get("output_directory") else None
            return dict(project=doc,media=media,bgm=bgm,name=path.name)
        return self._job("open",token,load)

    def _target(self,suffix):
        return self._temp/(uuid.uuid4().hex+suffix)

    def novel_text(self):
        paths = self._dialog(webview.FileDialog.OPEN, ("小说文本 (*.txt)",))
        if not paths:
            return None
        path = paths[0]
        if path.suffix.lower() != ".txt" or path.stat().st_size > 12*1024*1024:
            raise ValueError("请选择不超过 12 MB 的 TXT 文件。")
        raw = path.read_bytes()
        for encoding in ("utf-8-sig","gb18030") if not raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-16",):
            try:
                return dict(name=path.stem, text=raw.decode(encoding))
            except UnicodeError:
                continue
        raise ValueError("无法识别文本编码，请另存为 UTF-8。")

    def novel_audio(self, token, text, tts, preview):
        text = text.strip()
        if not text:
            raise ValueError("请导入或粘贴小说正文。")
        target = self._target(".mp3") if preview else None
        if not preview:
            paths = self._dialog(webview.FileDialog.SAVE, ("MP3 音频 (*.mp3)",), name="小说配音.mp3")
            if not paths:
                return None
            target = paths[0]
            if target.suffix.lower() != ".mp3":
                target = Path(str(target)+".mp3")
            if target.exists() and not self._window.create_confirmation_dialog("覆盖音频",f"是否替换 {target.name}？"):
                return None

        def work(folder,progress,cancel):
            chunks = []
            for line in text.splitlines():
                line = line.strip()
                while line:
                    cut = len(line)
                    if cut > 160:
                        cut = max((line.rfind(c,0,160)+1 for c in "。！？；，.!? "), default=0) or 160
                    chunks.append(line[:cut])
                    line = line[cut:].strip()
                    if preview:
                        break
                if preview and chunks:
                    break
            if not chunks:
                raise ValueError("没有可朗读的正文。")
            if preview:
                chunks = ["\n".join(text.splitlines())[:120]]
            providers = self._providers(tts)
            manifest = folder/"parts.txt"
            with manifest.open("w",encoding="ascii") as listing:
                for i,part in enumerate(chunks):
                    progress(f"合成第 {i+1}/{len(chunks)} 段",95*i/len(chunks))
                    paths = asyncio.run(core.synthesize_cues([core.Cue(0,60,part)],tts["voice"],folder,FF,
                        allow_overflow=True,providers=providers,cancelled=cancel.is_set,
                        **{k:tts[k] for k in ("rate","volume","pitch")}))
                    core.run([FF,"-v","error","-y","-i",str(paths[0]),"-ar","24000","-ac","1",
                              "-af","apad=pad_dur=0.24",str(folder/f"{i}.wav")])
                    listing.write(f"file '{i}.wav'\n")
            progress("正在保存音频",97)
            tmp=target.with_name(uuid.uuid4().hex+".mp3")
            try:
                core.run([FF,"-v","error","-f","concat","-i",str(manifest),"-b:a","96k",str(tmp)])
                progress("合成完成",100)
                os.replace(tmp,target)
            finally:
                tmp.unlink(missing_ok=True)
            return self._server.register(target) if preview else str(target)
        return self._job("novel",token,work)

    def task(self,kind,token,data):
        def work(folder,progress,cancel):
            video=self._path(data["mediaId"],"video") if data.get("mediaId") else None
            rows=data.get("rows",[])
            cues=self._spoken_cues(rows,data.get("studio",{}))
            if kind=="music_proxy":
                wav=self._target(".wav")
                core.run([FF,"-i",str(self._path(data["bgm"],"bgm")),"-vn","-ac","2","-ar","48000",str(wav)])
                return self._server.register(wav)
            if kind=="proxy":
                path=self._target(".mp4")
                core.run_with_progress([FF,"-y","-i",str(video),"-map","0:v:0","-map","0:a:0?","-vf","scale=trunc(iw/2)*2:trunc(ih/2)*2","-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p","-c:a","aac","-movflags","+faststart",str(path)],core.media_duration(FF,video),lambda v:progress("转换预览格式",v*100),cancelled=cancel.is_set)
                return self._server.register(path)
            if kind=="voices":
                return {core.voice_display_name(v):v["ShortName"] for v in asyncio.run(core.edge_tts.list_voices()) if v["Locale"].startswith("zh")}
            if kind in ("test","captions","translate","polish"):
                cfg=self._vision(data["ai"])
                if kind=="test":
                    return core.test_vision_connection(cfg)
                if kind=="captions":
                    cues = core.generate_visual_caption_cues(
                        video, cfg, progress, rate=data.get("tts",{}).get("rate","+0%"),
                        report=progress, control=self._caption_controls[token], preferences=data.get("narration"))
                    rate = data.get("tts", {}).get("rate", "+0%")
                    rows_out = []
                    for cue in cues:
                        row = dict(asdict(cue), autoEnd=cue.end)
                        limit = core.caption_limits([cue.start, cue.end], rate)[0]
                        if len(cue.text) > limit:
                            row["reviewLimit"] = limit
                        rows_out.append(row)
                    warnings = self._caption_controls[token].warnings
                    if warnings and rows_out:
                        rows_out[0]["captionWarning"]="；".join(sorted(warnings))
                    return rows_out
                result=[]
                for start in range(0,len(rows),24):
                    progress("正在处理脚本",100*start/len(rows))
                    batch=rows[start:start+24]
                    instruction="逐句翻译为英语" if kind=="translate" else "根据每段时长润色中文旁白，简洁、自然并保持原意"
                    response=core.api_chat_completion(cfg,[{"role":"system","content":instruction+"。返回 JSON 对象，items 为按原顺序排列的字符串数组。"},{"role":"user","content":json.dumps([{"text":c["text"],"seconds":c["end"]-c["start"]} for c in batch],ensure_ascii=False)}],json_output=True)
                    items=core._parse_json_object(response)["items"]
                    if not isinstance(items,list) or len(items)!=len(batch) or not all(isinstance(x,str) and x.strip() for x in items):
                        raise ValueError("模型返回的句数或内容无效。")
                    for row,line in zip(batch,items):
                        result.append(dict(row,translation=line) if kind=="translate" else dict(row,text=line,spoken="",translation=""))
                return result
            if kind in ("erase_preview", "erase_video"):
                preview = kind == "erase_preview"
                if preview:
                    target = self._target(".mp4")
                else:
                    chosen = self._dialog(webview.FileDialog.SAVE, ("MP4 视频 (*.mp4)",),
                                          name=video.stem+"_已擦除画面字幕.mp4")
                    if not chosen:
                        raise core.RenderCancelled()
                    target = chosen[0]
                    if target.suffix.lower() != ".mp4":
                        raise ValueError("请选择 .mp4 格式的输出文件。")
                    if any(target.resolve() == path.resolve() for path, _ in self._media.values()):
                        raise ValueError("请另存为新文件，避免覆盖项目中的素材。")
                with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".mp4", delete=False) as out:
                    partial = Path(out.name)
                try:
                    core.erase_picture_subtitles(FF, video, partial, data["region"],
                        float(data["start"]) if preview else None,
                        lambda v: progress("VSR AI 修复中" if data.get("mode") in ("vsr", "vsr_fast") else "正在擦除选区", v * 100),
                        cancel.is_set, mode=data.get("mode", "fast"))
                    if cancel.is_set():
                        raise core.RenderCancelled()
                    os.replace(partial, target)
                finally:
                    partial.unlink(missing_ok=True)
                return self._server.register(target) if preview else self._video(target)
            if kind=="strip":
                path=next(iter(self._dialog(webview.FileDialog.SAVE,VIDEO,name=video.stem+"_无内封字幕"+video.suffix)),None)
                if not path or path.resolve()==video.resolve():
                    raise ValueError("请选择新的输出文件。")
                core.strip_subtitle_streams(FF,video,path)
                return self._video(path)
            if kind=="separate":
                if not core.media_has_audio(FF,video):
                    raise ValueError("原视频无音轨，无需分离。")
                wav=folder/"source.wav"
                core.run([FF,"-i",str(video),"-vn","-ac","2","-ar","44100",str(wav)])
                from source_separation import extract_accompaniment
                accompaniment = folder / "accompaniment.wav"
                extract_accompaniment(wav, accompaniment, progress)
                target=next(iter(self._dialog(webview.FileDialog.SAVE,("音频 (*.wav)",),name=video.stem+"_伴奏.wav")),None)
                if not target:
                    raise core.RenderCancelled()
                if target.resolve() == video.resolve():
                    raise ValueError("请选择与原视频不同的输出文件。")
                shutil.copyfile(accompaniment,target)
                return self._asset(target,"bgm")
            if kind=="clone":
                if data.get("mode")=="local":
                    text=data.get("transcript","").strip()
                    if not text:
                        raise ValueError("请输入录音原文。")
                    wav=folder/"reference.wav"
                    core.run([FF,"-y","-i",str(self._path(data["sampleId"],"sample")),"-t","31","-ac","1","-ar","24000","-c:a","pcm_s16le",str(wav)])
                    local_clone.reference(wav)
                    local_clone.install(progress)
                    voice,label=local_clone.save_profile(wav,text,data["name"])
                    return dict(voice=voice,name=label,provider=core.TTS_PROVIDER_CLONE)
                if data.get("mode")!="cloud":
                    raise ValueError("请选择克隆方式。")
                return self._clone(data,folder)
            tts=data["tts"]
            auto_ends=[float(r["autoEnd"]) if isinstance(r.get("autoEnd"),(float,int)) else None for r in rows]
            configs=self._providers(tts) if kind!="export" or (cues and data["audio"]["generate_voiceover"]) else []
            args=dict(rate=tts["rate"],volume=tts["volume"],pitch=tts["pitch"])
            if kind in ("preview","retake","track"):
                if not cues:
                    raise ValueError("请先添加脚本。")
                timing=dict(duration=core.media_duration(FF,video),ends=auto_ends) if kind=="track" else None
                paths=asyncio.run(core.synthesize_cues(cues,tts["voice"],folder,FF,allow_overflow=kind=="preview" or data["studio"]["natural"],providers=configs,progress=progress,cancelled=cancel.is_set,force=kind=="retake",timing=timing,**args))
                target=self._target(".mp3")
                if kind in ("preview","retake"):
                    shutil.copyfile(paths[0],target)
                else:
                    core.build_tts_audio(FF,timing["duration"],cues,paths,target,sequentialize=data["studio"]["natural"])
                asset=self._asset(target,"track")
                if kind=="track":
                    asset.update(adjusted=timing.get("adjusted",[]),fast=timing.get("fast",[]))
                    import array,subprocess
                    audio=subprocess.check_output([FF,"-v","error","-i",str(target),"-ac","1","-ar","200","-f","s16le","-"],creationflags=core.NO_CONSOLE)
                    samples=array.array("h",audio)
                    step=max(1,len(samples)//400)
                    asset["peaks"]=[max(map(abs,samples[i:i+step]))/32768 for i in range(0,len(samples),step)]
                return asset
            if kind=="export":
                target=data["_output"]
                options=data["studio"]
                audio,styles=data["audio"],data["subtitles"]
                notes=[core.Cue(c.start,c.end,r["note"]) for c,r in zip(cues,rows) if r.get("note")]
                return str(core.render(video,cues,notes,target,progress,auto_ends=auto_ends,erasure=data.get("erasure"),subtitle_size=styles["size"],annotation_size=styles["annotation_size"],subtitle_position=tuple(styles.get("position",[.5,.92])),burn_subtitles=styles["burn"],mute_original_audio=audio["mute_original"],separated_music=bool(data.get("separated") and data.get("bgm")),background_music=self._path(data["bgm"],"bgm") if data.get("bgm") else None,background_volume=audio["background_volume"],progress_percent=lambda v:progress("",v*100),voice_id=tts["voice"],tts_rate=args["rate"],tts_volume=args["volume"],tts_pitch=args["pitch"],tts_providers=configs,generate_voiceover=audio["generate_voiceover"],cancelled=cancel.is_set,resolution=options["resolution"],natural=options["natural"],duck=options["duck"],backdrop=options["backdrop"]))
            raise ValueError("未知任务")
        if kind=="export":
            ext=".mov" if data["studio"]["container"]=="MOV" else ".mp4"
            video=self._path(data["mediaId"],"video")
            target=next(iter(self._dialog(webview.FileDialog.SAVE,(f"视频 (*{ext})",),directory=data.get("output_directory") or video.parent,name=Path(self._filename or (video.stem+"_配音")).with_suffix(ext).name)),None)
            if not target:
                return None
            if target.suffix.lower()!=ext:
                final=target.with_suffix(ext)
                if final.exists() and not self._window.create_confirmation_dialog("覆盖视频",f"是否替换 {final}？"):
                    return None
                target=final
            if any(target.resolve()==p.resolve() for p,_ in self._media.values()):
                raise ValueError("请选择与素材不同的输出文件。")
            data["_output"]=target
            self._directory=target.parent
            self._filename=target.name
        return self._job(kind,token,work)

    def _clone(self,data,folder):
        provider=core.TTS_PROVIDER_QWEN
        key=self._key(provider,core.TTS_PROVIDER_DEFAULTS[provider])
        if not key:
            raise ValueError("请配置阿里云 API Key。")
        origin=urlsplit(os.getenv("DASHSCOPE_BASE_URL") or (data["ai"]["base_url"] if data["ai"]["provider"]=="Qwen API" else "") or core.TTS_PROVIDER_DEFAULTS[provider]["base_url"])
        if origin.scheme!="https" or not (origin.hostname or "").endswith((".aliyuncs.com",".aliyun.com")):
            raise ValueError("请使用阿里云工作空间地址。")
        wav=folder/"reference.wav"
        core.run([FF,"-i",str(self._path(data["sampleId"],"sample")),"-t","30","-ac","1","-ar","24000",str(wav)])
        base="https://"+origin.netloc
        model="qwen-audio-3.1-tts-plus"
        payload={"model":"voice-enrollment","input":{"action":"create_voice","target_model":model,"prefix":"shenghua","audio":"data:audio/wav;base64,"+base64.b64encode(wav.read_bytes()).decode()}}
        req=urllib.request.Request(base+"/api/v1/services/audio/tts/customization",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+key})
        with urllib.request.urlopen(req,timeout=120) as res:
            voice=json.load(res)["output"]["voice_id"]
        with self._lock:
            self._clones[voice]={"name":data["name"].strip()+" · "+voice[-6:],"model":model,"base":base}
            atomic_json(self._voices,self._clones)
        return dict(voice=voice,name=self._clones[voice]["name"],provider=core.TTS_PROVIDER_QWEN)


def main():
    with tempfile.TemporaryDirectory(prefix="shenghua-web-",ignore_cleanup_errors=True) as folder:
        import zipfile, sys
        root=core.resource_path(".")
        if getattr(sys,"frozen",False):
            root=Path(folder)/"ui"
            with zipfile.ZipFile(core.resource_path("ui.dat")) as ui:
                ui.extractall(root)
        server=StudioServer(root)
        api=Api(server,folder)
        win=webview.create_window("画外声 · AI 视频配音工作台",server.base+"index.html",js_api=api,confirm_close=False,hidden=True,frameless=True,easy_drag=False,width=1480,height=900,min_size=(1080,680),background_color="#09090b")
        api._window=win
        win.events.closing += api._on_window_closing
        def sync_window_button():
            maximized = str(win.native.WindowState) == "Maximized"
            win.evaluate_js("window.setMaximizeButton?.(" + json.dumps(maximized) + ")")
        win.events.maximized += sync_window_button
        win.events.restored += sync_window_button
        def enable_drop():
            from webview.dom import DOMEventHandler
            zone=win.dom.get_element("#dropZone")
            def dropped(event):
                paths=[Path(f["pywebviewFullPath"]) for f in event["dataTransfer"]["files"] if f.get("pywebviewFullPath")]
                paths=[p for p in paths if p.suffix.lower() in {".mp4",".mkv",".mov",".avi",".m4v",".webm"}]
                if paths:
                    api._job("drop",uuid.uuid4().hex,lambda *_:[api._video(p) for p in paths])
            zone.on("dragover",DOMEventHandler(lambda _:None,prevent_default=True))
            zone.on("drop",DOMEventHandler(dropped,prevent_default=True,stop_propagation=True))
            sample_zone = win.dom.get_element("#cloneDrop")
            def dropped_sample(event):
                files = event.get("dataTransfer", {}).get("files", [])
                paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
                if len(paths) != 1:
                    api._event(dict(kind="sampleDrop",status="error",message="请每次拖入一个参考音频文件。"))
                    return
                try:
                    asset = api._asset(paths[0], "sample")
                    api._event(dict(kind="sampleDrop",status="done",result=asset))
                except Exception as exc:
                    api._event(dict(kind="sampleDrop",status="error",message=str(exc)))
            sample_zone.on("dragover",DOMEventHandler(lambda _:None,prevent_default=True))
            sample_zone.on("drop",DOMEventHandler(dropped_sample,prevent_default=True,stop_propagation=True))
        win.events.loaded += enable_drop
        try:
            webview.start(gui="edgechromium")
        finally:
            api._closing=True
            for event in list(api._jobs.values()):
                event.set()
            try:
                api.finish_microphone(discard=True)
            finally:
                server.close()


if __name__=="__main__":
    main()

