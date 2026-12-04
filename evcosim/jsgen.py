"""Turn a UNI-PRO project into one JavaScript program, for running in a browser.

The same job as codegen.py, with JavaScript as the output: every Algo becomes a
function (its C translated by cjs.py), every output port gets storage, and one
call of sim_cycle() runs every block once in execution order.

Storage is one ArrayBuffer laid out like the C build's variables, seen through
typed arrays, so a host reads and writes values at byte offsets exactly as it
does in the WebAssembly memory of a compiled build:

    offset 0    sim_sys_t of runtime.h (48 bytes)
    then        one slot per block, 4-byte aligned: dim elements of its type;
                a CJ_ANALOG is 4 bytes (int16 Value, uint8 Error, padding)

The source returned by JsProgram.source() is the body of a function. Calling
it gives an object with the interface of the compiled build's exports:

    memory.buffer, sim_cycle(), sim_reset(keep_persistent), sim_ptr(i), sim_sys_ptr()
"""
from . import cjs
from .codegen import PERSISTENT, exec_order, storage_port
from .project import ANALOG, parse_value

# CJ_DATA_TYPE code -> type name in cjs
JSTYPE = {1: "u8", 2: "u8", 5: "u8", 8: "u16", 9: "s16", 10: cjs.ANALOG, 13: "u32", 14: "s32", 50: "u32"}
SIZE = {1: 1, 2: 1, 5: 1, 8: 2, 9: 2, 10: 4, 13: 4, 14: 4, 50: 4}
SYS_BYTES = 48

RUNTIME = """
const SYS8 = new Uint8Array(buf, 0, 48), SYSU = new Uint32Array(buf, 0, 12), SYSI = new Int32Array(buf, 0, 12);
// Timer entities; the semantics are those of runtime.h (assumed, the project has no source for them)
function timerUp(t, enable, reset, clear, max) {
  if (clear) { t.val = 0; t.acc = 0; }
  else {
    if (reset && !t.prev) { t.val = 0; t.acc = 0; }
    if (enable) { t.acc += SYSU[0]; while (t.acc >= 1000) { t.acc -= 1000; if (t.val < max) t.val++; } }
  }
  t.prev = reset;
  return t.val;
}
function timerDown(t, reset, reload, clear, max) {
  if (clear) { t.val = 0; t.acc = 0; }
  else if (reset) { t.val = reload > max ? max : reload; t.acc = 0; }
  else if (t.val > 0) { t.acc += SYSU[0]; while (t.acc >= 1000) { t.acc -= 1000; if (t.val > 0) t.val--; } }
  return t.val;
}
"""


