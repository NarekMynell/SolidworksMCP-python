"""Tests for welded tubes' seams through the tools and the mock adapter.

A profile built with ``seam`` carries the seam's properties; members drawn
with it and ``seams`` turn each seam the way asked (the mock turns each
chain as one, by the live path's rule), and ``check_seams`` judges them.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from solidworks_mcp.tools.weldments import (
    CheckSeamsInput,
    CreateStructuralMembersInput,
    SeamTarget,
    register_weldment_tools,
    results_path,
)

#: A gate frame 1000 square in the xy plane.
_FRAME = [
    [0, 0, 0, 1000, 0, 0],
    [1000, 0, 0, 1000, 1000, 0],
    [1000, 1000, 0, 0, 1000, 0],
    [0, 1000, 0, 0, 0, 0],
]


async def _tools(mcp_server: Any, adapter: Any) -> dict[str, Any]:
    await register_weldment_tools(mcp_server, adapter, {})
    return {t.name: t.fn for t in await mcp_server.list_tools()}


def _line(a: list[float], b: list[float]) -> dict[str, Any]:
    return {"k": "line", "a": a, "b": b}


def _tube(path: str, **seam: Any) -> dict[str, Any]:
    """A 40x2 square tube with sharp corners."""
    outer = [[-20, -20], [20, -20], [20, 20], [-20, 20]]
    inner = [[-18, 18], [18, 18], [18, -18], [-18, -18]]
    return {
        "path": path,
        "outline": {
            "outer": [_line(outer[k], outer[(k + 1) % 4]) for k in range(4)],
            "holes": [[_line(inner[k], inner[(k + 1) % 4]) for k in range(4)]],
        },
        "properties": {"Description": "40x40x2"},
        **seam,
    }


def _bar(path: str, **seam: Any) -> dict[str, Any]:
    outer = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
    return {
        "path": path,
        "outline": {"outer": [_line(outer[k], outer[(k + 1) % 4]) for k in range(4)]},
        "properties": {"Description": "20"},
        **seam,
    }


async def _build(tools: dict[str, Any], tmp_path: Path, entries: list[Any]) -> Any:
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"profiles": entries}), encoding="utf-8")
    return await tools["build_weldment_profiles"](
        {"spec_file": str(spec), "root": str(tmp_path / "lib")}
    )


def test_seam_inputs_are_checked() -> None:
    for wrong in (
        {},
        {"toward": [0, 0, -1], "toward_point": [0, 0, 0]},
        {"toward": [0, 0, 0]},
        {"toward": [0, 0]},
        {"behind": [0, 0, 1]},
    ):
        with pytest.raises(ValidationError):
            SeamTarget(**wrong)
    member = {"size": "A", "profile_path": "p.sldlfp", "segments": [[0, 0, 0, 1, 0, 0]]}
    with pytest.raises(ValidationError):
        CreateStructuralMembersInput(**member, seams="up")
    inside = CreateStructuralMembersInput(**member, seams="inside")
    away = CreateStructuralMembersInput(
        **member, seams={"away_from_point": [500, 500, 3000]}
    )
    assert inside.seams == "inside"
    assert away.model_dump(exclude_none=True)["seams"] == {
        "away_from_point": [500.0, 500.0, 3000.0]
    }
    plain = CheckSeamsInput()
    assert (plain.seams, plain.members, plain.max_listed) == (None, None, 25)


@pytest.mark.asyncio
async def test_a_profiles_seam_is_written_from_its_spec(
    mcp_server: Any, mock_adapter: Any, tmp_path: Path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)

    reply = await _build(
        tools,
        tmp_path,
        [
            _tube("Opus/shs/40x2.sldlfp", seam="welded", seam_angle=-90),
            _tube("Opus/shs/40x2s.sldlfp", seam="seamless"),
            _tube("Opus/shs/40x2a.sldlfp", seam_angle=90),
            {
                **_tube("Opus/shs/40x2p.sldlfp", seam="welded"),
                "properties": {"Seam": "welded"},
            },
            _bar("Opus/bars/20.sldlfp", seam="welded"),
            _bar("Opus/bars/20s.sldlfp", seam="seamless"),
        ],
    )

    items = reply["profiles"]["items"]
    assert [i["status"] for i in items] == [
        "built",
        "built",
        "error",
        "error",
        "error",
        "built",
    ]
    assert "seam_angle is for a welded seam" in items[2]["error"]
    assert "properties Seam are written from seam" in items[3]["error"]
    assert "the outline has no hole" in items[4]["error"]
    rows = json.loads(
        Path(results_path(str(tmp_path / "spec.json"))).read_text(encoding="utf-8")
    )["profiles"]
    assert rows[0]["properties"] == {
        "Description": "40x40x2",
        "Seam": "welded",
        "Seam angle": "270",
        "Seam turns": "90",
    }
    assert rows[1]["properties"]["Seam"] == "seamless"
    assert "Seam angle" not in rows[1]["properties"]


@pytest.mark.asyncio
async def test_a_welded_frame_turned_inside_and_checked(
    mcp_server: Any, mock_adapter: Any, tmp_path: Path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await _build(tools, tmp_path, [_tube("Opus/shs/40x2.sldlfp", seam="welded")])
    profile = str(tmp_path / "lib" / "Opus" / "shs" / "40x2.sldlfp")
    await mock_adapter.create_part()
    member = {"profile_path": profile, "size": "40x2"}

    gate = await tools["create_structural_members"](
        {**member, "segments": _FRAME, "name": "Gate", "seams": "inside"}
    )
    first = await tools["check_seams"]()
    rail = await tools["create_structural_members"](
        {**member, "segments": [[0, 500, -800, 1000, 500, -800]], "name": "Rail"}
    )
    second = await tools["check_seams"]({"max_listed": 1})
    down = await tools["check_seams"]({"members": ["Rail"], "seams": "down"})
    unknown = await tools["check_seams"]({"members": ["Purlins"]})

    seams = gate["members"]["seams"]
    assert seams["asked"] == "toward point [500, 500, 0]"
    assert (seams["hidden"], seams["side"], seams["visible"]) == (4, 0, 0)
    assert "warning" not in gate
    assert first["seams"]["clean"] is True
    assert first["message"] == (
        "4 welded tube(s): 4 seam(s) hidden, 0 not on the side asked "
        "(0 on the far side), 0 with no side asked; clean"
    )
    assert first["seams"]["asked"] == {"Gate": "toward point [500, 500, 0]"}
    assert "these are welded tubes: give seams" in rail["warning"]
    assert second["seams"]["no_side"] == 1 and second["seams"]["clean"] is False
    assert [m["body"] for m in second["seams"]["members"]] == ["Rail[1]"]
    assert down["seams"]["checked_bodies"] == 1
    assert down["seams"]["asked"] == {"seams": "toward [0, -1, 0]"}
    assert "No structural member or body named 'Purlins'" in unknown["message"]


@pytest.mark.asyncio
async def test_seams_the_section_cannot_take_are_warned_of(
    mcp_server: Any, mock_adapter: Any, tmp_path: Path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await _build(tools, tmp_path, [_tube("Opus/shs/40x2.sldlfp", seam="welded")])
    await mock_adapter.create_part()

    post = await tools["create_structural_members"](
        {
            "profile_path": str(tmp_path / "lib" / "Opus" / "shs" / "40x2.sldlfp"),
            "size": "40x2",
            "segments": [[0, 0, 0, 0, 1000, 0]],
            "seams": "down",
        }
    )
    check = await tools["check_seams"]()

    assert post["members"]["seams"]["no_side"] == 1
    assert check["seams"]["no_side"] == 1 and check["seams"]["clean"] is False


@pytest.mark.asyncio
async def test_the_mock_turns_a_chain_as_one_as_solidworks_does(
    mcp_server: Any, mock_adapter: Any, tmp_path: Path
) -> None:
    """Bottom rail, post, top rail: one chain; down is inside for one rail only (as live)."""
    tools = await _tools(mcp_server, mock_adapter)
    await _build(tools, tmp_path, [_tube("Opus/shs/40x2.sldlfp", seam="welded")])
    await mock_adapter.create_part()
    member = {
        "profile_path": str(tmp_path / "lib" / "Opus" / "shs" / "40x2.sldlfp"),
        "size": "40x2",
        "segments": _FRAME[:3],
        "seams": "down",
    }

    u_frame = await tools["create_structural_members"]({**member, "name": "U"})
    again = await tools["create_structural_members"]({**member, "name": "U"})
    each = await tools["create_structural_members"](
        {**member, "name": "Each", "grouping": "each"}
    )

    seams = u_frame["members"]["seams"]
    assert (seams["side"], seams["no_side"], seams["hidden"]) == (2, 1, 0)
    assert again["members"]["seams"]["members"] == 3  # a name given twice
    assert (
        each["members"]["seams"]["hidden"],
        each["members"]["seams"]["no_side"],
    ) == (
        2,
        1,
    )


@pytest.mark.asyncio
async def test_seamless_and_unmarked_tubes_are_counted_as_live(
    mcp_server: Any, mock_adapter: Any, tmp_path: Path
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await _build(
        tools,
        tmp_path,
        [
            _tube("Opus/chs/pipe.sldlfp", seam="seamless"),
            _tube("Opus/shs/old.sldlfp"),
            _bar("Opus/bar/20.sldlfp"),
        ],
    )
    await mock_adapter.create_part()
    lib = tmp_path / "lib" / "Opus"
    for name, path in (("Pipe", "chs/pipe"), ("Old", "shs/old"), ("Bar", "bar/20")):
        await tools["create_structural_members"](
            {
                "profile_path": str(lib / f"{path}.sldlfp"),
                "size": name,
                "segments": [[0, 0, 0, 1000, 0, 0]],
                "name": name,
            }
        )

    check = await tools["check_seams"]()

    assert (check["seams"]["tubes"], check["seams"]["seamless"]) == (2, 1)
    assert (check["seams"]["plain"], check["seams"]["welded"]) == (1, 0)
    assert check["seams"]["clean"] is True


@pytest.mark.asyncio
async def test_seams_on_a_profile_without_one(
    mcp_server: Any, mock_adapter: Any
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_part()

    reply = await tools["create_structural_members"](
        {
            "standard": "BSI",
            "profile_type": "shs",
            "size": "RHS60x60x4",
            "segments": [[0, 0, 0, 1000, 0, 0]],
            "seams": {"toward": [0, 0, -1]},
        }
    )
    check = await tools["check_seams"]()

    assert reply["members"]["seams"]["profile"] == {"seam": None}
    assert "nothing was turned" in reply["members"]["seams"]["note"]
    assert (check["seams"]["tubes"], check["seams"]["welded"]) == (0, 0)


@pytest.mark.asyncio
async def test_a_part_that_keeps_seams_for_a_member_it_no_longer_has(
    mcp_server: Any, mock_adapter: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    real = mock_adapter.check_seams

    async def stale(params: dict[str, Any]) -> Any:
        result = await real(params)
        result.data["stale"] = ["Old frame"]
        return result

    await mock_adapter.create_part()
    monkeypatch.setattr(mock_adapter, "check_seams", stale)
    reply = await tools["check_seams"]()

    assert reply["warning"] == (
        "The part keeps seams for member features it no longer has: Old frame"
    )


@pytest.mark.asyncio
async def test_check_seams_needs_a_part_and_an_adapter_that_can(
    mcp_server: Any, mock_adapter: Any
) -> None:
    tools = await _tools(mcp_server, mock_adapter)
    await mock_adapter.create_assembly()
    wrong = await tools["check_seams"]()
    unable = await (await _tools(type(mcp_server)("x"), SimpleNamespace()))[
        "check_seams"
    ]()

    assert "check_seams needs an open part" in wrong["message"]
    assert unable["error_type"] == "not_supported"
