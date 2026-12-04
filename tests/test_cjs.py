"""The C-to-JavaScript translator against gcc: the same function body, the same inputs, the same results."""
import ctypes
import json
import os
import random
import shutil
import subprocess

import pytest

from evcosim import cjs

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.join(os.path.dirname(HERE), "evcosim")
C = {"u8": ("CJ_BYTE", ctypes.c_uint8), "s8": ("CJ_S_BYTE", ctypes.c_int8), "u16": ("CJ_WORD", ctypes.c_uint16),
     "s16": ("CJ_SHORT", ctypes.c_int16), "u32": ("CJ_DWORD", ctypes.c_uint32), "s32": ("CJ_LONG", ctypes.c_int32)}
pytestmark = pytest.mark.skipif(not shutil.which("gcc") or not shutil.which("node"), reason="needs gcc and node")


class Analog(ctypes.Structure):
    _fields_ = [("Value", ctypes.c_int16), ("Error", ctypes.c_uint8)]


def values(typ, rnd):
    bits, signed = cjs.INT[typ]
    lo, hi = (-(1 << bits - 1), (1 << bits - 1) - 1) if signed else (0, (1 << bits) - 1)
    edge = [lo, hi, 0, 1, 2, 3, hi - 1, lo + 1, 100, 255 & hi]
    return rnd.choice(edge) if rnd.random() < 0.4 else rnd.randint(lo, hi)


def both(tmp_path, code, params, ret, cases=300, seed=1, tics=False):
    """Run a function body through gcc and through the translator: [(inputs, C result, JavaScript result)]
    for the cases that differ. params: [(name, type, dim)]; ret: (type, dim) as for cjs.translate."""
    rnd = random.Random(seed)
    inputs = []
    for _ in range(cases):
        row = []
        for _, typ, dim in params:
            if typ == cjs.ANALOG:
                row.append([values("s16", rnd), rnd.choice([0, 0, 1])])
            elif dim:
                row.append([values(typ, rnd) for _ in range(dim)])
            else:
                row.append(values(typ, rnd))
        inputs.append(row + [rnd.choice([0, 1])])          # last: the second tic
    # ---- C
    decl = ", ".join(f"{'CJ_ANALOG' if t == cjs.ANALOG else C[t][0]} {'*' if d else ''}{n}" for n, t, d in params) or "void"
    rtype = "void" if ret[1] or ret[0] == cjs.VOID else "CJ_ANALOG" if ret[0] == cjs.ANALOG else C[ret[0]][0]
    src = tmp_path / "f.c"
    src.write_text(f'#include "runtime.h"\n{rtype} f({decl})\n{{\n{code}\n}}\n')
    lib = tmp_path / "f.so"
    subprocess.run(["gcc", "-std=gnu11", "-O1", "-fPIC", "-shared", "-fwrapv", "-w", "-I", RUNTIME, str(src), "-o", str(lib)], check=True)
    dll = ctypes.CDLL(str(lib))
    sec = ctypes.c_uint8.in_dll(dll, "sim_sys")            # not the tic itself; see below
    sys_bytes = (ctypes.c_uint8 * 48).in_dll(dll, "sim_sys")
    f = dll.f
    f.restype = None if rtype == "void" else Analog if ret[0] == cjs.ANALOG else C[ret[0]][1]
    native = []
    for row in inputs:
        args, arrays = [], []
        for (name, typ, dim), v in zip(params, row):
            if typ == cjs.ANALOG:
                args.append(Analog(*v))
            elif dim:
                arr = (C[typ][1] * dim)(*v)
                arrays.append(arr)
                args.append(arr)
            else:
                args.append(C[typ][1](v))
        sys_bytes[4] = row[-1] if tics else 0
        r = f(*args)
        out = [list(a) for a in arrays]
        native.append([None if r is None else [r.Value, r.Error] if ret[0] == cjs.ANALOG else r, out])
    del sec
    # ---- JavaScript
    js = cjs.translate(code, params, ret, "f")
    arrays_js = [f"new {cjs.TYPED_ARRAY[t]}(row[{k}])" if d else None for k, (n, t, d) in enumerate(params)]
    call = ", ".join(arrays_js[k] and f"A[{k}]" or (f"{{Value: row[{k}][0], Error: row[{k}][1]}}" if t == cjs.ANALOG else f"row[{k}]")
                     for k, (n, t, d) in enumerate(params))
    make = "; ".join(f"A[{k}] = {a}" for k, a in enumerate(arrays_js) if a)
    script = tmp_path / "f.js"
    script.write_text(f"""
const SYS8 = new Uint8Array(48), SYSU = new Uint32Array(SYS8.buffer), SYSI = new Int32Array(SYS8.buffer);
{js}
const out = [];
for (const row of {json.dumps(inputs)}) {{
  const A = {{}}; {make};
  SYS8[4] = {'row[row.length - 1]' if tics else '0'};
  const r = f({call});
  out.push([r === undefined ? null : typeof r === "object" ? [r.Value, r.Error] : r, Object.values(A).map(a => Array.from(a))]);
}}
console.log(JSON.stringify(out));
""")
    theirs = json.loads(subprocess.run(["node", str(script)], check=True, capture_output=True, text=True).stdout)
    return [(row, a, b) for row, a, b in zip(inputs, native, theirs) if a != b][:5]


