"""The controller's built-in display (128 x 64 LCD), driven from the project's own pages.

Pages, widgets, bindings and the Previous/Next ring are read from the project
file. What is modelled here and not taken from EVCO: the key handling in
press(), and the glyph shapes used by render() (the real font is in the firmware).
"""
import xml.etree.ElementTree as ET

from .project import ANALOG

# widget Idx code -> entity type
IDX_TYPES = {15120: "VarPar", 15130: "VarPers", 15136: "VarVar", 15146: "VarFix", 15152: "AIn",
             15154: "DIn", 15155: "DOut", 15153: "AOut"}
WIDTH, HEIGHT = 128, 64


class Widget:
    def __init__(self, hmi, el):
        self.hmi = hmi
        self.kind = el.tag
        a = el.attrib
        self.name = a.get("Name", "")
        self.left, self.top = int(a.get("Left", 0)), int(a.get("Top", 0))
        self.width, self.height = int(a.get("Width", 0)), int(a.get("Height", 0))
        self.align = int(a.get("Align", 0))             # 0 left, 1 centre, 2 right
        self.inverse = a.get("Mode") == "1"
        self.fontsize = int(a.get("Fontsize", 64))
        self.editable = a.get("Edit") == "1"
        self.focusindex = int(a.get("Focusindex", 0))
        self.entity_name = a.get("EntityName")
        self.decimals = int(a.get("Decimals", 0))
        self.dtype = int(a.get("Type", 0))
        self.min, self.max = float(a.get("Min", 0)), float(a.get("Max", 0))
        self.label = a.get("Eng") or (el.text or "").strip()
        self.options = {}      # combo: index -> text
        self.icons = {}        # combo: index -> (width, height, hex bitmap)
        for child in el:
            idx = int(child.attrib.get("Index", 0))
            if child.tag == "textcombo":
                self.options[idx] = child.attrib.get("Eng") or (child.text or "").strip()
            elif child.tag == "iconcombo":
                self.icons[idx] = (int(child.attrib["Width"]), int(child.attrib["Height"]), (child.text or "").strip())
        self.entity = None
        self.problem = None
        if self.entity_name is not None:
            self._bind(int(a.get("Idx", 0)), int(a.get("Subidx", -1)))

    def _bind(self, idx, subidx):
        prj = self.hmi.ctl.project
        typ = IDX_TYPES.get(idx)
        hits = [e for e in prj.blocks(typ) if e.int("subidx", -2) == subidx] if typ else []
        if len(hits) == 1:
            self.entity = hits[0]
            if self.entity.name != self.entity_name:
                self.problem = (f"bound by Idx/Subidx to {self.entity.name!r} but EntityName says "
                                f"{self.entity_name!r}")
            return
        names = sorted(e.name for e in hits)
        self.problem = (f"Idx {idx} Subidx {subidx} is shared by {len(hits)} entities ({', '.join(names)})"
                        if hits else f"Idx {idx} Subidx {subidx} matches no entity")
        named = [e for e in (hits or prj.blocks()) if e.name == self.entity_name]
        self.entity = named[0] if len(named) == 1 else None

    # ------------------------------------------------------------------ value
    @property
    def raw(self):
        if self.entity is None:
            return None
        v = self.hmi.ctl.get(self.entity)
        if isinstance(v, list):
            v = v[0]
        return v

    @property
    def text(self):
        """What the widget shows."""
        if self.kind == "text":
            return self.label
        v = self.raw
        if v is None:
            return "?"
        if isinstance(v, tuple):
            if v[1]:
                return "Err"
            v = v[0]
        if self.kind == "combo":
            if self.options:
                return self.options.get(v, "")
            return f"<icon {v}>" if v in self.icons else ""
        if self.dtype == 50:
            return ".".join(str((v >> s) & 0xFF) for s in (24, 16, 8, 0))
        return f"{v / 10 ** self.decimals:.{self.decimals}f}"

    def __repr__(self):
        return f"<{self.kind} {self.name} {self.entity_name or ''} {self.text!r}>"


