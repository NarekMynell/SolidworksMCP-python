"""Tests for the hole check: rays through each hole, on bodies of boxes (``ray_scene``).

The tie is Opus Test2's L50x50x5 (GOST 8509, root radius R 5.5), whose
drain holes, centred 12 mm from the heel and cut 5 mm deep, kept the root
radius's steel over a third of each hole.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import hole_check as hc

from .ray_scene import Body, M, Scene, angle_tie


def _drain(v: float = 16.0, x: float = 250.0, diameter: float = 10.0) -> hc.Hole:
    """A drain in the tie's horizontal leg, cut 5 mm deep across it; its own y is -z (mm)."""
    return hc.Hole(
        label=f"Tie drains: the Ø{diameter:g} hole at [{x:g}, {v:g}]",
        centre=(x * M, 282.5 * M, -v * M),
        axis=(0.0, 1.0, 0.0),
        u=(1.0, 0.0, 0.0),
        v=(0.0, 0.0, -1.0),
        radius=diameter / 2 * M,
        slab=(-2.5 * M, 2.5 * M),
        cuts=True,
        rim=True,
        at=(x, v),
    )


def _plate_hole(
    x: float, z: float, diameter: float, slab: tuple[float, float] = (0, 10)
) -> hc.Hole:
    """A hole of a level plate at y 0-10 (not made yet), its own x/y along x/z (mm)."""
    return hc.Hole(
        label=f"BP-1: the Ø{diameter:g} hole at [{x:g}, {z:g}]",
        centre=(x * M, 0.0, z * M),
        axis=(0.0, 1.0, 0.0),
        u=(1.0, 0.0, 0.0),
        v=(0.0, 0.0, 1.0),
        radius=diameter / 2 * M,
        slab=(slab[0] * M, slab[1] * M),
        at=(x, z),
    )


def _one(scene: Scene, hole: hc.Hole) -> hc.Verdict:
    (verdict,) = hc.check(scene, [hole], hc.steel_of(scene))
    return verdict


def test_test2_s_drain_on_the_root_radius_is_closed_and_says_where_to_go() -> None:
    scene = Scene([angle_tie()])

    verdict = _one(scene, _drain(16.0))

    assert verdict.state == "closed"
    assert verdict.by == ["Tie"]
    # Toward the vertical leg: its own -y (the tie's +z).
    assert verdict.side == pytest.approx((0.0, -1.0), abs=0.05)
    assert 0.1 < verdict.share < 0.45
    # The arc stands up to 1.4 mm past the cut inside this hole (at its edge).
    assert 0.5 * M < verdict.past < 1.5 * M
    assert verdict.edge is not None and 0.5 * M < verdict.edge < 2.5 * M
    text = hc.describe(verdict)
    assert "runs on" in text and "past the cut, on its -y side" in text
    shift = hc.shift_of(verdict)
    assert shift is not None and 4.5 * M <= shift <= 6.0 * M
    assert f"to [250, {16 + shift / M:g}]" in text
    # Where it says to go, the hole is clear: past the tangent, 1 mm to spare.
    moved = _one(scene, _drain(16.0 + shift / M))
    assert moved.state == "open"


def test_a_drain_on_the_gauge_line_is_open() -> None:
    assert _one(Scene([angle_tie()]), _drain(30.0)).state == "open"


def test_a_drain_at_the_toe_runs_off_the_steel() -> None:
    verdict = _one(Scene([angle_tie()]), _drain(50.0))

    assert verdict.state == "off"
    assert verdict.off_side == pytest.approx((0.0, 1.0), abs=0.05)
    assert "runs off the steel on its +y side" in hc.describe(verdict)


def test_a_hole_in_no_steel_says_the_cut_is_misplaced() -> None:
    verdict = _one(Scene([angle_tie()]), _drain(200.0))

    assert verdict.state == "nowhere"
    assert "meets no steel within the cut's depth" in hc.describe(verdict)


