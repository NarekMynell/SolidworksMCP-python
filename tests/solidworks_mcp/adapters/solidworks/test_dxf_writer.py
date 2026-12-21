"""dxf_writer: a blank's DXF, read back by ezdxf exactly as it was written."""

from __future__ import annotations

import io
import math
from typing import Any

import ezdxf
import pytest

from solidworks_mcp.adapters.solidworks import dxf_writer as dw
from solidworks_mcp.adapters.solidworks import plate_outline as po

#: A 100 x 60 plate whose top right corner is a R10 arc, clockwise as given.
OUTER = [
    (0.0, 0.0, 0.0),
    (0.0, 60.0, 0.0),
    (90.0, 60.0, -math.tan(math.pi / 8.0)),
    (100.0, 50.0, 0.0),
    (100.0, 0.0, 0.0),
]
#: A Ø10 hole (two half arcs) and a 30 x 10 slot with round ends.
CIRCLE = [(25.0, 30.0, 1.0), (15.0, 30.0, 1.0)]
SLOT = [(50.0, 25.0, 0.0), (70.0, 25.0, 1.0), (70.0, 35.0, 0.0), (50.0, 35.0, 1.0)]
UP = po.BendLine((0.0, 45.0), (100.0, 45.0), True, 90.0, 2.0)
DOWN = po.BendLine((80.0, 0.0), (80.0, 40.0), False, 119.99999999999999, 1.5)


def _read(data: bytes) -> Any:
    """The file as ezdxf reads it from disk: text, its CR LF lines read as lines."""
    return ezdxf.read(io.StringIO(data.decode("ascii"), newline=None))


def _polyline(entity: Any) -> list[tuple[float, float, float]]:
    return [(v.dxf.location.x, v.dxf.location.y, v.dxf.bulge) for v in entity.vertices]


def test_a_blank_reads_back_exactly_on_the_cut_layer() -> None:
    data = dw.blank_dxf(OUTER, [CIRCLE, SLOT])
    doc = _read(data)
    auditor = doc.audit()
    entities = list(doc.modelspace())

    assert doc.dxfversion == "AC1009"
    assert (len(auditor.errors), len(auditor.fixes)) == (0, 0)
    assert [e.dxftype() for e in entities] == ["CIRCLE", "POLYLINE", "POLYLINE"]
    assert {e.dxf.layer for e in entities} == {"0"}
    circle, slot, outline = entities
    assert (tuple(circle.dxf.center)[:2], circle.dxf.radius) == ((20.0, 30.0), 5.0)
    # Holes before the outline, every contour closed, the bulges exact.
    assert slot.is_closed and outline.is_closed
    assert po.loop_area(_polyline(slot)) < 0.0 < po.loop_area(_polyline(outline))
    # Written to ten decimals (1e-10 mm; a bulge to 1e-10 of its value).
    for got, wanted in zip(
        sorted(_polyline(outline)), sorted(po.reversed_loop(OUTER)), strict=True
    ):
        assert got == pytest.approx(wanted, abs=1e-10)
    assert po.loop_length(_polyline(outline)) == pytest.approx(
        po.loop_length(OUTER), abs=1e-9
    )
    assert po.loop_length(_polyline(slot)) == pytest.approx(
        40.0 + 10.0 * math.pi, abs=1e-9
    )
    box = (doc.header["$EXTMIN"], doc.header["$EXTMAX"])
    assert [tuple(p)[:2] for p in box] == [(0.0, 0.0), (100.0, 60.0)]


def test_a_laser_s_file_holds_nothing_but_layer_0() -> None:
    doc = _read(dw.blank_dxf(OUTER, [CIRCLE]))

    assert [
        layer.dxf.name for layer in doc.layers if layer.dxf.name != "Defpoints"
    ] == ["0"]
    assert not doc.appids.has_entry(dw.APP)
    assert all(e.dxf.layer == "0" for e in doc.modelspace())


