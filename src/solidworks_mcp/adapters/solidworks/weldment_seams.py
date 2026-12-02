"""Welded tubes' seams: the mark a profile carries, the turn that hides it, reading it back.

A welded tube is rolled from strip and welded along its length, and the seam
shows (a line on a painted tube): it belongs on the side nobody sees, inside
a frame, against a wall, under a handrail. ``build_weldment_profiles`` marks
it on a profile: the bore is drawn ``MARK_MM`` off centre toward the seam,
and the file carries ``Seam`` (``welded`` or ``seamless``), ``Seam angle``
(degrees from the profile's x, counter-clockwise) and ``Seam turns`` (the
turns about its axis that leave the section as it was: ``any``, ``90``,
``180`` or ``360``), which a cut list takes over. ``create_structural_members``
reads them and turns each group so its seams face the way asked;
``check_seams`` reads the mark off each body, so a model checks out the same
later, after trims, patterns, mirrors or a copy into another part.

Measured live on SolidWorks 2025 SP4 before it was written (probe runs, then
``tests/live/test_live_sw_seams.py``):

- The offset bore comes through into every member body exactly: a 40x40x2's
  walls 1.99 and 2.01 mm on the seam's line and 2.00 across it; a 42x2's
  bore axis 0.0100 mm off the outside's (``ISurface::PlaneParams`` is the
  normal, then the root point; ``CylinderParams`` the origin, the axis and
  the radius).
- A split in the bore (an inner wall drawn as two lines, the circle as three
  arcs) does not come through: SolidWorks merges the faces.
- The seam lies along the profile's own direction carried as
  :mod:`.weldment_orientation` says: lone members in five directions, a
  closed frame of one chain, ``Angle`` 30 and 90 degrees.
- ``MirrorProfile`` mirrors in the profile's plane before ``Angle`` turns it:
  ``horizontal`` (axis 1) flips the profile's y, ``vertical`` (axis 2) its x.

Nothing above :func:`read_body` touches COM.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from .. import sw_type_info as _sw_type_info
from . import weldment_orientation as _orient
from .com_utils import as_list
from .weldment_profiles import JOIN_MM, Loop, Outline, Segment

Vector = tuple[float, float, float]

#: How far a welded tube's bore is drawn off centre toward its seam, mm.
MARK_MM = 0.01
#: The profile file's properties (a cut list takes them over).
SEAM, SEAM_ANGLE, SEAM_TURNS = "Seam", "Seam angle", "Seam turns"
WELDED, SEAMLESS = "welded", "seamless"
#: The turns that can leave a section as it was.
TURNS = ("any", "90", "180", "360")
#: A seam this close to the way asked (degrees) is hidden; a square tube's
#: two faces either side of a diagonal ask are 45 off.
HIDDEN_DEG = 46.0
#: A seam this far from the way asked faces the other side: the visible one.
VISIBLE_DEG = 134.0
#: A round tube's seam is turned in steps of this, degrees.
ROUND_STEP_DEG = 0.5
#: The part's property naming the way a member feature's seams were asked.
STORED_PREFIX = "Seams: "
#: A bore off centre by this share of ``MARK_MM`` is marked ...
MARKED_SHARE = (0.5, 1.5)
#: ... and by less than this share, not marked at all.
PLAIN_SHARE = 0.2
#: A tube's sides (walls and bore along its axis) hold at least this share
#: of its area; a plate with a counterbored hole doesn't.
SIDES_SHARE = 0.8
#: A planar face whose normal is this square to the axis (cosine) is a wall.
_WALL_COS = 1e-5
#: Cylinders whose axes are this parallel (cosine) run the same way.
_PARALLEL_COS = 1.0 - 1e-6
#: Planes within this of each other (m) are one plane.
_SAME_PLANE_M = 1e-9
#: A bore's axis lies this near its outside's (m, and share of the radius).
_CONCENTRIC_M, _CONCENTRIC_SHARE = 1e-3, 0.05
#: A point target nearer a member's centre line than this (mm) gives no side.
_ON_AXIS_MM = 1.0
_TARGET_WORDS = {
    "toward": "toward",
    "toward_point": "toward point",
    "away_from_point": "away from point",
}
_STORED = re.compile(
    r"^\s*(toward point|away from point|toward)\s*\[([^\]]*)\]\s*$", re.IGNORECASE
)


def _vector(values: Sequence[float]) -> Vector:
    """Three numbers as a vector."""
    return float(values[0]), float(values[1]), float(values[2])


def _unit(values: Sequence[float]) -> Vector:
    """``values`` scaled to length 1 (``ValueError`` for a zero vector)."""
    return _orient.unit(_vector(values))


# --- the profile: its mark and its properties ---


@dataclass(frozen=True)
class ProfileSeam:
    """What a profile file says of its seam.

    Attributes:
        kind: ``welded`` or ``seamless``.
        angle_deg: Where a welded tube's seam is, degrees counter-clockwise
            from the profile's x.
        turns: The turns that leave the section as it was (``TURNS``).
    """

    kind: str
    angle_deg: float = 0.0
    turns: str = "360"

    @property
    def welded(self) -> bool:
        """Whether there is a seam to hide."""
        return self.kind == WELDED

    def side(self, mirror: str = "none") -> tuple[float, float]:
        """The seam's way in the profile's own plane, after ``MirrorProfile``."""
        angle = math.radians(self.angle_deg)
        x, y = math.cos(angle), math.sin(angle)
        if mirror == "horizontal":
            y = -y
        elif mirror == "vertical":
            x = -x
        return x, y

    def turns_rad(self) -> list[float]:
        """The extra turns (radians) that keep the section as it was, 0 first."""
        if self.turns == "any":
            steps = round(360.0 / ROUND_STEP_DEG)
            return [math.radians(i * ROUND_STEP_DEG) for i in range(steps)]
        step = {"90": 90.0, "180": 180.0}.get(self.turns)
        if step is None:
            return [0.0]
        return [math.radians(i * step) for i in range(round(360.0 / step))]

    def as_dict(self) -> dict[str, Any]:
        """The reply fields."""
        if not self.welded:
            return {"seam": self.kind}
        return {"seam": self.kind, "angle_deg": self.angle_deg, "turns": self.turns}


def _number(text: str) -> float | None:
    """A property's number: ``'90'``, ``'-90.5'`` or ``'-90,5'``."""
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return None