def test_a_cut_shorter_than_the_plate_is_not_through() -> None:
    plate = Body("PL20", [((0, 0, 0), (200, 20, 200))])
    hole = hc.Hole(
        label="PL20: the Ø14 hole at [100, 100]",
        centre=(0.1, 0.010, 0.1),
        axis=(0.0, 1.0, 0.0),
        u=(1.0, 0.0, 0.0),
        v=(0.0, 0.0, 1.0),
        radius=0.007,
        slab=(-0.0025, 0.0025),
        cuts=True,
        rim=True,
        at=(100.0, 100.0),
    )

    verdict = _one(Scene([plate]), hole)

    assert verdict.state == "closed" and verdict.side is None and verdict.shallow
    # As far as it looks: the reach past the cut (5 mm).
    assert verdict.past == pytest.approx(0.005)
    assert "is not cut through: the steel of PL20 goes on past the cut" in hc.describe(
        verdict
    )


def test_steel_running_on_past_the_reach_is_said_so() -> None:
    verdict = hc.Verdict(
        _drain(),
        state="closed",
        share=0.3,
        by=["Tie"],
        side=(0.0, -1.0),
        edge=0.0015,
        past=0.005,
    )

    assert "runs on more than 5 mm past the cut" in hc.describe(verdict)


def test_a_plate_hole_half_under_a_member_is_closed_and_moved_away() -> None:
    column = Body("Column", [((105, 10, 50), (200, 900, 150))])

    verdict = _one(Scene([column]), _plate_hole(100, 100, 22))

    assert verdict.state == "closed" and verdict.by == ["Column"]
    assert verdict.side == pytest.approx((1.0, 0.0), abs=0.05)
    assert verdict.past == 0.0
    text = hc.describe(verdict)
    assert "Column lies on it, on its +x side" in text
    shift = hc.shift_of(verdict)
    assert shift is not None
    assert f"to [{100 - shift / M:g}, 100]" in text
    assert _one(Scene([column]), _plate_hole(100 - shift / M, 100, 22)).state == "open"


def test_a_washer_with_a_smaller_hole_on_the_axis_only_narrows_it() -> None:
    washer = Body(
        "Washer",
        [((80, 10, 80), (120, 14, 120))],
        holes=[(1, (100.0, 100.0), 11.0, (10.0, 14.0))],
    )

    verdict = _one(Scene([washer]), _plate_hole(100, 100, 26))

    assert verdict.state == "narrowed"
    assert hc.problems([verdict]) == []


def test_a_body_over_the_whole_hole_covers_it() -> None:
    lid = Body("Lid", [((0, 10, 0), (200, 20, 200))])

    verdict = _one(Scene([lid]), _plate_hole(100, 100, 22))

    assert verdict.state == "closed" and verdict.side is None and not verdict.shallow
    assert verdict.share == pytest.approx(1.0)
    assert "is covered all over by Lid" in hc.describe(verdict)


def test_steel_beyond_the_reach_does_not_close_a_hole() -> None:
    # 5.5 mm above a Ø22 plate hole: its reach is 5 mm (its radius, at most 5).
    beam = Body("Beam", [((0, 15.5, 0), (200, 100, 200))])

    assert _one(Scene([beam]), _plate_hole(100, 100, 22)).state == "open"


def test_a_cylinder_whose_disk_is_its_own_steel_is_a_pin() -> None:
    rod = Body("Rod", [((90, 0, 90), (110, 50, 110))])
    face = hc.Hole(
        label="the Ø20 face of Rod",
        centre=(0.1, 0.025, 0.1),
        axis=(0.0, 1.0, 0.0),
        u=(1.0, 0.0, 0.0),
        v=(0.0, 0.0, 1.0),
        radius=0.01,
        slab=(-0.025, 0.025),
        body="Rod",
    )

    assert _one(Scene([rod]), face).state == "pin"


def test_closed_and_off_are_said_together() -> None:
    verdict = hc.Verdict(
        _drain(), state="closed", share=0.3, by=["Tie"], side=(0.0, -1.0), edge=0.0015
    )
    verdict.off, verdict.off_side = 0.25, (0.0, 1.0)

    text = hc.describe(verdict)

    assert "Tie lies on it, on its -y side from 1.5 mm off its centre" in text
    assert "; it also runs off the steel on its +y side (no steel round 25%" in text


