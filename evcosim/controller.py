"""A running controller: the compiled project plus time, I/O and Modbus access."""
import ctypes
import hashlib
import os
import shutil
import subprocess
import tempfile

from .codegen import Generator
from .project import ANALOG, IO_TYPES, VAR_TYPES, Project

HERE = os.path.dirname(os.path.abspath(__file__))


class _Analog(ctypes.Structure):
    _fields_ = [("Value", ctypes.c_int16), ("Error", ctypes.c_uint8)]


class _Sys(ctypes.Structure):
    _fields_ = [("cycle_ms", ctypes.c_uint32), ("sec_tic", ctypes.c_uint8), ("min_tic", ctypes.c_uint8),
                ("first_main", ctypes.c_uint8), ("overflow_errors", ctypes.c_uint32),
                ("divzero_errors", ctypes.c_uint32), ("lcd_backlight", ctypes.c_int32),
                ("modbus_address", ctypes.c_int32), ("modbus_baud", ctypes.c_int32),
                ("modbus_parity", ctypes.c_int32), ("modbus_stopbit", ctypes.c_int32),
                ("ip_address", ctypes.c_uint32), ("subnet_mask", ctypes.c_uint32), ("gateway", ctypes.c_uint32)]


_C = {1: ctypes.c_uint8, 2: ctypes.c_uint8, 5: ctypes.c_uint8, 8: ctypes.c_uint16, 9: ctypes.c_int16,
      10: _Analog, 13: ctypes.c_uint32, 14: ctypes.c_int32, 50: ctypes.c_uint32}


