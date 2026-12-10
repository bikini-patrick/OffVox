"""Frozen separately so the application directory can be replaced."""
import ctypes
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time

def move_part(source, destination):
    for attempt in range(9):
        try:
            source.rename(destination)
            return
        except OSError:
            if attempt == 8:
                raise
            time.sleep(min(.15*2**attempt,1.5))


def prune_backups(root, current):
    # Only remove verified earlier update artifacts, never unresolved recoveries.
    for directory in root.glob(".ov-*"):
        if directory == current or directory.is_symlink() or directory.is_junction():
            continue
        if not (directory/"ready").is_file() or not (directory/"update_helper.exe").is_file():
            continue
        old = directory/"backup"
        if not (old/"OffVox.exe").is_file() or not (old/"_internal").is_dir():
            continue
        if not old.is_symlink() and not old.is_junction():
            shutil.rmtree(old,ignore_errors=True)
            if not old.exists():
                for name in ("update_helper.exe","ready"):
                    (directory/name).unlink(missing_ok=True)
                directory.rmdir()


def swap(root, work, timeout=90):
    parts = ["OffVox.exe", "_internal"]
    if (work/"backup").exists():
        raise FileExistsError("Update directory already used")
    backup = work/"backup"
    child = None
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1", OV_WORK=str(work))
    def launch():
        return subprocess.Popen([str(root/"OffVox.exe")], cwd=root, env=env)
    try:
        backup.mkdir()
        for part in parts:
            move_part(root/part,backup/part)
        for part in parts:
            move_part(work/part,root/part)
        child = launch()
        until = time.monotonic()+timeout
        while time.monotonic()<until and child.poll() is None:
            if (work/"ready").exists():
                try:
                    prune_backups(root,work)
                except OSError:
                    pass  # Housekeeping must never roll back a healthy update.
                return True
            time.sleep(.5)
        raise RuntimeError("Startup failed")
    except Exception:
        if child and child.poll() is None:
            child.kill()
            child.wait()
        failed = []
        for part in reversed(parts):
            original = backup/part
            if not original.exists():
                continue
            try:
                if (root/part).exists():
                    move_part(root/part,work/("failed-"+part))
                move_part(original,root/part)
            except OSError:
                failed.append(part)
        if failed:
            # Never launch a mixed installation or discard a recovery copy.
            (work/"restore-required.txt").write_text(
                "关闭程序后，将 backup 内的以下项目移回安装目录：\n"+"\n".join(failed), "utf8")
            if sys.platform == "win32":
                ctypes.windll.user32.MessageBoxW(None,
                    f"文件仍被占用，无法完成恢复。请关闭画外声，查看以下目录中的恢复说明：\n{work}",
                    "画外声更新恢复", 16)
            return False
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