def test_each_body_is_asked_only_of_the_rays_near_it() -> None:
    far = Body("Far", [((5000, 0, 0), (5100, 100, 100))])
    scene = Scene([angle_tie(), far])

    hc.check(scene, [_drain(30.0)], hc.steel_of(scene))

    assert [names for names, _ in scene.calls] == [["Tie"]]
    assert scene.calls[0][1] == len(hc.SAMPLES) + 12


def test_no_body_near_any_hole_asks_solidworks_nothing() -> None:
    holes = [_plate_hole(100, 100, 22)]

    verdicts = hc.check(SimpleNamespace(), holes, [])

    assert [v.state for v in verdicts] == ["open"]


def test_a_short_answer_from_solidworks_is_an_error() -> None:
    scene = Scene([angle_tie()])
    scene.short = True

    with pytest.raises(RuntimeError, match="numbers for"):
        hc.check(scene, [_drain(30.0)], hc.steel_of(scene))


def test_spans_read_off_the_hits() -> None:
    enter, leave, graze = 1 | 16, 1 | 32, 1 | 4

    assert hc.spans([(1.0, enter), (2.0, leave)]) == [(1.0, 2.0)]
    # Started inside the steel; an entry never left is a face grazed.
    assert hc.spans([(0.5, leave), (3.0, enter)]) == [(-math.inf, 0.5)]
    # A grazed edge is passed over; an entry while inside changes nothing.
    assert hc.spans([(1.0, enter), (1.5, enter), (1.7, graze), (2.0, leave)]) == [
        (1.0, 2.0)
    ]
    # A second exit after one is a fault of the answer, not steel from far away.
    assert hc.spans([(1.0, enter), (2.0, leave), (2.5, leave)]) == [(1.0, 2.0)]


def test_left_in_a_hole_after_a_cut() -> None:
    hole = _drain()
    # The leg alone: cut away entirely.
    assert hc.left_in(hole, (-2.5 * M, 2.5 * M)) == pytest.approx(0.0, abs=1e-12)
    # The leg and the root radius: 1 mm stays past the cut.
    assert hc.left_in(hole, (-2.5 * M, 3.5 * M)) == pytest.approx(1.0 * M)
    # For a hole that is open already, all of it inside the reach counts.
    open_hole = _plate_hole(0, 0, 10)
    assert hc.left_in(open_hole, (10 * M, 12 * M)) == pytest.approx(2.0 * M)


def test_refusal_lists_the_first_few_and_counts_the_rest() -> None:
    closed = [
        hc.Verdict(
            _drain(16.0, x=100.0 * k),
            state="closed",
            share=0.3,
            by=["Tie"],
            side=(0.0, -1.0),
            edge=0.0015,
        )
        for k in range(8)
    ]

    text = hc.refusal(closed + [hc.Verdict(_drain(30.0))], 9, "cut")

    assert text.startswith(
        "8 of the 9 hole(s) would not be clear, so nothing was cut. "
    )
    assert text.count("Tie drains: the Ø10 hole") == hc.LISTED
    assert "and 2 more hole(s) like these" in text
    assert "gauge line, clear of the root radius" in text


def test_shifts_and_sides_in_words() -> None:
    hole = _drain()
    assert hc.shift_of(hc.Verdict(hole, state="closed")) is None
    # Seen 1.5 mm off the centre, so it begins past 1.5 - 0.475: 5 - 1.025 + 1
    # = 4.975 mm, up to the next 0.5.
    assert hc.shift_of(
        hc.Verdict(hole, side=(0.0, -1.0), edge=0.0015)
    ) == pytest.approx(0.005)
    assert hc.shift_of(
        hc.Verdict(hole, side=(0.0, -1.0), edge=0.0012)
    ) == pytest.approx(0.0055)
    assert hc._toward((0.0, -1.0)) == "-y"
    assert hc._toward((1.0, 0.0)) == "+x"
    assert hc._toward((math.sqrt(0.5), -math.sqrt(0.5))) == "[0.71, -0.71]"
    assert hc._mean_side([]) is None
    assert hc._mean_side([(1.0, 0.0, 1.0), (-1.0, 0.0, 1.0)]) is None


