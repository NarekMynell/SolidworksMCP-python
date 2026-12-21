"""export_web_model on real SolidWorks: a weldment's plates and member, then an assembly of two.

1. A weldment part: an SHS 80x80x5 member 1000 mm long; two base plates
   250 x 250 x 15 with four Ø22 holes (the same plate twice, BP-1 and BP-2);
   a 10 mm gusset with two Ø14 holes, GP-1, and its mirror image, GP-2 (the
   same piece turned over). Exported through the tool, the GLB must hold two
   plate kinds in four pieces (the gussets share a key: a prism, `mirror`) and
   one member; each outline's area exact against the construction (lines and
   true arcs: no tolerance for sampling); each hole a full circle of its
   diameter; every body node naming its key; and the GLB's box the bodies'
   tight box (``GetExtremePoint``).
2. An assembly of that part twice, 3000 mm apart along x, exported by
   ``model_path`` with the part active: the same kinds, every piece twice,
   the box the part's widened by 3000 mm, and the part active again.
3. With ``SOLIDWORKS_MCP_WEB_MODEL_SAMPLE`` set to a part or assembly on this
   PC: that model too, opened, exported, closed. Recorded with its numbers;
   asserted only that it exported, with plates and no body skipped.

Writes ``docs/proofs/export-web-model.json`` before it asserts.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.live.test_live_sw_export_glb import (
    _commit,
    _identity,
    _local,
    _multiply,
    _stem,
)

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "export-web-model.json"
SPACING_MM = 3000.0
#: The GLB's box against SolidWorks' tight box, mm (float32 metres: about 1e-4 mm).
BOX_MM = 0.01
#: An outline's area against the construction's, mm².
AREA_MM2 = 1e-3

_SHS = {"standard": "iso", "profile_type": "square tube", "size": "80 x 80 x 5"}
_GUSSET = [[-100, -60], [100, -60], [100, 60], [-60, 60]]
_GUSSET_HOLES = [[0, 0], [60, 0]]
#: What each plate kind must be: (thickness, size, area, hole diameter, holes, marks).
_EXPECTED = {
    "base": (15.0, [250.0, 250.0], 250.0**2 - 4 * math.pi * 11.0**2, 22.0, 4, {"BP-1", "BP-2"}),
    "gusset": (10.0, [200.0, 120.0], 21600.0 - 2 * math.pi * 7.0**2, 14.0, 2, {"GP-1", "GP-2"}),
}  # fmt: skip


async def _tools(adapter: Any) -> dict[str, Any]:
    """Every tool, registered against ``adapter``: name -> function."""
    from fastmcp import FastMCP

    from solidworks_mcp.tools import register_tools

    mcp = FastMCP("web-model-live")
    await register_tools(mcp, adapter, {})
    return {t.name: t.fn for t in await mcp.list_tools()}


def _ok(reply: dict[str, Any]) -> dict[str, Any]:
    assert reply["status"] == "success", reply
    return reply


def read_web_model(path: Path) -> dict[str, Any]:
    """The scene's manifest, each body node's ``extras.opus``, and the world box in mm."""
    data = path.read_bytes()
    length = int.from_bytes(data[12:16], "little")
    document = json.loads(data[20 : 20 + length])
    accessors = document["accessors"]
    nodes = document["nodes"]
    low = [math.inf] * 3
    high = [-math.inf] * 3
    bodies: dict[int, dict[str, Any]] = {}

    def visit(index: int, parent: list[float]) -> None:
        node = nodes[index]
        world = _multiply(parent, _local(node))
        if "mesh" in node:
            bodies[index] = node.get("extras", {}).get("opus", {})
            for primitive in document["meshes"][node["mesh"]]["primitives"]:
                position = accessors[primitive["attributes"]["POSITION"]]
                for corner in range(8):
                    point = [
                        (position["max"] if corner >> axis & 1 else position["min"])[
                            axis
                        ]
                        for axis in range(3)
                    ]
                    moved = [
                        sum(
                            world[col * 4 + row] * [*point, 1.0][col]
                            for col in range(4)
                        )
                        for row in range(3)
                    ]
                    for axis in range(3):
                        low[axis] = min(low[axis], moved[axis] * 1000.0)
                        high[axis] = max(high[axis], moved[axis] * 1000.0)
        for child in node.get("children", []):
            visit(child, world)

    scene = document["scenes"][document.get("scene", 0)]
    for root in scene["nodes"]:
        visit(root, _identity())
    return {
        "manifest": scene.get("extras", {}).get("opus", {}),
        "bodies": bodies,
        "box_mm": {
            "min": [round(v, 4) for v in low],
            "max": [round(v, 4) for v in high],
        },
    }


def _box_gap(a: dict[str, list[float]], b: dict[str, list[float]]) -> float:
    """The largest difference between two boxes' corners, mm."""
    return max(
        abs(x - y)
        for corner in ("min", "max")
        for x, y in zip(a[corner], b[corner], strict=True)
    )


