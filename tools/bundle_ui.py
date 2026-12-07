import py_compile, zipfile, rjsmin, rcssmin
from pathlib import Path
py_compile.compile("vsr_worker.py","build/vsr_worker.pyc","vsr_worker.py",doraise=True)
with zipfile.ZipFile("build/ui.dat","w",zipfile.ZIP_DEFLATED) as z:
    z.write("shenghua_studio_redesign.html")
    for name in ("chat.js","studio.js","lucide.min.js","chat.css","studio.css","clone.css","inter.woff2","jetbrains-mono.woff2"):
        p=Path("web")/name
        if p.suffix==".js" and ".min." not in name:
            z.writestr(p.as_posix(),rjsmin.jsmin(p.read_text("utf8")))
        elif p.suffix==".css":
            z.writestr(p.as_posix(),rcssmin.cssmin(p.read_text("utf8")))
        else:
            z.write(p)