def test_the_side_the_steel_is_on() -> None:
    points = [(x, y, 1.0) for x, y, _ in hc.SAMPLES]

    def split(d: tuple[float, float], at: float) -> tuple[list[Any], list[Any]]:
        steel = [p for p in points if p[0] * d[0] + p[1] * d[1] >= at]
        return steel, [p for p in points if p not in steel]

    # An edge square to one of the hole's own axes: that axis, exactly.
    assert hc.side_of(*split((0.0, -1.0), 0.46)) == (0.0, -1.0)
    assert hc.side_of(*split((1.0, 0.0), 0.2)) == (1.0, 0.0)
    # An edge 30° off them: the widest split tried, near its true direction.
    tilted = (math.cos(math.radians(-60.0)), math.sin(math.radians(-60.0)))
    side = hc.side_of(*split(tilted, 0.4))
    assert side is not None
    assert math.degrees(math.acos(side[0] * tilted[0] + side[1] * tilted[1])) < 20.0
    # A band of steel with clear on both sides (a tube's wall under a plate's
    # hole, its bore beyond): no straight edge splits them; the mean's way,
    # on the axis it lies within 3° of.
    band = [p for p in points if -0.45 <= p[0] <= 0.0]
    assert hc.side_of(band, [p for p in points if p not in band]) == (-1.0, 0.0)
    # Steel everywhere, or none; steel all round a clear middle: no side.
    assert hc.side_of(points, []) is None and hc.side_of([], points) is None
    ring = points[hc.RINGS[1][0] : hc.RINGS[1][1]]
    assert hc.side_of(ring[1:], [p for p in points if p not in ring[1:]]) is None


def test_square_to_is_orthonormal() -> None:
    for axis in [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.6, 0.8)]:
        u, v = hc.square_to(axis)
        for a, b in [(u, v), (u, axis), (v, axis)]:
            assert sum(p * q for p, q in zip(a, b, strict=True)) == pytest.approx(
                0.0, abs=1e-12
            )
        assert math.hypot(*u) == pytest.approx(1.0)
        assert math.hypot(*v) == pytest.approx(1.0)


def test_the_box_a_hole_sweeps() -> None:
    box = _drain().box()
    # Ø10 + 1 mm of rim each side; 2.5 + 5 mm reach each way along y.
    assert box == pytest.approx((0.244, 0.275, -0.022, 0.256, 0.290, -0.010))


def test_steel_of_reads_names_and_boxes() -> None:
    odd = SimpleNamespace(Name="Odd", GetBodyBox=lambda: (0.0, 0.0))
    part = SimpleNamespace(GetBodies2=lambda _k, _v: [angle_tie(), odd])

    steel = hc.steel_of(part)

    assert [body.name for body in steel] == ["Tie"]
    assert steel[0].placement is None


# --- a part's holes, read off its faces ---


class _Surface:
    def __init__(self, params: tuple[float, ...] | None) -> None:
        self.params = params

    def IsCylinder(self) -> bool:
        return self.params is not None

    @property
    def CylinderParams(self) -> tuple[float, ...]:
        assert self.params is not None
        return self.params


class _Face:
    """A face: its box (mm), and, when curved, its cylinder (mm) and angle."""

    def __init__(
        self,
        box: tuple[float, ...],
        cylinder: tuple[float, ...] | None = None,
        turn: float = 2 * math.pi,
        span: tuple[float, float] = (0.0, 5.0),
        asked: list[str] | None = None,
    ) -> None:
        self.box = tuple(c * M for c in box)
        self.cylinder = cylinder
        self.turn = turn
        self.span = span
        self.asked = asked if asked is not None else []

    def GetSurface(self) -> Any:
        self.asked.append("surface")
        if self.cylinder is None:
            return _Surface(None)
        origin, axis, radius = self.cylinder[:3], self.cylinder[3:6], self.cylinder[6]
        return _Surface((*(c * M for c in origin), *axis, radius * M))

    def GetUVBounds(self) -> tuple[float, ...]:
        return (0.0, self.turn, self.span[0] * M, self.span[1] * M)

    def GetBox(self) -> tuple[float, ...]:
        return self.box

    @property
    def Normal(self) -> tuple[float, ...]:
        # A curved face's normal is a zero vector; a flat one's, its own.
        return (0.0, 0.0, 0.0) if self.cylinder is not None else (0.0, 1.0, 0.0)


