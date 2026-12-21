"""flat_pattern: export_flat_pattern reads a blank as export_web_model does and writes its DXF."""

from __future__ import annotations

import io
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import ezdxf
import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks import flat_pattern as fp
from solidworks_mcp.adapters.solidworks import plate_outline as po
from solidworks_mcp.adapters.solidworks import web_model as wm
from solidworks_mcp.exceptions import InputRefused

#: The L bracket's blank with a Ø10 hole, as SolidWorks' flat pattern gives it.
L_BLANK = [
    (0.0, 0.0, 0.0),
    (100.0, 0.0, 0.0),
    (100.0, 78.7124, 0.0),
    (0.0, 78.7124, 0.0),
]
HOLE = [(35.0, 30.0, 1.0), (25.0, 30.0, 1.0)]
BEND = po.BendLine((0.0, 58.3562), (100.0, 58.3562), True, 90.0, 2.0)


class Adapter(fp.SolidWorksFlatPatternMixin):
    """The mixin with what it asks of the PyWin32 adapter."""

    def __init__(self, model: Any) -> None:
        self.currentModel = model
        self.swApp = None

    def _attempt(self, operation: Any, default: Any = None) -> Any:
        try:
            return operation()
        except Exception:
            return default

    def _get_attr_or_call(self, obj: Any, name: str) -> Any:
        value = getattr(obj, name)
        return value() if callable(value) else value

    def _handle_com_operation(self, name: str, operation: Any) -> AdapterResult[Any]:
        try:  # as PyWin32Adapter._handle_com_operation reports a failure
            return AdapterResult(status=AdapterResultStatus.SUCCESS, data=operation())
        except Exception as error:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=f"Error in {name}: {error}",
                refused=isinstance(error, InputRefused),
            )


def _body(name: str, sheet_metal: bool = True) -> SimpleNamespace:
    return SimpleNamespace(Name=name, IsSheetMetal=lambda: sheet_metal)


def _part(*bodies: Any, kind: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        GetType=lambda: kind,
        GetTitle=lambda: "bracket.SLDPRT",
        ConfigurationManager=SimpleNamespace(
            ActiveConfiguration=SimpleNamespace(Name="Default")
        ),
        GetBodies2=lambda _kind, _visible: list(bodies),
    )


