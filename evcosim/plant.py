"""A small chiller plant for the controller to act on, and the wiring between them.

The plant is deliberately simple and generic: one water loop with a heat load,
one or two pumps each behind a slow ball valve, one shared flow switch or one
per pump, and one or two refrigerant circuits with a condensing pressure that
the fans pull down. Its numbers are placeholders; change them per test. The
browser simulator (web_template.html) mirrors this file.

Which of those devices exist, and which controller terminal each of their
signals is wired to, is a configuration (config.py).
"""
from dataclasses import dataclass, field

WATER_CP = 4.186  # kJ/(kg K)
BOILING = 100.0   # degC: the loop water cannot get hotter than this

# What a plant can be built from. Each signal is one electrical point of a device:
#   kind 'di' / 'ai'  an output of the plant that a controller input can read
#   kind 'do' / 'ao'  an input of the plant that a controller output can drive
# 'when' says which layouts have the device (see config.present).
SIGNALS = (
    # signal, kind, device, point, when
    ("run", "di", "Unit", "remote on/off switch", None),
    ("phase_ok", "di", "Unit", "phase relay, OK contact", None),
    ("fault_lamp", "do", "Unit", "fault lamp", None),
    ("enable_relay", "do", "Unit", "enable relay", "enable_relay"),
    ("pump", "do", "Pump 1", "pump and ball valve, enable input", None),
    ("pump2", "do", "Pump 2", "pump and ball valve, enable input", "pump2"),
    ("flow", "di", "Flow switch", "contact", "shared_flow"),
    ("flow", "di", "Pump 1", "flow switch contact", "per_pump_flow"),
    ("flow2", "di", "Pump 2", "flow switch contact", "per_pump_flow2"),
    ("supply_temp", "ai", "Water loop", "supply NTC", None),
    ("return_temp", "ai", "Water loop", "return NTC", "return_temp"),
    ("supply_water_press", "ai", "Water loop", "supply pressure transducer", "water_pressure"),
    ("return_water_press", "ai", "Water loop", "return pressure transducer", "water_pressure"),
    ("bypass_valve", "ao", "Water loop", "bypass valve, position input", "bypass_valve"),
    ("comp1", "do", "Circuit 1", "compressor, enable input", None),
    ("comp1_fb", "di", "Circuit 1", "compressor contactor feedback", None),
    ("hp_ok_c1", "di", "Circuit 1", "HP switch", None),
    ("lp_ok_c1", "di", "Circuit 1", "LP switch", None),
    ("pressure_c1", "ai", "Circuit 1", "pressure transducer", "pressure"),
    ("txvalve_temp_c1", "ai", "Circuit 1", "TX valve NTC", "txvalve_temp"),
    ("fan_speed_c1", "ao", "Circuit 1", "fan speed input", "fan_speed"),
    ("comp2", "do", "Circuit 2", "compressor, enable input", "circuit2"),
    ("comp2_fb", "di", "Circuit 2", "compressor contactor feedback", "circuit2"),
    ("hp_ok_c2", "di", "Circuit 2", "HP switch", "circuit2"),
    ("lp_ok_c2", "di", "Circuit 2", "LP switch", "circuit2"),
    ("pressure_c2", "ai", "Circuit 2", "pressure transducer", "circuit2+pressure"),
    ("fan_speed_c2", "ao", "Circuit 2", "fan speed input", "circuit2+fan_speed"),
    ("fan", "do", "Condenser fans", "enable input", None),
)
# devices a layout may leave out (layout["options"] lists the ones that are fitted)
OPTIONS = (("return_temp", "Return NTC"), ("pressure", "Refrigerant pressure transducers"),
           ("txvalve_temp", "TX valve NTC"), ("fan_speed", "Fan speed control"),
           ("water_pressure", "Water pressure transducers"), ("bypass_valve", "Bypass valve"),
           ("enable_relay", "Enable relay"))


