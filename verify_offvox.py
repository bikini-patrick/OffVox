"""Run anonymously after publishing, optionally with --direct."""
from pathlib import Path
import json,sys,tempfile,threading,hashlib
from offvox_update import latest,fetch,VERSION,BASE,stream
direct="--direct" in sys.argv
local=Path("release")/("Gitee-v"+VERSION)
record,notes=latest("0.0.0",direct)
if record!=json.loads((local/"windows-x64.json").read_bytes()) or record["version"]!=VERSION:
    raise ValueError("Wrong release")
print("Official metadata and signature OK",flush=True)
with tempfile.TemporaryDirectory() as folder:
    for p in fetch(record,Path(folder),threading.Event(),lambda *_:None,direct):
        with p.open("rb") as a,(local/p.name).open("rb") as b:
            if hashlib.file_digest(a,"sha256").digest()!=hashlib.file_digest(b,"sha256").digest():
                raise ValueError(p.name)
        print(p.name,"OK",flush=True)
