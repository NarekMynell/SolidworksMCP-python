"""export_glb: a GLB of the active document, or of an open one, read back for its header and geometry."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter, mock_glb
from solidworks_mcp.tools.export import (
    ExportGlbInput,
    _primitive_triangles,
    register_export_tools,
)


def _ok(data: Any = None) -> SimpleNamespace:
    return SimpleNamespace(is_success=True, data=data, error=None, execution_time=0.2)


def _error(message: str) -> SimpleNamespace:
    return SimpleNamespace(
        is_success=False, data=None, error=message, execution_time=0.1, refused=False
    )


class _Adapter:
    """Open documents, activation and export, each call recorded."""

    def __init__(
        self, documents: list[dict[str, Any]], *, content: bytes | None = None
    ):
        self.documents = documents
        self.content = mock_glb() if content is None else content
        self.calls: list[tuple[str, str]] = []
        self.listing: SimpleNamespace | None = None
        self.export_result: SimpleNamespace | None = None
        self.refuse_activation: set[str] = set()

    async def list_open_documents(self) -> SimpleNamespace:
        self.calls.append(("list", ""))
        return self.listing or _ok([dict(d) for d in self.documents])

    async def activate_document(self, title_or_path: str) -> SimpleNamespace:
        self.calls.append(("activate", title_or_path))
        if title_or_path in self.refuse_activation:
            return _error("ActivateDoc3 refused")
        return _ok({"activated": title_or_path})

    async def export_file(self, file_path: str, format_type: str) -> SimpleNamespace:
        self.calls.append((f"export {format_type}", file_path))
        if self.export_result is not None:
            return self.export_result
        if self.content:
            Path(file_path).write_bytes(self.content)
        return _ok()


PART = {
    "title": "bracket.SLDPRT",
    "path": "C:\\work\\bracket.SLDPRT",
    "type": "Part",
    "is_active": True,
}
ASSEMBLY = {
    "title": "frame.SLDASM",
    "path": "C:\\work\\frame.SLDASM",
    "type": "Assembly",
    "is_active": False,
}


async def _export(adapter: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    mcp = FastMCP("glb")
    await register_export_tools(mcp, adapter, {})
    return (
        await mcp.call_tool("export_glb", {"input_data": arguments})
    ).structured_content


@pytest.mark.asyncio
async def test_the_active_document_is_written_into_a_new_folder(tmp_path: Path) -> None:
    adapter = _Adapter([PART])
    target = tmp_path / "out" / "deep" / "bracket.glb"

    reply = await _export(adapter, {"file_path": str(target)})

    assert reply["status"] == "success", reply
    assert reply["export"] == {
        "file_path": str(target),
        "format": "GLB",
        "size_bytes": len(mock_glb()),
        "glb_version": 2,
        "meshes": 1,
        "triangles": 1,
        "model": "bracket.SLDPRT",
        "reactivated": None,
    }
    assert target.read_bytes() == mock_glb()
    assert [c[0] for c in adapter.calls] == ["list", "export glb"]


@pytest.mark.asyncio
async def test_an_open_document_is_made_active_then_the_one_before_is_again(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART, ASSEMBLY])
    target = tmp_path / "frame.glb"

    reply = await _export(
        adapter, {"file_path": str(target), "model_path": "C:\\work\\frame.SLDASM"}
    )

    assert reply["status"] == "success", reply
    assert reply["export"]["model"] == "frame.SLDASM"
    assert reply["export"]["reactivated"] == "bracket.SLDPRT"
    assert adapter.calls == [
        ("list", ""),
        ("activate", "C:\\work\\frame.SLDASM"),
        ("export glb", str(target)),
        ("activate", "C:\\work\\bracket.SLDPRT"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["bracket.SLDPRT", "c:\\WORK\\bracket.sldprt"])
async def test_naming_the_active_document_switches_nothing(
    tmp_path: Path, name: str
) -> None:
    adapter = _Adapter([PART, ASSEMBLY])

    reply = await _export(
        adapter, {"file_path": str(tmp_path / "b.glb"), "model_path": name}
    )

    assert reply["export"]["model"] == "bracket.SLDPRT"
    assert [c[0] for c in adapter.calls] == ["list", "export glb"]


@pytest.mark.asyncio
async def test_with_nothing_active_the_named_one_is_made_active_and_left(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([{**PART, "is_active": False}, ASSEMBLY])

    reply = await _export(
        adapter, {"file_path": str(tmp_path / "f.glb"), "model_path": "frame.SLDASM"}
    )

    assert reply["export"]["reactivated"] is None
    assert [c[0] for c in adapter.calls] == ["list", "activate", "export glb"]


@pytest.mark.asyncio
async def test_a_document_that_is_not_open_or_is_a_drawing_is_refused(
    tmp_path: Path,
) -> None:
    drawing = {**ASSEMBLY, "title": "frame.SLDDRW", "path": "", "type": "Drawing"}
    adapter = _Adapter([PART, drawing])

    missing = await _export(
        adapter, {"file_path": str(tmp_path / "x.glb"), "model_path": "gone.SLDPRT"}
    )
    sheet = await _export(
        adapter, {"file_path": str(tmp_path / "x.glb"), "model_path": "frame.SLDDRW"}
    )

    assert missing["status"] == "error"
    assert missing["message"] == (
        "No open document matches 'gone.SLDPRT'. Open: bracket.SLDPRT, frame.SLDDRW"
    )
    assert sheet["error_type"] == "wrong_document_type"
    assert "frame.SLDDRW is a drawing" in sheet["message"]
    assert not any(c[0] in {"activate", "export glb"} for c in adapter.calls)


@pytest.mark.asyncio
async def test_a_failed_export_still_makes_the_one_before_active_again(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART, ASSEMBLY])
    adapter.export_result = _error("SaveAs3 returned False and no file produced")

    reply = await _export(
        adapter, {"file_path": str(tmp_path / "f.glb"), "model_path": "frame.SLDASM"}
    )

    assert reply["status"] == "error"
    assert reply["message"].startswith("Failed to export GLB: SaveAs3 returned False")
    assert adapter.calls[-1] == ("activate", "C:\\work\\bracket.SLDPRT")


@pytest.mark.asyncio
async def test_the_export_stands_when_the_one_before_cannot_be_made_active_again(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART, ASSEMBLY])
    adapter.refuse_activation = {"C:\\work\\bracket.SLDPRT"}

    reply = await _export(
        adapter, {"file_path": str(tmp_path / "f.glb"), "model_path": "frame.SLDASM"}
    )

    assert reply["status"] == "success"
    assert reply["export"]["reactivated"] is None
    assert reply["warning"] == (
        "bracket.SLDPRT, active before the export, could not be made active again: "
        "ActivateDoc3 refused"
    )


@pytest.mark.asyncio
async def test_a_failed_activation_or_listing_stops_before_the_export(
    tmp_path: Path,
) -> None:
    refusing = _Adapter([PART, ASSEMBLY])
    refusing.refuse_activation = {"frame.SLDASM"}
    blind = _Adapter([PART])
    blind.listing = _error("Not connected to SolidWorks")

    refused = await _export(
        refusing, {"file_path": str(tmp_path / "f.glb"), "model_path": "frame.SLDASM"}
    )
    unlisted = await _export(
        blind, {"file_path": str(tmp_path / "f.glb"), "model_path": "frame.SLDASM"}
    )

    assert refused["message"] == (
        "Failed to make frame.SLDASM active for the export: ActivateDoc3 refused"
    )
    assert unlisted["error_type"] == "solidworks_unavailable"
    assert not any(c[0] == "export glb" for c in refusing.calls + blind.calls)


@pytest.mark.asyncio
async def test_without_a_listing_the_active_document_is_still_exported(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART])
    adapter.listing = _error("list_open_documents is not implemented by this adapter")

    reply = await _export(adapter, {"file_path": str(tmp_path / "a.glb")})

    assert reply["status"] == "success"
    assert reply["export"]["model"] is None


def _glb(version: int = 2, extra: int = 0) -> bytes:
    body = mock_glb()[12:]
    return struct.pack("<4sII", b"glTF", version, 12 + len(body) + extra) + body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "there is no file at"),
        (b"solid mock\n", "is not a GLB file: it has no glTF header"),
        (_glb(version=1), "is not a valid GLB 2.0 file: version 1"),
        (_glb(extra=4), "header length"),
    ],
)
async def test_a_missing_or_foreign_file_is_an_error(
    tmp_path: Path, content: bytes, message: str
) -> None:
    adapter = _Adapter([PART], content=content)

    reply = await _export(adapter, {"file_path": str(tmp_path / "a.glb")})

    assert reply["status"] == "error"
    assert message in reply["message"]


@pytest.mark.parametrize(
    ("path", "problem"),
    [
        ("exports/part.glb", "is not absolute"),
        ("C:\\exports\\part.stl", "export_glb writes .glb files, not .stl"),
        ("C:\\exports\\part", "not a path without one"),
    ],
)
def test_only_an_absolute_glb_path_is_taken(path: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        ExportGlbInput(file_path=path)
    assert ExportGlbInput(file_path="C:\\exports\\Part.GLB").file_path.endswith(".GLB")


@pytest.mark.asyncio
async def test_a_wrong_path_is_refused_and_nothing_runs(tmp_path: Path) -> None:
    """Over MCP the client's arguments are refused by FastMCP; called directly, by the boundary."""
    from fastmcp.exceptions import ValidationError

    adapter = _Adapter([PART])
    mcp = FastMCP("glb")
    await register_export_tools(mcp, adapter, {})
    wrong = {"file_path": str(tmp_path / "part.step")}

    with pytest.raises(
        ValidationError, match="export_glb writes .glb files, not .step"
    ):
        await mcp.call_tool("export_glb", {"input_data": wrong})
    tool = next(t.fn for t in await mcp.list_tools() if t.name == "export_glb")
    direct = await tool(wrong)

    assert direct["error_type"] == "invalid_input"
    assert "export_glb writes .glb files, not .step" in direct["message"]
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_the_mock_adapter_exports_a_glb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_wait(_seconds: float) -> None:
        return None

    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    monkeypatch.setattr("solidworks_mcp.adapters.mock_adapter.asyncio.sleep", no_wait)

    reply = await _export(adapter, {"file_path": str(tmp_path / "mock" / "part.glb")})

    assert reply["status"] == "success", reply
    assert reply["export"]["size_bytes"] == len(mock_glb())
    assert reply["export"]["glb_version"] == 2
    assert (reply["export"]["meshes"], reply["export"]["triangles"]) == (1, 1)


