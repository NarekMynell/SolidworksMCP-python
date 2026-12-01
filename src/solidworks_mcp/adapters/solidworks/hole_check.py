"""Holes that go through: each one create_cuts or create_plates is about to make, and every hole of a part.

A hole is a disk on its axis. The steel it must go through lies along that
axis: a cut's depth, half each side of its plane, or a plate's thickness (its
slab). It is clear when no steel is left in the disk across the slab, nor
within ``reach`` past either face it opens on, so a bolt goes in, water
drains and air leaves the galvanizing bath; a cut's hole must also have steel
all round it, or it is a notch.

Opus platform, Test2 (2026-12-01): 24 drain holes, Ø10, centred 12 mm from
the heel of L50x50x5 ties (GOST 8509: root radius R 5.5, its tangent 10.5 mm
from the heel), cut 5 mm deep across the leg. The root radius runs on past
the cut, so its steel stayed over 31% of every hole (a 24.5 mm² face in a
78.5 mm² hole, read off the body) and the 3D showed each hole half shut. The
cut's own check reads only its outline and holes, so nothing had looked.

Checked live on SolidWorks 2025 SP4 before it was written (Test2's back
wall, 30 bodies):

- ``IModelDocExtension::RayIntersections(bodies, points, vectors, options,
  hit_radius, offset, high_precision)`` casts each ray from its point along
  its vector, forward only, at the bodies given; then
  ``IModelDoc2::GetRayIntersectionsPoints`` gives, with
  ``swRayPtsOptsENTRY_EXIT`` (4), 9 numbers a hit: the body's index, the
  ray's index, the kind of hit (1 a face, plus 16 entering the steel or 32
  leaving it), the point and the face's normal (m). With
  ``swRayPtsOptsUNBLOCK`` (8) a ray goes on through every body.
- A call costs about 2.5 ms, and each ray about 0.06 ms for every body it is
  asked of: 10 000 rays at 30 bodies took 18 s, 37 rays at one body 5 ms. So
  a hole's rays go only to the bodies its reach touches, one call a body.
- A hole's face is one cylinder face all round: ``GetUVBounds`` gives its
  angle (u, 0 to 2π) and its length along the axis (v, from the surface's
  origin); ``CylinderParams`` that origin, the axis and the radius. A root
  radius is a cylinder too, a quarter round. Each such call costs 0.2 to
  0.5 ms, so a face is asked about its surface only when its box lies near
  other steel, and whether it is a hole or a pin is read off the rays (a
  pin's disk is steel), not off the face's sense.
- A ray exactly along a root radius's tangent line came back with an entry
  and no exit: drains centred on an ISO 35 x 35 x 5's tangent read 64%
  closed, 36% once such an entry was taken for the graze it is and the
  sample points were turned off the round numbers faces sit at.
- The whole check: 16 ms for two drains; ``check_joints`` on Test2's back
  wall (30 bodies, 72 holes near other steel) 1.78 s with it, 1.18 s without
  (``docs/proofs/hole-check.json`` measures it on every run).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from .. import sw_type_info as _sw_type_info
from .com_utils import as_list, dispatch_array, double_array

Vector = tuple[float, float, float]
Box = tuple[float, float, float, float, float, float]

#: ``swRayPtsOpts_e``: each hit marked entering or leaving, every body passed through.
RAY_OPTIONS = 4 | 8
#: ``swRayPtsResults_e``: the ray enters the steel, or leaves it.
HIT_ENTER, HIT_EXIT = 16, 32
#: Numbers a hit takes with ``swRayPtsOptsENTRY_EXIT``.
HIT_FIELDS = 9
#: Steel this near past a hole's faces closes it (m): the hole's radius, at
#: least 0.5 mm and at most 5 mm (a bolt's head and nut, a drain's outflow).
REACH_MIN_M, REACH_MAX_M = 0.0005, 0.005
#: Steel thinner than this across a ray is the tangent of a radius, rounding
#: (m): a ray 0.02 mm inside a root radius's tangent sees 0.04 µm.
THIN_M = 0.00005
#: A ray starts this far before the hole's reach, so a face there is entered.
START_M = 0.0001
#: A cut's hole keeps at least this much steel all round it (m), as a
#: plate's hole keeps to the plate's edge.
RIM_M = 0.001
#: A hole moved clear of steel keeps this much more (m), and moves in steps of 0.5 mm.
MARGIN_M = 0.001
STEP_M = 0.0005
#: A cylinder face is all round when its angle spans this much of 2π.
FULL_TURN = 2.0 * math.pi - 1e-3
#: A cylinder all round is a tube's bore, not a hole, when longer than this
#: many diameters, or when its radius is this share of the body's half width
#: across it (a tube's wall is thin).
BORE_LENGTH = 2.0
BORE_SHARE = 0.6
#: Holes listed in full in a message; the rest are counted.
LISTED = 6


#: Sample points are turned this far (rad) and the centre's set this far off
#: it (shares of the radius), so none lies on the round numbers a model's
#: faces sit at: a ray exactly along a root radius's tangent line came back
#: with an entry and no exit (seen live), as if the steel ran on for ever.
TURN = math.radians(7.0)
OFF_CENTRE = (0.017, 0.011)


def _ring(share: float, count: int, area: float) -> list[tuple[float, float, float]]:
    """``count`` points round a circle of ``share`` of the radius, each standing for ``area / count`` of the hole."""
    return [
        (
            share * math.cos(TURN + 2.0 * math.pi * k / count),
            share * math.sin(TURN + 2.0 * math.pi * k / count),
            area / count,
        )
        for k in range(count)
    ]


#: Where a hole is sampled, in units of its radius, with the share of its
#: area each point stands for: the centre for the disk out to 0.25, six
#: points at 0.5 for the ring out to 0.7, twelve at 0.9 for the rest. A ring
#: at 0.9 sees steel reaching more than a tenth of the radius into the hole.
SAMPLES = (
    [(OFF_CENTRE[0], OFF_CENTRE[1], 0.0625)]
    + _ring(0.5, 6, 0.4275)
    + _ring(0.9, 12, 0.51)
)
CENTRE, RINGS = 0, ((1, 7), (7, 19))
#: Points across the hole along the side its steel is on, to find where that
#: steel begins, from 0.95 of the radius one way to 0.95 the other, the line
#: set off the centre as the centre's sample is.
LINE = 21
LINE_STEP = 1.9 / (LINE - 1)


@dataclass(frozen=True)
class Hole:
    """A hole to check: where it is (m), the steel it goes through, and how a message names it.

    ``u`` and ``v`` are unit axes square to ``axis``: the cut's or plate's own
    x and y, in which ``at`` gives the hole's position (mm), so a message can
    say where to move it.
    """

    label: str
    centre: Vector
    axis: Vector
    u: Vector
    v: Vector
    radius: float
    #: Along the axis from the centre (m): the steel the hole goes through.
    slab: tuple[float, float]
    #: The steel inside the slab is about to be cut away (a cut not made
    #: yet); otherwise the hole is open across it already, or the plate it
    #: is in is not there yet.
    cuts: bool = False
    #: Steel must surround it (a cut's hole; a plate's keeps to its outline).
    rim: bool = False
    at: tuple[float, float] | None = None
    #: The body the hole is in (a part's hole), whose own steel inside the
    #: slab means the face is a pin's, not a hole's.
    body: str | None = None

    @property
    def reach(self) -> float:
        """How far past its faces steel closes it (m)."""
        return min(max(self.radius, REACH_MIN_M), REACH_MAX_M)

    @property
    def window(self) -> tuple[float, float]:
        """Along the axis from the centre (m): the slab and the reach past it."""
        return (self.slab[0] - self.reach, self.slab[1] + self.reach)

    def point(self, x: float, y: float, along: float) -> Vector:
        """The model point at ``x, y`` (shares of the radius) in the hole's plane, ``along`` its axis (m)."""
        r = self.radius
        return (
            self.centre[0] + r * (x * self.u[0] + y * self.v[0]) + along * self.axis[0],
            self.centre[1] + r * (x * self.u[1] + y * self.v[1]) + along * self.axis[1],
            self.centre[2] + r * (x * self.u[2] + y * self.v[2]) + along * self.axis[2],
        )

    def box(self) -> Box:
        """The box its reach (and rim) sweeps (m)."""
        r = self.radius + (RIM_M if self.rim else 0.0)
        w0, w1 = self.window
        lo: list[float] = []
        hi: list[float] = []
        for k in range(3):
            spread = r * math.sqrt(max(0.0, 1.0 - self.axis[k] ** 2))
            a = self.centre[k] + w0 * self.axis[k]
            b = self.centre[k] + w1 * self.axis[k]
            lo.append(min(a, b) - spread)
            hi.append(max(a, b) + spread)
        return (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2])