class Blanks:
    """``web_model.read_blanks`` replaced: what it was asked, and what it answers."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
        self.asked: list[tuple[Any, str, list[str]]] = []

        def read_blanks(
            adapter: Any, model: Any, configuration: str, names: list[str]
        ) -> dict[str, Any]:
            self.asked.append((model, configuration, list(names)))
            return dict.fromkeys(names, answer)

        monkeypatch.setattr(wm, "read_blanks", read_blanks)


def _blank(bends: list[po.BendLine] | None = None) -> wm.Blank:
    return wm.Blank(
        L_BLANK, [HOLE], False, 0.002, [BEND] if bends is None else bends, 0.1
    )


def _dxf(path: Path) -> Any:
    return ezdxf.read(io.StringIO(path.read_text(encoding="ascii"), newline=None))


# ---- a sheet-metal part --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_sheet_metal_part_s_blank_is_written_with_its_bend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = _part(_body("Bracket1"))
    blanks = Blanks(monkeypatch, _blank())
    target = tmp_path / "out" / "bracket.dxf"

    result = await Adapter(model).export_flat_pattern({"file_path": str(target)})

    assert result.is_success, result.error
    assert blanks.asked == [(model, "Default", ["Bracket1"])]
    data = result.data
    assert (data["file_path"], data["size_bytes"]) == (
        str(target),
        target.stat().st_size,
    )
    assert (data["body"], data["configuration"], data["source"]) == (
        "Bracket1",
        "Default",
        "flat_pattern",
    )
    assert (data["thickness_mm"], data["size_mm"], data["area_mm2"]) == (
        2.0,
        [100.0, 78.712],
        round(7871.24 - 25.0 * 3.141592653589793, 2),
    )
    assert (data["outline_mm"], data["holes"], data["holes_mm"]) == (
        357.425,
        1,
        31.416,
    )
    # Its pose is the canonical one (as export_web_model's manifest): seen from
    # the side the hole's place picks, the flange bends toward the viewer.
    assert data["bends"] == [
        {"length": 100.0, "angle": 90.0, "radius": 2.0, "direction": "up"}
    ]
    assert data["layers"] == ["0", "BEND_UP", "BEND_NOTES"] and not data["approx"]
    assert "component" not in data and "face_area_mm2" not in data
    doc = _dxf(target)
    kinds = sorted((e.dxf.layer, e.dxftype()) for e in doc.modelspace())
    assert kinds == [
        ("0", "CIRCLE"),
        ("0", "POLYLINE"),
        ("BEND_NOTES", "TEXT"),
        ("BEND_UP", "LINE"),
    ]
    assert not os.path.exists(f"{target}.partial")


@pytest.mark.asyncio
async def test_a_laser_s_file_leaves_the_bend_lines_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Blanks(monkeypatch, _blank())
    target = tmp_path / "laser.dxf"

    result = await Adapter(_part(_body("Bracket1"))).export_flat_pattern(
        {"file_path": str(target), "bend_lines": False}
    )

    assert result.data["layers"] == ["0"] and len(result.data["bends"]) == 1
    assert {e.dxf.layer for e in _dxf(target).modelspace()} == {"0"}


@pytest.mark.asyncio
async def test_a_blank_that_can_t_be_read_writes_nothing_and_says_why(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Blanks(monkeypatch, "it has no flat pattern")
    target = tmp_path / "x.dxf"

    result = await Adapter(_part(_body("Bracket1"))).export_flat_pattern(
        {"file_path": str(target)}
    )

    assert result.error == (
        "Error in export_flat_pattern: The blank of Bracket1 can't be read: it "
        "has no flat pattern"
    )
    assert not result.refused and not target.exists()


# ---- a flat plate --------------------------------------------------------------


class Plate:
    """``web_model.read_body`` and ``read_flat_plate`` replaced for a plain body."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
        self.triangles: list[bool] = []

        def read_body(
            adapter: Any, body: Any, surfaces: bool, triangles: bool = True
        ) -> Any:
            self.triangles.append(triangles)
            return [], [], ["faces of " + body.Name]

        monkeypatch.setattr(wm, "read_body", read_body)
        monkeypatch.setattr(wm, "read_flat_plate", lambda adapter, body, faces: answer)