class JsProgram:
    def __init__(self, prj):
        self.prj = prj
        self.order = exec_order(prj)
        self.symbols = {}        # block id -> (view name, dtype, dim)
        self.offsets = {}        # block id -> byte offset
        blocks = prj.blocks()
        slots = []
        for b in blocks:
            port = storage_port(prj, b)
            dtype = port.dtype if b.type not in ("DOut", "AOut") else b.dtype
            dim = port.dim if b.type not in ("DOut", "AOut") else 1
            if dtype not in JSTYPE:
                raise ValueError(f"unsupported data type {dtype} on {b!r}")
            self.symbols[b.id] = (f"s{len(slots)}", dtype, dim)
            slots.append(b)
        # volatile blocks first, retained ones after, so a power-up clears one range
        at = SYS_BYTES
        for want in (False, True):
            if want:
                self.persistent_from = at
            for b in slots:
                if (b.type in PERSISTENT) == want:
                    _, dtype, dim = self.symbols[b.id]
                    self.offsets[b.id] = at
                    at += (SIZE[dtype] * dim + 3) & ~3
        self.size = at

    # ---------------------------------------------------------------- reading a source into a parameter
    def _scalar(self, port_in):
        """JavaScript for the value arriving at a scalar input, converted to the input's own type."""
        dst = port_in.dtype
        if port_in.source is None:
            return "{Value: 0, Error: 0}" if dst == ANALOG else "0"
        sym, src, _ = self.symbols[self.prj.owner(self.prj.ents[port_in.source]).id]
        if src == ANALOG and dst == ANALOG:
            return f"{{Value: {sym}[0], Error: {sym}[1] & 255}}"
        if src == ANALOG:
            return cjs.convert(f"{sym}[0]", "s16", JSTYPE[dst])
        if dst == ANALOG:
            return f"{{Value: {cjs.convert(f'{sym}[0]', JSTYPE[src], 's16')}, Error: 0}}"
        return cjs.convert(f"{sym}[0]", JSTYPE[src], JSTYPE[dst])

    def _array(self, port_in, tmp, decls):
        """Statements that fill a temporary with the array arriving at an input (C passes a copy)."""
        dst, dim = port_in.dtype, port_in.dim
        if dst == ANALOG:
            fill = [f"const {tmp} = Array.from({{length: {dim}}}, () => ({{Value: 0, Error: 0}}));"]
        else:
            decls.append(f"const {tmp} = new {cjs.TYPED_ARRAY[JSTYPE[dst]]}({dim});")
            fill = [f"{tmp}.fill(0);"]
        if port_in.source is None:
            return fill
        sym, src, src_dim = self.symbols[self.prj.owner(self.prj.ents[port_in.source]).id]
        n = min(dim, src_dim)
        if src != ANALOG and dst != ANALOG:
            fill.append(f"{tmp}.set({sym if n == src_dim else f'{sym}.subarray(0, {n})'});")
        elif src == ANALOG and dst == ANALOG:
            fill.append(f"for (let i = 0; i < {n}; i++) {{ {tmp}[i].Value = {sym}[2 * i]; {tmp}[i].Error = {sym}[2 * i + 1] & 255; }}")
        elif src == ANALOG:
            fill.append(f"for (let i = 0; i < {n}; i++) {tmp}[i] = {sym}[2 * i];")
        else:
            fill.append(f"for (let i = 0; i < {n}; i++) {tmp}[i].Value = {cjs.convert(f'{sym}[i]', JSTYPE[src], 's16')};")
        return fill

    def _link(self, sym, dtype, dim, src_sym, src, src_dim):
        """Statement for a variable or field output that copies its source."""
        n = min(dim, src_dim)
        if src == ANALOG and dtype == ANALOG:
            return f"{sym}.set({src_sym}.subarray(0, {2 * n}));"
        if src == ANALOG:
            return f"{sym}[0] = {src_sym}[0];" if n == 1 else f"for (let i = 0; i < {n}; i++) {sym}[i] = {src_sym}[2 * i];"
        if dtype == ANALOG:
            return f"for (let i = 0; i < {n}; i++) {{ {sym}[2 * i] = {src_sym}[i]; {sym}[2 * i + 1] = 0; }}"
        if n == 1:
            return f"{sym}[0] = {src_sym}[0];"
        return f"{sym}.set({src_sym if n == src_dim else f'{src_sym}.subarray(0, {n})'});"

    # ---------------------------------------------------------------- the program
    def source(self):
        prj = self.prj
        out = ['"use strict";', f"const buf = new ArrayBuffer({self.size});", RUNTIME]
        ids = list(self.symbols)
        out.append("const PTR = [" + ",".join(str(self.offsets[i]) for i in ids) + "];")
        for bid in ids:
            sym, dtype, dim = self.symbols[bid]
            view = "Int16Array" if dtype == ANALOG else cjs.TYPED_ARRAY[JSTYPE[dtype]]
            b = prj.ents[bid]
            out.append(f"const {sym} = new {view}(buf, {self.offsets[bid]}, {2 * dim if dtype == ANALOG else dim});  // {b.type} {b.name}")
        timers = {t.id: n for n, t in enumerate(prj.blocks("Timer"))}
        out.append(f"const T = Array.from({{length: {len(timers)}}}, () => ({{val: 0, acc: 0, prev: 0}}));")
        # ---- algorithms: one function per distinct (code, signature)
        funcs, names = {}, {}
        for b in prj.blocks("Algo"):
            oport = prj.outs(b.id)[0]
            params = [((i.get("internalName") or i.name), JSTYPE[i.dtype], i.dim if i.dim > 1 else 0) for i in prj.ins(b.id)]
            if oport.dim > 1:
                params.append(((oport.get("internalName") or oport.name), JSTYPE[oport.dtype], oport.dim))
                ret = (cjs.VOID, 0)
            else:
                ret = (JSTYPE[oport.dtype], 0)
            code = b.get("algo", "")
            key = (code, tuple(params), ret)
            if key not in funcs:
                name = f"a{len(funcs)}"
                try:
                    funcs[key] = (name, cjs.translate(code, params, ret, name))
                except cjs.Unsupported as e:
                    raise cjs.Unsupported(f"block {prj.path(b.id)}/{b.name}: {e}") from None
                out.append(f"// {prj.path(b.id)}/{b.name}")
                out.append(funcs[key][1])
            names[b.id] = funcs[key][0]
        # ---- one cycle
        decls, body = [], []
        for b in self.order:
            sym, dtype, dim = self.symbols[b.id]
            ins = prj.ins(b.id)
            if b.type == "Algo":
                args = []
                for n, i in enumerate(ins):
                    if i.dim > 1:
                        tmp = f"x{len(decls)}_{n}"
                        body += self._array(i, tmp, decls)
                        args.append(tmp)
                    else:
                        args.append(self._scalar(i))
                call = f"{names[b.id]}({', '.join(args + ([sym] if dim > 1 else []))})"
                if dim > 1:
                    body.append(f"{call};")
                elif dtype == ANALOG:
                    body.append(f"{{ const r = {call}; if (r) {{ {sym}[0] = r.Value; {sym}[1] = r.Error & 255; }} }}")
                else:
                    body.append(f"{sym}[0] = {call};")
            elif b.type == "Timer":
                by = {(i.get("internalName") or i.name): i for i in ins}

                def arg(key, typ, alt=None):
                    i = by.get(key) or (by.get(alt) if alt else None)
                    if i is None:
                        return "0"
                    js = self._scalar(i)
                    if i.dtype == ANALOG:
                        raise ValueError(f"timer {b.name}: analogue input {key}")
                    return cjs.convert(js, JSTYPE[i.dtype], typ)
                mx = min(b.int("max", 65535), 65535)
                t = f"T[{timers[b.id]}]"
                if b.int("direction") == 1:
                    body.append(f"{sym}[0] = timerUp({t}, {arg('enable', 'u8')}, {arg('reset', 'u8')}, {arg('clear', 'u8')}, {mx});")
                else:
                    body.append(f"{sym}[0] = timerDown({t}, {arg('reset', 'u8')}, {arg('reload', 'u16', 'in2')}, {arg('clear', 'u8')}, {mx});")
            else:
                i = next(i for i in ins if i.source)
                body.append(self._link(sym, dtype, dim, *self.symbols[prj.owner(prj.ents[i.source]).id]))
        out += decls
        out.append("function sim_cycle() {\n  " + "\n  ".join(body) + "\n}")
        # ---- power-up
        vol, pers = [], []
        for b in prj.blocks():
            if not b.type.startswith("Var"):
                continue
            sym, dtype, dim = self.symbols[b.id]
            for k, v in enumerate(parse_value(b.get("value", ""), dtype, dim)):
                if v:
                    (pers if b.type in PERSISTENT else vol).append(f"{sym}[{2 * k if dtype == ANALOG else k}] = {v};")
        out.append(f"""function sim_reset(keep) {{
  new Uint8Array(buf, {SYS_BYTES}, {self.persistent_from - SYS_BYTES}).fill(0);
  {' '.join(vol)}
  for (const t of T) {{ t.val = 0; t.acc = 0; t.prev = 0; }}
  if (!keep) {{
    new Uint8Array(buf, {self.persistent_from}, {self.size - self.persistent_from}).fill(0);
    {' '.join(pers)}
  }}
  const ms = SYSU[0]; SYS8.fill(0); SYSU[0] = ms;
}}""")
        out.append("return {memory: {buffer: buf}, sim_cycle, sim_reset, sim_ptr: i => PTR[i], sim_sys_ptr: () => 0};")
        return "\n".join(out) + "\n"
