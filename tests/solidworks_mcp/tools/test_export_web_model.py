"""export_web_model: the web model of the active or a named document, read back and summarised."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.adapters.solidworks.glb_writer import Node, glb_bytes
from solidworks_mcp.adapters.solidworks.web_model import sample_web_model
from solidworks_mcp.tools.export import ExportWebModelInput, register_export_tools


def _ok(data: Any = None) -> SimpleNamespace:
    return SimpleNamespace(is_success=True, data=data, error=None, execution_time=0.2)


class _Adapter:
    """Open documents, activation and the web model's export, each call recorded."""

    def __init__(self, documents: list[dict[str, Any]], content: bytes | None = None):
        self.documents = documents
        self.content, self.summary = sample_web_model()
        if content is not None:
            self.content = content
        self.calls: list[tuple[str, str]] = []

    async def list_open_documents(self) -> SimpleNamespace:
        self.calls.append(("list", ""))
        return _ok([dict(d) for d in self.documents])

    async def activate_document(self, title_or_path: str) -> SimpleNamespace:
        self.calls.append(("activate", title_or_path))
        return _ok({"activated": title_or_path})

    async def export_web_model(self, params: dict[str, Any]) -> SimpleNamespace:
        self.calls.append(("export web model", params["file_path"]))
        Path(params["file_path"]).write_bytes(self.content)
        return _ok(dict(self.summary))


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
DRAWING = {
    "title": "frame.SLDDRW",
    "path": "C:\\work\\frame.SLDDRW",
    "type": "Drawing",
    "is_active": False,
}


async def _export(adapter: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    mcp = FastMCP("web")
    await register_export_tools(mcp, adapter, {})
    result = await mcp.call_tool("export_web_model", {"input_data": arguments})
    return result.structured_content


@pytest.mark.asyncio
async def test_the_active_document_s_model_is_written_and_summarised(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART])
    target = tmp_path / "bracket.glb"

    reply = await _export(adapter, {"file_path": str(target)})

    assert reply["status"] == "success", reply
    export = reply["export"]
    assert (
        export["file_path"] == str(target)
        and export["size_bytes"] == target.stat().st_size
    )
    assert (
        export["plates"],
        export["plate_pieces"],
        export["members"],
        export["member_pieces"],
    ) == (1, 2, 1, 1)
    assert export["skipped"] == [] and export["skipped_count"] == 0
    assert export["model"] == "bracket.SLDPRT" and export["reactivated"] is None
    assert adapter.calls == [("list", ""), ("export web model", str(target))]


@pytest.mark.asyncio
async def test_a_named_document_is_made_active_then_the_one_before_again(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART, ASSEMBLY])
    target = tmp_path / "frame.glb"

    reply = await _export(
        adapter, {"file_path": str(target), "model_path": "frame.SLDASM"}
    )

    assert reply["export"]["model"] == "frame.SLDASM"
    assert reply["export"]["reactivated"] == "bracket.SLDPRT"
    assert [c[0] for c in adapter.calls] == [
        "list",
        "activate",
        "export web model",
        "activate",
    ]


@pytest.mark.asyncio
async def test_a_drawing_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    adapter = _Adapter([PART, DRAWING])
    target = tmp_path / "frame.glb"

    reply = await _export(
        adapter, {"file_path": str(target), "model_path": "frame.SLDDRW"}
    )

    assert reply["status"] == "error"
    assert "export_web_model needs a part or assembly" in reply["message"]
    assert not target.exists()


@pytest.mark.asyncio
async def test_a_model_without_a_triangle_is_removed(tmp_path: Path) -> None:
    empty = glb_bytes([Node("empty")], [], [], [0])
    adapter = _Adapter([PART], content=empty)
    target = tmp_path / "bracket.glb"

    reply = await _export(adapter, {"file_path": str(target)})

    assert reply["status"] == "error" and "no triangle" in reply["message"]
    assert reply["error_type"] == "export_without_geometry"
    assert not target.exists()


@pytest.mark.asyncio
async def test_a_model_without_a_body_says_so_as_export_glb_does(
    tmp_path: Path,
) -> None:
    adapter = _Adapter([PART])

    async def export_web_model(params: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(
            is_success=False,
            data=None,
            error="bracket.SLDPRT shows no solid body, so no file was written",
            execution_time=0.1,
            refused=False,
        )

    adapter.export_web_model = export_web_model  # type: ignore[method-assign]

    reply = await _export(adapter, {"file_path": str(tmp_path / "b.glb")})

    assert reply["status"] == "error"
    assert reply["error_type"] == "export_without_geometry"


@pytest.mark.asyncio
async def test_only_the_first_skipped_bodies_are_listed(tmp_path: Path) -> None:
    adapter = _Adapter([PART])
    adapter.summary = {
        **adapter.summary,
        "skipped": [{"body": f"B{i}", "reason": "no flat face"} for i in range(25)],
    }

    reply = await _export(adapter, {"file_path": str(tmp_path / "b.glb")})

    assert reply["export"]["skipped_count"] == 25
    assert [s["body"] for s in reply["export"]["skipped"]] == [
        f"B{i}" for i in range(20)
    ]


@pytest.mark.parametrize(
    ("path", "problem"),
    [
        ("exports/frame.glb", "is not absolute"),
        (r"C:\exports\frame.step", "export_web_model writes .glb files, not .step"),
    ],
)
def test_only_an_absolute_glb_path_is_taken(path: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        ExportWebModelInput(file_path=path)


@pytest.mark.asyncio
async def test_a_wrong_path_is_refused_and_nothing_runs(tmp_path: Path) -> None:
    from fastmcp.exceptions import ValidationError

    adapter = _Adapter([PART])
    mcp = FastMCP("web")
    await register_export_tools(mcp, adapter, {})
    wrong = {"file_path": str(tmp_path / "frame.step")}

    with pytest.raises(ValidationError, match="export_web_model writes .glb"):
        await mcp.call_tool("export_web_model", {"input_data": wrong})
    tool = next(t.fn for t in await mcp.list_tools() if t.name == "export_web_model")
    direct = await tool(wrong)

    assert direct["error_type"] == "invalid_input"
    assert adapter.calls == []


@pytest.mark.asyncio
async def test_the_mock_adapter_writes_the_sample_model(tmp_path: Path) -> None:
    adapter = MockSolidWorksAdapter({})
    await adapter.connect()
    await adapter.create_part()
    target = tmp_path / "mock.glb"

    result = await adapter.export_web_model({"file_path": str(target)})

    assert result.is_success, result.error
    assert target.read_bytes()[:4] == b"glTF"
    assert result.data["plates"] == 1 and result.data["file_path"] == str(target)