@dataclass
class Verdict:
    """What the rays found in a hole.

    ``state``: ``open``; ``narrowed`` (steel all round its edge only: a ply
    with a smaller hole on the same axis, checked as its own hole);
    ``closed`` (steel in it, ``share`` of its area, of the bodies ``by``, on
    its ``side`` (a unit vector in its own x/y; ``None`` all over), beginning
    ``edge`` m off its centre that way); ``off`` (no steel round ``off`` of
    its rim, toward ``off_side``: it runs off the steel or into another
    opening; a closed hole may run off too); ``nowhere`` (a cut's hole with
    no steel in it or round it: the cut is misplaced); ``pin`` (its disk is
    its own steel: the face is a pin's or a tube's outside, not a hole);
    ``filled`` (another body's steel on its axis, through it: a pin or a
    bolt in it, as an assembly has them).
    """

    hole: Hole
    state: str = "open"
    share: float = 0.0
    by: list[str] = field(default_factory=list)
    side: tuple[float, float] | None = None
    edge: float | None = None
    #: How far the steel runs on past a cut's depth (m): a root radius, or a
    #: wall the cut doesn't go through; 0 when a body lies on the hole.
    past: float = 0.0
    #: Steel inside a cut's slab all over the hole, past it on both sides: the cut stops inside the steel.
    shallow: bool = False
    off: float = 0.0
    off_side: tuple[float, float] | None = None
    #: The hole of a body shutting it whose axis runs beside this one's, so
    #: close the two overlap: plies whose holes don't line up. Its label, and
    #: where its axis is (m) in this hole's own x/y.
    ply: tuple[str, float, float] | None = None


