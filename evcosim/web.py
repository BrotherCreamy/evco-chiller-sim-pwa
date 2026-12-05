"""Build the browser simulator.

    python -m evcosim.web --pwa docs                      the app: open project files in it
    python -m evcosim.web project.ucjp -o sim.html        one page with a project already in it

The app is a static site (GitHub Pages will serve it) that installs as a PWA and
works offline. It carries no project: you open a .ucjp and a panel's .tpf from
your own disk, and the page compiles the project itself. For that it runs this
package under Pyodide (a WebAssembly build of Python, kept next to the page), so
the browser reads a project with the same code the tests use, and the program's
C is translated to JavaScript by cjs.py.

A page built with projects on the command line has them compiled in and needs
no Pyodide; it can still open others if the Pyodide files are beside it.

The plant model and wiring in the page mirror plant.py; keep the two in step.
"""
import argparse
import base64
import dataclasses
import glob
import hashlib
import io
import json
import os
import re
import zipfile

from . import config, ucjp
from .coolmay import Panel
from .font5x7 import font_scale, glyph
from .hmi import Hmi
from .jsgen import JsProgram
from .plant import OPTIONS, SIGNALS, Plant
from .project import IO_TYPES, VAR_TYPES, Project

HERE = os.path.dirname(os.path.abspath(__file__))
# what the browser needs of this package to read a project
BROWSER_MODULES = ("__init__", "cjs", "codegen", "config", "coolmay", "demo", "font5x7", "hmi", "jsgen", "plant",
                   "project", "ucjp", "web")
PYODIDE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
BASE_CHARS = "".join(map(chr, range(32, 127))) + "°"


def _glyphs(chars):
    """Glyph bitmaps for the page, keyed by font (1 = 6 x 8, 2 = 12 x 24)."""
    return {key: {ch: list(glyph(ch, sx, sy)) for ch in chars} for key, (sx, sy) in ((1, (1, 1)), (2, (2, 3)))}


def find_panel(prj):
    """The Coolmay HMI project (.tpf) that goes with a controller project: the only one in its
    folder, or the one whose name starts with the same word as the project file's name (its version, say)."""
    folder = os.path.dirname(os.path.abspath(prj.file))
    hits = sorted(glob.glob(os.path.join(folder, "*.tpf")))
    if len(hits) > 1:
        version = re.split(r"[ _]", os.path.basename(prj.file))[0]
        hits = [h for h in hits if re.split(r"[ _]", os.path.basename(h))[0] == version]
    return hits[0] if len(hits) == 1 else None


def compile_project(prj):
    """Everything the page needs to run one project, as plain data. 'js' is the program."""
    prog = JsProgram(prj)
    source = prog.source().replace("</", "< /")
    ids = list(prog.symbols)
    index = {bid: n for n, bid in enumerate(ids)}
    blocks = []
    for bid in ids:
        e = prj.ents[bid]
        _, dtype, dim = prog.symbols[bid]
        b = {"n": e.name, "t": e.type, "d": dtype, "m": dim, "p": e.int("precision")}
        if e.type in IO_TYPES:
            b["port"] = e.int("port") + 1
        if e.type in VAR_TYPES + IO_TYPES:
            if e.int("position", -1) >= 0 and e.int("list", -1) in (0, 1):
                b["list"], b["pos"] = e.int("list"), e.int("position")
            if e.get("description"):
                b["desc"] = e.get("description")
            if e.get("logUM"):
                b["um"] = e.get("logUM")
        blocks.append(b)

    class _Ctl:           # just enough controller for Hmi to parse the pages
        project = prj

        @staticmethod
        def get(_):
            return 0
    hmi = Hmi(_Ctl)
    pages, chars = [], set()
    for n, p in hmi.pages.items():
        ws = []
        for w in p.widgets:
            chars.update(w.label)
            for t in w.options.values():
                chars.update(t)
            ws.append({"k": w.kind, "name": w.name, "l": w.left, "t": w.top, "w": w.width, "h": w.height,
                       "al": w.align, "inv": w.inverse, "px": font_scale(w.fontsize)[0], "ed": w.editable,
                       "fi": w.focusindex, "dec": w.decimals, "ty": w.dtype, "min": w.min, "max": w.max,
                       "label": w.label, "ent": index.get(w.entity.id, -1) if w.entity is not None else -1,
                       "en": w.entity_name, "opts": w.options,
                       "icons": {k: list(v) for k, v in w.icons.items()}})
        pages.append({"num": n, "name": p.name, "prev": p.previous, "next": p.next,
                      "home": p.timeout_page, "widgets": ws})
    code = prj.controller_code
    ports = {t: max([b["port"] for b in blocks if b["t"] == t] or [0]) for t in IO_TYPES}
    hardware = config.HARDWARE.get(code) or {"name": code or "unknown controller", "di": ports["DIn"],
                                             "do": ports["DOut"], "ai": ports["AIn"], "ao": ports["AOut"]}
    try:
        stored = config.embedded(prj)
        stored_error = None
    except ValueError as e:
        stored, stored_error = None, str(e)
    return {"name": prj.name, "file": os.path.basename(prj.file), "controller": code, "hardware": hardware,
            "blocks": blocks, "pages": pages, "problems": hmi.check(), "js": source,
            "glyphs": _glyphs(sorted(chars - set(BASE_CHARS))),
            "stored": stored, "storedError": stored_error,
            "canStore": ucjp.project_property(prj.xml, config.PROPERTY) is not None,
            "profile": ucjp.hardware_profile(prj.xml)}