def _assembly_glb(
    *meshes: list[dict[str, Any]], accessors: list[Any] | None = None
) -> bytes:
    """A GLB of an assembly: one node per mesh, each mesh with the primitives given."""
    document = json.dumps(
        {
            "asset": {"version": "2.0", "generator": "SOLIDWORKSGLTF"},
            "scene": 0,
            "scenes": [{"nodes": list(range(len(meshes)))}],
            "nodes": [{"mesh": i, "name": f"part-{i + 1}"} for i in range(len(meshes))],
            "meshes": [{"primitives": primitives} for primitives in meshes],
            "accessors": accessors if accessors is not None else [{"count": 36}],
            "buffers": [{"byteLength": 0}],
        }
    ).encode("utf-8")
    document += b" " * (-len(document) % 4)
    binary = struct.pack("<I4s", 0, b"BIN\x00")
    return (
        struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(document) + len(binary))
        + struct.pack("<I4s", len(document), b"JSON")
        + document
        + binary
    )


TRIANGLES = [{"attributes": {"POSITION": 0}, "mode": 4}]


@pytest.mark.asyncio
async def test_a_glb_without_a_triangle_is_removed_and_the_export_fails(
    tmp_path: Path,
) -> None:
    """SolidWorks' GLB of an assembly after a forced rebuild in a hidden SolidWorks:
    every component's mesh there, none with a primitive (Test4, 2026-12-01)."""
    adapter = _Adapter(
        [{**ASSEMBLY, "is_active": True}], content=_assembly_glb([], [], [])
    )
    target = tmp_path / "frame.glb"

    reply = await _export(adapter, {"file_path": str(target)})

    assert reply["status"] == "error"
    assert reply["error_type"] == "export_without_geometry"
    assert reply["message"] == (
        "SolidWorks wrote a GLB without geometry of frame.SLDASM (3 mesh(es), no "
        "triangle), so the file was removed"
    )
    assert "list_bodies" in reply["hint"]
    assert not target.exists()


