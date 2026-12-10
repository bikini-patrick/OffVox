"""Idle-only maintenance of OffVox-generated audio and resume checkpoints."""
import re
import stat
import time

LIMIT = 1024**3
EXPIRY = 7*86400
HASH = re.compile("[0-9a-f]{64}")


def regular(path, directory=False):
    try:
        info=path.lstat()
        if getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        return (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
    except OSError:
        return False


def maintain(root, *, clear=False, inspect=False, limit=LIMIT):
    if not regular(root,True):
        raise ValueError("配音缓存路径不可用。")
    total=freed=skipped=0
    items=[]
    for folder in root.iterdir():
        if not HASH.fullmatch(folder.name) or not regular(folder,True):
            continue
        try:
            files=[p for p in (folder/"audio.mp3",folder/"metadata.jsonl") if regular(p)]
            if not files:
                continue
            sizes=[p.stat() for p in files]
        except OSError:
            continue
        total+=sum(s.st_size for s in sizes)
        items.append((sizes[0].st_mtime_ns,folder,files,sizes))
    if not inspect:
        for _,folder,files,sizes in sorted(items):
            if not clear and total<=limit:
                break
            for path,info in zip(files,sizes):
                try:
                    if not regular(folder,True) or not regular(path) or path.stat().st_mtime_ns!=info.st_mtime_ns:
                        skipped+=1
                        break
                    path.unlink()
                    total-=info.st_size
                    freed+=info.st_size
                except OSError:
                    skipped+=1
                    break
            try:
                folder.rmdir()  # Never remove unknown files.
            except OSError:
                pass
        resume=root.parent/"caption_resume"
        if regular(resume,True):
            for path in resume.glob("*.json"):
                try:
                    if HASH.fullmatch(path.stem) and regular(path) and path.stat().st_mtime<time.time()-EXPIRY:
                        path.unlink()
                except OSError:
                    skipped+=1
    return dict(size=total,freed=freed,limit=limit,skipped=skipped)