@dataclass(frozen=True)
class Placement:
    """Where a component's own axes stand in its assembly (m): a model point is ``shift`` plus the local one along ``axes``."""

    axes: tuple[Vector, Vector, Vector]
    shift: Vector

    def vector_to_model(self, v: Vector) -> Vector:
        """A local direction in the assembly."""
        a, b, c = self.axes
        return (
            v[0] * a[0] + v[1] * b[0] + v[2] * c[0],
            v[0] * a[1] + v[1] * b[1] + v[2] * c[1],
            v[0] * a[2] + v[1] * b[2] + v[2] * c[2],
        )

    def to_model(self, p: Vector) -> Vector:
        """A local point in the assembly."""
        v = self.vector_to_model(p)
        return (v[0] + self.shift[0], v[1] + self.shift[1], v[2] + self.shift[2])

    def vector_to_local(self, v: Vector) -> Vector:
        """An assembly direction in the component's own axes."""
        return tuple(  # type: ignore[return-value]
            v[0] * axis[0] + v[1] * axis[1] + v[2] * axis[2] for axis in self.axes
        )

    def to_local(self, p: Vector) -> Vector:
        """An assembly point in the component's own axes."""
        return self.vector_to_local(
            (p[0] - self.shift[0], p[1] - self.shift[1], p[2] - self.shift[2])
        )

    def box_to_model(self, box: Box) -> Box:
        """The assembly box round a local one."""
        corners = [
            self.to_model((x, y, z))
            for x in (box[0], box[3])
            for y in (box[1], box[4])
            for z in (box[2], box[5])
        ]
        lo = [min(c[k] for c in corners) for k in range(3)]
        hi = [max(c[k] for c in corners) for k in range(3)]
        return (lo[0], lo[1], lo[2], hi[0], hi[1], hi[2])


class Steel(NamedTuple):
    """A body the rays are asked of: its name, the body, its box where the holes are (m), and, for a
    component's body in an assembly, where the component stands (the body answers in its own axes)."""

    name: str
    ref: Any
    box: Box
    placement: Placement | None = None


@dataclass
class _Ray:
    hole: int
    x: float
    y: float
    #: Steel along the ray, by body: (from, to) along the hole's axis from its centre (m).
    steel: dict[str, list[tuple[float, float]]] = field(default_factory=dict)


def boxes_meet(a: Box, b: Box) -> bool:
    """Whether two boxes overlap or touch."""
    return all(a[k] <= b[k + 3] and b[k] <= a[k + 3] for k in range(3))


def square_to(axis: Vector) -> tuple[Vector, Vector]:
    """Two unit vectors square to ``axis`` and to each other."""
    seed = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit(_cross(axis, seed))
    return u, _unit(_cross(axis, u))


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _unit(a: Vector) -> Vector:
    length = math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2)
    return (
        (0.0, 0.0, 0.0)
        if length == 0
        else (a[0] / length, a[1] / length, a[2] / length)
    )


def spans(hits: Iterable[tuple[float, int]]) -> list[tuple[float, float]]:
    """The steel along a ray from its hits (where along it, kind), as (from, to).

    A ray that leaves the steel before it enters any started inside it. An
    entry never left is a face grazed (a ray runs to the model's end, and a
    solid closes: seen live along a root radius's tangent line), as are hits
    that neither enter nor leave: all passed over.
    """
    found: list[tuple[float, float]] = []
    start: float | None = None
    seen = False
    for at, kind in sorted(hits):
        if kind & HIT_ENTER:
            if start is None:
                start = at
        elif kind & HIT_EXIT:
            if start is not None:
                found.append((start, at))
                start = None
            elif not seen:
                found.append((-math.inf, at))
        else:
            continue
        seen = True
    return found


def left_in(hole: Hole, span: tuple[float, float]) -> float:
    """How much of a span of steel stays in the hole's reach (m): all of it
    inside the window, less what the cut takes (inside the slab) for a cut.
    """
    w0, w1 = hole.window
    pieces = [span]
    if hole.cuts:
        s0, s1 = hole.slab
        pieces = [(span[0], min(span[1], s0)), (max(span[0], s1), span[1])]
    longest = 0.0
    for a, b in pieces:
        longest = max(longest, min(b, w1) - max(a, w0))
    return longest


def _in_slab(hole: Hole, span: tuple[float, float]) -> float:
    """How much of a span lies inside the hole's slab (m)."""
    return min(span[1], hole.slab[1]) - max(span[0], hole.slab[0])


def _past(hole: Hole, span: tuple[float, float]) -> float:
    """How far a span of steel crossing a cut's slab runs on past it, as far as the reach (m); 0 when it lies outside the slab."""
    s0, s1 = hole.slab
    w0, w1 = hole.window
    if span[1] <= s0 + THIN_M or span[0] >= s1 - THIN_M:
        return 0.0
    return max(0.0, s0 - max(span[0], w0), min(span[1], w1) - s1)


def cast(
    model: Any,
    holes: Sequence[Hole],
    rays: list[_Ray],
    bodies: Sequence[Steel],
) -> None:
    """Fill each ray's steel: each body is asked of the rays of the holes whose box meets its box, in one call.

    A component's body answers in its own axes (measured: an assembly's
    component bodies from ``IComponent2::GetBodies2`` lie where their part
    has them), so its rays are put in those axes first; a distance along a
    ray is the same in both.

    Raises:
        RuntimeError: SolidWorks answered a body's rays with nothing to read.
    """
    boxes = [hole.box() for hole in holes]
    asked = [
        (body, mine)
        for body in bodies
        if (mine := [ray for ray in rays if boxes_meet(boxes[ray.hole], body.box)])
    ]
    if not asked:
        return
    extension = _sw_type_info.flagged(model.Extension, "IModelDocExtension")
    for body, mine in asked:
        place = body.placement
        bases: list[Vector] = []
        axes: list[Vector] = []
        points: list[float] = []
        vectors: list[float] = []
        for ray in mine:
            hole = holes[ray.hole]
            base = hole.point(ray.x, ray.y, hole.window[0] - START_M)
            axis = hole.axis
            if place is not None:
                base, axis = place.to_local(base), place.vector_to_local(axis)
            bases.append(base)
            axes.append(axis)
            points.extend(base)
            vectors.extend(axis)
        count = extension.RayIntersections(
            dispatch_array([body.ref]),
            double_array(points),
            double_array(vectors),
            RAY_OPTIONS,
            0.0,
            0.0,
            True,
        )
        if not count:
            continue
        raw = as_list(model.GetRayIntersectionsPoints())
        if len(raw) < int(count) * HIT_FIELDS:
            raise RuntimeError(
                f"SolidWorks gave {len(raw)} numbers for {count} ray hits on {body.name}"
            )
        hits: dict[int, list[tuple[float, int]]] = {}
        for i in range(int(count)):
            record = raw[i * HIT_FIELDS : (i + 1) * HIT_FIELDS]
            index = int(record[1])
            if not 0 <= index < len(mine):
                continue
            hole = holes[mine[index].hole]
            base, axis = bases[index], axes[index]
            along = sum((float(record[3 + k]) - base[k]) * axis[k] for k in range(3))
            hits.setdefault(index, []).append(
                (hole.window[0] - START_M + along, int(record[2]))
            )
        for index, found in hits.items():
            steel = spans(found)
            if steel:
                mine[index].steel.setdefault(body.name, []).extend(steel)


