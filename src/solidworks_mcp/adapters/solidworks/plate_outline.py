"""Flat plate outlines as exact loops of lines and arcs, and the canonical form that names a plate.

A loop is a list of vertices ``(x, y, bulge)`` in millimetres, as a DXF
LWPOLYLINE writes them: the segment from a vertex to the next is straight
when its bulge is 0, else a circular arc whose bulge is ``tan(sweep / 4)``,
positive counter-clockwise. A full circle is two half arcs. Nothing is
sampled, so a hole stays a circle and the cutting table gets true arcs.

Plates cut from one sheet are the same part when their outlines are
congruent. :func:`canonical` turns an outline to a fixed pose (its smallest
bounding rectangle, the long side along x, the corner at the origin) and
picks, among the poses that tie, the one whose rounded vertices sort first;
two congruent plates get the same pose and so the same key. A plate whose
every side face is square to its faces (a prism: no bevel, countersink or
engraving) is the same part as its mirror image (turned over), so its
canonical form looks at both.

A bent sheet-metal part's blank also carries its bend lines (:class:`BendLine`:
where each runs, which way and how far the sheet bends there). They move with
the outline, count in its key, and tie-break its pose. Seen from the other
side, a blank is its mirror image with every bend turned the other way, so
its canonical form looks at both sides: the same part gets one key whichever
side SolidWorks flattened it from, and its mirror image (bent the other way)
another.

Example:
    >>> square = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0)]
    >>> round(loop_area(square), 3)
    100.0
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

Vertex = tuple[float, float, float]
Loop = list[Vertex]
Point = tuple[float, float]

#: Coordinates are compared and hashed to this step (mm): far finer than a
#: cutting table, far coarser than SolidWorks' own tolerance.
STEP_MM = 0.01
#: Poses whose boxes' areas differ by less than this share are equally small.
AREA_TIE = 1e-6


def arc_of(
    start: Point, end: Point, bulge: float
) -> tuple[float, float, float, float, float]:
    """The circle of a bulged segment: centre x, y, radius, start angle, signed sweep (radians).

    Args:
        start: Where the segment starts.
        end: Where it ends.
        bulge: ``tan(sweep / 4)``, positive counter-clockwise, not 0.

    Returns:
        tuple: ``(cx, cy, r, angle0, sweep)``.

    Example:
        >>> tuple(round(v, 6) + 0.0 for v in arc_of((1.0, 0.0), (-1.0, 0.0), 1.0))
        (0.0, 0.0, 1.0, 0.0, 3.141593)
    """
    sweep = 4.0 * math.atan(bulge)
    dx, dy = end[0] - start[0], end[1] - start[1]
    chord = math.hypot(dx, dy)
    radius = chord / (2.0 * abs(math.sin(sweep / 2.0)))
    # The centre lies on the chord's perpendicular bisector, at the distance
    # that gives that radius; on the left of the chord for a minor CCW arc.
    mx, my = (start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0
    offset = chord / (2.0 * math.tan(sweep / 2.0))
    cx, cy = mx - dy / chord * offset, my + dx / chord * offset
    angle0 = math.atan2(start[1] - cy, start[0] - cx)
    return cx, cy, radius, angle0, sweep


def segment_area(start: Point, end: Point, bulge: float) -> float:
    """Twice the signed area between a bulged segment's chord and its arc (added to the shoelace sum)."""
    if bulge == 0.0:
        return 0.0
    sweep = 4.0 * math.atan(bulge)
    chord = math.hypot(end[0] - start[0], end[1] - start[1])
    radius = chord / (2.0 * math.sin(sweep / 2.0))
    return radius * radius * (sweep - math.sin(sweep))


def loop_area(loop: Sequence[Vertex]) -> float:
    """The signed area of a loop (mm²): positive counter-clockwise, arcs exact.

    Example:
        >>> circle = [(1.0, 0.0, 1.0), (-1.0, 0.0, 1.0)]
        >>> round(loop_area(circle), 6) == round(math.pi, 6)
        True
    """
    twice = 0.0
    count = len(loop)
    for index, (x0, y0, bulge) in enumerate(loop):
        x1, y1, _ = loop[(index + 1) % count]
        twice += x0 * y1 - x1 * y0 + segment_area((x0, y0), (x1, y1), bulge)
    return twice / 2.0