def profile_seam(properties: dict[str, str]) -> ProfileSeam | None:
    """The seam a profile's properties describe; ``None`` when they say nothing."""
    kind = str(properties.get(SEAM) or "").strip().lower()
    if kind == SEAMLESS:
        return ProfileSeam(SEAMLESS)
    if kind != WELDED:
        return None
    angle = _number(str(properties.get(SEAM_ANGLE) or "0")) or 0.0
    turns = str(properties.get(SEAM_TURNS) or "").strip().lower()
    return ProfileSeam(WELDED, angle % 360.0, turns if turns in TURNS else "360")


def seam_properties(kind: str, angle_deg: float, turns: str) -> dict[str, str]:
    """The properties a profile file gets for its seam."""
    if kind == SEAMLESS:
        return {SEAM: SEAMLESS}
    return {SEAM: WELDED, SEAM_ANGLE: f"{angle_deg % 360.0:g}", SEAM_TURNS: turns}


def _moved(segment: Segment, dx: float, dy: float) -> Segment:
    """A segment moved by ``(dx, dy)`` mm."""
    centre = segment.c
    if segment.kind == "arc":
        centre = (centre[0] + dx, centre[1] + dy)
    return replace(
        segment,
        a=(segment.a[0] + dx, segment.a[1] + dy),
        b=(segment.b[0] + dx, segment.b[1] + dy),
        c=centre,
    )


def marked(outline: Outline, angle_deg: float) -> Outline:
    """The outline with its bore drawn ``MARK_MM`` toward the seam.

    Raises:
        ValueError: The outline has no hole: only a tube has a seam to mark.
    """
    if not outline.holes:
        raise ValueError(
            "a welded seam is marked in the bore: the outline has no hole "
            "(only a hollow section is welded along its length)"
        )
    angle = math.radians(angle_deg)
    dx, dy = MARK_MM * math.cos(angle), MARK_MM * math.sin(angle)
    holes = tuple(tuple(_moved(s, dx, dy) for s in hole) for hole in outline.holes)
    return Outline(outline.outer, holes)


def _circle(loop: Loop) -> tuple[tuple[float, float], float] | None:
    """A loop's centre and radius when it is a whole circle."""
    if any(s.kind != "arc" for s in loop):
        return None
    first = loop[0]
    if any(
        math.dist(s.c, first.c) > JOIN_MM or abs(s.r - first.r) > JOIN_MM for s in loop
    ):
        return None
    if abs(abs(sum(s.sweep() for s in loop)) - 2.0 * math.pi) > 1e-6:
        return None
    return first.c, first.r


def _distance(point: tuple[float, float], segment: Segment) -> float:
    """How far a point is from a line or an arc, mm."""
    if segment.kind != "arc":
        (ax, ay), (bx, by) = segment.a, segment.b
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = ((point[0] - ax) * dx + (point[1] - ay) * dy) / length if length else 0.0
        t = max(0.0, min(1.0, t))
        return math.dist(point, (ax + t * dx, ay + t * dy))
    start = math.atan2(segment.a[1] - segment.c[1], segment.a[0] - segment.c[0])
    at = math.atan2(point[1] - segment.c[1], point[0] - segment.c[0])
    sweep = segment.sweep()
    along = (at - start) % math.tau if sweep > 0 else (start - at) % math.tau
    if along <= abs(sweep):
        return abs(math.dist(point, segment.c) - segment.r)
    return min(math.dist(point, segment.a), math.dist(point, segment.b))


def _samples(loop: Loop) -> list[tuple[float, float]]:
    """Points along a loop: each segment's start, middle and, on arcs, quarters."""
    points: list[tuple[float, float]] = []
    for segment in loop:
        points += [segment.a, segment.mid()]
        if segment.kind == "arc":
            start = math.atan2(segment.a[1] - segment.c[1], segment.a[0] - segment.c[0])
            for share in (0.25, 0.75):
                angle = start + share * segment.sweep()
                points.append(
                    (
                        segment.c[0] + segment.r * math.cos(angle),
                        segment.c[1] + segment.r * math.sin(angle),
                    )
                )
    return points


