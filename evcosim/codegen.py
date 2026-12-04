"""Turn a UNI-PRO project into one C translation unit.

Every Algo becomes a C function with the project's own code as its body. Each
output port gets static storage; one call of sim_cycle() runs every block once,
in execution order, reading inputs from that storage. An input fed by a block
that runs later in the cycle therefore sees last cycle's value, which is how
the project's feedback loops ('prev' inputs) work.

Execution order is NOT stored completely in the project file (UNI-PRO derives
it when it generates code), so it is reconstructed here: blocks are grouped by
their 'order' property (negative first, then 0, then positive) and sorted by
data flow inside each group. See exec_order().
"""
import re

from .project import ANALOG, CTYPES, parse_value

EXECUTABLE = ("Algo", "Timer", "DOut", "AOut", "VarVar", "VarPers", "VarPar")
PERSISTENT = ("VarPers", "VarPar")


def storage_port(prj, block):
    """The entity whose id names a block's storage (its output port, or the
    block itself for outputs to the field)."""
    outs = prj.outs(block.id)
    if block.type in ("DOut", "AOut"):
        return block
    if len(outs) != 1:
        raise ValueError(f"{block!r} has {len(outs)} outputs; exactly one is supported")
    return outs[0]


def _is_executable(prj, e):
    if e.type in ("Algo", "Timer", "DOut", "AOut"):
        return True
    if e.type in ("VarVar", "VarPers", "VarPar"):
        return any(i.source for i in prj.ins(e.id))
    return False


def exec_order(prj):
    """Blocks in the order they run within one cycle."""
    nodes = [e for e in prj.blocks() if _is_executable(prj, e)]
    index = {e.id: n for n, e in enumerate(nodes)}
    deps = {}
    for e in nodes:
        d = set()
        for i in prj.ins(e.id):
            if i.source:
                src = prj.owner(prj.ents[i.source])
                if src.id in index and src.id != e.id:
                    d.add(src.id)
        deps[e.id] = d
    result = []
    placed = set()
    for cls in sorted({e.int("order") for e in nodes}):
        todo = [e for e in nodes if e.int("order") == cls]
        members = {e.id for e in todo}
        while todo:
            unmet = {e.id: len((deps[e.id] & members) - placed) for e in todo}
            # ready blocks first; if a loop remains, break it at the block with fewest open inputs
            pick = min(todo, key=lambda e: (unmet[e.id], index[e.id]))
            result.append(pick)
            placed.add(pick.id)
            todo.remove(pick)
    return result


def _ctype(port):
    try:
        return CTYPES[port.dtype]
    except KeyError:
        raise ValueError(f"unsupported data type {port.dtype} on {port!r}") from None


def _elem(src_expr, src_dtype, dst_dtype):
    """C expression converting one element between analogue and plain types."""
    if (src_dtype == ANALOG) == (dst_dtype == ANALOG):
        return src_expr
    if src_dtype == ANALOG:
        return f"({src_expr}).Value"
    return f"((CJ_ANALOG){{(CJ_SHORT)({src_expr}), 0}})"


def _zero(dtype):
    return "((CJ_ANALOG){0, 0})" if dtype == ANALOG else "0"


