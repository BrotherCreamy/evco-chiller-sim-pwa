"""Configurations: the layout and what follows from it, files, and the copy kept in a project file."""
import json

import pytest

from evcosim import Plant, Project, Rig, config, demo, ucjp


def signals(lay):
    return {(s, kind) for s, kind, *_ in config.present(lay)}


def test_layout_is_completed_and_kept_in_range():
    lay = config.layout({"circuits": 5, "pumps": 0, "options": ["bypass_valve", "nonsense", "pressure"]})
    assert (lay["circuits"], lay["pumps"], lay["compressors_per_circuit"], lay["flow_switch_per_pump"]) == (2, 1, 1, False)
    assert lay["options"] == ["pressure", "bypass_valve"]
    assert "enable_relay" not in config.layout()["options"] and "return_temp" in config.layout()["options"]


def test_devices_follow_from_the_layout():
    one = signals({"circuits": 1, "pumps": 1, "options": []})
    assert one == {("run", "di"), ("phase_ok", "di"), ("fault_lamp", "do"), ("pump", "do"), ("flow", "di"), ("supply_temp", "ai"),
                   ("comp1", "do"), ("comp1_fb", "di"), ("hp_ok_c1", "di"), ("lp_ok_c1", "di"), ("fan", "do")}
    two = signals({"circuits": 2, "pumps": 2, "flow_switch_per_pump": True, "options": ["pressure", "fan_speed"]})
    assert two - one == {("pump2", "do"), ("flow2", "di"), ("comp2", "do"), ("comp2_fb", "di"), ("hp_ok_c2", "di"), ("lp_ok_c2", "di"),
                         ("pressure_c1", "ai"), ("pressure_c2", "ai"), ("fan_speed_c1", "ao"), ("fan_speed_c2", "ao")}
    shared = signals({"pumps": 2, "flow_switch_per_pump": False, "options": []})
    assert ("flow2", "di") not in shared and ("pump2", "do") in shared
    labels = [(device, point) for s, _, device, point, _ in config.present({"pumps": 2, "flow_switch_per_pump": True}) if s == "flow"]
    assert labels == [("Pump 1", "flow switch contact")]            # the same signal, named for where it sits


def test_document_round_trip(sample, tmp_path):
    rig = Rig(sample)
    doc = config.of(rig, "Mine")
    assert doc["layout"]["pumps"] == 1 and doc["links"]["setpoint"] == "SP_Supply" and "pumps" not in doc["plant"]
    rig.plant.load_kw, rig.plant.pumps = 33, 2
    rig.wiring.di[7] = "flow2"
    config.save(config.of(rig, "Mine"), tmp_path / "mine.json")
    again = config.rig(sample, config.load(tmp_path / "mine.json"))
    assert (again.plant.load_kw, again.plant.pumps, again.wiring.di[7], again.wiring.layout["pumps"]) == (33, 2, "flow2", 2)
    assert config.folder(tmp_path)[0]["name"] == "Mine"
    assert json.loads((tmp_path / "mine.json").read_text())["version"] == 2


def test_links_set_the_program_up(sample):
    doc = json.loads(json.dumps(demo.CONFIGURATION))
    doc["links"]["pumps"] = {"parameter": "P_Pumps", "offset": -1}          # a program that counts from 0
    doc["links"]["circuits"] = "SP_Hyst"                                     # any variable will do
    rig = Rig(sample, doc)
    assert (rig.ctl.get("P_Pumps"), rig.ctl.get("SP_Hyst")) == (0, 1)
    untouched = Rig(sample, doc, settings=False)
    assert (untouched.ctl.get("P_Pumps"), untouched.ctl.get("SP_Hyst")) == (1, 20)
    assert Rig(sample, doc, plant=Plant(pumps=2)).ctl.get("P_Pumps") == 1    # the plant given decides


def test_version_1_documents_are_upgraded():
    old = {"format": "evcosim-config", "version": 1, "name": "Old", "controller": "EPK4DHQ",
           "machine": {"circuits": 2, "comps_per_circuit": 1}, "plant": {"load_kw": 5, "pumps": 2, "separate_flow_switches": True},
           "wiring": {"di": {"3": "flow"}, "do": {"pump": 1}}}
    new = config.check(old)
    assert new["version"] == 2 and new["links"] == {} and new["plant"] == {"load_kw": 5}
    assert (new["layout"]["circuits"], new["layout"]["pumps"], new["layout"]["flow_switch_per_pump"]) == (2, 2, True)
    wiring, plant = config.parts(old)
    assert (wiring.circuits, plant.pumps, plant.separate_flow_switches, wiring.di, wiring.do) == (2, 2, True, {3: "flow"}, {"pump": 1})


def test_bad_documents_are_refused(sample):
    with pytest.raises(ValueError, match="not an evcosim configuration"):
        config.check({"name": "x"})
    with pytest.raises(ValueError, match="version 9"):
        config.check({"format": "evcosim-config", "version": 9})
    with pytest.raises(ValueError, match="unknown plant settings"):
        config.parts(dict(demo.CONFIGURATION, plant={"nonsense": 1}))
    with pytest.raises(ValueError, match="is for EPK4DHQ"):
        config.rig(sample, dict(demo.CONFIGURATION, controller="EPK4DHQ"))


def test_project_file_carries_its_configurations(sample, tmp_path):
    stored = config.embedded(sample)
    assert stored == {"default": "Sample chiller", "configurations": [demo.CONFIGURATION]}
    assert Rig(sample).wiring.name == "Sample chiller" and config.stored(sample)["name"] == "Sample chiller"
    with pytest.raises(KeyError, match="no configuration named 'Other'"):
        config.stored(sample, "Other")
    # add one, with awkward characters, make it the default, and read the file back
    other = dict(demo.CONFIGURATION, name='Two pumps <&> "test"', layout=dict(demo.CONFIGURATION["layout"], pumps=2))
    text = config.embed(sample.xml, [demo.CONFIGURATION, other], other["name"])
    ucjp.write_xml(text, tmp_path / "two.ucjp")
    again = Project(tmp_path / "two.ucjp")
    assert config.embedded(again) == {"default": other["name"], "configurations": [demo.CONFIGURATION, other]}
    assert Rig(again).plant.pumps == 2
    assert again.root.get("PrjDescription").startswith("Sample project for the simulator.\r\n[evcosim]")     # the rest is kept
    assert {i for i, e in again.ents.items() if e.props != sample.ents[i].props} == {sample.root.id}
    # and take them out again
    bare = config.embed(text, [])
    assert config.embedded(bare) is None and ucjp.project_property(bare, "PrjDescription") == "Sample project for the simulator."


def test_project_without_configurations(tmp_path):
    path = tmp_path / "bare.ucjp"
    path.write_bytes(demo.build(with_configuration=False).ucjp())
    prj = Project(path)
    assert config.embedded(prj) is None
    with pytest.raises(ValueError, match="keeps no configuration"):
        Rig(prj)
    assert Rig(prj, demo.CONFIGURATION).wiring.circuits == 1
    broken = ucjp.set_project_property(prj.xml, "PrjDescription", "[evcosim]{not json[/evcosim]")
    with pytest.raises(ValueError, match="cannot be read"):
        config.embedded(broken)
