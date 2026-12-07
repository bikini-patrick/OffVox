"""Usage: python tools/prepare_offvox_release.py 1.3.1 "更新内容" """
import os, re, subprocess, sys
from pathlib import Path

root=Path(__file__).resolve().parents[1]
os.chdir(root)
sys.path.insert(0,str(root))
from offvox_update import VERSION, number

version,notes=sys.argv[1:]
parts=number(version)
if parts<=number(VERSION) or not notes.strip():
    raise SystemExit("Provide a newer version and nonempty release notes")
def patch(name,changes):
    path=Path(name)
    text=path.read_text("utf8")
    for a,b in changes:
        if a not in text:raise ValueError(a)
        text=text.replace(a,b)
    path.write_text(text,"utf8")
patch("packaging/windows/version_info.txt",[(VERSION,version),(VERSION.replace(".",", "),version.replace(".",", "))])
patch("shenghua_studio_redesign.html",[(f'>v{VERSION}</button>',f'>v{version}</button>')])
patch("offvox_update.py",[(f'VERSION = "{VERSION}"',f'VERSION = "{version}"')])
Path("release").mkdir(exist_ok=True)
Path(f"release/notes-v{version}.txt").write_text(notes,"utf8")
subprocess.run(["powershell","-NoProfile","-File","build_exe.ps1","-SignRelease"],check=True)
print(f"Upload both ZIPs and windows-x64.json from release/Gitee-v{version} to")
print("https://gitee.com/happy0314/OffVox/releases/new")
print(f"Tag v{version}, master, stable. Then run python verify_offvox.py --direct")
