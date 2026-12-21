"""web_model: outlines joined from edges, the prism test, triangles, colours, and the sample model."""

from __future__ import annotations

import hashlib
import json
import math
import random
import struct
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import plate_outline as po
from solidworks_mcp.adapters.solidworks import web_model as wm


def _pieces(loop: po.Loop) -> list[wm.Piece]:
    """A loop cut into its edges, as SolidWorks hands them: one piece per segment."""
    count = len(loop)
    return [
        ([loop[i]], (loop[(i + 1) % count][0], loop[(i + 1) % count][1]))
        for i in range(count)
    ]


def test_bulges_follow_the_arc_s_way_round() -> None:
    assert wm.bulge((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0)) == pytest.approx(1.0)
    assert wm.bulge((1.0, 0.0), (0.0, -1.0), (-1.0, 0.0)) == pytest.approx(-1.0)
    half = math.sqrt(0.5)
    assert wm.bulge((1.0, 0.0), (half, half), (0.0, 1.0)) == pytest.approx(
        math.tan(math.pi / 8.0)
    )


def test_a_piece_run_backwards_turns_its_arcs_the_other_way() -> None:
    piece: wm.Piece = ([(0.0, 0.0, 0.0), (10.0, 0.0, 0.5)], (10.0, 10.0))
    back = wm.reverse(piece)
    assert back == ([(10.0, 10.0, -0.5), (10.0, 0.0, 0.0)], (0.0, 0.0))
    assert wm.reverse(back) == piece


@pytest.mark.parametrize("seed", range(6))
def test_edges_in_any_order_and_direction_join_into_the_loop(seed: int) -> None:
    loop = [
        (0.0, 0.0, 0.0),
        (50.0, 0.0, 0.4),
        (50.0, 30.0, 0.0),
        (20.0, 30.0, -0.3),
        (0.0, 30.0, 0.0),
    ]
    pieces = _pieces(loop)
    pick = random.Random(seed)
    pick.shuffle(pieces)
    pieces = [wm.reverse(p) if pick.random() < 0.5 else p for p in pieces]
    joined = wm.join(pieces)
    assert abs(po.loop_area(joined)) == pytest.approx(
        abs(po.loop_area(loop)), rel=1e-12
    )
    assert po.loop_length(joined) == pytest.approx(po.loop_length(loop), rel=1e-12)


def test_edges_that_leave_a_gap_are_refused() -> None:
    pieces = _pieces([(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0)])
    pieces[1] = ([(10.0, 0.0, 0.0)], (10.0, 9.0))  # stops 1 mm short
    with pytest.raises(ValueError):
        wm.join(pieces)


class _Edge:
    """An edge as SolidWorks gives it: its curve's parameters, the curve, and the edge's own points.

    ``curve_turn`` is how far round (radians) the circle ``GetCurve`` gives
    starts its parameter from the one ``GetCurveParams3``'s range is on.
    """

    def __init__(
        self,
        kind: int,
        start: tuple[float, float, float],
        end: tuple[float, float, float],
        centre: tuple[float, float, float] = (0.0, 0.0, 0.0),
        u: tuple[float, float] = (0.0, 1.0),
        curve_turn: float = 0.0,
        points: list[float] | None = None,
    ) -> None:
        self.kind, self.start, self.end, self.centre = kind, start, end, centre
        self.u, self.turn, self.points = u, curve_turn, points or []

    def _point(self, angle: float) -> list[float]:
        """The circle about y through ``start`` at the start's parameter ``u[0]``, turned by ``angle``."""
        cx, cy, cz = self.centre
        dx, dz = self.start[0] - cx, self.start[2] - cz
        turn = angle - self.u[0]
        return [
            cx + dx * math.cos(turn) + dz * math.sin(turn),
            cy,
            cz - dx * math.sin(turn) + dz * math.cos(turn),
        ]

    def GetCurveParams3(self) -> Any:  # noqa: N802
        return SimpleNamespace(
            CurveType=self.kind,
            StartPoint=self.start,
            EndPoint=self.end,
            UMinValue=self.u[0],
            UMaxValue=self.u[1],
        )

    def Evaluate2(self, u: float, _derivatives: int) -> list[float]:  # noqa: N802
        return [*self._point(u), 0.0]

    def GetCurve(self) -> Any:  # noqa: N802
        return SimpleNamespace(
            Identity=lambda: self.kind,
            CircleParams=[*self.centre, 0.0, 1.0, 0.0, 0.02],
            Evaluate2=lambda u, _d: [*self._point(u + self.turn), 0.0],
            GetTessPts=lambda *_args: self.points,
        )