def _tie_with_drain() -> Body:
    tie = angle_tie()
    tie.holes = [(1, (0.25, -0.016), 0.005, (0.28, 0.285))]
    return tie


def _tie_faces(asked: list[str]) -> list[tuple[Any, tuple[float, ...], bool]]:
    hole = _Face(
        (245, 280, -21, 255, 285, -11), (250, 280, -16, 0, 1, 0, 5), asked=asked
    )
    root = _Face(
        (0, 285, -14.5, 800, 290.5, -9),
        (800, 290.5, -14.5, -1, 0, 0, 5.5),
        turn=math.pi / 2,
    )
    top = _Face((0, 285, -54, 800, 285, -14.5))
    lonely = _Face(
        (600, 280, -40, 610, 285, -30), (605, 280, -35, 0, 1, 0, 5), asked=asked
    )
    return [
        (hole, hole.box, False),
        (root, root.box, False),
        (top, top.box, True),
        (lonely, lonely.box, False),
    ]


def test_a_part_s_hole_on_the_root_radius_is_found_closed() -> None:
    tie = _tie_with_drain()
    scene = Scene([tie])
    asked: list[str] = []
    faces = _tie_faces(asked)

    found = hc.part_holes(scene, [("Tie", tie, tie.GetBodyBox(), faces)], None, 25)

    assert found["near_steel"] == 1 and found["closed_count"] == 1
    (entry,) = found["closed"]
    assert entry["body"] == "Tie" and entry["by"] == ["Tie"]
    assert entry["at_mm"] == [250.0, 282.5, -16.0]
    assert entry["diameter_mm"] == 10.0
    assert 15 <= entry["closed_percent"] <= 45
    # The steel is toward the vertical leg (+z): move it away, toward -z.
    assert entry["toward"] == pytest.approx([0.0, 0.0, -1.0], abs=0.05)
    assert 4.5 <= entry["shift_mm"] <= 6.0
    # The hole away from other steel was never asked about its surface.
    assert asked == ["surface"]


def test_only_the_bodies_asked_for_have_their_holes_checked() -> None:
    tie = _tie_with_drain()
    found = hc.part_holes(
        Scene([tie]), [("Tie", tie, tie.GetBodyBox(), _tie_faces([]))], {"Other"}, 25
    )

    assert found == {"near_steel": 0, "closed_count": 0, "closed": []}


def test_holes_from_cylinder_faces() -> None:
    box = (0.0, 0.0, 0.0, 0.2, 0.01, 0.2)
    found = (((0.1, 0.0, 0.1)), (0.0, 1.0, 0.0), 0.011, 0.0, 0.01)

    hole = hc.hole_of("BP-1", box, found)  # type: ignore[arg-type]

    assert hole is not None and hole.body == "BP-1"
    assert hole.centre == pytest.approx((0.1, 0.005, 0.1))
    assert hole.slab == pytest.approx((-0.005, 0.005))
    assert hole.label == "the Ø22 hole of BP-1 at [100.0, 5.0, 100.0]"
    # A tube's bore: longer than two diameters, or most of the body's width.
    assert (
        hc.hole_of("Tube", box, ((0.1, 0.0, 0.1), (0.0, 1.0, 0.0), 0.011, 0.0, 0.05))
        is None
    )  # type: ignore[arg-type]
    tube = (0.0, 0.0, 0.0, 0.114, 0.03, 0.114)
    assert (
        hc.hole_of(
            "Stub", tube, ((0.057, 0.0, 0.057), (0.0, 1.0, 0.0), 0.053, 0.0, 0.03)
        )
        is None
    )  # type: ignore[arg-type]
    assert hc.half_width(box, (0.0, 1.0, 0.0)) == pytest.approx(0.1)
    assert hc.half_width(box, (math.sqrt(1 / 3),) * 3) is None


