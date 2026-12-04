"""Simulation configurations: what the machine is built from and how it is wired to the controller.

A configuration is a small JSON document:

    {"format": "evcosim-config", "version": 2, "name": "2 circuits, 1 pump",
     "controller": "EPK4DHQ",                                   # optional
     "layout":  {"circuits": 2, "compressors_per_circuit": 1, "pumps": 1,
                 "flow_switch_per_pump": false, "options": ["return_temp", "pressure", ...]},
     "links":   {"circuits": "P_Circuits", "pumps": {"parameter": "P_Pumps", "offset": -1},
                 "setpoint": "SP_Supply", "hysteresis": "SP_Hyst"},
     "plant":   {"load_kw": 20, "comp_kw": 40, ...},            # the plant's numbers, not its state
     "wiring":  {"di": {"3": "flow"}, "ai": {"1": "supply_temp"},
                 "do": {"pump": 2}, "ao": {"fan_speed_c1": 1}}}

"layout" is the physical configuration; the devices that exist follow from it
(plant.SIGNALS). In "wiring" every input names its source: a controller input
terminal names a plant signal, a plant device input names a controller output
terminal. Wiring for a device the layout does not have is kept and ignored, so
changing the layout back restores it. "links" names the program's own variables
that go with the layout.

Configurations travel in three ways: as .json files, inside the simulator page,
and inside the project file itself, as a block of text in the project's
description (Project properties in UNI-PRO), so that opening a project brings
its configurations with it:

    [evcosim]{"default": "2 circuits, 1 pump", "configurations": [{...}, {...}]}[/evcosim]
"""
import dataclasses
import json
import os
import re
from html import escape, unescape

from . import ucjp
from .plant import OPTIONS, SIGNALS, Plant, Rig, Wiring

FORMAT, VERSION = "evcosim-config", 2
# Plant fields that describe how the plant is built (everything else is state or a fault; the
# number of pumps and the flow switch arrangement belong to the layout)
PLANT_SETTINGS = ("load_kw", "comp_kw", "water_kg", "flow_kg_s",
                  "valve_travel_s", "flow_switch_trip", "supply_min", "tank_temp", "press_idle",
                  "press_run_no_fan", "press_run_full_fan", "press_tau_s", "hp_trip", "hp_reset", "press_range",
                  "water_press_supply", "water_press_return", "water_press_range", "txvalve_temp")
LINKS = ("circuits", "compressors_per_circuit", "pumps", "flow_switch_per_pump", "setpoint", "hysteresis")
DEFAULT_LAYOUT = {"circuits": 1, "compressors_per_circuit": 1, "pumps": 1, "flow_switch_per_pump": False,
                  "options": [k for k, _ in OPTIONS if k != "enable_relay"]}
# Controller hardware: terminals fitted, from UNI-PRO's hardware configuration
HARDWARE = {
    "EPK4DHQ": {"name": "C-Pro 3 Node Kilo+ LCD", "di": 13, "do": 11, "ai": 10, "ao": 6, "ethernet": True},
    "EPK3DXP": {"name": "C-Pro 3 Kilo+ LCD 512K", "di": 9, "do": 9, "ai": 9, "ao": 6, "ethernet": False},
}
PROPERTY = "PrjDescription"                 # where a project file keeps its configurations
_BLOCK = re.compile(r"\s*\[evcosim\](.*?)\[/evcosim\]", re.S)


def layout(values=None):
    """A complete, valid layout from a partial one."""
    out = dict(DEFAULT_LAYOUT, **(values or {}))
    out["circuits"] = min(2, max(1, int(out["circuits"])))
    out["pumps"] = min(2, max(1, int(out["pumps"])))
    out["compressors_per_circuit"] = 1          # the plant model has one compressor per circuit
    out["flow_switch_per_pump"] = bool(out["flow_switch_per_pump"])
    known = [k for k, _ in OPTIONS]
    out["options"] = [k for k in known if k in out["options"]]
    return out


def present(lay):
    """The plant's signals that exist in a layout, as rows of plant.SIGNALS."""
    lay = layout(lay)
    have = set(lay["options"])
    if lay["circuits"] > 1:
        have.add("circuit2")
    if lay["pumps"] > 1:
        have.add("pump2")
    if not lay["flow_switch_per_pump"]:
        have.add("shared_flow")
    else:
        have.add("per_pump_flow")
        if lay["pumps"] > 1:
            have.add("per_pump_flow2")
    return [row for row in SIGNALS if row[4] is None or all(w in have for w in row[4].split("+"))]


def make(name, wiring, plant=None):
    """A configuration document from a Wiring and a Plant."""
    plant = plant or Plant()
    lay = layout(dict(wiring.layout, pumps=plant.pumps, flow_switch_per_pump=plant.separate_flow_switches))
    doc = {
        "format": FORMAT, "version": VERSION, "name": name,
        "layout": lay, "links": dict(wiring.links),
        "plant": {k: (list(v) if isinstance(v, tuple) else v)
                  for k, v in dataclasses.asdict(plant).items() if k in PLANT_SETTINGS},
        "wiring": {"di": {str(t): s for t, s in sorted(wiring.di.items())},
                   "ai": {str(t): s for t, s in sorted(wiring.ai.items())},
                   "do": dict(wiring.do), "ao": dict(wiring.ao)},
    }
    if wiring.controller:
        doc["controller"] = wiring.controller
    return doc


