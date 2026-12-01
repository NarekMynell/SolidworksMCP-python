"""Holes steel would close: refused before they are made, and found after, on real SolidWorks.

Opus Test2 (2026-12-01): drain holes cut 12 mm from an L50x50x5 tie's heel
kept its root radius over a third of each hole (``hole_check``). Here, on
SolidWorks' own ISO angle iron 35 x 35 x 5 (root radius R 5, its tangent
10 mm from the heel):

1. The tie, along x with its height up: its box and its concave quarter
   round are read back (heel at y 0, z 0; the leg to z -35 at y 0-5; R 5 at
   y 10, z -10), so a library that draws it otherwise fails here first.
2. ``create_cuts``: two Ø8 drains centred on the root radius's tangent, cut
   5 mm deep across the leg: refused, nothing made (the feature count
   unchanged), with where to move each; at the place it gives: made.
3. ``create_plates``: a base plate under an SHS 80 x 80 x 5 column with a
   Ø22 hole under the column's wall: refused, nothing made; with its holes
   clear of the column: made.
4. ``check_joints``: clean with the moved drains; then an SHS laid under one
   drain (``create_structural_members`` checks no hole): that drain closed,
   by it, with where to move it.

Writes ``docs/proofs/hole-check.json`` before it asserts.
"""

from __future__ import annotations

import json
import math
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp.adapters import sw_type_info
from solidworks_mcp.adapters.solidworks.com_utils import as_list

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "hole-check.json"
ANGLE = {"standard": "iso", "profile_type": "angle iron", "size": "35 x 35 x 5"}
SHS = {"standard": "iso", "profile_type": "square tube", "size": "80 x 80 x 5"}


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


async def _tools(adapter: Any) -> dict[str, Any]:
    from fastmcp import FastMCP

    from solidworks_mcp.tools import register_tools

    mcp = FastMCP("hole-check-live")
    await register_tools(mcp, adapter, {})
    return {t.name: t.fn for t in await mcp.list_tools()}


def _rounds(adapter: Any, name: str) -> dict[str, Any]:
    """A body's box and its cylinder faces (radius, axis point, turn, concave), mm."""
    model = adapter.currentModel
    for raw in as_list(model.GetBodies2(0, True)):
        body = sw_type_info.flagged(raw, "IBody2")
        if str(body.Name) != name:
            continue
        rounds = []
        for item in as_list(body.GetFaces()):
            face = sw_type_info.flagged(item, "IFace2")
            if any(abs(c) > 1e-9 for c in face.Normal):
                continue
            surface = sw_type_info.flagged(face.GetSurface(), "ISurface")
            if not surface.IsCylinder():
                continue
            params = list(surface.CylinderParams)
            uv = list(face.GetUVBounds())
            rounds.append(
                {
                    "radius_mm": round(params[6] * 1000, 2),
                    "at_mm": [round(v * 1000, 2) for v in params[:3]],
                    "turn_deg": round(math.degrees(uv[1] - uv[0])),
                    "concave": bool(face.FaceInSurfaceSense()),
                }
            )
        return {
            "box_mm": [round(v * 1000, 2) for v in body.GetBodyBox()],
            "rounds": rounds,
        }
    return {}


async def _features(tools: dict[str, Any]) -> int:
    """How many features the open part has, from the feature tree's own audit."""
    audit = await tools["check_feature_tree"]({})
    assert audit["status"] == "success", audit
    return int(audit["audit"]["features"])


