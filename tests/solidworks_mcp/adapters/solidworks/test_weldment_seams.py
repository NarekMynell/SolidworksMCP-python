"""Tests for welded tubes' seams: the mark, the turn that hides it, reading it off a body.

Bodies are built face by face as SolidWorks reports them (an exact plane is
its outward normal and a root point, a cylinder its axis and radius), in a
member frame turned and moved anywhere in the model.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import weldment_orientation as o
from solidworks_mcp.adapters.solidworks import weldment_seams as ws
from solidworks_mcp.adapters.solidworks.weldment_profiles import check_outline

FIXTURE = (
    Path(__file__).parents[3]
    / "live"
    / "data"
    / "weldment_profiles"
    / "opus_profiles.json"
)
M = 0.001  # one millimetre in metres
X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def close(a: Any, b: Any, tol: float = 1e-6) -> bool:
    return all(abs(p - q) <= tol for p, q in zip(a, b, strict=True))


def _outline(shape: str) -> Any:
    entry = next(
        p
        for p in json.loads(FIXTURE.read_text(encoding="utf-8"))["profiles"]
        if p["shape"] == shape
    )
    return check_outline(entry["outline"])


def _line(a: list[float], b: list[float]) -> dict[str, Any]:
    return {"k": "line", "a": a, "b": b}


def _square_tube(size: float, t: float, at: tuple[float, float] = (0.0, 0.0)) -> Any:
    """A square tube with sharp corners, centred on ``at`` (the origin)."""
    h, i = size / 2.0, size / 2.0 - t
    outer = [[at[0] + u, at[1] + v] for u, v in ((-h, -h), (h, -h), (h, h), (-h, h))]
    inner = [[at[0] + u, at[1] + v] for u, v in ((-i, i), (i, i), (i, -i), (-i, -i))]
    return check_outline(
        {
            "outer": [_line(outer[k], outer[(k + 1) % 4]) for k in range(4)],
            "holes": [[_line(inner[k], inner[(k + 1) % 4]) for k in range(4)]],
        }
    )


# --- the profile: its properties and its mark ---


def test_a_profiles_seam_is_read_from_its_properties() -> None:
    welded = ws.profile_seam(
        {"Seam": "Welded", "Seam angle": "-90,5", "Seam turns": "180"}
    )
    assert welded == ws.ProfileSeam("welded", 269.5, "180")
    assert welded.welded and welded.as_dict() == {
        "seam": "welded",
        "angle_deg": 269.5,
        "turns": "180",
    }
    assert ws.profile_seam({"Seam": "seamless"}) == ws.ProfileSeam("seamless")
    assert ws.profile_seam({"Seam": "seamless"}).as_dict() == {"seam": "seamless"}  # type: ignore[union-attr]
    assert ws.profile_seam({}) is None
    assert ws.profile_seam({"Seam": "maybe"}) is None
    # an unreadable angle is 0, unknown turns are a whole turn
    odd = ws.profile_seam({"Seam": "welded", "Seam angle": "left", "Seam turns": "7"})
    assert odd == ws.ProfileSeam("welded", 0.0, "360")


def test_properties_are_written_as_they_are_read() -> None:
    written = ws.seam_properties("welded", -90.0, "90")
    assert written == {"Seam": "welded", "Seam angle": "270", "Seam turns": "90"}
    assert ws.profile_seam(written) == ws.ProfileSeam("welded", 270.0, "90")
    assert ws.seam_properties("seamless", 30.0, "any") == {"Seam": "seamless"}


def test_mirroring_flips_the_seams_side_in_the_profiles_plane() -> None:
    seam = ws.ProfileSeam("welded", 30.0)
    x, y = math.cos(math.radians(30)), math.sin(math.radians(30))
    assert close(seam.side(), (x, y))
    assert close(seam.side("horizontal"), (x, -y))
    assert close(seam.side("vertical"), (-x, y))


@pytest.mark.parametrize(
    ("turns", "count", "step"),
    [("any", 720, 0.5), ("90", 4, 90.0), ("180", 2, 180.0), ("360", 1, 360.0)],
)
def test_the_turns_that_keep_a_section(turns: str, count: int, step: float) -> None:
    found = ws.ProfileSeam("welded", 0.0, turns).turns_rad()
    assert len(found) == count and found[0] == 0.0
    if count > 1:
        assert math.degrees(found[1]) == pytest.approx(step)


def test_the_mark_moves_the_bore_toward_the_seam() -> None:
    tube = _outline("rect_tube")
    marked = ws.marked(tube, 90.0)
    assert marked.outer == tube.outer
    for before, after in zip(tube.holes[0], marked.holes[0], strict=True):
        assert close(after.a, (before.a[0], before.a[1] + ws.MARK_MM), 1e-12)
        assert close(after.b, (before.b[0], before.b[1] + ws.MARK_MM), 1e-12)
        if before.kind == "arc":
            assert close(after.c, (before.c[0], before.c[1] + ws.MARK_MM), 1e-12)
    with pytest.raises(ValueError, match="no hole"):
        ws.marked(_outline("angle"), 0.0)


@pytest.mark.parametrize(
    ("shape", "turns"),
    [
        ("round_tube", "any"),
        ("rect_tube", "180"),
        ("oval_tube", "180"),
        ("angle", "360"),
        ("channel", "360"),
        ("tee", "360"),
        # Pierced at its foot (y = 0): half a turn would hang it below its line.
        ("i_beam", "360"),
        ("square_bar", "90"),
        ("hex_bar", "180"),
    ],
)
def test_a_sections_turns_come_from_its_outline(shape: str, turns: str) -> None:
    assert ws.section_turns(_outline(shape)) == turns


def test_a_square_tube_turns_a_quarter_and_its_turns_come_before_the_mark() -> None:
    tube = _square_tube(40.0, 2.0)
    assert ws.section_turns(tube) == "90"
    # The mark is ten times the join tolerance: the turns are the section's,
    # read before it is marked.
    assert ws.section_turns(ws.marked(tube, 0.0)) == "360"


def _circle_loop(x: float, y: float, r: float, ccw: bool) -> list[dict[str, Any]]:
    east, west = [x + r, y], [x - r, y]
    first, second = (east, west) if ccw else (west, east)
    return [
        {"k": "arc", "a": first, "b": second, "c": [x, y], "r": r, "ccw": ccw},
        {"k": "arc", "a": second, "b": first, "c": [x, y], "r": r, "ccw": ccw},
    ]


def test_turns_are_about_the_origin_where_a_member_is_pierced() -> None:
    """``Angle`` turns a section about its origin: one drawn off it would leave its line."""
    assert ws.section_turns(_square_tube(40.0, 2.0)) == "90"
    assert ws.section_turns(_square_tube(40.0, 2.0, at=(20.0, 20.0))) == "360"
    round_tube = {
        "outer": _circle_loop(0.0, 0.0, 21.2, True),
        "holes": [_circle_loop(0.0, 0.0, 19.2, False)],
    }
    assert ws.section_turns(check_outline(round_tube)) == "any"
    off = {
        "outer": _circle_loop(30.0, 0.0, 21.2, True),
        "holes": [_circle_loop(30.0, 0.0, 19.2, False)],
    }
    assert ws.section_turns(check_outline(off)) == "360"


def test_a_loop_of_arcs_is_a_circle_only_round_one_centre_once() -> None:
    r = math.hypot(10.0, 10.0)
    lens = check_outline(
        {
            "outer": [
                {
                    "k": "arc",
                    "a": [0, -10],
                    "b": [0, 10],
                    "c": [-10, 0],
                    "r": r,
                    "ccw": True,
                },
                {
                    "k": "arc",
                    "a": [0, 10],
                    "b": [0, -10],
                    "c": [10, 0],
                    "r": r,
                    "ccw": True,
                },
            ],
            "holes": [],
        }
    )
    assert ws._circle(lens.outer) is None
    assert ws.section_turns(lens) == "180"
    half = {"k": "arc", "c": [0, 0], "r": 10.0, "ccw": True}
    east, west = (
        {**half, "a": [10, 0], "b": [-10, 0]},
        {**half, "a": [-10, 0], "b": [10, 0]},
    )
    twice = check_outline({"outer": [east, west, east, west], "holes": []})
    assert ws._circle(twice.outer) is None  # wound round twice: no round tube's


def test_distance_to_an_arc_beyond_its_ends_is_to_the_nearer_end() -> None:
    arc = _outline("round_tube").outer[0]  # the upper half, from (28.5, 0)
    assert ws._distance((0.0, 30.0), arc) == pytest.approx(1.5)
    assert ws._distance((0.0, -30.0), arc) == pytest.approx(math.hypot(28.5, 30.0))
    clockwise = _outline("round_tube").holes[0][0]  # the bore's lower half
    assert ws._distance((0.0, -26.0), clockwise) == pytest.approx(1.0)


# --- where seams should face ---


def test_targets_are_kept_in_words_and_read_back() -> None:
    for target in (
        ws.Target("toward", (0.0, -1.0, 0.0)),
        ws.Target("toward_point", (500.0, 300.5, 0.0)),
        ws.Target("away_from_point", (-1.0, 2.0, 3000.0)),
    ):
        assert ws.parse_target(target.text()) == target
    assert ws.Target("toward_point", (500.0, 300.5, 0.0)).text() == (
        "toward point [500, 300.5, 0]"
    )
    assert ws.parse_target("Toward [0, 0, 2]") == ws.Target("toward", Z)
    for unreadable in (
        "",
        "inside",
        "toward [0, 0]",
        "toward [a, b, c]",
        "toward [0, 0, 0]",
    ):
        assert ws.parse_target(unreadable) is None


def test_a_target_is_square_to_the_member() -> None:
    down = ws.Target("toward", (0.0, -1.0, 0.0))
    assert close(down.at(X, (0.0, 0.0, 0.0)), (0.0, -1.0, 0.0))  # type: ignore[arg-type]
    # a sloped member: the part of down square to it
    slope = o.unit((1.0, 1.0, 0.0))
    want = down.at(slope, (0.0, 0.0, 0.0))
    assert want is not None and abs(o.dot(want, slope)) < 1e-12 and want[1] < 0
    assert down.at(Y, (0.0, 0.0, 0.0)) is None  # a column: down runs along it
    inside = ws.Target("toward_point", (500.0, 500.0, 0.0))
    assert close(inside.at(X, (500.0, 0.0, 0.0)), Y)  # type: ignore[arg-type]
    away = ws.Target("away_from_point", (500.0, 500.0, 0.0))
    assert close(away.at(X, (0.0, 0.0, 0.0)), (0.0, -1.0, 0.0))  # type: ignore[arg-type]
    on_axis = ws.Target("toward_point", (900.0, 0.5, 0.0))
    assert on_axis.at(X, (0.0, 0.0, 0.0)) is None  # on its centre line


def test_the_ways_a_call_asks() -> None:
    middles = [
        (500.0, 0.0, 0.0),
        (1000.0, 500.0, 0.0),
        (500.0, 1000.0, 0.0),
        (0.0, 500.0, 0.0),
    ]
    assert ws.target_of("inside", Y, middles) == ws.Target(
        "toward_point", (500.0, 500.0, 0.0)
    )
    assert ws.target_of("down", (0.0, 0.0, 2.0), []) == ws.Target(
        "toward", (0.0, 0.0, -1.0)
    )
    assert ws.target_of({"toward": [0, 0, -5]}, Y, []) == ws.Target(
        "toward", (0.0, 0.0, -1.0)
    )
    assert ws.target_of({"away_from_point": [1, 2, 3], "toward": None}, Y, []) == (
        ws.Target("away_from_point", (1.0, 2.0, 3.0))
    )
    for wrong in (
        "up",
        {},
        {"toward": [0, 1]},
        {"toward": [0, 0, 1], "toward_point": [0, 0, 0]},
        {"sideways": [1, 0, 0]},
    ):
        with pytest.raises(ValueError, match="seams is 'inside'"):
            ws.target_of(wrong, Y, middles)
    with pytest.raises(ValueError, match="needs members"):
        ws.target_of("inside", Y, [])


# --- turning a group ---


def test_one_turn_puts_a_closed_frames_seams_inside() -> None:
    """A square frame drawn counter-clockwise, seams out of its plane: a quarter turn takes all inside."""
    corners = [
        (0.0, 0.0, 0.0),
        (1000.0, 0.0, 0.0),
        (1000.0, 1000.0, 0.0),
        (0.0, 1000.0, 0.0),
    ]
    ends = [(corners[k], corners[(k + 1) % 4]) for k in range(4)]
    axes = [o.direction(a, b) for a, b in ends]
    middles = [tuple((p + q) / 2.0 for p, q in zip(a, b, strict=True)) for a, b in ends]
    seams = [Z] * 4
    target = ws.target_of("inside", Y, middles)  # type: ignore[arg-type]
    wanted = [target.at(a, m) for a, m in zip(axes, middles, strict=True)]  # type: ignore[arg-type]

    turn, worst = ws.best_turn(
        seams, axes, wanted, ws.ProfileSeam("welded", 0, "90").turns_rad()
    )

    assert math.degrees(turn) == pytest.approx(270.0) and worst == pytest.approx(
        0.0, abs=1e-6
    )
    for s, a, w in zip(seams, axes, wanted, strict=True):
        assert ws.off_deg(o.rotate(s, a, turn), w) == pytest.approx(0.0, abs=1e-6)  # type: ignore[arg-type]


def test_a_rectangular_tube_can_miss_and_ties_keep_the_smallest_turn() -> None:
    # The seam faces sideways and the section turns only by half turns.
    turn, worst = ws.best_turn([Z], [X], [(0.0, -1.0, 0.0)], [0.0, math.pi])
    assert (turn, worst) == (0.0, pytest.approx(90.0))
    # A round tube turns to it.
    turn, worst = ws.best_turn(
        [Z], [X], [(0.0, -1.0, 0.0)], ws.ProfileSeam("welded", 0, "any").turns_rad()
    )
    assert math.degrees(turn) == pytest.approx(90.0) and worst == pytest.approx(
        0.0, abs=1e-6
    )
    assert ws.best_turn([Z], [Y], [None], [0.0, math.pi]) == (0.0, None)


def test_the_seams_of_a_frame_before_its_turn() -> None:
    frames = o.chain_frames([X, Y])
    assert close(ws.seams_of(frames, (1.0, 0.0))[0], frames[0][0])
    assert close(ws.seams_of(frames, (0.0, 1.0))[1], frames[1][1])


@pytest.mark.parametrize(
    ("off", "verdict"),
    [
        (None, "no side"),
        (0.0, "hidden"),
        (46.0, "hidden"),
        (46.1, "side"),
        (133.9, "side"),
        (134.0, "visible"),
        (180.0, "visible"),
    ],
)
def test_verdicts(off: float | None, verdict: str) -> None:
    assert ws.verdict(off) == verdict


def test_rounded_vectors() -> None:
    assert ws.rounded(None) is None
    assert ws.rounded((0.12345, -0.0, 1.0)) == [0.123, 0.0, 1.0]


# --- a body's faces ---


class _Body:
    """A member's faces in its own frame (profile x, profile y, axis), placed in the model."""

    def __init__(
        self,
        x: tuple[float, float, float] = X,
        y: tuple[float, float, float] = Y,
        at_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
        length_mm: float = 1000.0,
    ) -> None:
        self.x, self.y = x, y
        self.a = o.cross(x, y)
        self.at = tuple(c * M for c in at_mm)
        self.length = length_mm * M
        self.planes: list[ws.Plane] = []
        self.cylinders: list[ws.Cylinder] = []
        self.corners: list[tuple[float, float]] = []

    def world(self, u: float, v: float, w: float = 0.0) -> tuple[float, float, float]:
        return tuple(u * self.x[k] + v * self.y[k] + w * self.a[k] for k in range(3))  # type: ignore[return-value]

    def plane(self, nu: float, nv: float, along_mm: float, side_mm: float) -> None:
        """A side face: outward normal (nu, nv) in the profile, ``along_mm`` out along it, ``side_mm`` wide."""
        normal = self.world(nu, nv)
        offset = along_mm * M + o.dot(self.at, normal)
        self.planes.append(ws.Plane(normal, offset, side_mm * M * self.length))

    def cylinder(self, u_mm: float, v_mm: float, r_mm: float) -> None:
        centre = self.world(u_mm * M, v_mm * M)
        origin = tuple(c + d for c, d in zip(centre, self.at, strict=True))
        self.cylinders.append(
            ws.Cylinder(origin, self.a, r_mm * M, math.pi * r_mm * M * self.length / 2)  # type: ignore[arg-type]
        )

    def ends(self, area_mm2: float, loops: int = 0) -> None:
        """The two end faces, at the member's start and its length along it (``loops``: 0 unread)."""
        for sign, along in ((1.0, self.length), (-1.0, 0.0)):
            normal = tuple(sign * c for c in self.a)
            offset = along + o.dot(self.at, normal)
            self.planes.append(ws.Plane(normal, offset, area_mm2 * M * M, loops))  # type: ignore[arg-type]

    def box(self, half_u: float, half_v: float) -> tuple[float, ...]:
        points = [
            self.world(su * half_u * M, sv * half_v * M, sw * self.length)
            for su in (-1, 1)
            for sv in (-1, 1)
            for sw in (0, 1)
        ]
        lo = [min(p[k] for p in points) + self.at[k] for k in range(3)]
        hi = [max(p[k] for p in points) + self.at[k] for k in range(3)]
        return (*lo, *hi)

    def measure(
        self, name: str, half_u: float, half_v: float, area: bool = True
    ) -> ws.BodySeam:
        total = sum(p.area for p in self.planes) + sum(c.area for c in self.cylinders)
        return ws.measure(
            name,
            self.planes,
            self.cylinders,
            self.box(half_u, half_v),
            total if area else None,
        )