def _turned_onto(
    loops: Sequence[Loop], centre: tuple[float, float], angle: float
) -> bool:
    """Whether every loop, turned by ``angle`` about ``centre``, lies on the loops."""
    c, s = math.cos(angle), math.sin(angle)
    for loop in loops:
        for x, y in _samples(loop):
            dx, dy = x - centre[0], y - centre[1]
            turned = (centre[0] + c * dx - s * dy, centre[1] + s * dx + c * dy)
            if not any(
                _distance(turned, segment) <= JOIN_MM
                for other in loops
                for segment in other
            ):
                return False
    return True


def section_turns(outline: Outline) -> str:
    """The turns about the axis that leave a section as it was: ``any``, ``90``, ``180`` or ``360``.

    Round tubes turn any way; a square tube a quarter turn, a rectangular or
    an oval one half a turn; an angle or a channel only a whole one. The
    turns are about the profile's origin, where a member is pierced and
    ``Angle`` turns it: a section drawn off its origin would move off its
    line when turned, so it gets no turn.
    """
    centre = (0.0, 0.0)
    circles = [_circle(loop) for loop in outline.loops]
    centres = [c[0] for c in circles if c is not None]
    if len(centres) == len(circles) and all(
        math.dist(c, centre) <= JOIN_MM for c in centres
    ):
        return "any"
    for turn, name in ((90.0, "90"), (180.0, "180")):
        angle = math.radians(turn)
        if _turned_onto((outline.outer,), centre, angle) and _turned_onto(
            outline.holes, centre, angle
        ):
            return name
    return "360"


# --- where seams should face ---


@dataclass(frozen=True)
class Target:
    """The way a call asks seams to face.

    Attributes:
        kind: ``toward`` (a direction), ``toward_point`` or ``away_from_point``.
        value: The direction (unit), or the point in mm.
    """

    kind: str
    value: Vector

    def text(self) -> str:
        """The target in words, as the part's property keeps it."""
        numbers = ", ".join(f"{round(c, 4) + 0.0:g}" for c in self.value)
        return f"{_TARGET_WORDS[self.kind]} [{numbers}]"

    def at(self, axis: Vector, centre_mm: Vector) -> Vector | None:
        """The way a member's seam should face, square to its axis.

        Args:
            axis: The member's axis (unit).
            centre_mm: A point on its centre line, mm.

        Returns:
            The unit direction, or ``None`` when the target runs along the
            member (``toward`` within about 6 degrees of it, a point on its
            centre line): any side does.
        """
        if self.kind == "toward":
            v = self.value
            least = math.sqrt(1.0 - _orient.PARALLEL_COS**2)
        else:
            sign = 1.0 if self.kind == "toward_point" else -1.0
            v = _vector(
                [sign * (p - c) for p, c in zip(self.value, centre_mm, strict=True)]
            )
            least = _ON_AXIS_MM
        along = _orient.dot(v, axis)
        square = _vector([c - along * a for c, a in zip(v, axis, strict=True)])
        if math.sqrt(_orient.dot(square, square)) < least:
            return None
        return _orient.unit(square)


def target_of(seams: Any, up: Sequence[float], middles_mm: Sequence[Vector]) -> Target:
    """The target ``seams`` asks: ``inside``, ``down``, or a ``toward``, ``toward_point`` or ``away_from_point``.

    Args:
        seams: ``"inside"``, ``"down"`` or ``{"toward": [x, y, z]}`` (or
            ``toward_point`` / ``away_from_point``, mm).
        up: The members' up: ``down`` is the opposite.
        middles_mm: The members' middles: ``inside`` is toward their mean.

    Raises:
        ValueError: ``seams`` is none of those, or asks for nothing.
    """
    if seams == "inside":
        if not middles_mm:
            raise ValueError("seams 'inside' needs members to find their middle")
        count = len(middles_mm)
        return Target(
            "toward_point",
            _vector([sum(m[k] for m in middles_mm) / count for k in range(3)]),
        )
    if seams == "down":
        return Target("toward", _unit([-c for c in up]))
    if isinstance(seams, dict):
        given = {k: v for k, v in seams.items() if v is not None}
        if len(given) == 1:
            kind, value = next(iter(given.items()))
            if kind in _TARGET_WORDS and len(value) == 3:
                vector = _vector(value)
                return Target(
                    kind, _orient.unit(vector) if kind == "toward" else vector
                )
    raise ValueError(
        "seams is 'inside', 'down', or one of {toward: [x, y, z]}, "
        "{toward_point: [x, y, z]} and {away_from_point: [x, y, z]}"
    )


def parse_target(text: str) -> Target | None:
    """A target the part's property keeps (:meth:`Target.text`); ``None`` if unreadable."""
    found = _STORED.match(text or "")
    if not found:
        return None
    kind = {v: k for k, v in _TARGET_WORDS.items()}[found.group(1).lower()]
    try:
        numbers = [float(c) for c in found.group(2).split(",")]
    except ValueError:
        return None
    if len(numbers) != 3:
        return None
    if kind != "toward":
        return Target(kind, _vector(numbers))
    try:
        return Target(kind, _unit(numbers))
    except ValueError:
        return None


