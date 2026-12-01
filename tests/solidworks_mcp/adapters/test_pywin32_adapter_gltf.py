"""A glTF export renders the view first and runs as ``export_glb`` (pitfall #51), on fake COM objects."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from solidworks_mcp.adapters.pywin32_adapter import PyWin32Adapter


def _adapter(monkeypatch: pytest.MonkeyPatch) -> PyWin32Adapter:
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.PYWIN32_AVAILABLE", True
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.platform.system", lambda: "Windows"
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter.pywintypes",
        SimpleNamespace(com_error=RuntimeError),
        raising=False,
    )
    monkeypatch.setattr(
        "solidworks_mcp.adapters.pywin32_adapter._ComSessionCoordinator",
        lambda _adapter: SimpleNamespace(),
        raising=False,
    )
    return PyWin32Adapter({})


class _Document:
    """A part or assembly whose view renders and whose SaveAs3 writes the file, each step logged."""

    def __init__(
        self, steps: list[str], *, view: bool = True, render_error: bool = False
    ) -> None:
        self.steps = steps

        def render() -> bytes:
            steps.append("render")
            if render_error:
                raise RuntimeError("GetViewDIB refused")
            return b"\x28\x00\x00\x00"

        self.ActiveView = SimpleNamespace(GetViewDIB=render) if view else None

    def SaveAs3(self, path: str, version: int, options: int) -> bool:  # noqa: N802 - COM's name
        self.steps.append(f"save {Path(path).suffix} {version} {options}")
        Path(path).write_bytes(b"glTF")
        return True


def _connect(adapter: PyWin32Adapter, document: _Document) -> list[str]:
    adapter.currentModel = document
    adapter.swApp = SimpleNamespace(ActiveDoc=document)
    operations: list[str] = []
    original = adapter._handle_com_operation

    def named(operation: str, function: Any, *args: Any, **kwargs: Any) -> Any:
        operations.append(operation)
        return original(operation, function, *args, **kwargs)

    adapter._handle_com_operation = named  # type: ignore[method-assign]
    return operations


@pytest.mark.asyncio
@pytest.mark.parametrize("extension", ["glb", "gltf"])
async def test_a_gltf_export_renders_the_view_before_it_saves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extension: str
) -> None:
    adapter = _adapter(monkeypatch)
    steps: list[str] = []
    operations = _connect(adapter, _Document(steps))

    result = await adapter.export_file(str(tmp_path / f"frame.{extension}"), extension)

    assert result.is_success, result.error
    assert result.data == {"view_rendered": "yes"}
    assert steps == ["render", f"save .{extension} 0 2"]  # current version, as a copy
    assert operations == ["export_glb"]  # keeps the view live (speed.DRAWN)


@pytest.mark.asyncio
async def test_other_exports_neither_render_nor_change_their_operation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adapter = _adapter(monkeypatch)
    steps: list[str] = []
    operations = _connect(adapter, _Document(steps))

    result = await adapter.export_file(str(tmp_path / "frame.step"), "step")

    assert result.is_success, result.error
    assert result.data is None
    assert steps == ["save .step 0 2"]
    assert operations == ["export_file"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("view", "render_error", "rendered"),
    [(False, False, []), (True, True, ["render"])],
)
async def test_the_export_goes_on_when_the_view_cannot_render(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    view: bool,
    render_error: bool,
    rendered: list[str],
) -> None:
    """The file is still written; export_glb then reads it for triangles."""
    adapter = _adapter(monkeypatch)
    steps: list[str] = []
    document = _Document(steps, view=view, render_error=render_error)
    _connect(adapter, document)

    result = await adapter.export_file(str(tmp_path / "frame.glb"), "glb")

    assert result.is_success, result.error
    assert result.data == {"view_rendered": "no"}
    assert steps == [*rendered, "save .glb 0 2"]
    assert adapter._render_view(document) is False


def test_render_view_reports_a_render(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = _adapter(monkeypatch)
    steps: list[str] = []

    assert adapter._render_view(_Document(steps)) is True
    assert (
        adapter._render_view(
            SimpleNamespace(
                ActiveView=SimpleNamespace(GetViewDIB=Mock(return_value=None))
            )
        )
        is False
    )
    assert steps == ["render"]