def rays_for(
    holes: Sequence[Hole],
) -> tuple[list[_Ray], list[list[int]], list[list[int]]]:
    """Each hole's rays: its samples (indices per hole) and, for a cut's, its rim."""
    rays: list[_Ray] = []
    inner: list[list[int]] = []
    rim: list[list[int]] = []
    for index, hole in enumerate(holes):
        inner.append([])
        rim.append([])
        for x, y, _area in SAMPLES:
            inner[-1].append(len(rays))
            rays.append(_Ray(index, x, y))
        if hole.rim:
            share = (hole.radius + RIM_M) / hole.radius
            for x, y, _area in _ring(share, 12, 1.0):
                rim[-1].append(len(rays))
                rays.append(_Ray(index, x, y))
    return rays, inner, rim


def _blocked(hole: Hole, ray: _Ray) -> list[str]:
    """The bodies whose steel stays in the hole along this ray."""
    return sorted(
        name
        for name, found in ray.steel.items()
        if any(left_in(hole, span) > THIN_M for span in found)
    )


def judge(hole: Hole, rays: list[_Ray], inner: list[int], rim: list[int]) -> Verdict:
    """What one hole's rays say about it (without where its steel begins)."""
    verdict = Verdict(hole)
    if hole.body is not None and any(
        _in_slab(hole, span) > THIN_M
        for i in inner
        for span in rays[i].steel.get(hole.body, [])
    ):
        verdict.state = "pin"
        return verdict
    blocked = [_blocked(hole, rays[i]) for i in inner]
    hit = [k for k, by in enumerate(blocked) if by]
    if rim:
        bare = [
            k
            for k, i in enumerate(rim)
            if not any(
                _in_slab(hole, span) > THIN_M
                for found in rays[i].steel.values()
                for span in found
            )
        ]
        cut = any(
            _in_slab(hole, span) > THIN_M
            for i in inner
            for found in rays[i].steel.values()
            for span in found
        )
        if len(bare) == len(rim) and not cut:
            verdict.state = "nowhere"
            return verdict
        if bare:
            verdict.state = "off"
            verdict.off = len(bare) / len(rim)
            points = _ring(1.0, len(rim), 1.0)
            verdict.off_side = side_of(
                [points[k] for k in bare],
                [points[k] for k in range(len(rim)) if k not in bare],
            ) or _mean_side([points[k] for k in bare])
    if not hit:
        return verdict
    # Steel all round the edge only (each ring whole or untouched, the outer
    # one whole if the inner one is): a ply with a smaller hole on its axis.
    counts = [sum(1 for k in hit if a <= k < b) for a, b in RINGS]
    whole = [b - a for a, b in RINGS]
    if (
        CENTRE not in hit
        and all(n in (0, w) for n, w in zip(counts, whole, strict=True))
        and (counts[0] == 0 or counts[1] == whole[1])
    ):
        if verdict.state == "open":
            verdict.state = "narrowed"
        return verdict
    # Steel on its axis, out to some ring and no further (the outer one
    # whole if the inner one is), inside the hole: a pin or a bolt through it.
    if (
        not hole.cuts
        and CENTRE in hit
        and all(n in (0, w) for n, w in zip(counts, whole, strict=True))
        and (counts[1] == 0 or counts[0] == whole[0])
        and any(
            _in_slab(hole, span) > THIN_M
            for found in rays[inner[CENTRE]].steel.values()
            for span in found
        )
    ):
        if verdict.state == "open":
            verdict.state = "filled"
        return verdict
    verdict.state = "closed"
    verdict.share = sum(SAMPLES[k][2] for k in hit)
    verdict.by = sorted({name for k in hit for name in blocked[k]})
    verdict.side = side_of(
        [SAMPLES[k] for k in hit],
        [SAMPLES[k] for k in range(len(SAMPLES)) if k not in hit],
    )
    pasts = [
        _past(hole, span)
        for k in hit
        for found in rays[inner[k]].steel.values()
        for span in found
        if hole.cuts and left_in(hole, span) > THIN_M
    ]
    verdict.past = max(pasts, default=0.0)
    if hole.cuts and verdict.side is None:
        centre_spans = [
            span for found in rays[inner[CENTRE]].steel.values() for span in found
        ]
        verdict.shallow = any(
            span[0] < hole.slab[0] - THIN_M or span[1] > hole.slab[1] + THIN_M
            for span in centre_spans
            if _in_slab(hole, span) > THIN_M
        )
    return verdict


#: Directions tried for the edge of the steel in a hole, after its own axes;
#: one within 10° of an axis is that axis: the sample points, turned 7°, lean
#: the mean of a round piece of steel off it (a ply's hole 5 mm off: 7°), and
#: a move that far off the steel's edge still clears it by the margin, up to a
#: radius of about 60 mm.
SIDES = 72
AXES = ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0))
ON_AXIS = math.cos(math.radians(10.0))
#: Two holes' axes run side by side within this (cos 2°).
PARALLEL = math.cos(math.radians(2.0))