def _top(point: tuple[float, float, float]) -> po.Point:
    """A point on the Top plane in mm, as a face frame looking down y gives it."""
    return (point[0] * 1000.0, -point[2] * 1000.0)


def test_an_arc_s_middle_is_the_edge_s_own_whatever_its_circle_s_parameter() -> None:
    """A slot's left end, as read live (2025 SP4): the circle GetCurve gives starts
    its parameter half a turn from the one GetCurveParams3's range is on, so the
    curve's point halfway along the range was the other side of the circle."""
    left = _Edge(
        wm._CIRCLE,
        (1.5, 0.0, -0.02),
        (1.5, 0.0, 0.02),
        (1.5, 0.0, 0.0),
        (math.pi, 2.0 * math.pi),
        curve_turn=math.pi,
    )
    right = _Edge(
        wm._CIRCLE, (1.6, 0.0, 0.02), (1.6, 0.0, -0.02), (1.6, 0.0, 0.0), (0.0, math.pi)
    )
    bottom = _Edge(wm._LINE, (1.6, 0.0, -0.02), (1.5, 0.0, -0.02))
    top = _Edge(wm._LINE, (1.5, 0.0, 0.02), (1.6, 0.0, 0.02))

    pieces = [wm._edge_piece(edge, _top)[0] for edge in (left, bottom, right, top)]

    assert pieces[0] == ([(1500.0, 20.0, pytest.approx(1.0))], (1500.0, -20.0))
    slot = wm.join(pieces)
    assert abs(po.loop_area(slot)) == pytest.approx(100.0 * 40.0 + math.pi * 400.0)
    assert po.loop_length(slot) == pytest.approx(200.0 + math.pi * 40.0)