async def test_holes_the_steel_would_close(scratch: Any, tmp_path: Path) -> None:
    adapter = scratch.adapter
    tools = await _tools(adapter)
    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "solidworks": str(adapter._get_attr_or_call(adapter.swApp, "RevisionNumber")),
        "commit": _commit(),
        "visible": bool(adapter._get_attr_or_call(adapter.swApp, "Visible")),
    }
    checks: dict[str, bool] = {}
    try:
        assert (await tools["create_part"]({"name": "hole_check_tie"}))[
            "status"
        ] == "success"
        tie = await tools["create_structural_members"](
            {
                **ANGLE,
                "segments": [[0, 0, 0, 800, 0, 0]],
                "up": [0, 1, 0],
                "grouping": "each",
                "name": "Tie",
            }
        )
        assert tie["status"] == "success", tie
        shape = _rounds(adapter, "Tie")
        receipt["tie"] = shape
        root = [r for r in shape["rounds"] if r["concave"]]
        checks["the tie: heel at y 0, z 0, the leg to z -35"] = shape["box_mm"] == [
            0.0,
            0.0,
            -35.0,
            800.0,
            35.0,
            0.0,
        ]
        checks["the tie: one root radius, R 5 at y 10, z -10, a quarter round"] = (
            len(root) == 1
            and root[0]["radius_mm"] == 5.0
            and root[0]["at_mm"][1:] == [10.0, -10.0]
            and root[0]["turn_deg"] == 90
        )

        # 2. Drains on the root radius's tangent (its own y is -z: 10 mm from the heel).
        drains = {
            "name": "Tie drains",
            "origin": [400, 2.5, 0],
            "normal": [0, 1, 0],
            "x_axis": [1, 0, 0],
            "depth": 5,
            "holes": [{"diameter": 8, "positions": [[-200, 10], [200, 10]]}],
        }
        before = await _features(tools)
        started = time.perf_counter()
        refused = await tools["create_cuts"]({"cuts": [drains], "folder": "Drains"})
        refused_seconds = round(time.perf_counter() - started, 2)
        after = await _features(tools)
        message = str(refused.get("message"))
        receipt["drains_refused"] = {"reply": refused, "seconds": refused_seconds}
        checks["drains on the root radius: refused, typed"] = (
            refused.get("status") == "error"
            and refused.get("error_type") == "hole_not_clear"
        )
        checks[
            "drains on the root radius: both named, the steel running on past the cut"
        ] = (
            "2 of the 2 hole(s) would not be clear, so nothing was cut" in message
            and "Tie drains: the Ø8 hole at [-200, 10]" in message
            and "Tie drains: the Ø8 hole at [200, 10]" in message
            and "past the cut, on its -y side" in message
        )
        checks["drains on the root radius: nothing made"] = after == before
        moved_to = None
        marker = "Tie drains: the Ø8 hole at [-200, 10] is"
        if marker in message:
            tail = message.split(marker, 1)[1]
            if ", to [" in tail:
                moved_to = json.loads(
                    "[" + tail.split(", to [", 1)[1].split("]", 1)[0] + "]"
                )
        receipt["drains_moved_to"] = moved_to
        checks["drains: a place given, away from the root radius (its own +y)"] = bool(
            moved_to and moved_to[0] == -200 and moved_to[1] >= 14.0
        )
        if moved_to:
            moved = {
                **drains,
                "holes": [
                    {
                        "diameter": 8,
                        "positions": [[-200, moved_to[1]], [200, moved_to[1]]],
                    }
                ],
            }
            made = await tools["create_cuts"]({"cuts": [moved], "folder": "Drains"})
            receipt["drains_made"] = made
            checks["drains where it said: made"] = (
                made.get("status") == "success"
                and ((made.get("cuts") or {}).get("cuts") or [{}])[0].get("holes") == 2
            )

        # 3. A base plate under a column, one hole under its wall.
        column = await tools["create_structural_members"](
            {
                **SHS,
                "segments": [[1500, 0, 0, 1500, 1000, 0]],
                "up": [1, 0, 0],
                "name": "Column",
            }
        )
        assert column["status"] == "success", column
        plate = {
            "name": "Base plate",
            "mark": "BP-1",
            "thickness": 15,
            "width": 250,
            "height": 250,
            "origin": [1500, 0, 0],
            "normal": [0, -1, 0],
            "holes": [{"diameter": 22, "positions": [[40, 0], [-85, -85]]}],
        }
        before = await _features(tools)
        plate_refused = await tools["create_plates"]({"plates": [plate]})
        after = await _features(tools)
        plate_message = str(plate_refused.get("message"))
        receipt["plate_refused"] = plate_refused
        checks["a plate hole under the column's wall: refused, nothing made"] = (
            plate_refused.get("status") == "error"
            and "1 of the 2 hole(s) would not be clear, so nothing was added"
            in plate_message
            and "BP-1 Base plate: the Ø22 hole at [40, 0]" in plate_message
            and "Column lies on it, on its -x side" in plate_message
            and after == before
        )
        clear = {
            **plate,
            "holes": [{"diameter": 22, "positions": [[85, 85], [-85, -85]]}],
        }
        plate_made = await tools["create_plates"]({"plates": [clear]})
        receipt["plate_made"] = plate_made
        checks["the plate with its holes clear of the column: made"] = (
            plate_made.get("status") == "success"
        )

        # 4. The joint check: clean, then a tube laid under one drain; what
        # the holes add to it, and what the check itself costs a call.
        from solidworks_mcp.adapters.solidworks import hole_check, weldment_joints

        model = adapter.currentModel
        holes_of_drains = [
            hole_check.Hole(
                label=f"drain {x}",
                centre=(
                    x / 1000.0,
                    0.0025,
                    -moved_to[1] / 1000.0 if moved_to else -0.015,
                ),
                axis=(0.0, 1.0, 0.0),
                u=(1.0, 0.0, 0.0),
                v=(0.0, 0.0, -1.0),
                radius=0.004,
                slab=(-0.0025, 0.0025),
                cuts=True,
                rim=True,
            )
            for x in (200, 600)
        ]
        started = time.perf_counter()
        steel = hole_check.steel_of(sw_type_info.flagged(model, "IPartDoc"))
        hole_check.check(
            sw_type_info.flagged(model, "IModelDoc2"), holes_of_drains, steel
        )
        check_ms = round((time.perf_counter() - started) * 1000.0, 1)
        real = weldment_joints._holes
        weldment_joints._holes = lambda *a, **k: {  # type: ignore[assignment]
            "checked": True,
            "near_steel": 0,
            "closed_count": 0,
            "closed": [],
        }
        try:
            started = time.perf_counter()
            await tools["check_joints"]({})
            without_seconds = round(time.perf_counter() - started, 2)
        finally:
            weldment_joints._holes = real  # type: ignore[assignment]
        started = time.perf_counter()
        clean = await tools["check_joints"]({})
        clean_seconds = round(time.perf_counter() - started, 2)
        receipt["joints_clean"] = {"reply": clean, "seconds": clean_seconds}
        clean_holes = (clean.get("joints") or {}).get("holes") or {}
        checks["check_joints: the moved drains and the plate's holes are clear"] = (
            clean_holes.get("checked") is True and clean_holes.get("closed_count") == 0
        )
        listed = await tools["list_weldment_profiles"](
            {"query": "square tube", "standard": "iso"}
        )
        sizes = sorted(
            (m["size"] for m in (listed.get("profiles") or {}).get("matches", [])),
            key=lambda s: float(str(s).split("x")[0]),
        )
        small = sizes[0]
        width = float(small.split("x")[0])
        under = await tools["create_structural_members"](
            {
                "standard": "iso",
                "profile_type": "square tube",
                "size": small,
                "segments": [[600, -width / 2, 10, 600, -width / 2, -60]],
                "up": [0, 1, 0],
                "name": "Under",
            }
        )
        assert under["status"] == "success", under
        started = time.perf_counter()
        closed = await tools["check_joints"]({})
        closed_seconds = round(time.perf_counter() - started, 2)
        receipt["joints_closed"] = {
            "reply": closed,
            "seconds": closed_seconds,
            "under": small,
        }
        holes = (closed.get("joints") or {}).get("holes") or {}
        found = holes.get("closed") or []
        checks["check_joints: the drain over the tube is closed, by it"] = (
            holes.get("closed_count") == 1
            and len(found) == 1
            and found[0]["at_mm"][0] == 600.0
            and found[0]["diameter_mm"] == 8.0
            and any("Under" in name for name in found[0]["by"])
        )
        checks["check_joints: not clean, and says so"] = (
            closed.get("joints") or {}
        ).get("clean") is False and "1 closed hole(s)" in str(closed.get("message"))
        receipt["seconds"] = {
            "create_cuts refused (the whole call)": refused_seconds,
            "the check of two drains alone, ms": check_ms,
            "check_joints without the holes": without_seconds,
            "check_joints clean": clean_seconds,
            "check_joints with the closed drain": closed_seconds,
        }
    finally:
        receipt["checks"] = checks
        receipt["passed"] = bool(checks) and all(checks.values())
        RECEIPT.write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    assert receipt["passed"], {k: v for k, v in checks.items() if not v}
