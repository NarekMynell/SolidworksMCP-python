"""web_model: bent sheet-metal bodies read from a copy's flat pattern, as plates with their bends."""

from __future__ import annotations

import json
import math
import os
import struct
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import plate_outline as po
from solidworks_mcp.adapters.solidworks import web_model as wm

# ---- pure helpers -------------------------------------------------------------


def test_a_bend_in_pieces_is_one_line_over_its_full_extent() -> None:
    pieces = [(10.0, 5.0), (100.0, 5.0), (-100.0, 5.0), (-10.0, 5.0)]
    start, end = wm.bend_extent(pieces)
    assert sorted([start, end]) == [(-100.0, 5.0), (100.0, 5.0)]
    slanted = wm.bend_extent([(0.0, 0.0), (3.0, 4.0), (6.0, 8.0), (9.0, 12.0)])
    assert math.dist(*slanted) == pytest.approx(15.0)
    assert wm.bend_extent([(2.0, 2.0), (2.0, 2.0)]) == ((2.0, 2.0), (2.0, 2.0))


@pytest.mark.parametrize(
    ("code", "sketch_normal", "face_normal", "up"),
    [
        (1, (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), True),
        (2, (0.0, 0.0, 1.0), (0.0, 0.0, 1.0), False),
        (1, (0.0, 0.0, 1.0), (0.0, 0.0, -1.0), False),
        (2, (0.0, -1.0, 0.0), (0.0, 1.0, 0.0), True),
    ],
)
def test_which_way_a_bend_goes_is_read_from_the_face_s_side(
    code: int, sketch_normal: wm.Vector, face_normal: wm.Vector, up: bool
) -> None:
    assert wm.bends_up(code, sketch_normal, face_normal) is up


def test_bends_are_listed_longest_first_rounded() -> None:
    lines = [
        po.BendLine((0.0, 9.0), (60.004, 9.0), True, 90.0, 2.0),
        po.BendLine((0.0, 1.0), (100.0, 1.0), False, 119.99999999999999, 2.0),
        po.BendLine((0.0, 5.0), (60.0, 5.0), True, 45.0, 2.0),
    ]
    assert wm.bend_entries(lines) == [
        {"length": 100.0, "angle": 120.0, "radius": 2.0},
        {"length": 60.0, "angle": 45.0, "radius": 2.0},
        {"length": 60.0, "angle": 90.0, "radius": 2.0},
    ]


# ---- the export: a blank becomes a bent plate ---------------------------------

L_BLANK = [
    (0.0, 0.0, 0.0),
    (100.0, 0.0, 0.0),
    (100.0, 78.7124, 0.0),
    (0.0, 78.7124, 0.0),
]
HOLE = [(35.0, 30.0, 1.0), (25.0, 30.0, 1.0)]


def _blank(mirror: bool = False, degrees: float = 0.0) -> wm.Blank:
    """The L bracket's blank with a hole, as read from either side, turned any way."""
    angle = math.radians(degrees)
    cos, sin = math.cos(angle), math.sin(angle)
    bend = po.BendLine((0.0, 58.3562), (100.0, 58.3562), True, 90.0, 2.0)
    return wm.Blank(
        po.moved(L_BLANK, cos, sin, mirror),
        [po.moved(HOLE, cos, sin, mirror)],
        False,
        0.002,
        [bend.moved(cos, sin, mirror)],
        0.1,
    )


def _body(name: str) -> wm.BodyRead:
    return wm.BodyRead(name, [], [], True, None, reason="not a flat plate")


def test_a_blank_makes_a_bent_plate_and_its_pieces_share_one_key() -> None:
    export = wm.Export(adapter=None)
    first, second = _body("Bracket1"), _body("Bracket2")
    item = {"mark": "BR-1", "description": "Sheet"}

    export._bent_plate(first, _blank(), item, "S235")
    export._bent_plate(second, _blank(mirror=True, degrees=37.0), None, "S235")

    (plate,) = export.plates.values()
    assert first.kind == second.kind == "plate" and first.key == second.key == plate.key
    assert first.reason is None and plate.mirror is False and plate.thickness == 2.0
    assert plate.marks == ["BR-1"] and plate.descriptions == ["Sheet"]
    assert plate.form.bends is not None and len(plate.form.bends) == 1