def test_a_whole_circle_is_two_half_arcs_and_another_curve_is_tessellated() -> None:
    rim = _Edge(wm._CIRCLE, (0.01, 0.0, 0.0), (0.01, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert wm._edge_piece(rim, _top) == (
        ([(10.0, 0.0, 1.0), (-10.0, 0.0, 1.0)], (10.0, 0.0)),
        False,
    )
    spline = _Edge(
        3005,
        (0.0, 0.0, 0.0),
        (0.02, 0.0, 0.0),
        points=[0.0, 0.0, 0.0, 0.01, 0.0, -0.001, 0.02, 0.0, 0.0],
    )
    assert wm._edge_piece(spline, _top) == (
        ([(0.0, 0.0, 0.0), (10.0, 1.0, 0.0)], (20.0, 0.0)),
        True,
    )
    lone = _Edge(3005, (0.0, 0.0, 0.0), (0.02, 0.0, 0.0), points=[0.0, 0.0, 0.0])
    assert wm._edge_piece(lone, _top) == (([(0.0, 0.0, 0.0)], (20.0, 0.0)), True)
    straight = _Edge(3005, (0.0, 0.0, 0.0), (0.02, 0.0, 0.0))
    straight.GetCurve = lambda: SimpleNamespace(Identity=lambda: wm._LINE)  # type: ignore[method-assign]
    assert wm._edge_piece(straight, _top) == (([(0.0, 0.0, 0.0)], (20.0, 0.0)), False)


def _plane(normal: tuple[float, float, float], area: float = 1.0) -> wm.FaceRead:
    return wm.FaceRead(None, None, wm._PLANE, area, normal)


def _cylinder(axis: tuple[float, float, float]) -> wm.FaceRead:
    return wm.FaceRead(None, None, wm._CYLINDER, axis=axis)


UP = (0.0, 0.0, 1.0)
DOWN = (0.0, 0.0, -1.0)
SIDES = [
    _plane((1.0, 0.0, 0.0)),
    _plane((0.0, 1.0, 0.0)),
    _plane((-1.0, 0.0, 0.0)),
    _plane((0.0, -1.0, 0.0)),
]


def test_a_plate_with_square_sides_and_straight_holes_is_a_prism() -> None:
    assert wm.is_prism([_plane(UP, 9.0), _plane(DOWN, 9.0), *SIDES, _cylinder(UP)], UP)


@pytest.mark.parametrize(
    "extra",
    [
        wm.FaceRead(None, None, 4003),  # a countersink's cone
        _plane((0.0, math.sqrt(0.5), math.sqrt(0.5))),  # a bevel
        _plane(UP, 2.0),  # a step: a third face across the thickness
        _cylinder((1.0, 0.0, 0.0)),  # an edge rounded along the plate
    ],
)
def test_a_side_that_differs_makes_it_no_prism(extra: wm.FaceRead) -> None:
    assert not wm.is_prism([_plane(UP, 9.0), _plane(DOWN, 9.0), *SIDES, extra], UP)


#: A 100 x 50 plate's outline and a Ø10 hole (mm).
PLATE = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0), (100.0, 50.0, 0.0), (0.0, 50.0, 0.0)]
PLATE_HOLE = [(55.0, 25.0, 1.0), (45.0, 25.0, 1.0)]
#: Its volume at 5 mm (m3): the outline's area less the hole's, times 5 mm.
PLATE_VOLUME = (5000.0 - 25.0 * math.pi) * 5e-9


@pytest.fixture
def plate_faces(monkeypatch: pytest.MonkeyPatch) -> list[wm.FaceRead]:
    """A 5 mm plate's faces, its volume, thickness and outline as SolidWorks gives them."""
    monkeypatch.setattr(wm, "_volume", lambda adapter, body: PLATE_VOLUME)
    monkeypatch.setattr(
        wm, "_flat_thickness", lambda adapter, body, face, volume: (0.005, "")
    )
    monkeypatch.setattr(
        wm,
        "face_outline",
        lambda adapter, read: (PLATE, [PLATE_HOLE], False, read.normal),
    )
    # The faces across the plate are the largest (m2, any size above the sides').
    return [_plane(UP, 9.0), _plane(DOWN, 9.0), *SIDES, _cylinder(UP)]


def test_a_flat_plate_is_read_from_its_largest_face(
    plate_faces: list[wm.FaceRead],
) -> None:
    read = wm.read_flat_plate(None, "body", plate_faces)

    assert isinstance(read, wm.FlatPlate)
    assert (read.outer, read.holes, read.thickness) == (PLATE, [PLATE_HOLE], 0.005)
    assert (read.mirror, read.approx, read.face_area) == (True, False, 9.0)


def test_a_body_that_is_no_flat_plate_says_why(
    monkeypatch: pytest.MonkeyPatch, plate_faces: list[wm.FaceRead]
) -> None:
    assert wm.read_flat_plate(None, "body", SIDES[:0]) == "no flat face"
    monkeypatch.setattr(wm, "_volume", lambda adapter, body: PLATE_VOLUME * 1.01)
    assert wm.read_flat_plate(None, "body", plate_faces) == (
        "its outline (4921.5 mm2) times its thickness is not its volume"
    )
    monkeypatch.setattr(
        wm, "_flat_thickness", lambda adapter, body, face, volume: (0.005, "not flat")
    )
    assert wm.read_flat_plate(None, "body", plate_faces) == "not flat"