def loop_length(loop: Sequence[Vertex]) -> float:
    """The length of a loop's outline (mm), arcs exact."""
    total = 0.0
    count = len(loop)
    for index, (x0, y0, bulge) in enumerate(loop):
        x1, y1, _ = loop[(index + 1) % count]
        chord = math.hypot(x1 - x0, y1 - y0)
        if bulge == 0.0 or chord == 0.0:
            total += chord
            continue
        sweep = 4.0 * math.atan(bulge)
        total += abs(sweep) * chord / (2.0 * abs(math.sin(sweep / 2.0)))
    return total


def reversed_loop(loop: Sequence[Vertex]) -> Loop:
    """The same loop run the other way (each arc's bulge moves to its other end, negated)."""
    count = len(loop)
    return [
        (
            loop[(count - index) % count][0],
            loop[(count - index) % count][1],
            -loop[(count - 1 - index) % count][2],
        )
        for index in range(count)
    ]


def oriented(outer: Loop, holes: Iterable[Loop]) -> tuple[Loop, list[Loop]]:
    """The outer loop counter-clockwise and the holes clockwise: material on the left of every loop."""
    outer = outer if loop_area(outer) > 0.0 else reversed_loop(outer)
    turned = [hole if loop_area(hole) < 0.0 else reversed_loop(hole) for hole in holes]
    return outer, turned


def _arc_extremes(start: Point, end: Point, bulge: float) -> list[Point]:
    """The points where an arc reaches furthest left, right, down and up (only those on the arc)."""
    cx, cy, radius, angle0, sweep = arc_of(start, end, bulge)
    found: list[Point] = []
    for quarter in range(4):
        angle = quarter * math.pi / 2.0
        # How far round the arc, in its own direction, this angle lies.
        along = (
            (angle - angle0) % (2.0 * math.pi)
            if sweep > 0.0
            else (angle0 - angle) % (2.0 * math.pi)
        )
        if along <= abs(sweep):
            found.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return found


def loop_box(loop: Sequence[Vertex]) -> tuple[float, float, float, float]:
    """The exact bounding box of a loop: min x, min y, max x, max y (arcs' extremes included)."""
    xs: list[float] = []
    ys: list[float] = []
    count = len(loop)
    for index, (x0, y0, bulge) in enumerate(loop):
        xs.append(x0)
        ys.append(y0)
        if bulge != 0.0:
            x1, y1, _ = loop[(index + 1) % count]
            for x, y in _arc_extremes((x0, y0), (x1, y1), bulge):
                xs.append(x)
                ys.append(y)
    return min(xs), min(ys), max(xs), max(ys)


def moved(
    loop: Sequence[Vertex],
    cos: float,
    sin: float,
    mirror: bool,
    dx: float = 0.0,
    dy: float = 0.0,
) -> Loop:
    """A loop mirrored across the y axis (first, when asked), turned by the angle of (cos, sin), then shifted.

    A mirror turns every arc the other way, so its bulges change sign.
    """
    flip = -1.0 if mirror else 1.0
    return [
        (x * flip * cos - y * sin + dx, x * flip * sin + y * cos + dy, bulge * flip)
        for x, y, bulge in loop
    ]


def _start_lowest(loop: Loop) -> Loop:
    """The loop started at its lowest vertex (smallest rounded x, then y): one way to write each loop."""
    keys = [(_grid(x), _grid(y)) for x, y, _ in loop]
    first = keys.index(min(keys))
    return loop[first:] + loop[:first]


def _grid(value: float) -> int:
    return round(value / STEP_MM)


def _text(outer: Loop, holes: Sequence[Loop]) -> str:
    """The rounded outline as text: what canonical forms are compared and hashed by."""

    def one(loop: Loop) -> str:
        # "+ 0.0" makes -0.0 (a straight edge's bulge, mirrored) the same as 0.0.
        return ";".join(
            f"{_grid(x)},{_grid(y)},{round(b, 6) + 0.0:g}" for x, y, b in loop
        )

    return "|".join([one(outer), *(one(hole) for hole in holes)])


