"""A flat blank as a DXF: what a cutting table cuts and a press brake bends.

``export_flat_pattern`` writes its file with this, from the exact loops
:mod:`.plate_outline` reads (no SolidWorks export runs, COM pitfall #57). DXF
R12 (``AC1009``), ASCII, one unit a millimetre, no handles: the oldest DXF,
which every CAD, nesting and cutting program reads. R12 has no units header
(``$INSUNITS`` came with R2000), so a reader takes the numbers as millimetres,
as cutting software does by default.

- **Cuts** are closed contours on layer ``0``, and nothing else is there: a
  full circle is a CIRCLE, any other loop a closed POLYLINE whose vertices carry
  their arcs as bulges (``tan(sweep / 4)``, exact, never sampled). The holes
  come first, then the outline, as a laser cuts them; outlines run
  counter-clockwise, holes clockwise.
- **Bends**, when written, are kept off the cut layer: each bend line a LINE
  from one end to the other on ``BEND_UP`` (the sheet bends toward the viewer)
  or ``BEND_DOWN``, carrying XDATA of the application ``SOLIDWORKS_MCP``:
  ``UP`` or ``DOWN``, the bend angle in degrees and the inner radius in mm;
  and a note beside it on ``BEND_NOTES`` (``UP 90° R2``) for a person reading
  the drawing. Up lines are dashed, down lines dash-dotted.

The file is the same bytes for the same blank: nothing in it depends on when
or where it was written.

Example:
    >>> square = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0)]
    >>> text = blank_dxf(square, []).decode("ascii")
    >>> text.splitlines()[:4], text.count("VERTEX"), text.rstrip().endswith("EOF")
    (['  0', 'SECTION', '  2', 'HEADER'], 4, True)
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from . import plate_outline as po

#: The layer every cut is on, and nothing else.
CUT_LAYER = "0"
#: A bend line's layer: the sheet bends toward the viewer (up) or away (down).
BEND_LAYERS = {True: "BEND_UP", False: "BEND_DOWN"}
#: The layer of the bend notes.
NOTE_LAYER = "BEND_NOTES"
#: The application a bend line's XDATA is registered under.
APP = "SOLIDWORKS_MCP"
#: A bend note's height (mm), and its gap above the line.
NOTE_MM, NOTE_GAP_MM = 3.5, 1.0
#: Each layer's colour (AutoCAD colour index) and line type.
_LAYERS = {
    CUT_LAYER: (7, "CONTINUOUS"),
    BEND_LAYERS[True]: (3, "DASHED"),
    BEND_LAYERS[False]: (1, "DASHDOT"),
    NOTE_LAYER: (8, "CONTINUOUS"),
}
#: Line types: description and dash pattern (mm; a negative length is a gap).
_LINE_TYPES: dict[str, tuple[str, tuple[float, ...]]] = {
    "CONTINUOUS": ("Solid line", ()),
    "DASHED": ("Dashed __ __ __", (12.7, -6.35)),
    "DASHDOT": ("Dash dot __ . __ .", (12.7, -6.35, 0.0, -6.35)),
}
#: Two half arcs make a circle when their bulges are 1 within this.
_CIRCLE_BULGE = 1e-9


def _number(value: float) -> str:
    """A real as DXF text: fixed point, ten decimals at most, no trailing zeros."""
    text = f"{value:.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


class _Writer:
    """DXF group codes and values, line by line."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def put(self, code: int, value: str | int | float) -> None:
        """One group: its code right-aligned in three columns, as AutoCAD writes it."""
        text = value if isinstance(value, str) else _number(float(value))
        self.lines.append(f"{code:>3}")
        self.lines.append(text)

    def point(self, code: int, x: float, y: float) -> None:
        """A point in the drawing's plane (z 0) under ``code`` (10, 11...)."""
        self.put(code, x)
        self.put(code + 10, y)
        self.put(code + 20, 0.0)

    def data(self) -> bytes:
        """The file's bytes, lines ended CR LF."""
        return ("\r\n".join(self.lines) + "\r\n").encode("ascii")


def is_circle(loop: Sequence[po.Vertex]) -> bool:
    """Whether a loop is a full circle: two half arcs turning the same way."""
    return (
        len(loop) == 2
        and all(abs(abs(v[2]) - 1.0) < _CIRCLE_BULGE for v in loop)
        and loop[0][2] * loop[1][2] > 0.0
    )


def bend_note(line: po.BendLine) -> str:
    """A bend's note, as a drawing writes it: ``UP 90%%d R2`` (``%%d`` is DXF's degree sign).

    >>> bend_note(po.BendLine((0.0, 0.0), (1.0, 0.0), False, 119.99999999, 1.5))
    'DOWN 120%%d R1.5'
    """
    angle = _number(round(line.angle, 2))
    radius = _number(round(line.radius, 2))
    return f"{'UP' if line.up else 'DOWN'} {angle}%%d R{radius}"


def layers_of(bends: Sequence[po.BendLine]) -> list[str]:
    """The layers a blank's file uses: the cut layer, then those its bends need."""
    used = [CUT_LAYER]
    for up in (True, False):
        if any(line.up is up for line in bends):
            used.append(BEND_LAYERS[up])
    if bends:
        used.append(NOTE_LAYER)
    return used