class Page:
    def __init__(self, hmi, entity):
        root = ET.fromstring(entity.get("source").encode("utf-8"))
        self.entity = entity
        self.number = int(root.attrib["Id"])
        self.name = root.attrib.get("Name", "")
        self.previous, self.next = int(root.attrib["Previous"]), int(root.attrib["Next"])
        self.timeout_page = int(root.attrib.get("TimeoutPageId", 1))
        self.widgets = [Widget(hmi, el) for el in root if el.tag in ("text", "var", "combo")]

    @property
    def fields(self):
        """Editable widgets in focus order."""
        return sorted((w for w in self.widgets if w.editable and w.focusindex > 0), key=lambda w: w.focusindex)


class Hmi:
    def __init__(self, ctl, start_page=1):
        self.ctl = ctl
        self.pages = {n: Page(self, e) for n, e in sorted(ctl.project.pages().items())}
        self.number = start_page if start_page in self.pages else min(self.pages, default=None)   # None: no pages
        self.focus = None        # index into page.fields, or None
        self.editing = False
        self._draft = None

    # ------------------------------------------------------------------ navigation
    @property
    def page(self):
        return self.pages[self.number]

    def goto(self, page):
        """Show a page, by number or name."""
        if isinstance(page, str):
            page = next(n for n, p in self.pages.items() if p.name == page)
        self.number = page
        self.focus, self.editing = None, False
        return self.page

    def next(self):
        return self.goto(self.page.next)

    def previous(self):
        return self.goto(self.page.previous)

    def ring(self, start=1):
        """Page numbers reached by pressing >> repeatedly from the start page."""
        seen, n = [], start
        while n not in seen:
            seen.append(n)
            n = self.pages[n].next
        return seen

    # ------------------------------------------------------------------ reading the screen
    def lines(self):
        """Visible text top to bottom, left to right: [(top, left, text), ...]."""
        items = [(w.top, w.left, w.text) for w in self.page.widgets if w.text]
        return sorted(items)

    def text(self):
        return "\n".join(t for _, _, t in self.lines())

    def widget(self, ref):
        """A widget on the current page, by entity name or widget name."""
        for w in self.page.widgets:
            if ref in (w.entity_name, w.name) or (w.entity is not None and w.entity.name == ref):
                return w
        raise KeyError(f"page {self.number} ({self.page.name}) has no widget for {ref!r}")

    def shown(self, ref):
        return self.widget(ref).text

    # ------------------------------------------------------------------ operator actions
    def enter(self, ref, value):
        """Type a value into an editable field, as the operator would.

        value is in display units for a number (15.5) or the option text / index
        for a combo. The widget's Min/Max limit what can be entered.
        """
        w = self.widget(ref)
        if not w.editable:
            raise ValueError(f"{ref!r} is read-only on page {self.page.name}")
        if w.kind == "combo":
            if isinstance(value, str):
                value = next(i for i, t in w.options.items() if t == value)
            raw = int(value)
        else:
            raw = round(float(value) * 10 ** w.decimals)
        lo, hi = self.limits(w)
        if not lo <= raw <= hi:
            raise ValueError(f"{raw} is outside the field's range {lo}..{hi} ({ref} on page {self.page.name})")
        self.ctl.set(w.entity, raw)

    def limits(self, w):
        """Raw (min, max) the operator can set on an editable widget."""
        if w.kind == "combo":
            return int(w.min), int(w.max)
        if w.dtype == 50:
            return 0, 0xFFFFFFFF
        return round(w.min * 10 ** w.decimals), round(w.max * 10 ** w.decimals)

    def press(self, key):
        """Keypad model (ASSUMED): left/right change page; up/down move the focus,
        or change the value while editing; enter starts and confirms an edit; esc cancels."""
        fields = self.page.fields
        if self.editing:
            w = fields[self.focus]
            lo, hi = self.limits(w)
            if key in ("up", "down"):
                self._draft = min(hi, max(lo, self._draft + (1 if key == "up" else -1)))
            elif key == "enter":
                self.ctl.set(w.entity, self._draft)
                self.editing = False
            elif key == "esc":
                self.editing = False
        elif key == "right":
            self.next()
        elif key == "left":
            self.previous()
        elif key in ("up", "down") and fields:
            step = 1 if key == "down" else -1
            self.focus = 0 if self.focus is None else (self.focus + step) % len(fields)
        elif key == "enter" and fields:
            self.focus = self.focus or 0
            w = fields[self.focus]
            raw = w.raw
            self._draft = raw[0] if isinstance(raw, tuple) else raw
            self.editing = True
        elif key == "esc":
            self.goto(self.page.timeout_page)
        else:
            raise ValueError(f"unknown key {key!r}") if key not in ("up", "down", "enter", "esc") else None

    # ------------------------------------------------------------------ checks and drawing
    def check(self):
        """Static problems in the pages, as UNI-PRO's UI check would care about."""
        problems = []
        for n, p in self.pages.items():
            if p.previous not in self.pages or p.next not in self.pages:
                problems.append(f"page {n} {p.name}: Previous/Next points at a missing page")
            seen = {}
            for w in p.widgets:
                if w.entity_name is None:
                    continue
                if w.entity is None:
                    problems.append(f"page {n} {p.name}: {w.name} is not linked to any entity ({w.entity_name})")
                elif w.problem:
                    problems.append(f"page {n} {p.name}: {w.name} {w.problem}")
                elif w.entity.id not in p.entity.ids:
                    problems.append(f"page {n} {p.name}: {w.name} ({w.entity_name}) missing from the page's entity list")
                if w.editable:
                    if w.focusindex in seen:
                        problems.append(f"page {n} {p.name}: {w.name} and {seen[w.focusindex]} share Focusindex {w.focusindex}")
                    seen[w.focusindex] = w.name
        return problems

    def render(self, scale=1):
        """The current page as a 1-bit PIL image (lit pixels are 0)."""
        from PIL import Image
        from .font5x7 import font_scale, glyph, text_width
        img = Image.new("1", (WIDTH, HEIGHT), 1)
        pix = img.load()

        def plot(x, y, v):
            if 0 <= x < WIDTH and 0 <= y < HEIGHT:
                pix[x, y] = v
        focused = self.page.fields[self.focus] if self.focus is not None and self.page.fields else None
        for w in self.page.widgets:
            raw = w.raw
            if w.kind == "combo" and w.icons and not w.options:
                key = raw[0] if isinstance(raw, tuple) else raw
                if key in w.icons:
                    iw, ih, hexmap = w.icons[key]
                    data = bytes.fromhex(hexmap)
                    stride = (iw + 7) // 8
                    for y in range(ih):
                        for x in range(iw):
                            if data[y * stride + x // 8] >> (7 - x % 8) & 1:
                                plot(w.left + x, w.top + y, 0)
                continue
            text = w.text
            inverse = w.inverse or w is focused
            sx, sy = font_scale(w.fontsize)
            if inverse and w.width:
                for y in range(w.top, w.top + (8 if sy == 1 else w.height)):
                    for x in range(w.left, w.left + w.width):
                        plot(x, y, 0)
            if not text:
                continue
            tw = text_width(text, sx)
            x = w.left if w.align == 0 else w.left + (w.width - tw) // 2 if w.align == 1 else w.left + w.width - tw
            x = max(0, x)
            for ch in text:
                adv, rows = glyph(ch, sx, sy)
                for r, bits in enumerate(rows):
                    c = 0
                    while bits:
                        if bits & 1:
                            plot(x + c, w.top + r, 1 if inverse else 0)
                        bits >>= 1
                        c += 1
                x += adv
        return img.resize((WIDTH * scale, HEIGHT * scale)) if scale != 1 else img
