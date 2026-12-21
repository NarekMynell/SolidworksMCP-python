"""export_flat_pattern on real SolidWorks: each blank's DXF, read back, against SolidWorks' own cut list.

Built by the test itself, saved to its own folder (the parts of
``test_live_sw_export_web_model_sheet_metal.py``):

a. An L bracket: a 100 x 60 x 2 mm base flange (radius 2, K 0.5), a 20 mm
   edge flange, two Ø10 holes. Exported folded, then without bend lines (a
   laser's file), then flattened (``set_flat_pattern``), then with a third
   hole not yet saved.
b. A U channel: a 200 x 80 x 2 base, 30 mm flanges both sides, a window cut
   across one bend and two Ø10 holes, exported before it was ever saved, and
   again once saved: the same file.
c. A part of two sheet-metal bodies (3 mm; a 25 mm flange at 90°, a 40 mm one
   at 120°): refused without ``body``, then each body's DXF.
d. An assembly holding the bracket, the channel, a plain 150 x 100 x 8 plate
   with a Ø18 hole, and a sub-assembly holding the bracket: each component's
   DXF with the assembly active (the one inside the sub-assembly by its path
   name), never opened in a window or activated; each the same file as its
   part's own export.

Each DXF is read by ezdxf and audited. Its cuts are closed contours on layer
0 and nothing else is there; its outline length, holes (count and lengths),
area, box and bends (count, lengths, angles, radii, which way) are checked
against SolidWorks' cut list for the part (``Cutting Length-Outer``,
``Cutting Length-Inner``, ``Cut Outs``, ``Bends``, ``Bounding Box
Area-Blank``, the box, the thickness: two decimals), against
``export_web_model``'s manifest plate of the same part (the same canonical
pose: the same outline, holes and bends), and against the tool's own reply.
After every export every open document is as it was (path, title, modified
state, update stamp, configuration, flat patterns, bodies), the active
document the same, no copy left open or in the temp folder, and no
SolidWorks window on screen.

Run it bound to a hidden SolidWorks of its own::

    python tests/live/hidden_solidworks.py -- python -m pytest tests/live/test_live_sw_export_flat_pattern.py -q

Writes ``docs/proofs/export-flat-pattern.json`` before it asserts.
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import ezdxf
import pytest

from tests.live.test_live_sw_export_glb import _commit
from tests.live.test_live_sw_export_web_model import _ok, _tools, read_web_model
from tests.live.test_live_sw_export_web_model_sheet_metal import (
    CUT_LIST_MM,
    WindowGuard,
    _cut_list,
    _flagged,
    _holes,
    _items,
    _number,
    _sheet,
    _state,
)

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "export-flat-pattern.json"
#: The DXF's numbers are the tool's own within this (mm): it writes ten decimals.
SAME_MM = 1e-3
#: The manifest's outlines are rounded to 0.1 µm.
MANIFEST_MM = 1e-3
#: A bend line's application data.
APP = "SOLIDWORKS_MCP"


def _po() -> Any:
    from solidworks_mcp.adapters.solidworks import plate_outline as po

    return po


def read_dxf(path: Path) -> dict[str, Any]:
    """What a blank's DXF holds, as ezdxf reads it: cuts, bend lines, notes, the rest."""
    po = _po()
    doc = ezdxf.readfile(path)
    auditor = doc.audit()
    cuts: list[tuple[int, list[tuple[float, float, float]]]] = []
    lines: list[dict[str, Any]] = []
    notes: list[str] = []
    other: list[str] = []
    for index, entity in enumerate(doc.modelspace()):
        layer, kind = entity.dxf.layer, entity.dxftype()
        if layer == "0" and kind == "POLYLINE" and entity.is_closed:
            loop = [
                (v.dxf.location.x, v.dxf.location.y, v.dxf.bulge)
                for v in entity.vertices
            ]
            cuts.append((index, loop))
        elif layer == "0" and kind == "CIRCLE":
            centre, radius = entity.dxf.center, entity.dxf.radius
            cuts.append(
                (
                    index,
                    [
                        (centre.x + radius, centre.y, 1.0),
                        (centre.x - radius, centre.y, 1.0),
                    ],
                )
            )
        elif layer in ("BEND_UP", "BEND_DOWN") and kind == "LINE":
            data = [tag.value for tag in entity.get_xdata(APP)]
            start, end = entity.dxf.start, entity.dxf.end
            lines.append(
                {
                    "layer": layer,
                    "length": round(math.dist((start.x, start.y), (end.x, end.y)), 2),
                    "direction": str(data[0]).lower(),
                    "angle": round(float(data[1]), 4),
                    "radius": round(float(data[2]), 4),
                }
            )
        elif layer == "BEND_NOTES" and kind == "TEXT":
            notes.append(entity.plain_text())
        else:
            other.append(f"{kind} on {layer}")
    ordered = sorted(cuts, key=lambda c: abs(po.loop_area(c[1])), reverse=True)
    outer = ordered[0][1] if ordered else []
    holes = [loop for _, loop in ordered[1:]]
    box = po.loop_box(outer) if outer else (0.0, 0.0, 0.0, 0.0)
    return {
        "version": doc.dxfversion,
        "audit": {"errors": len(auditor.errors), "fixes": len(auditor.fixes)},
        "layers": sorted({e.dxf.layer for e in doc.modelspace()}),
        "outline_last": bool(cuts) and ordered[0][0] == max(i for i, _ in cuts),
        "outer": outer,
        "holes": holes,
        "outline_mm": po.loop_length(outer) if outer else 0.0,
        "hole_lengths_mm": sorted(round(po.loop_length(h), 3) for h in holes),
        "holes_mm": sum(po.loop_length(h) for h in holes),
        "area_mm2": abs(po.loop_area(outer)) - sum(abs(po.loop_area(h)) for h in holes)
        if outer
        else 0.0,
        "size_mm": sorted([box[2] - box[0], box[3] - box[1]], reverse=True),
        "bends": lines,
        "notes": notes,
        "other": other,
        "bytes": path.stat().st_size,
    }