def _hole_diameters(holes: list[list[list[float]]]) -> list[float]:
    """Each hole's diameter when it is a full circle (two half arcs), else 0."""
    found = []
    for hole in holes:
        if len(hole) == 2 and all(abs(abs(v[2]) - 1.0) < 1e-9 for v in hole):
            found.append(round(math.dist(hole[0][:2], hole[1][:2]), 6))
        else:
            found.append(0.0)
    return found


def _plate_checks(
    name: str, plates: list[dict[str, Any]], pieces: int
) -> dict[str, bool]:
    """The two plate kinds as built: thickness, size, exact area, holes, marks, pieces."""
    checks: dict[str, bool] = {}
    by_thickness = {plate["thickness"]: plate for plate in plates}
    for kind, (thickness, size, area, diameter, count, marks) in _EXPECTED.items():
        plate = by_thickness.get(thickness)
        checks[f"{name}: the {kind} plate is listed"] = plate is not None
        if plate is None:
            continue
        checks.update(
            {
                f"{name}: {kind} plate {size[0]:g} x {size[1]:g}": all(
                    abs(a - b) < 1e-6 for a, b in zip(plate["size"], size, strict=True)
                ),
                f"{name}: {kind} plate area exact to {AREA_MM2} mm²": abs(
                    plate["area"] - area
                )
                <= AREA_MM2,
                f"{name}: {kind} plate holes, each a full circle of Ø{diameter:g}": (
                    _hole_diameters(plate["holes"]) == [diameter] * count
                ),
                f"{name}: {kind} plate a prism, outlines exact": plate["mirror"]
                and not plate["approx"],
                f"{name}: {kind} plate marks {sorted(marks)}": set(plate["marks"])
                <= marks
                and bool(plate["marks"]),
                f"{name}: {kind} plate in {pieces} pieces": len(plate["nodes"])
                == pieces,
            }
        )
    # SolidWorks lists the mirror twins as one cut-list item (one mark): they
    # are congruent in 3D. Two kinds in all, the gusset's with every piece.
    gussets = by_thickness.get(10.0, {})
    checks[f"{name}: the gusset and its mirror image share one key"] = (
        len(plates) == 2 and len(gussets.get("nodes", [])) == pieces
    )
    return checks


def _component_offsets(adapter: Any) -> list[dict[str, Any]]:
    """Each top-level component's turn and offset (mm), read from SolidWorks."""
    from solidworks_mcp.adapters import sw_type_info

    assembly = sw_type_info.flagged(adapter.swApp.ActiveDoc, "IAssemblyDoc")
    placed = []
    for component in assembly.GetComponents(True) or []:
        data = [float(v) for v in component.Transform2.ArrayData]
        placed.append(
            {
                "turned": any(
                    abs(data[i] - (1.0 if i in (0, 4, 8) else 0.0)) > 1e-12
                    for i in range(9)
                ),
                "offset_mm": [v * 1000.0 for v in data[9:12]],
            }
        )
    return placed


def _nodes_name_their_keys(read: dict[str, Any]) -> bool:
    """Every plate's and member's nodes are body nodes carrying that key."""
    manifest = read["manifest"]
    for item in [*manifest["plates"], *manifest["members"]]:
        for index in item["nodes"]:
            if read["bodies"].get(index, {}).get("key") != item["key"]:
                return False
    return True


async def _export(
    tools: dict[str, Any], target: Path, model_path: str | None = None
) -> tuple[dict[str, Any], float]:
    arguments: dict[str, Any] = {"file_path": str(target)}
    if model_path:
        arguments["model_path"] = model_path
    started = time.perf_counter()
    reply = await tools["export_web_model"](arguments)
    return reply, round(time.perf_counter() - started, 3)