def _rhs(
    body: _Body, b: float, h: float, t: float, ro: float, e: tuple[float, float]
) -> _Body:
    """A rectangular tube b wide (profile x) and h high, its bore moved ``e`` mm."""
    ex, ey = e
    for sign in (1.0, -1.0):
        body.plane(sign, 0.0, b / 2, h - 2 * ro)  # outer side walls
        body.plane(0.0, sign, h / 2, b - 2 * ro)
        body.plane(-sign, 0.0, -(b / 2 - t + sign * ex), h - 2 * ro)  # inner faces
        body.plane(0.0, -sign, -(h / 2 - t + sign * ey), b - 2 * ro)
    for su in (1.0, -1.0):
        for sv in (1.0, -1.0):
            u, v = su * (b / 2 - ro), sv * (h / 2 - ro)
            body.cylinder(u, v, ro)
            body.cylinder(u + ex, v + ey, ro - t)
    body.ends(2 * (b + h) * t)
    return body


def _chs(
    body: _Body, d: float, t: float, e: tuple[float, float], loops: int = 0
) -> _Body:
    body.cylinder(0.0, 0.0, d / 2)
    body.cylinder(0.0, 0.0, d / 2)  # SolidWorks gives a tube's outside as two halves
    body.cylinder(e[0], e[1], d / 2 - t)
    body.ends(math.pi * d * t, loops)
    return body


