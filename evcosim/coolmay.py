"""Read a Coolmay touch-panel project (.tpf, "VX-HMI" format) well enough to simulate it.

The file is 'vxpm' + a zlib stream. Inside, after the system tables, the screens
of the first scene group follow one another. Each screen is a length-prefixed
UTF-16 name, a fixed header and its objects; each object is
[class u16][subclass u16][length u32][payload], and a payload starts with a
u32 0 and the object's rectangle (x1, y1, x2, y2 as int32, 800 x 480 screen).

The layout was worked out from one panel project, with no documentation, so
only what that file uses is decoded: static text, numeric
display and input, bit lamp, option list, screen button, bit button, lines,
rectangles, ellipses, polygons and a 16-bit bitmap. Fields not needed to draw
or operate a screen are skipped.
"""
import base64
import re
import struct
import zlib

_SCREEN_HDR = "<IHIIIIIIHHII"
_KINDS = {(9, 0): "text", (1, 1): "number", (2, 3): "input", (0, 1): "lamp", (1, 3): "list", (1, 2): "goto",
          (0, 3): "setbit", (8, 0): "polygon", (2, 0): "ellipse", (3, 0): "rect", (1, 0): "line", (12, 0): "image"}
_ALIGN = {3: "left", 4: "center", 5: "right"}