@dataclass
class Wiring:
    """What the machine is built from and how it is wired to the controller.

    layout: {"circuits": 1 or 2, "compressors_per_circuit": 1, "pumps": 1 or 2,
             "flow_switch_per_pump": bool, "options": [...]}
    Every input names the one output that feeds it: di / ai map a controller input terminal
    (1-based) to a plant signal; do / ao map a plant device's input to the controller output
    terminal that drives it.
    links: which of the program's own variables go with the layout, so that the program can be
    set up to match: {"circuits": "name" or {"parameter": "name", "offset": -1}, "pumps": ...,
    "compressors_per_circuit": ..., "flow_switch_per_pump": ..., "setpoint": "name", "hysteresis": "name"}
    """
    name: str
    layout: dict
    di: dict = field(default_factory=dict)
    do: dict = field(default_factory=dict)
    ai: dict = field(default_factory=dict)
    ao: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    controller: str = ""                # hardware code of the controller this wiring is for, if it matters

    @property
    def circuits(self):
        return int(self.layout.get("circuits", 1))


LINKED = ("circuits", "compressors_per_circuit", "pumps", "flow_switch_per_pump")


def program_settings(wiring, plant):
    """{variable name: raw value} that sets the program up for this machine, through the wiring's links."""
    want = {"circuits": wiring.circuits, "compressors_per_circuit": int(wiring.layout.get("compressors_per_circuit", 1)),
            "pumps": plant.pumps, "flow_switch_per_pump": int(plant.separate_flow_switches)}
    out = {}
    for key in LINKED:
        link = wiring.links.get(key)
        if not link:
            continue
        name, offset = (link, 0) if isinstance(link, str) else (link["parameter"], int(link.get("offset", 0)))
        out[name] = want[key] + offset
    return out