def test_a_bent_plate_and_a_flat_plate_of_one_outline_have_two_keys() -> None:
    blank = _blank()
    flat = po.plate_key(po.canonical(blank.outer, blank.holes, True), 2.0, "S235")
    export = wm.Export(adapter=None)
    body = _body("Bracket1")

    export._bent_plate(body, blank, None, "S235")

    assert body.key != flat


def test_a_blank_that_can_t_be_read_is_skipped_with_why() -> None:
    export = wm.Export(adapter=None)
    body = _body("Bracket1")

    export._bent_plate(body, "the copy couldn't be opened", None, "S235")

    assert body.kind == "solid" and body.key is None and not export.plates
    assert body.reason == "its blank can't be read: the copy couldn't be opened"


def _scene(data: bytes) -> dict[str, Any]:
    length = struct.unpack("<I", data[12:16])[0]
    return json.loads(data[20 : 20 + length])


def test_the_sample_model_lists_a_bent_plate_with_its_bend() -> None:
    data, summary = wm.sample_web_model("Bracket")
    manifest = _scene(data)["scenes"][0]["extras"]["opus"]
    bent = [plate for plate in manifest["plates"] if "bends" in plate]
    flat = [plate for plate in manifest["plates"] if "bends" not in plate]

    assert len(bent) == len(flat) == 1
    assert bent[0]["bends"] == [{"length": 100.0, "angle": 90.0, "radius": 2.0}]
    assert bent[0]["mirror"] is False and bent[0]["thickness"] == 2.0
    assert bent[0]["size"] == [100.0, 78.7124] and len(bent[0]["nodes"]) == 1
    assert flat[0]["mirror"] is True
    assert (summary["plates"], summary["plate_pieces"]) == (2, 3)
    assert wm.sample_web_model("Bracket")[0] == data  # deterministic


# ---- reading blanks: the copy, always closed and deleted ----------------------


class Adapter:
    """What the blank reading asks of the adapter: ``_attempt`` and a SolidWorks."""

    def __init__(self, app: Any = None) -> None:
        self.swApp = app
        self._sw_major = 33

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:
            return default


