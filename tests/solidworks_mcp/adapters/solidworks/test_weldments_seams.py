"""Tests for welded tubes' seams in the weldments mixin: turned on insert, proven, kept, checked.

The fake part of ``test_weldments`` inserts the members; the profile it
inserts answers its seam through its properties, and the part keeps the way
asked in its own. The check reads bodies built face by face
(``test_weldment_seams``), with a cut list and the member feature's bodies.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks import weldment_joints as wj
from solidworks_mcp.adapters.solidworks import weldment_orientation as o
from solidworks_mcp.adapters.solidworks import weldment_seams as ws
from solidworks_mcp.adapters.solidworks import weldments

from .test_weldment_seams import _Body, _com_faces, _Properties, _rhs
from .test_weldments import _Adapter, _fakes, _Feature, _Segment, _values  # noqa: F401

X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
MINUS_Y = (0.0, -1.0, 0.0)
#: A gate frame 1000 square, drawn counter-clockwise in the xy plane.
_FRAME = [
    [0, 0, 0, 1000, 0, 0],
    [1000, 0, 0, 1000, 1000, 0],
    [1000, 1000, 0, 0, 1000, 0],
    [0, 1000, 0, 0, 0, 0],
]
_SHS = {
    "define": "none",
    "standard": "bsi",
    "profile_type": "SHS",
    "size": "rhs100x100x5",
}


@pytest.fixture
def root(tmp_path: Path) -> str:
    """A profile library with one profile file (as ``test_weldments``)."""
    (tmp_path / "BSI").mkdir()
    (tmp_path / "BSI" / "shs.sldlfp").write_bytes(b"")
    return str(tmp_path)


class _SeamAdapter(_Adapter):
    """The fake adapter, its profile answering ``seam`` and its part keeping properties."""

    def __init__(self, root: str, seam: dict[str, str] | None) -> None:
        super().__init__(root)
        profile = SimpleNamespace(
            Extension=SimpleNamespace(
                CustomPropertyManager=lambda _c: _Properties(seam or {})
            )
        )
        part = self.currentModel
        # Found open by its path only until the insert takes it: so it was live.
        self.swApp.GetOpenDocumentByName = (  # type: ignore[attr-defined]
            lambda _path: None if part.inserted else profile
        )
        self.properties = _Properties()
        self.currentModel.Extension.CustomPropertyManager = lambda _c: self.properties


def _bodies_at(
    monkeypatch: pytest.MonkeyPatch, seams: list[tuple[float, float, float]]
) -> None:
    """Each frame member's body, reading back the seam given for it."""
    names = [f"Gate[{k + 1}]" for k in range(len(_FRAME))]
    found = []
    for name, segment in zip(names, _FRAME, strict=True):
        lo = [min(segment[k], segment[k + 3]) - 50 for k in range(3)]
        hi = [max(segment[k], segment[k + 3]) + 50 for k in range(3)]
        found.append(wj.Body(name, None, tuple(c / 1000.0 for c in (*lo, *hi))))  # type: ignore[arg-type]
    axes = {
        name: o.direction(s[:3], s[3:]) for name, s in zip(names, _FRAME, strict=True)
    }
    by_name = dict(zip(names, seams, strict=True))

    def read_body(_adapter: Any, name: str, _ref: Any, box: Any) -> ws.BodySeam:
        return ws.BodySeam(
            name,
            "marked",
            axis=axes[name],
            centre_mm=tuple((box[k] + box[k + 3]) * 500.0 for k in range(3)),  # type: ignore[arg-type]
            shift_mm=ws.MARK_MM,
            seam=by_name[name],
        )

    monkeypatch.setattr(weldments, "_feature_bodies", lambda _a, _f: names)
    monkeypatch.setattr(weldments._joints, "read_bodies", lambda *_args: found)
    monkeypatch.setattr(weldments._seams, "read_body", read_body)


_INSIDE = [Y, (-1.0, 0.0, 0.0), MINUS_Y, X]


