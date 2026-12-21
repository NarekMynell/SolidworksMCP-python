"""Tests for the weldment tools, through the mock adapter."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import ezdxf
import pytest

from solidworks_mcp.adapters.base import AdapterResult, AdapterResultStatus
from solidworks_mcp.adapters.solidworks.plate_dxfs import NO_CUT_LIST, OUT_OF_DATE
from solidworks_mcp.tools.weldments import (
    MAX_CUTS,
    MAX_PLATES,
    CheckJointsInput,
    CreateCutsInput,
    CreateEndCapsInput,
    CreatePlatesInput,
    CreateStructuralMembersInput,
    CreateTrimExtendInput,
    CreateVentHolesInput,
    ExportPlateDxfsInput,
    plate_listing,
    register_weldment_tools,
)


async def _tools(mcp_server: Any, adapter: Any) -> dict[str, Any]:
    await register_weldment_tools(mcp_server, adapter, {})
    return {t.name: t.fn for t in await mcp_server.list_tools()}


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"size": "IPE300", "segments": [[0, 0, 0, 1, 0, 0]]},
            "standard and profile_type",
        ),
        (
            {"size": "IPE300", "standard": "DIN", "profile_type": "ipe"},
            "segments, segments_file or sketch",
        ),
        (
            {
                "size": "IPE300",
                "standard": "DIN",
                "profile_type": "ipe",
                "sketch": "S",
                "segments": [[0, 0, 0, 1, 0, 0]],
            },
            "segments, segments_file or sketch",
        ),
        (
            {"size": "A", "profile_path": "p.sldlfp", "segments": [[0, 0, 0, 1, 0]]},
            "isn't six numbers",
        ),
        (
            {"size": "A", "profile_path": "p.sldlfp", "segments": [[1, 1, 1, 1, 1, 1]]},
            "no length",
        ),
        (
            {
                "size": "A",
                "profile_path": "p.sldlfp",
                "segments": [[0, 0, 0, 1, 0, 0]],
                "segment_names": ["Line1"],
            },
            "segment_names needs sketch",
        ),
    ],
)
def test_member_input_refusals(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CreateStructuralMembersInput(**kwargs)


@pytest.mark.asyncio
async def test_a_frame_from_the_library_to_the_cut_list(
    mcp_server, mock_adapter
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()

    found = await tools["list_weldment_profiles"]({"query": "HEB400"})
    standards = await tools["list_weldment_profiles"]()
    types = await tools["list_weldment_profiles"]({"standard": "din"})
    sizes = await tools["list_weldment_profiles"](
        {"standard": "DIN", "profile_type": "IPE"}
    )
    unknown = await tools["list_weldment_profiles"]({"standard": "XX"})
    no_type = await tools["list_weldment_profiles"](
        {"standard": "DIN", "profile_type": "w"}
    )
    lonely = await tools["list_weldment_profiles"]({"profile_type": "ipe"})
    columns = await tools["create_structural_members"](
        {
            "standard": "DIN",
            "profile_type": "hea",
            "size": "HE400B",
            "segments": [[0, 0, 0, 0, 12000, 0], [9000, 0, 0, 9000, 12000, 0]],
            "name": "Columns",
            "sketch_name": "Column axes",
        }
    )
    again = await tools["create_structural_members"](
        {
            "standard": "DIN",
            "profile_type": "hea",
            "size": "HE400B",
            "sketch": "Column axes",
            "grouping": "each",
        }
    )
    bad = await tools["create_structural_members"](
        {
            "standard": "DIN",
            "profile_type": "hea",
            "size": "HE999B",
            "segments": [[0, 0, 0, 1, 0, 0]],
        }
    )
    plain = await tools["get_cut_list"]()
    await mock_adapter.set_material("AISI 1020")
    steel = await tools["get_cut_list"]({"export_path": "C:/shop/cut.csv"})

    assert found["profiles"]["matches"][0]["size"] == "HE400B"
    assert found["message"] == "1 profile size(s) match 'HEB400'"
    assert standards["message"].endswith("weldment profile standard(s)")
    assert types["message"] == "2 profile type(s) in DIN"
    assert sizes["message"] == "3 size(s) of ipe"
    assert unknown["status"] == "error" and no_type["status"] == "error"
    assert lonely["error_type"] == "invalid_input"
    assert columns["message"] == "Added 2 HE400B member(s) as Columns"
    assert columns["members"]["sketch"] == "Column axes"
    assert (again["members"]["groups"], again["members"]["grouping"]) == (2, "each")
    assert "No size 'HE999B'" in bad["message"]
    assert "default density" in plain["warning"]
    items = steel["cut_list"]["items"]
    assert [(i["quantity"], i["length_mm"]) for i in items] == [(4, 12000.0)]
    assert steel["cut_list"]["total_mass_kg"] == pytest.approx(4 * 12 * 155.0)
    assert steel["cut_list"]["export_path"] == "C:/shop/cut.csv"
    assert "default density" not in steel.get("warning", "")


@pytest.mark.asyncio
async def test_weldment_tools_need_a_part(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)

    nothing = await tools["get_cut_list"]({})
    await mock_adapter.create_assembly()
    members = await tools["create_structural_members"](
        {
            "profile_path": "C:/p/own.sldlfp",
            "size": "A",
            "segments": [[0, 0, 0, 1, 0, 0]],
        }
    )
    cut = await tools["get_cut_list"]({"export_path": "cut.txt"})

    assert nothing["status"] == "error"
    assert "needs an open part" in members["message"]
    assert cut["status"] == "error"


@pytest.mark.asyncio
async def test_the_mock_cut_list_needs_members_and_a_csv_name(
    mcp_server, mock_adapter
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()

    empty = await tools["get_cut_list"]()
    own = await tools["create_structural_members"](
        {
            "profile_path": "C:/p/own.sldlfp",
            "size": "A",
            "segments": [[0, 0, 0, 500, 0, 0]],
            "grouping": "single",
        }
    )
    missing = await tools["create_structural_members"](
        {"standard": "DIN", "profile_type": "ipe", "size": "IPE100", "sketch": "Nope"}
    )
    no_standard = await tools["create_structural_members"](
        {
            "standard": "XX",
            "profile_type": "ipe",
            "size": "IPE100",
            "segments": [[0, 0, 0, 1, 0, 0]],
        }
    )
    no_type = await tools["create_structural_members"](
        {
            "standard": "DIN",
            "profile_type": "w",
            "size": "IPE100",
            "segments": [[0, 0, 0, 1, 0, 0]],
        }
    )
    csv_only = await tools["get_cut_list"]({"export_path": "cut.txt"})

    assert "not a weldment" in empty["message"]
    assert own["members"]["profile"]["standard"] == "custom"
    assert "No sketch named 'Nope'" in missing["message"]
    assert "No weldment profile standard" in no_standard["message"]
    assert "No profile type" in no_type["message"]
    assert "must end in .csv" in csv_only["message"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"members": [], "boundary": ["Beams"]}, "at least 1 item"),
        (
            {"members": ["A", "B"], "boundary": ["C"], "corner_type": "miter"},
            "a miter corner joins one member to one boundary member",
        ),
        ({"members": ["A"], "boundary": ["C"], "weld_gap_mm": -1}, "greater than"),
    ],
)
def test_trim_input_refusals(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CreateTrimExtendInput(**kwargs)


@pytest.mark.asyncio
async def test_joists_trimmed_to_beams_shorten_in_the_cut_list(
    mcp_server, mock_adapter
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    for name, size, segments in (
        ("Beams", "IPE300", [[0, 0, z, 6000, 0, z] for z in (0, 4000)]),
        ("Joists", "IPE200", [[x, 0, 0, x, 0, 4000] for x in (1000, 2000)]),
    ):
        await tools["create_structural_members"](
            {
                "standard": "DIN",
                "profile_type": "ipe",
                "size": size,
                "segments": segments,
                "name": name,
            }
        )

    trimmed = await tools["create_trim_extend"](
        {"members": ["Joists"], "boundary": ["Beams"], "cut": "coped", "weld_gap_mm": 5}
    )
    unknown = await tools["create_trim_extend"](
        {"members": ["Purlins"], "boundary": ["Beams"]}
    )
    both = await tools["create_trim_extend"](
        {"members": ["Joists"], "boundary": ["Joists"]}
    )
    corner = await tools["create_trim_extend"](
        {"members": ["Joists"], "boundary": ["Beams[1]"], "corner_type": "butt1"}
    )
    cut = await tools["get_cut_list"]()

    assert trimmed["message"] == (
        "Trimmed 2 member body(ies) to 2 boundary body(ies) as Trim/Extend1"
    )
    assert [m["now"] for m in trimmed["trim"]["members"]] == [
        "Trim/Extend1[1]",
        "Trim/Extend1[2]",
    ]
    assert "warning" not in trimmed
    assert "No structural member or body named 'Purlins'" in unknown["message"]
    assert "can't be both trimmed and the boundary" in both["message"]
    assert "A butt1 corner joins two members" in corner["message"]
    lengths = {i["description"]: i["length_mm"] for i in cut["cut_list"]["items"]}
    assert lengths == {"IPE300": 6000.0, "IPE200": 3995.0}


@pytest.mark.asyncio
async def test_a_trim_warning_is_passed_on(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def partly(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "feature": "Trim/Extend1",
                "members": [{"name": "J[2]", "now": "J[2]", "changed": False}],
                "boundary": ["B[1]"],
                "unchanged": ["J[2]"],
                "warning": "1 member(s) didn't change: J[2]",
            },
        )

    monkeypatch.setattr(mock_adapter, "create_trim_extend", partly)
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_trim_extend"](
        {"members": ["J[2]"], "boundary": ["B[1]"]}
    )

    assert reply["warning"] == "1 member(s) didn't change: J[2]"
    assert "warning" not in reply["trim"]


_FRAME = {"standard": "DIN", "profile_type": "ipe", "size": "IPE200"}


@pytest.mark.asyncio
async def test_segments_from_a_file(mcp_server, mock_adapter, tmp_path) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    listed = tmp_path / "chords.json"
    listed.write_text(
        "[[0, 0, 0, 0, 3000, 0], [1000, 0, 0, 1000, 3000, 0]]", encoding="utf-8"
    )
    wrapped = tmp_path / "braces.json"
    wrapped.write_text('{"segments": [[0, 0, 0, 1000, 1000, 0]]}', encoding="utf-8")
    texts = {
        "not_json": "[[0, 0,",
        "empty": "[]",
        "short": "[[0, 0, 0, 1]]",
        "zero": "[[1, 1, 1, 1, 1, 1]]",
        "words": '[[0, 0, 0, "a", 0, 0]]',
        "many": "[" + ",".join(["[0,0,0,1,0,0]"] * 2001) + "]",
    }
    paths = {"missing": str(tmp_path / "nope.json")}
    for name, text in texts.items():
        path = tmp_path / f"{name}.json"
        path.write_text(text, encoding="utf-8")
        paths[name] = str(path)

    chords = await tools["create_structural_members"](
        {**_FRAME, "segments_file": str(listed)}
    )
    braces = await tools["create_structural_members"](
        {**_FRAME, "segments_file": str(wrapped)}
    )
    errors = {
        name: await tools["create_structural_members"](
            {**_FRAME, "segments_file": path}
        )
        for name, path in paths.items()
    }

    assert chords["members"]["segments"] == 2 and braces["members"]["segments"] == 1
    assert "doesn't exist" in errors["missing"]["message"]
    assert "isn't readable JSON" in errors["not_json"]["message"]
    assert "must hold a list" in errors["empty"]["message"]
    assert "isn't six numbers" in errors["short"]["message"]
    assert "has no length" in errors["zero"]["message"]
    assert "isn't a number" in errors["words"]["message"]
    assert "split it" in errors["many"]["message"]
    assert all(e["error_type"] == "invalid_input" for e in errors.values())


@pytest.mark.parametrize(
    ("model", "kwargs", "message"),
    [
        (CreateEndCapsInput, {}, "give ends"),
        (CreateEndCapsInput, {"ends": [[0, 0, 0]], "open_ends": True}, "give ends"),
        (CreateEndCapsInput, {"ends": [[0, 0]]}, r"end 0 isn't \[x, y, z\]"),
        (CreateEndCapsInput, {"open_ends": True, "thickness_mm": 0}, "greater than 0"),
        (CheckJointsInput, {"contact_mm": 0}, "greater than 0"),
        (CheckJointsInput, {"max_listed": 0}, "greater than or equal to 1"),
    ],
)
def test_joint_and_cap_input_refusals(
    model: Any, kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        model(**kwargs)


@pytest.mark.asyncio
async def test_a_portal_frame_checked_trimmed_and_capped(
    mcp_server, mock_adapter
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {
            **_FRAME,
            "name": "Posts",
            "grouping": "each",
            "corner_treatment": "none",
            "segments": [[0, 0, 0, 0, 3000, 0], [6000, 0, 0, 6000, 3000, 0]],
        }
    )
    await tools["create_structural_members"](
        {**_FRAME, "name": "Beam", "segments": [[0, 3000, 0, 6000, 3000, 0]]}
    )
    await tools["create_structural_members"](
        {**_FRAME, "name": "Stray", "segments": [[0, 0, 9000, 1000, 0, 9000]]}
    )

    raw = await tools["check_joints"]()
    posts_only = await tools["check_joints"]({"members": ["Posts"]})
    unknown = await tools["check_joints"]({"members": ["Purlins"]})
    await tools["create_trim_extend"]({"members": ["Posts"], "boundary": ["Beam"]})
    trimmed = await tools["check_joints"]({"max_listed": 1})
    capped = await tools["create_end_caps"](
        {"open_ends": True, "thickness_mm": 6, "name": "Caps"}
    )
    missed = await tools["create_end_caps"]({"ends": [[50000, 0, 0]]})
    done = await tools["check_joints"]()
    none_left = await tools["create_end_caps"]({"open_ends": True})
    at_point = await tools["create_end_caps"]({"ends": [[1000, 0, 9000]]})

    assert raw["joints"]["overlaps"]["count"] == 2  # each post runs into the beam's end
    assert raw["joints"]["loose"] == ["Stray[1]"] and raw["joints"]["groups"] == 2
    assert raw["message"].startswith(
        "2 overlapping pair(s), 4 open end(s), 1 loose body(ies)"
    )
    assert posts_only["joints"]["checked_bodies"] == 2
    assert "No structural member or body named 'Purlins'" in unknown["message"]
    assert trimmed["joints"]["overlaps"]["count"] == 0
    assert len(trimmed["joints"]["open_ends"]["ends"]) == 1
    assert (
        capped["message"] == "Capped 4 end(s) as Caps"
        and capped["caps"]["placement"] == "inward"
    )
    assert "No member end within 20 mm" in missed["message"]
    assert done["joints"]["open_ends"]["count"] == 0
    assert "No open member end to cap" in none_left["message"]
    assert at_point["caps"]["caps"] == 1


@pytest.mark.asyncio
async def test_joint_tools_need_a_part_with_bodies(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    empty = await tools["check_joints"]()
    await mock_adapter.create_assembly()
    joints = await tools["check_joints"]()
    caps = await tools["create_end_caps"]({"open_ends": True})

    assert "no bodies to check" in empty["message"]
    assert "check_joints needs an open part" in joints["message"]
    assert "create_end_caps needs an open part" in caps["message"]


@pytest.mark.asyncio
async def test_closed_holes_and_an_unchecked_hole_check_are_said(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {**_FRAME, "segments": [[0, 0, 0, 0, 1000, 0]]}
    )
    real = mock_adapter.check_joints
    holes: dict[str, Any] = {}

    async def with_holes(params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        result = await real(params)
        data = {
            **(result.data or {}),
            "holes": holes,
            "clean": not holes.get("closed_count"),
        }
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)

    monkeypatch.setattr(mock_adapter, "check_joints", with_holes)
    holes.update(checked=True, near_steel=24, closed_count=24, closed=[{"body": "Tie"}])
    closed = await tools["check_joints"]()
    holes.clear()
    holes.update(checked=False, reason="RuntimeError: no answer")
    unchecked = await tools["check_joints"]()

    assert closed["message"] == (
        "0 overlapping pair(s), 2 open end(s), 0 loose body(ies), 24 closed hole(s) in 1 of 1 bodies"
    )
    assert "warning" not in closed
    assert unchecked["message"].endswith("in 1 of 1 bodies; clean")
    assert unchecked["warning"] == "The holes were not checked: RuntimeError: no answer"


@pytest.mark.asyncio
async def test_a_refused_cut_is_classified_with_what_to_do(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()

    async def refused(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="Error in create_cuts: 24 of the 24 hole(s) would not be clear, so nothing was cut. ...",
        )

    monkeypatch.setattr(mock_adapter, "create_cuts", refused)
    reply = await tools["create_cuts"](
        {
            "cuts": [
                {
                    "name": "Drains",
                    "origin": [0, 0, 0],
                    "normal": [0, 1, 0],
                    "depth": 5,
                    "holes": [{"diameter": 10, "positions": [[0, 16]]}],
                }
            ]
        }
    )

    assert reply["status"] == "error"
    assert reply["error_type"] == "hole_not_clear"
    assert "gauge line, clear of the root radius" in reply["hint"]


@pytest.mark.asyncio
async def test_a_one_member_part_is_never_loose(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {**_FRAME, "segments": [[0, 0, 0, 0, 1000, 0]]}
    )

    result = await tools["check_joints"]()

    assert result["joints"]["loose"] == [] and result["joints"]["clean"] is True
    assert result["message"].endswith("; clean")


@pytest.mark.asyncio
async def test_an_end_cap_warning_is_passed_on(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def fewer(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "feature": "End cap1",
                "caps": 1,
                "warning": "2 end(s) selected but 1 cap body(ies) made",
            },
        )

    monkeypatch.setattr(mock_adapter, "create_end_caps", fewer)
    tools = await _tools(mcp_server, mock_adapter)

    reply = await tools["create_end_caps"]({"open_ends": True})

    assert reply["warning"].startswith("2 end(s) selected")
    assert "warning" not in reply["caps"]


_PLATE = {
    "name": "Base plate",
    "mark": "BP-1",
    "thickness": 15,
    "width": 250,
    "height": 250,
    "origin": [0, 0, 0],
    "normal": [0, -1, 0],
    "holes": [{"diameter": 22, "positions": [[-85, -85], [85, 85]]}],
}


@pytest.mark.parametrize(
    ("plate", "message"),
    [
        (
            {**_PLATE, "outline": [[0, 0], [10, 0], [0, 10]]},
            "outline, or width and height",
        ),
        (
            {k: v for k, v in _PLATE.items() if k != "height"},
            "outline, or width and height",
        ),
        (
            {
                **_PLATE,
                "width": None,
                "height": None,
                "outline": [[0, 0], [10, 0, 1], [0, 10]],
            },
            "each outline corner is",
        ),
        (
            {**_PLATE, "holes": [{"diameter": 22, "positions": [[0, 0, 0]]}]},
            "each hole position is",
        ),
        (
            {**_PLATE, "holes": [{"diameter": 22, "positions": [[200, 0]]}]},
            "outside the plate",
        ),
        ({**_PLATE, "normal": [0, 0, 0]}, "normal has no length"),
        ({**_PLATE, "colour": "red"}, "Extra inputs"),
    ],
)
def test_plate_input_refusals(plate: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CreatePlatesInput(plates=[plate])


def test_plates_or_a_file_not_both() -> None:
    with pytest.raises(ValueError, match="plates or plates_file"):
        CreatePlatesInput()
    with pytest.raises(ValueError, match="plates or plates_file"):
        CreatePlatesInput(plates=[_PLATE], plates_file="p.json")


@pytest.mark.asyncio
async def test_plates_with_holes_then_their_dxfs(
    mcp_server, mock_adapter, tmp_path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    second = {**_PLATE, "mark": "BP-2", "origin": [4000, 0, 0]}
    cap = {
        **_PLATE,
        "mark": "CP-1",
        "name": "Cap",
        "origin": [0, 3040, 0],
        "normal": [0, 1, 0],
        "holes": [],
    }
    gusset = {
        "name": "Gusset",
        "mark": "GP-1",
        "thickness": 10,
        "outline": [[-100, -60], [100, -60], [100, 60], [-60, 60]],
        "origin": [2000, 1500, 0],
        "normal": [1, 1, 0],
    }
    made = await tools["create_plates"]({"plates": [_PLATE, second, cap, gusset]})
    assert made["status"] == "success", made
    assert made["message"] == "Added 4 plate(s), 4 hole(s)"
    data = made["plates"]
    assert [p["plane"] for p in data["plates"]] == [
        "Top Plane",
        "Top Plane",
        "Plates Y+3040",
        "GP-1 Gusset plane",
    ]
    assert data["planes_made"] == 2
    assert data["folder"]["folder"] == "Plates"

    unsaved = await tools["export_plate_dxfs"]({"output_dir": str(tmp_path)})
    assert unsaved["status"] == "error"
    assert "never been saved" in unsaved["message"]

    # A part on disk: the same plates, opened from its file.
    await mock_adapter.open_model(str(tmp_path / "frame.sldprt"))
    await tools["create_plates"]({"plates": [_PLATE, second, cap, gusset]})
    dxfs = await tools["export_plate_dxfs"](
        {"output_dir": str(tmp_path / "dxf"), "prefix": "J1_"}
    )
    assert dxfs["status"] == "success", dxfs
    names = sorted(p.name for p in (tmp_path / "dxf").iterdir())
    assert names == [
        "J1_BP-1_t15_x2.dxf",
        "J1_CP-1_t15_x1.dxf",
        "J1_GP-1_t10_x1.dxf",
        "J1_plates.csv",
    ]
    assert dxfs["message"] == "Wrote 3 plate DXF(s), 4 plate(s) to cut"
    assert "warning" not in dxfs
    # Each file is the plate itself, as the real export writes it: R12, the
    # holes cut as circles before the outline.
    base = next(f for f in dxfs["dxfs"]["files"] if f["mark"] == "BP-1")
    assert (base["quantity"], base["holes"], base["layers"]) == (2, 2, ["0"])
    doc = ezdxf.readfile(base["file"])
    assert doc.dxfversion == "AC1009"
    assert [e.dxftype() for e in doc.modelspace()] == ["CIRCLE", "CIRCLE", "POLYLINE"]

    # One more base plate: the re-export takes away the DXF it replaced.
    await tools["create_plates"]({"plates": [_PLATE]})
    again = await tools["export_plate_dxfs"](
        {"output_dir": str(tmp_path / "dxf"), "prefix": "J1_"}
    )
    assert again["message"] == (
        "Wrote 3 plate DXF(s), 5 plate(s) to cut; removed 1 DXF(s) the last export left"
    )
    assert [Path(p).name for p in again["dxfs"]["removed"]] == ["J1_BP-1_t15_x2.dxf"]
    assert sorted(p.name for p in (tmp_path / "dxf").iterdir()) == [
        "J1_BP-1_t15_x3.dxf",
        "J1_CP-1_t15_x1.dxf",
        "J1_GP-1_t10_x1.dxf",
        "J1_plates.csv",
    ]


@pytest.mark.asyncio
async def test_the_plate_export_warns_of_what_it_left(
    mcp_server, mock_adapter, monkeypatch, tmp_path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    listing = tmp_path / "plates.csv"

    async def leftovers(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        listing.write_text("part,file\n", encoding="utf-8")
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "files": [],
                "skipped": [{"item": "Cut-List-Item9", "reason": "not a flat plate"}],
                "csv": str(listing),
                "removed": [],
                "kept_stale": [str(tmp_path / "PL-1_t6.35_x2.dxf")],
                "listing_was": "frame.SLDPRT",
            },
        )

    monkeypatch.setattr(mock_adapter, "export_plate_dxfs", leftovers)
    reply = await tools["export_plate_dxfs"]({"output_dir": str(tmp_path)})
    assert reply["status"] == "success", reply
    assert reply["message"] == "Wrote 0 plate DXF(s), 0 plate(s) to cut"
    assert reply["written_this_run"] is True
    assert reply["warning"] == (
        "1 cut-list item(s) not exported; see skipped for why; "
        "1 DXF(s) of the last export could not be removed (open in another "
        "program?); see kept_stale; the list named frame.SLDPRT's plates and now "
        "names this part's; their DXFs are left: give each part its own prefix"
    )


@pytest.mark.asyncio
async def test_the_plate_export_passes_bend_lines_and_warns_of_a_cut_list_left_behind(
    mcp_server, mock_adapter, monkeypatch, tmp_path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    asked: list[dict[str, Any]] = []
    grouped: dict[str, Any] = {}

    async def export(params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        asked.append(params)
        listing = Path(params["output_dir"]) / "plates.csv"
        listing.write_text("file,part\n", encoding="utf-8")
        data: dict[str, Any] = {
            "files": [],
            "skipped": [],
            "csv": str(listing),
            "removed": [],
        }
        if grouped:
            data["grouped_by_shape"] = dict(grouped)
        return AdapterResult(status=AdapterResultStatus.SUCCESS, data=data)

    monkeypatch.setattr(mock_adapter, "export_plate_dxfs", export)
    laser = await tools["export_plate_dxfs"](
        {"output_dir": str(tmp_path), "bend_lines": False}
    )
    assert asked[-1]["bend_lines"] is False and "warning" not in laser
    grouped.update(why=OUT_OF_DATE, bodies=["T-2 hole", "Boss-Extrude3"], items=["I1"])
    stale = await tools["export_plate_dxfs"]({"output_dir": str(tmp_path)})
    assert asked[-1]["bend_lines"] is True
    assert stale["warning"].startswith(
        "the cut list isn't up to date (2 body(ies) in no item or in one whose "
        "bodies now differ): they were grouped by their shape"
    )
    grouped.update(why=NO_CUT_LIST)
    plain = await tools["export_plate_dxfs"]({"output_dir": str(tmp_path)})
    assert "warning" not in plain


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            {"output_dir": "C:/dxf", "prefix": "J1_"},
            os.path.join("C:/dxf", "J1_plates.csv"),
        ),
        (
            ExportPlateDxfsInput(output_dir="C:/dxf"),
            os.path.join("C:/dxf", "plates.csv"),
        ),
        ({"prefix": "J1_"}, None),
    ],
)
async def test_the_plate_list_is_the_file_written_this_run_is_about(
    given: Any, expected: str | None
) -> None:
    assert await plate_listing(given) == expected


@pytest.mark.asyncio
async def test_plates_from_a_file(mcp_server, mock_adapter, tmp_path) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    good = tmp_path / "plates.json"
    good.write_text(json.dumps({"plates": [_PLATE]}), encoding="utf-8")
    made = await tools["create_plates"]({"plates_file": str(good), "define": "none"})
    assert made["status"] == "success", made
    assert made["plates"]["plates"][0]["definition"] == "not checked"

    cases = {
        "missing.json": (None, "doesn't exist"),
        "broken.json": ("{", "isn't readable JSON"),
        "shape.json": ('{"plates": 3}', "must hold a list of plates"),
        "many.json": (json.dumps([_PLATE] * (MAX_PLATES + 1)), "split it"),
        "entry.json": (
            json.dumps([_PLATE, {**_PLATE, "thickness": -1}]),
            "entry 1 thickness",
        ),
    }
    for name, (text, message) in cases.items():
        path = tmp_path / name
        if text is not None:
            path.write_text(text, encoding="utf-8")
        reply = await tools["create_plates"]({"plates_file": str(path)})
        assert reply["status"] == "error", name
        assert message in reply["message"], (name, reply["message"])


@pytest.mark.asyncio
async def test_a_plate_the_adapter_refuses_is_an_error(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def refuse(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.ERROR, error="SolidWorks refused to extrude BP-1"
        )

    monkeypatch.setattr(mock_adapter, "create_plates", refuse)
    tools = await _tools(mcp_server, mock_adapter)
    reply = await tools["create_plates"]({"plates": [_PLATE]})
    assert reply["status"] == "error"
    assert "refused to extrude" in reply["message"]


@pytest.mark.asyncio
async def test_a_plate_left_loose_is_flagged(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def loose(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "plates": [
                    {
                        "name": "BP-1 Base plate",
                        "holes": 4,
                        "definition": "under defined",
                    }
                ]
            },
        )

    monkeypatch.setattr(mock_adapter, "create_plates", loose)
    tools = await _tools(mcp_server, mock_adapter)
    reply = await tools["create_plates"]({"plates": [_PLATE]})
    assert reply["warning"] == "Not fully defined: BP-1 Base plate"


#: A joist end: a cope through the top flange and two holes in the web below.
_CUT = {
    "name": "FJ-1 end cope",
    "origin": [2000, 2920, 0],
    "normal": [0, 0, 1],
    "outline": [[-80, 0], [10, 0], [10, 90], [-80, 90]],
    "holes": [{"diameter": 18, "positions": [[-40, -40], [-40, -95]]}],
    "depth": 120,
}


@pytest.mark.parametrize(
    ("cut", "message"),
    [
        ({**_CUT, "width": 40}, "not both"),
        ({**_CUT, "outline": None, "width": 40}, "width and height together"),
        ({**_CUT, "outline": [[0, 0], [10, 0, 1], [0, 10]]}, "each outline corner is"),
        ({**_CUT, "outline": None, "holes": []}, "give an outline"),
        (
            {**_CUT, "holes": [{"diameter": 18, "positions": [[-40, 40]]}]},
            "inside the outline",
        ),
        ({**_CUT, "depth": 0}, "greater than 0"),
        ({**_CUT, "normal": [0, 0, 0]}, "normal has no length"),
        ({**_CUT, "colour": "red"}, "Extra inputs"),
    ],
    ids=[
        "outline and width",
        "width alone",
        "bad corner",
        "nothing to cut",
        "hole inside",
        "no depth",
        "no normal",
        "unknown field",
    ],
)
def test_cut_input_refusals(cut: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CreateCutsInput(cuts=[cut])


def test_cuts_or_a_file_not_both() -> None:
    with pytest.raises(ValueError, match="cuts or cuts_file"):
        CreateCutsInput()
    with pytest.raises(ValueError, match="cuts or cuts_file"):
        CreateCutsInput(cuts=[_CUT], cuts_file="c.json")


@pytest.mark.asyncio
async def test_copes_and_holes_in_one_call(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    flange = {
        "name": "MB-1 flange holes",
        "origin": [0, 2760, 0],
        "normal": [0, 1, 0],
        "holes": [{"diameter": 18, "positions": [[-45, -35], [45, 35]]}],
        "depth": 40,
    }

    made = await tools["create_cuts"]({"cuts": [_CUT, flange]})

    assert made["status"] == "success", made
    assert made["message"] == "Made 2 cut(s), 4 hole(s)"
    data = made["cuts"]
    assert [c["plane"] for c in data["cuts"]] == ["Front Plane", "Cuts Y+2760"]
    assert data["planes_made"] == 1
    assert data["folder"]["folder"] == "Cuts"
    assert data["cuts"][0]["bodies"] is None  # the mock has no solids to cut
    tree = (await mock_adapter.check_feature_tree({})).data
    assert tree["not_fully_defined"] == []


@pytest.mark.asyncio
async def test_cuts_from_a_file(mcp_server, mock_adapter, tmp_path) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    good = tmp_path / "cuts.json"
    good.write_text(json.dumps({"cuts": [_CUT]}), encoding="utf-8")
    made = await tools["create_cuts"]({"cuts_file": str(good), "define": "none"})
    assert made["status"] == "success", made
    assert made["cuts"]["cuts"][0]["definition"] == "not checked"

    cases = {
        "many.json": (json.dumps([_CUT] * (MAX_CUTS + 1)), "split it"),
        "entry.json": (json.dumps([_CUT, {**_CUT, "depth": -1}]), "entry 1 depth"),
        "shape.json": ('{"cuts": 3}', "must hold a list of cuts"),
    }
    for name, (text, message) in cases.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        reply = await tools["create_cuts"]({"cuts_file": str(path)})
        assert reply["status"] == "error", name
        assert message in reply["message"], (name, reply["message"])


@pytest.mark.asyncio
async def test_a_cut_through_bodies_says_how_many_and_flags_a_loose_sketch(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def cut(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS,
            data={
                "cuts": [
                    {
                        "name": "FJ-1 end cope",
                        "holes": 2,
                        "bodies": ["IPE160 joist", "FP-1 fin plate"],
                        "definition": "under defined",
                    }
                ]
            },
        )

    monkeypatch.setattr(mock_adapter, "create_cuts", cut)
    tools = await _tools(mcp_server, mock_adapter)
    reply = await tools["create_cuts"]({"cuts": [_CUT]})
    assert reply["message"] == "Made 1 cut(s), 2 hole(s), through 2 body(ies)"
    assert reply["warning"] == "Not fully defined: FJ-1 end cope"


@pytest.mark.asyncio
async def test_a_cut_the_adapter_refuses_is_an_error(
    mcp_server, mock_adapter, monkeypatch
) -> None:
    async def refuse(_params: dict[str, Any]) -> AdapterResult[dict[str, Any]]:
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error="SolidWorks made no cut for FJ-1 end cope: no steel within 120 mm",
        )

    monkeypatch.setattr(mock_adapter, "create_cuts", refuse)
    tools = await _tools(mcp_server, mock_adapter)
    reply = await tools["create_cuts"]({"cuts": [_CUT]})
    assert reply["status"] == "error"
    assert "no steel within 120 mm" in reply["message"]


@pytest.mark.asyncio
async def test_cuts_need_a_part(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_assembly()
    assert (await tools["create_cuts"]({"cuts": [_CUT]}))["status"] == "error"


@pytest.mark.asyncio
async def test_a_mock_cut_the_checks_refuse_is_an_error(mock_adapter) -> None:
    await mock_adapter.create_part()
    result = await mock_adapter.create_cuts(
        {"cuts": [{"name": "empty", "origin": [0, 0, 0], "normal": [0, 0, 1]}]}
    )
    assert "give an outline" in str(result.error)


@pytest.mark.asyncio
async def test_plates_need_a_part(mcp_server, mock_adapter, tmp_path) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_assembly()
    assert (await tools["create_plates"]({"plates": [_PLATE]}))["status"] == "error"
    assert (await tools["export_plate_dxfs"]({"output_dir": str(tmp_path)}))[
        "status"
    ] == "error"


@pytest.mark.asyncio
async def test_vent_holes_in_hollow_members_only(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {
            "standard": "BSI",
            "profile_type": "shs",
            "size": "RHS100x100x5",
            "segments": [[0, 0, 0, 0, 3000, 0]],
            "name": "Posts",
        }
    )
    await tools["create_structural_members"](
        {
            "standard": "DIN",
            "profile_type": "ipe",
            "size": "IPE200",
            "segments": [[0, 3000, 0, 4000, 3000, 0]],
            "name": "Beam",
        }
    )
    reply = await tools["create_vent_holes"](
        {"members": ["Posts", "Beam"], "diameter": 14}
    )
    assert reply["status"] == "success", reply
    assert [h["kind"] for h in reply["vents"]["holes"]] == ["vent", "drain"]
    assert reply["vents"]["skipped"][0]["member"] == "Beam[1]"
    assert reply["warning"].startswith("1 member(s) skipped")
    assert reply["vents"]["folder"]["folder"] == "Vent holes"
    missing = await tools["create_vent_holes"]({"members": ["Ghost"], "diameter": 14})
    assert missing["status"] == "error"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"members": [], "diameter": 12}, "at least 1"),
        ({"members": ["Posts"], "diameter": 0}, "greater than 0"),
        ({"members": ["Posts"], "diameter": 12, "hang": [0, 1]}, "at least 3"),
    ],
)
def test_vent_input_refusals(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CreateVentHolesInput(**kwargs)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"members": ["F"]}, "along, around or mirror, one of them"),
        (
            {
                "members": ["F"],
                "along": {"direction": [1, 0, 0], "spacing": 100, "count": 3},
                "mirror": {"plane": "Front"},
            },
            "along, around or mirror, one of them",
        ),
        (
            {
                "members": ["F"],
                "around": {"axis": [0, 1, 0], "count": 4},
                "along2": {"direction": [1, 0, 0], "spacing": 100, "count": 3},
            },
            "along2 needs along",
        ),
        (
            {"members": ["F"], "around": {"axis": [0, 1, 0], "count": 4}, "skip": [2]},
            "skip works with along only",
        ),
        (
            {
                "members": ["F"],
                "along": {"direction": [1, 0, 0], "spacing": 100, "count": 3},
                "skip": [1],
            },
            "can't be skipped",
        ),
        (
            {
                "members": ["F"],
                "along": {"direction": [1, 0, 0], "spacing": 100, "count": 3},
                "skip": [4],
            },
            "outside the pattern",
        ),
        (
            {
                "members": ["F"],
                "along": {"direction": [1, 0, 0], "spacing": 100, "count": 3},
                "along2": {"direction": [0, 0, 1], "spacing": 100, "count": 2},
                "skip": [2],
            },
            "needs 2 number",
        ),
        (
            {
                "members": ["F"],
                "along": {"direction": [0, 0, 0], "spacing": 100, "count": 3},
            },
            "direction has no length",
        ),
        (
            {"members": ["F"], "mirror": {"point": [0, 0, 0]}},
            "give plane, or point and normal",
        ),
    ],
)
def test_pattern_input_refusals(kwargs: dict[str, Any], message: str) -> None:
    from solidworks_mcp.tools.weldments import PatternMembersInput

    with pytest.raises(ValueError, match=message):
        PatternMembersInput(**kwargs)


@pytest.mark.asyncio
async def test_one_baluster_copied_with_a_gate_gap(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {
            "standard": "BSI",
            "profile_type": "shs",
            "size": "RHS60x60x4",
            "segments": [[100, 100, 0, 100, 1000, 0]],
            "name": "Baluster",
            "folder": "Railing",
        }
    )

    made = await tools["pattern_members"](
        {
            "members": ["Baluster"],
            "along": {"direction": [1, 0, 0], "spacing": 120, "count": 25},
            "skip": [10, 11],
            "name": "Balusters",
            "folder": "Railing",
        }
    )

    assert made["status"] == "success", made
    data = made["pattern"]
    assert (data["kind"], data["instances"], data["bodies_added"]) == ("linear", 23, 22)
    assert data["folder"]["folder"] == "Railing"
    cut = await tools["get_cut_list"]({})
    assert cut["cut_list"]["pieces"] == 23


@pytest.mark.asyncio
async def test_patterns_around_and_mirrored_and_unknown_names(
    mcp_server, mock_adapter
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {
            "standard": "BSI",
            "profile_type": "shs",
            "size": "RHS60x60x4",
            "segments": [[0, 0, 0, 0, 0, 800]],
            "name": "Spoke",
        }
    )
    around = await tools["pattern_members"](
        {"members": ["Spoke"], "around": {"axis": [0, 1, 0], "count": 6}}
    )
    assert around["pattern"]["bodies_added"] == 5
    assert around["pattern"]["feature"] == "Spoke pattern"
    mirror = await tools["pattern_members"](
        {"members": ["Spoke"], "mirror": {"plane": "Right"}, "name": "Other hand"}
    )
    assert mirror["pattern"]["kind"] == "mirror"
    assert mirror["pattern"]["bodies_added"] == 1
    missing = await tools["pattern_members"](
        {"members": ["Nothing"], "mirror": {"plane": "Right"}}
    )
    assert missing["status"] == "error"
    assert "Nothing" in missing["message"]


@pytest.mark.asyncio
async def test_welds_on_every_joint_with_their_length(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()
    await tools["create_structural_members"](
        {
            "standard": "BSI",
            "profile_type": "shs",
            "size": "RHS60x60x4",
            "segments": [[0, 0, 0, 0, 1000, 0], [0, 1000, 0, 1000, 1000, 0]],
            "name": "Frame",
            "grouping": "each",
        }
    )

    made = await tools["create_weld_beads"]({"throat_mm": 4})

    assert made["status"] == "success", made
    assert made["welds"]["beads"] == 1
    assert made["welds"]["leg_mm"] == 5.7
    assert made["message"] == "1 weld bead(s), throat a4, 400 mm; 400.0 mm in the part"
    assert "warning" not in made


@pytest.mark.asyncio
async def test_welds_need_a_throat(mcp_server, mock_adapter) -> None:
    tools = await _tools(mcp_server, mock_adapter)

    refused = await tools["create_weld_beads"]({"throat_mm": 0})

    assert refused["status"] == "error"