@dataclass
class Plant:
    circuits: int = 1
    # ---- water loop
    load_kw: float = 20.0               # heat put into the loop by the process
    comp_kw: float = 40.0               # cooling capacity of one compressor
    water_kg: float = 300.0             # water in the loop
    flow_kg_s: float = 2.0              # flow of one pump with its valve fully open
    pumps: int = 1                      # 1 or 2 (duty / standby)
    separate_flow_switches: bool = False  # False: one switch on the common pipe; True: one per pump
    valve_travel_s: float = 30.0        # ball valve on each pump's output: time to open or close fully
    flow_switch_trip: float = 0.3       # a flow switch makes at this fraction of one pump's flow
    supply_min: float = -5.0            # degC, coldest water the evaporator can produce
    tank_temp: float = 20.0             # degC, bulk loop temperature (= return water)
    # ---- refrigerant side (kPa)
    press_idle: float = 900.0           # condensing pressure with the compressor off
    press_run_no_fan: float = 2800.0    # where it settles running with no fan
    press_run_full_fan: float = 1500.0  # where it settles running with full fan
    press_tau_s: float = 20.0
    hp_trip: float = 2600.0
    hp_reset: float = 2000.0
    press_range: tuple = (0.0, 5000.0)  # transducer range at 4 and 20 mA
    water_press_supply: float = 300.0
    water_press_return: float = 150.0
    water_press_range: tuple = (0.0, 5000.0)
    txvalve_temp: float = 5.0
    # ---- operator and faults (set these from a test)
    run_switch: bool = True
    phase_ok: bool = True
    pump_failed: list = field(default_factory=lambda: [False, False])   # pump commanded but moves no water
    valve_stuck: list = field(default_factory=lambda: [False, False])   # ball valve stays where it is
    comp_fb_failed: list = field(default_factory=lambda: [False, False])
    lp_fault: list = field(default_factory=lambda: [False, False])
    hp_fault: list = field(default_factory=lambda: [False, False])   # forces the HP switch open
    supply_probe_fault: bool = False
    # ---- state driven by the controller's outputs
    pump_on: list = field(default_factory=lambda: [False, False])
    valve: list = field(default_factory=lambda: [0.0, 0.0])          # 0 closed .. 1 open
    comp_on: list = field(default_factory=lambda: [False, False])
    fan: list = field(default_factory=lambda: [0.0, 0.0])            # 0..1 per circuit
    pressure: list = field(default_factory=lambda: [900.0, 900.0])
    hp_ok: list = field(default_factory=lambda: [True, True])
    time: float = 0.0

    def branch_flow(self, n):
        """kg/s through pump n's branch. Flow is taken as proportional to valve opening."""
        if n >= self.pumps or not self.pump_on[n] or self.pump_failed[n]:
            return 0.0
        return self.flow_kg_s * self.valve[n]

    @property
    def flow_rate(self):
        return sum(self.branch_flow(n) for n in range(self.pumps))

    def flow_switch(self, n=0):
        """State of flow switch n: the shared one (n = 0) or the one on pump n's branch."""
        made = self.flow_switch_trip * self.flow_kg_s
        if self.separate_flow_switches:
            return self.branch_flow(n) >= made and made > 0
        return self.flow_rate >= made and made > 0

    @property
    def flow(self):
        """True when there is enough water moving to make a flow switch."""
        return self.flow_rate >= self.flow_switch_trip * self.flow_kg_s > 0

    @property
    def cooling_kw(self):
        """Heat actually taken out of the water: compressor capacity, limited by how cold the water can get."""
        m = self.flow_rate
        if m <= 0:
            return 0.0
        capacity = sum(self.comp_kw for c in range(self.circuits) if self.comp_on[c])
        return min(capacity, m * WATER_CP * max(0.0, self.tank_temp - self.supply_min))

    @property
    def supply_temp(self):
        m = self.flow_rate
        if m <= 0:
            return self.tank_temp
        return self.tank_temp - self.cooling_kw / (m * WATER_CP)

    @property
    def return_temp(self):
        return self.tank_temp

    @property
    def boiling(self):
        return self.tank_temp >= BOILING

    def update(self, dt):
        for n in range(2):
            if not self.valve_stuck[n] and self.valve_travel_s > 0:
                step = dt / self.valve_travel_s
                self.valve[n] = min(1.0, self.valve[n] + step) if self.pump_on[n] else max(0.0, self.valve[n] - step)
            elif not self.valve_stuck[n]:
                self.valve[n] = 1.0 if self.pump_on[n] else 0.0
        self.tank_temp = min(BOILING, self.tank_temp + (self.load_kw - self.cooling_kw) * dt / (self.water_kg * WATER_CP))
        for c in range(self.circuits):
            if self.comp_on[c]:
                target = self.press_run_no_fan + (self.press_run_full_fan - self.press_run_no_fan) * self.fan[c]
            else:
                target = self.press_idle
            self.pressure[c] += (target - self.pressure[c]) * min(1.0, dt / self.press_tau_s)
            if self.pressure[c] >= self.hp_trip:
                self.hp_ok[c] = False
            elif self.pressure[c] <= self.hp_reset:
                self.hp_ok[c] = True
        self.time += dt


def _ma(value, rng):
    lo, hi = rng
    return 4.0 + 16.0 * (min(max(value, lo), hi) - lo) / (hi - lo)