class Generator:
    def __init__(self, prj):
        self.prj = prj
        self.symbols = {}     # block id -> (symbol, dtype, dim)
        self.order = exec_order(prj)

    def sym(self, block):
        return self.symbols[block.id][0]

    def _read(self, port_in, dst_dtype, tmp):
        """(setup statements, argument expression) for one input port."""
        prj = self.prj
        dim = port_in.dim
        if port_in.source is None:
            if dim == 1:
                return [], _zero(dst_dtype)
            return [f"{CTYPES[dst_dtype]} {tmp}[{dim}]; memset({tmp}, 0, sizeof {tmp});"], tmp
        src_port = prj.ents[port_in.source]
        src_sym, src_dtype, src_dim = self.symbols[prj.owner(src_port).id]
        if dim == 1:
            return [], _elem(f"{src_sym}[0]", src_dtype, dst_dtype)
        n = min(dim, src_dim)
        return [f"{CTYPES[dst_dtype]} {tmp}[{dim}]; memset({tmp}, 0, sizeof {tmp}); "
                f"for (int i_ = 0; i_ < {n}; i_++) {tmp}[i_] = {_elem(src_sym + '[i_]', src_dtype, dst_dtype)};"], tmp

    def generate(self):
        prj = self.prj
        out = ['#include "runtime.h"', ""]
        # ---- storage
        for b in prj.blocks():
            port = storage_port(prj, b)
            dtype = port.dtype if b.type not in ("DOut", "AOut") else b.dtype
            dim = port.dim if b.type not in ("DOut", "AOut") else 1
            if dtype not in CTYPES:
                raise ValueError(f"unsupported data type {dtype} on {b!r}")
            sym = f"s_{port.id}"
            self.symbols[b.id] = (sym, dtype, dim)
            out.append(f"{CTYPES[dtype]} {sym}[{dim}];  /* {b.type} {b.name} */")
        timers = prj.blocks("Timer")
        for t in timers:
            out.append(f"static sim_timer_t t_{t.id};")
        out.append("")
        # ---- algorithms
        for b in prj.blocks("Algo"):
            oport = prj.outs(b.id)[0]
            params = []
            for i in prj.ins(b.id):
                nm = i.get("internalName") or i.name
                params.append(f"{_ctype(i)} {'*' if i.dim > 1 else ''}{nm}")
            if oport.dim > 1:
                params.append(f"{_ctype(oport)} *{oport.get('internalName') or oport.name}")
                ret = "void"
            else:
                ret = _ctype(oport)
            code = b.get("algo", "").replace("\r\n", "\n")
            out.append(f"/* {prj.path(b.id)}/{b.name} */")
            out.append(f"static {ret} a_{b.id}({', '.join(params) or 'void'})\n{{\n{code}\n}}")
            for macro in dict.fromkeys(re.findall(r"^[ \t]*#[ \t]*define[ \t]+(\w+)", code, re.M)):
                out.append(f"#undef {macro}")
            out.append("")
        # ---- one cycle
        out.append("void sim_cycle(void)\n{")
        for b in self.order:
            sym, dtype, dim = self.symbols[b.id]
            ins = prj.ins(b.id)
            out.append(f"  {{ /* {b.type} {b.name} */")
            if b.type == "Algo":
                setup, args = [], []
                for n, i in enumerate(ins):
                    s, a = self._read(i, i.dtype, f"x{n}")
                    setup += s
                    args.append(a)
                for s in setup:
                    out.append("    " + s)
                if dim > 1:
                    out.append(f"    a_{b.id}({', '.join(args + [sym])});")
                else:
                    out.append(f"    {sym}[0] = a_{b.id}({', '.join(args)});")
            elif b.type == "Timer":
                by = {(i.get("internalName") or i.name): i for i in ins}
                def arg(key, alt=None):
                    i = by.get(key) or (by.get(alt) if alt else None)
                    return self._read(i, i.dtype, "x")[1] if i is not None else "0"
                mx = min(b.int("max", 65535), 65535)
                if b.int("direction") == 1:
                    out.append(f"    {sym}[0] = sim_timer_up(&t_{b.id}, {arg('enable')}, {arg('reset')}, {arg('clear')}, {mx});")
                else:
                    out.append(f"    {sym}[0] = sim_timer_down(&t_{b.id}, {arg('reset')}, {arg('reload', 'in2')}, {arg('clear')}, {mx});")
            else:   # variable written by a link, or an output to the field
                i = next(i for i in ins if i.source)
                src_sym, src_dtype, src_dim = self.symbols[prj.owner(prj.ents[i.source]).id]
                n = min(dim, src_dim)
                out.append(f"    for (int i_ = 0; i_ < {n}; i_++) {sym}[i_] = {_elem(src_sym + '[i_]', src_dtype, dtype)};")
            out.append("  }")
        out.append("}\n")
        # ---- initial values
        vol, pers = [], []
        for b in prj.blocks():
            sym, dtype, dim = self.symbols[b.id]
            lines = pers if b.type in PERSISTENT else vol
            lines.append(f"  memset({sym}, 0, sizeof {sym});")
            if b.type.startswith("Var"):
                for k, v in enumerate(parse_value(b.get("value", ""), dtype, dim)):
                    if v:
                        lines.append(f"  {sym}[{k}]{'.Value' if dtype == ANALOG else ''} = ({'CJ_SHORT' if dtype == ANALOG else CTYPES[dtype]}){v}{'u' if v > 0x7fffffff else ''};")
        for t in timers:
            vol.append(f"  memset(&t_{t.id}, 0, sizeof t_{t.id});")
        out.append("/* power-up: everything except retained variables (and those too, on first use) */")
        out.append("void sim_reset(int keep_persistent)\n{")
        out += vol
        out.append("  if (!keep_persistent) {")
        out += ["  " + line for line in pers]
        out.append("  }")
        out.append("  { uint32_t ms = sim_sys.cycle_ms; memset(&sim_sys, 0, sizeof sim_sys); sim_sys.cycle_ms = ms; }")
        out.append("}")
        return "\n".join(out) + "\n"
