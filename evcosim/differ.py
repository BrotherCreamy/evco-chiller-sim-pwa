"""Check the JavaScript build of a project against the compiled C build.

Attach a Trace to a running native Controller, drive it however you like (a
Rig scenario, key presses, Modbus writes), then ask for the mismatches: the
same inputs are replayed into the JavaScript program under node, and the two
memories are compared block by block at the sampled cycles.

    trace = differ.Trace(rig.ctl)
    rig.run(600)
    assert trace.mismatches() == []
"""
import ctypes
import json
import os
import shutil
import subprocess
import tempfile

from .jsgen import SIZE, JsProgram
from .project import ANALOG

NODE = """
const fs = require("fs");
const job = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const ex = new Function(fs.readFileSync(job.source, "utf8"))();
const dv = new DataView(ex.memory.buffer), SIZE = job.size;
const blocks = job.blocks.map(([d, m], i) => ({ d, m, p: ex.sim_ptr(i) }));
function set(i, k, v, err) {
  const b = blocks[i], p = b.p + k * SIZE[b.d];
  switch (b.d) { case 8: dv.setUint16(p, v, true); break; case 9: dv.setInt16(p, v, true); break;
    case 13: case 50: dv.setUint32(p, v >>> 0, true); break; case 14: dv.setInt32(p, v, true); break;
    case 10: dv.setInt16(p, v, true); dv.setUint8(p + 2, err); break; default: dv.setUint8(p, v); }
}
let timeMs = 0, cycles = 0;
function reset(keep) { dv.setUint32(0, job.cycle_ms, true); ex.sim_reset(keep); timeMs = 0; cycles = 0; }
function dump() {
  const parts = [];
  for (const b of blocks) { const n = SIZE[b.d] * b.m, u = new Uint8Array(ex.memory.buffer, b.p, n).slice();
    if (b.d === 10) for (let k = 0; k < b.m; k++) u[4 * k + 3] = 0;
    parts.push(Buffer.from(u)); }
  return Buffer.concat(parts);
}
reset(0);
for (const [i, k, v, err] of job.initial) set(i, k, v, err);
const out = fs.openSync(job.output, "w"), wanted = new Set(job.samples);
let e = 0;
for (let n = 0; n < job.cycles; n++) {
  while (e < job.events.length && job.events[e][0] === n) { const ev = job.events[e++];
    if (ev[1] === "reset") reset(ev[2]); else set(ev[1], ev[2], ev[3], ev[4]); }
  const before = timeMs; timeMs += job.cycle_ms;
  dv.setUint8(4, Math.floor(timeMs / 1000) !== Math.floor(before / 1000) ? 1 : 0);
  dv.setUint8(5, Math.floor(timeMs / 60000) !== Math.floor(before / 60000) ? 1 : 0);
  dv.setUint8(6, cycles === 0 ? 1 : 0);
  ex.sim_cycle(); cycles++;
  if (wanted.has(n)) fs.writeSync(out, dump());
}
fs.closeSync(out);
"""


def node():
    return shutil.which("node")


class Trace:
    """Records what is done to a native Controller from now on."""

    def __init__(self, ctl, every=10, first=50):
        self.ctl, self.every, self.first = ctl, every, first
        self.ids = list(ctl._symbols)
        self.index = {bid: n for n, bid in enumerate(self.ids)}
        self.events, self.samples, self.dumps = [], [], []
        self.n = 0
        self.initial = []
        for bid in self.ids:
            arr, dtype, dim = ctl._store[bid]
            for k in range(dim):
                v = arr[k]
                val, err = (v.Value, v.Error) if dtype == ANALOG else (int(v), 0)
                if val or err:
                    self.initial.append([self.index[bid], k, val, err])
        set_, power_on, step = ctl.set, ctl.power_on, ctl.step

        def traced_set(ref, value, index=None):
            set_(ref, value, index)
            bid = ctl._block(ref).id
            arr, dtype, dim = ctl._store[bid]
            ks = range(dim) if isinstance(value, (list, tuple)) and index is None and dtype != ANALOG else [index or 0]
            for k in ks:       # what is now stored, which is the value after C's own conversion
                v = arr[k]
                val, err = (v.Value, v.Error) if dtype == ANALOG else (int(v), 0)
                self.events.append([self.n, self.index[bid], k, val, err])

        def traced_power_on(first=False):
            power_on(first)
            self.events.append([self.n, "reset", 0 if first else 1])

        def traced_step(cycles=1):
            for _ in range(cycles):
                step(1)
                if self.n < self.first or self.n % self.every == 0:
                    self.samples.append(self.n)
                    self.dumps.append(self._dump())
                self.n += 1

        ctl.set, ctl.power_on, ctl.step = traced_set, traced_power_on, traced_step
        ctl.__setitem__ = traced_set

    def _dump(self):
        parts = []
        for bid in self.ids:
            arr, dtype, dim = self.ctl._store[bid]
            raw = bytearray(ctypes.string_at(ctypes.addressof(arr), ctypes.sizeof(arr)))
            if dtype == ANALOG:
                raw[3::4] = bytes(dim)
            parts.append(bytes(raw))
        return b"".join(parts)

    def mismatches(self, limit=20):
        """[(cycle, block name, element, native value, JavaScript value)] for the first sampled cycle that differs."""
        if not node():
            raise RuntimeError("node is needed to run the JavaScript build")
        ctl = self.ctl
        prog = JsProgram(ctl.project)
        if list(prog.symbols) != self.ids:
            raise RuntimeError("the two builds number their blocks differently")
        with tempfile.TemporaryDirectory() as tmp:
            paths = {k: os.path.join(tmp, k) for k in ("program.js", "job.json", "replay.js", "out.bin")}
            with open(paths["program.js"], "w", encoding="utf-8") as f:
                f.write(prog.source())
            with open(paths["replay.js"], "w", encoding="utf-8") as f:
                f.write(NODE)
            job = {"source": paths["program.js"], "output": paths["out.bin"], "cycle_ms": ctl.cycle_ms,
                   "size": SIZE, "blocks": [[ctl._store[b][1], ctl._store[b][2]] for b in self.ids],
                   "initial": self.initial, "events": self.events, "samples": self.samples, "cycles": self.n}
            with open(paths["job.json"], "w", encoding="utf-8") as f:
                json.dump(job, f)
            r = subprocess.run([node(), paths["replay.js"], paths["job.json"]], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("the JavaScript build failed to run:\n" + r.stderr[-3000:])
            with open(paths["out.bin"], "rb") as f:
                theirs = f.read()
        size = len(self.dumps[0]) if self.dumps else 0
        if len(theirs) != size * len(self.dumps):
            raise RuntimeError("the JavaScript build returned a different amount of data")
        for n, mine in enumerate(self.dumps):
            other = theirs[n * size:(n + 1) * size]
            if mine == other:
                continue
            out, at = [], 0
            for bid in self.ids:
                arr, dtype, dim = ctl._store[bid]
                width = SIZE[dtype]
                for k in range(dim):
                    a, b = mine[at:at + width], other[at:at + width]
                    if a != b:
                        signed = dtype in (9, 10, 14)
                        show = (lambda x: (int.from_bytes(x[:2], "little", signed=True), x[2])) if dtype == ANALOG else \
                            (lambda x: int.from_bytes(x, "little", signed=signed))
                        e = ctl.project.ents[bid]
                        out.append((self.samples[n], f"{ctl.project.path(bid)}/{e.name}", k, show(a), show(b)))
                    at += width
            return out[:limit]
        return []
