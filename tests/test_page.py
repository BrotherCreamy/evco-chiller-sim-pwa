"""The page itself, in a real browser. Needs node with Playwright; the app test also needs the
Pyodide files that are kept in docs/pyodide."""
import json
import os
import shutil
import subprocess

import pytest

from evcosim import Project, config, demo, web

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.join(os.path.dirname(HERE), "docs", "pyodide")


def browser(*args, expected=()):
    """Run page_check.js; 'expected' lists console messages the test provokes on purpose."""
    if not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode:
        pytest.skip("node with Playwright is not installed")
    r = subprocess.run(["node", os.path.join(HERE, "page_check.js"), *map(str, args)], capture_output=True, text=True, timeout=200)
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert "crash" not in out and not out.get("timeout"), out
    assert [e for e in out["errors"] if not any(x in e for x in expected)] == []
    return out


def test_page_with_a_project_compiled_in(sample, tmp_path):
    (tmp_path / "sim.html").write_text(web.build_html([sample]), encoding="utf-8")
    out = browser("page", tmp_path / "sim.html")
    assert out["loaded"] == ["Sample_Chiller", "Sample chiller", "Controller simulator: Sample_Chiller", True, True, True]
    assert out["running"] == [True, True, 1, False, 15]           # pump, compressor, state STARTING, (short trend), the linked setpoint
    assert out["tripped"][:2] == [False, True] and "Alarm_Any" in out["tripped"][2]
    assert out["setpoint"] == 152
    assert "Pump 2, pump and ball valve, enable input" not in out["devices"] and "Circuit 1, compressor, enable input" in out["devices"]
    assert set(out["devicesAfter"]) - set(out["devices"]) == {"Pump 2, pump and ball valve, enable input", "Circuit 2, compressor, enable input",
                                                               "Circuit 2, fan speed input"}
    assert "Pump 2: flow switch contact" in out["sources"] and "Circuit 2: HP switch" in out["sources"]
    assert out["modified"][:3] == [2, 2, True] and "Changed since it was kept" in out["modified"][3]


@pytest.mark.skipif(not os.path.exists(os.path.join(RUNTIME, "pyodide.asm.wasm")), reason="docs/pyodide is not there")
def test_installable_app_opens_and_saves_project_files(tmp_path):
    pytest.importorskip("PIL")
    site, work = tmp_path / "site", tmp_path / "work"
    work.mkdir()
    web.build_pwa(site, pyodide=RUNTIME)
    project = work / "My Project.ucjp"
    project.write_bytes(demo.build().ucjp())
    out = browser("app", site, work, project)
    assert out["welcome"] == [True, True, True]
    assert out["sample"] == ["sample.ucjp", "Sample_Chiller", "Sample chiller", 1, ""] and out["sampleRuns"] == [True, True]
    assert out["saved"][0] == "My Project.ucjp" and out["savedConfig"] == "two-pumps.json"
    assert out["configOpened"][0] == 2
    assert "could not be opened" in out["bad"][0] and out["bad"][1] == "Renamed <&> here"
    assert out["restored"] == ["My Project.ucjp", "Renamed <&> here", "Two pumps", ["Sample chiller", "Two pumps"], True]   # no compiler needed
    assert out["offline"][:2] == [False, "Sample_Chiller"]
    # what the page saved is a project file the rest of the package reads
    saved = Project(work / "saved.ucjp")
    original = Project(project)
    assert saved.name == "Renamed <&> here"
    stored = config.embedded(saved)
    assert stored["default"] == "Two pumps" and [c["layout"]["pumps"] for c in stored["configurations"]] == [1, 2]
    assert {i for i, e in saved.ents.items() if e.props != original.ents[i].props} == {original.root.id}
    assert json.loads((work / "saved.json").read_text())["name"] == "Two pumps"


@pytest.mark.skipif(not os.path.exists(os.path.join(RUNTIME, "pyodide.asm.wasm")), reason="docs/pyodide is not there")
def test_app_opens_project_files_from_github_commits(tmp_path):
    """GitHub's API is played by the test: two commits on main, each with its own project file."""
    pytest.importorskip("PIL")
    site, work = tmp_path / "site", tmp_path / "work"
    work.mkdir()
    web.build_pwa(site, pyodide=RUNTIME)
    (work / "a.ucjp").write_bytes(demo.build().ucjp())
    (work / "b.ucjp").write_bytes(demo.build(with_configuration=False).ucjp())
    out = browser("github", site, work, expected=("status of 401", "ERR_FAILED"))      # the wrong token, the outage
    assert "did not accept the token" in out["badToken"]
    repo, branches, branch, commits, projects, hmis = out["listed"]
    assert (repo, branches, branch) == ("someone/machine", ["main", "work"], "main")
    assert commits == ["2026-03-02 10:20  aaaaaaa  Second version  (latest)", "2026-03-01 09:00  bbbbbbb  First version"]
    assert projects == ["machine/Chiller V2.ucjp"] and hmis == ["none"]
    assert out["opened"] == ["Chiller V2.ucjp", "Sample_Chiller", "someone/machine @ aaaaaaa (main, 2026-03-02)",
                             "someone/machine @ aaaaaaa (main, 2026-03-02)", "Opened from commit aaaaaaa: Second version", 1]
    assert out["runs"] == [True, True]
    assert out["older"] == ["Chiller V1.ucjp", "someone/machine @ bbbbbbb (main, 2026-03-01)", 0]
    assert out["offline"] == ["Chiller V2.ucjp", "someone/machine @ aaaaaaa (main, 2026-03-02)"]
    assert out["blobFetches"] == 2                                       # each file fetched once, then kept
    assert out["restored"] == ["Chiller V2.ucjp", "someone/machine @ aaaaaaa (main, 2026-03-02)",
                               {"repo": "someone/machine", "token": "t0ken", "branch": "main"}]
    assert out["forgotten"] == ["", ""]
    assert out["auth"] == ["Bearer t0ken", "Bearer wrong"]             # the token goes to api.github.com and nowhere else is asked
    assert out["sawApi"][0] == "" and "/branches?per_page=100" in out["sawApi"]
