"""Signed OffVox Windows x64 releases."""
import hashlib, json, os, platform, re, shutil, subprocess, sys, tempfile, threading, time, zipfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from offvox_public import PUBLIC

VERSION = "1.3.2"
LATEST = "https://gitee.com/api/v5/repos/happy0314/OffVox/releases/latest"
BASE = "https://gitee.com/happy0314/OffVox/releases/download/v"
CONFIG = Path(os.getenv("LOCALAPPDATA",Path.home()))/"OffVox"/"updates.json"

def number(v):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}",v):
        raise ValueError()
    return tuple(map(int,v.split(".")))

def canonical(data):
    return json.dumps(data,sort_keys=True,separators=(",",":")).encode()

def verify(record,v):
    data = dict(record)
    sig = bytes.fromhex(data.pop("signature"))
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC)).verify(sig,canonical(data))
    number(v)
    if (data["app"],data["platform"],data["arch"],data["version"],data["filename"]) != (
            "OffVox","windows","x64",v,f"OffVox-v{v}-Windows-x64.zip"):
        raise ValueError()
    if not 0<data["size"]<=2**31 or not re.fullmatch("[0-9a-f]{64}",data["sha256"]):
        raise ValueError()
    model=data["model"]
    if model["filename"]!=f"OffVox-v{v}-Models.zip" or not 0<model["size"]<=2**31 or not re.fullmatch("[0-9a-f]{64}",model["sha256"]):
        raise ValueError()
    return data

def stream(url,limit,direct=False):
    with requests.Session() as session:
        session.trust_env = not direct
        for _ in range(6):
            u=urlsplit(url)
            if u.scheme!="https" or u.hostname not in ("gitee.com","foruda.gitee.com") or u.port not in (None,443) or u.username is not None:
                raise ValueError()
            with session.get(url,allow_redirects=False,stream=True,timeout=(10,25)) as r:
                if r.is_redirect:
                    url=urljoin(url,r.headers["Location"])
                    continue
                r.raise_for_status()
                for block in r.iter_content(131072):
                    limit-=len(block)
                    if limit<0:
                        raise ValueError()
                    yield block
                return
        raise ValueError()

def latest(current=VERSION,direct=False):
    release=json.loads(b"".join(stream(LATEST,1048576,direct)))
    tag=release["tag_name"]
    if release.get("draft") or release.get("prerelease") or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",tag):
        return
    v=tag[1:]
    if number(v)<=number(current):
        return
    names={item["name"] for item in release["assets"]}
    if "windows-x64.json" not in names:
        raise ValueError()
    record=json.loads(b"".join(stream(BASE+v+"/windows-x64.json",16384,direct)))
    info=verify(record,v)
    if not {info["filename"],info["model"]["filename"]}<=names:
        raise ValueError()
    return record,str(release.get("body") or "")[:2000]

def fetch(record,folder,cancel,progress,direct=False):
    v=record["version"]
    data=verify(record,v)
    archives=[]
    start=time.monotonic()
    total=0
    for part in (data,data["model"]):
        archive=folder/part["filename"]
        digest=hashlib.sha256()
        with archive.open("xb") as f:
            for block in stream(BASE+v+"/"+archive.name,part["size"],direct):
                if cancel.is_set():
                    raise InterruptedError()
                digest.update(block)
                f.write(block)
                total+=len(block)
                progress(total,total/max(.1,time.monotonic()-start))
        if archive.stat().st_size!=part["size"] or digest.hexdigest()!=part["sha256"]:
            raise ValueError()
        archives.append(archive)
    return archives

