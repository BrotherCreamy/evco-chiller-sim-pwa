"""Translate the C of a UNI-PRO algorithm block into JavaScript.

The algorithms are small function bodies in a narrow C dialect: fixed-width
integer types (CJ_BYTE, CJ_WORD, CJ_LONG, ...), the CJ_ANALOG struct, one-
dimensional arrays, object-like #defines, if / for / while / switch, and a
forward goto to a label at the end of the body. This module translates exactly
that, keeping C's integer behaviour: operands promote to 32-bit int, unsigned
wins in mixed 32-bit arithmetic, and every store wraps to the width of what is
stored into. Anything outside the dialect raises Unsupported rather than
producing code that might behave differently.

JavaScript representation:
  integer value      a number already in the range of its C type
  CJ_ANALOG value    an object {Value, Error}
  integer array      a typed array (Uint8Array, Int16Array, ...)
  CJ_ANALOG array    an Array of {Value, Error}
Every C identifier is written as c_<name>, so none can clash with a JavaScript
word ('in', 'new', ...).
"""
import re


class Unsupported(ValueError):
    """The C uses something this translator does not handle."""


# name -> (bits, signed)
INT = {"u8": (8, False), "s8": (8, True), "u16": (16, False), "s16": (16, True), "u32": (32, False), "s32": (32, True)}
ANALOG, VOID = "analog", "void"
TYPE_NAMES = {
    "CJ_BIT": "u8", "CJ_BYTE": "u8", "CJ_LED": "u8", "CJ_S_BYTE": "s8", "CJ_WORD": "u16", "CJ_SHORT": "s16",
    "CJ_DWORD": "u32", "CJ_LONG": "s32", "CJ_IP_ADDRESS": "u32", "CJ_ANALOG": ANALOG,
    "uint8_t": "u8", "int8_t": "s8", "uint16_t": "u16", "int16_t": "s16", "uint32_t": "u32", "int32_t": "s32",
    "void": VOID,
}
_BASE_WORDS = {"char", "short", "int", "long", "signed", "unsigned"}
_QUALIFIERS = {"const", "volatile", "register", "static", "auto"}
TYPED_ARRAY = {"u8": "Uint8Array", "s8": "Int8Array", "u16": "Uint16Array", "s16": "Int16Array",
               "u32": "Uint32Array", "s32": "Int32Array"}

# The host: sim_sys_t of runtime.h, as views SYS8 (bytes), SYSU (uint32) and SYSI (int32) over the same memory.
# name -> (number of arguments, JavaScript, C type of the result)
HOST_CALLS = {
    "CJ_GetSecondTic": (0, "SYS8[4]", "u8"),
    "CJ_GetMinuteTic": (0, "SYS8[5]", "u8"),
    "CJ_IsFirstMain": (0, "SYS8[6]", "u8"),
    "CJ_Overflow_Error_Write": (0, "SYSU[2]++", "u32"),
    "CJ_DivByZero_Error_Write": (0, "SYSU[3]++", "u32"),
    "CJ_LCDBackLightWrite": (1, "(SYSI[4] = {0})", "s32"),
    "CJ_ModbusAddressWrite": (1, "(SYSI[5] = {0})", "s32"),
    "CJ_ModbusBaudWrite": (1, "(SYSI[6] = {0})", "s32"),
    "CJ_ModbusParityWrite": (1, "(SYSI[7] = {0})", "s32"),
    "CJ_ModbusStopBitWrite": (1, "(SYSI[8] = {0})", "s32"),
    "CJ_TCPIP_Address_Write": (1, "(SYSU[9] = {0})", "u32"),
    "CJ_TCPIP_SubnetMask_Write": (1, "(SYSU[10] = {0})", "u32"),
    "CJ_TCPIP_Gateway_Write": (1, "(SYSU[11] = {0})", "u32"),
}
# ASSUMED, as in runtime.h: analogue readings outside these limits mean "probe fault"
HOST_MACROS = {"CJ_AI_MIN_RESERVED": "(-32000)", "CJ_AI_MAX_RESERVED": "(32000)"}

