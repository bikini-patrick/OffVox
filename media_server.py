"""Serve the packaged UI and registered media on a private loopback URL."""
import mimetypes
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


class StudioServer:
    def __init__(self, root):
        self.files = {}
        self.prefix = "/" + secrets.token_urlsafe(24) + "/"
        self.root = Path(root)
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_HEAD(self):
                self.serve(False)

            def do_GET(self):
                self.serve(True)

            def serve(self, body):
                if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                    return self.send_error(403)
                route = urlsplit(self.path).path
                if not route.startswith(owner.prefix):
                    return self.send_error(404)
                name = route[len(owner.prefix):]
                if name == "index.html":
                    path = owner.root / "shenghua_studio_redesign.html"
                elif re.fullmatch(r"web/[\w.-]+", name):
                    path = owner.root / name
                else:
                    path = owner.files.get(name)
                if not path or not path.is_file():
                    return self.send_error(404)
                size = path.stat().st_size
                start, end = 0, size - 1
                requested = self.headers.get("Range")
                if requested:
                    m = re.fullmatch(r"bytes=(\d*)-(\d*)", requested.strip())
                    if m and any(m.groups()):
                        a,b = m.groups()
                        start = int(a) if a else max(0,size-int(b))
                        end = min(end,int(b)) if a and b else end
                    else:
                        start = size
                    if start > end or start >= size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                self.send_response(206 if requested else 200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(end-start+1))
                if requested:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if body:
                    try:
                        with path.open("rb") as stream:
                            stream.seek(start)
                            remaining = end-start+1
                            while remaining:
                                chunk = stream.read(min(remaining, 256*1024))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                remaining -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass

        self.http = ThreadingHTTPServer(("127.0.0.1",0), Handler)
        self.base = f"http://127.0.0.1:{self.http.server_port}{self.prefix}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def register(self, path):
        key = "video/" + secrets.token_urlsafe(24)
        self.files[key] = Path(path)
        return self.base + key

    def unregister(self,url):
        if isinstance(url,str) and url.startswith(self.base+"video/"):
            return self.files.pop(url[len(self.base):],None)

    def close(self):
        self.http.shutdown()
        self.http.server_close()