def _bent_angle(body: _Body, b: float, t: float, r: float, loops: int = 0) -> _Body:
    """A cold-formed angle: legs b along profile x and y from its heel, its bend two cylinders round one axis."""
    flat = b - (r + t)
    body.plane(-1.0, 0.0, 0.0, flat)  # the upright leg's back
    body.plane(1.0, 0.0, t, flat)  # its inside
    body.plane(0.0, 1.0, b, t)  # its tip
    body.plane(0.0, -1.0, 0.0, flat)  # the lying leg's underside
    body.plane(0.0, 1.0, t, flat)  # its top
    body.plane(1.0, 0.0, b, t)  # its tip
    body.cylinder(r + t, r + t, r + t)  # the bend's outside
    body.cylinder(r + t, r + t, r)  # its inside, round the same axis
    body.ends(2 * b * t, loops)
    return body


def _oval(body: _Body, h: float, b: float, t: float, e: tuple[float, float]) -> _Body:
    """An oval tube: flats at profile x = +-b/2, round ends along y."""
    c = h / 2 - b / 2
    for sign in (1.0, -1.0):
        body.plane(sign, 0.0, b / 2, 2 * c)
        body.plane(-sign, 0.0, -(b / 2 - t + sign * e[0]), 2 * c)
        body.cylinder(0.0, sign * c, b / 2)
        body.cylinder(e[0], sign * c + e[1], b / 2 - t)
    body.ends(2 * (h + b) * t)
    return body