def test_bend_lines_go_on_their_own_layers_with_their_data_and_notes() -> None:
    doc = _read(dw.blank_dxf(OUTER, [CIRCLE], [UP, DOWN]))
    auditor = doc.audit()
    by_layer: dict[str, list[Any]] = {}
    for entity in doc.modelspace():
        by_layer.setdefault(entity.dxf.layer, []).append(entity)

    assert (len(auditor.errors), len(auditor.fixes)) == (0, 0)
    assert sorted(by_layer) == ["0", "BEND_DOWN", "BEND_NOTES", "BEND_UP"]
    assert [e.dxftype() for e in by_layer["0"]] == ["CIRCLE", "POLYLINE"]
    (up,), (down,) = by_layer["BEND_UP"], by_layer["BEND_DOWN"]
    assert (tuple(up.dxf.start)[:2], tuple(up.dxf.end)[:2]) == (
        (0.0, 45.0),
        (100.0, 45.0),
    )
    assert [(t.code, t.value) for t in up.get_xdata(dw.APP)] == [
        (1000, "UP"),
        (1040, 90.0),
        (1040, 2.0),
    ]
    assert [(t.code, t.value) for t in down.get_xdata(dw.APP)] == [
        (1000, "DOWN"),
        (1040, 120.0),
        (1040, 1.5),
    ]
    notes = by_layer["BEND_NOTES"]
    assert [n.plain_text() for n in notes] == ["UP 90° R2", "DOWN 120° R1.5"]
    # Upright, centred just over each line's middle.
    assert [n.dxf.rotation for n in notes] == [0.0, 90.0]
    assert tuple(notes[0].dxf.align_point)[:2] == (50.0, 46.0)
    assert tuple(notes[1].dxf.align_point)[:2] == (79.0, 20.0)
    layers = {layer.dxf.name: layer for layer in doc.layers}
    assert (layers["BEND_UP"].dxf.linetype, layers["BEND_DOWN"].dxf.linetype) == (
        "DASHED",
        "DASHDOT",
    )
    assert doc.linetypes.get("DASHED").pattern_tags.tags  # its dashes are defined


@pytest.mark.parametrize(
    ("start", "end", "rotation"),
    [
        ((0.0, 0.0), (-10.0, 0.0), 0.0),
        ((0.0, 0.0), (0.0, -10.0), 90.0),
        ((0.0, 0.0), (-10.0, 10.0), -45.0),
        ((0.0, 0.0), (10.0, 10.0), 45.0),
    ],
)
def test_a_note_reads_upright_whichever_way_its_line_was_drawn(
    start: po.Point, end: po.Point, rotation: float
) -> None:
    line = po.BendLine(start, end, True, 90.0, 2.0)
    (note,) = [
        e
        for e in _read(dw.blank_dxf(OUTER, [], [line])).modelspace()
        if e.dxftype() == "TEXT"
    ]
    assert note.dxf.rotation == pytest.approx(rotation)


def test_the_same_blank_gives_the_same_bytes() -> None:
    first = dw.blank_dxf(OUTER, [CIRCLE, SLOT], [UP])
    assert dw.blank_dxf(OUTER, [CIRCLE, SLOT], [UP]) == first
    assert first.count(b"\r\n") == first.count(b"\n")  # CR LF throughout


@pytest.mark.parametrize(
    ("value", "text"),
    [(0.0, "0"), (-0.0, "0"), (-1e-12, "0"), (100.0, "100"), (-0.5, "-0.5"),
     (78.71240000001, "78.7124"), (12000.123456789, "12000.123456789")],
)  # fmt: skip
def test_numbers_are_written_in_fixed_point(value: float, text: str) -> None:
    assert dw._number(value) == text


def test_a_circle_is_two_half_arcs_turning_one_way() -> None:
    assert dw.is_circle(CIRCLE) and dw.is_circle(po.reversed_loop(CIRCLE))
    assert not dw.is_circle([(25.0, 30.0, 1.0), (15.0, 30.0, -1.0)])
    assert not dw.is_circle([(0.0, 0.0, 0.5), (1.0, 0.0, 0.5)])
    assert not dw.is_circle(SLOT)


def test_a_file_uses_the_layers_its_bends_need() -> None:
    assert dw.layers_of([]) == ["0"]
    assert dw.layers_of([DOWN]) == ["0", "BEND_DOWN", "BEND_NOTES"]
    assert dw.layers_of([DOWN, UP]) == ["0", "BEND_UP", "BEND_DOWN", "BEND_NOTES"]
