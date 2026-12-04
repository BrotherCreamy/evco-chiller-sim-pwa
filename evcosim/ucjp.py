"""Read and write UNI-PRO 3 project files (.ucjp).

Container format (reverse engineered from project files):
21-byte header (magic KQYV1, CRC32 and length of the payload, CRC32 and length of
the XML), then the XML compressed with LZRW1 and XORed with 0xAA.
"""
import struct
import zlib

MAGIC = b"KQYV1"
HDR_LEN = 21


def _lzrw1_decompress(src: bytes) -> bytes:
    flag = struct.unpack_from("<I", src, 0)[0]
    if flag == 1:
        return src[4:]
    if flag != 0:
        raise ValueError(f"unknown LZRW1 flag {flag:#x}")
    out = bytearray()
    pos, n = 4, len(src)
    while pos < n:
        control = src[pos] | (src[pos + 1] << 8)
        pos += 2
        for i in range(16):
            if pos >= n:
                break
            if control >> i & 1:
                b0, b1 = src[pos], src[pos + 1]
                pos += 2
                length = (b0 & 0x0F) + 1
                offset = b1 | ((b0 & 0xF0) << 4)
                if offset == 0 or offset > len(out):
                    raise ValueError(f"bad copy offset {offset} at {pos - 2}")
                start = len(out) - offset
                if offset >= length:
                    out += out[start:start + length]
                else:
                    for k in range(length):
                        out.append(out[start + k])
            else:
                out.append(src[pos])
                pos += 1
    return bytes(out)


def unpack(blob: bytes) -> bytes:
    """Return the project XML (bytes, with BOM) held in a .ucjp file."""
    if blob[:3] == b"\xef\xbb\xbf" or blob[:5] == b"<?xml":
        return blob  # UNI-PRO sometimes saves plain XML
    if blob[:5] != MAGIC:
        raise ValueError(f"not a .ucjp file: magic {blob[:5]!r}")
    crc_payload, payload_len, crc_xml, xml_len = struct.unpack_from("<IIII", blob, 5)
    payload = blob[HDR_LEN:]
    if len(payload) != payload_len or zlib.crc32(payload) != crc_payload:
        raise ValueError("corrupt .ucjp: payload length or CRC mismatch")
    xml = _lzrw1_decompress(bytes(b ^ 0xAA for b in payload))
    if len(xml) != xml_len or zlib.crc32(xml) != crc_xml:
        raise ValueError("corrupt .ucjp: XML length or CRC mismatch")
    return xml


def read_xml(path) -> str:
    """Decoded project XML as text, from a .ucjp or an already unpacked .xml."""
    with open(path, "rb") as f:
        return unpack(f.read()).decode("utf-8-sig")


# ---------------------------------------------------------------------------------------------
# Writing project files and editing project properties
# ---------------------------------------------------------------------------------------------
def _lzrw1_compress(src: bytes) -> bytes:
    """LZRW1 as UNI-PRO writes it (same output, byte for byte)."""
    n = len(src)
    dst = bytearray(struct.pack("<I", 0))
    hash_tab = [-1] * 4096
    control = control_bits = 0
    control_pos = len(dst)
    dst += b"\0\0"
    p = 0
    last = n - 16                      # beyond this only literals are written
    while True:
        if p > last:
            if p == n:
                break
            dst.append(src[p])
            p += 1
            control >>= 1
            control_bits += 1
        else:
            index = ((40543 * ((((src[p] << 4) ^ src[p + 1]) << 4) ^ src[p + 2])) >> 4) & 0xFFF
            cand = hash_tab[index]
            hash_tab[index] = p
            offset = p - cand
            if cand < 0 or offset > 4095 or offset == 0 or src[cand:cand + 3] != src[p:p + 3]:
                dst.append(src[p])
                p += 1
                control >>= 1
                control_bits += 1
            else:
                length = 3
                while length < 16 and src[cand + length] == src[p + length]:
                    length += 1
                dst.append(((offset & 0xF00) >> 4) + (length - 1))
                dst.append(offset & 0xFF)
                p += length
                control = (control >> 1) | 0x8000
                control_bits += 1
        if control_bits == 16:
            dst[control_pos] = control & 0xFF
            dst[control_pos + 1] = control >> 8
            control_pos = len(dst)
            dst += b"\0\0"
            control = control_bits = 0
    control >>= 16 - control_bits
    dst[control_pos] = control & 0xFF
    dst[control_pos + 1] = control >> 8
    if control_pos + 2 == len(dst):
        del dst[-2:]
    if len(dst) > n + 4:
        return struct.pack("<I", 1) + src
    return bytes(dst)