def _i_beam(body: _Body, h: float, b: float, s: float, tf: float, r: float) -> _Body:
    for sign in (1.0, -1.0):
        body.plane(0.0, sign, h / 2, b)  # flange outsides
        body.plane(
            0.0, -sign, -(h / 2 - tf), (b - s) / 2 - r
        )  # flange insides, each side of the web
        body.plane(0.0, -sign, -(h / 2 - tf), (b - s) / 2 - r)
        body.plane(sign, 0.0, b / 2, tf)  # flange tips
        body.plane(sign, 0.0, b / 2, tf)
        body.plane(sign, 0.0, s / 2, h - 2 * tf - 2 * r)  # web
        for sv in (1.0, -1.0):
            body.cylinder(sign * (s / 2 + r), sv * (h / 2 - tf - r), r)
    body.ends(2 * b * tf + h * s)
    return body


def _channel(body: _Body, h: float, b: float, s: float, tf: float) -> _Body:
    body.plane(-1.0, 0.0, 0.0, h)  # the web's back, the flanges' backs in its plane
    body.plane(1.0, 0.0, s, h - 2 * tf)  # the web's inside
    for sign in (1.0, -1.0):
        body.plane(0.0, sign, h / 2, b)
        body.plane(0.0, -sign, -(h / 2 - tf), b - s)
        body.plane(1.0, 0.0, b, tf)  # tips
        body.cylinder(s + 7.0, sign * (h / 2 - tf - 7.0), 7.0)  # root
        body.cylinder(b - 3.0, sign * (h / 2 - 3.0), 3.0)  # tip
    body.ends(2 * b * tf + h * s)
    return body