# --- turning a group so its seams face the target ---


def seams_of(
    frames: Sequence[tuple[Vector, Vector]], side: tuple[float, float]
) -> list[Vector]:
    """Each member's seam direction before ``Angle``: the profile's ``side`` in its frame."""
    sx, sy = side
    return [_vector([sx * x[k] + sy * y[k] for k in range(3)]) for x, y in frames]


def off_deg(seam: Sequence[float], wanted: Sequence[float]) -> float:
    """Degrees between a seam's direction and the way it should face."""
    cosine = _orient.dot(_unit(seam), _unit(wanted))
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def _signed(turn: float) -> float:
    """A turn in [-pi, pi]."""
    return math.atan2(math.sin(turn), math.cos(turn))


def best_turn(
    seams: Sequence[Vector],
    axes: Sequence[Vector],
    wanted: Sequence[Vector | None],
    turns: Sequence[float],
) -> tuple[float, float | None]:
    """The extra turn out of ``turns`` that brings a group's seams nearest where wanted.

    One ``Angle`` turns every member of a group, so the turn is the one whose
    worst member misses least (then the least in all, then the smallest turn).

    Args:
        seams: Each member's seam direction at the group's turn so far.
        axes: Each member's axis.
        wanted: Where each should face (``None``: any way).
        turns: The turns allowed, radians; 0 among them.

    Returns:
        ``(turn, worst)``: radians, and the worst member's miss in degrees
        (``None`` when no member asks a side).
    """
    asked = [
        (s, a, w) for s, a, w in zip(seams, axes, wanted, strict=True) if w is not None
    ]
    if not asked:
        return 0.0, None
    best_key: tuple[float, float, float] | None = None
    best = (0.0, 0.0)
    for turn in turns:
        misses = [off_deg(_orient.rotate(s, a, turn), w) for s, a, w in asked]
        key = (round(max(misses), 6), round(sum(misses), 6), abs(_signed(turn)))
        if best_key is None or key < best_key:
            best_key, best = key, (turn, max(misses))
    return best


def turn_group(
    directions: Sequence[Vector],
    middles_mm: Sequence[Vector],
    angle: float,
    side: tuple[float, float],
    target: Target | None,
    turns: Sequence[float],
) -> tuple[float, list[dict[str, Any]]]:
    """The further turn that hides a group's seams, and where each member's seam then faces.

    Args:
        directions: The members' axes, head to tail (one ``Angle`` turns them all).
        middles_mm: Each member's middle, mm.
        angle: The group's ``Angle`` so far, radians.
        side: The seam's way in the profile's plane (:meth:`ProfileSeam.side`).
        target: The way asked; ``None``: the seams stay where they come.
        turns: The turns that leave the section as it was, radians.

    Returns:
        ``(extra, members)``: the further turn, radians, and per member its
        ``axis``, ``seam``, ``toward``, ``off`` (degrees) and ``alone`` (the
        nearest its seam could come, turned alone).
    """
    frames = _orient.chain_frames(list(directions))
    now = [
        _orient.rotate(s, a, angle)
        for s, a in zip(seams_of(frames, side), directions, strict=True)
    ]
    wanted = [
        None if target is None else target.at(a, m)
        for a, m in zip(directions, middles_mm, strict=True)
    ]
    extra, _worst = best_turn(now, directions, wanted, turns)
    members = []
    for a, s, w in zip(directions, now, wanted, strict=True):
        seam = _orient.rotate(s, a, extra)
        members.append(
            {
                "axis": a,
                "seam": seam,
                "toward": w,
                "off": None if w is None else off_deg(seam, w),
                "alone": None if w is None else best_turn([s], [a], [w], turns)[1],
            }
        )
    return extra, members


def verdict(off: float | None) -> str:
    """``hidden``, ``side`` or ``visible`` by how far a seam is from the way asked; ``no side`` without one."""
    if off is None:
        return "no side"
    if off <= HIDDEN_DEG:
        return "hidden"
    if off >= VISIBLE_DEG:
        return "visible"
    return "side"


#: Why a body its cut list calls welded is unclear when its faces aren't a straight tube's.
UNREAD_NOTE = (
    "welded by its cut list, but its faces aren't a straight tube's (an arc "
    "member?): look where its seam is with export_image"
)

#: Verdicts, worst first.
ORDER = {"visible": 0, "side": 1, "no side": 2, "hidden": 3}


def rounded(v: Sequence[float] | None, places: int = 3) -> list[float] | None:
    """A vector for a reply."""
    return None if v is None else [round(c, places) + 0.0 for c in v]


# --- a body: its axis, its bore and its seam ---


@dataclass(frozen=True)
class Plane:
    """A planar face: its outward normal, where it lies along it (m), its area (m²) and loops (0: unread)."""

    normal: Vector
    offset: float
    area: float
    loops: int = 0


@dataclass(frozen=True)
class Cylinder:
    """A cylindrical face: a point on its axis (m), the axis, its radius (m), area (m²) and loops (0: unread)."""

    origin: Vector
    axis: Vector
    radius: float
    area: float
    loops: int = 0