_TOKEN = re.compile(r"""
    (?P<ws>\s+|/\*.*?\*/|//[^\n]*)
  | (?P<num>0[xX][0-9a-fA-F]+[uUlL]*|\d+[uUlL]*)
  | (?P<id>[A-Za-z_]\w*)
  | (?P<op><<=|>>=|\+\+|--|->|&&|\|\||<=|>=|==|!=|<<|>>|[-+*/%&|^]=|[-+*/%&|^~!<>=?:;,.(){}\[\]])
  | (?P<bad>.)
""", re.S | re.X)


def _tokens(text):
    out = []
    for m in _TOKEN.finditer(text):
        kind = m.lastgroup
        if kind == "ws":
            continue
        if kind == "bad":
            raise Unsupported(f"unexpected character {m.group()!r}")
        out.append((kind, m.group()))
    return out


def preprocess(code):
    """Tokens of the code with its object-like #defines applied."""
    macros = {k: _tokens(v) for k, v in HOST_MACROS.items()}
    code = re.sub(r"/\*.*?\*/", lambda m: " " + "\n" * m.group().count("\n"), code, flags=re.S)
    code = re.sub(r"\\\r?\n", " ", code)
    out = []

    def expand(tokens, hidden):
        res = []
        for kind, text in tokens:
            if kind == "id" and text in macros and text not in hidden:
                res.extend(expand(macros[text], hidden | {text}))
            else:
                res.append((kind, text))
        return res

    for line in code.replace("\r\n", "\n").split("\n"):
        m = re.match(r"[ \t]*#[ \t]*(\w+)(.*)", line)
        if not m:
            out.extend(expand(_tokens(line), frozenset()))
            continue
        directive, rest = m.group(1), re.sub(r"//.*", "", m.group(2))
        if directive == "define":
            d = re.match(r"[ \t]+([A-Za-z_]\w*)(\(?)(.*)", rest)
            if not d:
                raise Unsupported(f"malformed #define: {line.strip()}")
            if d.group(2):
                raise Unsupported(f"function-like macro {d.group(1)}")
            macros[d.group(1)] = _tokens(d.group(3))
        elif directive == "undef":
            macros.pop(rest.strip(), None)
        elif directive != "include":
            raise Unsupported(f"preprocessor directive #{directive}")
    return out


def _fits(src, dst):
    """Every value of integer type src is a value of integer type dst."""
    (sb, ss), (db, ds) = INT[src], INT[dst]
    if ss == ds:
        return sb <= db
    return not ss and sb < db          # unsigned into a wider signed type


def convert(js, src, dst):
    """JavaScript for the C conversion of an integer value from type src to type dst."""
    if src == dst or _fits(src, dst):
        return js
    bits, signed = INT[dst]
    if bits == 32:
        return f"({js} | 0)" if signed else f"({js} >>> 0)"
    if signed:
        return f"({js} << {32 - bits} >> {32 - bits})"
    return f"({js} & {(1 << bits) - 1})"


def _promote(t):
    return "u32" if t == "u32" else "s32"


class _E:
    """An expression: its JavaScript, C type, constant value if known, and how to store into it."""
    __slots__ = ("js", "type", "const", "cond", "lv", "effects", "dim", "stmt")

    def __init__(self, js, typ, const=None, cond=None, lv=None, effects=False, dim=0, stmt=None):
        self.js, self.type, self.const, self.cond, self.lv, self.effects, self.dim = js, typ, const, cond, lv, effects, dim
        self.stmt = stmt      # a cheaper form for when the value is not used