@pytest.mark.parametrize(
    ("x", "y"),
    [(X, Y), (Y, Z), (o.unit((1.0, 1.0, 0.0)), o.unit((-1.0, 1.0, 1.0)))],
    ids=["along z", "along x", "skew"],
)
def test_a_marked_square_tubes_seam_is_read_off_its_walls(x: Any, y: Any) -> None:
    y = o.unit(tuple(c - o.dot(y, x) * d for c, d in zip(y, x, strict=True)))
    body = _rhs(
        _Body(x, y, at_mm=(120.0, -40.0, 300.0)), 40, 40, 2, 4, (ws.MARK_MM, 0.0)
    )

    read = body.measure("Frame[1]", 20, 20)

    assert read.state == "marked", read
    assert close(read.seam, x)  # type: ignore[arg-type]
    assert close(read.axis, body.a) or close(read.axis, tuple(-c for c in body.a))  # type: ignore[arg-type]
    assert read.shift_mm == pytest.approx(ws.MARK_MM, abs=1e-6)
    # the centre line passes through the member's origin
    centre = [c / 1000.0 for c in read.centre_mm]  # type: ignore[union-attr]
    offset = [c - a for c, a in zip(centre, body.at, strict=True)]
    along = o.dot(offset, body.a)
    assert math.dist([along * a for a in body.a], offset) < 1e-6


def test_a_rectangular_tubes_seam_reads_as_it_was_drawn() -> None:
    read = _rhs(_Body(), 60, 80, 2.7, 5.4, (0.0, -ws.MARK_MM)).measure("R", 30, 40)
    assert read.state == "marked" and close(read.seam, (0.0, -1.0, 0.0))  # type: ignore[arg-type]
    # ten degrees off a wall's middle reads ten degrees: where create predicts it
    ten = math.radians(10.0)
    e = (ws.MARK_MM * math.cos(ten), ws.MARK_MM * math.sin(ten))
    tilted = _rhs(_Body(), 40, 40, 2, 4, e).measure("T", 20, 20)
    assert tilted.state == "marked"
    assert ws.off_deg(tilted.seam, (math.cos(ten), math.sin(ten), 0.0)) < 1e-6  # type: ignore[arg-type]
    # a seam off a wall's middle (a corner) stays where the bore points
    diagonal = ws.MARK_MM / math.sqrt(2)
    corner = _rhs(_Body(), 60, 80, 2.7, 5.4, (diagonal, diagonal)).measure("C", 30, 40)
    assert corner.state == "marked" and close(corner.seam, o.unit((1.0, 1.0, 0.0)))  # type: ignore[arg-type]


@pytest.mark.parametrize("angle", [0.0, 90.0, 225.0])
def test_a_round_tubes_seam_is_where_its_bore_leans(angle: float) -> None:
    e = (
        ws.MARK_MM * math.cos(math.radians(angle)),
        ws.MARK_MM * math.sin(math.radians(angle)),
    )
    read = _chs(_Body(Y, Z), 57, 3.5, e).measure("Rail", 28.5, 28.5)
    want = tuple(
        math.cos(math.radians(angle)) * a + math.sin(math.radians(angle)) * b
        for a, b in zip(Y, Z, strict=True)
    )
    assert read.state == "marked" and close(read.seam, want)  # type: ignore[arg-type]


def test_an_oval_tubes_seam_from_its_flats_and_its_ends() -> None:
    flat = _oval(_Body(), 60, 30, 1.5, (ws.MARK_MM, 0.0)).measure("O", 15, 30)
    assert flat.state == "marked" and close(flat.seam, X)  # type: ignore[arg-type]
    end = _oval(_Body(), 60, 30, 1.5, (0.0, ws.MARK_MM)).measure("O", 15, 30)
    assert end.state == "marked" and close(end.seam, Y)  # type: ignore[arg-type]