def test_a_plate_whose_outline_can_t_be_read_says_why(
    monkeypatch: pytest.MonkeyPatch, plate_faces: list[wm.FaceRead]
) -> None:
    def broken(adapter: Any, read: Any) -> Any:
        raise ValueError("its edges don't close")

    monkeypatch.setattr(wm, "face_outline", broken)
    assert wm.read_flat_plate(None, "body", plate_faces) == (
        "its outline can't be read: its edges don't close"
    )


def test_a_flat_plate_becomes_a_plate_of_the_export(
    plate_faces: list[wm.FaceRead],
) -> None:
    export = wm.Export(adapter=None)
    piece = wm.BodyRead("Plate1", [], [], True, None)
    block = wm.BodyRead("Block1", [], [], True, None)

    export._plate(
        "body", plate_faces, piece, {"mark": "P-1", "description": ""}, "S235"
    )
    export._plate("body", [], block, None, "S235")

    (plate,) = export.plates.values()
    assert (piece.kind, piece.key, plate.thickness, plate.mirror) == (
        "plate",
        plate.key,
        5.0,
        True,
    )
    assert plate.marks == ["P-1"] and block.reason == "no flat face"


def test_a_body_s_surfaces_are_read_without_its_triangles() -> None:
    class Face:
        Normal = (0.0, 0.0, 1.0)

        def GetTessTriangles(self, _no_slivers: bool) -> list[float]:  # noqa: N802
            raise AssertionError("tessellated")

        def GetSurface(self) -> Any:  # noqa: N802
            return SimpleNamespace(Identity=lambda: wm._PLANE)

        def GetArea(self) -> float:  # noqa: N802
            return 0.01

    body = SimpleNamespace(GetFaces=lambda: [Face()])

    positions, normals, faces = wm.read_body(_Attempts(), body, True, triangles=False)

    assert (positions, normals) == ([], [])
    assert [(f.kind, f.area, f.normal) for f in faces] == [(wm._PLANE, 0.01, UP)]


class _Attempts:
    """An adapter's ``_attempt``: the call's value, else the default."""

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:
            return default


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (lambda: " S235JR ", "S235JR"),
        (lambda: ("AISI 304", "SOLIDWORKS Materials"), "AISI 304"),
        (lambda: (None, 0), ""),
        (lambda: None, ""),
    ],
)
def test_a_body_s_own_material_is_its_name_or_nothing(
    answer: Any, expected: str
) -> None:
    body = SimpleNamespace(GetMaterialPropertyName=lambda _config, _db: answer())
    assert wm.body_material_of(_Attempts(), body, "Default") == expected


def test_a_body_whose_material_can_t_be_read_has_none() -> None:
    def refuse(_config: str, _db: Any) -> str:
        raise RuntimeError("Member not found")

    body = SimpleNamespace(GetMaterialPropertyName=refuse)
    assert wm.body_material_of(_Attempts(), body, "Default") == ""


def test_triangles_are_turned_to_face_their_normals() -> None:
    positions: list[float] = []
    normals: list[float] = []
    against = [0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0]  # clockwise seen from +z
    along = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
    wm.add_triangles(positions, normals, against + along, [0.0, 0.0, 1.0] * 6)
    assert positions == along + along
    assert normals == [0.0, 0.0, 1.0] * 6


def test_colours_say_none_with_minus_ones() -> None:
    assert wm.colour_values([-1.0] * 9) is None
    assert wm.colour_values([0.2, 0.3, 0.4, 1, 1, 0.5, 0.3, 0.0, 0.0]) == [
        0.2,
        0.3,
        0.4,
        1,
        1,
        0.5,
        0.3,
        0.0,
        0.0,
    ]
    assert wm.colour_values(None) is None


def test_metals_and_parts_by_others_are_named() -> None:
    assert (
        wm.is_metal("1.0037 (S235JR)")
        and wm.is_metal("AISI 304")
        and wm.is_metal("Ст3сп")
    )
    assert not wm.is_metal("Polycarbonate")
    assert wm.by_others("MS-X1_roof-by-others-1") and wm.by_others(
        "Bench (by others).SLDPRT"
    )
    assert not wm.by_others("MS-R1_rib-1")