def _colour(rgb565):
    r, g, b = (rgb565 >> 11) & 31, (rgb565 >> 5) & 63, rgb565 & 31
    return "#%02x%02x%02x" % (r * 255 // 31, g * 255 // 63, b * 255 // 31)


def _lstr(data, p):
    n = struct.unpack_from("<I", data, p)[0]
    return data[p + 4:p + 4 + 2 * n].decode("utf-16le").rstrip("\0"), p + 4 + 2 * n


def _segments(payload):
    """Split a payload into ('str', text) and ('raw', bytes) pieces. Strings are
    u32 length (in characters, with the terminator) + UTF-16."""
    out, raw, p = [], b"", 0
    while p < len(payload):
        if p + 4 <= len(payload):
            n = struct.unpack_from("<I", payload, p)[0]
            if 2 <= n <= 80 and p + 4 + 2 * n <= len(payload):
                s = payload[p + 4:p + 4 + 2 * n]
                if s[-2:] == b"\0\0" and all((32 <= s[i] < 127 or s[i] in (0xB0, 10, 13)) and s[i + 1] == 0
                                             for i in range(0, len(s) - 2, 2)):
                    if raw:
                        out.append(("raw", raw))
                        raw = b""
                    out.append(("str", s.decode("utf-16le").rstrip("\0")))
                    p += 4 + 2 * n
                    continue
        raw += payload[p:p + 1]
        p += 1
    if raw:
        out.append(("raw", raw))
    return out


def _words(raw):
    return [struct.unpack_from("<H", raw, i)[0] for i in range(0, len(raw) - len(raw) % 2, 2)]


def _font(raw):
    """Font fields that follow the font name: size, bold, text colour, alignment."""
    w = _words(raw)
    return {"size": w[0], "bold": bool(w[2]), "fg": _colour(w[3]), "align": _ALIGN.get(w[5], "center")}


def _limits(seg):
    """(upper, lower) entry limit of an input field, in displayed units, None where it has none.

    After its address the field has three slots: upper limit, lower limit and the address
    again. A slot is two words and then either a string or the three words 1, 0, 0 (empty)."""
    first = next(n for n, (k, v) in enumerate(seg) if k == "str" and v.startswith("_"))
    found, n = [], first + 1
    while len(found) < 2 and n < len(seg):
        kind, value = seg[n]
        if kind == "str":
            found.append(float(value))
        else:
            found.extend([None] * ((len(value) - 4) // 10))     # each empty slot adds 10 bytes to the run
        n += 1
    return (found + [None, None])[:2]


def _decode(cls, sub, payload):
    kind = _KINDS.get((cls, sub), "unknown")
    obj = {"kind": kind, "rect": list(struct.unpack_from("<4i", payload, 4))}
    if kind == "unknown":
        obj["class"] = [cls, sub]
        return obj
    if kind == "image":
        w, h, bpp = struct.unpack_from("<III", payload, 60)
        data = payload[76:76 + w * h * 2]
        if bpp != 16 or len(data) != w * h * 2:
            raise ValueError("unsupported bitmap in the panel file")
        obj.update(w=w, h=h, rgb565=base64.b64encode(data).decode())
        return obj
    seg = _segments(payload)
    strs = [v for k, v in seg if k == "str"]
    head = _words(seg[0][1])[10:]                 # after the rectangle
    if kind in ("line", "ellipse", "rect") and not strs:
        obj["stroke"] = _colour(head[10])
        return obj
    if kind in ("polygon", "rect"):               # a shape whose fill follows a bit
        obj["address"] = strs[0]
        states, fills = [], []
        for n, (k, v) in enumerate(seg):
            if k == "str" and v in ("0", "1") and n + 1 < len(seg):
                w = _words(seg[n + 1][1])
                states.append(int(v))
                fills.append(_colour(w[10]))
        obj["fill"] = dict(zip(states, fills))
        if kind == "polygon":
            w = _words(seg[-1][1])[:-1]
            for count in range(12, 2, -1):
                if len(w) >= 4 * count + 2 and w[-4 * count - 2] == count and w[-4 * count - 1] == 0:
                    pts = w[-4 * count:]
                    obj["points"] = [[pts[i], pts[i + 2]] for i in range(0, 4 * count, 4)]
                    break
        return obj
    obj["bg"] = _colour(head[12]) if head[14] else None
    fonts = [n for n, (k, v) in enumerate(seg) if k == "str" and v == "Tahoma"]
    if kind == "text":
        text = seg[fonts[0] - 1][1] if seg[fonts[0] - 1][0] == "str" else ""      # an empty text has no string
        obj.update(text=text.strip(), **_font(seg[fonts[0] + 1][1]))
    elif kind == "goto":
        obj.update(text=strs[0], target=_words(seg[-1][1])[-3], **_font(seg[fonts[0] + 1][1]))
    elif kind == "setbit":
        obj.update(text=strs[0], address=next(s for s in reversed(strs) if s.startswith("_")),
                   **_font(seg[fonts[0] + 1][1]))
    elif kind in ("number", "input"):
        fmt = strs[0]
        obj.update(format=fmt, decimals=len(fmt.split(".")[1]) if "." in fmt else 0,
                   address=next(s for s in strs if s.startswith("_")), **_font(seg[fonts[0] + 1][1]))
        if kind == "input":
            obj["max"], obj["min"] = _limits(seg)
    elif kind in ("lamp", "list"):
        obj["address"] = next(s for s in strs if s.startswith("_"))
        states = []
        for f in fonts:                           # text, font name, font fields, value
            text_at = f - 1
            if seg[text_at][0] != "str" or seg[f + 2][0] != "str":
                continue
            before = _words(seg[text_at - 1][1])
            states.append(dict(value=int(seg[f + 2][1]), text=seg[text_at][1],
                               bg=(_colour(before[-22]) if before[-20] else None) if kind == "lamp" else obj["bg"],
                               **_font(seg[f + 1][1])))
        obj["states"] = states
    return obj


class Panel:
    """The screens of a Coolmay panel project."""

    def __init__(self, path):
        """path: a .tpf file, or its content as bytes."""
        if isinstance(path, (bytes, bytearray, memoryview)):
            blob = bytes(path)
        else:
            with open(path, "rb") as f:
                blob = f.read()
        if blob[:4] != b"vxpm":
            raise ValueError("it is not a Coolmay HMI project file (.tpf)")
        data = zlib.decompress(blob[4:])
        if not data.startswith(b"VX-HMI"):
            raise ValueError("it is a .tpf file, but not in the Coolmay VX-HMI format this reads")
        self.model, _ = _lstr(data, 136)
        self.title, _ = _lstr(data, 158)
        m = re.search("Init Scene Group\0".encode("utf-16le"), data)
        if not m:
            raise ValueError("no scene group found in the .tpf file")
        p = m.end()
        count = struct.unpack_from("<I", data, p + 6)[0]
        p += 14
        self.screens = []
        for _ in range(count):
            name, q = _lstr(data, p)
            hdr = struct.unpack_from(_SCREEN_HDR, data, q)
            q += struct.calcsize(_SCREEN_HDR)
            number, bg, nbytes, nobj = hdr[2], hdr[6], hdr[10], hdr[11]
            end = q - 4 + nbytes
            objects = []
            for _ in range(nobj):
                cls, sub, length = struct.unpack_from("<HHI", data, q)
                objects.append(_decode(cls, sub, data[q + 8:q + 8 + length]))
                q += 8 + length
            if q + 2 != end:
                raise ValueError(f"screen {name!r} did not parse cleanly")
            self.screens.append({"number": number, "name": name, "bg": _colour(bg), "objects": objects})
            p = end
        self.width, self.height = 800, 480
        self.start = self.screens[0]["number"]

    def screen(self, ref):
        return next(s for s in self.screens if ref in (s["number"], s["name"]))

    def addresses(self):
        """Every device address the panel reads or writes, e.g. '_400002'."""
        return sorted({o["address"] for s in self.screens for o in s["objects"] if "address" in o})

    def to_json(self):
        return {"model": self.model, "title": self.title, "width": self.width, "height": self.height,
                "start": self.start, "screens": self.screens}


def modbus_target(address):
    """('coil' | 'register', 0-based position) for a panel address. 3x (input
    registers) and 4x (holding registers) are taken to be the same table on the
    controller, which is an assumption."""
    kind, number = address[1], int(address[2:])
    if kind == "0":
        return "coil", number - 1
    if kind in "34":
        return "register", number - 1
    raise ValueError(f"unsupported panel address {address!r}")


def unresolved(panel, ctl):
    """Panel addresses that the controller program does not map."""
    missing = []
    for a in panel.addresses():
        kind, pos = modbus_target(a)
        table = ctl.coils if kind == "coil" else ctl.registers
        wide = kind == "register" and pos - 1 in table and table[pos - 1].dtype in (13, 14, 50)
        if pos not in table and not wide:
            missing.append(a)
    return missing


class Operator:
    """Someone at the panel: reads what its objects show and touches them, against
    a running controller. Values travel as the panel's Modbus reads and writes."""

    def __init__(self, panel, ctl):
        self.panel, self.ctl = panel, ctl
        self.screen = panel.start

    def find(self, address=None, kind=None, text=None, screen=None):
        """The one object on a screen (default: the one showing) that matches."""
        objs = [o for o in self.panel.screen(screen or self.screen)["objects"]
                if (address is None or o.get("address") == address) and (kind is None or o["kind"] == kind)
                and (text is None or o.get("text") == text)]
        if len(objs) != 1:
            raise LookupError(f"{len(objs)} objects match {(address, kind, text)} on screen {screen or self.screen}")
        return objs[0]

    def _entry(self, address):
        kind, pos = modbus_target(address)
        return kind, pos, (self.ctl.coils if kind == "coil" else self.ctl.registers).get(pos)

    def read(self, address):
        """Raw value behind an address, or None if the program does not map it."""
        kind, pos, e = self._entry(address)
        if e is None:
            return None
        return self.ctl.read_coil(pos) if kind == "coil" else self.ctl._mb_raw(e)

    def write(self, address, value):
        kind, pos, e = self._entry(address)
        if e is None:
            raise KeyError(f"the program does not map {address}")
        (self.ctl.write_coil if kind == "coil" else self.ctl.write_register)(pos, value)

    def shown(self, obj):
        """Text the object displays now ('----' for an unmapped address, None for a
        lamp or list whose value has no state)."""
        if isinstance(obj, str):
            obj = self.find(obj)
        v = self.read(obj["address"]) if "address" in obj else None
        if obj["kind"] in ("number", "input"):
            return "----" if v is None else f"{v / 10 ** obj['decimals']:.{obj['decimals']}f}"
        if obj["kind"] in ("lamp", "list"):
            return next((s["text"] for s in obj["states"] if s["value"] == v), None)
        return obj.get("text")

    def goto(self, text):
        """Touch a screen-change button by its caption."""
        self.screen = self.find(kind="goto", text=text)["target"]

    def enter(self, address, text):
        """Type a number into an input field."""
        obj = self.find(address, "input")
        value = float(text)
        if (obj["min"] is not None and value < obj["min"]) or (obj["max"] is not None and value > obj["max"]):
            raise ValueError(f"the panel does not accept {text} for {address} ({obj['min']} .. {obj['max']})")
        self.write(address, round(value * 10 ** obj["decimals"]))

    def choose(self, address, text):
        """Pick an entry of an option list by its caption."""
        obj = self.find(address, "list")
        self.write(address, next(s["value"] for s in obj["states"] if s["text"] == text))

    def press(self, text, cycles=3):
        """Hold a momentary button for a few controller cycles."""
        obj = self.find(kind="setbit", text=text)
        self.write(obj["address"], 1)
        for _ in range(cycles):
            self.ctl.step()
        self.write(obj["address"], 0)