async def _build(tools: dict[str, Any]) -> None:
    """The weldment part: a member, two base plates, a gusset and its mirror image."""
    _ok(await tools["create_part"]({"name": "web_model_weldment"}))
    _ok(
        await tools["create_structural_members"](
            {**_SHS, "segments": [[0, 0, 0, 1000, 0, 0]], "name": "Rail"}
        )
    )
    holes = [
        {"diameter": 22, "positions": [[-85, -85], [85, -85], [85, 85], [-85, 85]]}
    ]
    base = [
        {"name": "Base plate", "mark": f"BP-{i + 1}", "thickness": 15, "width": 250,
         "height": 250, "origin": [x, 500, 0], "normal": [0, 0, 1], "holes": holes}
        for i, x in enumerate((0, 400))
    ]  # fmt: skip
    left = {
        "name": "Gusset", "mark": "GP-1", "thickness": 10, "outline": _GUSSET,
        "origin": [0, -500, 0], "normal": [0, 0, 1],
        "holes": [{"diameter": 14, "positions": _GUSSET_HOLES}],
    }  # fmt: skip
    right = {
        **left,
        "mark": "GP-2",
        "outline": [[-x, y] for x, y in reversed(_GUSSET)],
        "origin": [400, -500, 0],
        "holes": [{"diameter": 14, "positions": [[-x, y] for x, y in _GUSSET_HOLES]}],
    }
    made = _ok(await tools["create_plates"]({"plates": [*base, left, right]}))
    assert len(made["plates"]["plates"]) == 4, made