@pytest.mark.asyncio
async def test_a_flat_plate_gives_its_largest_face(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plate = Plate(
        monkeypatch, wm.FlatPlate(L_BLANK, [HOLE], False, 0.008, True, 0.0078711)
    )

    result = await Adapter(
        _part(_body("Plate", sheet_metal=False))
    ).export_flat_pattern({"file_path": str(tmp_path / "plate.dxf")})

    assert plate.triangles == [False]  # no tessellation: only the faces' surfaces
    assert (result.data["source"], result.data["thickness_mm"]) == ("face", 8.0)
    assert (result.data["face_area_mm2"], result.data["bends"]) == (7871.1, [])
    assert result.data["layers"] == ["0"]


@pytest.mark.asyncio
async def test_a_body_that_is_no_plate_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Plate(monkeypatch, "not a flat plate: 30.0 mm deep across its largest flat face")

    result = await Adapter(
        _part(_body("Block", sheet_metal=False))
    ).export_flat_pattern({"file_path": str(tmp_path / "block.dxf")})

    assert result.refused and result.error == (
        "Error in export_flat_pattern: Block is neither sheet metal nor a flat plate "
        "(not a flat plate: 30.0 mm deep across its largest flat face), so it has "
        "no blank to cut."
    )


def test_a_part_s_blanks_are_read_together_its_sheet_metal_from_one_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """export_plate_dxfs reads many bodies at once: every sheet-metal body's
    blank from one copy of the part, each other body's largest face."""
    blanks = Blanks(monkeypatch, _blank())
    faces = {
        "Plate": wm.FlatPlate(L_BLANK, [HOLE], False, 0.008, True, 0.0078711),
        "Block": "not a flat plate: 30.0 mm deep across its largest flat face",
    }
    monkeypatch.setattr(
        wm, "read_body", lambda adapter, body, surfaces, triangles=True: ([], [], [])
    )
    monkeypatch.setattr(
        wm, "read_flat_plate", lambda adapter, body, read: faces[body.Name]
    )
    model = _part()
    bodies = [
        ("Bracket1", _body("Bracket1")),
        ("Plate", _body("Plate", sheet_metal=False)),
        ("Bracket2", _body("Bracket2")),
        ("Block", _body("Block", sheet_metal=False)),
    ]

    found = fp.read_blanks_of(Adapter(model), model, "Default", bodies)

    assert blanks.asked == [(model, "Default", ["Bracket1", "Bracket2"])]
    assert [found[n].source for n in ("Bracket1", "Bracket2", "Plate")] == [  # type: ignore[union-attr]
        "flat_pattern",
        "flat_pattern",
        "face",
    ]
    assert found["Block"] == fp.Unread(False, faces["Block"])  # type: ignore[comparison-overlap]


def test_a_sheet_metal_body_whose_blank_can_t_be_read_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Blanks(monkeypatch, "Flat-Pattern2 made no flat body")
    model = _part()
    found = fp.read_blanks_of(Adapter(model), model, "", [("Sheet", _body("Sheet"))])
    assert found == {"Sheet": fp.Unread(True, "Flat-Pattern2 made no flat body")}


# ---- which body ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_part_of_several_bodies_takes_the_one_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blanks = Blanks(monkeypatch, _blank())
    model = _part(_body("Body1"), _body("Body2"))
    adapter = Adapter(model)
    path = str(tmp_path / "x.dxf")

    several = await adapter.export_flat_pattern({"file_path": path})
    unknown = await adapter.export_flat_pattern({"file_path": path, "body": "Body9"})
    named = await adapter.export_flat_pattern({"file_path": path, "body": " Body2 "})

    assert several.refused and several.error.endswith(
        "bracket.SLDPRT has 2 solid bodies (Body1, Body2): name one with body. Each "
        "blank is a file of its own."
    )
    assert unknown.refused and unknown.error.endswith(
        "No body named 'Body9' in bracket.SLDPRT; its bodies: Body1, Body2."
    )
    assert named.data["body"] == "Body2" and blanks.asked[-1][2] == ["Body2"]


@pytest.mark.asyncio
async def test_a_part_without_a_body_has_no_blank(tmp_path: Path) -> None:
    result = await Adapter(_part()).export_flat_pattern(
        {"file_path": str(tmp_path / "x.dxf")}
    )
    assert result.refused
    assert result.error.endswith(
        "bracket.SLDPRT shows no solid body, so no file was written."
    )


# ---- a component of the active assembly -----------------------------------------


def _component(name: str, document: Any = None, **overrides: Any) -> SimpleNamespace:
    values = {
        "Name2": name,
        "IsSuppressed": lambda: False,
        "GetModelDoc2": lambda: document,
        "ReferencedConfiguration": "Flat",
        "GetBodies2": lambda _kind: [_body("Bracket1")],
    }
    return SimpleNamespace(**{**values, **overrides})


def _assembly(*components: Any) -> SimpleNamespace:
    return SimpleNamespace(
        GetType=lambda: 2, GetComponents=lambda _top: list(components)
    )


@pytest.fixture
def components(monkeypatch: pytest.MonkeyPatch) -> None:
    """Components are plain objects here: no dispatch to wrap them in."""
    monkeypatch.setattr(fp, "_wrap_component", lambda adapter, raw: raw)


@pytest.mark.asyncio
@pytest.mark.usefixtures("components")
async def test_a_component_is_read_from_its_part_in_the_assembly_s_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    document = _part(_body("Bracket1"))
    blanks = Blanks(monkeypatch, _blank())
    assembly = _assembly(
        _component("frame-1"), _component("frame-1/bracket-1", document)
    )

    result = await Adapter(assembly).export_flat_pattern(
        {"file_path": str(tmp_path / "x.dxf"), "component": "frame-1/bracket-1"}
    )

    assert result.is_success, result.error
    assert blanks.asked == [(document, "Flat", ["Bracket1"])]
    assert (result.data["component"], result.data["configuration"]) == (
        "frame-1/bracket-1",
        "Flat",
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("components")
@pytest.mark.parametrize(
    ("component", "why"),
    [
        (
            _component("bracket-1", _part(), IsSuppressed=lambda: True),
            "Component bracket-1 is suppressed: unsuppress it to export its blank.",
        ),
        (
            _component("bracket-1", None),
            "Component bracket-1 is lightweight, so its part isn't loaded: resolve "
            "it, then export its blank.",
        ),
        (
            _component("bracket-1", _part(kind=2)),
            "Component bracket-1 is an assembly: name one of its parts, as "
            "bracket-1/<part>-1.",
        ),
    ],
)
async def test_a_component_without_a_part_to_read_is_refused(
    tmp_path: Path, component: Any, why: str
) -> None:
    result = await Adapter(_assembly(component)).export_flat_pattern(
        {"file_path": str(tmp_path / "x.dxf"), "component": "bracket-1"}
    )
    assert result.refused and result.error == f"Error in export_flat_pattern: {why}"


@pytest.mark.asyncio
@pytest.mark.usefixtures("components")
async def test_a_component_not_there_is_not_found_and_the_names_are_listed(
    tmp_path: Path,
) -> None:
    assembly = _assembly(*(_component(f"part-{n}") for n in range(1, 26)))

    result = await Adapter(assembly).export_flat_pattern(
        {"file_path": str(tmp_path / "x.dxf"), "component": "bracket-1"}
    )

    assert not result.refused
    assert "Component not found: bracket-1. The assembly holds: part-1, part-2," in (
        result.error
    )
    assert result.error.endswith("part-20 and 5 more.")


# ---- what is refused before anything is read -----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "params", "error"),
    [
        (None, {"file_path": "x.dxf"}, "No active model"),
        (_part(), {"file_path": "x.dwg"}, "file_path must end in .dxf"),
        (
            _part(),
            {"file_path": "x.dxf", "component": "bracket-1"},
            "export_flat_pattern needs an active assembly document when component "
            "is given (the active document is a part).",
        ),
        (
            _assembly(),
            {"file_path": "x.dxf"},
            "export_flat_pattern needs an active part document, or an assembly with "
            "component (the active document is an assembly).",
        ),
        (
            SimpleNamespace(GetType=lambda: 3),
            {"file_path": "x.dxf", "component": " "},
            "export_flat_pattern needs an active part document, or an assembly with "
            "component (the active document is a drawing).",
        ),
    ],
)
async def test_what_can_t_be_exported_is_refused_first(
    model: Any, params: dict[str, Any], error: str
) -> None:
    result = await Adapter(model).export_flat_pattern(params)
    assert result.error == error


# ---- the file, written whole or not at all ----------------------------------------


def test_a_file_that_can_t_be_put_in_place_leaves_no_partial_behind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "locked.dxf"

    def locked(*_args: Any) -> None:
        raise PermissionError("open in another program")

    monkeypatch.setattr(fp.os, "replace", locked)
    with pytest.raises(PermissionError):
        fp.write_file(str(target), b"0\r\nEOF\r\n")
    assert list(tmp_path.iterdir()) == []


def test_the_sample_blank_is_the_web_model_s_bracket() -> None:
    data, summary = fp.sample_flat_pattern()
    laser, plain = fp.sample_flat_pattern(bend_lines=False)

    assert fp.sample_flat_pattern()[0] == data  # deterministic
    assert (summary["body"], summary["size_mm"], summary["outline_mm"]) == (
        "Bracket1",
        [100.0, 78.712],
        357.425,
    )
    assert summary["bends"] == [
        {"length": 100.0, "angle": 90.0, "radius": 2.0, "direction": "down"}
    ]
    assert b"BEND_DOWN" in data and b"BEND" not in laser and plain["layers"] == ["0"]