def pack(xml: bytes) -> bytes:
    """The .ucjp file holding this project XML (bytes, with BOM)."""
    payload = bytes(b ^ 0xAA for b in _lzrw1_compress(xml))
    return MAGIC + struct.pack("<IIII", zlib.crc32(payload), len(payload), zlib.crc32(xml), len(xml)) + payload


import re  # noqa: E402

_ROOT = re.compile(r"<Page>\r\n<ID>\d+</ID>\r\n<FATHER>0</FATHER>\r\n<PropCnt>(.*?)</PropCnt>", re.S)
# project properties that follow from the controller model
_HARDWARE_PROP = re.compile(r"^(HwController|PrjCRNCode|PrjEnableETHUart|PrjEnableEPoCAOnPanels|PrjDebugMedium|E_TCPIP_\w+)$")
_PROP = re.compile(r"<(\w+)><type>.*?</\1>", re.S)


def _root(text):
    m = _ROOT.search(text)
    if not m:
        raise ValueError("no project properties found")
    return m.start(1), m.end(1)


def project_property(text, name):
    """A property of the project itself (PrjName, PrjCRNCode, ...), or None if it has none."""
    s, e = _root(text)
    m = re.search(r"<" + name + r"><type>[^<]*</type>(?:<value>(.*?)</value>|<value/>)", text[s:e], re.S)
    return None if m is None else (m.group(1) or "")


def set_project_property(text, name, value, raw=False):
    """Set a property of the project itself. raw=True takes a value that is already XML-escaped."""
    s, e = _root(text)
    pat = re.compile(r"(<" + name + r"><type>[^<]*</type>)(<value>.*?</value>|<value/>)", re.S)
    m = pat.search(text, s, e)
    if not m:
        raise KeyError(name)
    if not raw and re.search(r"[<>&]", value):
        raise ValueError("the value must not contain <, > or &")
    return text[:m.start(2)] + ("<value>" + value + "</value>" if value else "<value/>") + text[m.end(2):]


def hardware_profile(text):
    """{property name: its XML, verbatim} for every project property that depends on the controller model."""
    s, e = _root(text)
    return {m.group(1): m.group(0) for m in _PROP.finditer(text, s, e) if _HARDWARE_PROP.match(m.group(1))}


def apply_hardware(text, profile):
    """Make a project's controller-dependent properties those of a profile taken from another
    project: its controller selection, Ethernet settings and the like. The property bag is kept
    in its (case-insensitive) alphabetical order. The program itself is not touched, so it may
    use terminals or functions the new controller lacks."""
    s, e = _root(text)
    bag = text[s:e]
    props = [(m.group(1), m.group(0)) for m in _PROP.finditer(bag)]
    if "".join(x for _, x in props) != bag:
        raise ValueError("unexpected content between project properties")
    kept = [(n, x) for n, x in props if not _HARDWARE_PROP.match(n)]
    merged = sorted(kept + list(profile.items()), key=lambda p: p[0].lower())
    return text[:s] + "".join(x for _, x in merged) + text[e:]


def write_xml(text, path):
    """Save decoded project XML (text) as a .ucjp file."""
    with open(path, "wb") as f:
        f.write(pack(("﻿" + text).encode("utf-8")))