# ---------------------------------------------------------------- called by the page, under Pyodide
def compile_xml(xml, filename):
    """JSON for the page from a project's decoded XML text."""
    return json.dumps(compile_project(Project(xml=xml, file=filename)), separators=(",", ":"), ensure_ascii=False)


def compile_panel(blob, filename):
    """JSON for the page from the bytes of a Coolmay .tpf."""
    return json.dumps(dict(Panel(bytes(blob)).to_json(), file=filename), separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------- the page
def app_data(projects=(), panel=None, project_files=False, compiler=False, sample=None):
    """The page's data. projects: Projects to compile in (none for the plain app).
    project_files: also embed their .ucjp files, so the page can write an edited project file.
    panel: path to a Coolmay .tpf to build in, or None.
    compiler: the Pyodide files will be beside the page, so it can open project files itself."""
    out = []
    for prj in projects:
        data = compile_project(prj)
        if project_files and prj.file and os.path.exists(prj.file):
            with open(prj.file, "rb") as f:
                data["ucjp"] = base64.b64encode(f.read()).decode()
        out.append(data)
    return {
        "projects": out, "fonts": _glyphs(BASE_CHARS), "hardware": dict(config.HARDWARE),
        "plant": dataclasses.asdict(Plant()), "plantSettings": list(config.PLANT_SETTINGS),
        "signals": [list(row) for row in SIGNALS], "options": [list(o) for o in OPTIONS],
        "layout": config.layout(), "property": config.PROPERTY, "compiler": bool(compiler), "sample": sample,
        "build": hashlib.sha256(package_zip()).hexdigest()[:12],
        "panel": dict(Panel(panel).to_json(), file=os.path.basename(panel)) if panel else None,
    }


def build_html(projects=(), panel=None, project_files=False, compiler=False, sample=None, title=None):
    if isinstance(projects, (str, os.PathLike, Project)):
        projects = [projects]
    projects = [p if isinstance(p, Project) else Project(p) for p in projects]
    data = app_data(projects, panel, project_files, compiler, sample)
    programs = ",\n".join("function () {\n" + p.pop("js") + "}" for p in data["projects"])
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    with open(os.path.join(HERE, "web_template.html"), encoding="utf-8") as f:
        page = f.read()
    if title:
        page = re.sub(r"<title>.*?</title>", lambda m: f"<title>{title}</title>", page, count=1)
    return page.replace("/*__SIM_DATA__*/null", text).replace("/*__SIM_PROGRAMS__*/", programs)


def package_zip():
    """This package's own source, as the zip the page loads into Pyodide."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for mod in BROWSER_MODULES:
            info = zipfile.ZipInfo(f"evcosim/{mod}.py", (1980, 1, 1, 0, 0, 0))      # no timestamps: same input, same zip
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(os.path.join(HERE, mod + ".py"), "rb") as f:
                z.writestr(info, f.read())
    return buf.getvalue()


# ---------------------------------------------------------------- installable site (PWA), e.g. for GitHub Pages
_PWA_HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{title}</title>
<meta name="theme-color" content="#0b6e8f">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" type="image/png" sizes="192x192" href="icon-192.png">
<link rel="apple-touch-icon" href="icon-192.png">
<style>body{{margin:0;font:14px system-ui,sans-serif}}img{{max-width:100%}}[hidden]{{display:none!important}}</style>
</head>
<body>
"""
_PWA_TAIL = """
<script>
if ("serviceWorker" in navigator) addEventListener("load", () => navigator.serviceWorker.register("sw.js").catch(() => {}));
</script>
</body>
</html>
"""
_PWA_SW = """// Offline support. Everything the app is made of is fetched when it is installed; the page itself
// is taken fresh from the network when there is one and from the cache when there is not.
const CACHE = "evcosim-{version}";
const FILES = {files};
self.addEventListener("install", e => e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES)).then(() => self.skipWaiting())));
self.addEventListener("activate", e => e.waitUntil(caches.keys()
  .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener("fetch", e => {{
  if (e.request.method !== "GET") return;
  const host = new URL(e.request.url).host;                 // the app's own files and its fonts; anything else (the GitHub API) goes straight out
  if (host !== location.host && !/^fonts[.](googleapis|gstatic)[.]com$/.test(host)) return;
  const page = e.request.mode === "navigate";
  e.respondWith((async () => {{
    const cache = await caches.open(CACHE);
    if (!page) {{ const hit = await cache.match(e.request); if (hit) return hit; }}
    try {{
      const res = await fetch(e.request);
      if (res.ok || res.type === "opaque") cache.put(e.request, res.clone());   // fonts are kept for offline use too
      return res;
    }} catch (err) {{
      return (await cache.match(e.request)) || (page ? cache.match("index.html") : Response.error());
    }}
  }})());
}});
"""


def _icon(size):
    """A plain app icon: a snowflake on the page's accent colour, inside the maskable safe zone."""
    import math
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (size, size), "#0b6e8f")
    d = ImageDraw.Draw(img)
    c, r, w = size / 2, size * 0.30, max(2, round(size * 0.045))
    for k in range(6):
        a = math.radians(60 * k)
        x, y = c + r * math.cos(a), c + r * math.sin(a)
        d.line([(c, c), (x, y)], fill="white", width=w)
        for side in (-1, 1):                       # two short barbs near the tip of each arm
            b = a + side * math.radians(40)
            bx, by = c + 0.62 * r * math.cos(a), c + 0.62 * r * math.sin(a)
            d.line([(bx, by), (bx + 0.30 * r * math.cos(b), by + 0.30 * r * math.sin(b))], fill="white", width=w)
    return img


