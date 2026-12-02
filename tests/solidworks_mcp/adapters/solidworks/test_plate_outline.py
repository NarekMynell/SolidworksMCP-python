"""plate_outline: exact loops of lines and arcs, and the canonical form that names a plate."""

from __future__ import annotations

import math
import random

import pytest

from solidworks_mcp.adapters.solidworks import plate_outline as po

QUARTER = math.tan(math.pi / 8.0)  # the bulge of a 90 degree arc


def _square(size: float = 10.0) -> po.Loop:
    return [(0.0, 0.0, 0.0), (size, 0.0, 0.0), (size, size, 0.0), (0.0, size, 0.0)]


def _circle(cx: float, cy: float, r: float, ccw: bool = True) -> po.Loop:
    bulge = 1.0 if ccw else -1.0
    return [(cx + r, cy, bulge), (cx - r, cy, bulge)]


def _gusset() -> tuple[po.Loop, list[po.Loop]]:
    """An L-shaped plate with a rounded inner corner (a true arc) and two holes."""
    outer = [
        (0.0, 0.0, 0.0),
        (200.0, 0.0, 0.0),
        (200.0, 40.0, 0.0),
        (60.0, 40.0, -QUARTER),  # the inner corner, concave: clockwise
        (40.0, 60.0, 0.0),
        (40.0, 150.0, 0.0),
        (0.0, 150.0, 0.0),
    ]
    holes = [_circle(20.0, 20.0, 6.5, ccw=False), _circle(170.0, 20.0, 9.0, ccw=False)]
    return outer, holes


def _place(
    loop: po.Loop, degrees: float, dx: float, dy: float, mirror: bool
) -> po.Loop:
    angle = math.radians(degrees)
    return po.moved(loop, math.cos(angle), math.sin(angle), mirror, dx, dy)


def test_areas_are_exact_for_lines_and_arcs() -> None:
    assert po.loop_area(_square()) == pytest.approx(100.0)
    assert po.loop_area(po.reversed_loop(_square())) == pytest.approx(-100.0)
    assert po.loop_area(_circle(3.0, 4.0, 5.0)) == pytest.approx(
        math.pi * 25.0, rel=1e-12
    )
    assert po.loop_area(_circle(3.0, 4.0, 5.0, ccw=False)) == pytest.approx(
        -math.pi * 25.0, rel=1e-12
    )
    outer, holes = _gusset()
    corner = 20.0 * 20.0 - math.pi * 20.0 * 20.0 / 4.0  # the fillet takes this much
    assert po.loop_area(outer) == pytest.approx(200 * 40 + 40 * 110 + corner, rel=1e-12)


def test_lengths_follow_the_arcs() -> None:
    assert po.loop_length(_square()) == pytest.approx(40.0)
    assert po.loop_length(_circle(0.0, 0.0, 2.0)) == pytest.approx(4.0 * math.pi)


def test_an_arc_has_its_centre_radius_and_sweep() -> None:
    cx, cy, r, start, sweep = po.arc_of((1.0, 0.0), (-1.0, 0.0), 1.0)
    assert (cx, cy, r) == pytest.approx((0.0, 0.0, 1.0))
    assert start == pytest.approx(0.0)
    assert sweep == pytest.approx(math.pi)
    *_, sweep = po.arc_of((1.0, 0.0), (0.0, 1.0), -QUARTER)
    assert sweep == pytest.approx(-math.pi / 2.0)


def test_the_box_reaches_an_arc_s_extremes() -> None:
    assert po.loop_box(_circle(3.0, 4.0, 5.0)) == pytest.approx((-2.0, -1.0, 8.0, 9.0))
    # A quarter of the circle of radius 10 about the origin, from (10, 0) to (0, 10):
    # it passes (7.07, 7.07), inside the square its ends span.
    loop = [(0.0, 0.0, 0.0), (10.0, 0.0, QUARTER), (0.0, 10.0, 0.0)]
    assert po.loop_box(loop) == pytest.approx((0.0, 0.0, 10.0, 10.0))


def test_orientation_puts_the_outline_counter_clockwise_and_holes_clockwise() -> None:
    outer, holes = _gusset()
    turned_outer, turned_holes = po.oriented(
        po.reversed_loop(outer), [po.reversed_loop(h) for h in holes]
    )
    assert po.loop_area(turned_outer) > 0.0
    assert all(po.loop_area(hole) < 0.0 for hole in turned_holes)
    twice = po.reversed_loop(po.reversed_loop(outer))
    assert [v for vertex in twice for v in vertex] == pytest.approx(
        [v for vertex in outer for v in vertex]
    )


