"""A small sample project, written for this simulator: one compressor, one pump.

    python -m evcosim.demo demo.ucjp

It is not a UNI-PRO export. It is project XML in the dialect this package reads
(entities, typed property bags, ports and links), built by the few lines of
Builder below, around a simple chiller program of our own. It exists so that
the simulator can be tried, and tested, without anyone's real project file.
Whether UNI-PRO itself would open the result is not known and not the point.

The program: a remote switch enables the unit; the pump runs; after a pre-run
with flow proven the compressor follows a thermostat on the supply water, with
a minimum on and off time; HP, LP, flow and contactor-feedback faults latch and
stop it until reset; the fan speed follows the condensing pressure.
"""
import json
import sys
from html import escape

from . import ucjp

BIT, BYTE, WORD, SHORT, ANALOG, DWORD, LONG = 1, 2, 8, 9, 10, 13, 14
_KIND = {"VarPar": 15120, "VarPers": 15130, "VarVar": 15136, "VarFix": 15146, "AIn": 15152, "DIn": 15154,
         "DOut": 15155, "AOut": 15153}


class Block:
    def __init__(self, builder, eid, typ, props):
        self.b, self.id, self.type, self.props = builder, eid, typ, props
        self.ins, self.out = {}, None        # input name -> port id; output port id

    @property
    def name(self):
        return self.props["name"]