def side_of(
    steel: Sequence[tuple[float, float, float]],
    clear: Sequence[tuple[float, float, float]],
) -> tuple[float, float] | None:
    """Which way a hole's steel lies (a unit vector in its own x/y), or ``None`` all round.

    The way a straight edge between the points with steel and the clear ones
    faces: one of the hole's own axes when a line square to it splits them
    (the steel a member or plate holds along its own axes: a root radius's
    tangent, a flange, an edge), else the widest such split of the
    directions tried. Points no straight edge splits (a corner's, a ring's)
    give their mean's direction.
    """
    if not steel or not clear:
        return None

    def gap(d: tuple[float, float]) -> float:
        return min(p[0] * d[0] + p[1] * d[1] for p in steel) - max(
            p[0] * d[0] + p[1] * d[1] for p in clear
        )

    axis = max(AXES, key=gap)
    if gap(axis) > 0:
        return axis
    turns = [
        (math.cos(2.0 * math.pi * k / SIDES), math.sin(2.0 * math.pi * k / SIDES))
        for k in range(SIDES)
    ]
    best = max(turns, key=gap)
    found = best if gap(best) > 0 else _mean_side(steel)
    if found is not None:
        for axis in AXES:
            if found[0] * axis[0] + found[1] * axis[1] >= ON_AXIS:
                return axis
    return found


def _mean_side(
    points: Sequence[tuple[float, float, float]],
) -> tuple[float, float] | None:
    """The unit direction of the mean of points round a hole, or ``None`` when they lie all round."""
    if not points:
        return None
    x = sum(p[0] for p in points) / len(points)
    y = sum(p[1] for p in points) / len(points)
    length = math.hypot(x, y)
    if length < 0.15:
        return None
    return (x / length, y / length)


def line_rays(index: int, side: tuple[float, float]) -> list[_Ray]:
    """Rays across a hole along ``side``, from its far edge to its near one (0.95 of the radius)."""
    aside = OFF_CENTRE[0]
    return [
        _Ray(index, side[0] * s - side[1] * aside, side[1] * s + side[0] * aside)
        for s in (-0.95 + LINE_STEP * k for k in range(LINE))
    ]


def check(
    model: Any,
    holes: Sequence[Hole],
    bodies: Sequence[Steel],
) -> list[Verdict]:
    """Every hole's verdict: rays across each hole, then, for each closed on one side, across it along that side.

    ``bodies`` are the steel to look for, the holes' own included.
    """
    rays, inner, rim = rays_for(holes)
    cast(model, holes, rays, bodies)
    verdicts = [judge(hole, rays, inner[i], rim[i]) for i, hole in enumerate(holes)]
    sided = [i for i, v in enumerate(verdicts) if v.state == "closed" and v.side]
    if sided:
        lines = {i: line_rays(i, verdicts[i].side or (1.0, 0.0)) for i in sided}
        cast(model, holes, [ray for found in lines.values() for ray in found], bodies)
        for i, found in lines.items():
            hole = holes[i]
            side = verdicts[i].side or (1.0, 0.0)
            first = [
                ray.x * side[0] + ray.y * side[1]
                for ray in found
                if _blocked(hole, ray)
            ]
            if first:
                verdicts[i].edge = min(first) * hole.radius
    named = {body.name: body for body in bodies}
    for hole, verdict in zip(holes, verdicts, strict=True):
        if verdict.state == "closed":
            verdict.ply = ply_of(hole, [named[n] for n in verdict.by if n in named])
    return verdicts


#: A box that never makes a hole a tube's bore by its width (the length still does).
_ANY_BOX: Box = (-math.inf, -math.inf, -math.inf, math.inf, math.inf, math.inf)


def ply_of(hole: Hole, shutting: Sequence[Steel]) -> tuple[str, float, float] | None:
    """The hole of a body shutting this one whose axis runs beside it, near enough that the two overlap.

    Read off the shutting bodies' curved faces that lie in the hole's reach
    (a few, and only for a closed hole): the nearest such hole parallel to
    it. ``None`` when the steel is no other hole's edge (a root radius, a
    wall, a plate without a hole there).
    """
    box = hole.box()
    best: tuple[str, float, float] | None = None
    nearest = math.inf
    for body in shutting:
        place = body.placement
        try:
            faces = faces_of(body.ref)
        except Exception:  # noqa: BLE001 - a body that can't be read only says less
            continue
        for face, face_box, planar in faces:
            seen = place.box_to_model(face_box) if place is not None else face_box
            if planar or not boxes_meet(seen, box):
                continue
            found = cylinder(face)
            other = hole_of(body.name, _ANY_BOX, found) if found else None
            if other is None:
                continue
            if place is not None:
                other = _placed(other, place)
            if abs(sum(other.axis[k] * hole.axis[k] for k in range(3))) < PARALLEL:
                continue
            d = [other.centre[k] - hole.centre[k] for k in range(3)]
            along = sum(d[k] * hole.axis[k] for k in range(3))
            across = [d[k] - along * hole.axis[k] for k in range(3)]
            off = math.sqrt(sum(c * c for c in across))
            if off < hole.radius + other.radius and off < nearest:
                nearest = off
                best = (
                    other.label,
                    sum(across[k] * hole.u[k] for k in range(3)),
                    sum(across[k] * hole.v[k] for k in range(3)),
                )
    return best