def _bend_key(bend: dict[str, Any]) -> tuple[float, float, float]:
    return (-bend["length"], bend["angle"], bend["radius"])


def _summary(dxf: dict[str, Any]) -> dict[str, Any]:
    """A DXF's numbers for the receipt (no outlines)."""
    keep = ("version", "audit", "layers", "outline_mm", "hole_lengths_mm", "holes_mm",
            "area_mm2", "size_mm", "bends", "notes", "other", "bytes")  # fmt: skip
    found = {key: dxf[key] for key in keep}
    for key in ("outline_mm", "holes_mm", "area_mm2"):
        found[key] = round(found[key], 3)
    found["size_mm"] = [round(v, 3) for v in found["size_mm"]]
    found["holes"] = len(dxf["holes"])
    return found


def against_file(
    name: str, dxf: dict[str, Any], bend_lines: bool = True
) -> dict[str, bool]:
    """A DXF on its own: readable R12, audit clean, nothing but closed cuts on layer 0."""
    layers = ["0", *(["BEND_NOTES"] if dxf["bends"] else [])]
    layers += sorted({b["layer"] for b in dxf["bends"]})
    return {
        f"{name}: ezdxf reads it as R12, its audit finds nothing to fix": dxf["version"]
        == "AC1009"
        and dxf["audit"] == {"errors": 0, "fixes": 0},
        f"{name}: nothing but closed cuts on layer 0, the outline cut last": not dxf[
            "other"
        ]
        and dxf["outline_last"],
        f"{name}: layers {dxf['layers']}": dxf["layers"] == sorted(layers)
        and (bend_lines or dxf["layers"] == ["0"]),
        f"{name}: a note per bend line": len(dxf["notes"]) == len(dxf["bends"]),
    }