def blank_dxf(
    outer: Sequence[po.Vertex],
    holes: Sequence[Sequence[po.Vertex]],
    bends: Sequence[po.BendLine] = (),
) -> bytes:
    """A blank's DXF: its holes and outline on the cut layer, its bends on their own.

    Args:
        outer: The outline, mm (any direction: written counter-clockwise).
        holes: The holes, mm (written clockwise).
        bends: The bend lines to write, in the outline's frame; none for a
            laser's file (nothing then but layer ``0``).

    Returns:
        bytes: The file.
    """
    outline, inner = po.oriented(list(outer), [list(hole) for hole in holes])
    used = layers_of(bends)
    out = _Writer()
    _header(out, po.loop_box(outline))
    _tables(out, used, bool(bends))
    out.put(0, "SECTION")
    out.put(2, "BLOCKS")
    out.put(0, "ENDSEC")
    out.put(0, "SECTION")
    out.put(2, "ENTITIES")
    for loop in [*inner, outline]:
        _contour(out, loop)
    for line in bends:
        _bend(out, line)
    out.put(0, "ENDSEC")
    out.put(0, "EOF")
    return out.data()


def _header(out: _Writer, box: tuple[float, float, float, float]) -> None:
    out.put(0, "SECTION")
    out.put(2, "HEADER")
    out.put(9, "$ACADVER")
    out.put(1, "AC1009")
    out.put(9, "$DWGCODEPAGE")
    out.put(3, "ANSI_1252")
    out.put(9, "$INSBASE")
    out.point(10, 0.0, 0.0)
    out.put(9, "$EXTMIN")
    out.point(10, box[0], box[1])
    out.put(9, "$EXTMAX")
    out.point(10, box[2], box[3])
    out.put(0, "ENDSEC")


def _tables(out: _Writer, layers: list[str], bends: bool) -> None:
    """The line types and layers the file uses, the text style, and the XDATA's application."""
    out.put(0, "SECTION")
    out.put(2, "TABLES")
    kinds = list(dict.fromkeys(_LAYERS[name][1] for name in layers))
    _table(out, "LTYPE", len(kinds))
    for kind in kinds:
        description, pattern = _LINE_TYPES[kind]
        out.put(0, "LTYPE")
        out.put(2, kind)
        out.put(70, "0")
        out.put(3, description)
        out.put(72, "65")
        out.put(73, str(len(pattern)))
        out.put(40, sum(abs(length) for length in pattern))
        for length in pattern:
            out.put(49, length)
    out.put(0, "ENDTAB")
    _table(out, "LAYER", len(layers))
    for name in layers:
        colour, kind = _LAYERS[name]
        out.put(0, "LAYER")
        out.put(2, name)
        out.put(70, "0")
        out.put(62, str(colour))
        out.put(6, kind)
    out.put(0, "ENDTAB")
    _table(out, "STYLE", 1)
    out.put(0, "STYLE")
    out.put(2, "STANDARD")
    out.put(70, "0")
    out.put(40, 0.0)
    out.put(41, 1.0)
    out.put(50, 0.0)
    out.put(71, "0")
    out.put(42, NOTE_MM)
    out.put(3, "txt")
    out.put(4, "")
    out.put(0, "ENDTAB")
    apps = ["ACAD", APP] if bends else ["ACAD"]
    _table(out, "APPID", len(apps))
    for name in apps:
        out.put(0, "APPID")
        out.put(2, name)
        out.put(70, "0")
    out.put(0, "ENDTAB")
    out.put(0, "ENDSEC")


def _table(out: _Writer, name: str, count: int) -> None:
    out.put(0, "TABLE")
    out.put(2, name)
    out.put(70, str(count))


def _contour(out: _Writer, loop: Sequence[po.Vertex]) -> None:
    """One closed cut: a CIRCLE, or a closed POLYLINE with its bulges."""
    if is_circle(loop):
        (ax, ay, _), (bx, by, _) = loop[0], loop[1]
        out.put(0, "CIRCLE")
        out.put(8, CUT_LAYER)
        out.point(10, (ax + bx) / 2.0, (ay + by) / 2.0)
        out.put(40, math.hypot(bx - ax, by - ay) / 2.0)
        return
    out.put(0, "POLYLINE")
    out.put(8, CUT_LAYER)
    out.put(66, "1")
    out.point(10, 0.0, 0.0)
    out.put(70, "1")  # closed
    for x, y, bulge in loop:
        out.put(0, "VERTEX")
        out.put(8, CUT_LAYER)
        out.point(10, x, y)
        if bulge:
            out.put(42, bulge)
    out.put(0, "SEQEND")
    out.put(8, CUT_LAYER)


def _bend(out: _Writer, line: po.BendLine) -> None:
    """A bend line on its layer with its XDATA, and its note beside it."""
    out.put(0, "LINE")
    out.put(8, BEND_LAYERS[line.up])
    out.point(10, *line.start)
    out.point(11, *line.end)
    out.put(1001, APP)
    out.put(1000, "UP" if line.up else "DOWN")
    out.put(1040, line.angle)
    out.put(1040, line.radius)
    # The note reads upright, centred over the line's middle.
    dx, dy = line.end[0] - line.start[0], line.end[1] - line.start[1]
    angle = math.degrees(math.atan2(dy, dx)) if (dx or dy) else 0.0
    if angle > 90.0:
        angle -= 180.0
    elif angle <= -90.0:
        angle += 180.0
    up = (-math.sin(math.radians(angle)), math.cos(math.radians(angle)))
    x = (line.start[0] + line.end[0]) / 2.0 + up[0] * NOTE_GAP_MM
    y = (line.start[1] + line.end[1]) / 2.0 + up[1] * NOTE_GAP_MM
    out.put(0, "TEXT")
    out.put(8, NOTE_LAYER)
    out.point(10, x, y)
    out.put(40, NOTE_MM)
    out.put(1, bend_note(line))
    if angle:
        out.put(50, angle)
    out.put(72, "1")  # centred
    out.point(11, x, y)
    out.put(73, "1")  # on its bottom line