class Builder:
    """Writes project XML: blocks, their ports, and the links between them."""

    def __init__(self, name, controller, description=""):
        self.next_id = 1000
        self.entities = []                   # (type, id, father, props, tail)
        self.links = {}                      # ValIn id -> ValOut id
        self.shown = {}                      # page entity id -> ids of the blocks its widgets show
        self.subidx = {}
        self.root = self._entity("Page", 0, {"name": "MasterPage", "PrjName": name, "PrjCRNCode": controller,
                                             "PrjDescription": description, "PrjChangeLog": ""})

    def _entity(self, typ, father, props):
        self.next_id += 1
        self.entities.append([typ, self.next_id, father, props])
        return self.next_id

    def _block(self, typ, name, dtype, **props):
        n = self.subidx[typ] = self.subidx.get(typ, 0) + 1
        base = {"name": name, "type": dtype, "array": 1, "order": 0, "precision": 0, "list": -1, "position": -1,
                "subidx": n, "description": ""}
        base.update(props)
        return Block(self, self._entity(typ, self.root, base), typ, base)

    def _in(self, block, name, dtype, dim=1, source=None):
        pid = self._entity("ValIn", block.id, {"name": name, "internalName": name, "dataType": dtype, "dim": dim})
        block.ins[name] = pid
        if source is not None:
            self.links[pid] = source.out
        return pid

    def _out(self, block, dtype, dim=1):
        block.out = self._entity("ValOut", block.id, {"name": "out", "internalName": "out", "dataType": dtype, "dim": dim})

    def connect(self, block, name, source):
        """Link an input after the fact (a feedback path: the source is defined later)."""
        self.links[block.ins[name]] = source.out

    # ---------------------------------------------------------------- kinds of block
    def var(self, kind, name, dtype, value=0, source=None, dim=1, **props):
        """kind: VarVar (working), VarPers / VarPar (retained), VarFix (constant)."""
        b = self._block(kind, name, dtype, value=value, array=dim, **props)
        self._in(b, "in", dtype, dim, source)
        self._out(b, dtype, dim)
        return b

    def din(self, terminal, name, **props):
        b = self._block("DIn", name, BIT, port=terminal - 1, **props)
        self._out(b, BIT)
        return b

    def ain(self, terminal, name, precision=1, **props):
        b = self._block("AIn", name, ANALOG, port=terminal - 1, precision=precision, **props)
        self._out(b, ANALOG)
        return b

    def dout(self, terminal, name, source, **props):
        b = self._block("DOut", name, BIT, port=terminal - 1, **props)
        self._in(b, "in", BIT, 1, source)
        return b

    def aout(self, terminal, name, source, precision=2, **props):
        b = self._block("AOut", name, WORD, port=terminal - 1, precision=precision, **props)
        self._in(b, "in", WORD, 1, source)
        return b

    def algo(self, name, out, code, ins, out_dim=1):
        """ins: [(parameter name, type, source block or None, dim)]; dim may be left out."""
        b = self._block("Algo", name, out, algo=code.strip("\n").replace("\n", "\r\n"))
        for item in ins:
            pname, dtype, source = item[:3]
            self._in(b, pname, dtype, item[3] if len(item) > 3 else 1, source)
        self._out(b, out, out_dim)
        return b

    def timer(self, name, enable, clear, maximum=65535):
        """A seconds counter that runs while 'enable' is 1 and is zeroed while 'clear' is 1."""
        b = self._block("Timer", name, WORD, direction=1, max=maximum)
        self._in(b, "enable", BIT, 1, enable)
        self._in(b, "reset", BIT)
        self._in(b, "clear", BIT, 1, clear)
        self._out(b, WORD)
        return b

    def page(self, number, name, previous, following, widgets):
        """widgets: ("text", left, top, width, text[, large]) or
        ("var", left, top, width, block, decimals[, focus index, min, max][, large]) or
        ("combo", left, top, width, block, {value: text})."""
        rows = []
        for n, w in enumerate(widgets):
            kind, left, top, width = w[:4]
            common = f'Name="{kind}{n}" Left="{left}" Top="{top}" Width="{width}" '
            if kind == "text":
                large = len(w) > 5 and w[5]
                rows.append(f'<text {common}Height="{24 if large else 8}" Align="0" Fontsize="{74 if large else 64}" Mode="0" Eng="{escape(w[4])}"></text>')
                continue
            block = w[4]
            bind = f'EntityName="{block.name}" Type="{block.props["type"]}" Idx="{_KIND[block.type]}" Subidx="{block.props["subidx"]}" '
            if kind == "var":
                decimals = w[5]
                focus, lo, hi = (w[6], w[7], w[8]) if len(w) > 8 else (0, -32768, 32767)
                large = len(w) in (7, 10) and w[-1] is True
                rows.append(f'<var {common}Height="{24 if large else 8}" {bind}Decimals="{decimals}" Min="{lo}" Max="{hi}" Align="2" '
                            f'Fontsize="{74 if large else 64}" Mode="0" Edit="{1 if focus else 0}" Focusindex="{focus}"></var>')
            else:
                opts = "".join(f'<textcombo Index="{k}" Eng="{escape(v)}"></textcombo>' for k, v in w[5].items())
                rows.append(f'<combo {common}Height="8" {bind}Min="0" Max="{max(w[5])}" Align="0" Fontsize="64" Mode="0" Edit="0" Focusindex="0">{opts}</combo>')
        source = (f'<?xml version="1.0"?>\n<page Name="{name}" Id="{number}" Previous="{previous}" Next="{following}" TimeoutPageId="1">\n'
                  + "\n".join(rows) + "\n</page>")
        page = self._entity("PgEIML", self.root, {"name": f"Page{number}", "pgname": name, "pgnumber": number, "source": source})
        self.shown[page] = [w[4].id for w in widgets if w[0] != "text"]

    # ---------------------------------------------------------------- output
    def xml(self):
        feeds = {}
        for pin, pout in self.links.items():
            feeds.setdefault(pout, []).append(pin)
        out = ['<?xml version="1.0"?>\r\n<!--evcosim sample project-->\r\n<PROJECT>\r\n']
        for typ, eid, father, props in self.entities:
            keys = sorted(props, key=str.lower) if typ == "Page" else list(props)
            bag = "".join(f"<{k}><type>CJ_STRING</type>" + (f"<value>{escape(str(props[k]), quote=False)}</value>" if str(props[k]) != "" else "<value/>") + f"</{k}>"
                          for k in keys)
            tail = ""
            if typ == "ValIn":
                tail = f"<ValOutPtr>{self.links.get(eid, 0)}</ValOutPtr>\r\n"
            elif typ == "ValOut":
                tail = "<ValInPtrs>" + "".join(f"<ID>{i}</ID>" for i in feeds.get(eid, [])) + "</ValInPtrs>\r\n"
            elif typ == "PgEIML":
                tail = "<Entities>" + "".join(f"<ID>{i}</ID>" for i in self.shown.get(eid, [])) + "</Entities>\r\n"
            out.append(f"<{typ}>\r\n<ID>{eid}</ID>\r\n<FATHER>{father}</FATHER>\r\n<PropCnt>{bag}</PropCnt>\r\n{tail}</{typ}>\r\n")
        out.append("</PROJECT>\r\n")
        return "".join(out)

    def ucjp(self):
        return ucjp.pack(("﻿" + self.xml()).encode("utf-8"))