def against_reply(
    name: str, dxf: dict[str, Any], data: dict[str, Any]
) -> dict[str, bool]:
    """A DXF against the numbers the tool's reply gives for it."""
    bends = [
        {k: b[k] for k in ("length", "angle", "radius", "direction")}
        for b in dxf["bends"]
    ]
    written = data["bends"] if "BEND_NOTES" in data["layers"] else []
    return {
        f"{name}: the reply's numbers are the file's": abs(dxf["outline_mm"] - data["outline_mm"])
        <= SAME_MM
        and abs(dxf["holes_mm"] - data["holes_mm"]) <= SAME_MM
        and len(dxf["holes"]) == data["holes"]
        and abs(dxf["area_mm2"] - data["area_mm2"]) <= 0.01
        and all(abs(a - b) <= SAME_MM for a, b in zip(dxf["size_mm"], data["size_mm"], strict=True))
        and sorted(bends, key=_bend_key) == sorted(written, key=_bend_key)
        and data["layers"] == [layer for layer in ("0", "BEND_UP", "BEND_DOWN", "BEND_NOTES") if layer in dxf["layers"]],
    }  # fmt: skip


def against_cut_list(
    name: str, dxf: dict[str, Any], data: dict[str, Any], item: dict[str, Any]
) -> dict[str, bool]:
    """A DXF against SolidWorks' own numbers for its sheet-metal cut-list item."""
    listed = sorted(
        (
            v
            for v in (
                _number(item["Bounding Box Length"]),
                _number(item["Bounding Box Width"]),
            )
            if v is not None
        ),
        reverse=True,
    )
    return {
        f"{name}: outline {dxf['outline_mm']:.3f} mm, the cut list's {item['Cutting Length-Outer']}": abs(
            dxf["outline_mm"] - (_number(item["Cutting Length-Outer"]) or -1.0)
        ) <= CUT_LIST_MM,
        f"{name}: {len(dxf['holes'])} holes, {dxf['holes_mm']:.3f} mm, the cut list's {item['Cut Outs']} and {item['Cutting Length-Inner']}": abs(
            dxf["holes_mm"] - (_number(item["Cutting Length-Inner"]) or 0.0)
        ) <= CUT_LIST_MM and len(dxf["holes"]) == int(_number(item["Cut Outs"]) or 0),
        f"{name}: area {dxf['area_mm2']:.3f} mm², the cut list's {item['Bounding Box Area-Blank']}": abs(
            dxf["area_mm2"] - (_number(item["Bounding Box Area-Blank"]) or -1.0)
        ) <= CUT_LIST_MM,
        f"{name}: {len(dxf['bends'])} bend line(s), the cut list's {item['Bends']}": len(dxf["bends"])
        == int(_number(item["Bends"]) or 0),
        f"{name}: box {[round(v, 3) for v in dxf['size_mm']]}, the cut list's {listed}": len(listed) == 2
        and all(abs(a - b) <= CUT_LIST_MM for a, b in zip(dxf["size_mm"], listed, strict=True)),
        f"{name}: thickness {data['thickness_mm']}, the cut list's {item['Sheet Metal Thickness']}": abs(
            data["thickness_mm"] - (_number(item["Sheet Metal Thickness"]) or -1.0)
        ) <= CUT_LIST_MM,
    }  # fmt: skip


def _hole_keys(holes: list[list[Any]]) -> list[tuple[float, float, float, float]]:
    """Holes by their box's middle, area and length: comparable however a circle is written."""
    po = _po()
    keys = []
    for hole in holes:
        loop = [tuple(v) for v in hole]
        box = po.loop_box(loop)
        keys.append(
            (
                (box[0] + box[2]) / 2.0,
                (box[1] + box[3]) / 2.0,
                abs(po.loop_area(loop)),
                po.loop_length(loop),
            )
        )
    return sorted(keys)


