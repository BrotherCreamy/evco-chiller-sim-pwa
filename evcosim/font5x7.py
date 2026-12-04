"""A plain 5 x 7 dot-matrix font (5 x 8 with descenders) in a 6 x 8 cell, for drawing the display.

This is the common character-LCD glyph set, not EVCO's own font (which is in
the controller firmware), so individual letter shapes can differ from the real
screen. Cell sizes match the project's pages: 6 x 8 for normal text and
12 x 24 for the large figures.
"""
# five column bytes per character from 0x20, bit 0 = top row
_COLS = bytes.fromhex(
    "0000000000" "00005F0000" "0007000700" "147F147F14" "242A7F2A12" "2313086462" "3649552250" "0005030000"
    "001C224100" "0041221C00" "14083E0814" "08083E0808" "0050300000" "0808080808" "0060600000" "2010080402"
    "3E5149453E" "00427F4000" "4261514946" "2141454B31" "1814127F10" "2745454539" "3C4A494930" "0171090503"
    "3649494936" "064949291E" "0036360000" "0056360000" "0814224100" "1414141414" "0041221408" "0201510906"
    "324979413E" "7E1111117E" "7F49494936" "3E41414122" "7F4141221C" "7F49494941" "7F09090901" "3E4149497A"
    "7F0808087F" "00417F4100" "2040413F01" "7F08142241" "7F40404040" "7F020C027F" "7F0408107F" "3E4141413E"
    "7F09090906" "3E4151215E" "7F09192946" "4649494931" "01017F0101" "3F4040403F" "1F2040201F" "3F4038403F"
    "6314081463" "0708700807" "6151494543" "007F414100" "0204081020" "0041417F00" "0402010204" "4040404040"
    "0001020400" "2054545478" "7F48444438" "3844444420" "384444487F" "3854545418" "087E090102" "0C5252523E"
    "7F08040478" "00447D4000" "2040443D00" "7F10284400" "00417F4000" "7C04180478" "7C08040478" "3844444438"
    "7C14141408" "081414187C" "7C08040408" "4854545420" "043F444020" "3C4040207C" "1C2040201C" "3C4030403C"
    "4428102844" "0C5050503C" "4464544C44" "0008364100" "00007F0000" "0041360800" "0804081008")
# letters with descenders use the eighth row of the cell
_EXTRA = {"°": bytes.fromhex("0006090906"), "✓": bytes.fromhex("1020100804"),
          "g": bytes.fromhex("18A4A4A47C"), "j": bytes.fromhex("4080807D00"), "p": bytes.fromhex("FC24242418"),
          "q": bytes.fromhex("18242424FC"), "y": bytes.fromhex("1CA0A0A07C")}


def font_scale(fontsize):
    """(x, y) magnification for a widget's Fontsize attribute: 64 is the 6 x 8 font;
    74 is taken to be 12 x 24, which is what the large widgets' boxes are sized for."""
    return (1, 1) if fontsize in (0, 64) else (2, 3)


def glyph(ch, sx=1, sy=1):
    """(advance, rows): rows are bit masks, bit n = pixel in column n."""
    code = ord(ch)
    cols = _EXTRA.get(ch) or (_COLS[(code - 32) * 5:(code - 32) * 5 + 5] if 32 <= code < 127 else _COLS[155:160])
    rows = []
    for r in range(8):
        bits = 0
        for c in range(5):
            if cols[c] >> r & 1:
                bits |= ((1 << sx) - 1) << (c * sx)
        rows += [bits] * sy
    return 6 * sx, rows


def text_width(text, sx=1):
    return 6 * sx * len(text) - sx if text else 0
