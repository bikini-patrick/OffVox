"""Frozen separately so the application directory can be replaced."""
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time

def swap(root, work, timeout=90):
    parts = ["OffVox.exe", "_internal"]
    backup = work/"backup"
    backup.mkdir()
    child = None
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1", OV_WORK=str(work))
    def launch():
        return subprocess.Popen([str(root/"OffVox.exe")], cwd=root, env=env)
    try:
        for part in parts:
            (root/part).rename(backup/part)
        for part in parts:
            (work/part).rename(root/part)
        child = launch()
        until = time.monotonic()+timeout
        while time.monotonic()<until and child.poll() is None:
            if (work/"ready").exists():
                return True
            time.sleep(.5)
        raise RuntimeError("Startup failed")
    except Exception:
        if child and child.poll() is None:
            child.kill()
            child.wait()
        for part in parts:
            if (backup/part).exists():
                if (root/part).exists():
                    (root/part).rename(work/("failed-"+part))
                (backup/part).rename(root/part)
        env.pop("OV_WORK")
        env["OV_FAILED"]="1"
        launch()
        return False

if __name__=="__main__":
    work=Path(sys.executable).parent
    if not work.name.startswith(".ov-") or not (work.parent/"OffVox.exe").is_file():
        sys.exit(1)
    api=ctypes.windll.kernel32
    api.OpenProcess.restype=ctypes.c_void_p
    handle=api.OpenProcess(0x100000,False,int(sys.argv[1]))
    if handle and api.WaitForSingleObject(ctypes.c_void_p(handle),60000)!=0:
        sys.exit(2)
    swap(work.parent,work)