def shift_of(verdict: Verdict) -> float | None:
    """How far to move a hole closed on one side, away from its steel, to clear it with ``MARGIN_M`` to spare (m).

    The steel begins between the first point across the hole it was seen at
    (``edge``) and the one before: the nearer counts, so the move clears it.
    """
    if verdict.side is None or verdict.edge is None:
        return None
    begins = verdict.edge - LINE_STEP * verdict.hole.radius
    needed = verdict.hole.radius - begins + MARGIN_M
    return math.ceil(needed / STEP_M - 1e-9) * STEP_M


def _toward(side: tuple[float, float]) -> str:
    """A side in a hole's own x/y, in words: ``its -y side`` or ``[0.71, -0.71]``."""
    for k, name in enumerate("xy"):
        if abs(side[k]) >= 0.97:
            return f"{'+' if side[k] > 0 else '-'}{name}"
    return f"[{side[0]:.2f}, {side[1]:.2f}]"


def _mm(value: float) -> str:
    return f"{value * 1000.0:.1f}".rstrip("0").rstrip(".")


def _off(verdict: Verdict) -> str:
    """Where a hole runs off the steel, in words."""
    side = f" on its {_toward(verdict.off_side)} side" if verdict.off_side else ""
    return (
        f"runs off the steel{side} (no steel round {round(100 * verdict.off)}% "
        f"of its edge): keep at least {_mm(RIM_M)} mm of steel all round it"
    )


def describe(verdict: Verdict) -> str:
    """One problem hole, in words, with what to do about it."""
    hole = verdict.hole
    if verdict.state == "nowhere":
        return (
            f"{hole.label} meets no steel within the cut's depth: put the cut's "
            "origin on the middle of the steel it goes through, its normal "
            "across it and its depth through it"
        )
    if verdict.state == "off":
        return f"{hole.label} {_off(verdict)}"
    text = _closed(verdict)
    if verdict.off > 0:
        text += f"; it also {_off(verdict)}"
    return text


def _closed(verdict: Verdict) -> str:
    """A closed hole, in words, with where to move it."""
    hole = verdict.hole
    by = ", ".join(verdict.by[:3])
    share = f"about {max(1, round(100 * verdict.share))}%"
    if verdict.ply is not None:
        label, du, dv = verdict.ply
        off = math.hypot(du, dv)
        text = (
            f"{hole.label} is {share} closed: it doesn't line up with {label}, "
            f"whose axis is {_mm(off)} mm off, toward {_toward((du / off, dv / off))}"
            if off > 0
            else f"{hole.label} is {share} closed by {label}"
        )
        if hole.at is not None and off > 0:
            x = hole.at[0] + du * 1000.0
            y = hole.at[1] + dv * 1000.0
            text += f"; line them up: this one to [{round(x, 2):g}, {round(y, 2):g}], or that one onto it"
        else:
            text += "; line them up"
        return text
    if verdict.side is None:
        if verdict.shallow:
            return (
                f"{hole.label} is not cut through: the steel of {by} goes on past "
                "the cut all over it; put the cut's origin on the middle of that "
                "steel and its depth through it"
            )
        return (
            f"{hole.label} is covered all over by {by} ({share} of it): give "
            f"{by} a matching hole, or move the hole clear"
        )
    if verdict.past <= THIN_M:
        what = f"{by} lies on it"
    elif verdict.past >= hole.reach - THIN_M:
        what = f"the steel of {by} runs on more than {_mm(hole.reach)} mm past the cut"
    else:
        what = f"the steel of {by} runs on {_mm(verdict.past)} mm past the cut"
    text = (
        f"{hole.label} is {share} closed: {what}, on its {_toward(verdict.side)} side"
    )
    if verdict.edge is not None:
        text += (
            f" from {_mm(max(verdict.edge, 0.0001))} mm off its centre"
            if verdict.edge > 0
            else " and over its centre"
        )
    shift = shift_of(verdict)
    if shift is not None:
        text += f"; move it {_mm(shift)} mm the other way"
        if hole.at is not None:
            x = hole.at[0] - verdict.side[0] * shift * 1000.0
            y = hole.at[1] - verdict.side[1] * shift * 1000.0
            text += f", to [{round(x, 2):g}, {round(y, 2):g}]"
    return text


def problems(verdicts: Sequence[Verdict]) -> list[Verdict]:
    """The holes that are closed, run off the steel, or meet none."""
    return [v for v in verdicts if v.state in ("closed", "off", "nowhere")]


def refusal(verdicts: Sequence[Verdict], total: int, made: str) -> str:
    """The message a call refused for its holes gives: each problem hole (the first few) and what to do."""
    found = problems(verdicts)
    lines = [describe(v) for v in found[:LISTED]]
    more = len(found) - LISTED
    if more > 0:
        lines.append(f"and {more} more hole(s) like these")
    return (
        f"{len(found)} of the {total} hole(s) would not be clear, so nothing was "
        f"{made}. "
        + "; ".join(lines)
        + ". Positions are in each entry's own x/y (mm). "
        "Holes in a rolled section go on its gauge line, clear of the root radius."
    )


# --- a part's holes, read off its faces (check_joints) ---


def cylinder(face: Any) -> tuple[Vector, Vector, float, float, float] | None:
    """A cylinder face all round: its surface's origin and axis, radius, and the face's span along the axis (m)."""
    surface = face.GetSurface()
    if surface is None:
        return None
    surface = _sw_type_info.flagged(surface, "ISurface")
    if not surface.IsCylinder():
        return None
    uv = [float(v) for v in as_list(face.GetUVBounds())]
    if len(uv) != 4 or uv[1] - uv[0] < FULL_TURN:
        return None
    params = [float(v) for v in as_list(surface.CylinderParams)]
    if len(params) < 7 or params[6] <= 0:
        return None
    origin = (params[0], params[1], params[2])
    axis = _unit((params[3], params[4], params[5]))
    return origin, axis, params[6], uv[2], uv[3]