def same(tmp_path, code, params, ret, **kw):
    assert both(tmp_path, code, params, ret, **kw) == []


U8, S8, U16, S16, U32, S32 = "u8", "s8", "u16", "s16", "u32", "s32"


def test_arithmetic_promotes_to_int_and_stores_wrap(tmp_path):
    same(tmp_path, """
CJ_BYTE x = a + b;            /* 8-bit store of an int sum */
CJ_S_BYTE y = a - b;
CJ_WORD z = a * b + c;
CJ_SHORT w = (CJ_SHORT)(c * 3) - s;
CJ_LONG big = (CJ_LONG)c * c * s;       /* overflows 32 bits */
return x + y + z + w + big;
""", [("a", U8, 0), ("b", U8, 0), ("c", U16, 0), ("s", S16, 0)], (S32, 0))


def test_division_and_remainder_truncate_towards_zero(tmp_path):
    same(tmp_path, """
if (b == 0 || (a == -2147483647 - 1 && b == -1)) return;
out[0] = a / b;
out[1] = a % b;
out[2] = (a / 7) * 7 + a % 7;
out[3] = -a / 3;
""", [("a", S32, 0), ("b", S32, 0), ("out", S32, 4)], (cjs.VOID, 0))


def test_unsigned_32_bit_arithmetic_and_mixed_comparisons(tmp_path):
    same(tmp_path, """
CJ_DWORD r = u + s;            /* s converts to unsigned */
if (s < u) r += 1;             /* compared as unsigned */
if (w < s) r += 2;             /* compared as int */
if (u / 3 > 100) r ^= u * u;
r -= u % 7;
return r + (u > 0x7FFFFFFF) + ((CJ_LONG)u < 0);
""", [("u", U32, 0), ("s", S32, 0), ("w", U16, 0)], (U32, 0))


def test_shifts_and_bit_operations(tmp_path):
    same(tmp_path, """
CJ_BYTE n = k % 16;
out[0] = a << n;
out[1] = a >> n;
out[2] = (CJ_DWORD)a >> n;
out[3] = (a & 0xFF00) | (~a & 0x00FF) ^ 0x0F0F;
out[4] = ~a;
out[5] = (CJ_WORD)a << 4;
""", [("a", S32, 0), ("k", U8, 0), ("out", S32, 6)], (cjs.VOID, 0))


def test_casts_narrow_and_sign_extend(tmp_path):
    same(tmp_path, """
out[0] = (CJ_BYTE)a;
out[1] = (CJ_S_BYTE)a;
out[2] = (CJ_WORD)a;
out[3] = (CJ_SHORT)a;
out[4] = (CJ_DWORD)a / 2;
out[5] = (CJ_SHORT)(CJ_BYTE)(a >> 3) * (CJ_S_BYTE)a;
""", [("a", S32, 0), ("out", S32, 6)], (cjs.VOID, 0))


def test_increments_and_compound_assignments(tmp_path):
    same(tmp_path, """
CJ_BYTE i = a, j;
CJ_SHORT s = b;
j = i++;                 /* old value */
arr[0] = ++i;
arr[1] = j;
arr[2] = i--;
arr[3] = --i;
arr[3] += i++;
s += a;  s *= 3;  s -= b / 2 + 1;  s /= 3;  s %= 50;  s <<= 2;  s |= 1;  s &= ~4;  s ^= a;  s >>= 1;
arr[4]++;  arr[5]--;  ++arr[6];  arr[7] += arr[4]++;
return s + i;
""", [("a", U8, 0), ("b", S16, 0), ("arr", U8, 8)], (S32, 0))