@dataclass
class BodySeam:
    """What a body's faces say of its seam.

    Attributes:
        name: The body's name.
        state: ``marked`` (the bore is ``MARK_MM`` off centre: a welded
            tube's seam), ``plain`` (a tube with its bore centred), ``unclear``
            (off centre by something else) or ``not a tube``.
        axis: The member's axis.
        centre_mm: A point on its centre line, mm.
        shift_mm: How far the bore is off centre, mm.
        seam: The way the seam faces (unit), when marked.
        note: Why it is unclear.
    """

    name: str
    state: str
    axis: Vector | None = None
    centre_mm: Vector | None = None
    shift_mm: float | None = None
    seam: Vector | None = None
    note: str = ""


@dataclass
class _Wall:
    """A pair of opposite walls across the bore."""

    normal: Vector
    #: How far the bore sits off centre toward ``normal``, m.
    shift: float
    #: The middle between their outer faces, along ``normal``, m.
    middle: float = 0.0


def _axis(planes: Sequence[Plane], cylinders: Sequence[Cylinder]) -> Vector | None:
    """The member's axis: the way most of its cylinder area runs, else along its walls."""
    if cylinders:
        clusters: list[tuple[Vector, float]] = []
        for c in cylinders:
            for index, (axis, area) in enumerate(clusters):
                if abs(_orient.dot(axis, c.axis)) > _PARALLEL_COS:
                    clusters[index] = (axis, area + c.area)
                    break
            else:
                clusters.append((c.axis, c.area))
        return _orient.unit(max(clusters, key=lambda pair: pair[1])[0])
    from . import weldment_joints as _joints

    return _joints.member_axis([(p.normal, p.area) for p in planes])


def _basis(axis: Vector) -> tuple[Vector, Vector]:
    """Two unit directions square to ``axis`` and to each other."""
    pivot = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _orient.unit(_orient.cross(axis, pivot))
    return u, _orient.unit(_orient.cross(axis, u))


def _distinct(offsets: Sequence[float]) -> list[float]:
    """The distinct planes among the offsets, ascending."""
    found: list[float] = []
    for value in sorted(offsets):
        if not found or value - found[-1] > _SAME_PLANE_M:
            found.append(value)
    return found


def _walls(planes: Sequence[Plane], axis: Vector) -> list[_Wall]:
    """Each pair of opposite walls with the bore between them.

    Each face's offset is measured along its own outward normal. Of the
    faces facing ``n`` the furthest out is the ``n`` wall's outer face and
    the nearest the ``-n`` wall's inner face (facing into the bore); so the
    ``n`` wall is ``t_plus = max(n) + min(-n)`` thick and the other
    ``t_minus = max(-n) + min(n)``, and a bore moved ``e`` toward ``n``
    makes them ``t - e`` and ``t + e``. The inner faces must stand apart
    (the bore): an I-beam's web or a channel's flange tips don't.
    """
    clusters: list[tuple[Vector, list[float]]] = []
    for p in planes:
        if abs(_orient.dot(p.normal, axis)) >= _WALL_COS:
            continue
        for normal, offsets in clusters:
            if _orient.dot(normal, p.normal) > 1.0 - 1e-9:
                offsets.append(p.offset)
                break
        else:
            clusters.append((p.normal, [p.offset]))
    walls = []
    for i, (n, here_raw) in enumerate(clusters):
        for m, there_raw in clusters[i + 1 :]:
            if _orient.dot(n, m) > -1.0 + 1e-9:
                continue
            here, there = _distinct(here_raw), _distinct(there_raw)
            if len(here) < 2 or len(there) < 2:
                continue
            t_plus, t_minus = here[-1] + there[0], there[-1] + here[0]
            bore = -there[0] - here[0]
            if min(t_plus, t_minus) <= 0 or bore <= 0:
                continue
            if abs(t_plus - t_minus) > 0.2 * min(t_plus, t_minus):
                continue
            walls.append(
                _Wall(n, (t_minus - t_plus) / 2.0, (here[-1] - there[-1]) / 2.0)
            )
    return walls


def _bores(cylinders: Sequence[Cylinder], axis: Vector) -> list[Vector]:
    """Each bore cylinder's offset from the outer one around it, square to the axis (m).

    A bore and its outside are cylinders along the axis, the bore's radius
    smaller and its axis within ``_CONCENTRIC_M`` (and a twentieth of the
    radius): a round tube, an oval tube's ends, a square tube's corners.
    """
    sides = [c for c in cylinders if abs(_orient.dot(c.axis, axis)) > _PARALLEL_COS]
    shifts = []
    for inner in sides:
        best: tuple[float, Vector] | None = None
        for outer in sides:
            if outer.radius <= inner.radius + _SAME_PLANE_M:
                continue
            d = _vector(
                [i - o for i, o in zip(inner.origin, outer.origin, strict=True)]
            )
            along = _orient.dot(d, axis)
            square = _vector([c - along * a for c, a in zip(d, axis, strict=True)])
            size = math.sqrt(_orient.dot(square, square))
            if size > min(_CONCENTRIC_M, _CONCENTRIC_SHARE * outer.radius):
                continue
            if best is None or size < best[0]:
                best = (size, square)
        if best is not None:
            shifts.append(best[1])
    return shifts