def half_width(box: Box, axis: Vector) -> float | None:
    """Half a body's narrowest extent square to ``axis`` along a model axis, or ``None`` when no model axis is square to it."""
    across = [box[k + 3] - box[k] for k in range(3) if abs(axis[k]) < 0.1]
    return min(across) / 2.0 if across else None


def hole_of(
    body: str, box: Box, found: tuple[Vector, Vector, float, float, float]
) -> Hole | None:
    """A hole from a cylinder face all round, or ``None`` for a tube's bore."""
    origin, axis, radius, v0, v1 = found
    length = v1 - v0
    if length > BORE_LENGTH * 2.0 * radius:
        return None
    width = half_width(box, axis)
    if width is not None and radius >= BORE_SHARE * width:
        return None
    middle = (v0 + v1) / 2.0
    centre = (
        origin[0] + middle * axis[0],
        origin[1] + middle * axis[1],
        origin[2] + middle * axis[2],
    )
    u, v = square_to(axis)
    at = [round(c * 1000.0, 1) for c in centre]
    return Hole(
        label=f"the Ø{round(2000.0 * radius, 2):g} hole of {body} at {at}",
        centre=centre,
        axis=axis,
        u=u,
        v=v,
        radius=radius,
        slab=(-length / 2.0, length / 2.0),
        body=body,
    )


def steel_of(part: Any) -> list[Steel]:
    """Every solid body of a part, hidden ones too, with its box (m)."""
    found: list[Steel] = []
    for raw in as_list(part.GetBodies2(0, False)):
        body = _sw_type_info.flagged(raw, "IBody2")
        box = [float(v) for v in as_list(body.GetBodyBox())]
        if len(box) == 6:
            found.append(
                Steel(
                    str(body.Name),
                    body,
                    (box[0], box[1], box[2], box[3], box[4], box[5]),
                )
            )
    return found


def entry(verdict: Verdict) -> dict[str, Any]:
    """A closed hole of a part as check_joints lists it (mm, model axes)."""
    hole = verdict.hole
    found: dict[str, Any] = {
        "body": hole.body,
        "at_mm": [round(c * 1000.0, 1) for c in hole.centre],
        "diameter_mm": round(2000.0 * hole.radius, 2),
        "closed_percent": max(1, round(100.0 * verdict.share)),
        "by": verdict.by,
    }
    if verdict.ply is not None:
        label, du, dv = verdict.ply
        off = math.hypot(du, dv)
        found["lines_up_with"] = label
        if off > 0:
            # Onto the other hole's axis: that way, that far.
            found["toward"] = [
                round((du * hole.u[k] + dv * hole.v[k]) / off, 3) for k in range(3)
            ]
            found["shift_mm"] = round(off * 1000.0, 1)
        return found
    if verdict.side is not None:
        # Away from the steel: the other way.
        found["toward"] = [
            round(-(verdict.side[0] * hole.u[k] + verdict.side[1] * hole.v[k]), 3)
            for k in range(3)
        ]
        shift = shift_of(verdict)
        if shift is not None:
            found["shift_mm"] = round(shift * 1000.0, 1)
    return found


def part_holes(
    model: Any,
    bodies: Sequence[tuple[str, Any, Box, Sequence[tuple[Any, Box, bool]]]],
    only: set[str] | None,
    listed: int,
) -> dict[str, Any]:
    """Every hole of a part's bodies (``only`` those) that lies near other steel, checked.

    ``bodies`` are (name, body, box, faces), each face (face, box, planar),
    in m. Returns ``near_steel`` (the holes checked: the others have no steel
    within reach), ``closed_count`` and ``closed`` (the first ``listed``).
    """
    holes: list[Hole] = []
    boxes = [(name, box) for name, _, box, _ in bodies]
    for name, _, box, faces in bodies:
        if only is not None and name not in only:
            continue
        others = [b for n, b in boxes if n != name]
        own = [(ref, face_box) for ref, face_box, _ in faces]
        for ref, face_box, planar in faces:
            if planar or not near_steel(face_box, own, ref, others):
                continue
            found = cylinder(_sw_type_info.flagged(ref, "IFace2"))
            hole = hole_of(name, box, found) if found else None
            if hole is not None:
                holes.append(hole)
    verdicts = (
        check(model, holes, [Steel(n, ref, box) for n, ref, box, _ in bodies])
        if holes
        else []
    )
    closed = [v for v in verdicts if v.state == "closed"]
    return {
        "near_steel": sum(1 for v in verdicts if v.state != "pin"),
        "closed_count": len(closed),
        "closed": [entry(v) for v in closed[:listed]],
    }


def near_steel(
    face_box: Box, own: Iterable[tuple[Any, Box]], face: Any, others: Iterable[Box]
) -> bool:
    """Whether a face's box, grown by the longest reach, meets other steel.

    The body's own faces that hold the face's box in two directions (those
    a hole opens on, a tube's walls) don't count: steel left in a hole is a
    small face across it, or one beside it (a root radius).
    """
    grown = tuple(
        face_box[k] - REACH_MAX_M if k < 3 else face_box[k] + REACH_MAX_M
        for k in range(6)
    )
    if any(boxes_meet(grown, box) for box in others):  # type: ignore[arg-type]
        return True
    for ref, box in own:
        if ref is face or not boxes_meet(grown, box):  # type: ignore[arg-type]
            continue
        holds = sum(
            1
            for k in range(3)
            if box[k] <= face_box[k] + 1e-9 and face_box[k + 3] <= box[k + 3] + 1e-9
        )
        if holds < 2:
            return True
    return False