def against_manifest(
    name: str, dxf: dict[str, Any], plate: dict[str, Any] | None
) -> dict[str, bool]:
    """A DXF against export_web_model's manifest plate of the same part: one pose, one outline."""
    if plate is None:
        return {f"{name}: export_web_model lists the plate": False}
    outer = plate["outer"]
    same_outer = len(outer) == len(dxf["outer"]) and all(
        abs(a[0] - b[0]) <= MANIFEST_MM
        and abs(a[1] - b[1]) <= MANIFEST_MM
        and abs(a[2] - b[2]) <= 1e-6
        for a, b in zip(dxf["outer"], outer, strict=False)
    )
    holes = _hole_keys(dxf["holes"])
    listed = _hole_keys(plate["holes"])
    same_holes = len(holes) == len(listed) and all(
        all(abs(x - y) <= MANIFEST_MM for x, y in zip(a, b, strict=True))
        for a, b in zip(holes, listed, strict=True)
    )
    bends = sorted(
        ({k: b[k] for k in ("length", "angle", "radius")} for b in dxf["bends"]),
        key=lambda b: (-b["length"], b["angle"], b["radius"]),
    )
    return {
        f"{name}: the manifest's outline, vertex by vertex": same_outer,
        f"{name}: the manifest's holes": same_holes,
        f"{name}: the manifest's bends {plate.get('bends', [])}": bends == plate.get("bends", []),
    }  # fmt: skip


async def test_flat_patterns_in_a_hidden_solidworks(
    scratch: Any, tmp_path: Path
) -> None:
    """Bound to the test's own SolidWorks (hidden_solidworks.py), it runs hidden
    and draws no view, as a PC agent's does."""
    pid = os.getenv("SOLIDWORKS_MCP_PID", "").strip()
    if pid.isdigit():
        with WindowGuard(int(pid)) as guard:
            await _run(scratch, tmp_path, guard)
    else:
        await _run(scratch, tmp_path, None)