@dataclass(frozen=True)
class BendLine:
    """A bend line on a blank: where it runs, which way and how far the sheet bends there.

    Attributes:
        start: One end, mm, in the outline's frame.
        end: The other end. A bend a cut-out or relief interrupts is one line
            over its full extent: one press stroke.
        up: Whether the sheet bends toward the side the outline is seen from.
        angle: The bend angle, degrees, as SolidWorks gives it.
        radius: The inner bend radius, mm.

    Example:
        >>> line = BendLine((0.0, 10.0), (100.0, 10.0), True, 90.0, 2.0)
        >>> line.length, line.moved(1.0, 0.0, True).up
        (100.0, False)
    """

    start: Point
    end: Point
    up: bool
    angle: float
    radius: float

    @property
    def length(self) -> float:
        """The line's length, mm."""
        return math.dist(self.start, self.end)

    def moved(
        self, cos: float, sin: float, mirror: bool, dx: float = 0.0, dy: float = 0.0
    ) -> BendLine:
        """The line moved as :func:`moved` moves a loop; mirrored, it is seen from
        the other side, so the sheet bends the other way."""
        (sx, sy, _), (ex, ey, _) = moved(
            [(self.start[0], self.start[1], 0.0), (self.end[0], self.end[1], 0.0)],
            cos,
            sin,
            mirror,
            dx,
            dy,
        )
        return BendLine((sx, sy), (ex, ey), self.up != mirror, self.angle, self.radius)

    def text(self) -> str:
        """The line as text, its ends on the grid in order: what a key compares."""
        ends = sorted((_grid(x), _grid(y)) for x, y in (self.start, self.end))
        size = f"{round(self.angle, 4) + 0.0:g},{round(self.radius, 4) + 0.0:g}"
        return (
            f"{ends[0][0]},{ends[0][1]},{ends[1][0]},{ends[1][1]},"
            f"{'up' if self.up else 'down'},{size}"
        )


def _bends_text(bends: Sequence[BendLine] | None) -> str:
    """The bend lines as text after an outline's (none for a flat plate)."""
    if bends is None:
        return ""
    return "|bends:" + ";".join(line.text() for line in bends)


@dataclass(frozen=True)
class Canonical:
    """A plate's outline in its canonical pose, and how that pose was reached.

    Attributes:
        outer: The outer loop, counter-clockwise, its box's corner at the origin.
        holes: The holes, clockwise, in a fixed order.
        width: The box's size along x (mm), the longer side.
        height: The box's size along y (mm).
        angle: The turn (radians) that took the source outline to this pose,
            after the mirror when ``mirrored``.
        mirrored: Whether the pose is the source outline's mirror image (for a
            bent blank: seen from its other side).
        text: The rounded outline (and bend lines) the key is made from.
        bends: A bent blank's bend lines in this pose, in a fixed order; None
            for a flat plate.
    """

    outer: Loop
    holes: list[Loop]
    width: float
    height: float
    angle: float
    mirrored: bool
    text: str
    bends: list[BendLine] | None = None


def _circle(loop: Loop) -> Loop:
    """A full circle written one way: two half arcs from its rightmost point (else the loop as it is).

    Where SolidWorks starts a circle's edge depends on how it was drawn, so
    two congruent plates could write the same hole differently.
    """
    if (
        len(loop) != 2
        or abs(abs(loop[0][2]) - 1.0) > 1e-9
        or abs(loop[1][2] - loop[0][2]) > 1e-9
    ):
        return loop
    (x0, y0, bulge), (x1, y1, _) = loop
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    radius = math.hypot(x1 - x0, y1 - y0) / 2.0
    return [(cx + radius, cy, bulge), (cx - radius, cy, bulge)]


def _centroid(loop: Sequence[Vertex]) -> Point:
    """The centre of a loop's vertices (enough to give a hole a direction from the outline)."""
    return (sum(v[0] for v in loop) / len(loop), sum(v[1] for v in loop) / len(loop))


def _directions(outer: Loop, holes: Sequence[Loop]) -> list[float]:
    """The turns that may square a plate up: its straight edges', else its holes' directions, modulo 90°.

    Both belong to the shape, not to how it was drawn, so congruent plates
    get the same set (moved with them).
    """
    angles: set[float] = set()
    count = len(outer)
    for index, (x0, y0, bulge) in enumerate(outer):
        x1, y1, _ = outer[(index + 1) % count]
        if bulge == 0.0 and math.hypot(x1 - x0, y1 - y0) > STEP_MM:
            angles.add(round((-math.atan2(y1 - y0, x1 - x0)) % (math.pi / 2.0), 9))
    if not angles and holes:
        cx, cy = _centroid(outer)
        for hole in holes:
            hx, hy = _centroid(hole)
            if math.hypot(hx - cx, hy - cy) > STEP_MM:
                angles.add(round((-math.atan2(hy - cy, hx - cx)) % (math.pi / 2.0), 9))
    return sorted(angles) or [0.0]