# --- an assembly's holes: each component's hole near another's steel (check_interference) ---


def grown(box: Box, by: float = REACH_MAX_M) -> Box:
    """A box grown by ``by`` every way (m)."""
    return (
        box[0] - by,
        box[1] - by,
        box[2] - by,
        box[3] + by,
        box[4] + by,
        box[5] + by,
    )


def placement_of(math: Any, transform: Any) -> Placement:
    """Where a component stands, read by moving its origin and a point along each axis with SolidWorks' own math.

    No transform (the assembly's own geometry) is where the assembly is.
    """
    if transform is None:
        return Placement(
            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (0.0, 0.0, 0.0)
        )

    def moved(point: Vector) -> Vector:
        made = _sw_type_info.flagged(
            math.CreatePoint(double_array(list(point))), "IMathPoint"
        )
        data = [float(v) for v in as_list(made.MultiplyTransform(transform).ArrayData)]
        return (data[0], data[1], data[2])

    origin = moved((0.0, 0.0, 0.0))
    axes = []
    for unit_point in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        end = moved(unit_point)
        axes.append(_unit((end[0] - origin[0], end[1] - origin[1], end[2] - origin[2])))
    return Placement((axes[0], axes[1], axes[2]), origin)


@dataclass
class Piece:
    """A component of an assembly, read for the hole check: where it stands and its bodies (own axes, m)."""

    name: str
    placement: Placement
    #: Each body's name, body, box in its own axes and box in the assembly.
    bodies: list[tuple[str, Any, Box, Box]]


def pieces_of(app: Any, assembly: Any, hidden: bool) -> list[Piece]:
    """The assembly's components that have solid bodies (not suppressed; hidden ones only with ``hidden``)."""
    math = _sw_type_info.flagged(app.GetMathUtility(), "IMathUtility")
    found: list[Piece] = []
    for raw in as_list(assembly.GetComponents(False)):
        component = _sw_type_info.flagged(raw, "IComponent2")
        if component.IsSuppressed() or (not hidden and component.Visible == 0):
            continue
        bodies = as_list(component.GetBodies2(0))
        if not bodies:
            continue
        placement = placement_of(math, component.Transform2)
        read: list[tuple[str, Any, Box, Box]] = []
        for item in bodies:
            body = _sw_type_info.flagged(item, "IBody2")
            box = [float(v) for v in as_list(body.GetBodyBox())]
            if len(box) == 6:
                local = (box[0], box[1], box[2], box[3], box[4], box[5])
                read.append(
                    (str(body.Name), body, local, placement.box_to_model(local))
                )
        if read:
            found.append(Piece(str(component.Name2), placement, read))
    return found


def faces_of(body: Any) -> list[tuple[Any, Box, bool]]:
    """A body's faces: each face, its box (own axes, m) and whether it is planar."""
    found: list[tuple[Any, Box, bool]] = []
    for raw in as_list(body.GetFaces()):
        face = _sw_type_info.flagged(raw, "IFace2")
        box = [float(v) for v in as_list(face.GetBox())]
        normal = [float(v) for v in as_list(face.Normal)]
        if len(box) == 6:
            found.append(
                (
                    face,
                    (box[0], box[1], box[2], box[3], box[4], box[5]),
                    len(normal) == 3 and any(abs(c) > 1e-9 for c in normal),
                )
            )
    return found


def assembly_holes(
    pieces: Sequence[Piece], model: Any, only: set[str] | None, listed: int
) -> dict[str, Any]:
    """Each component's holes that lie near another component's steel, checked across the assembly.

    A hole of one piece is shut as much by another's steel as by its own: a
    fin plate's bolt hole by a tie whose hole doesn't line up, a drain by the
    piece set on it. Only bodies whose box meets another piece's are read
    face by face, and only curved faces near another piece's steel are asked
    about their surface; their holes are checked against every piece near
    them, their own included (``pieces`` only of ``only``, when given).
    """
    steel = [
        Steel(f"{piece.name}/{name}", ref, box, piece.placement)
        for piece in pieces
        for name, ref, _, box in piece.bodies
    ]
    holes: list[Hole] = []
    for piece in pieces:
        if only is not None and piece.name not in only:
            continue
        others = [
            grown(box)
            for other in pieces
            if other is not piece
            for _, _, _, box in other.bodies
        ]
        for name, ref, local, model_box in piece.bodies:
            if not any(boxes_meet(model_box, box) for box in others):
                continue
            for face, face_box, planar in faces_of(ref):
                if planar or not any(
                    boxes_meet(piece.placement.box_to_model(face_box), box)
                    for box in others
                ):
                    continue
                found = cylinder(face)
                hole = hole_of(f"{piece.name}/{name}", local, found) if found else None
                if hole is not None:
                    holes.append(_placed(hole, piece.placement))
    verdicts = check(model, holes, steel) if holes else []
    closed = [v for v in verdicts if v.state == "closed"]
    return {
        "near_steel": sum(1 for v in verdicts if v.state != "pin"),
        "closed_count": len(closed),
        "closed": [entry(v) for v in closed[:listed]],
    }


def _placed(hole: Hole, placement: Placement) -> Hole:
    """A component's hole where it stands in the assembly."""
    centre = placement.to_model(hole.centre)
    at = [round(c * 1000.0, 1) for c in centre]
    return replace(
        hole,
        label=f"the Ø{round(2000.0 * hole.radius, 2):g} hole of {hole.body} at {at}",
        centre=centre,
        axis=placement.vector_to_model(hole.axis),
        u=placement.vector_to_model(hole.u),
        v=placement.vector_to_model(hole.v),
    )