@pytest.mark.asyncio
async def test_a_frames_seams_turn_inside_and_the_way_asked_is_kept(
    root: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))
    _bodies_at(monkeypatch, _INSIDE)

    result = await adapter.create_structural_members(
        {**_SHS, "segments": _FRAME, "name": "Gate", "seams": "inside"}
    )

    assert result.is_success, result.error
    seams = result.data["seams"]
    assert seams["asked"] == "toward point [500, 500, 0]"
    assert seams["profile"] == {"seam": "welded", "angle_deg": 0.0, "turns": "90"}
    assert (seams["hidden"], seams["side"], seams["visible"], seams["no_side"]) == (
        4,
        0,
        0,
        0,
    )
    assert (seams["members"], seams["groups_turned"]) == (4, 1)
    assert seams["kept"] is True
    assert adapter.properties.values == {"Seams: Gate": "toward point [500, 500, 0]"}
    assert seams["checked_members"] == 4 and seams["max_measured_off_deg"] == 0.0
    assert "warning" not in seams and "not_hidden" not in seams
    # The group's Angle carries every seam inside: the seams SolidWorks
    # would make, from the chain's frames and that one turn.
    _path, _size, sizes, groups = adapter.currentModel.inserted[0]
    assert sizes == [4]
    segments = _values(groups[0].Segments)
    directions = [o.direction(s.a, s.b) for s in segments]
    frames = o.chain_frames(directions)
    for (x, _y), a, s in zip(frames, directions, segments, strict=True):
        seam = o.rotate(x, a, groups[0].Angle)
        middle = [(p + q) / 2 for p, q in zip(s.a, s.b, strict=True)]
        inside = o.unit([500.0 - middle[0], 500.0 - middle[1], 0.0])
        assert ws.off_deg(seam, inside) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.asyncio
async def test_a_seam_that_comes_out_elsewhere_is_warned_of(
    root: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))
    adapter.properties.keep = False
    _bodies_at(monkeypatch, [Y, (-1.0, 0.0, 0.0), Y, X])  # the top rail's faces out

    result = await adapter.create_structural_members(
        {**_SHS, "segments": _FRAME, "seams": "inside"}
    )

    seams = result.data["seams"]
    assert seams["max_measured_off_deg"] == 180.0 and seams["kept"] is False
    assert (
        "a seam came out 180.0 degrees from where it was turned to" in seams["warning"]
    )
    assert "didn't keep the way asked" in seams["warning"]


@pytest.mark.asyncio
async def test_a_rectangular_tube_beam_cannot_put_its_seam_down(root: str) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "180"))

    result = await adapter.create_structural_members(
        {**_SHS, "segments": [[0, 0, 0, 3000, 0, 0]], "seams": "down"}
    )

    seams = result.data["seams"]
    assert (seams["side"], seams["hidden"]) == (1, 0)
    assert seams["not_hidden"][0]["off_deg"] == 90.0
    assert seams["not_hidden"][0]["toward"] == [0.0, -1.0, 0.0]
    assert "at any turn that keeps their section as drawn" in seams["warning"]
    assert "checked_members" not in seams  # the fake part's bodies can't be read


@pytest.mark.asyncio
async def test_the_profile_opened_for_its_seam_closes_when_the_insert_fails(
    root: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))
    closed: list[Any] = []

    def refuse(*_args: Any) -> Any:
        raise RuntimeError("COM refused the insert")

    monkeypatch.setattr(weldments, "_insert_members", refuse)
    monkeypatch.setattr(
        weldments, "_close_new_profiles", lambda _a, before: closed.append(before)
    )

    result = await adapter.create_structural_members(
        {**_SHS, "segments": _FRAME, "seams": "inside"}
    )

    assert not result.is_success and "COM refused the insert" in (result.error or "")
    assert len(closed) == 1


@pytest.mark.asyncio
async def test_inside_gives_a_member_through_the_middle_no_side(
    root: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))
    monkeypatch.setattr(weldments, "_feature_bodies", lambda _a, _f: [])
    monkeypatch.setattr(weldments._joints, "read_bodies", lambda *_args: [])

    alone = await adapter.create_structural_members(
        {**_SHS, "segments": [[0, 0, 0, 1000, 0, 0]], "seams": "inside"}
    )

    seams = alone.data["seams"]
    assert (seams["no_side"], seams["hidden"]) == (1, 0)
    assert "so 'inside' gives them no side: ask them 'down'" in seams["warning"]
    assert "run along the way asked" not in seams["warning"]


@pytest.mark.asyncio
async def test_one_turn_cannot_hide_a_u_frames_seams_down(root: str) -> None:
    """Bottom rail, post, top rail: one chain; down is inside the frame for one rail only."""
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))

    result = await adapter.create_structural_members(
        {
            **_SHS,
            "segments": [
                [0, 0, 0, 1000, 0, 0],
                [1000, 0, 0, 1000, 1000, 0],
                [1000, 1000, 0, 0, 1000, 0],
            ],
            "seams": "down",
        }
    )

    seams = result.data["seams"]
    assert (seams["side"], seams["no_side"], seams["hidden"]) == (2, 1, 0)
    assert (
        "2 member(s)' seams can't face toward [0, -1, 0] together with"
        in (seams["warning"])
    )
    assert "1 member(s) run along the way asked" in seams["warning"]