def test_plain_unclear_and_not_tubes() -> None:
    plain = _rhs(_Body(), 40, 40, 2, 4, (0.0, 0.0)).measure("P", 20, 20)
    assert (plain.state, plain.shift_mm) == ("plain", 0.0)
    unclear = _chs(_Body(), 42, 2, (0.05, 0.0)).measure("U", 21, 21)
    assert unclear.state == "unclear" and "0.0500 mm off centre" in unclear.note
    for body, half in (
        (_i_beam(_Body(), 200, 100, 5.6, 8.5, 12), (50, 100)),
        (_channel(_Body(), 100, 46, 4.5, 7.6), (46, 50)),
    ):
        assert body.measure("Beam", *half).state == "not a tube"
    bar = _Body()
    bar.cylinder(0, 0, 10)
    bar.ends(math.pi * 100)
    assert bar.measure("Bar", 10, 10).state == "not a tube"
    # walls 1.4 and 2.6 mm thick (a box of unequal plates, no mark) aren't a pair
    box = _rhs(_Body(), 40, 40, 2, 4, (0.6, 0.0)).measure("Box", 20, 20)
    assert box.state == "not a tube"
    nothing = ws.measure("Empty", [], [], (0, 0, 0, 1, 1, 1))
    assert nothing.state == "not a tube" and nothing.axis is None


def test_a_bent_open_section_is_no_tube_once_its_ends_are_read() -> None:
    # Its bend's two cylinders share an axis, as a round tube's outside and bore do ...
    assert _bent_angle(_Body(), 50, 3, 3).measure("L", 50, 50).state == "plain"
    # ... but each of its ends is one loop: there is no bore.
    angle = _bent_angle(_Body(), 50, 3, 3, loops=1).measure("L", 50, 50)
    assert angle.state == "not a tube" and angle.axis is not None
    tube = _chs(_Body(), 42, 2, (ws.MARK_MM, 0.0), loops=2).measure("C", 21, 21)
    assert tube.state == "marked"


def test_a_plate_with_a_counterbore_is_no_tube() -> None:
    plate = _Body()  # a 200 x 100 plate, 10 thick along the axis
    plate.length = 10 * M
    for sign in (1.0, -1.0):
        plate.plane(sign, 0.0, 100, 100)
        plate.plane(0.0, sign, 50, 200)
    plate.cylinder(0, 0, 9)  # the hole and its counterbore
    plate.cylinder(0, 0, 15)
    plate.ends(200 * 100)
    assert plate.measure("Plate", 100, 50).state == "not a tube"
    # without the whole area the counterbore looks like a tube's bore
    assert plate.measure("Plate", 100, 50, area=False).state == "plain"


# --- reading through COM ---


class _Surface:
    def __init__(
        self, plane: ws.Plane | None = None, cylinder: ws.Cylinder | None = None
    ) -> None:
        self.plane, self.cylinder = plane, cylinder

    def IsPlane(self) -> bool:
        return self.plane is not None

    def IsCylinder(self) -> bool:
        return self.cylinder is not None

    @property
    def PlaneParams(self) -> tuple:
        assert self.plane is not None
        n = self.plane.normal
        # the root point: any point of the plane; here off its foot by a step along it
        foot = [c * self.plane.offset for c in n]
        side = o.unit(o.cross(n, (0.3, 0.5, 0.7)))
        return (*n, *(f + 0.2 * s for f, s in zip(foot, side, strict=True)))

    @property
    def CylinderParams(self) -> tuple:
        assert self.cylinder is not None
        return (*self.cylinder.origin, *self.cylinder.axis, self.cylinder.radius)


class _Face:
    def __init__(
        self, area: float, surface: Any, normal: Any = None, loops: int = 0
    ) -> None:
        self.area, self.surface, self.normal = area, surface, normal
        self.loops, self.loop_reads = loops, 0

    def GetLoopCount(self) -> int:
        self.loop_reads += 1
        return self.loops

    def GetArea(self) -> float:
        return self.area

    def GetSurface(self) -> Any:
        if self.surface == "fails":
            raise RuntimeError("no surface")
        return self.surface

    @property
    def Normal(self) -> Any:
        return self.normal


class _A:
    def __init__(self, app: Any = None) -> None:
        self.swApp = app

    def _attempt(self, fn: Any, default: Any = None) -> Any:
        try:
            return fn()
        except Exception:
            return default


def _com_faces(body: _Body) -> list[_Face]:
    faces = [_Face(p.area, _Surface(plane=p), p.normal, p.loops) for p in body.planes]
    faces += [
        _Face(c.area, _Surface(cylinder=c), loops=c.loops) for c in body.cylinders
    ]
    return faces


def test_only_the_faces_across_a_body_have_their_loops_read() -> None:
    angle = _bent_angle(_Body(Y, Z, at_mm=(0.0, 0.0, 300.0)), 50, 3, 3, loops=1)
    faces = _com_faces(angle)
    cope = _Face(1e-6, _Surface(), loops=1)  # a saddle: neither plane nor cylinder
    com = SimpleNamespace(GetFaces=lambda: (*faces, cope))

    read = ws.read_body(_A(), "Leg[1]", com, angle.box(50, 50))

    assert read.state == "not a tube"
    ends = {id(f) for f in faces if f.surface.plane is not None and f.loops}
    assert [f.loop_reads for f in faces] == [int(id(f) in ends) for f in faces]
    assert len(ends) == 2 and cope.loop_reads == 1
    tube = _chs(_Body(X, Y), 42, 2, (0.0, ws.MARK_MM), loops=2)
    ring = ws.read_body(
        _A(),
        "Rail[1]",
        SimpleNamespace(GetFaces=lambda: tuple(_com_faces(tube))),
        tube.box(21, 21),
    )
    assert ring.state == "marked" and close(ring.seam, Y)  # type: ignore[arg-type]


