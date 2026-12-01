"""export_glb on real SolidWorks: a block and an assembly of two, each file read back.

1. A 30 x 30 x 10 mm block, saved, exported through the tool into a folder
   that doesn't exist yet.
2. An assembly of that block twice, 60 mm apart along x, saved; the block
   made active again; the assembly exported by ``model_path``. The block must
   be active again after it.
3. The assembly again after a forced rebuild (``get_mass_properties`` calls
   ``ForceRebuild3``), the last call of the Opus platform's Test4 task whose
   3D came out empty (pitfall #51): once with the view's render switched off,
   which is recorded, not asserted (the defect the render prevents), and once
   as the tool runs, which must give the assembly's triangles. Then the
   defect measured by raw COM, outside the server (no quiet view), each row
   after a fresh ``ForceRebuild3``: nothing, ``GraphicsRedraw2``,
   ``ViewZoomtofit2`` with it, graphics updates off during the rebuild,
   ``GetViewDIB``, and ``GetViewDIB`` with the view zoomed far off the model;
   and the block part after the same rebuild. Recorded as measured
   (pitfall #51's evidence); the renders must give every triangle back.
4. A ``.stl`` path refused, nothing written.

Each GLB is read as the glTF 2.0 spec lays it out: the 12-byte header (magic
``glTF``, version 2, the file's length), a JSON chunk and a BIN chunk; its
meshes, the nodes that place them, triangles, and the bounding box of the
whole scene through each node's transform, in metres (glTF's unit). Writes
``docs/proofs/export-glb.json`` before it asserts.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters import sw_type_info
from tests.live.test_live_sw_documentation_tools import _block

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "export-glb.json"
DEPTH_MM = 10.0
SPACING_MM = 60.0

Matrix = list[float]  # 4x4, column-major, as glTF stores it


def _identity() -> Matrix:
    return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def _multiply(a: Matrix, b: Matrix) -> Matrix:
    return [
        sum(a[k * 4 + row] * b[col * 4 + k] for k in range(4))
        for col in range(4)
        for row in range(4)
    ]


def _local(node: dict[str, Any]) -> Matrix:
    """A node's transform: its matrix, or translation * rotation * scale."""
    if "matrix" in node:
        return [float(v) for v in node["matrix"]]
    tx, ty, tz = node.get("translation", [0.0, 0.0, 0.0])
    x, y, z, w = node.get("rotation", [0.0, 0.0, 0.0, 1.0])
    sx, sy, sz = node.get("scale", [1.0, 1.0, 1.0])
    rotation = [
        1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w), 0,
        2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w), 0,
        2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y), 0,
        0, 0, 0, 1,
    ]  # fmt: skip
    scale = [sx, 0, 0, 0, 0, sy, 0, 0, 0, 0, sz, 0, 0, 0, 0, 1]
    translation = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, tx, ty, tz, 1]
    return _multiply(_multiply(translation, rotation), scale)


