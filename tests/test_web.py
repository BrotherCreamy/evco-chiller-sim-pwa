"""What the browser simulator is built from."""
import json
import subprocess
import sys

import pytest

from evcosim import demo, web


def test_project_data_for_the_page(sample):
    data = web.compile_project(sample)
    assert (data["name"], data["controller"], data["hardware"]["name"]) == ("Sample_Chiller", "EPK3DXP", "C-Pro 3 Kilo+ LCD 512K")
    assert [p["name"] for p in data["pages"]] == ["Home", "Settings"] and data["problems"] == []
    assert data["stored"]["default"] == "Sample chiller" and data["canStore"] and data["storedError"] is None
    assert "function sim_cycle()" in data["js"] and "</" not in data["js"]
    by_name = {b["n"]: b for b in data["blocks"]}
    assert by_name["DI_Flow"]["port"] == 3 and (by_name["SP_Supply"]["list"], by_name["SP_Supply"]["pos"], by_name["SP_Supply"]["p"]) == (1, 1, 1)
    assert set(data["glyphs"]) == {1, 2}
    # opening a file in the page hands over its XML text and name, nothing else
    assert json.loads(web.compile_xml(sample.xml, sample.file.rsplit("/", 1)[-1])) == json.loads(json.dumps(data))


def test_one_page_with_a_project_compiled_in(sample):
    html = web.build_html([sample], title="My Simulator")
    assert "/*__SIM_DATA__*/null" not in html and "/*__SIM_PROGRAMS__*/" not in html
    assert html.startswith("<title>My Simulator</title>") and "function sim_cycle()" in html
    plain = web.build_html()
    assert '"projects":[]' in plain and '"compiler":false' in plain


def test_package_runs_from_the_zip_the_page_loads(sample, tmp_path):
    """As under Pyodide: only the zip on the path, no compiler, project XML in, JSON out."""
    (tmp_path / "evcosim.zip").write_bytes(web.package_zip())
    assert web.package_zip() == web.package_zip()                       # same input, same bytes
    (tmp_path / "sample.xml").write_text(sample.xml, encoding="utf-8", newline="")
    script = ("import sys, json; sys.path.insert(0, 'evcosim.zip'); import evcosim.web as w; "
              "d = json.loads(w.compile_xml(open('sample.xml', encoding='utf-8', newline='').read(), 'sample.ucjp')); "
              "print(d['name'], len(d['blocks']), 'ctypes' in sys.modules)")
    out = subprocess.run([sys.executable, "-I", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.split()
    assert out == ["Sample_Chiller", str(len(web.compile_project(sample)["blocks"])), "False"]


def test_installable_site(tmp_path):
    pytest.importorskip("PIL")
    runtime = tmp_path / "pyodide"
    runtime.mkdir()
    for name in web.PYODIDE_FILES:
        (runtime / name).write_bytes(b"stand-in for " + name.encode())
    site = tmp_path / "site"
    made = web.build_pwa(site, name="Test Simulator", pyodide=runtime)
    assert made == [".nojekyll", "evcosim.zip", "icon-192.png", "icon-512.png", "index.html", "manifest.webmanifest", "sample.ucjp", "sw.js"]
    index = (site / "index.html").read_text(encoding="utf-8")
    assert index.startswith("<!doctype html>") and index.count("<title>") == 1 and "<title>Test Simulator</title>" in index
    assert 'rel="manifest"' in index and "serviceWorker" in index and '"compiler":true' in index and '"projects":[]' in index
    manifest = json.loads((site / "manifest.webmanifest").read_text())
    assert manifest["name"] == "Test Simulator" and manifest["start_url"] == "./" and manifest["display"] == "standalone"
    assert all((site / i["src"]).exists() for i in manifest["icons"])
    worker = (site / "sw.js").read_text()
    assert all(f"pyodide/{name}" in worker for name in web.PYODIDE_FILES) and "sample.ucjp" in worker and "evcosim.zip" in worker
    assert (site / "sample.ucjp").read_bytes() == demo.build().ucjp()
    with pytest.raises(FileNotFoundError):
        web.build_pwa(tmp_path / "bare")
