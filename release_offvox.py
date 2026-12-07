"""Local release signing. Never distribute this tool or the protected key."""
import os, json, hashlib, sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from desktop_app import Api

home = Path(os.environ["LOCALAPPDATA"])/"OffVoxPublisher"
home.mkdir(exist_ok=True)
secret = home/"offvox-ed25519.dpapi"
public = Path("offvox_public.py")
if not secret.exists():
    if public.exists() or "--init" not in sys.argv:
        raise SystemExit("Signing key missing. Restore the original key.")
    with secret.open("xb") as f:
        f.write(Api._protect_key(Ed25519PrivateKey.generate().private_bytes_raw()))
key = Ed25519PrivateKey.from_private_bytes(Api._protect_key(secret.read_bytes(), True))
pub = key.public_key().public_bytes_raw().hex()
if not public.exists():
    public.write_text(f'PUBLIC = "{pub}"\\n'.replace('\\n',chr(10)))
from offvox_public import PUBLIC
if PUBLIC != pub:
    raise SystemExit("Public key mismatch")
if "--init" in sys.argv:
    sys.exit()
from offvox_update import VERSION, canonical, verify
import zipfile
folder=Path("release")/("Gitee-v"+VERSION)
folder.mkdir(exist_ok=True)
source=Path(sys.argv[1])
def create(label,models):
    path=folder/f"OffVox-v{VERSION}-{label}.zip"
    with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for file in sorted(source.rglob("*")):
            if not file.is_file():
                continue
            name=file.relative_to(source).as_posix()
            if name=="_internal/certifi/cacert.pem":
                if b"PRIVATE KEY" in file.read_bytes():raise ValueError(name)
            elif file.suffix.lower() in (".py",".db",".sqlite",".dpapi",".pem",".key",".env",".sqlite3",".log") or "/tests/" in name:
                raise ValueError(name)
            if name.startswith(("_internal/assets/spleeter/","_internal/melo-zh-en/"))==models:
                z.write(file,name)
    print(path,path.stat().st_size,flush=True)
    if path.stat().st_size>100*1024**2:
        raise ValueError("Attachment too large")
    with path.open("rb") as f:
        return dict(filename=path.name,size=path.stat().st_size,sha256=hashlib.file_digest(f,"sha256").hexdigest())
data=dict(app="OffVox",version=VERSION,platform="windows",arch="x64",
          model=create("Models",True),**create("Windows-x64",False))
data["signature"]=key.sign(canonical(data)).hex()
verify(data,VERSION)
(folder/"windows-x64.json").write_text(json.dumps(data,indent=2),encoding="utf8")