def build_pwa(out_dir, projects=(), panel=None, name="Controller Simulator", short_name="Simulator",
              project_files=False, pyodide=None):
    """Write the installable, offline-capable site: index.html, manifest, service worker, icons,
    this package as evcosim.zip, and Pyodide in pyodide/ (copied from the folder given, e.g.
    node_modules/pyodide; left as it is if none is given). Serve the folder over HTTPS (GitHub
    Pages: point Pages at it). Everything is relative, so it works from a sub-path."""
    os.makedirs(os.path.join(out_dir, "pyodide"), exist_ok=True)
    if pyodide:
        import shutil
        for fname in PYODIDE_FILES:
            shutil.copy(os.path.join(pyodide, fname), os.path.join(out_dir, "pyodide", fname))
    missing = [f for f in PYODIDE_FILES if not os.path.exists(os.path.join(out_dir, "pyodide", f))]
    if missing:
        raise FileNotFoundError(f"{out_dir}/pyodide lacks {', '.join(missing)}: pass pyodide=<folder of the pyodide npm package>")
    from . import demo
    page = _PWA_HEAD.format(title=name) + build_html(projects, panel, project_files, compiler=True, sample="sample.ucjp") + _PWA_TAIL
    page = re.sub(r"(<body>\n)<title>.*?</title>\n", r"\1", page, count=1)      # the head has the title
    files = {
        "index.html": page.encode("utf-8"),
        "evcosim.zip": package_zip(),
        "sample.ucjp": demo.build().ucjp(),
        "manifest.webmanifest": json.dumps({
            "name": name, "short_name": short_name, "start_url": "./", "scope": "./", "display": "standalone",
            "background_color": "#eef1f3", "theme_color": "#0b6e8f",
            "icons": [{"src": f"icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"}
                      for n in (192, 512)]}, indent=2).encode("utf-8"),
        ".nojekyll": b"",
    }
    for n in (192, 512):
        buf = io.BytesIO()
        _icon(n).save(buf, "PNG")
        files[f"icon-{n}.png"] = buf.getvalue()
    digest = hashlib.sha256(b"".join(files[k] for k in sorted(files)))
    for fname in PYODIDE_FILES:
        with open(os.path.join(out_dir, "pyodide", fname), "rb") as f:
            digest.update(f.read())
    cached = ["./"] + [k for k in sorted(files) if k != ".nojekyll"] + [f"pyodide/{f}" for f in PYODIDE_FILES]
    files["sw.js"] = _PWA_SW.format(version=digest.hexdigest()[:12], files=json.dumps(cached)).encode("utf-8")
    for fname, data in files.items():
        with open(os.path.join(out_dir, fname), "wb") as f:
            f.write(data)
    return sorted(files)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("project", nargs="*", help="projects (.ucjp) to compile into the page; none for the plain app")
    ap.add_argument("-o", "--output", default="sim.html")
    ap.add_argument("--panel", help="Coolmay HMI project (.tpf) to build in; default with projects: the one next to the first")
    ap.add_argument("--no-panel", action="store_true", help="build no HMI in")
    ap.add_argument("--pwa", metavar="DIR", help="write the installable site into DIR instead of one HTML file")
    ap.add_argument("--pyodide", metavar="DIR", help="with --pwa: folder of the pyodide npm package to copy the runtime from")
    ap.add_argument("--name", default="Controller Simulator", help="the page's title; the app's name with --pwa")
    ap.add_argument("--project-files", action="store_true",
                    help="embed the .ucjp files of the projects compiled in, so the page can save an edited "
                         "project file (they are the program's complete source)")
    a = ap.parse_args(argv)
    projects = [Project(p) for p in a.project]
    panel = None if a.no_panel else a.panel or (find_panel(projects[0]) if projects else None)
    if a.pwa:
        made = build_pwa(a.pwa, projects, panel, a.name, project_files=a.project_files, pyodide=a.pyodide)
        print(f"wrote {a.pwa}/: {', '.join(made)}")
        return
    html = build_html(projects, panel, a.project_files, title=a.name if a.name != ap.get_default("name") else None)
    with open(a.output, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"wrote {a.output} ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