CONFIGURATION = {
    "format": "evcosim-config", "version": 2, "name": "Sample chiller", "controller": "EPK3DXP",
    "layout": {"circuits": 1, "compressors_per_circuit": 1, "pumps": 1, "flow_switch_per_pump": False,
               "options": ["return_temp", "pressure", "fan_speed"]},
    "links": {"circuits": "P_Circuits", "pumps": "P_Pumps", "setpoint": "SP_Supply", "hysteresis": "SP_Hyst"},
    "plant": {"load_kw": 20, "valve_travel_s": 5},
    "wiring": {"di": {"1": "run", "2": "phase_ok", "3": "flow", "4": "comp1_fb", "5": "hp_ok_c1", "6": "lp_ok_c1"},
               "ai": {"1": "supply_temp", "2": "return_temp", "3": "pressure_c1"},
               "do": {"pump": 1, "comp1": 2, "fan": 3, "fault_lamp": 4}, "ao": {"fan_speed_c1": 1}},
}


def build(with_configuration=True):
    """The sample project as a Builder (use .xml() or .ucjp())."""
    description = "Sample project for the simulator."
    if with_configuration:
        description += "\r\n[evcosim]" + json.dumps({"default": CONFIGURATION["name"], "configurations": [CONFIGURATION]},
                                                    separators=(",", ":")) + "[/evcosim]"
    b = Builder("Sample_Chiller", "EPK3DXP", description)
    # ---- field inputs
    run = b.din(1, "DI_Run", description="DI1. Remote on/off switch.")
    phase = b.din(2, "DI_Phase", description="DI2. Phase relay, closed = supply healthy.")
    flow = b.din(3, "DI_Flow", description="DI3. Flow switch.")
    fb = b.din(4, "DI_CompFb", description="DI4. Compressor contactor feedback.")
    hp = b.din(5, "DI_HP", description="DI5. HP switch, closed = healthy.")
    lp = b.din(6, "DI_LP", description="DI6. LP switch, closed = healthy.")
    supply = b.ain(1, "AI_Supply", list=1, position=0, logUM="degC", description="AI1. Supply water NTC. Register 1.")
    b.ain(2, "AI_Return", logUM="degC", description="AI2. Return water NTC.")
    pressure_ma = b.ain(3, "AI_Pressure", precision=2, description="AI3. Condensing pressure, 4-20 mA.")
    # ---- settings
    sp = b.var("VarPers", "SP_Supply", SHORT, 150, precision=1, list=1, position=1, min=50, max=300, logUM="degC",
               description="Supply water setpoint, degC x0.1. Register 2.")
    hyst = b.var("VarPers", "SP_Hyst", SHORT, 20, precision=1, list=1, position=2, min=5, max=100,
                 description="Hysteresis, K x0.1: on at setpoint + hysteresis, off at setpoint. Register 3.")
    pre_run = b.var("VarPar", "P_PumpPreRun", WORD, 20, list=1, position=3, min=0, max=600,
                    description="Seconds the pump runs before the compressor may start. Register 4.")
    min_time = b.var("VarPar", "P_MinOnOff", WORD, 30, list=1, position=4, min=5, max=600,
                     description="Compressor minimum on time and minimum off time, s. Register 5.")
    span = b.var("VarPar", "P_PressureSpan", WORD, 5000, min=0, max=10000, description="Pressure at 20 mA, kPa.")
    b.var("VarPar", "P_Circuits", BYTE, 1, min=1, max=1, description="Number of circuits (this program has one).")
    b.var("VarPar", "P_Pumps", BYTE, 1, min=1, max=1, description="Number of pumps (this program has one).")
    unit_on = b.var("VarPers", "MB_UnitOn", BIT, 1, list=0, position=0, description="Software on/off. Coil 1.")
    reset = b.var("VarVar", "MB_AlarmReset", BIT, 0, list=0, position=1, description="Write 1 to reset alarms. Coil 2.")
    b.var("VarFix", "K_Version", WORD, 100, precision=2, list=1, position=9, description="Program version. Register 10.")
    # ---- alarms (latched; the previous value comes back in through 'prev')
    pressure_sw = b.algo("Group_Pressure", BIT, "out[0] = !hp;\nout[1] = !lp;", [("hp", BIT, hp), ("lp", BIT, lp)], out_dim=2)
    alarms = b.algo("Alarms_Pressure", BIT, """
CJ_BYTE i;
for (i = 0; i < 2; i++)
{
  if (reset && !open[i])
    out[i] = 0;
  else
    out[i] = (open[i] || prev[i]) ? 1 : 0;
}
""", [("open", BIT, pressure_sw, 2), ("prev", BIT, None, 2), ("reset", BIT, reset)], out_dim=2)
    alarm_bits = b.var("VarVar", "Alarm_Pressure", BIT, 0, alarms, dim=2, description="[0] HP alarm, [1] LP alarm.")
    b.connect(alarms, "prev", alarm_bits)
    pump_var = b.var("VarVar", "Pump", BIT, 0, list=0, position=4, description="Pump command. Coil 5.")
    not_pump = b.algo("NOT_Pump", BIT, "return !in1;", [("in1", BIT, pump_var)])
    pump_time = b.timer("T_PumpRun", pump_var, not_pump, maximum=9999)
    flow_alarm = b.algo("Alarm_FlowLatch", BIT, """
#define PROVING_TIME 5   /* s for the flow switch to make after the pump starts */
CJ_BIT rc = prev;
if (reset)
  rc = 0;
if (pump && !flow && time >= PROVING_TIME)
  rc = 1;
return rc;
""", [("pump", BIT, pump_var), ("flow", BIT, flow), ("time", WORD, pump_time), ("prev", BIT, None), ("reset", BIT, reset)])
    flow_alarm_var = b.var("VarVar", "Alarm_Flow", BIT, 0, flow_alarm, list=0, position=6, description="No flow with the pump running. Coil 7.")
    b.connect(flow_alarm, "prev", flow_alarm_var)
    comp_var = b.var("VarVar", "Comp", BIT, 0, list=0, position=5, description="Compressor command. Coil 6.")
    fb_alarm = b.algo("Alarm_FeedbackLatch", BIT, """
/* count seconds of 'commanded but no feedback'; 3 in a row latches the alarm */
CJ_BYTE count = prev >> 1;
CJ_BIT alarm = prev & 1;
if (reset)
  alarm = 0;
if (comp && !feedback)
{
  if (CJ_GetSecondTic() && count < 100)
    count++;
}
else
  count = 0;
if (count >= 3)
  alarm = 1;
return (CJ_BYTE)((count << 1) | alarm);
""", [("comp", BIT, comp_var), ("feedback", BIT, fb), ("prev", BYTE, None), ("reset", BIT, reset)])
    fb_state = b.var("VarVar", "FeedbackWatch", BYTE, 0, fb_alarm)
    b.connect(fb_alarm, "prev", fb_state)
    fault = b.algo("Fault", BIT, "return pressure[0] || pressure[1] || flow || (feedback & 1) || !phase;",
                   [("pressure", BIT, alarm_bits, 2), ("flow", BIT, flow_alarm_var), ("feedback", BYTE, fb_state), ("phase", BIT, phase)])
    fault_var = b.var("VarVar", "Alarm_Any", BIT, 0, fault, list=0, position=7, description="Any alarm. Coil 8.")
    # ---- unit, pump, thermostat
    enable = b.algo("Enable", BIT, "return run && software && !fault;", [("run", BIT, run), ("software", BIT, unit_on), ("fault", BIT, fault_var)])
    b.connect(pump_var, "in", enable)
    demand = b.algo("Thermostat", BIT, """
#define OFF 0
#define ON  1
CJ_BIT rc = prev;
if (temp.Error)
  return OFF;
if (temp.Value >= set + hysteresis)
  rc = ON;
else if (temp.Value <= set)
  rc = OFF;
return rc;
""", [("temp", ANALOG, supply), ("set", SHORT, sp), ("hysteresis", SHORT, hyst), ("prev", BIT, None)])
    demand_var = b.var("VarVar", "Demand", BIT, 0, demand)
    b.connect(demand, "prev", demand_var)
    want = b.algo("Want", BIT, "return enable && demand && flow && time >= preRun;",
                  [("enable", BIT, enable), ("demand", BIT, demand_var), ("flow", BIT, flow), ("time", WORD, pump_time), ("preRun", WORD, pre_run)])
    # ---- compressor state machine with minimum on and off times; out[0] = state, out[1] = seconds in it
    machine = b.algo("CompStateMachine", WORD, """
#define S_READY    0
#define S_STARTING 1    /* running, minimum on time not yet over */
#define S_RUNNING  2
#define S_RESTING  3    /* off, minimum off time not yet over */
CJ_WORD s = prev[0], time = prev[1];
CJ_WORD was = s;
if (CJ_GetSecondTic() && time < 65535)
  time++;
switch (s)
{
  case S_READY:
    if (want) s = S_STARTING;
    break;
  case S_STARTING:
    if (fault) s = S_RESTING;
    else if (time >= minTime) s = S_RUNNING;
    break;
  case S_RUNNING:
    if (!want) s = S_RESTING;
    break;
  default:
    if (time >= minTime) s = S_READY;
    break;
}
if (s != was)
  time = 0;
out[0] = s;
out[1] = time;
""", [("want", BIT, want), ("fault", BIT, fault_var), ("minTime", WORD, min_time), ("prev", WORD, None, 2)], out_dim=2)
    machine_var = b.var("VarVar", "CompMachine", WORD, 0, machine, dim=2, description="[0] state, [1] seconds in that state.")
    b.connect(machine, "prev", machine_var)
    state = b.algo("CompState_Get", BYTE, "return (CJ_BYTE)in[0];", [("in", WORD, machine_var, 2)])
    state_var = b.var("VarVar", "CompState", BYTE, 0, state, list=1, position=5,
                      description="0 ready, 1 starting, 2 running, 3 resting. Register 6.")
    comp = b.algo("CompOn", BIT, "return state == 1 || state == 2;", [("state", BYTE, state_var)])
    b.connect(comp_var, "in", comp)
    # ---- pressure and fan
    kpa = b.algo("Pressure_kPa", WORD, """
CJ_LONG v;
if (in.Error)
  return 0;
v = ((CJ_LONG)in.Value - 400) * span / 1600;     /* 4.00 mA .. 20.00 mA */
if (v < 0)
  v = 0;
return (CJ_WORD)v;
""", [("in", ANALOG, pressure_ma), ("span", WORD, span)])
    kpa_var = b.var("VarVar", "Pressure", WORD, 0, kpa, list=1, position=6, logUM="kPa", description="Condensing pressure, kPa. Register 7.")
    fan_speed = b.algo("FanSpeed", WORD, """
#define P_MIN 1200    /* kPa: fan at 20 % */
#define P_MAX 2000    /* kPa: fan at 100 % */
CJ_LONG rc;
if (!run)
  return 0;
if (pressure <= P_MIN)
  return 2000;
if (pressure >= P_MAX)
  return 10000;
rc = 2000 + (CJ_LONG)(pressure - P_MIN) * 8000 / (P_MAX - P_MIN);
return (CJ_WORD)rc;
""", [("run", BIT, comp_var), ("pressure", WORD, kpa_var)])
    # ---- run hours (seconds here), as an array
    running = b.algo("Group_Running", BIT, "out[0] = pump;\nout[1] = comp;", [("pump", BIT, pump_var), ("comp", BIT, comp_var)], out_dim=2)
    hours = b.algo("RunSeconds", DWORD, """
CJ_BYTE i;
for (i = 0; i < 2; i++)
{
  out[i] = prev[i];
  if (CJ_GetSecondTic() && run[i])
    out[i]++;
}
""", [("run", BIT, running, 2), ("prev", DWORD, None, 2)], out_dim=2)
    hours_var = b.var("VarPers", "RunSeconds_PumpComp", DWORD, 0, hours, dim=2, description="[0] pump, [1] compressor: seconds run.")
    b.connect(hours, "prev", hours_var)
    # ---- field outputs
    b.dout(1, "DO_Pump", pump_var, description="DO1. Pump.")
    b.dout(2, "DO_Comp", comp_var, description="DO2. Compressor.")
    b.dout(3, "DO_Fan", comp_var, description="DO3. Condenser fan enable.")
    b.dout(4, "DO_Fault", fault_var, description="DO4. Fault lamp.")
    b.aout(1, "AO_FanSpeed", fan_speed, logUM="%", description="AO1. Fan speed, % x0.01.")
    # ---- display
    b.page(1, "Home", 2, 2, [
        ("text", 0, 0, 60, "Supply"), ("var", 0, 10, 50, supply, 1, True), ("text", 52, 26, 12, "°C"),
        ("text", 68, 0, 60, "Setpoint"), ("var", 68, 10, 48, sp, 1, 1, 5.0, 30.0, True), ("text", 116, 26, 12, "°C"),
        ("text", 0, 40, 60, "Compressor"), ("combo", 68, 40, 60, state_var, {0: "READY", 1: "STARTING", 2: "RUNNING", 3: "RESTING"}),
        ("text", 0, 52, 60, "Alarm"), ("combo", 68, 52, 60, fault_var, {0: "none", 1: "ACTIVE"})])
    b.page(2, "Settings", 1, 1, [
        ("text", 0, 0, 128, "Settings"),
        ("text", 0, 14, 80, "Hysteresis K"), ("var", 84, 14, 40, hyst, 1, 1, 0.5, 10.0),
        ("text", 0, 26, 80, "Pump pre-run s"), ("var", 84, 26, 40, pre_run, 0, 2, 0, 600),
        ("text", 0, 38, 80, "Min on/off s"), ("var", 84, 38, 40, min_time, 0, 3, 5, 600),
        ("text", 0, 50, 80, "Pressure kPa"), ("var", 84, 50, 40, kpa_var, 0)])
    return b


def main(argv=None):
    path = (argv or sys.argv[1:] or ["demo.ucjp"])[0]
    with open(path, "wb") as f:
        f.write(build().ucjp())
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