def test_a_body_is_read_through_its_faces_surfaces() -> None:
    tube = _rhs(_Body(Y, Z, at_mm=(0.0, 500.0, 0.0)), 40, 40, 2, 4, (0.0, ws.MARK_MM))
    faces = _com_faces(tube)
    faces += [
        _Face(1e-6, "fails"),  # a face SolidWorks gives no surface for
        _Face(1e-6, _Surface()),  # a cone, a torus: neither plane nor cylinder
        _Face(
            1e-6, _Surface(plane=ws.Plane(X, 0.0, 0.0)), (0.0, 0.0, 0.0)
        ),  # no normal
    ]
    com = SimpleNamespace(GetFaces=lambda: tuple(faces))

    read = ws.read_body(_A(), "Rail[2]", com, tube.box(20, 20))

    assert read.state == "marked" and close(read.seam, Z)  # type: ignore[arg-type]
    assert read.centre_mm is not None and read.centre_mm[2] == pytest.approx(
        0.0, abs=1e-6
    )
    no_faces = ws.read_body(_A(), "Bare", SimpleNamespace(), (0, 0, 0, 1, 1, 1))
    assert no_faces.state == "not a tube"


class _Properties:
    """A custom property manager: names and values."""

    def __init__(self, values: dict[str, str] | None = None, keep: bool = True) -> None:
        self.values = dict(values or {})
        self.keep = keep

    def GetNames(self) -> tuple[str, ...]:
        return tuple(self.values)

    def Get(self, name: str) -> str:
        return self.values.get(name, "")

    def Add3(self, name: str, _kind: int, value: str, _how: int) -> int:
        if self.keep:
            self.values[name] = value
        return 0


def _model(manager: _Properties) -> Any:
    return SimpleNamespace(
        Extension=SimpleNamespace(CustomPropertyManager=lambda _c: manager)
    )


def test_the_way_asked_is_kept_on_the_part() -> None:
    manager = _Properties({"Material": "S235", "Seams: Old": "toward [0, 1, 0]"})
    target = ws.Target("toward_point", (500.0, 500.0, 0.0))

    assert ws.store_target(_A(), _model(manager), "Gate frame", target)
    assert ws.stored_targets(_A(), _model(manager)) == {
        "Old": "toward [0, 1, 0]",
        "Gate frame": "toward point [500, 500, 0]",
    }
    assert not ws.store_target(_A(), _model(_Properties(keep=False)), "Gate", target)


class _App:
    def __init__(self, documents: dict[str, Any], opens: Any = None) -> None:
        self.documents, self.opens = documents, opens
        self.visible = [True]
        self.opened: list[str] = []

    def GetOpenDocumentByName(self, path: str) -> Any:
        return self.documents.get(path)

    def GetDocumentVisible(self, _kind: int) -> bool:
        return self.visible[-1]

    def DocumentVisible(self, shown: bool, _kind: int) -> None:
        self.visible.append(shown)

    def OpenDoc6(self, path: str, *_args: Any) -> Any:
        self.opened.append(path)
        return self.opens


def test_a_profiles_seam_is_read_open_or_opened_unseen() -> None:
    welded = _model(
        _Properties({"Seam": "welded", "Seam angle": "90", "Seam turns": "90"})
    )
    shown = _App({"C:/lib/40x2.sldlfp": welded})
    assert ws.read_profile_seam(_A(shown), "C:/lib/40x2.sldlfp") == ws.ProfileSeam(
        "welded", 90.0, "90"
    )
    assert shown.opened == []

    closed = _App({}, opens=_model(_Properties({"Seam": "seamless"})))
    assert ws.read_profile_seam(_A(closed), "C:/lib/57x3.sldlfp") == ws.ProfileSeam(
        "seamless"
    )
    # opened while documents open unseen, and the setting put back
    assert closed.opened == ["C:/lib/57x3.sldlfp"] and closed.visible == [
        True,
        False,
        True,
    ]

    assert ws.read_profile_seam(_A(_App({})), "C:/missing.sldlfp") is None


# --- the check's findings ---


def _reading(
    name: str, seam: Any, centre: Any = (500.0, 0.0, 0.0), axis: Any = X
) -> ws.BodySeam:
    return ws.BodySeam(
        name, "marked", axis=axis, centre_mm=centre, shift_mm=ws.MARK_MM, seam=seam
    )


