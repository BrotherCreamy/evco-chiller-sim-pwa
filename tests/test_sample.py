"""The sample program on the simulated plant: sequence, alarms, display, Modbus; and its two builds agree."""
import pytest

from evcosim import Controller, Rig, differ


def state(rig):
    return "".join(ch if rig.out(sig) else "-" for ch, sig in zip("PCF", ("pump", "comp1", "fault_lamp")))


def test_start_sequence(rig):
    rig.run(1)
    assert state(rig) == "P--"
    took = rig.run_until(lambda: rig.out("comp1"), timeout=60)
    assert took == pytest.approx(rig.ctl.get("P_PumpPreRun"), abs=1)
    assert rig.plant.flow and not rig.out("fault_lamp")


def test_compressor_runs_and_rests_for_the_minimum_time(rig):
    rig.plant.load_kw = 15
    spans, since, on = [], None, False
    for _ in range(6000):
        rig.step()
        if rig.out("comp1") != on:
            on = not on
            if since is not None:
                spans.append(rig.ctl.time - since)
            since = rig.ctl.time
    assert len(spans) > 4 and min(spans) >= rig.ctl.get("P_MinOnOff") - 1


def test_thermostat_switches_on_above_and_off_at_the_setpoint(rig):
    c = rig.ctl
    c.set_ai("AI_Supply", 16.9)
    c.step(3)
    assert c.get("Demand") == 0
    c.set_ai("AI_Supply", 17.0)                     # setpoint 15.0 + hysteresis 2.0
    c.step(3)
    assert c.get("Demand") == 1
    c.set_ai("AI_Supply", 15.1)
    c.step(3)
    assert c.get("Demand") == 1
    c.set_ai("AI_Supply", 15.0)
    c.step(3)
    assert c.get("Demand") == 0
    c.set_ai("AI_Supply", 30.0, fault=True)
    c.step(3)
    assert c.get("Demand") == 0


@pytest.mark.parametrize("fault", ["hp_fault", "lp_fault", "comp_fb_failed", "pump_failed"])
def test_fault_latches_until_reset(rig, fault):
    rig.run_until(lambda: rig.out("comp1"), timeout=60)
    getattr(rig.plant, fault)[0] = True
    rig.run_until(lambda: rig.out("fault_lamp"), timeout=15)
    rig.run(2)
    assert state(rig) == "--F"
    getattr(rig.plant, fault)[0] = False
    rig.run(10)
    assert state(rig) == "--F"                      # latched
    rig.ctl.write_coil(1, 1)                        # MB_AlarmReset
    rig.run(1)
    rig.ctl.write_coil(1, 0)
    rig.run_until(lambda: rig.out("comp1"), timeout=120)
    assert not rig.out("fault_lamp")


def test_remote_off_and_software_off(rig):
    rig.run_until(lambda: rig.out("comp1"), timeout=60)
    rig.plant.run_switch = False
    rig.run(40)
    assert state(rig) == "---"
    rig.plant.run_switch = True
    rig.ctl.write_coil(0, 0)                        # MB_UnitOn
    rig.run(60)
    assert state(rig) == "---"
    rig.ctl.write_coil(0, 1)
    rig.run_until(lambda: rig.out("comp1"), timeout=120)


def test_fan_speed_follows_pressure(rig):
    rig.run_until(lambda: rig.out("comp1"), timeout=60)
    rig.run(25)
    assert rig.ctl.get("Pressure") == pytest.approx(rig.plant.pressure[0], abs=30)
    assert 20 <= rig.ctl.ao(1) <= 100 and rig.plant.fan[0] == pytest.approx(rig.ctl.ao(1) / 100, abs=0.01)


def test_display_pages(rig):
    hmi = rig.hmi
    assert sorted(hmi.pages) == [1, 2] and hmi.check() == []
    rig.plant.tank_temp = 18.4
    rig.run(1)
    assert [w.text for w in hmi.page.widgets if w.entity_name == "AI_Supply"] == ["18.4"]
    hmi.enter("SP_Supply", 12.5)
    assert rig.ctl.eng("SP_Supply") == 12.5 and rig.ctl.read_register(1) == 125
    hmi.next()
    assert hmi.page.name == "Settings"
    hmi.press("down")
    hmi.press("enter")
    hmi.press("up")
    hmi.press("enter")
    assert rig.ctl.get("SP_Hyst") == 21
    for n in hmi.pages:
        hmi.goto(n)
        assert hmi.render().size == (128, 64)