@pytest.mark.asyncio
async def test_an_empty_glb_says_when_the_view_could_not_be_drawn_first(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([{**ASSEMBLY, "is_active": True}], content=_assembly_glb([], []))
    adapter.export_result = None

    async def export_file(file_path: str, format_type: str) -> SimpleNamespace:
        Path(file_path).write_bytes(adapter.content)
        return _ok({"view_rendered": "no"})

    adapter.export_file = export_file  # type: ignore[method-assign]

    reply = await _export(adapter, {"file_path": str(tmp_path / "frame.glb")})

    assert reply["error_type"] == "export_without_geometry"
    assert reply["message"].endswith(
        "so the file was removed; its view could not be drawn first"
    )
    assert "open the document in a window" in reply["hint"]


@pytest.mark.asyncio
async def test_meshes_without_a_triangle_beside_others_are_named_in_a_warning(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART], content=_assembly_glb(TRIANGLES, [], TRIANGLES))

    reply = await _export(adapter, {"file_path": str(tmp_path / "a.glb")})

    assert reply["status"] == "success", reply
    assert (reply["export"]["meshes"], reply["export"]["triangles"]) == (3, 24)
    assert reply["warning"] == (
        "1 of 3 meshes have no triangle: those parts or components show no body"
    )
    assert "3 mesh(es), 24 triangles" in reply["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chunk", "message"),
    [
        (b"", "no JSON chunk"),
        (struct.pack("<I4s", 4, b"BIN\x00") + b"\x00" * 4, "no JSON chunk"),
        (struct.pack("<I4s", 400, b"JSON") + b"{}  ", "no JSON chunk"),
        (struct.pack("<I4s", 4, b"JSON") + b"{oh ", "its JSON chunk doesn't parse"),
        (struct.pack("<I4s", 4, b"JSON") + b"[1] ", "its JSON isn't an object"),
    ],
)
async def test_a_glb_whose_json_chunk_cannot_be_read_is_an_error(
    tmp_path: Path, chunk: bytes, message: str
) -> None:
    content = struct.pack("<4sII", b"glTF", 2, 12 + len(chunk)) + chunk
    adapter = _Adapter([PART], content=content)

    reply = await _export(adapter, {"file_path": str(tmp_path / "a.glb")})

    assert reply["status"] == "error"
    assert message in reply["message"]