class Rig:
    """A controller wired to a plant: the thing a test drives."""

    def __init__(self, project, config=None, plant=None, cycle_ms=100, settings=True):
        """config: a Wiring, a configuration document, the name of one of the configurations
        stored in the project file, or None for the project file's default one.
        plant: the plant to use instead of the one the configuration describes.
        settings=False leaves the program's own parameter values alone, as after a download to
        a new controller, instead of setting them through the configuration's links."""
        from . import config as cfg
        from .controller import Controller
        from .hmi import Hmi
        self.ctl = Controller(project, cycle_ms=cycle_ms)
        described = None
        if isinstance(config, Wiring):
            self.wiring = config
        else:
            if not isinstance(config, dict):
                config = cfg.stored(self.ctl.project, config)
            self.wiring, described = cfg.parts(config)
        self.plant = plant or described or Plant()
        self.plant.circuits = self.wiring.circuits
        self.hmi = Hmi(self.ctl)
        for name, raw in program_settings(self.wiring, self.plant).items() if settings else ():
            self.ctl.set(name, raw)
        self.history = []
        self.record = False

    # ------------------------------------------------------------------ wiring
    def _write_inputs(self):
        p, w, c = self.plant, self.wiring, self.ctl
        sig = {"run": p.run_switch, "phase_ok": p.phase_ok, "flow": p.flow_switch(0), "flow2": p.flow_switch(1)}
        for n in range(2):
            sig[f"comp{n + 1}_fb"] = p.comp_on[n] and not p.comp_fb_failed[n]
            sig[f"hp_ok_c{n + 1}"] = p.hp_ok[n] and not p.hp_fault[n]
            sig[f"lp_ok_c{n + 1}"] = not p.lp_fault[n]
        used = c.terminals("DIn")
        for term, name in w.di.items():
            if term in used:
                c.set_di(term, sig[name])
        ana = {"supply_temp": p.supply_temp, "return_temp": p.return_temp, "txvalve_temp_c1": p.txvalve_temp,
               "pressure_c1": _ma(p.pressure[0], p.press_range), "pressure_c2": _ma(p.pressure[1], p.press_range),
               "supply_water_press": _ma(p.water_press_supply, p.water_press_range),
               "return_water_press": _ma(p.water_press_return, p.water_press_range)}
        used = c.terminals("AIn")
        for term, name in w.ai.items():
            if term in used:
                c.set_ai(term, ana[name], fault=(name == "supply_temp" and p.supply_probe_fault))

    def out(self, signal):
        """State of a named output signal (see the machine's Wiring.do)."""
        term = self.wiring.do.get(signal)
        return self.ctl.do(term) if term in self.ctl.terminals("DOut") else False

    def _read_outputs(self):
        p, w, c = self.plant, self.wiring, self.ctl
        p.pump_on[0] = self.out("pump")
        p.pump_on[1] = p.pumps > 1 and self.out("pump2")
        fan_do = self.out("fan") if "fan" in w.do else False
        for n in range(w.circuits):
            p.comp_on[n] = self.out(f"comp{n + 1}")
            speed = c.ao(w.ao[f"fan_speed_c{n + 1}"]) / 100.0 if w.ao.get(f"fan_speed_c{n + 1}") in c.terminals("AOut") else 1.0
            p.fan[n] = min(1.0, max(0.0, speed)) if fan_do else 0.0

    # ------------------------------------------------------------------ time
    def step(self):
        dt = self.ctl.cycle_ms / 1000.0
        self._write_inputs()
        self.ctl.step()
        self._read_outputs()
        self.plant.update(dt)
        if self.record:
            self.history.append(self.snapshot())

    def run(self, seconds):
        for _ in range(max(1, round(seconds * 1000 / self.ctl.cycle_ms))):
            self.step()

    def run_until(self, condition, timeout):
        """Run until condition() is true; returns the seconds it took, or raises on timeout."""
        start = self.ctl.time
        while not condition():
            if self.ctl.time - start >= timeout:
                raise TimeoutError(f"condition not met within {timeout} s (t = {self.ctl.time:.1f} s)")
            self.step()
        return self.ctl.time - start

    def snapshot(self):
        p = self.plant
        s = {"t": round(self.ctl.time, 3), "supply": round(p.supply_temp, 2), "tank": round(p.tank_temp, 2),
             "p1": round(p.pressure[0]), "p2": round(p.pressure[1])}
        s.update({name: self.out(name) for name in self.wiring.do})
        return s