def test_modbus_map_and_retained_values(rig):
    c = rig.ctl
    assert {n + 1: e.name for n, e in c.registers.items()} == {
        1: "AI_Supply", 2: "SP_Supply", 3: "SP_Hyst", 4: "P_PumpPreRun", 5: "P_MinOnOff", 6: "CompState", 7: "Pressure", 10: "K_Version"}
    assert {n + 1: e.name for n, e in c.coils.items()} == {
        1: "MB_UnitOn", 2: "MB_AlarmReset", 5: "Pump", 6: "Comp", 7: "Alarm_Flow", 8: "Alarm_Any"}
    c.write_register(1, 99)
    rig.run(120)
    seconds = c.get("RunSeconds_PumpComp")
    assert seconds[0] >= 118 and 0 < seconds[1] < seconds[0]
    c.power_on()
    assert c.get("SP_Supply") == 99 and c.get("RunSeconds_PumpComp") == seconds and c.get("Demand") == 0 and c.time == 0
    c.power_on(first=True)
    assert c.get("SP_Supply") == 150 and c.get("RunSeconds_PumpComp") == [0, 0]


def test_two_controllers_do_not_share_state(sample):
    a, b = Controller(sample), Controller(sample)
    a.set("SP_Supply", 70)
    assert b.get("SP_Supply") == 150


@pytest.mark.skipif(not differ.node(), reason="node is not installed")
def test_javascript_build_matches_the_c_build(sample):
    rig = Rig(sample)
    trace = differ.Trace(rig.ctl, every=3)
    p = rig.plant
    rig.run(200)
    for fault in ("hp_fault", "lp_fault", "comp_fb_failed", "pump_failed"):
        getattr(p, fault)[0] = True
        rig.run(20)
        getattr(p, fault)[0] = False
        rig.ctl.write_coil(1, 1)
        rig.run(1)
        rig.ctl.write_coil(1, 0)
        rig.run(80)
    p.supply_probe_fault = True
    rig.run(10)
    p.supply_probe_fault = False
    rig.hmi.enter("SP_Supply", 9.5)
    p.phase_ok = False
    rig.run(10)
    p.phase_ok = True
    rig.ctl.power_on()
    rig.run(150)
    assert trace.n > 6000 and trace.mismatches() == []


@pytest.mark.skipif(not differ.node(), reason="node is not installed")
def test_a_difference_between_the_builds_would_be_reported(sample, monkeypatch):
    from evcosim import jsgen
    source = jsgen.JsProgram.source
    monkeypatch.setattr(jsgen.JsProgram, "source", lambda self: source(self).replace("c_time >= c_minTime", "c_time > c_minTime"))
    rig = Rig(sample)
    trace = differ.Trace(rig.ctl, every=1)
    rig.run(120)
    found = trace.mismatches()
    assert found and found[0][1].endswith("CompStateMachine")


# ------------------------------------------------------------------ what C leaves undefined
def test_sample_program_stays_inside_its_arrays(sample):
    from evcosim import sanitize
    if not sanitize.available():
        pytest.skip("gcc is not installed")
    rig = Rig(sample)
    trace = differ.Trace(rig.ctl, every=1000)
    rig.run(120)
    rig.plant.hp_fault[0] = True
    rig.run(20)
    assert sanitize.findings(trace) == []


def test_a_write_outside_an_array_is_found(tmp_path):
    """A block that fills one element too many: the normal build runs it without complaint."""
    from evcosim import Controller, Project, demo, sanitize
    if not sanitize.available():
        pytest.skip("gcc is not installed")
    b = demo.Builder("Overrun", "EPK3DXP")
    n = b.var("VarPar", "P_Count", demo.BYTE, 3)
    fill = b.algo("Fill", demo.BYTE, "CJ_BYTE i;\nfor (i = 0; i < count; i++)\n  out[i] = i + 1;", [("count", demo.BYTE, n)], out_dim=2)
    b.var("VarVar", "Filled", demo.BYTE, 0, fill, dim=2)
    b.var("VarVar", "Neighbour", demo.BYTE, 0)
    path = tmp_path / "overrun.ucjp"
    path.write_bytes(b.ucjp())
    ctl = Controller(Project(path))
    trace = differ.Trace(ctl, every=1000)
    ctl.run(1)
    assert ctl.get("Filled") == [1, 2]
    found = sanitize.findings(trace)
    assert [(name.rsplit("/", 1)[-1], what.split(" (")[0]) for name, what in found] == [("Fill", "write of 1 byte(s) outside an array")]
    ctl.set("P_Count", 2)                    # inside the array: nothing to report
    quiet = Controller(Project(path))
    quiet.set("P_Count", 2)
    trace = differ.Trace(quiet, every=1000)
    quiet.run(1)
    assert sanitize.findings(trace) == []