def test_cylinder_reads_a_whole_turn_only() -> None:
    whole = _Face((0, 0, 0, 10, 5, 10), (5, 0, 5, 0, 2, 0, 5))
    quarter = _Face((0, 0, 0, 10, 5, 10), (5, 0, 5, 0, 1, 0, 5), turn=math.pi / 2)
    flat = _Face((0, 0, 0, 10, 0, 10))
    none = SimpleNamespace(GetSurface=lambda: None)

    origin, axis, radius, v0, v1 = hc.cylinder(whole)  # type: ignore[misc]

    assert origin == pytest.approx((0.005, 0.0, 0.005)) and axis == (0.0, 1.0, 0.0)
    assert radius == pytest.approx(0.005) and (v0, v1) == pytest.approx((0.0, 0.005))
    assert hc.cylinder(quarter) is None
    assert hc.cylinder(flat) is None
    assert hc.cylinder(none) is None


def test_near_steel_counts_what_lies_beside_or_on_a_face() -> None:
    hole_box = (0.245, 0.280, -0.021, 0.255, 0.285, -0.011)
    face = object()
    plate_top = (0.0, 0.285, -0.054, 0.8, 0.285, 0.0)  # holds it in x and z
    root = (0.0, 0.285, -0.0145, 0.8, 0.2905, -0.009)  # beside it: x only

    assert not hc.near_steel(hole_box, [(face, hole_box), ("top", plate_top)], face, [])
    assert hc.near_steel(hole_box, [("root", root)], face, [])
    assert hc.near_steel(hole_box, [], face, [(0.25, 0.287, -0.02, 0.3, 0.3, 0.0)])
    assert not hc.near_steel(hole_box, [], face, [(1.0, 1.0, 1.0, 2.0, 2.0, 2.0)])


# --- an assembly's holes ---


class _Transform:
    """A component's place: its axes in the assembly (columns) and its shift (mm)."""

    def __init__(
        self, axes: tuple[tuple[float, ...], ...], shift_mm: tuple[float, ...]
    ) -> None:
        self.axes = axes
        self.shift = tuple(c * M for c in shift_mm)


class _MathPoint:
    def __init__(self, xyz: tuple[float, ...]) -> None:
        self.xyz = xyz

    def MultiplyTransform(self, transform: _Transform) -> _MathPoint:
        a, b, c = transform.axes
        return _MathPoint(
            tuple(
                transform.shift[k]
                + self.xyz[0] * a[k]
                + self.xyz[1] * b[k]
                + self.xyz[2] * c[k]
                for k in range(3)
            )
        )

    @property
    def ArrayData(self) -> tuple[float, ...]:
        return self.xyz


class _Math:
    def CreatePoint(self, data: Any) -> _MathPoint:
        return _MathPoint(tuple(float(v) for v in getattr(data, "value", data)))


class _Plate(Body):
    """A 100 x 100 x 10 plate in its own axes (y 0-10), a Ø14 hole through it at its middle, and its faces."""

    def __init__(self) -> None:
        super().__init__(
            "Plate",
            [((-50, 0, -50), (50, 10, 50))],
            holes=[(1, (0.0, 0.0), 7.0, (0.0, 10.0))],
        )
        hole = _Face((-7, 0, -7, 7, 10, 7), (0, 0, 0, 0, 1, 0, 7), span=(0.0, 10.0))
        top = _Face((-50, 10, -50, 50, 10, 50))
        self.faces = [hole, top]

    def GetFaces(self) -> list[Any]:
        return list(self.faces)


class _Component:
    def __init__(
        self,
        name: str,
        bodies: list[Any],
        transform: _Transform | None = None,
        suppressed: bool = False,
        visible: int = 1,
    ) -> None:
        self.Name2 = name
        self.bodies = bodies
        self.Transform2 = transform
        self.suppressed = suppressed
        self.Visible = visible

    def IsSuppressed(self) -> bool:
        return self.suppressed

    def GetBodies2(self, _kind: int) -> list[Any]:
        return list(self.bodies)


