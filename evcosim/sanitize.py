"""Run a project's C under the compiler's sanitizers, to find what C leaves undefined.

The algorithms are ordinary C: a block that writes past the end of its output array, shifts by
too much or divides by zero does something on the controller that depends on its compiler and on
what happens to lie next in memory. The normal build here would not show it (and the JavaScript
build silently ignores an out-of-range write). This builds the generated C with AddressSanitizer
and UndefinedBehaviorSanitizer, replays what was done to a traced Controller (differ.Trace) and
reports each finding with the block it happened in.

    trace = differ.Trace(rig.ctl)
    rig.run(600)
    assert sanitize.findings(trace) == []
"""
import os
import re
import shutil
import subprocess
import tempfile

from .codegen import Generator
from .project import ANALOG

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN = r"""
#include <stdio.h>
typedef struct { int cycle, block, k, value, err; } ev_t;
static const ev_t initial[] = { %(initial)s {0, -1, 0, 0, 0} };
static const ev_t events[] = { %(events)s {-1, -1, 0, 0, 0} };
static void put(int block, int k, int value, int err)
{
    switch (block) { %(setters)s default: break; }
}
int main(void)
{
    unsigned time_ms = 0, before, cycles = 0;
    const ev_t *e;
    sim_sys.cycle_ms = %(cycle_ms)d;
    sim_reset(0);
    for (e = initial; e->block >= 0; e++) put(e->block, e->k, e->value, e->err);
    e = events;
    for (int n = 0; n < %(cycles)d; n++) {
        for (; e->cycle == n; e++) {
            if (e->block == -2) { sim_reset(e->value); time_ms = 0; cycles = 0; }
            else put(e->block, e->k, e->value, e->err);
        }
        before = time_ms; time_ms += sim_sys.cycle_ms;
        sim_sys.sec_tic = time_ms / 1000 != before / 1000;
        sim_sys.min_tic = time_ms / 60000 != before / 60000;
        sim_sys.first_main = cycles == 0;
        sim_cycle(); cycles++;
    }
    return 0;
}
"""


def available():
    return bool(shutil.which("gcc"))


def findings(trace, limit=20):
    """[(block name, what the sanitizer said)] for a traced run, one entry per place in the code."""
    ctl = trace.ctl
    prj = ctl.project
    gen = Generator(prj)
    src = gen.generate()
    ids = list(gen.symbols)
    if ids != trace.ids:
        raise RuntimeError("the builds number their blocks differently")
    setters = []
    for n, bid in enumerate(ids):
        sym, dtype, dim = gen.symbols[bid]
        if dtype == ANALOG:
            setters.append(f"case {n}: {sym}[k].Value = (CJ_SHORT)value; {sym}[k].Error = (CJ_BYTE)err; break;")
        else:
            setters.append(f"case {n}: {sym}[k] = value; break;")
    row = lambda c, b, k, v, e: "{%d, %d, %d, %d, %d}," % (c, b, k, v if v < 2 ** 31 else v - 2 ** 32, e)
    initial = " ".join(row(0, *x) for x in trace.initial)
    events = " ".join(row(ev[0], -2, 0, ev[2], 0) if ev[1] == "reset" else row(*ev) for ev in trace.events)
    main = MAIN % {"initial": initial, "events": events, "setters": "\n".join(setters), "cycle_ms": ctl.cycle_ms, "cycles": trace.n}
    with tempfile.TemporaryDirectory() as tmp:
        c, exe = os.path.join(tmp, "project.c"), os.path.join(tmp, "project")
        with open(c, "w", encoding="utf-8") as f:
            f.write(src + main)
        cmd = ["gcc", "-std=gnu11", "-O0", "-g", "-w", "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
               "-fsanitize-recover=address,undefined", "-I", HERE, c, "-o", exe]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("the sanitizer build failed:\n" + r.stderr[:3000])
        env = dict(os.environ, ASAN_OPTIONS="halt_on_error=0:detect_leaks=0", UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=0")
        r = subprocess.run([exe], capture_output=True, text=True, env=env, timeout=600)
    names = {bid: f"{prj.path(bid)}/{prj.ents[bid].name}" for bid in ids}
    out, seen = [], set()
    text = r.stderr
    # AddressSanitizer: "ERROR: AddressSanitizer: global-buffer-overflow ... WRITE of size 1 ... #0 0x.. in a_123 ..."
    for m in re.finditer(r"ERROR: AddressSanitizer: (\S+).*?\n(READ|WRITE) of size (\d+).*?in a_(\d+)", text, re.S):
        key = (m.group(4), m.group(1), m.group(2))
        if key not in seen:
            seen.add(key)
            out.append((names.get(m.group(4), m.group(4)), f"{m.group(2).lower()} of {m.group(3)} byte(s) outside an array ({m.group(1)})"))
    # UndefinedBehaviorSanitizer: "project.c:LINE:COL: runtime error: MESSAGE" then a stack with "in a_123"
    for m in re.finditer(r"runtime error: ([^\n]+)\n(?:\s+#\d+ [^\n]*\n)*?\s+#\d+ 0x[0-9a-f]+ in a_(\d+)", text):
        key = (m.group(2), m.group(1))
        if key not in seen:
            seen.add(key)
            out.append((names.get(m.group(2), m.group(2)), m.group(1)))
    return out[:limit]