def check(config):
    if not isinstance(config, dict) or config.get("format") != FORMAT:
        raise ValueError("not an evcosim configuration")
    if config.get("version") == 1:
        return upgrade(config)
    if config.get("version") != VERSION:
        raise ValueError(f"configuration version {config.get('version')} is not supported")
    return config


def upgrade(old):
    """A version 1 configuration in today's form. Version 1 had no links: which program
    variables go with the layout has to be chosen again."""
    plant = dict(old.get("plant", {}))
    lay = layout({"circuits": old.get("machine", {}).get("circuits", 1), "pumps": plant.pop("pumps", 1),
                  "flow_switch_per_pump": plant.pop("separate_flow_switches", False)})
    new = {"format": FORMAT, "version": VERSION, "name": old.get("name", ""), "layout": lay, "links": {},
           "plant": plant, "wiring": old.get("wiring", {})}
    if old.get("controller"):
        new["controller"] = old["controller"]
    return new


def parts(config):
    """(Wiring, Plant) described by a configuration."""
    config = check(config)
    w = config.get("wiring", {})
    lay = layout(config.get("layout"))
    wiring = Wiring(name=config.get("name", ""), layout=lay, links=dict(config.get("links", {})),
                    controller=config.get("controller", ""),
                    di={int(t): s for t, s in w.get("di", {}).items()},
                    ai={int(t): s for t, s in w.get("ai", {}).items()},
                    do=dict(w.get("do", {})), ao=dict(w.get("ao", {})))
    unknown = set(config.get("plant", {})) - set(PLANT_SETTINGS)
    if unknown:
        raise ValueError(f"unknown plant settings: {sorted(unknown)}")
    plant = Plant(pumps=lay["pumps"], separate_flow_switches=lay["flow_switch_per_pump"],
                  **{k: (tuple(v) if isinstance(v, list) else v) for k, v in config.get("plant", {}).items()})
    return wiring, plant


def rig(project, config, cycle_ms=100):
    """A Rig for a project set up as a configuration says. If the configuration names a
    controller, the project must be for it."""
    r = Rig(project, config, cycle_ms=cycle_ms)
    code = r.ctl.project.controller_code
    if r.wiring.controller and code and r.wiring.controller != code:
        raise ValueError(f"configuration {r.wiring.name!r} is for {r.wiring.controller}, the project is for {code}")
    return r


def of(rig_, name):
    """The configuration a Rig is running now."""
    return make(name, rig_.wiring, rig_.plant)


def load(path):
    with open(path, encoding="utf-8") as f:
        return check(json.load(f))


def save(config, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(check(config), f, indent=2)
        f.write("\n")


def folder(path):
    """Every configuration saved as a .json file in a folder, by file name."""
    out = []
    if path and os.path.isdir(path):
        for name in sorted(os.listdir(path)):
            if name.endswith(".json"):
                out.append(load(os.path.join(path, name)))
    return out


# ---------------------------------------------------------------- configurations kept in the project file
def _description(source):
    """The project's description text, from a Project or from decoded project XML."""
    if isinstance(source, str):
        return unescape(ucjp.project_property(source, PROPERTY) or "")
    return source.root.get(PROPERTY, "") or ""


def embedded(source):
    """{"default": name, "configurations": [...]} kept in a project (a Project or its XML text),
    or None if it keeps none."""
    m = _BLOCK.search(_description(source))
    if not m:
        return None
    try:
        block = json.loads(m.group(1))
        configs = [check(c) for c in block.get("configurations", [])]
    except (ValueError, AttributeError) as e:
        raise ValueError(f"the configurations stored in the project cannot be read: {e}") from None
    names = [c.get("name") for c in configs]
    default = block.get("default") if block.get("default") in names else (names[0] if names else None)
    return {"default": default, "configurations": configs}


def stored(project, name=None):
    """One configuration kept in a project file: the named one, or its default."""
    block = embedded(project)
    if not block or not block["configurations"]:
        raise ValueError(f"{os.path.basename(project.file) or 'the project'} keeps no configuration: "
                         "give one, or store one in the project file")
    want = name or block["default"]
    for c in block["configurations"]:
        if c.get("name") == want:
            return c
    raise KeyError(f"no configuration named {want!r} in the project; it has "
                   + ", ".join(repr(c.get("name")) for c in block["configurations"]))


def embed(xml, configurations, default=None):
    """Project XML (text) with these configurations stored in its description. Whatever else the
    description says is kept; an empty list removes the block."""
    if ucjp.project_property(xml, PROPERTY) is None:
        raise ValueError(f"the project has no {PROPERTY} property to keep configurations in")
    text = _BLOCK.sub("", _description(xml)).rstrip()
    configurations = [check(c) for c in configurations]
    if configurations:
        names = [c.get("name") for c in configurations]
        block = {"default": default if default in names else names[0], "configurations": configurations}
        text += ("\r\n" if text else "") + "[evcosim]" + json.dumps(block, separators=(",", ":")) + "[/evcosim]"
    return ucjp.set_project_property(xml, PROPERTY, escape(text, quote=False), raw=True)
