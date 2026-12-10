"""VSR STTN CPU processing for preview and export in the Windows desktop app."""
from fractions import Fraction
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import app as core


def runtime():
    engines = Path(os.environ["LOCALAPPDATA"]) / "ShengHua" / "engines"
    home = engines / "vsr-worker"
    python = home / "Scripts/python.exe"
    upstream = home / "upstream"
    weights = engines / "vsr-1.4.0/_internal/backend/models/sttn-auto/infer_model.pth"
    if not all(p.is_file() for p in (python, upstream / "backend/inpaint/sttn/auto_sttn.py", weights)):
        raise ValueError("本机缺少 VSR AI 修复引擎或模型。")
    return [str(python), "-I", "-u", str(core.resource_path("vsr_worker.pyz" if getattr(__import__("sys"),"frozen",False) else "vsr_worker.py")), str(upstream), str(weights)]


def repair(ffmpeg, input_args, target, dimensions, rect, duration, progress, cancelled, *, speed_first=False, render_command=None, render_dir=None):
    worker_cmd = runtime()
    width, height = dimensions
    x, y, w, h = rect
    band = min(height, max(h, round(width * 3 / 16)))
    top = max(0, min(height-band, y - (band-h)//2))
    # Use the same time grid in the two decodes, including on variable-rate video.
    probe = subprocess.run([ffmpeg, "-hide_banner", *input_args, "-vf", "showinfo",
                            "-frames:v", "1", "-an", "-f", "null", "-"],
                           capture_output=True, creationflags=core.NO_CONSOLE)
    match = re.search(rb"config in time_base:.*?frame_rate:\s*([1-9]\d*/[1-9]\d*)", probe.stderr)
    if not match:
        raise ValueError("无法读取原片帧率。")
    rate = match[1].decode("ascii")
    source_rate = Fraction(rate)
    step = max(1, math.ceil(source_rate / 6)) if speed_first else 1
    inference_rate = str(source_rate / step)
    base = [ffmpeg, "-nostdin", "-v", "error"]
    decode = [*base, *input_args, "-an", "-vf",
              f"fps={inference_rate}:round=up,format=yuv444p,crop={width}:{band}:0:{top},scale=640:120",
              "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
    # Only composite the selected pixels back into the full-resolution original.
    sync = "eof_action=repeat" if step > 1 else "shortest=1"
    graph = (f"[0:v:0]fps={rate},format=yuv444p[base];"
             f"[1:v]scale={width}:{band},format=yuv444p,crop={w}:{h}:{x}:{y-top}[patch];"
             f"[base][patch]overlay={x}:{y}:format=yuv444:{sync},"
             "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p[out]")
    # The shared source arguments end with output mapping and optional duration.
    source_args = input_args[:input_args.index("-map")]
    with tempfile.TemporaryDirectory(prefix="shenghua-vsr-") as tmp:
        status = Path(tmp) / "frames"
        worker_cmd.append(str(status))
        encode = [*base, "-y", *source_args, "-f", "rawvideo", "-pix_fmt", "rgb24",
                  "-video_size", "640x120", "-framerate", inference_rate, "-i", "pipe:0",
                  "-filter_complex", graph, "-map", "[out]", "-map", "0:a?", "-t", str(duration),
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac",
                  "-b:a", "192k", "-movflags", "+faststart", str(target)]
        if render_command is not None:
            # Mix the repair stream into the original picture before scaling and ASS.
            at = render_command.index("-filter_complex")
            patch_index = render_command[:at].count("-i")
            patch_input = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "640x120",
                           "-framerate", inference_rate, "-i", "pipe:0"]
            combined = (graph.replace("[1:v]", f"[{patch_index}:v]").replace("[out]", "[repaired]")
                        + ";" + render_command[at+1].replace("[0:v]", "[repaired]", 1))
            encode = [*render_command[:at], *patch_input, "-filter_complex", combined,
                      *render_command[at+2:]]
            encode[1:1] = ["-nostdin", "-v", "error"]
        procs, logs = [], []
        try:
            for idx, command in enumerate((decode, worker_cmd, encode)):
                log = open(Path(tmp)/f"{idx}.log", "w+b")
                logs.append(log)
                pipe = procs[-1].stdout if procs else None
                proc = subprocess.Popen(command, stdin=pipe or subprocess.DEVNULL,
                    stdout=subprocess.PIPE if idx < 2 else subprocess.DEVNULL,
                    stderr=log, cwd=render_dir if idx == 2 else None, creationflags=core.NO_CONSOLE)
                procs.append(proc)
                if pipe:
                    pipe.close()
            progress(0)
            while True:
                if cancelled():
                    raise core.RenderCancelled()
                for idx in (1, 2, 0):
                    code = procs[idx].poll()
                    if code:
                        logs[idx].seek(0)
                        raise RuntimeError("VSR 修复失败：" + logs[idx].read()[-1000:].decode("utf8","replace"))
                if all(p.poll() is not None for p in procs):
                    break
                if status.exists():
                    try:
                        frames = status.read_bytes()
                    except OSError:
                        frames = b""  # Worker may be replacing its progress snapshot.
                    if frames.isdigit():
                        progress(min(.99, int(frames) / float(Fraction(inference_rate)) / duration))
                time.sleep(.35)
            progress(1)
        finally:
            for proc in reversed(procs):
                if proc.poll() is None:
                    if len(procs) > 1 and proc is procs[1]:
                        # A Windows venv launcher may start a separate Python process.
                        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                       capture_output=True, creationflags=core.NO_CONSOLE)
                    if proc.poll() is None:
                        proc.kill()
                proc.wait()
                if proc.stdout:
                    proc.stdout.close()
            for log in logs:
                log.close()