def test_logic_short_circuits_and_ternaries(tmp_path):
    same(tmp_path, """
CJ_BYTE n = 0;
CJ_LONG r;
if (a && n++) n += 10;
if (a || n++) n += 20;
if (!a && !b) n += 40;
r = a ? (b ? 1 : 2) : (c > 0 ? c : -c);
r += (a > b) + (a >= b) * 2 + (a == b) * 4 + (a != b) * 8 + !!c * 16;
return r * 100 + n;
""", [("a", U8, 0), ("b", U8, 0), ("c", S16, 0)], (S32, 0))


def test_loops_switch_and_goto(tmp_path):
    same(tmp_path, """
#define N 6
#define LAST N-1          /* unparenthesised, as in real projects */
CJ_BYTE i, k = 0;
CJ_WORD sum = 0;
CJ_BYTE local[N] = {1, 2, 3};
if (!mode) goto DONE;
for (i = 0; i < N; i++)
{
  if (in[i] == 0) continue;
  if (in[i] > 250) break;
  sum += in[i] * local[i % 3] + local[LAST];
}
while (k < 3 && sum > 100) { sum /= 2; k++; }
do { sum++; } while (sum < 10);
switch (mode % 5)
{
  case 0: sum += 1;
  case 1: sum += 2; break;       /* case 0 falls through */
  case 3: { CJ_BYTE i = 7; sum += i; } break;
  default: sum += 100;
}
DONE:
out[0] = sum;
out[1] = k;
""", [("mode", U8, 0), ("in", U8, 6), ("out", U16, 2)], (cjs.VOID, 0))


def test_analogue_values_and_the_host(tmp_path):
    same(tmp_path, """
CJ_ANALOG rc;
rc = in;
if (in.Error || in.Value <= CJ_AI_MIN_RESERVED || in.Value >= CJ_AI_MAX_RESERVED)
{
  rc.Value = 0;
  rc.Error = 1;
  return rc;
}
rc.Value = in.Value * gain / 10 + offset;
if (CJ_GetSecondTic())
  rc.Value++;
rc.Error = (rc.Value < 0);
return rc;
""", [("in", cjs.ANALOG, 0), ("gain", U8, 0), ("offset", S16, 0)], (cjs.ANALOG, 0), tics=True)


def test_array_types_keep_their_own_width(tmp_path):
    same(tmp_path, """
CJ_BYTE i;
for (i = 0; i < 4; i++)
{
  w[i] = w[i] * 3 + b[i];        /* 16-bit store */
  l[i] = l[i] - w[i] * 40000;    /* past 32 bits */
  d[i] += b[i] << 28;
  s[i] = -s[i] + (b[i] > 127 ? b[i] : -b[i]);
}
""", [("b", U8, 4), ("w", U16, 4), ("l", S32, 4), ("d", U32, 4), ("s", S16, 4)], (cjs.VOID, 0))


def test_names_that_are_javascript_words(tmp_path):
    same(tmp_path, "CJ_BYTE new = in << 1, var = out + 1, function = new + var;\nreturn function + let - delete;",
         [("in", U8, 0), ("out", U8, 0), ("let", U8, 0), ("delete", U8, 0)], (U16, 0))


@pytest.mark.parametrize("code, what", [
    ("CJ_BYTE *p = 0; return 0;", "pointers|declaration"),
    ("return helper(a);", "call to helper"),
    ("#define SQ(x) ((x)*(x))\nreturn SQ(a);", "function-like macro"),
    ("float f = 1; return 0;", "unknown identifier|unexpected"),
    ("return sizeof(a);", "sizeof"),
    ("AGAIN: a++; if (a < 5) goto AGAIN; return a;", "jumps backwards"),
    ("if a return 1; return 0;", "expected"),
    ("#if 1\nreturn 1;\n#endif", "preprocessor"),
])
def test_what_is_outside_the_dialect_is_refused(code, what):
    with pytest.raises(cjs.Unsupported, match=what):
        cjs.translate(code, [("a", "u8", 0)], ("u8", 0))