def canonical(
    outer: Loop,
    holes: Sequence[Loop],
    mirror_ok: bool,
    bends: Sequence[BendLine] | None = None,
) -> Canonical:
    """A plate's outline turned to its canonical pose.

    The candidate poses square one of the plate's straight edges (else the
    direction to one of its holes) to the axes, in each quarter turn, with
    the longer side along x. Of those whose box is smallest (the smallest
    rectangle around a polygon has a side on one of its edges), the one
    whose rounded outline (then bend lines) sorts first wins. The candidates
    come from the shape itself, so congruent plates, however they were drawn
    or turned, land on the same pose.

    Args:
        outer: The outer loop (any direction).
        holes: The holes (any direction).
        mirror_ok: The plate is a prism: its mirror image is the same part.
            For a bent blank: look at it from both sides (its bends turn the
            other way seen from the other side).
        bends: A bent blank's bend lines, in the outline's frame; None for a
            flat plate (its text and key stay a flat plate's).

    Returns:
        Canonical: The pose, its size and the turn that gives it.
    """
    outer, turned = oriented(_circle(outer), [_circle(hole) for hole in holes])
    candidates: list[tuple[float, Canonical]] = []
    for mirror in (False, True) if mirror_ok else (False,):
        # The turns that square the mirror image up are its own edges': an
        # edge at 30° is at 150° mirrored. (Squaring it by the source's missed
        # its smallest box whenever the plate lay turned: congruent plates
        # turned apart got two keys.)
        seen = moved(outer, 1.0, 0.0, mirror)
        seen_holes = [moved(hole, 1.0, 0.0, mirror) for hole in turned]
        for base in _directions(seen, seen_holes):
            for quarter in range(4):
                angle = base + quarter * math.pi / 2.0
                cos, sin = math.cos(angle), math.sin(angle)
                turned_outer = moved(outer, cos, sin, mirror)
                turned_holes = [moved(hole, cos, sin, mirror) for hole in turned]
                if mirror:
                    turned_outer, turned_holes = oriented(turned_outer, turned_holes)
                x0, y0, x1, y1 = loop_box(turned_outer)
                if (x1 - x0) + STEP_MM < (y1 - y0):
                    continue
                pose_outer = _start_lowest(
                    _circle(moved(turned_outer, 1.0, 0.0, False, -x0, -y0))
                )
                pose_holes = sorted(
                    (
                        _start_lowest(_circle(moved(hole, 1.0, 0.0, False, -x0, -y0)))
                        for hole in turned_holes
                    ),
                    key=lambda hole: min((_grid(x), _grid(y)) for x, y, _ in hole),
                )
                pose_bends = (
                    None
                    if bends is None
                    else sorted(
                        (
                            line.moved(cos, sin, mirror).moved(
                                1.0, 0.0, False, -x0, -y0
                            )
                            for line in bends
                        ),
                        key=BendLine.text,
                    )
                )
                form = Canonical(
                    pose_outer,
                    pose_holes,
                    x1 - x0,
                    y1 - y0,
                    angle,
                    mirror,
                    _text(pose_outer, pose_holes) + _bends_text(pose_bends),
                    pose_bends,
                )
                candidates.append(((x1 - x0) * (y1 - y0), form))
    # Four quarter turns always include one with the long side along x.
    least = min(area for area, _ in candidates)
    return min(
        (form for area, form in candidates if area <= least * (1.0 + AREA_TIE)),
        key=lambda form: form.text,
    )


def plate_key(form: Canonical, thickness_mm: float, material: str) -> str:
    """A short, stable key for a plate: its canonical outline, thickness and material, hashed."""
    digest = hashlib.sha256(
        f"{form.text}#{thickness_mm:.2f}#{material.strip().lower()}".encode()
    ).hexdigest()
    return f"p:{digest[:16]}"


def rounded(loop: Sequence[Vertex], places: int = 4) -> list[list[float]]:
    """A loop as JSON-ready lists, to 0.1 µm (and bulges to 1e-9)."""
    return [
        [round(x, places) + 0.0, round(y, places) + 0.0, round(b, 9) + 0.0]
        for x, y, b in loop
    ]
