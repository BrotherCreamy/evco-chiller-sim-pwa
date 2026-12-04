"""Entity model of a UNI-PRO 3 project.

The XML is a flat list of entities, each with an ID, a FATHER and a typed
property bag. Blocks (Algo, Var*, Timer, DIn/DOut/AIn/AOut) own ValIn and
ValOut ports; a ValIn points at the ValOut that feeds it.
"""
import collections
import re
from html import unescape

from . import ucjp

_ENT_RE = re.compile(
    r"<([A-Za-z_]\w*)>\r\n<ID>(\d+)</ID>\r\n<FATHER>(\d+)</FATHER>\r\n<PropCnt>(.*?)</PropCnt>"
    r"(.*?)(?=<[A-Za-z_]\w*>\r\n<ID>|\Z)", re.S)
_PROP_RE = re.compile(r"<(\w+)><type>([^<]*)</type>(?:<value>(.*?)</value>|<value/>)", re.S)

VAR_TYPES = ("VarVar", "VarPers", "VarPar", "VarFix")
IO_TYPES = ("DIn", "DOut", "AIn", "AOut")
BLOCK_TYPES = ("Algo", "Timer") + VAR_TYPES + IO_TYPES

# CJ_DATA_TYPE codes -> C type
CTYPES = {1: "CJ_BIT", 2: "CJ_BYTE", 5: "CJ_LED", 8: "CJ_WORD", 9: "CJ_SHORT", 10: "CJ_ANALOG",
          13: "CJ_DWORD", 14: "CJ_LONG", 50: "CJ_IP_ADDRESS"}
ANALOG = 10


class Entity:
    __slots__ = ("type", "id", "father", "props", "source", "sinks", "ids")

    def __init__(self, typ, eid, father, props):
        self.type, self.id, self.father, self.props = typ, eid, father, props
        self.source = None   # ValIn: id of the ValOut feeding it
        self.sinks = []      # ValOut: ids of the ValIns it feeds
        self.ids = []        # PgEIML: ids of the entities its widgets use

    @property
    def name(self):
        return self.props.get("name", "")

    def get(self, key, default=None):
        return self.props.get(key, default)

    def int(self, key, default=0):
        v = self.props.get(key, "")
        try:
            return int(v)
        except ValueError:
            return default

    @property
    def dtype(self):
        return self.int("dataType") if self.type in ("ValIn", "ValOut") else self.int("type")

    @property
    def dim(self):
        return max(1, self.int("dim" if self.type in ("ValIn", "ValOut") else "array", 1))

    def __repr__(self):
        return f"<{self.type} {self.name} {self.id}>"


class Project:
    def __init__(self, path=None, xml=None, file=None):
        """A project from a .ucjp file, or from its decoded XML text (xml=..., with the
        file's name in file=... if it has one)."""
        if xml is None:
            xml = ucjp.read_xml(path)
        self.file = str(file if file is not None else path or "")
        self.xml = text = xml
        self.ents = {}
        self.order = []
        for m in _ENT_RE.finditer(text):
            typ, eid, father, props, tail = m.groups()
            p = {pm.group(1): unescape(pm.group(3) or "") for pm in _PROP_RE.finditer(props)}
            e = Entity(typ, eid, father, p)
            if typ == "ValIn":
                s = re.search(r"<ValOutPtr>(\d+)</ValOutPtr>", tail)
                e.source = s.group(1) if s and s.group(1) != "0" else None
            elif typ == "ValOut":
                s = re.search(r"<ValInPtrs>(.*?)</ValInPtrs>", tail, re.S)
                e.sinks = re.findall(r"<ID>(\d+)</ID>", s.group(1)) if s else []
            elif typ == "PgEIML":
                s = re.search(r"<Entities>(.*?)</Entities>", tail, re.S)
                e.ids = re.findall(r"<ID>(\d+)</ID>", s.group(1)) if s else []
            self.ents[eid] = e
            self.order.append(eid)
        if not self.ents:
            raise ValueError(f"no entities found in {self.file or 'the project'}")
        self.children = collections.defaultdict(list)
        for eid in self.order:
            self.children[self.ents[eid].father].append(eid)
        for e in self.ents.values():   # drop pointers to entities that do not exist
            if e.source is not None and e.source not in self.ents:
                e.source = None
        self.root = next(e for e in self.ents.values() if e.father not in self.ents)
        self.name = self.root.get("PrjName", "")
        self.controller_code = self.root.get("PrjCRNCode", "")

    # ------------------------------------------------------------------ lookup
    def ins(self, eid):
        return [self.ents[c] for c in self.children[eid] if self.ents[c].type == "ValIn"]

    def outs(self, eid):
        return [self.ents[c] for c in self.children[eid] if self.ents[c].type == "ValOut"]

    def owner(self, port):
        return self.ents[port.father]

    def path(self, eid):
        parts = []
        cur = self.ents[eid].father
        while cur in self.ents:
            parts.append(self.ents[cur].name)
            cur = self.ents[cur].father
        return "/".join(reversed(parts))

    def blocks(self, *types):
        types = types or BLOCK_TYPES
        return [self.ents[i] for i in self.order if self.ents[i].type in types]

    def find(self, name, types=BLOCK_TYPES):
        """The one block with this name. A name used by several blocks (library
        internals such as 'prev') can be given as 'Macro/name' or a longer path tail."""
        leaf = name.rsplit("/", 1)[-1]
        hits = [e for e in self.blocks(*types) if e.name == leaf]
        if "/" in name:
            hits = [e for e in hits if (self.path(e.id) + "/" + e.name).endswith("/" + name)]
        if len(hits) != 1:
            where = ", ".join(self.path(e.id) for e in hits[:6])
            raise KeyError(f"{name!r}: {len(hits)} blocks match" + (f" ({where})" if hits else ""))
        return hits[0]

    def pages(self):
        """HMI pages by page number."""
        return {e.int("pgnumber"): e for e in self.ents.values() if e.type == "PgEIML"}


def parse_value(text, dtype, dim=1):
    """Initial value of a variable as a list of raw integers (length dim).

    The project stores raw values, sometimes written with a trailing '.0'
    ('150.0' with precision 1 is raw 150, shown as 15.0). Arrays are 'i=v,...'.
    IP addresses are stored a.b.c.d with a in the top byte.
    """
    def one(s):
        s = s.strip()
        if not s:
            return 0
        if dtype == 50 and s.count(".") == 3:
            a, b, c, d = (int(x) for x in s.split("."))
            return (a << 24) | (b << 16) | (c << 8) | d
        return int(float(s))
    vals = [0] * dim
    if "=" in text:
        for item in text.split(","):
            k, _, v = item.partition("=")
            if k.strip().isdigit() and int(k) < dim:
                vals[int(k)] = one(v)
    else:
        vals[0] = one(text)
    return vals