class UpdateBridge:
    def __init__(self):
        self._update_lock=threading.Lock()
        self._cancel_update=threading.Event()
        self._release=None
        self._speed=[0,0]
        self._stage=None
        try:
            self._prefs=json.loads(CONFIG.read_text("utf8"))
            if not isinstance(self._prefs,dict):
                self._prefs={}
        except (OSError,ValueError):
            self._prefs={}

    def acknowledge_novel(self, digest):
        draft=CONFIG.with_name("novel-recovery.txt")
        if draft.exists() and hashlib.sha256(draft.read_bytes()).hexdigest()==digest:
            draft.unlink(missing_ok=True)

    def update_ready(self):
        work=os.environ.pop("OV_WORK","")
        if work and Path(work).parent==Path(sys.executable).parent and Path(work).name.startswith(".ov-"):
            (Path(work)/"ready").touch()
        draft=CONFIG.with_name("novel-recovery.txt")
        try:
            raw=draft.read_bytes()
            novel=raw.decode("utf8")
        except (OSError,UnicodeError):
            raw,novel=b"",""
        return dict(version=VERSION,novel=novel,digest=hashlib.sha256(raw).hexdigest(),auto=self._prefs.get("auto",True),skip=self._prefs.get("skip",""),
                    failed=bool(os.environ.pop("OV_FAILED","")))

    def update_preferences(self,auto,skip):
        CONFIG.parent.mkdir(parents=True,exist_ok=True)
        self._prefs=dict(auto=bool(auto),skip=str(skip))
        tmp=CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._prefs),"utf8")
        tmp.replace(CONFIG)

    def update_check(self):
        if not self._update_lock.acquire(False):
            return {"error":"正在检查更新"}
        try:
            if sys.platform!="win32" or platform.machine().lower() not in ("amd64","x86_64") or sys.maxsize<2**32:
                return {"error":"暂不支持当前系统"}
            found=latest()
            self._release=None
            if not found:
                return {}
            self._release,notes=found
            return dict(version=self._release["version"],size=self._release["size"]+self._release["model"]["size"],notes=notes)
        except requests.RequestException:
            return {"error":"无法连接更新服务，请检查网络"}
        except Exception:
            return {"error":"更新信息未通过验证"}
        finally:
            self._update_lock.release()

    def update_progress(self):
        return self._speed

    def update_cancel(self):
        self._cancel_update.set()

    def _discard_stage(self):
        stage,self._stage=self._stage,None
        if stage and stage.parent==Path(sys.executable).parent and stage.name.startswith(".ov-"):
            shutil.rmtree(stage,ignore_errors=True)

    def update_discard(self):
        with self._update_lock:
            self._discard_stage()

    def update_download(self):
        with self._update_lock:
            self._discard_stage()
            self._cancel_update.clear()
            self._speed=[0,0]
            stage=None
            try:
                if not getattr(sys,"frozen",False) or number(self._release["version"])<=number(VERSION):
                    return "请在已解压的正式版中更新"
                stage=Path(tempfile.mkdtemp(prefix=".ov-",dir=Path(sys.executable).parent))
                archives=fetch(self._release,stage,self._cancel_update,lambda n,s:setattr(self,"_speed",[n,s]))
                for archive in archives:
                    with zipfile.ZipFile(archive) as z:
                        for name in z.namelist():
                            if self._cancel_update.is_set():
                                raise InterruptedError()
                            if name=="OffVox.exe" or name.startswith("_internal/"):
                                if ".." in name.split("/") or ":" in name or "\\" in name:
                                    raise ValueError()
                                z.extract(name,stage)
                    archive.unlink()
                if not (stage/"OffVox.exe").is_file() or not (stage/"_internal").is_dir():
                    raise ValueError()
                shutil.copy2(Path(sys._MEIPASS)/"update_helper.exe",stage/"update_helper.exe")
                self._stage=stage
                stage=None
                return ""
            except InterruptedError:
                return "已取消下载"
            except requests.RequestException:
                return "下载中断，请检查网络"
            except OSError:
                return "请检查安装目录写入权限和磁盘空间"
            except Exception:
                return "更新包校验失败"
            finally:
                if stage:
                    shutil.rmtree(stage,ignore_errors=True)

    def update_install(self, novel=""):
        with self._lock,self._update_lock:
            if self._jobs or self._closing or self._microphone or self._cancel_update.is_set() or not self._stage:
                return False
            if novel:
                CONFIG.parent.mkdir(parents=True,exist_ok=True)
                draft=CONFIG.with_name("novel-recovery.txt")
                tmp=draft.with_suffix(".tmp")
                tmp.write_bytes(novel.encode("utf8"))
                tmp.replace(draft)
            subprocess.Popen([str(self._stage/"update_helper.exe"),str(os.getpid())],
                             env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT="1"),cwd=self._stage)
            self._stage=None  # The external helper now owns this directory.
            self._closing=True
        self.force_close_window()
        return True