_SAME = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def _lapped(shift_x: float) -> tuple[Scene, list[hc.Piece]]:
    """Plate A, and plate B laid on its top face, B's hole ``shift_x`` mm off A's."""
    a, b = _Plate(), _Plate()
    components = [
        _Component("A-1", [a]),
        _Component("B-1", [b], _Transform(_SAME, (shift_x, 10.0, 0.0))),
        _Component("Off-1", [_Plate()], suppressed=True),
        _Component(
            "Hidden-1", [_Plate()], _Transform(_SAME, (0.0, -10.0, 0.0)), visible=0
        ),
        _Component("Empty-1", []),
    ]
    assembly = SimpleNamespace(GetComponents=lambda _top: components)
    app = SimpleNamespace(GetMathUtility=_Math)
    return Scene([a, b]), hc.pieces_of(app, assembly, hidden=False)


def test_a_placement_moves_points_and_back() -> None:
    # Turned 90° about y, then moved: its x runs along the assembly's -z.
    place = hc.Placement(
        ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)), (0.1, 0.2, 0.3)
    )
    point = (0.01, 0.02, 0.03)

    moved = place.to_model(point)

    assert moved == pytest.approx((0.13, 0.22, 0.29))
    assert place.to_local(moved) == pytest.approx(point)
    assert place.vector_to_local(
        place.vector_to_model((1.0, 0.0, 0.0))
    ) == pytest.approx((1.0, 0.0, 0.0))
    assert place.box_to_model((0.0, 0.0, 0.0, 0.01, 0.02, 0.03)) == pytest.approx(
        (0.1, 0.2, 0.29, 0.13, 0.22, 0.3)
    )
    found = hc.placement_of(_Math(), _Transform(place.axes, (100.0, 200.0, 300.0)))
    for got, want in zip(found.axes, place.axes, strict=True):
        assert got == pytest.approx(want)
    assert found.shift == pytest.approx((0.1, 0.2, 0.3))
    assert hc.placement_of(_Math(), None).shift == (0.0, 0.0, 0.0)


def test_the_pieces_of_an_assembly() -> None:
    _, pieces = _lapped(5.0)

    assert [p.name for p in pieces] == ["A-1", "B-1"]
    # B's box, in the assembly: lifted onto A, moved 5 mm along x.
    assert pieces[1].bodies[0][3] == pytest.approx(
        (-0.045, 0.01, -0.05, 0.055, 0.02, 0.05)
    )
    assert [
        p.name
        for p in hc.pieces_of(
            SimpleNamespace(GetMathUtility=_Math),
            SimpleNamespace(
                GetComponents=lambda _top: [
                    _Component("Hidden-1", [_Plate()], visible=0)
                ]
            ),
            hidden=True,
        )
    ] == ["Hidden-1"]


def test_bolt_holes_of_two_pieces_that_dont_line_up_are_closed_by_each_other() -> None:
    scene, pieces = _lapped(5.0)

    found = hc.assembly_holes(pieces, scene, None, 25)

    assert found["near_steel"] == 2 and found["closed_count"] == 2
    by_body = {entry["body"]: entry for entry in found["closed"]}
    assert by_body["A-1/Plate"]["by"] == ["B-1/Plate"]
    assert by_body["B-1/Plate"]["by"] == ["A-1/Plate"]
    # They don't line up: each names the other's hole, 5 mm off along x.
    assert by_body["A-1/Plate"]["at_mm"] == [0.0, 5.0, 0.0]
    assert by_body["B-1/Plate"]["at_mm"] == [5.0, 15.0, 0.0]
    assert (
        by_body["A-1/Plate"]["lines_up_with"]
        == "the Ø14 hole of B-1/Plate at [5.0, 15.0, 0.0]"
    )
    assert by_body["A-1/Plate"]["toward"] == pytest.approx([1.0, 0.0, 0.0], abs=1e-9)
    assert by_body["B-1/Plate"]["toward"] == pytest.approx([-1.0, 0.0, 0.0], abs=1e-9)
    assert by_body["A-1/Plate"]["shift_mm"] == by_body["B-1/Plate"]["shift_mm"] == 5.0
    # Only the pieces asked for have their holes checked.
    assert hc.assembly_holes(pieces, scene, {"B-1"}, 25)["closed_count"] == 1


