# Controller simulator for EVCO UNI-PRO 3 projects

Runs a UNI-PRO 3 project (`.ucjp`) without the controller: the project's own
algorithm code, its display pages, terminals and Modbus map, wired to a small
simulated chiller plant. There are two ways to use it:

- **In the browser.** `docs/` is an installable web app (PWA). Open a `.ucjp`
  from your disk and it runs; open a Coolmay HMI project (`.tpf`) and its
  screens work against the same controller. Nothing is uploaded: the files are
  read in the page. It works offline once installed.
- **From Python**, for automated tests of a program (`Rig`, below).

A small sample project comes with it (`evcosim/demo.py`, "Try the sample
project" in the app), so it can be tried without a project of your own.

## The app

```
python3 -m evcosim.web --pwa docs --pyodide <folder of the pyodide npm package>
```

writes the site into `docs/`; GitHub Pages serves that folder as it is. `docs/pyodide`
is [Pyodide](https://pyodide.org) (MPL-2.0), unmodified; without `--pyodide` the copy
already there is kept.

What happens when a project is opened: the page unpacks the file, then runs this
Python package under Pyodide to read it (blocks, links, pages, Modbus map) and to
translate each block's C to JavaScript (`evcosim/cjs.py`). The result is cached in the
browser, so the last project and panel come back when the app is opened again.

| In the page | |
|---|---|
| Project bar | Open and save the PLC project (EVCO UNI-PRO 3 `.ucjp` only); its file name, project name and PLC model can be changed and are written back on save. |
| Open from GitHub | The project files as they are in a commit: choose repository, branch and commit. Read-only, through GitHub's API. For a private repository give a fine-grained personal access token with read-only Contents permission for that repository; it is kept in the browser and sent only to api.github.com. What has been fetched stays available offline. |
| Configuration bar | The machine's physical configuration and wiring. Kept in the project file, or opened and saved as `.json`. |
| PLC | Display with working keys; every terminal with its state. Click a digital input, or type into an analogue input, to force it. |
| Plant | Pumps with ball valves, flow switches, one or two refrigerant circuits. Click a device to fail it; drag the heat load. |
| HMI | The Coolmay HMI project's screens, drawn from its file, reading and writing the PLC's Modbus map. |
| Trends, alarms, Modbus, variables | Live. |

### Configurations

A configuration says what the machine is built from and how it is wired:

- **Layout**: circuits, pumps, one shared flow switch or one per pump, and which
  optional devices are fitted. The devices you can wire follow from it.
- **Wiring**: every input names what feeds it. A controller input names a plant
  signal; a plant device's input names a controller output.
- **Program links**: which of the program's own variables hold the number of
  circuits and pumps (they are written when the configuration is applied) and
  where the setpoint and hysteresis are (for the trend).
- **Plant numbers**: capacity, water content, flow, pressures.

"Keep in project" stores the configuration with the project, and "Save project" writes
it into the project file: a block of text, `[evcosim]{...}[/evcosim]`, in the project's
description (Project properties in UNI-PRO). Opening the file brings its configurations
back. Whether UNI-PRO keeps that text through its own open and save has to be checked on
a real installation; a configuration can always be kept as a `.json` file instead.

## From Python

```
pip install -r requirements.txt          # pytest, pillow
python3 -m pytest
```

Needs Python 3.9+ and gcc; the browser tests also need node with Playwright.

```python
from evcosim import Rig

rig = Rig("my project.ucjp")             # the configuration stored in the file; or Rig(path, "name") / Rig(path, document)
rig.run_until(lambda: rig.out("comp1"), timeout=200)
rig.plant.hp_fault[0] = True             # open the HP switch of circuit 1
rig.run(10)
assert not rig.out("comp1")

rig.ctl.write_register(1, 120)           # Modbus holding register 400002
rig.hmi.enter("SP_Supply", 12.5)         # an operator edit on the display
rig.hmi.render().save("page.png")
```

Here the project's C is compiled with gcc. `evcosim.differ` runs the same inputs through
the JavaScript build and compares every variable, which is how the translator is checked.

| | |
|---|---|
| `evcosim/ucjp.py` | the `.ucjp` container (read and write) and the project's own properties |
| `evcosim/project.py` | entity model: blocks, ports, links |
| `evcosim/codegen.py`, `runtime.h` | the project as one C file, and a stand-in for the controller runtime |
| `evcosim/cjs.py`, `jsgen.py` | the project's C translated to JavaScript, and the project as one JavaScript program |
| `evcosim/controller.py` | a running controller: cycles, I/O, Modbus access |
| `evcosim/plant.py`, `config.py` | the plant model, `Rig`, configurations |
| `evcosim/hmi.py` | the controller's display pages and keys |
| `evcosim/coolmay.py` | a Coolmay HMI project (`.tpf`): screens, objects, addresses |
| `evcosim/web.py`, `web_template.html` | the browser simulator |
| `evcosim/differ.py` | C build against JavaScript build |
| `evcosim/sanitize.py` | the project's C under the compiler's sanitizers: writes outside an array, undefined arithmetic |
| `evcosim/demo.py` | the sample project |

## What is assumed

The project file gives the blocks, their code, the links, the pages and the Modbus map.
These things are not in it and are modelled; treat results that depend on them with care.

1. **Execution order.** UNI-PRO works it out when it generates code. Here blocks are grouped
   by their `order` property and sorted by data flow within a group, so a signal can arrive
   one cycle earlier or later than on the controller.
2. **Timer blocks.** Seconds; up timers count while enabled and restart on a rising `reset`;
   down timers load while `reset` is 1. See `runtime.h`.
3. **Probe-fault limits** (`CJ_AI_MIN_RESERVED` / `CJ_AI_MAX_RESERVED`) are placeholders.
4. **Cycle time** is 100 ms; second and minute tics come from simulated time.
5. **The display's keys and letter shapes**: a generic 5 x 7 font, not the controller's.
6. **The plant** is a generic lumped model with placeholder numbers.
7. **The HMI**: font sizes, numeric entry, option lists and momentary buttons are modelled;
   3x and 4x addresses read the same table.

The C that is translated is the dialect such projects use: fixed-width integers, `CJ_ANALOG`,
one-dimensional arrays, object-like `#define`, `if` / `for` / `while` / `switch`, a forward
`goto`. Anything else (pointers, function-like macros, floating point) stops with the name of
the block rather than being guessed at.