@pytest.mark.parametrize(
    ("primitive", "accessors", "triangles"),
    [
        ({"attributes": {"POSITION": 0}}, [{"count": 9}], 3),  # TRIANGLES by default
        (
            {"attributes": {"POSITION": 0}, "indices": 1},
            [{"count": 4}, {"count": 6}],
            2,
        ),
        ({"attributes": {"POSITION": 0}, "mode": 5}, [{"count": 5}], 3),  # a strip
        (
            {"attributes": {"POSITION": 0}, "mode": 6},
            [{"count": 2}],
            0,
        ),  # a fan too short
        ({"attributes": {"POSITION": 0}, "mode": 1}, [{"count": 8}], 0),  # lines
        ({"attributes": {"POSITION": 3}}, [{"count": 9}], 0),  # no such accessor
        ({"attributes": {}}, [{"count": 9}], 0),
        ({"attributes": {"POSITION": 0}}, [{"count": -3}], 0),
        ({"attributes": {"POSITION": 0}}, ["not an accessor"], 0),
        ("not a primitive", [{"count": 9}], 0),
    ],
)
def test_the_triangles_a_primitive_draws(
    primitive: Any, accessors: list[Any], triangles: int
) -> None:
    assert _primitive_triangles(primitive, accessors) == triangles