def test_findings_list_the_worst_first_and_count_every_kind() -> None:
    readings = [
        _reading("Frame[1]", Y),  # inside: hidden
        _reading("Frame[2]", (0.0, -1.0, 0.0)),  # outside: visible
        _reading("Frame[3]", Z),  # front: side
        _reading("Post[1]", X, centre=(0.0, 500.0, 0.0), axis=Y),  # no way kept
        ws.BodySeam("Old[1]", "plain", axis=X, centre_mm=(0.0, 0.0, 0.0), shift_mm=0.0),
        ws.BodySeam("Old[2]", "plain", axis=X, centre_mm=(0.0, 0.0, 0.0), shift_mm=0.0),
        ws.BodySeam(
            "Pipe[1]", "plain", axis=X, centre_mm=(0.0, 0.0, 0.0), shift_mm=0.0
        ),
        ws.BodySeam(
            "Odd[1]",
            "unclear",
            axis=X,
            centre_mm=(0.0, 0.0, 0.0),
            shift_mm=0.05,
            note="off",
        ),
        ws.BodySeam("Plate[1]", "not a tube"),
    ]
    inside = ws.Target("toward_point", (500.0, 500.0, 0.0))
    asks = {f"Frame[{k}]": ("Frame", inside) for k in (1, 2, 3)}
    kinds = {"Old[1]": "welded", "Old[2]": "seamless", "Frame[1]": "welded"}

    found = ws.findings({"max_listed": 3}, readings, kinds, asks, ["Gone"], 12, 0.123)

    assert [m["body"] for m in found["members"]] == ["Frame[2]", "Frame[3]", "Post[1]"]
    assert [m["verdict"] for m in found["members"]] == ["visible", "side", "no side"]
    assert found["members"][0]["asked"] == "kept on Frame"
    assert found["members"][2]["asked"] is None
    assert (found["hidden"], found["side"], found["visible"], found["no_side"]) == (
        1,
        1,
        1,
        1,
    )
    assert found["unmarked"] == {"count": 1, "bodies": ["Old[1]"]}
    assert (found["seamless"], found["plain"], found["welded"]) == (1, 1, 5)
    assert found["unclear"] == [{"body": "Odd[1]", "shift_mm": 0.05, "note": "off"}]
    assert (found["bodies"], found["checked_bodies"], found["tubes"]) == (12, 9, 8)
    assert found["asked"] == {"Frame": "toward point [500, 500, 0]"}
    assert found["stale"] == ["Gone"] and found["seconds"] == 0.12
    assert found["clean"] is False


def test_a_welded_body_that_is_no_straight_tube_is_unclear() -> None:
    """An arc member: its cut list says welded, its faces aren't a straight tube's."""
    readings = [
        _reading("Rail[1]", (0.0, -1.0, 0.0)),
        ws.BodySeam("Rail[2]", "not a tube"),
        ws.BodySeam("Bend[1]", "not a tube"),
        ws.BodySeam("Plate[1]", "not a tube"),
    ]
    kinds = {"Rail[1]": "welded", "Rail[2]": "welded", "Bend[1]": "seamless"}

    found = ws.findings({"seams": "down"}, readings, kinds, {}, [], 4, 0.0)

    assert found["hidden"] == 1 and found["welded"] == 2
    assert (found["tubes"], found["seamless"]) == (3, 1)
    assert found["unclear"] == [
        {"body": "Rail[2]", "shift_mm": None, "note": ws.UNREAD_NOTE}
    ]
    assert found["clean"] is False


def test_one_group_turned_by_the_shared_rule() -> None:
    """``turn_group``: a closed frame's chain, seams out of its plane, comes round inside."""
    corners = [
        (0.0, 0.0, 0.0),
        (1000.0, 0.0, 0.0),
        (1000.0, 1000.0, 0.0),
        (0.0, 1000.0, 0.0),
    ]
    ends = [(corners[k], corners[(k + 1) % 4]) for k in range(4)]
    axes = [o.direction(a, b) for a, b in ends]
    middles = [tuple((p + q) / 2.0 for p, q in zip(a, b, strict=True)) for a, b in ends]
    target = ws.target_of("inside", Y, middles)  # type: ignore[arg-type]
    turns = ws.ProfileSeam("welded", 0, "90").turns_rad()

    # Its profile's y faces inside as SolidWorks carries it round; its x a quarter off.
    ahead, members = ws.turn_group(axes, middles, 0.0, (0.0, 1.0), target, turns)  # type: ignore[arg-type]
    extra, turned = ws.turn_group(axes, middles, 0.0, (1.0, 0.0), target, turns)  # type: ignore[arg-type]
    _same, kept = ws.turn_group(axes, middles, 0.0, (0.0, 1.0), None, turns)  # type: ignore[arg-type]

    assert ahead == 0.0
    assert round(math.degrees(extra)) in (90, 270)
    for found in (members, turned):
        assert [round(m["off"], 6) for m in found] == [0.0] * 4
        assert all(m["alone"] == pytest.approx(0.0, abs=1e-6) for m in found)
    assert all(m["toward"] is None and m["off"] is None for m in kept)


def test_seams_given_to_the_check_win_and_a_hidden_frame_is_clean() -> None:
    readings = [
        _reading("F[1]", Y, centre=(500.0, 0.0, 0.0)),
        _reading("F[2]", (-1.0, 0.0, 0.0), centre=(1000.0, 500.0, 0.0), axis=Y),
        _reading("F[3]", (0.0, -1.0, 0.0), centre=(500.0, 1000.0, 0.0)),
        _reading("F[4]", X, centre=(0.0, 500.0, 0.0), axis=Y),
    ]
    kept = {"F[1]": ("F", ws.Target("toward", (0.0, -1.0, 0.0)))}

    found = ws.findings({"seams": "inside"}, readings, {}, kept, [], 4, 0.0)

    assert found["asked"] == {"seams": "toward point [500, 500, 0]"}
    assert found["hidden"] == 4 and found["clean"] is True
    assert all(m["asked"] == "seams" and m["off_deg"] == 0.0 for m in found["members"])
    assert "stale" not in found