def _centre(
    walls: Sequence[_Wall],
    cylinders: Sequence[Cylinder],
    axis: Vector,
    box_centre: Vector,
) -> Vector:
    """A point on the centre line, m: between opposite outer walls, else amid the outer cylinders' axes."""
    point = box_centre
    sides = [c for c in cylinders if abs(_orient.dot(c.axis, axis)) > _PARALLEL_COS]
    if sides:
        outer = max(c.radius for c in sides)
        rims = [c for c in sides if abs(c.radius - outer) <= _SAME_PLANE_M]
        point = _vector([sum(c.origin[k] for c in rims) / len(rims) for k in range(3)])
    for wall in walls:
        shift = wall.middle - _orient.dot(point, wall.normal)
        point = _vector(
            [c + shift * n for c, n in zip(point, wall.normal, strict=True)]
        )
    shift = _orient.dot(box_centre, axis) - _orient.dot(point, axis)
    return _vector([c + shift * a for c, a in zip(point, axis, strict=True)])


def _side(face: Plane | Cylinder, axis: Vector) -> bool:
    """Whether a face runs along the axis: a wall, or a bore or an outside round it."""
    if isinstance(face, Plane):
        return abs(_orient.dot(face.normal, axis)) < _WALL_COS
    return abs(_orient.dot(face.axis, axis)) > _PARALLEL_COS


def _closed(
    planes: Sequence[Plane],
    cylinders: Sequence[Cylinder],
    others: Sequence[int],
    axis: Vector,
) -> bool | None:
    """Whether an end is a ring (a face across the axis with a hole in it); ``None`` if no loops were read.

    A bent angle, channel or Z has a bend's two cylinders round one axis, as
    a round tube has, but each of its ends is one loop.
    """
    faces: list[Plane | Cylinder] = [*planes, *cylinders]
    loops = [f.loops for f in faces if not _side(f, axis)]
    read = [n for n in (*loops, *others) if n > 0]
    return any(n >= 2 for n in read) if read else None


def _across(normals: Sequence[Vector]) -> bool:
    """Whether the wall normals pin a direction down both ways."""
    return any(
        abs(_orient.dot(n, m)) < 0.99
        for i, n in enumerate(normals)
        for m in normals[i + 1 :]
    )


def measure(
    name: str,
    planes: Sequence[Plane],
    cylinders: Sequence[Cylinder],
    box: Sequence[float],
    area: float | None = None,
    others: Sequence[int] = (),
) -> BodySeam:
    """A body's seam from its faces: the axis, the bore's offset and which way it points.

    Opposite walls give the offset along their normal; a round tube's (or an
    oval's ends') bore gives it as its axis's distance from the outside's.
    Walls are used alone when they pin it down both ways (a square or a
    rectangular tube, whose corner radii need not share centres).

    Args:
        name: The body's name.
        planes: Its planar faces.
        cylinders: Its cylindrical faces.
        box: Its bounding box, m.
        area: All its faces' area, m²: a body whose sides hold less than
            ``SIDES_SHARE`` of it is not a tube.
        others: The loops of its faces that are neither planes nor
            cylinders (a cope's saddle): with the planes' and cylinders'
            loops, a body whose ends have no hole is not a tube.
    """
    axis = _axis(planes, cylinders)
    if axis is None:
        return BodySeam(name, "not a tube")
    if _closed(planes, cylinders, others, axis) is False:
        return BodySeam(name, "not a tube", axis=axis)
    walls = _walls(planes, axis)
    bores = _bores(cylinders, axis)
    across = _across([w.normal for w in walls])
    if not (across or bores):
        return BodySeam(name, "not a tube", axis=axis)
    if area:
        sides = sum(
            p.area for p in planes if abs(_orient.dot(p.normal, axis)) < _WALL_COS
        )
        sides += sum(
            c.area for c in cylinders if abs(_orient.dot(c.axis, axis)) > _PARALLEL_COS
        )
        if sides < SIDES_SHARE * area:
            return BodySeam(name, "not a tube", axis=axis)
    u, v = _basis(axis)
    rows: list[tuple[Vector, float]] = [(w.normal, w.shift) for w in walls]
    if not across:
        for shift in bores:
            rows += [(u, _orient.dot(shift, u)), (v, _orient.dot(shift, v))]
    box_centre = _vector([(box[k] + box[k + 3]) / 2.0 for k in range(3)])
    centre = _centre(walls, cylinders, axis, box_centre)
    body = BodySeam(
        name,
        "unclear",
        axis=axis,
        centre_mm=_vector([round(c * 1000.0, 3) for c in centre]),
    )
    a11 = sum(_orient.dot(n, u) ** 2 for n, _ in rows)
    a12 = sum(_orient.dot(n, u) * _orient.dot(n, v) for n, _ in rows)
    a22 = sum(_orient.dot(n, v) ** 2 for n, _ in rows)
    b1 = sum(e * _orient.dot(n, u) for n, e in rows)
    b2 = sum(e * _orient.dot(n, v) for n, e in rows)
    # Walls both ways, or a bore's two components: never singular.
    det = a11 * a22 - a12 * a12
    x = (b1 * a22 - b2 * a12) / det
    y = (a11 * b2 - a12 * b1) / det
    shift = _vector([x * u[k] + y * v[k] for k in range(3)])
    size_mm = math.sqrt(_orient.dot(shift, shift)) * 1000.0
    body.shift_mm = round(size_mm, 5)
    if size_mm < PLAIN_SHARE * MARK_MM:
        body.state = "plain"
        return body
    if not MARKED_SHARE[0] * MARK_MM <= size_mm <= MARKED_SHARE[1] * MARK_MM:
        body.note = (
            f"its bore is {size_mm:.4f} mm off centre, a seam's mark is {MARK_MM}"
        )
        return body
    body.state = "marked"
    # The way the bore was drawn off, as drawn: where create_structural_members
    # predicts it (a seam angle between two walls reads between them).
    body.seam = _orient.unit(shift)
    return body