def test_the_palette_keeps_one_material_per_look() -> None:
    palette = wm.Palette()
    red = [1.0, 0.0, 0.0, 1, 1, 0.5, 0.3, 0.0, 0.0]
    assert palette.of(red, True) == palette.of(list(red), True)
    assert palette.of(red, False) != palette.of(red, True)
    glass = palette.of([0.5, 0.5, 0.5, 1, 1, 0.5, 0.3, 0.75, 0.0], False)
    assert palette.materials[glass].color[3] == pytest.approx(0.25)
    assert palette.materials[palette.of(None, False)].color[0] == pytest.approx(
        wm.srgb_to_linear(0.62)
    )


def _scene(data: bytes) -> dict[str, Any]:
    length = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + length])


def test_the_sample_model_names_one_plate_in_two_pieces_and_a_member() -> None:
    data, summary = wm.sample_web_model("Bracket")
    document = _scene(data)
    manifest = document["scenes"][0]["extras"]["opus"]
    assert manifest["version"] == 1 and manifest["units"] == {
        "model": "m",
        "outlines": "mm",
    }
    # The sheet-metal bracket's plate is test_web_model_sheet_metal's.
    (plate,) = [p for p in manifest["plates"] if "bends" not in p]
    (member,) = manifest["members"]
    assert (
        plate["size"] == [100.0, 50.0] and plate["thickness"] == 5.0 and plate["mirror"]
    )
    assert po.loop_area([tuple(v) for v in plate["outer"]]) > 0.0
    assert po.loop_area([tuple(v) for v in plate["holes"][0]]) == pytest.approx(
        -math.pi * 25.0
    )
    assert plate["area"] == pytest.approx(5000.0 - math.pi * 25.0, abs=1e-3)
    assert len(plate["nodes"]) == 2 and len(member["nodes"]) == 1
    for index in plate["nodes"]:
        assert document["nodes"][index]["extras"]["opus"]["key"] == plate["key"]
    assert member["profile"] == "SHS 40x40x3" and member["length"] == 500.0
    assert member["code"] == "SHS-40x40x3"
    assert summary["plate_pieces"] == 3 and summary["triangles"] == 36


def test_flagging_asks_each_kind_of_object_for_its_dispids_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wm, "_DISPIDS", {})
    asked: list[str] = []

    class Ole:
        def GetIDsOfNames(self, lcid: int, name: str) -> int:  # noqa: N802 (COM's name)
            asked.append(name)
            if name == "Missing":
                raise RuntimeError("unknown name")
            return 100 + len(name)

    def dispatch() -> Any:
        return SimpleNamespace(_oleobj_=Ole(), _olerepr_=SimpleNamespace(mapFuncs={}))

    first, second = dispatch(), dispatch()
    wm._members(first, ("GetArea", "Missing"))
    wm._members(second, ("GetArea", "Missing"))
    assert asked == ["GetArea", "Missing"]
    assert second._olerepr_.mapFuncs["GetArea"].dispid == 107
    assert "Missing" not in second._olerepr_.mapFuncs
    assert wm._members(None, ("GetArea",)) is None


def test_a_member_carries_its_opus_code_and_keeps_its_key() -> None:
    """The code is the profile's ``Opus code`` (the platform's library writes it);
    the key is made as it was before, so nesting plans keep their keys."""
    item = {"name": "Cut-List-Item1", "member": True, "mark": "M-1",
            "description": "SHS 80x80x5", "length": 1000.0, "angles": [0.0, 45.0],
            "material": "S235"}  # fmt: skip
    text = "SHS 80x80x5#1000.0#[0.0, 45.0]#S235"
    before = "m:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    coded, plain = wm.Export(adapter=None), wm.Export(adapter=None)

    key = coded._member({**item, "code": "P-0001"}, "")
    assert key == plain._member(item, "") == before
    assert coded.members[key]["code"] == "P-0001"
    assert plain.members[key]["code"] == ""  # another profile, or none read