def test_bolt_holes_that_line_up_are_clear() -> None:
    scene, pieces = _lapped(0.0)

    assert hc.assembly_holes(pieces, scene, None, 25) == {
        "near_steel": 2,
        "closed_count": 0,
        "closed": [],
    }


def test_the_interference_check_s_holes_say_when_they_could_not_be_read() -> None:
    from solidworks_mcp.adapters.solidworks import io

    scene, _ = _lapped(5.0)
    assembly = SimpleNamespace(
        GetComponents=lambda _top: [
            _Component("A-1", [_Plate()]),
            _Component("B-1", [_Plate()], _Transform(_SAME, (5.0, 10.0, 0.0))),
        ],
        Extension=scene.Extension,
        GetRayIntersectionsPoints=scene.GetRayIntersectionsPoints,
    )
    good = SimpleNamespace(
        swApp=SimpleNamespace(GetMathUtility=_Math), currentModel=assembly
    )
    broken = SimpleNamespace(swApp=SimpleNamespace(), currentModel=assembly)

    checked = io._assembly_holes(good, None, False)
    failed = io._assembly_holes(broken, None, False)

    assert checked["checked"] is True and checked["near_steel"] == 2
    assert failed["checked"] is False and failed["reason"].startswith("AttributeError")


def test_a_plate_hole_that_doesnt_line_up_with_the_ply_under_it_says_where_to_line_it_up() -> (
    None
):
    # A plate already there (y -10..0) with a Ø22 hole at x 105, z 100; the
    # new plate's hole above it at x 100: 5 mm off.
    under = Body(
        "PL-under",
        [((0, -10, 0), (200, 0, 200))],
        holes=[(1, (105.0, 100.0), 11.0, (-10.0, 0.0))],
    )
    under.faces = [  # type: ignore[attr-defined]
        _Face(
            (94, -10, 89, 116, 0, 111), (105, -10, 100, 0, 1, 0, 11), span=(0.0, 10.0)
        ),
        _Face((0, 0, 0, 200, 0, 200)),
    ]
    scene = Scene([under])

    verdict = _one(scene, _plate_hole(100, 100, 22))

    assert verdict.state == "closed" and verdict.by == ["PL-under"]
    assert verdict.ply is not None
    label, du, dv = verdict.ply
    assert label == "the Ø22 hole of PL-under at [105.0, -5.0, 100.0]"
    assert (du, dv) == pytest.approx((0.005, 0.0))
    text = hc.describe(verdict)
    assert "doesn't line up with the Ø22 hole of PL-under" in text
    assert "whose axis is 5 mm off, toward +x" in text
    assert "line them up: this one to [105, 100], or that one onto it" in text
    entry = hc.entry(verdict)
    assert entry["lines_up_with"] == label and entry["shift_mm"] == 5.0
    assert entry["toward"] == pytest.approx([1.0, 0.0, 0.0])


def test_a_shutting_body_whose_faces_cant_be_read_only_says_less() -> None:
    class Unread(Body):
        def GetFaces(self) -> list[Any]:
            raise RuntimeError("no faces")

    lid = Unread("Lid", [((105, 10, 0), (200, 20, 200))])

    verdict = _one(Scene([lid]), _plate_hole(100, 100, 22))

    assert verdict.state == "closed" and verdict.ply is None
    assert "Lid lies on it, on its +x side" in hc.describe(verdict)


def test_a_pin_through_a_hole_fills_it_and_a_lid_on_it_still_closes_it() -> None:
    # A 15 mm square pin (the scene draws no round one) through a Ø22 hole of
    # a 10 mm plate (y 0-10), standing out both sides: steel on the axis out
    # to the ring at half the radius. A lid on the plate over the next hole.
    pin = Body("Pin", [((92.5, -20, 92.5), (107.5, 30, 107.5))])
    lid = Body("Lid", [((180, 10, 80), (220, 20, 120))])
    scene = Scene([pin, lid])

    pinned = _one(scene, _plate_hole(100, 100, 22))
    covered = _one(scene, _plate_hole(200, 100, 22))

    assert pinned.state == "filled"
    assert hc.problems([pinned]) == []
    assert covered.state == "closed" and covered.by == ["Lid"]