def read_body(adapter: Any, name: str, body: Any, box: Sequence[float]) -> BodySeam:
    """Read a body's faces' exact surfaces and :func:`measure` its seam.

    Per face: ``IFace2::GetSurface`` and ``GetArea``, then
    ``ISurface::IsPlane`` with ``IFace2::Normal`` (the outward normal) and
    ``PlaneParams`` (its root point), or ``IsCylinder`` with
    ``CylinderParams``; then ``IFace2::GetLoopCount`` of the faces across
    the member's axis (its ends: a ring on a tube).
    """
    planes: list[tuple[Any, Plane]] = []
    cylinders: list[tuple[Any, Cylinder]] = []
    others: list[Any] = []
    total = 0.0
    for raw in as_list(adapter._attempt(lambda: body.GetFaces(), default=None)):
        face = _sw_type_info.flagged(raw, "IFace2")
        area = float(adapter._attempt(lambda f=face: f.GetArea(), default=0.0) or 0.0)
        total += area
        surface = adapter._attempt(
            lambda f=face: _sw_type_info.flagged(f.GetSurface(), "ISurface"),
            default=None,
        )
        if surface is None:
            others.append(face)
            continue
        if adapter._attempt(lambda s=surface: bool(s.IsPlane()), default=False):
            normal = as_list(adapter._attempt(lambda f=face: f.Normal, default=None))
            params = as_list(
                adapter._attempt(lambda s=surface: s.PlaneParams, default=None)
            )
            if len(normal) == 3 and len(params) == 6 and any(normal):
                n = _unit([float(c) for c in normal])
                root = _vector([float(c) for c in params[3:6]])
                planes.append((face, Plane(n, _orient.dot(root, n), area)))
        elif adapter._attempt(lambda s=surface: bool(s.IsCylinder()), default=False):
            params = as_list(
                adapter._attempt(lambda s=surface: s.CylinderParams, default=None)
            )
            if len(params) == 7:
                values = [float(c) for c in params]
                cylinders.append(
                    (
                        face,
                        Cylinder(
                            _vector(values[0:3]), _unit(values[3:6]), values[6], area
                        ),
                    )
                )
        else:
            others.append(face)
    axis = _axis([p for _, p in planes], [c for _, c in cylinders])

    def loops(face: Any) -> int:
        return int(adapter._attempt(lambda: face.GetLoopCount(), default=0) or 0)

    def counted(pairs: Sequence[tuple[Any, Any]]) -> list[Any]:
        return [
            f if axis is None or _side(f, axis) else replace(f, loops=loops(face))
            for face, f in pairs
        ]

    return measure(
        name,
        counted(planes),
        counted(cylinders),
        box,
        total,
        [] if axis is None else [loops(face) for face in others],
    )


def stored_targets(adapter: Any, model: Any) -> dict[str, str]:
    """The ways the part's member features' seams were asked: feature name -> words."""
    manager = _sw_type_info.flagged(
        model.Extension.CustomPropertyManager(""), "ICustomPropertyManager"
    )
    found: dict[str, str] = {}
    for raw in as_list(adapter._attempt(lambda: manager.GetNames(), default=None)):
        name = str(raw)
        if name.startswith(STORED_PREFIX):
            value = adapter._attempt(lambda n=name: manager.Get(n), default="")
            found[name[len(STORED_PREFIX) :]] = str(value or "")
    return found


def store_target(adapter: Any, model: Any, feature: str, target: Target) -> bool:
    """Keep the way a member feature's seams were asked as the part's property; whether it took."""
    from .weldment_profiles import _REPLACE, _TEXT

    manager = _sw_type_info.flagged(
        model.Extension.CustomPropertyManager(""), "ICustomPropertyManager"
    )
    name = f"{STORED_PREFIX}{feature}"
    adapter._attempt(lambda: manager.Add3(name, _TEXT, target.text(), _REPLACE))
    return str(adapter._attempt(lambda: manager.Get(name), default="")) == target.text()