@pytest.mark.asyncio
async def test_welded_tubes_without_seams_are_named_and_others_say_why(
    root: str,
) -> None:
    welded = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "90"))
    none_asked = await welded.create_structural_members({**_SHS, "segments": _FRAME})
    seamless = await _SeamAdapter(root, {"Seam": "seamless"}).create_structural_members(
        {**_SHS, "segments": _FRAME, "seams": "inside"}
    )
    unknown = _SeamAdapter(root, None)
    silent = await unknown.create_structural_members(
        {**_SHS, "segments": _FRAME, "seams": {"toward": [0, 0, -1]}}
    )
    plain = await _SeamAdapter(root, {}).create_structural_members(
        {**_SHS, "segments": _FRAME}
    )

    assert "these are welded tubes: give seams" in none_asked.data["seams"]["warning"]
    assert seamless.data["seams"]["note"] == "the profile is seamless: no seam to hide"
    assert "says nothing of a seam" in silent.data["seams"]["note"]
    assert silent.data["seams"]["profile"] == {"seam": None}
    assert unknown.properties.values == {}  # nothing turned, nothing kept
    assert "seams" not in plain.data


@pytest.mark.asyncio
async def test_seams_on_a_2d_sketch_with_an_arc_keep_where_they_come(root: str) -> None:
    adapter = _SeamAdapter(root, ws.seam_properties("welded", 0.0, "any"))
    segments = (
        _Segment("Line1", (0, 0, 0), (1000, 0, 0)),
        _Segment("Arc1", (1000, 0, 0), (0, 0, 0), kind=1),
    )
    sketch = SimpleNamespace(GetSketchSegments=lambda: segments)
    adapter.currentModel.sketches.append(_Feature("Sketch1", "ProfileFeature", sketch))
    adapter.currentModel.weldment = True

    result = await adapter.create_structural_members(
        {**_SHS, "sketch": "Sketch1", "seams": "down"}
    )

    seams = result.data["seams"]
    assert seams["members"] == 0
    assert "2 member(s) follow arcs or a 2D sketch" in seams["warning"]


# --- check_seams on bodies read face by face ---


class _Solid:
    def __init__(self, name: str, built: _Body, half: tuple[float, float]) -> None:
        self.Name = name
        self.faces = _com_faces(built)
        self.box = built.box(*half)

    def GetBodyBox(self) -> tuple[float, ...]:
        return self.box

    def GetFaces(self) -> tuple[Any, ...]:
        return tuple(self.faces)


def _tube(name: str, start: tuple, axis: tuple, x: tuple, e: tuple) -> _Solid:
    y = o.cross(axis, x)
    return _Solid(name, _rhs(_Body(x, y, at_mm=start), 40, 40, 2, 4, e), (20, 20))


def _cut_list(folders: list[tuple[str, list[_Solid], str]]) -> _Feature:
    """The Solid Bodies folder with one cut-list folder per (name, bodies, Seam)."""

    def manager(seam: str) -> Any:
        def get6(name: str, _cached: bool, stored: Any, resolved: Any, *_r: Any) -> int:
            resolved.value = seam if name == "Seam" else ""
            return 2

        return SimpleNamespace(Get6=get6)

    subs = []
    for name, bodies, seam in folders:
        sub = _Feature(
            name, "CutListFolder", SimpleNamespace(GetBodies=lambda b=bodies: tuple(b))
        )
        sub.CustomPropertyManager = manager(seam)
        if subs:
            subs[-1].next_sub = sub
        subs.append(sub)
    return _Feature("Solid Bodies", "SolidBodyFolder", None, subs)