class Copying:
    """``read_blanks``' steps replaced: what was opened, read and closed."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, bodies: dict[str, str | None]
    ) -> None:
        self.opened: list[tuple[str, str]] = []
        self.closed: list[str] = []
        self.read: list[str] = []
        self.fail: set[str] = set()
        self.fail_open = False
        self.fail_walk = False
        self.folder = ""
        copy = SimpleNamespace(
            GetBodies2=lambda kind, visible: [
                SimpleNamespace(Name=n, flat=f) for n, f in bodies.items()
            ]
        )

        def open_copy(adapter: Any, model: Any, path: str, configuration: str) -> Any:
            self.folder = os.path.dirname(path)
            assert os.path.isdir(self.folder) and path.endswith(".SLDPRT")
            if self.fail_open:
                raise ValueError("a copy of the part to flatten couldn't be saved")
            self.opened.append((model, configuration))
            return copy

        def features(
            adapter: Any, model: Any
        ) -> tuple[dict[str, list[Any]], dict[str, Any]]:
            if self.fail_walk:
                raise RuntimeError("the tree can't be read")
            flats = {f: object() for f in bodies.values() if f}
            return {n: [f"bend of {n}"] for n in bodies}, flats

        def read_blank(
            adapter: Any, copy: Any, flat: str, flats: Any, bends: list[Any]
        ) -> wm.Blank:
            self.read.append(flat)
            if flat in self.fail:
                raise ValueError(f"{flat} made no flat body")
            return wm.Blank([], [], False, 0.002, [], 0.01)

        monkeypatch.setattr(wm, "_open_copy", open_copy)
        monkeypatch.setattr(wm, "sheet_features", features)
        monkeypatch.setattr(wm, "_own_flat_pattern", lambda adapter, body: body.flat)
        monkeypatch.setattr(wm, "_read_blank", read_blank)
        monkeypatch.setattr(
            wm, "_close_copy", lambda adapter, path: self.closed.append(path)
        )


def test_each_body_is_read_from_its_own_flat_pattern_in_the_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copying = Copying(
        monkeypatch, {"Body1": "Flat-Pattern1", "Body2": "Flat-Pattern2", "Plain": None}
    )

    found = wm.read_blanks(
        Adapter(), "the part", "Default", ["Body2", "Body1", "Plain", "Gone"]
    )

    assert copying.opened == [("the part", "Default")] and len(copying.closed) == 1
    assert copying.read == ["Flat-Pattern2", "Flat-Pattern1"]
    assert isinstance(found["Body1"], wm.Blank) and isinstance(found["Body2"], wm.Blank)
    assert found["Plain"] == found["Gone"] == "it has no flat pattern"
    assert not os.path.exists(copying.folder)


def test_one_body_that_fails_leaves_the_others_and_the_copy_is_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copying = Copying(monkeypatch, {"Body1": "Flat-Pattern1", "Body2": "Flat-Pattern2"})
    copying.fail = {"Flat-Pattern1"}

    found = wm.read_blanks(Adapter(), "the part", "Default", ["Body1", "Body2"])

    assert (
        found["Body1"]
        == "its flat pattern can't be read: Flat-Pattern1 made no flat body"
    )
    assert isinstance(found["Body2"], wm.Blank)
    assert len(copying.closed) == 1 and not os.path.exists(copying.folder)


def test_a_copy_that_can_t_be_read_is_closed_and_every_body_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copying = Copying(monkeypatch, {"Body1": "Flat-Pattern1"})
    copying.fail_walk = True

    found = wm.read_blanks(Adapter(), "the part", "Default", ["Body1"])

    assert found == {"Body1": "the tree can't be read"}
    assert len(copying.closed) == 1 and not os.path.exists(copying.folder)


def test_a_copy_that_can_t_be_made_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copying = Copying(monkeypatch, {"Body1": "Flat-Pattern1"})
    copying.fail_open = True

    found = wm.read_blanks(Adapter(), "the part", "Default", ["Body1"])

    assert found == {"Body1": "a copy of the part to flatten couldn't be saved"}
    # Closed by its path all the same, in case it opened: a no-op when it didn't.
    assert [os.path.dirname(path) for path in copying.closed] == [copying.folder]
    assert not os.path.exists(copying.folder)


# ---- the copy itself ----------------------------------------------------------


class App:
    """An ``ISldWorks`` that opens documents and tells whether parts show."""

    def __init__(self, opens: bool = True, raises: bool = False) -> None:
        self.shown = True
        self.shown_while_opening: list[bool] = []
        self.opens, self.raises = opens, raises
        self.open: set[str] = set()
        self.closed: list[str] = []

    def GetDocumentVisible(self, kind: int) -> bool:  # noqa: N802 (COM's names)
        return self.shown

    def DocumentVisible(self, shown: bool, kind: int) -> None:  # noqa: N802
        self.shown = shown

    def OpenDoc6(
        self, path: str, kind: int, options: int, configuration: str, *_: Any
    ) -> Any:  # noqa: N802
        self.shown_while_opening.append(self.shown)
        if self.raises:
            raise RuntimeError("COM gone")
        if not self.opens:
            return None
        self.open.add(path)
        return SimpleNamespace(path=path, options=options, configuration=configuration)

    def GetOpenDocumentByName(self, path: str) -> Any:  # noqa: N802
        return path if path in self.open else None

    def CloseDoc(self, path: str) -> None:  # noqa: N802
        self.closed.append(path)
        self.open.discard(path)


class Part:
    """An ``IModelDoc2`` whose ``SaveAs3`` copies it (or doesn't)."""

    def __init__(self, writes: bool = True) -> None:
        self.writes = writes
        self.saved: list[tuple[str, int, int]] = []

    def SaveAs3(self, path: str, version: int, options: int) -> int:  # noqa: N802
        self.saved.append((path, version, options))
        if self.writes:
            with open(path, "wb") as handle:
                handle.write(b"part")
        return 0


def test_the_copy_is_saved_as_a_copy_and_opened_unseen_and_read_only(
    tmp_path: Any,
) -> None:
    app, part = App(), Part()
    path = str(tmp_path / "blank.SLDPRT")

    copy = wm._open_copy(Adapter(app), part, path, "Folded")

    assert part.saved == [(path, 0, 1 | 2)]  # silent, a copy: the part keeps its path
    assert app.shown_while_opening == [False] and app.shown is True
    assert (copy.path, copy.options, copy.configuration) == (path, 1 | 2, "Folded")


@pytest.mark.parametrize(
    ("app", "part", "why"),
    [
        (App(), Part(writes=False), "couldn't be saved"),
        (App(opens=False), Part(), "couldn't be opened"),
        (App(raises=True), Part(), "couldn't be opened"),
    ],
)
def test_a_copy_that_won_t_open_says_so_and_parts_show_again(
    tmp_path: Any, app: App, part: Part, why: str
) -> None:
    with pytest.raises(ValueError, match=why):
        wm._open_copy(Adapter(app), part, str(tmp_path / "blank.SLDPRT"), "")
    assert app.shown is True


def test_the_copy_is_closed_by_its_path_only_while_open() -> None:
    app = App()
    app.open.add("C:/t/blank.SLDPRT")

    wm._close_copy(Adapter(app), "C:/t/blank.SLDPRT")
    wm._close_copy(Adapter(app), "C:/t/blank.SLDPRT")

    assert app.closed == ["C:/t/blank.SLDPRT"]


# ---- the part's bends and flat patterns ---------------------------------------


class Feature:
    """An ``IFeature`` in a tree: its type, sub-features and faces."""

    def __init__(
        self,
        name: str,
        kind: str,
        subs: list[Feature] | None = None,
        body: str | None = None,
    ) -> None:
        self.Name, self.kind, self.subs = name, kind, subs or []
        self.faces = (
            [SimpleNamespace(GetBody=lambda: SimpleNamespace(Name=body))]
            if body
            else []
        )
        self.next: Feature | None = None
        self.next_sub: Feature | None = None

    def GetTypeName2(self) -> str:  # noqa: N802
        return self.kind

    def GetFirstSubFeature(self) -> Feature | None:  # noqa: N802
        for a, b in zip(self.subs, self.subs[1:], strict=False):
            a.next_sub = b
        return self.subs[0] if self.subs else None

    def GetNextSubFeature(self) -> Feature | None:  # noqa: N802
        return self.next_sub

    def GetNextFeature(self) -> Feature | None:  # noqa: N802
        return self.next

    def GetFaces(self) -> list[Any]:  # noqa: N802
        return self.faces


def test_bends_are_found_under_their_features_by_the_body_they_bend() -> None:
    first = Feature("EdgeBend1", "OneBend", body="Body1")
    second = Feature("EdgeBend2", "OneBend", body="Body2")
    third = Feature("SketchBend1", "OneBend", body="Body1")
    unused = Feature("EdgeBend3", "OneBend")  # suppressed: no faces
    # A base flange drawn from an open profile files its bend as a SketchBend.
    base = Feature("BaseBend1", "SketchBend", body="Body3")
    tree = [
        Feature("Base-Flange1", "SMBaseFlange", [Feature("Sketch1", "ProfileFeature")]),
        Feature(
            "Base-Flange2", "SMBaseFlange", [Feature("Sketch3", "ProfileFeature"), base]
        ),
        Feature(
            "Edge-Flange1",
            "EdgeFlange",
            [Feature("Sketch2", "ProfileFeature"), first, second, unused],
        ),
        Feature("Sketched Bend1", "SM3dBend", [third]),
        Feature(
            "Flat-Pattern1", "FlatPattern", [Feature("Bend-Lines1", "ProfileFeature")]
        ),
        Feature("Flat-Pattern2", "FlatPattern"),
    ]
    for a, b in zip(tree, tree[1:], strict=False):
        a.next = b
    model = SimpleNamespace(FirstFeature=lambda: tree[0])

    bends, flats = wm.sheet_features(Adapter(), model)

    assert bends == {"Body1": [first, third], "Body2": [second], "Body3": [base]}
    assert list(flats) == ["Flat-Pattern1", "Flat-Pattern2"]


def test_a_body_s_own_flat_pattern_is_among_its_features() -> None:
    body = SimpleNamespace(
        GetFeatures=lambda: [
            Feature("Sheet-Metal2", "SheetMetal"),
            Feature("Flat-Pattern2", "FlatPattern"),
        ]
    )
    assert wm._own_flat_pattern(Adapter(), body) == "Flat-Pattern2"
    assert (
        wm._own_flat_pattern(Adapter(), SimpleNamespace(GetFeatures=lambda: [])) is None
    )


# ---- one body flattened -------------------------------------------------------


class Plane:
    """A planar face: its surface's plane, its area and outward normal."""

    def __init__(
        self, area_mm2: float, normal: wm.Vector, point: wm.Vector = (0.0, 0.0, 0.0)
    ) -> None:
        self.area = area_mm2 * 1e-6
        self.Normal = normal
        self.surface = SimpleNamespace(
            Identity=lambda: 4001, PlaneParams=[*normal, *point]
        )

    def GetSurface(self) -> Any:  # noqa: N802
        return self.surface

    def GetArea(self) -> float:  # noqa: N802
        return self.area


class FlatPattern:
    """A flat-pattern feature: suppressed or not, and the faces it makes."""

    def __init__(self, faces: list[Any]) -> None:
        self.faces = faces
        self.actions: list[int] = []

    def SetSuppression2(self, action: int, scope: int, names: Any) -> bool:  # noqa: N802
        self.actions.append(action)
        return True

    def GetFaces(self) -> list[Any]:  # noqa: N802
        if not self.actions or self.actions[-1] != 1:
            return []
        return [
            SimpleNamespace(
                GetBody=lambda: SimpleNamespace(GetFaces=lambda: self.faces)
            )
        ]


def test_one_body_is_flattened_alone_and_read_from_its_largest_face(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    top, bottom = (
        Plane(7871.24, (0.0, 1.0, 0.0)),
        Plane(7871.24, (0.0, -1.0, 0.0), (0.0, -0.002, 0.0)),
    )
    side = SimpleNamespace(
        GetSurface=lambda: SimpleNamespace(Identity=lambda: 4002), GetArea=lambda: 1e-4
    )
    own, other = FlatPattern([top, side, bottom]), FlatPattern([])
    rebuilt: list[bool] = []
    copy = SimpleNamespace(EditRebuild3=lambda: rebuilt.append(True))
    monkeypatch.setattr(wm, "_volume", lambda adapter, body: 1.574248e-5)
    monkeypatch.setattr(
        wm, "_flat_thickness", lambda adapter, body, face, volume: (0.002, "")
    )
    monkeypatch.setattr(
        wm, "face_frame", lambda adapter, read: f"frame of {read.normal}"
    )
    monkeypatch.setattr(
        wm,
        "face_outline",
        lambda adapter, read, frame: (L_BLANK, [], False, read.normal),
    )
    line = po.BendLine((0.0, 58.3562), (100.0, 58.3562), True, 90.0, 2.0)
    monkeypatch.setattr(wm, "_bend_line", lambda adapter, bend, frame: line)

    blank = wm._read_blank(
        Adapter(),
        copy,
        "Flat-Pattern1",
        {"Flat-Pattern1": own, "Flat-Pattern2": other},
        ["EdgeBend1"],
    )

    assert (other.actions, own.actions, rebuilt) == ([0], [1], [True])
    assert (blank.outer, blank.thickness, blank.bends) == (L_BLANK, 0.002, [line])


@pytest.mark.parametrize(
    ("faces", "why"),
    [
        (None, "made no flat body"),
        ([], "has no flat face"),
        (
            [
                Plane(5000.0, (0.0, 1.0, 0.0)),
                Plane(2871.24, (0.0, 1.0, 0.0), (0.05, 0.0, 0.0)),
            ],
            "Merge faces is off",
        ),
    ],
)
def test_a_flat_pattern_that_can_t_be_read_says_why(
    faces: list[Any] | None, why: str
) -> None:
    flat = FlatPattern(faces or [])
    if faces is None:
        flat.GetFaces = lambda: []  # type: ignore[method-assign]
    copy = SimpleNamespace(EditRebuild3=lambda: True)

    with pytest.raises(ValueError, match=why):
        wm._read_blank(Adapter(), copy, "Flat-Pattern1", {"Flat-Pattern1": flat}, [])


def test_faces_in_one_plane_are_told_from_faces_across_the_sheet() -> None:
    top = wm.FaceRead(
        None, Plane(1.0, (0.0, 1.0, 0.0)).surface, 4001, 1e-6, (0.0, 1.0, 0.0)
    )
    beside = wm.FaceRead(
        None,
        Plane(1.0, (0.0, 1.0, 0.0), (0.3, 0.0, 0.2)).surface,
        4001,
        1e-6,
        (0.0, 1.0, 0.0),
    )
    below = wm.FaceRead(
        None,
        Plane(1.0, (0.0, 1.0, 0.0), (0.0, -0.002, 0.0)).surface,
        4001,
        1e-6,
        (0.0, 1.0, 0.0),
    )
    under = wm.FaceRead(
        None, Plane(1.0, (0.0, -1.0, 0.0)).surface, 4001, 1e-6, (0.0, -1.0, 0.0)
    )

    assert wm._coplanar(beside, top) and not wm._coplanar(below, top)
    assert not wm._coplanar(under, top)


# ---- a bend's line, read in the flat ------------------------------------------


class Transform:
    """An ``IMathTransform`` that moves points by ``shift`` (its inverse back)."""

    def __init__(self, shift: wm.Vector) -> None:
        self.shift = shift

    def Inverse(self) -> Transform:  # noqa: N802
        return Transform((-self.shift[0], -self.shift[1], -self.shift[2]))


class Point:
    """An ``IMathPoint``."""

    def __init__(self, data: list[float]) -> None:
        self.ArrayData = data

    def MultiplyTransform(self, transform: Transform) -> Point:  # noqa: N802
        return Point(
            [v + s for v, s in zip(self.ArrayData, transform.shift, strict=True)]
        )


def _segment(start: wm.Vector, end: wm.Vector, code: int, sketch: Any) -> Any:
    def point(xyz: wm.Vector) -> Any:
        return SimpleNamespace(X=xyz[0], Y=xyz[1], Z=xyz[2])

    return SimpleNamespace(
        GetSketch=lambda: sketch,
        GetStartPoint2=lambda: point(start),
        GetEndPoint2=lambda: point(end),
        GetBendLineDirection=lambda: code,
    )


def _bend_feature(segments: list[Any], down: bool = False) -> Any:
    data = SimpleNamespace(
        BendAngle=math.radians(90.0),
        BendRadius=0.002,
        BendDown=down,
        FlatPatternSketchSegments2=segments,
    )
    return SimpleNamespace(Name="EdgeBend2", GetDefinition=lambda: data)


def _adapter() -> Adapter:
    utility = SimpleNamespace(
        CreatePoint=lambda data: Point(list(getattr(data, "value", data)))
    )
    return Adapter(SimpleNamespace(GetMathUtility=lambda: utility))


FRAME = wm.Frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def test_a_bend_line_cut_in_two_is_read_whole_in_the_face_s_frame() -> None:
    # The sketch's points are 1 mm off the part's in x; the window splits the line.
    sketch = SimpleNamespace(ModelToSketchTransform=Transform((-0.001, 0.0, 0.0)))
    segments = [
        _segment((0.009, 0.04, 0.0), (0.099, 0.04, 0.0), 2, sketch),
        _segment((-0.101, 0.04, 0.0), (-0.011, 0.04, 0.0), 2, sketch),
    ]

    line = wm._bend_line(_adapter(), _bend_feature(segments), FRAME)

    assert line.length == pytest.approx(200.0)
    assert sorted([line.start[0], line.end[0]]) == pytest.approx([-100.0, 100.0])
    assert line.start[1] == pytest.approx(40.0) and line.up is False
    assert (line.angle, line.radius) == pytest.approx((90.0, 2.0))


def test_a_bend_line_with_no_way_given_goes_by_the_bend_s_own() -> None:
    sketch = SimpleNamespace(ModelToSketchTransform=Transform((0.0, 0.0, 0.0)))
    segments = [_segment((0.0, 0.0, 0.0), (0.1, 0.0, 0.0), 0, sketch)]

    assert (
        wm._bend_line(_adapter(), _bend_feature(segments, down=False), FRAME).up is True
    )
    assert (
        wm._bend_line(_adapter(), _bend_feature(segments, down=True), FRAME).up is False
    )


def test_a_bend_with_no_line_in_the_flat_is_refused() -> None:
    with pytest.raises(ValueError, match="EdgeBend2 has no line in the flat pattern"):
        wm._bend_line(_adapter(), _bend_feature([]), FRAME)