def read_glb(path: Path) -> dict[str, Any]:
    """The header, chunks and scene of a GLB file, as the glTF 2.0 spec lays them out."""
    data = path.read_bytes()
    magic, version, length = struct.unpack("<4sII", data[:12])
    chunks: list[tuple[bytes, bytes]] = []
    offset = 12
    while offset + 8 <= len(data):
        size, kind = struct.unpack("<I4s", data[offset : offset + 8])
        chunks.append((kind, data[offset + 8 : offset + 8 + size]))
        offset += 8 + size
    document = json.loads(chunks[0][1]) if chunks and chunks[0][0] == b"JSON" else {}
    accessors = document.get("accessors", [])
    nodes = document.get("nodes", [])
    low = [math.inf] * 3
    high = [-math.inf] * 3
    placed = 0
    triangles = 0

    def visit(index: int, parent: Matrix) -> None:
        nonlocal placed, triangles
        node = nodes[index]
        world = _multiply(parent, _local(node))
        if "mesh" in node:
            placed += 1
            for primitive in document["meshes"][node["mesh"]]["primitives"]:
                position = accessors[primitive["attributes"]["POSITION"]]
                indices = primitive.get("indices")
                count = (
                    accessors[indices]["count"]
                    if indices is not None
                    else position["count"]
                )
                triangles += count // 3 if primitive.get("mode", 4) == 4 else 0
                for corner in range(8):
                    point = [
                        (position["max"] if corner >> axis & 1 else position["min"])[
                            axis
                        ]
                        for axis in range(3)
                    ]
                    moved = [
                        sum(
                            world[col * 4 + row] * (point + [1.0])[col]
                            for col in range(4)
                        )
                        for row in range(3)
                    ]
                    for axis in range(3):
                        low[axis] = min(low[axis], moved[axis])
                        high[axis] = max(high[axis], moved[axis])
        for child in node.get("children", []):
            visit(child, world)

    scene = document.get("scenes", [{}])[document.get("scene", 0)]
    for root in scene.get("nodes", []):
        visit(root, _identity())
    size_m = (
        [round(h - lo, 6) for lo, h in zip(low, high, strict=True)] if placed else []
    )
    return {
        "size_bytes": len(data),
        "magic": magic.decode("ascii", "replace"),
        "version": version,
        "header_length": length,
        "chunks": [kind.decode("ascii", "replace").strip("\x00") for kind, _ in chunks],
        "bin_matches_buffer": len(chunks) > 1
        and document.get("buffers", [{}])[0].get("byteLength", -1) <= len(chunks[1][1]),
        "asset": document.get("asset", {}),
        "meshes": len(document.get("meshes", [])),
        "mesh_nodes": placed,
        "triangles": triangles,
        "size_m": size_m,
    }


def _commit() -> str:
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "src"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return f"{head}{' + uncommitted src changes' if dirty else ''}"


async def _tool(adapter: Any) -> Any:
    from fastmcp import FastMCP

    from solidworks_mcp.tools.export import register_export_tools

    mcp = FastMCP("export-glb-live")
    await register_export_tools(mcp, adapter, {})
    return mcp


def _stem(title: Any) -> str:
    """A window title without its extension (Windows may show it or not)."""
    return Path(str(title or "")).stem.lower()


def _close(size_m: list[float], expected_mm: list[float]) -> bool:
    return len(size_m) == 3 and all(
        abs(a - b / 1000.0) <= 1e-4
        for a, b in zip(sorted(size_m), sorted(expected_mm), strict=True)
    )