async def test_a_weldment_and_an_assembly_of_two_as_web_models(
    scratch: Any, tmp_path: Path
) -> None:
    adapter = scratch.adapter
    tools = await _tools(adapter)
    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "solidworks": str(adapter._get_attr_or_call(adapter.swApp, "RevisionNumber")),
        "commit": _commit(),
        "visible": bool(adapter._get_attr_or_call(adapter.swApp, "Visible")),
    }
    checks: dict[str, bool] = {}

    # 1. The weldment part.
    await _build(tools)
    part = str(tmp_path / "web_model_weldment.SLDPRT")
    _ok(await tools["save_as"]({"file_path": part}))
    scratch.written_files.append(part)
    summary = await adapter.get_model_geometry_summary()
    assert summary.is_success, summary.error
    tight = summary.data["bounding_box_mm"]
    part_glb = tmp_path / "out" / "web_model_weldment.glb"
    part_reply, part_seconds = await _export(tools, part_glb)
    part_read = read_web_model(part_glb) if part_glb.is_file() else None

    # 2. The assembly of two, exported by path with the part active.
    assert (await adapter.create_assembly()).is_success
    assert (await adapter.insert_component(part, 0.0, 0.0, 0.0)).is_success
    assert (await adapter.insert_component(part, SPACING_MM, 0.0, 0.0)).is_success
    assembly = str(tmp_path / "web_model_pair.SLDASM")
    assert (await adapter.save_file(assembly)).is_success
    scratch.written_files.append(assembly)
    placed = _component_offsets(adapter)
    assert (await adapter.activate_document(part)).is_success
    assembly_glb = tmp_path / "web_model_pair.glb"
    assembly_reply, assembly_seconds = await _export(tools, assembly_glb, assembly)
    assembly_read = read_web_model(assembly_glb) if assembly_glb.is_file() else None
    listed = await adapter.list_open_documents()
    active_after = next(
        (d["title"] for d in listed.data or [] if d.get("is_active")), None
    )
    # SolidWorks puts each component where insert_component said, by its box's
    # centre: the expected box is the part's tight box moved to each placement.
    widened = {
        "min": [
            min(tight["min"][a] + p["offset_mm"][a] for p in placed) for a in range(3)
        ],
        "max": [
            max(tight["max"][a] + p["offset_mm"][a] for p in placed) for a in range(3)
        ],
    }

    # 3. A model of this PC's, when one is named.
    sample: dict[str, Any] | None = None
    sample_path = os.getenv("SOLIDWORKS_MCP_WEB_MODEL_SAMPLE", "").strip()
    if sample_path:
        opened = await adapter.open_model(sample_path)
        assert opened.is_success, opened.error
        try:
            box = await adapter.get_model_geometry_summary()
            sample_glb = tmp_path / "sample.glb"
            sample_reply, sample_seconds = await _export(tools, sample_glb)
            sample_read = read_web_model(sample_glb) if sample_glb.is_file() else None
        finally:
            title = adapter._get_attr_or_call(adapter.swApp.ActiveDoc, "GetTitle")
            adapter._attempt(lambda: adapter.swApp.CloseDoc(str(title)))
        sample = {
            "file": Path(sample_path).name,
            "reply": sample_reply.get("export"),
            "seconds": sample_seconds,
            "glb_box_mm": sample_read and sample_read["box_mm"],
            "solidworks_box_mm": box.data.get("bounding_box_mm") if box.is_success else None,
            "solidworks_box_method": box.data.get("bounding_box_method") if box.is_success else None,
            "plates": [
                {k: p[k] for k in ("mark", "marks", "thickness", "size", "area", "mirror", "approx")}
                | {"pieces": len(p["nodes"]), "holes": len(p["holes"])}
                for p in (sample_read or {}).get("manifest", {}).get("plates", [])
            ],
            "members": [
                {k: m.get(k) for k in ("mark", "profile", "code", "length")} | {"pieces": len(m["nodes"])}
                for m in (sample_read or {}).get("manifest", {}).get("members", [])
            ],
        }  # fmt: skip

    for name, reply, read, pieces in (
        ("part", part_reply, part_read, 2),
        ("assembly", assembly_reply, assembly_read, 4),
    ):
        export = reply.get("export") or {}
        checks[f"{name}: the tool succeeded"] = reply.get("status") == "success"
        if read is None:
            checks[f"{name}: the file was written"] = False
            continue
        manifest = read["manifest"]
        checks.update(
            {
                f"{name}: manifest version 1, model in m, outlines in mm": manifest.get(
                    "version"
                )
                == 1
                and manifest.get("units") == {"model": "m", "outlines": "mm"},
                f"{name}: two plate kinds, one member kind, nothing skipped": (
                    len(manifest["plates"]),
                    len(manifest["members"]),
                    export.get("skipped_count"),
                )
                == (2, 1, 0),
                f"{name}: every node of a plate or member carries its key": (
                    _nodes_name_their_keys(read)
                ),
                f"{name}: the member is the SHS, 1000 mm": (
                    "80" in str(manifest["members"][0]["profile"])
                    and abs(float(manifest["members"][0]["length"]) - 1000.0) < 0.5
                ),
                f"{name}: the member in {pieces // 2} piece(s)": len(
                    manifest["members"][0]["nodes"]
                )
                == pieces // 2,
                f"{name}: the member's code empty (an ISO profile has no Opus code)": manifest[
                    "members"
                ][0].get("code")
                == "",
                f"{name}: the reply counts what the file holds": (
                    export.get("plates"),
                    export.get("plate_pieces"),
                    export.get("members"),
                    export.get("member_pieces"),
                )
                == (
                    len(manifest["plates"]),
                    sum(len(p["nodes"]) for p in manifest["plates"]),
                    len(manifest["members"]),
                    sum(len(m["nodes"]) for m in manifest["members"]),
                ),
            }
        )
        checks.update(_plate_checks(name, manifest["plates"], pieces))
    if part_read:
        checks[f"part: the GLB's box is the bodies' tight box within {BOX_MM} mm"] = (
            _box_gap(part_read["box_mm"], tight) <= BOX_MM
        )
    if assembly_read:
        checks["assembly: two components, not turned, 3000 mm apart along x"] = (
            len(placed) == 2
            and not any(p["turned"] for p in placed)
            and abs(
                abs(placed[1]["offset_mm"][0] - placed[0]["offset_mm"][0]) - SPACING_MM
            )
            < 1e-6
        )
        checks[
            f"assembly: the box is the part's at each placement, within {BOX_MM} mm"
        ] = _box_gap(assembly_read["box_mm"], widened) <= BOX_MM
        checks["assembly: exported by model_path, the part active again"] = (
            _stem((assembly_reply.get("export") or {}).get("model")) == "web_model_pair"
            and _stem(active_after) == "web_model_weldment"
            and _stem((assembly_reply.get("export") or {}).get("reactivated"))
            == "web_model_weldment"
        )
    if sample is not None:
        reply = sample["reply"] or {}
        checks["sample: exported, with plates, no body skipped"] = (
            bool(reply.get("plates")) and reply.get("skipped_count") == 0
        )

    receipt.update(
        {
            "part": {
                "reply": part_reply.get("export"),
                "seconds": part_seconds,
                "glb_box_mm": part_read and part_read["box_mm"],
                "tight_box_mm": tight,
                "tight_box_method": summary.data.get("bounding_box_method"),
                "plates": part_read and part_read["manifest"]["plates"],
                "members": part_read and part_read["manifest"]["members"],
            },
            "assembly": {
                "reply": assembly_reply.get("export"),
                "seconds": assembly_seconds,
                "glb_box_mm": assembly_read and assembly_read["box_mm"],
                "expected_box_mm": widened,
                "components": placed,
                "active_after": active_after,
            },
            "sample": sample,
            "checks": checks,
            "passed": all(checks.values()),
        }
    )
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(
        json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, failed