def cache_dir():
    d = os.environ.get("EVCOSIM_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "evcosim")
    os.makedirs(d, exist_ok=True)
    return d


def build(prj):
    """Compile the project (cached by content). Returns (library path, symbol table, order)."""
    gen = Generator(prj)
    src = gen.generate()
    with open(os.path.join(HERE, "runtime.h"), "rb") as f:
        key = hashlib.sha256(f.read() + src.encode()).hexdigest()[:20]
    lib = os.path.join(cache_dir(), f"prj_{key}.so")
    if not os.path.exists(lib):
        with tempfile.TemporaryDirectory() as tmp:
            c = os.path.join(tmp, "project.c")
            with open(c, "w", encoding="utf-8") as f:
                f.write(src)
            out = os.path.join(tmp, "project.so")
            cmd = [os.environ.get("CC", "gcc"), "-std=gnu11", "-O1", "-fPIC", "-shared", "-fwrapv",
                   "-fno-strict-aliasing", "-w", "-Wl,--no-undefined", "-I", HERE, c, "-o", out]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                keep = os.path.join(cache_dir(), f"failed_{key}.c")
                shutil.copy(c, keep)
                raise RuntimeError(f"the project's C code did not compile (source kept at {keep}):\n{r.stderr[:4000]}")
            shutil.copy(out, lib + ".tmp")
            os.replace(lib + ".tmp", lib)
    return lib, gen.symbols, gen.order


class Controller:
    """One simulated controller running one project.

    Values are the raw integers the program works with (15.0 degC is 150 where
    the variable has precision 1). Use eng()/set_eng() for scaled values.
    """

    def __init__(self, project, cycle_ms=100):
        self.project = project if isinstance(project, Project) else Project(project)
        lib, self._symbols, self.order = build(self.project)
        # a private copy of the library gives this instance its own state
        fd, self._libcopy = tempfile.mkstemp(suffix=".so", prefix="evcosim_")
        os.close(fd)
        shutil.copy(lib, self._libcopy)
        self._lib = ctypes.CDLL(self._libcopy)
        os.unlink(self._libcopy)
        self._lib.sim_reset.argtypes = [ctypes.c_int]
        self.sys = _Sys.in_dll(self._lib, "sim_sys")
        self.cycle_ms = int(cycle_ms)
        self._store = {}
        for bid, (sym, dtype, dim) in self._symbols.items():
            self._store[bid] = ((_C[dtype] * dim).in_dll(self._lib, sym), dtype, dim)
        prj = self.project
        self._io = {t: {e.int("port") + 1: e for e in prj.blocks(t)} for t in IO_TYPES}
        self._terminals = {}
        self.coils, self.registers = {}, {}
        for e in prj.blocks(*(VAR_TYPES + IO_TYPES)):
            lst, pos = e.int("list", -1), e.int("position", -1)
            if pos >= 0 and lst in (0, 1):
                (self.coils if lst == 0 else self.registers)[pos] = e
        self.power_on(first=True)

    # ------------------------------------------------------------------ time
    def power_on(self, first=False):
        """Power-up. Retained variables (VarPers, VarPar) keep their values unless first=True."""
        self.sys.cycle_ms = self.cycle_ms
        self._lib.sim_reset(0 if first else 1)
        self.time_ms = 0
        self.cycles = 0

    def step(self, cycles=1):
        """Run whole main cycles."""
        for _ in range(cycles):
            before = self.time_ms
            self.time_ms += self.cycle_ms
            self.sys.sec_tic = self.time_ms // 1000 != before // 1000
            self.sys.min_tic = self.time_ms // 60000 != before // 60000
            self.sys.first_main = self.cycles == 0
            self._lib.sim_cycle()
            self.cycles += 1

    def run(self, seconds):
        self.step(max(1, round(seconds * 1000 / self.cycle_ms)))

    @property
    def time(self):
        return self.time_ms / 1000.0

    # ------------------------------------------------------------------ values
    def _block(self, ref):
        return ref if hasattr(ref, "props") else self.project.find(ref)

    def get(self, ref):
        """Raw value of a block's output (list for arrays, (value, error) for analogue inputs)."""
        arr, dtype, dim = self._store[self._block(ref).id]
        vals = [(x.Value, x.Error) if dtype == ANALOG else int(x) for x in arr]
        return vals[0] if dim == 1 else vals

    def set(self, ref, value, index=None):
        """Write a raw value into a variable, as the HMI or Modbus would."""
        arr, dtype, dim = self._store[self._block(ref).id]
        items = list(enumerate(value)) if isinstance(value, (list, tuple)) and index is None and dtype != ANALOG \
            else [(index or 0, value)]
        for k, v in items:
            if dtype == ANALOG:
                val, err = v if isinstance(v, tuple) else (v, 0)
                arr[k].Value, arr[k].Error = int(val), int(err)
            else:
                arr[k] = int(v)

    def scale(self, ref):
        return 10 ** self._block(ref).int("precision")

    def eng(self, ref):
        """Value in engineering units (raw / 10^precision)."""
        b = self._block(ref)
        v = self.get(b)
        if isinstance(v, tuple):
            v = v[0]
        return v / self.scale(b)

    def set_eng(self, ref, value):
        b = self._block(ref)
        self.set(b, round(value * self.scale(b)))

    __getitem__ = get
    __setitem__ = set

    # ------------------------------------------------------------------ field I/O
    def _terminal(self, typ, ref):
        if isinstance(ref, int):
            try:
                return self._io[typ][ref]
            except KeyError:
                raise KeyError(f"the program does not use {typ} terminal {ref}") from None
        return self.project.find(ref, (typ,))

    def set_di(self, ref, on):
        """Drive a digital input, by terminal number (1 = DI1) or name."""
        self.set(self._terminal("DIn", ref), 1 if on else 0)

    def set_ai(self, ref, value=0.0, fault=False):
        """Drive an analogue input in the channel's units (degC for NTC, mA for 4-20 mA)."""
        b = self._terminal("AIn", ref)
        raw = 32767 if fault else round(value * self.scale(b))
        self.set(b, (raw, 1 if fault else 0))

    def do(self, ref):
        return bool(self.get(self._terminal("DOut", ref)))

    def ao(self, ref):
        """Analogue output in its engineering units."""
        return self.eng(self._terminal("AOut", ref))

    def terminals(self, typ):
        """{terminal number: name} for 'DIn', 'DOut', 'AIn' or 'AOut'."""
        if typ not in self._terminals:
            self._terminals[typ] = {n: e.name for n, e in sorted(self._io[typ].items())}
        return self._terminals[typ]

    # ------------------------------------------------------------------ Modbus
    # Addresses are the project's 0-based positions; the client's 000001 / 400001
    # numbering is position + 1.
    def read_coil(self, pos):
        return int(bool(self._mb_raw(self.coils[pos])))

    def write_coil(self, pos, on):
        self.set(self.coils[pos], 1 if on else 0)

    def _mb_raw(self, e):
        v = self.get(e)
        return v[0] if isinstance(v, (tuple, list)) else v

    def read_register(self, pos):
        """One holding register. 32-bit tags take two registers, low word first."""
        if pos in self.registers:
            return self._mb_raw(self.registers[pos]) & 0xFFFF
        e = self.registers.get(pos - 1)
        if e is not None and e.dtype in (13, 14, 50):
            return (self._mb_raw(e) >> 16) & 0xFFFF
        raise KeyError(f"no holding register at position {pos}")

    def write_register(self, pos, value):
        if pos in self.registers:
            e = self.registers[pos]
            if e.dtype in (13, 14, 50):
                value = (self._mb_raw(e) & 0xFFFF0000) | (value & 0xFFFF)
            elif e.dtype == 9 and value > 0x7FFF:
                value -= 0x10000
            self.set(e, value)
            return
        e = self.registers.get(pos - 1)
        if e is not None and e.dtype in (13, 14, 50):
            self.set(e, (self._mb_raw(e) & 0xFFFF) | ((value & 0xFFFF) << 16))
            return
        raise KeyError(f"no holding register at position {pos}")