def read_profile_seam(adapter: Any, path: str) -> ProfileSeam | None:
    """The seam a profile file's properties describe, read without showing it.

    Read before the insert: an open profile is read where it is, a closed
    one opened silently, parts opening invisibly (``DocumentVisible``, put
    back after), and left open: the insert takes it from there, and the
    caller closes the profiles it opened. (After the insert the profile
    isn't found open by its path: seen live on SolidWorks 2025.)
    """
    from .io import _byref_int

    app = adapter.swApp
    document = adapter._attempt(lambda: app.GetOpenDocumentByName(path), default=None)
    if document is None:
        shown = adapter._attempt(lambda: bool(app.GetDocumentVisible(1)), default=True)
        adapter._attempt(lambda: app.DocumentVisible(False, 1))
        try:
            document = adapter._attempt(
                lambda: app.OpenDoc6(path, 1, 1, "", _byref_int(), _byref_int()),
                default=None,
            )
        finally:
            adapter._attempt(lambda: app.DocumentVisible(shown, 1))
        if document is None:
            return None
    model = _sw_type_info.flagged(document, "IModelDoc2")
    manager = _sw_type_info.flagged(
        model.Extension.CustomPropertyManager(""), "ICustomPropertyManager"
    )
    return profile_seam(
        {
            name: str(adapter._attempt(lambda n=name: manager.Get(n), default="") or "")
            for name in (SEAM, SEAM_ANGLE, SEAM_TURNS)
        }
    )


# --- the check's findings ---


def _row(
    reading: BodySeam,
    given: Target | None,
    kept: tuple[str, Target] | None,
) -> dict[str, Any]:
    """One welded member's seam: which way it faces and how far from the way asked."""
    target = given or (kept[1] if kept else None)
    wanted = None
    if target is not None and reading.axis is not None and reading.centre_mm:
        wanted = target.at(reading.axis, reading.centre_mm)
    off = (
        None
        if wanted is None or reading.seam is None
        else off_deg(reading.seam, wanted)
    )
    asked = None
    if target is not None:
        asked = "seams" if given else f"kept on {kept[0] if kept else ''}"
    return {
        "body": reading.name,
        "at_mm": rounded(reading.centre_mm, 1),
        "seam": rounded(reading.seam),
        "toward": rounded(wanted),
        "off_deg": None if off is None else round(off, 1),
        "verdict": verdict(off),
        "asked": asked,
    }


def findings(
    params: dict[str, Any],
    readings: Sequence[BodySeam],
    kinds: dict[str, str],
    asks: dict[str, tuple[str, Target]],
    stale: Sequence[str],
    bodies: int,
    seconds: float,
) -> dict[str, Any]:
    """The seam check's findings from the bodies read.

    Args:
        params: ``seams`` (the way asked, over the ways kept) and ``max_listed``.
        readings: Each checked body's :class:`BodySeam`.
        kinds: The cut list's ``Seam`` (``welded``, ``seamless``) by body name.
        asks: The way kept for each body: ``(member feature, target)``.
        stale: Member features the part keeps a way for but no longer has.
        bodies: How many solid bodies the part has.
        seconds: How long reading took.
    """
    listed = int(params.get("max_listed", 25))
    tubes = [
        r
        for r in readings
        if r.state != "not a tube" or kinds.get(r.name) in (WELDED, SEAMLESS)
    ]
    given = None
    if params.get("seams") is not None:
        middles = [r.centre_mm for r in tubes if r.centre_mm is not None]
        given = target_of(params["seams"], _orient.MODEL_UP, middles)
    rows: list[dict[str, Any]] = []
    unmarked: list[str] = []
    unclear: list[dict[str, Any]] = []
    counts = {"seamless": 0, "plain": 0}
    unread = 0
    for reading in tubes:
        kind = kinds.get(reading.name, "")
        if reading.state == "not a tube" and kind == WELDED:
            # Welded by its cut list, but not a straight tube's faces (an arc
            # member, a body cut away): nobody has checked its seam.
            unread += 1
            unclear.append(
                {"body": reading.name, "shift_mm": None, "note": UNREAD_NOTE}
            )
        elif reading.state == "marked":
            rows.append(_row(reading, given, asks.get(reading.name)))
        elif reading.state == "unclear":
            unclear.append(
                {
                    "body": reading.name,
                    "shift_mm": reading.shift_mm,
                    "note": reading.note,
                }
            )
        elif kind == WELDED:
            unmarked.append(reading.name)
        elif kind == SEAMLESS:
            counts["seamless"] += 1
        else:
            counts["plain"] += 1
    rows.sort(key=lambda r: (ORDER[r["verdict"]], r["body"]))
    verdicts = [r["verdict"] for r in rows]
    kept = {feature: target.text() for feature, target in asks.values()}
    data: dict[str, Any] = {
        "bodies": bodies,
        "checked_bodies": len(readings),
        "tubes": len(tubes),
        "welded": len(rows) + len(unmarked) + unread,
        **{name.replace(" ", "_"): verdicts.count(name) for name in ORDER},
        "unmarked": {"count": len(unmarked), "bodies": unmarked[:listed]},
        **counts,
        "unclear": unclear[:listed],
        "members": rows[:listed],
        "asked": {"seams": given.text()} if given else kept,
    }
    if stale:
        data["stale"] = list(stale)
    data["clean"] = not (
        data["visible"] or data["side"] or data["no_side"] or unmarked or unclear
    )
    data["seconds"] = round(seconds, 2)
    return data