@pytest.mark.parametrize("seed", range(8))
def test_congruent_plates_share_a_key_however_they_lie(seed: int) -> None:
    outer, holes = _gusset()
    base = po.canonical(outer, holes, mirror_ok=False)
    pick = random.Random(seed)
    degrees, dx, dy = (
        pick.uniform(0, 360),
        pick.uniform(-500, 500),
        pick.uniform(-500, 500),
    )
    moved = po.canonical(
        _place(outer, degrees, dx, dy, False),
        [_place(h, degrees, dx, dy, False) for h in holes],
        mirror_ok=False,
    )
    assert moved.text == base.text
    assert po.plate_key(moved, 8.0, "S235") == po.plate_key(base, 8.0, "S235")
    assert base.width >= base.height
    x0, y0, _, _ = po.loop_box(base.outer)
    assert (x0, y0) == pytest.approx((0.0, 0.0), abs=1e-9)


def test_a_mirror_image_is_the_same_plate_only_when_it_may_be_turned_over() -> None:
    outer, holes = _gusset()
    mirrored_outer = _place(outer, 30.0, 5.0, 5.0, True)
    mirrored_holes = [_place(h, 30.0, 5.0, 5.0, True) for h in holes]
    assert (
        po.canonical(mirrored_outer, mirrored_holes, mirror_ok=True).text
        == po.canonical(outer, holes, mirror_ok=True).text
    )
    assert (
        po.canonical(mirrored_outer, mirrored_holes, mirror_ok=False).text
        != po.canonical(outer, holes, mirror_ok=False).text
    )


def test_a_mirrored_straight_edge_is_no_different_from_a_plain_one() -> None:
    """Test2's fins F-1: mirroring turned each bulge 0.0 into -0.0, and the key with it."""
    fin = [
        (0.0, 0.0, 0.0),
        (75.0, 0.0, 0.0),
        (90.0, 15.0, 0.0),
        (90.0, 55.0, 0.0),
        (75.0, 70.0, 0.0),
        (0.0, 70.0, 0.0),
    ]
    holes = [_circle(30.0, 35.0, 6.5, ccw=False), _circle(70.0, 35.0, 6.5, ccw=False)]
    left = po.canonical(fin, holes, mirror_ok=True)
    right = po.canonical(
        _place(fin, 0.0, 0.0, 0.0, True),
        [_place(h, 0.0, 0.0, 0.0, True) for h in holes],
        True,
    )
    assert left.text == right.text
    assert all(math.copysign(1.0, v[2]) > 0 for v in po.rounded(right.outer))


def test_the_pose_is_the_smallest_box_whatever_edge_sorts_first() -> None:
    """Test2's roof sheets: a 45 degree corner cut made their pose a 1690 mm square box."""
    sheet = [
        (0.0, 0.0, 0.0),
        (1800.0, 0.0, 0.0),
        (1800.0, 540.0, 0.0),
        (1750.0, 590.0, 0.0),
        (0.0, 590.0, 0.0),
    ]
    holes = [_circle(100.0 + 200.0 * i, 295.0, 6.5, ccw=False) for i in range(8)]
    for degrees in (0.0, 17.0, 45.0, 200.0):
        form = po.canonical(
            _place(sheet, degrees, 3.0, 4.0, False),
            [_place(h, degrees, 3.0, 4.0, False) for h in holes],
            True,
        )
        assert (form.width, form.height) == pytest.approx((1800.0, 590.0))


def test_a_disc_with_an_off_centre_hole_finds_its_pose_from_the_hole() -> None:
    disc = _circle(0.0, 0.0, 50.0)
    hole = _circle(20.0, 0.0, 5.0, ccw=False)
    base = po.canonical(disc, [hole], mirror_ok=True)
    turned = po.canonical(
        _place(disc, 73.0, 9.0, -4.0, False),
        [_place(hole, 73.0, 9.0, -4.0, False)],
        True,
    )
    assert turned.text == base.text
    assert (base.width, base.height) == pytest.approx((100.0, 100.0))


def test_noise_far_below_the_grid_keeps_the_key() -> None:
    outer, holes = _gusset()
    noisy = [(x + 3e-7, y - 2e-7, b) for x, y, b in outer]
    assert (
        po.canonical(noisy, holes, False).text == po.canonical(outer, holes, False).text
    )


def test_the_key_tells_thickness_and_material_apart() -> None:
    form = po.canonical(_square(), [], True)
    keys = {
        po.plate_key(form, 5.0, "S235"),
        po.plate_key(form, 6.0, "S235"),
        po.plate_key(form, 5.0, "AISI 304"),
    }
    assert len(keys) == 3
    assert po.plate_key(form, 5.0, " s235 ") == po.plate_key(form, 5.0, "S235")
    assert all(key.startswith("p:") and len(key) == 18 for key in keys)