class _Function:
    def __init__(self, tokens, params, ret):
        self.t, self.p = tokens, 0
        self.scopes = [{}]
        self.ret = ret
        self.labels_seen, self.gotos = [], []
        self.depth = 0
        self.hoisted = []     # declarations of the body's own variables: a label must not hide them
        for name, typ, dim in params:
            self.scopes[0][name] = (typ, dim)

    # ---------------------------------------------------------------- token helpers
    def peek(self, k=0):
        return self.t[self.p + k] if self.p + k < len(self.t) else ("eof", "")

    def next(self):
        tok = self.peek()
        self.p += 1
        return tok

    def accept(self, text):
        if self.peek()[1] == text and self.peek()[0] in ("op", "id"):
            self.p += 1
            return True
        return False

    def expect(self, text):
        if not self.accept(text):
            raise Unsupported(f"expected {text!r} but found {self.peek()[1]!r}")

    def lookup(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        raise Unsupported(f"unknown identifier {name!r}")

    # ---------------------------------------------------------------- types
    def at_type(self, k=0):
        kind, text = self.peek(k)
        return kind == "id" and (text in TYPE_NAMES or text in _BASE_WORDS or text in _QUALIFIERS)

    def type_name(self):
        words = []
        while self.at_type():
            words.append(self.next()[1])
        words = [w for w in words if w not in _QUALIFIERS]
        if len(words) == 1 and words[0] in TYPE_NAMES:
            return TYPE_NAMES[words[0]]
        if not words or any(w not in _BASE_WORDS for w in words):
            raise Unsupported(f"type {' '.join(words)!r}")
        unsigned = "unsigned" in words
        if "char" in words:
            return "u8" if unsigned else "s8"
        if "short" in words:
            return "u16" if unsigned else "s16"
        if words.count("long") > 1:
            raise Unsupported("long long")
        return "u32" if unsigned else "s32"       # int and long are both 32 bits on the controller

    # ---------------------------------------------------------------- values
    def value(self, e):
        """An rvalue of integer type as (js, promoted type)."""
        if e.type not in INT:
            raise Unsupported(f"a value of type {e.type} where a number is needed")
        if e.dim:
            raise Unsupported("an array used as a value")
        if e.cond is not None:
            return f"({e.cond} ? 1 : 0)", "s32"
        if e.lv == "elem":       # a read outside a typed array must give a number, not undefined
            return (f"({e.js} >>> 0)" if e.type == "u32" else f"({e.js} | 0)"), _promote(e.type)
        return e.js, _promote(e.type)

    def cond(self, e):
        if e.cond is not None:
            return e.cond
        if e.type not in INT or e.dim:
            raise Unsupported("a condition that is not a number")
        return e.js

    @staticmethod
    def wrap(js, typ):
        return f"({js} | 0)" if typ == "s32" else f"({js} >>> 0)"

    def binary(self, op, a, b):
        if op in ("&&", "||"):
            c = None
            if a.const is not None and b.const is not None:
                c = int(bool(a.const) and bool(b.const)) if op == "&&" else int(bool(a.const) or bool(b.const))
            return _E("", "s32", c, f"({self.cond(a)} {op} {self.cond(b)})", effects=a.effects or b.effects)
        (ja, ta), (jb, tb) = self.value(a), self.value(b)
        effects = a.effects or b.effects
        if op in ("<<", ">>"):
            t = ta
            js = f"({ja} << {jb})" if op == "<<" else (f"({ja} >> {jb})" if t == "s32" else f"({ja} >>> {jb})")
            if op == "<<" and t == "u32":
                js = f"({js} >>> 0)"
            c = None
            if a.const is not None and b.const is not None and 0 <= b.const < 32:
                c = _const(a.const << b.const if op == "<<" else a.const >> b.const, t)
            return _E(js, t, c, effects=effects)
        t = "u32" if "u32" in (ta, tb) else "s32"
        if t == "u32":
            ja, jb = convert(ja, ta, "u32"), convert(jb, tb, "u32")
        ca = None if a.const is None else _const(a.const, t)
        cb = None if b.const is None else _const(b.const, t)
        if op in ("<", ">", "<=", ">=", "==", "!="):
            c = None
            if ca is not None and cb is not None:
                c = int({"<": ca < cb, ">": ca > cb, "<=": ca <= cb, ">=": ca >= cb, "==": ca == cb, "!=": ca != cb}[op])
            return _E("", "s32", c, f"({ja} {op if op not in ('==', '!=') else op + '='} {jb})", effects=effects)
        c = None
        if ca is not None and cb is not None:
            if op in "+-*&|^":
                c = _const({"+": ca + cb, "-": ca - cb, "*": ca * cb, "&": ca & cb, "|": ca | cb, "^": ca ^ cb}[op], t)
            elif cb != 0:
                q = abs(ca) // abs(cb) * (1 if (ca < 0) == (cb < 0) else -1)       # C division truncates
                c = _const(q if op == "/" else ca - q * cb, t)
        if op == "*":
            js = f"Math.imul({ja}, {jb})" if t == "s32" else f"(Math.imul({ja}, {jb}) >>> 0)"
        elif op == "/":
            js = f"(({ja} / {jb}) | 0)" if t == "s32" else f"(Math.floor({ja} / {jb}) >>> 0)"
        elif op == "%":
            js = self.wrap(f"{ja} % {jb}", t)
        elif op in "&|^" and t == "s32":
            js = f"({ja} {op} {jb})"
        else:
            js = self.wrap(f"{ja} {op} {jb}", t)
        return _E(js, t, c, effects=effects)

    # ---------------------------------------------------------------- storing
    def store(self, lv_e, js, typ):
        """JavaScript that stores an integer value of type typ into an lvalue and yields what was stored."""
        if lv_e.lv is None:
            raise Unsupported("assignment to something that cannot be assigned")
        return f"({lv_e.js} = {convert(js, typ, lv_e.type)})"

    def assign(self, lv_e, rhs):
        if lv_e.lv is None or lv_e.dim:
            raise Unsupported("assignment to something that cannot be assigned")
        if lv_e.type == ANALOG:
            if rhs.type != ANALOG or rhs.dim:
                raise Unsupported("a number assigned to a CJ_ANALOG")
            return _E(f"({lv_e.js} = {{Value: ({rhs.js}).Value, Error: ({rhs.js}).Error}})", ANALOG, effects=True)
        js, t = self.value(rhs)
        return _E(self.store(lv_e, js, t), lv_e.type, effects=True)

    # ---------------------------------------------------------------- expressions (precedence climbing)
    LEVELS = [("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="), ("<", ">", "<=", ">="), ("<<", ">>"),
              ("+", "-"), ("*", "/", "%")]

    def expr(self):
        e = self.assignment()
        while self.accept(","):
            b = self.assignment()
            e = _E(f"({self.effect_js(e)}, {b.js if b.cond is None else self.value(b)[0]})", b.type, effects=True,
                   stmt=f"{self.effect_js(e)}, {self.effect_js(b)}")
        return e

    def effect_js(self, e):
        return e.stmt or (e.cond if e.cond is not None else e.js)

    def assignment(self):
        left = self.ternary()
        kind, op = self.peek()
        if kind == "op" and op == "=":
            self.next()
            return self.assign(left, self.assignment())
        if kind == "op" and op in ("+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="):
            self.next()
            if left.effects:
                raise Unsupported("a compound assignment whose target has side effects")
            r = self.binary(op[:-1], left, self.assignment())
            return _E(self.store(left, *self.value(r)), left.type, effects=True)
        return left

    def ternary(self):
        c = self.level(0)
        if not self.accept("?"):
            return c
        a = self.expr()
        self.expect(":")
        b = self.ternary()
        effects = c.effects or a.effects or b.effects
        if a.type == ANALOG or b.type == ANALOG:
            if a.type != b.type:
                raise Unsupported("?: mixing a CJ_ANALOG and a number")
            return _E(f"({self.cond(c)} ? {a.js} : {b.js})", ANALOG, effects=effects)
        (ja, ta), (jb, tb) = self.value(a), self.value(b)
        t = "u32" if "u32" in (ta, tb) else "s32"
        const = None
        if c.const is not None and a.const is not None and b.const is not None:
            const = _const(a.const if c.const else b.const, t)
        return _E(f"({self.cond(c)} ? {convert(ja, ta, t)} : {convert(jb, tb, t)})", t, const, effects=effects)

    def level(self, n):
        if n == len(self.LEVELS):
            return self.unary()
        left = self.level(n + 1)
        while self.peek()[0] == "op" and self.peek()[1] in self.LEVELS[n]:
            op = self.next()[1]
            left = self.binary(op, left, self.level(n + 1))
        return left

    def unary(self):
        kind, text = self.peek()
        if kind == "op":
            if text == "(" and self.at_type(1):
                self.next()
                t = self.type_name()
                self.expect(")")
                e = self.unary()
                if t == VOID:
                    return _E(self.effect_js(e) if e.effects else "0", VOID, effects=e.effects)
                if t == ANALOG:
                    raise Unsupported("a cast to CJ_ANALOG")
                js, vt = self.value(e)
                return _E(convert(js, vt, t), t, None if e.const is None else _const(e.const, t), effects=e.effects)
            if text in ("+", "-", "~"):
                self.next()
                e = self.unary()
                js, t = self.value(e)
                if text == "+":
                    return _E(js, t, e.const, effects=e.effects)
                c = None if e.const is None else _const(-e.const if text == "-" else ~e.const, t)
                if text == "-":
                    return _E(self.wrap(f"-{js}", t), t, c, effects=e.effects)
                return _E(f"(~{js})" if t == "s32" else f"(~{js} >>> 0)", t, c, effects=e.effects)
            if text == "!":
                self.next()
                e = self.unary()
                return _E("", "s32", None if e.const is None else int(not e.const), f"!{self.paren(self.cond(e))}",
                          effects=e.effects)
            if text in ("++", "--"):
                self.next()
                e = self.unary()
                return self.step(e, text, prefix=True)
            if text in ("*", "&"):
                raise Unsupported("pointers")
        if kind == "id" and text == "sizeof":
            raise Unsupported("sizeof")
        return self.postfix()

    @staticmethod
    def paren(js):
        return js if js.startswith("(") and js.endswith(")") else f"({js})"

    def step(self, e, op, prefix):
        if e.lv is None or e.type not in INT or e.dim:
            raise Unsupported(f"{op} on something that is not a number variable")
        if e.effects:
            raise Unsupported(f"{op} on a target with side effects")
        t = _promote(e.type)
        new = convert(self.wrap(f"{e.js} {op[0]} 1", t), t, e.type)
        if prefix:
            return _E(f"({e.js} = {new})", e.type, effects=True)
        # value is the old one; '$t' is a scratch variable every translated function has
        return _E(f"($t = {e.js}, {e.js} = {new}, $t)", e.type, effects=True, stmt=f"{e.js} = {new}")

    def postfix(self):
        e = self.primary()
        while True:
            kind, text = self.peek()
            if kind != "op":
                return e
            if text == "[":
                self.next()
                i = self.expr()
                self.expect("]")
                if not e.dim:
                    raise Unsupported("indexing something that is not an array")
                ji, _ = self.value(i)
                effects = e.effects or i.effects
                e = _E(f"{e.js}[{ji}]", e.type, lv="elem", effects=effects)
            elif text == ".":
                self.next()
                field = self.next()[1]
                if e.type != ANALOG or e.dim or field not in ("Value", "Error"):
                    raise Unsupported(f"member .{field}")
                e = _E(f"{e.js}.{field}", "s16" if field == "Value" else "u8", lv="field", effects=e.effects)
            elif text in ("++", "--"):
                self.next()
                e = self.step(e, text, prefix=False)
            elif text == "->":
                raise Unsupported("pointers")
            else:
                return e

    def primary(self):
        kind, text = self.next()
        if kind == "num":
            digits = text.rstrip("uUlL")
            v = int(digits, 16) if digits[:2].lower() == "0x" else int(digits, 8) if len(digits) > 1 and digits[0] == "0" else int(digits)
            unsigned = "u" in text.lower() or v > 0x7FFFFFFF
            if v > 0xFFFFFFFF:
                raise Unsupported(f"constant {text} does not fit 32 bits")
            return _E(str(v), "u32" if unsigned else "s32", v)
        if kind == "op" and text == "(":
            e = self.expr()
            self.expect(")")
            if e.cond is not None:
                return _E(e.js, e.type, e.const, e.cond, effects=e.effects)
            return _E(self.paren(e.js) if e.lv is None else e.js, e.type, e.const, lv=e.lv, effects=e.effects, dim=e.dim)
        if kind == "id":
            if self.peek() == ("op", "("):
                if text not in HOST_CALLS:
                    raise Unsupported(f"call to {text}()")
                argc, js, t = HOST_CALLS[text]
                self.next()
                args = []
                while not self.accept(")"):
                    a = self.assignment()
                    args.append(convert(*self.value(a), t))
                    if not self.accept(","):
                        self.expect(")")
                        break
                if len(args) != argc:
                    raise Unsupported(f"{text}() takes {argc} argument(s)")
                return _E(js.format(*args), t, effects="=" in js or "++" in js)
            typ, dim = self.lookup(text)
            return _E("c_" + text, typ, lv="var", dim=dim)
        raise Unsupported(f"unexpected {text!r}")

    # ---------------------------------------------------------------- statements
    def declaration(self):
        base = self.type_name()
        out = []
        while True:
            kind, name = self.next()
            if kind != "id":
                raise Unsupported(f"declaration of {name!r}")
            dim = 0
            if self.accept("["):
                n = self.expr()
                self.expect("]")
                if n.const is None or n.const <= 0:
                    raise Unsupported(f"array {name} needs a constant size")
                dim = n.const
            if base == VOID:
                raise Unsupported("a void variable")
            self.scopes[-1][name] = (base, dim)
            js = "c_" + name
            top = self.depth == 0
            keep = self.hoisted if top else out      # where the declaration itself goes
            if dim:
                init = []
                if self.accept("="):
                    self.expect("{")
                    while not self.accept("}"):
                        v = self.assignment()
                        init.append(convert(*self.value(v), base) if base != ANALOG else None)
                        if not self.accept(","):
                            self.expect("}")
                            break
                    if base == ANALOG or len(init) > dim:
                        raise Unsupported(f"initialiser of array {name}")
                if base == ANALOG:
                    keep.append(f"const {js} = Array.from({{length: {dim}}}, () => ({{Value: 0, Error: 0}}));")
                else:
                    keep.append(f"const {js} = new {TYPED_ARRAY[base]}({dim});")
                    out += [f"{js}[{k}] = {v};" for k, v in enumerate(init)]
            elif base == ANALOG:
                keep.append(f"let {js} = {{Value: 0, Error: 0}};")
                if self.accept("="):
                    v = self.assignment()
                    if v.type != ANALOG:
                        raise Unsupported("a number assigned to a CJ_ANALOG")
                    out.append(f"{js} = {{Value: ({v.js}).Value, Error: ({v.js}).Error}};")
            else:
                keep.append(f"let {js} = 0;")
                if self.accept("="):
                    v = self.assignment()
                    out.append(f"{js} = {convert(*self.value(v), base)};")
            if self.accept(";"):
                return out
            self.expect(",")

    def block(self):
        """Statements up to the closing brace, as a list of JavaScript lines."""
        self.scopes.append({})
        self.depth += 1
        out = []
        while not self.accept("}"):
            if self.peek()[0] == "eof":
                raise Unsupported("missing }")
            out += self.statement()
        self.depth -= 1
        self.scopes.pop()
        return out

    def body_of(self):
        """One statement as a braced JavaScript block."""
        return "{ " + " ".join(self.statement()) + " }"

    def statement(self):
        kind, text = self.peek()
        if kind == "op" and text == "{":
            self.next()
            return ["{"] + self.block() + ["}"]
        if kind == "op" and text == ";":
            self.next()
            return []
        if self.at_type():
            return self.declaration()
        if kind == "id" and self.peek(1) == ("op", ":") and text not in ("default",):
            self.next()
            self.next()
            if self.depth:
                raise Unsupported(f"label {text} inside a block")
            self.labels_seen.append(text)
            return [("label", text)]
        if kind == "id":
            if text == "if":
                self.next()
                self.expect("(")
                c = self.cond(self.expr())
                self.expect(")")
                self.depth += 1
                js = f"if ({c}) {self.body_of()}"
                if self.accept("else"):
                    js += f" else {self.body_of()}"
                self.depth -= 1
                return [js]
            if text == "while":
                self.next()
                self.expect("(")
                c = self.cond(self.expr())
                self.expect(")")
                self.depth += 1
                js = f"while ({c}) {self.body_of()}"
                self.depth -= 1
                return [js]
            if text == "do":
                self.next()
                self.depth += 1
                body = self.body_of()
                self.depth -= 1
                self.expect("while")
                self.expect("(")
                c = self.cond(self.expr())
                self.expect(")")
                self.expect(";")
                return [f"do {body} while ({c});"]
            if text == "for":
                self.next()
                self.expect("(")
                self.scopes.append({})
                self.depth += 1
                if self.at_type():
                    init = " ".join(self.declaration())
                else:
                    init = "" if self.peek() == ("op", ";") else self.effect_js(self.expr()) + ";"
                    self.expect(";")
                c = "" if self.peek() == ("op", ";") else self.cond(self.expr())
                self.expect(";")
                step = "" if self.peek() == ("op", ")") else self.effect_js(self.expr())
                self.expect(")")
                body = self.body_of()
                self.depth -= 1
                self.scopes.pop()
                return [f"{{ {init or ';'} for (; {c}; {step}) {body} }}"]
            if text == "switch":
                self.next()
                self.expect("(")
                v, _ = self.value(self.expr())
                self.expect(")")
                self.expect("{")
                self.scopes.append({})
                self.depth += 1
                out = [f"switch ({v}) {{"]
                while not self.accept("}"):
                    if self.accept("case"):
                        c = self.ternary()
                        if c.const is None:
                            raise Unsupported("a case label that is not a constant")
                        self.expect(":")
                        out.append(f"case {c.const}:")
                    elif self.accept("default"):
                        self.expect(":")
                        out.append("default:")
                    else:
                        out += self.statement()
                self.depth -= 1
                self.scopes.pop()
                return [" ".join(out) + " }"]
            if text in ("break", "continue"):
                self.next()
                self.expect(";")
                return [text + ";"]
            if text == "return":
                self.next()
                if self.accept(";"):
                    return ["return;"]
                e = self.expr()
                self.expect(";")
                typ, dim = self.ret
                if typ == VOID or dim:
                    raise Unsupported("return with a value in a block whose output is an array")
                if typ == ANALOG:
                    if e.type != ANALOG:
                        raise Unsupported("a number returned as a CJ_ANALOG")
                    return [f"return {e.js};"]
                return [f"return {convert(*self.value(e), typ)};"]
            if text == "goto":
                self.next()
                label = self.next()[1]
                self.expect(";")
                if label in self.labels_seen:
                    raise Unsupported(f"goto {label} jumps backwards")
                self.gotos.append(label)
                return [f"break L_{label};"]
        e = self.expr()
        self.expect(";")
        return [self.effect_js(e) + ";"] if e.effects else []

    def function_body(self):
        out = []
        while self.peek()[0] != "eof":
            for line in self.statement():
                if isinstance(line, tuple):          # a label: everything so far becomes a block a goto can leave
                    out = [f"L_{line[1]}: {{"] + out + ["}"]
                else:
                    out.append(line)
        missing = set(self.gotos) - set(self.labels_seen)
        if missing:
            raise Unsupported(f"goto to a label that is not at the top level of the block: {sorted(missing)}")
        return out


def _const(v, t):
    bits, signed = INT[t]
    v &= (1 << bits) - 1
    return v - (1 << bits) if signed and v >> (bits - 1) else v


def translate(code, params, ret, name="f"):
    """JavaScript source of one function.

    code:   the algorithm's C (a function body)
    params: [(name, type, dim)] with type one of INT, ANALOG and dim 0 for a
            scalar or the array length; arrays arrive as typed arrays
    ret:    (type, dim); with dim > 0 the block writes its output through an
            array parameter instead and the function returns nothing
    """
    f = _Function(preprocess(code), params, ret)
    body = f.function_body()
    args = ", ".join("c_" + p[0] for p in params)
    return f"function {name}({args}) {{\n  " + "\n  ".join(["let $t;"] + f.hoisted + body) + "\n}"