async def _run(scratch: Any, tmp_path: Path, guard: WindowGuard | None) -> None:
    adapter = scratch.adapter
    tools = await _tools(adapter)
    shown: list[list[str]] = []
    exports: list[dict[str, Any]] = []
    checks: dict[str, bool] = {}
    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "solidworks": str(adapter._get_attr_or_call(adapter.swApp, "RevisionNumber")),
        "commit": _commit(),
        "hidden": guard is not None,
        "pauses_s": {
            name: os.getenv(name)
            for name in (
                "SOLIDWORKS_MCP_COM_SETTLE_SECONDS",
                "SOLIDWORKS_MCP_DOC_SETTLE_SECONDS",
            )
        },
    }
    folder = tmp_path / "models"
    folder.mkdir()
    out = tmp_path / "dxf"

    def save(name: str) -> str:
        path = str(folder / name)
        scratch.written_files.append(path)
        return path

    async def export(
        name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """One export: its reply, its DXF read back, every document as it was, no window shown."""
        target = out / f"{name}.dxf"
        if guard is not None:
            shown.append(guard.visible())
        before = _state(adapter)
        started = time.perf_counter()
        reply = await tools["export_flat_pattern"](
            {"file_path": str(target), **arguments}
        )
        seconds = round(time.perf_counter() - started, 3)
        after = _state(adapter)
        if guard is not None:
            shown.append(guard.visible())
        checks[
            f"{name}: every open document as it was, the active one too, no copy left"
        ] = before == after
        dxf = (
            read_dxf(target)
            if reply.get("status") == "success" and target.is_file()
            else None
        )
        exports.append(
            {
                "name": name,
                "arguments": arguments,
                "seconds": seconds,
                "status": reply.get("status"),
                "error_type": reply.get("error_type"),
                "message": reply.get("message"),
                "reply": {
                    k: v
                    for k, v in (reply.get("data") or {}).items()
                    if k != "file_path"
                },
                "dxf": _summary(dxf) if dxf else None,
            }
        )
        return reply, dxf

    async def manifest_plates(name: str) -> list[dict[str, Any]]:
        """export_web_model's plates of the active part."""
        target = tmp_path / f"{name}.glb"
        _ok(await tools["export_web_model"]({"file_path": str(target)}))
        return list(read_web_model(target)["manifest"]["plates"])

    # a. The L bracket.
    _ok(await tools["create_part"]({"name": "fp_bracket"}))
    await _sheet(tools, "bracket", -50, -30, 50, 30, 2)
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, 30], "length": 20}))
    await _holes(tools, [0, 0, 0], [(-30.0, 0.0), (30.0, 0.0)], 5)
    bracket = save("fp_bracket.SLDPRT")
    _ok(await tools["save_as"]({"file_path": bracket}))
    bracket_item = _cut_list(adapter, adapter.currentModel)[0]
    (bracket_plate,) = await manifest_plates("bracket")
    reply, dxf = await export("a_bracket", {})
    checks["a: the bracket exported"] = (
        reply.get("status") == "success" and dxf is not None
    )
    if dxf:
        data = reply["data"]
        checks.update(against_file("a", dxf))
        checks.update(against_reply("a", dxf, data))
        checks.update(against_cut_list("a", dxf, data, bracket_item))
        checks.update(against_manifest("a", dxf, bracket_plate))
        checks["a: one bend, 100 mm, 90°, R2, from a sheet-metal flat pattern"] = [
            {k: b[k] for k in ("length", "angle", "radius")} for b in dxf["bends"]
        ] == [{"length": 100.0, "angle": 90.0, "radius": 2.0}] and data[
            "source"
        ] == "flat_pattern"
    folded = dxf
    reply, laser = await export("a_bracket_laser", {"bend_lines": False})
    if laser and folded:
        checks.update(against_file("a, laser", laser, bend_lines=False))
        checks["a, laser: the same cuts, no bend line"] = (
            laser["outer"] == folded["outer"]
            and laser["holes"] == folded["holes"]
            and not laser["bends"]
            and reply["data"]["layers"] == ["0"]
        )
    _ok(await tools["set_flat_pattern"]({"flat": True}))
    reply, flat = await export("a_bracket_flattened", {})
    if flat and folded:
        checks[
            "a, flattened: the same blank and bend as folded, the part left flattened"
        ] = (
            flat["outer"] == folded["outer"]
            and flat["holes"] == folded["holes"]
            and flat["bends"] == folded["bends"]
        )
    _ok(await tools["set_flat_pattern"]({"flat": False}))
    # A third hole, not saved: the file has it, the part stays modified.
    await _holes(tools, [0, 0, 0], [(0.0, 15.0)], 4)
    unsaved_state = _state(adapter)
    reply, unsaved = await export("a_bracket_unsaved_hole", {})
    checks["a, unsaved: the third hole is cut, the part still modified"] = (
        bool(unsaved)
        and len(unsaved["holes"]) == 3
        and unsaved_state["documents"][unsaved_state["active"]]["modified"] is True
    )
    _ok(await tools["save_file"]())

    # b. The U channel, exported before it was ever saved.
    _ok(await tools["create_part"]({"name": "fp_channel"}))
    await _sheet(tools, "channel", -100, -40, 100, 40, 2)
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, 40], "length": 30}))
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, -40], "length": 30}))
    _ok(await tools["create_sketch"]({"plane": "Right"}))
    _ok(await tools["add_rectangle"]({"x1": 30, "y1": -5, "x2": 50, "y2": 8}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_cut_extrude"]({"depth": 20, "both_directions": True}))
    await _holes(tools, [0, 0, 0], [(-60.0, 0.0), (60.0, 0.0)], 5)
    never_saved = not str(_flagged(adapter.currentModel, "IModelDoc2").GetPathName())
    reply, before_save = await export("b_channel_never_saved", {})
    checks["b: a part never saved exports"] = never_saved and bool(before_save)
    channel = save("fp_channel.SLDPRT")
    _ok(await tools["save_as"]({"file_path": channel}))
    channel_item = _cut_list(adapter, adapter.currentModel)[0]
    (channel_plate,) = await manifest_plates("channel")
    reply, dxf = await export("b_channel", {})
    if dxf:
        data = reply["data"]
        checks.update(against_file("b", dxf))
        checks.update(against_reply("b", dxf, data))
        checks.update(against_cut_list("b", dxf, data, channel_item))
        checks.update(against_manifest("b", dxf, channel_plate))
        checks["b: two bends, each 200 mm (the window's one whole), 90°, R2"] = [
            {k: b[k] for k in ("length", "angle", "radius")} for b in dxf["bends"]
        ] == [{"length": 200.0, "angle": 90.0, "radius": 2.0}] * 2
        checks["b: saved, the same file as never saved"] = (
            out / "b_channel.dxf"
        ).read_bytes() == (out / "b_channel_never_saved.dxf").read_bytes()

    # c. Two sheet-metal bodies in one part.
    _ok(await tools["create_part"]({"name": "fp_two_bodies"}))
    await _sheet(tools, "first", 0, 0, 100, 60, 3)
    await _sheet(tools, "second", 200, 0, 320, 50, 3)
    _ok(await tools["add_edge_flange"]({"edge_point": [50, 0, -60], "length": 25}))
    _ok(
        await tools["add_edge_flange"](
            {"edge_point": [260, 0, 0], "length": 40, "angle": 120}
        )
    )
    two = save("fp_two_bodies.SLDPRT")
    _ok(await tools["save_as"]({"file_path": two}))
    two_items = _cut_list(adapter, adapter.currentModel)
    two_plates = await manifest_plates("two_bodies")
    part = _flagged(adapter.currentModel, "IPartDoc")
    names = [str(_flagged(b, "IBody2").Name) for b in _items(part.GetBodies2(0, True))]
    reply, _ = await export("c_two_bodies_unnamed", {})
    checks["c: without body, refused naming both bodies"] = (
        reply.get("error_type") == "invalid_input"
        and all(name in (reply.get("message") or "") for name in names)
        and len(names) == 2
    )
    for index, name in enumerate(names):
        reply, dxf = await export(f"c_body_{index + 1}", {"body": name})
        if not dxf:
            checks[f"c, {name}: exported"] = False
            continue
        data = reply["data"]
        item = next(
            (i for i in two_items if name in i["bodies"]),
            None,
        )
        plate = next(
            (
                p
                for p in two_plates
                if abs(max(p["size"]) - dxf["size_mm"][0]) <= MANIFEST_MM
            ),
            None,
        )
        checks[f"c, {name}: its cut-list item is found"] = item is not None
        checks.update(against_file(f"c, {name}", dxf))
        checks.update(against_reply(f"c, {name}", dxf, data))
        if item is not None:
            checks.update(against_cut_list(f"c, {name}", dxf, data, item))
        checks.update(against_manifest(f"c, {name}", dxf, plate))
    bends_c = sorted(
        e["dxf"]["bends"][0]["length"]
        for e in exports
        if e["name"].startswith("c_body") and e["dxf"]
    )
    checks["c: one 100 mm bend at 90°, one 120 mm at 120°"] = bends_c == [100.0, 120.0]

    # d. An assembly: its components' blanks, the assembly staying active.
    _ok(await tools["create_part"]({"name": "fp_plate"}))
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 0, "y1": 0, "x2": 150, "y2": 100}))
    _ok(await tools["add_circle"]({"center_x": 75, "center_y": 50, "radius": 9}))
    _ok(await tools["exit_sketch"]())
    _ok(await tools["create_extrusion"]({"depth": 8}))
    plate_path = save("fp_plate.SLDPRT")
    _ok(await tools["save_as"]({"file_path": plate_path}))
    reply, plate_dxf = await export("d_plate_part", {})
    if plate_dxf:
        data = reply["data"]
        checks.update(against_file("d, plate", plate_dxf))
        checks.update(against_reply("d, plate", plate_dxf, data))
        checks["d, plate: its largest face, 150 x 100 less a Ø18 hole, 8 mm"] = (
            data["source"] == "face"
            and all(abs(a - b) <= SAME_MM for a, b in zip(plate_dxf["size_mm"], [150.0, 100.0], strict=True))
            and abs(plate_dxf["area_mm2"] - (15000.0 - math.pi * 81.0)) <= 0.01
            and plate_dxf["hole_lengths_mm"] == [round(18.0 * math.pi, 3)]
            and abs(data["thickness_mm"] - 8.0) <= SAME_MM
            and not plate_dxf["bends"]
        )  # fmt: skip
    assert (await adapter.create_assembly()).is_success
    assert (await adapter.insert_component(bracket, 0.0, 0.0, 0.0)).is_success
    sub = save("fp_sub.SLDASM")
    assert (await adapter.save_file(sub)).is_success
    assert (await adapter.create_assembly()).is_success
    for path, x in (
        (bracket, 0.0),
        (channel, 300.0),
        (plate_path, 700.0),
        (sub, 1100.0),
    ):
        assert (await adapter.insert_component(path, x, 0.0, 0.0)).is_success
    assembly = save("fp_assembly.SLDASM")
    assert (await adapter.save_file(assembly)).is_success
    model = _flagged(adapter.currentModel, "IAssemblyDoc")
    component_names = sorted(
        str(_flagged(c, "IComponent2").Name2)
        for c in _items(model.GetComponents(False))
    )
    receipt["assembly_components"] = component_names
    nested = next((n for n in component_names if "/" in n), None)
    checks[f"d: the sub-assembly's bracket is named by its path, {nested}"] = (
        nested is not None and nested.split("/")[-1].startswith("fp_bracket")
    )
    wanted = {
        "d_bracket_component": ("fp_bracket-1", "a_bracket_unsaved_hole"),
        "d_channel_component": ("fp_channel-1", "b_channel"),
        "d_plate_component": ("fp_plate-1", "d_plate_part"),
        "d_nested_bracket_component": (
            nested or "fp_sub-1/fp_bracket-1",
            "a_bracket_unsaved_hole",
        ),
    }
    for name, (component, own) in wanted.items():
        reply, dxf = await export(name, {"component": component})
        checks[f"d, {component}: exported, the same file as its part's own export"] = (
            dxf is not None
            and (out / f"{name}.dxf").read_bytes() == (out / f"{own}.dxf").read_bytes()
            and (reply.get("data") or {}).get("component") == component
        )
        if dxf:
            checks.update(against_file(f"d, {component}", dxf))
            checks.update(against_reply(f"d, {component}", dxf, reply["data"]))
    reply, _ = await export("d_missing_component", {"component": "fp_nothing-1"})
    checks["d: a component not there is not_found, naming those there"] = reply.get(
        "error_type"
    ) == "not_found" and "fp_channel-1" in (reply.get("message") or "")
    reply, _ = await export("d_assembly_without_component", {})
    checks["d: an assembly without component is the wrong document"] = (
        reply.get("error_type") == "wrong_document_type"
    )

    if guard is not None:
        checks["SolidWorks hidden: no window on screen at any export"] = bool(
            shown
        ) and not any(shown)
    receipt["windows_on_screen_at_exports"] = shown
    receipt["cut_lists"] = {
        "bracket": bracket_item,
        "channel": channel_item,
        "two_bodies": two_items,
    }
    seconds = [e["seconds"] for e in exports if e["status"] == "success"]
    receipt.update(
        {
            "exports": exports,
            "seconds": {"fastest": min(seconds), "slowest": max(seconds), "count": len(seconds)},
            "state_after": _state(adapter),
            "checks": checks,
            "passed": all(checks.values()),
        }
    )  # fmt: skip
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(
        json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, failed