async def test_a_block_and_an_assembly_of_two_as_glb(
    scratch: Any, tmp_path: Path
) -> None:
    adapter = scratch.adapter
    mcp = await _tool(adapter)
    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "solidworks": str(adapter._get_attr_or_call(adapter.swApp, "RevisionNumber")),
        "commit": _commit(),
        "visible": bool(adapter._get_attr_or_call(adapter.swApp, "Visible")),
    }
    checks: dict[str, bool] = {}
    try:
        # 1. The block.
        await _block(adapter, DEPTH_MM)
        part = str(tmp_path / "glb_block.SLDPRT")
        assert (await adapter.save_file(part)).is_success
        scratch.written_files.append(part)
        part_glb = tmp_path / "not" / "yet" / "glb_block.glb"
        started = time.perf_counter()
        part_reply = (
            await mcp.call_tool(
                "export_glb", {"input_data": {"file_path": str(part_glb)}}
            )
        ).structured_content
        part_seconds = round(time.perf_counter() - started, 3)
        part_file = read_glb(part_glb)

        # 2. The assembly of two, exported by path with the block active.
        assert (await adapter.create_assembly()).is_success
        assert (await adapter.insert_component(part, 0.0, 0.0, 0.0)).is_success
        assert (await adapter.insert_component(part, SPACING_MM, 0.0, 0.0)).is_success
        assembly = str(tmp_path / "glb_pair.SLDASM")
        assert (await adapter.save_file(assembly)).is_success
        scratch.written_files.append(assembly)
        assert (await adapter.activate_document(part)).is_success
        assembly_glb = tmp_path / "glb_pair.glb"
        started = time.perf_counter()
        assembly_reply = (
            await mcp.call_tool(
                "export_glb",
                {
                    "input_data": {
                        "file_path": str(assembly_glb),
                        "model_path": assembly,
                    }
                },
            )
        ).structured_content
        assembly_seconds = round(time.perf_counter() - started, 3)
        assembly_file = read_glb(assembly_glb)
        listed = await adapter.list_open_documents()
        active_after = next(
            (d["title"] for d in listed.data or [] if d.get("is_active")), None
        )

        # 3. After a forced rebuild: without the render, then as the tool runs.
        assert (await adapter.activate_document(assembly)).is_success
        assert (await adapter.get_mass_properties()).is_success
        unrendered_glb = tmp_path / "glb_pair_unrendered.glb"
        render = adapter._render_view
        adapter._render_view = lambda _model: False
        try:
            unrendered = (
                await mcp.call_tool(
                    "export_glb", {"input_data": {"file_path": str(unrendered_glb)}}
                )
            ).structured_content
        finally:
            adapter._render_view = render
        assert (await adapter.get_mass_properties()).is_success
        rebuilt_glb = tmp_path / "glb_pair_rebuilt.glb"
        started = time.perf_counter()
        rebuilt_reply = (
            await mcp.call_tool(
                "export_glb", {"input_data": {"file_path": str(rebuilt_glb)}}
            )
        ).structured_content
        rebuilt_seconds = round(time.perf_counter() - started, 3)
        rebuilt_file = read_glb(rebuilt_glb) if rebuilt_glb.is_file() else {}

        # 3b. The defect by raw COM: each row from a fresh rebuild of the active assembly.
        app = adapter.swApp
        model = app.ActiveDoc
        sw_type_info.flag_members(
            model, "ForceRebuild3", "GraphicsRedraw2", "SaveAs3", "ViewZoomtofit2"
        )
        view = model.ActiveView
        sw_type_info.flag_members(view, "GetViewDIB")

        def raw_triangles(name: str, document: Any) -> int:
            target = tmp_path / f"raw_{name.replace(' ', '_')}.glb"
            document.SaveAs3(str(target), 0, 2)
            return int(read_glb(target)["triangles"])

        def updates_off_rebuild() -> None:
            view.EnableGraphicsUpdate = False
            model.ForceRebuild3(False)
            view.EnableGraphicsUpdate = True

        def zoomed_off_render() -> None:
            view.Scale2 = (
                float(view.Scale2) * 50.0
            )  # the gap between the blocks fills the view
            view.GetViewDIB()

        measured: dict[str, int] = {}
        for name, after in (
            ("nothing", lambda: None),
            ("GraphicsRedraw2", lambda: model.GraphicsRedraw2()),
            (
                "ViewZoomtofit2 and GraphicsRedraw2",
                lambda: (model.ViewZoomtofit2(), model.GraphicsRedraw2()),
            ),
            ("graphics updates off during the rebuild", updates_off_rebuild),
            ("GetViewDIB", lambda: view.GetViewDIB()),
            ("GetViewDIB zoomed 50x off the model", zoomed_off_render),
        ):
            model.ForceRebuild3(False)
            after()
            measured[name] = raw_triangles(name, model)
        model.ViewZoomtofit2()
        assert (await adapter.activate_document(part)).is_success
        block = app.ActiveDoc
        sw_type_info.flag_members(block, "ForceRebuild3", "SaveAs3")
        block.ForceRebuild3(False)
        measured["the block part, rebuilt, no render"] = raw_triangles(
            "part rebuilt", block
        )

        # 4. Another extension.
        tool = next(t.fn for t in await mcp.list_tools() if t.name == "export_glb")
        refused = await tool({"file_path": str(tmp_path / "glb_block.stl")})

        receipt.update(
            {
                "part": {
                    "reply": part_reply.get("export"),
                    "seconds": part_seconds,
                    "file": part_file,
                    "expected_mm": [30.0, 30.0, DEPTH_MM],
                },
                "assembly": {
                    "reply": assembly_reply.get("export"),
                    "seconds": assembly_seconds,
                    "file": assembly_file,
                    "expected_mm": [30.0 + SPACING_MM, 30.0, DEPTH_MM],
                    "active_after": active_after,
                },
                "after_forced_rebuild": {
                    "without_render": {
                        "status": unrendered.get("status"),
                        "error_type": unrendered.get("error_type"),
                        "message": unrendered.get("message"),
                        "file_left": unrendered_glb.exists(),
                    },
                    "with_render": {
                        "reply": rebuilt_reply.get("export"),
                        "seconds": rebuilt_seconds,
                        "file": rebuilt_file,
                    },
                },
                "rebuild_measured": {
                    "solidworks_visible": bool(
                        adapter._get_attr_or_call(app, "Visible")
                    ),
                    "assembly_triangles": assembly_file["triangles"],
                    "part_triangles": part_file["triangles"],
                    "triangles_after_rebuild": measured,
                },
                "other_extension": {
                    "error_type": refused.get("error_type"),
                    "message": refused.get("message"),
                    "written": (tmp_path / "glb_block.stl").exists(),
                },
            }
        )
        for name, reply, file in (
            ("part", part_reply, part_file),
            ("assembly", assembly_reply, assembly_file),
        ):
            export = reply.get("export") or {}
            checks.update(
                {
                    f"{name}: the tool succeeded": reply.get("status") == "success",
                    f"{name}: GLB 2.0 header, its length the file's": (
                        file["magic"],
                        file["version"],
                        file["header_length"],
                    )
                    == ("glTF", 2, file["size_bytes"]),
                    f"{name}: a JSON and a BIN chunk": file["chunks"][:2]
                    == ["JSON", "BIN"]
                    and file["bin_matches_buffer"],
                    f"{name}: glTF 2.0": file["asset"].get("version") == "2.0",
                    f"{name}: the reply's size is the file's": export.get("size_bytes")
                    == file["size_bytes"],
                }
            )
        checks.update(
            {
                "part: its folder was made": part_glb.parent.is_dir(),
                "part: one placed mesh, 12 triangles or more": part_file["mesh_nodes"]
                == 1
                and part_file["triangles"] >= 12,
                "part: 30 x 30 x 10 mm, in metres": _close(
                    part_file["size_m"], [30.0, 30.0, DEPTH_MM]
                ),
                "assembly: two placed meshes": assembly_file["mesh_nodes"] == 2,
                "assembly: 90 x 30 x 10 mm overall, in metres": _close(
                    assembly_file["size_m"], [30.0 + SPACING_MM, 30.0, DEPTH_MM]
                ),
                "assembly: exported by model_path": _stem(
                    (assembly_reply.get("export") or {}).get("model")
                )
                == "glb_pair",
                "assembly: the block active again": _stem(active_after) == "glb_block"
                and _stem((assembly_reply.get("export") or {}).get("reactivated"))
                == "glb_block",
                "after a forced rebuild: the tool succeeded": rebuilt_reply.get(
                    "status"
                )
                == "success",
                "after a forced rebuild: every triangle of the assembly": bool(
                    rebuilt_file
                )
                and rebuilt_file["triangles"] == assembly_file["triangles"] > 0,
                "after a forced rebuild: the reply counts them": (
                    rebuilt_reply.get("export") or {}
                ).get("triangles")
                == rebuilt_file.get("triangles"),
                "raw: a render gives the rebuilt assembly every triangle": measured[
                    "GetViewDIB"
                ]
                == assembly_file["triangles"],
                "raw: so does one with the model out of the view's sight": measured[
                    "GetViewDIB zoomed 50x off the model"
                ]
                == assembly_file["triangles"],
                "raw: a rebuilt part keeps its triangles without a render": measured[
                    "the block part, rebuilt, no render"
                ]
                == part_file["triangles"],
                "the assembly's reply counts its meshes and triangles": (
                    (assembly_reply.get("export") or {}).get("meshes"),
                    (assembly_reply.get("export") or {}).get("triangles"),
                )
                == (assembly_file["meshes"], assembly_file["triangles"]),
                ".stl refused, nothing written": refused.get("error_type")
                == "invalid_input"
                and not (tmp_path / "glb_block.stl").exists(),
            }
        )
    finally:
        receipt["checks"] = checks
        receipt["passed"] = bool(checks) and all(checks.values())
        RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    assert receipt["passed"], {k: v for k, v in checks.items() if not v}