def _checked_part(adapter: _Adapter) -> dict[str, _Solid]:
    """A gate of four 40x2 tubes, its top rail's seam out; a tube built before seams, a seamless one, a plate."""
    m = ws.MARK_MM
    gate = [
        _tube("Gate[1]", (0, 0, 0), X, Y, (m, 0)),  # inside: +y
        _tube("Gate[2]", (1000, 0, 0), Y, (-1.0, 0.0, 0.0), (m, 0)),  # inside: -x
        _tube("Gate[3]", (1000, 1000, 0), (-1.0, 0.0, 0.0), Y, (m, 0)),  # out: +y
        _tube("Gate[4]", (0, 1000, 0), MINUS_Y, X, (m, 0)),  # inside: +x
    ]
    old = _tube("Old[1]", (0, 0, 500), X, Y, (0, 0))
    pipe = _tube("Pipe[1]", (0, 0, 900), X, Y, (0, 0))
    plate = _Body(at_mm=(2000, 0, 0))
    plate.length = 0.01
    for sign in (1.0, -1.0):
        plate.plane(sign, 0.0, 100, 100)
        plate.plane(0.0, sign, 100, 100)
    plate.ends(200 * 200)
    slab = _Solid("Plate[1]", plate, (100, 100))
    every = [*gate, old, pipe, slab]
    part = adapter.currentModel
    part.GetBodies2 = lambda _kind, _visible: tuple(every)
    face_of = [SimpleNamespace(GetBody=lambda b=b: b) for b in gate]
    member = SimpleNamespace(Name="Gate", GetFaces=lambda: tuple(face_of))
    part.FeatureByName = lambda name: member if name == "Gate" else None
    adapter.properties.values = {
        "Seams: Gate": "toward point [500, 500, 0]",
        "Seams: Gone": "toward [0, 1, 0]",
    }
    part.first = _cut_list(
        [
            ("40x40x2<1>", gate + [old], "welded"),
            ("57x3<1>", [pipe], "seamless"),
            ("Plate<1>", [slab], ""),
        ]
    )
    return {b.Name: b for b in every}


@pytest.mark.asyncio
async def test_the_check_finds_the_member_turned_the_wrong_way(root: str) -> None:
    adapter = _SeamAdapter(root, None)
    _checked_part(adapter)

    whole = await adapter.check_seams({})
    gate = await adapter.check_seams({"members": ["Gate"], "max_listed": 2})
    asked = await adapter.check_seams(
        {"members": ["Gate[3]"], "seams": {"toward": [0, 1, 0]}}
    )
    unknown = await adapter.check_seams({"members": ["Purlins"]})

    assert whole.is_success, whole.error
    data = whole.data
    assert (data["bodies"], data["checked_bodies"], data["tubes"], data["welded"]) == (
        7,
        7,
        6,
        5,
    )
    assert (data["hidden"], data["visible"], data["side"], data["no_side"]) == (
        3,
        1,
        0,
        0,
    )
    first = data["members"][0]
    assert (first["body"], first["verdict"], first["off_deg"]) == (
        "Gate[3]",
        "visible",
        180.0,
    )
    assert first["seam"] == [0.0, 1.0, 0.0] and first["asked"] == "kept on Gate"
    assert data["unmarked"] == {"count": 1, "bodies": ["Old[1]"]}
    assert (data["seamless"], data["plain"], data["unclear"]) == (1, 0, [])
    assert data["asked"] == {"Gate": "toward point [500, 500, 0]"}
    assert data["stale"] == ["Gone"] and data["clean"] is False
    assert gate.data["checked_bodies"] == 4 and len(gate.data["members"]) == 2
    assert asked.data["hidden"] == 1 and asked.data["clean"] is True
    assert "No structural member or body named 'Purlins'" in (unknown.error or "")


@pytest.mark.asyncio
async def test_the_check_needs_a_part(root: str) -> None:
    drawing = _SeamAdapter(root, None)
    drawing.doc_type = 3
    wrong = await drawing.check_seams({})
    assert "check_seams needs an open part" in (wrong.error or "")


def test_a_seam_is_read_only_off_one_body_along_the_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    along = wj.Body("A", None, (0.0, -0.02, -0.02, 1.0, 0.02, 0.02))
    across = wj.Body("B", None, (0.48, -0.5, -0.02, 0.52, 0.5, 0.02))
    readings = {
        "A": ws.BodySeam("A", "marked", axis=X, seam=Y),
        "B": ws.BodySeam("B", "marked", axis=Y, seam=X),
    }
    calls: list[str] = []

    def read_body(_adapter: Any, name: str, _body: Any, _box: Any) -> ws.BodySeam:
        calls.append(name)
        return readings[name]

    monkeypatch.setattr(ws, "read_body", read_body)
    read: dict[str, ws.BodySeam] = {}

    def lookup(axis: Any, bodies: list[Any]) -> Any:
        return weldments._seam_body_at(None, bodies, read, (0.5, 0.0, 0.0), axis)

    assert lookup(X, [along, across]) is readings["A"]
    assert lookup(Y, [along, across]) is readings["B"]
    assert lookup(Z, [along, across]) is None  # neither runs that way
    assert lookup(X, [along, along]) is None  # two bodies there: neither
    assert calls == ["A", "B"]  # each body read once
