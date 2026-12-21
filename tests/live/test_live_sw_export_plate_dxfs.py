"""export_plate_dxfs on real SolidWorks, hidden as a PC agent's runs it: every plate's DXF read back.

Built by the test itself, saved to its own folder:

a. A weldment frame of SHS 80 x 80 x 5 (four columns, four beams) with four
   base plates 250 x 250 x 15 (four Ø22 holes each: one cut-list item of
   four), a tilted 10 mm gusset (two Ø14 holes), a 6 mm lug extruded from a
   slot (two lines and two half circles, a Ø10 hole: a body of its own, no
   mark), a 4 mm plate with R15 corners and a slotted hole, a flat 2 mm
   sheet-metal plate with a Ø10 hole, and a 2 mm bent angle (a base flange
   from an open L, 100 mm deep: its bend is a SketchBend).
   Exported once saved, with a body feature selected; again into the same
   folder (the same bytes, nothing removed); and without bend lines.
b. A sheet-metal part, the L bracket of export_flat_pattern's live test: its
   file is export_flat_pattern's, byte for byte.
c. A part of one plate made by create_plates; then a third hole cut in it
   and not saved (the file has it, the part stays modified).
d. A plain plate part, no cut list: 150 x 100 x 8 with a Ø18 hole.
e. Twins (two plates, one cut-list item), then the cut list left behind: its
   automatic update off, a hole cut in one twin, a plate extruded beside them.
f. Refusals: a part never saved; an assembly.

Each DXF is read by ezdxf and audited: R12, nothing but closed cuts on layer
0, the outline cut last, the layers the reply names; its outline length,
holes, area and box as the plate was drawn, as the tool's reply gives them,
as SolidWorks gives the face's area, as export_web_model's manifest has the
plate (the same canonical pose: the same outline, holes and bends), and a
bent blank's as its sheet-metal cut-list item gives them. After every export
every open document is as it was (path, title, modified state, update stamp,
configuration, flat patterns, bodies, the active one, the selection), no
copy is left, and no SolidWorks window is on screen.

Run it bound to a hidden SolidWorks of its own::

    python tests/live/hidden_solidworks.py -- python -m pytest tests/live/test_live_sw_export_plate_dxfs.py -q

Writes ``docs/proofs/export-plate-dxfs.json`` before it asserts.
"""

from __future__ import annotations

import csv
import json
import math
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import ezdxf
import pytest

from tests.live.test_live_sw_export_flat_pattern import (
    against_cut_list,
    against_file,
    against_manifest,
    against_reply,
    read_dxf,
)
from tests.live.test_live_sw_export_glb import _commit
from tests.live.test_live_sw_export_web_model import _ok, _tools, read_web_model
from tests.live.test_live_sw_export_web_model_sheet_metal import (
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
RECEIPT = ROOT / "docs" / "proofs" / "export-plate-dxfs.json"
SHS = {"standard": "iso", "profile_type": "square tube", "size": "80 x 80 x 5"}
#: A size or length as drawn, mm; an area, mm².
DRAWN_MM, DRAWN_MM2 = 1e-3, 0.01
#: SolidWorks' face area is given to 0.1 mm².
FACE_MM2 = 0.06
#: What a reply's file entry says of its DXF (export_flat_pattern's summary).
REPLY_KEYS = (
    "outline_mm",
    "holes_mm",
    "holes",
    "area_mm2",
    "size_mm",
    "bends",
    "layers",
)


def _circle(diameter: float) -> float:
    return round(math.pi * diameter, 3)


#: Each plate as drawn: size, area, outline length, hole lengths, thickness, quantity.
PLATES: dict[str, dict[str, Any]] = {
    "BP-1": {
        "size": [250.0, 250.0],
        "area": 62500.0 - 4 * math.pi * 11.0**2,
        "outline": 1000.0,
        "holes": [_circle(22.0)] * 4,
        "thickness": 15.0,
        "quantity": 4,
    },
    "GP-1": {
        "size": [200.0, 120.0],
        "area": 21600.0 - 2 * math.pi * 7.0**2,
        "outline": 480.0 + math.hypot(40.0, 120.0),
        "holes": [_circle(14.0)] * 2,
        "thickness": 10.0,
        "quantity": 1,
    },
    "lug": {
        "size": [140.0, 40.0],
        "area": 4000.0 + math.pi * 20.0**2 - math.pi * 5.0**2,
        "outline": 200.0 + math.pi * 40.0,
        "holes": [_circle(10.0)],
        "thickness": 6.0,
        "quantity": 1,
    },
    "rounded": {
        "size": [200.0, 100.0],
        "area": 20000.0 - (4.0 - math.pi) * 15.0**2 - (80.0 * 20.0 + math.pi * 10.0**2),
        "outline": 2 * 170.0 + 2 * 70.0 + 2 * math.pi * 15.0,
        "holes": [round(160.0 + math.pi * 20.0, 3)],
        "thickness": 4.0,
        "quantity": 1,
    },
    "sheet": {
        "size": [100.0, 60.0],
        "area": 6000.0 - math.pi * 5.0**2,
        "outline": 320.0,
        "holes": [_circle(10.0)],
        "thickness": 2.0,
        "quantity": 1,
    },
    "SP-1": {
        "size": [300.0, 300.0],
        "area": 90000.0 - 2 * math.pi * 9.0**2,
        "outline": 1200.0,
        "holes": [_circle(18.0)] * 2,
        "thickness": 20.0,
        "quantity": 1,
    },
    "plain": {
        "size": [150.0, 100.0],
        "area": 15000.0 - math.pi * 9.0**2,
        "outline": 500.0,
        "holes": [_circle(18.0)],
        "thickness": 8.0,
        "quantity": 1,
    },
    "T-1": {
        "size": [200.0, 100.0],
        "area": 20000.0 - 2 * math.pi * 7.0**2,
        "outline": 600.0,
        "holes": [_circle(14.0)] * 2,
        "thickness": 10.0,
        "quantity": 1,
    },
    "T-2": {
        "size": [200.0, 100.0],
        "area": 20000.0 - 2 * math.pi * 7.0**2 - math.pi * 10.0**2,
        "outline": 600.0,
        "holes": sorted([_circle(14.0)] * 2 + [_circle(20.0)]),
        "thickness": 10.0,
        "quantity": 1,
    },
    "added": {
        "size": [120.0, 100.0],
        "area": 12000.0,
        "outline": 440.0,
        "holes": [],
        "thickness": 5.0,
        "quantity": 1,
    },
}


def as_drawn(
    name: str, dxf: dict[str, Any], entry: dict[str, Any], plate: str
) -> dict[str, bool]:
    """A DXF and its reply entry against the plate as the test drew it."""
    want = PLATES[plate]
    return {
        f"{name}: {plate} as drawn, {want['size']} mm, {len(want['holes'])} hole(s), "
        f"{want['thickness']} mm thick, {want['quantity']} to cut": all(
            abs(a - b) <= DRAWN_MM for a, b in zip(dxf["size_mm"], want["size"], strict=True)
        )
        and abs(dxf["area_mm2"] - want["area"]) <= DRAWN_MM2
        and abs(dxf["outline_mm"] - want["outline"]) <= DRAWN_MM
        and dxf["hole_lengths_mm"] == want["holes"]
        and abs(entry.get("thickness_mm", -1.0) - want["thickness"]) <= DRAWN_MM
        and entry.get("quantity") == want["quantity"],
    }  # fmt: skip


def _selection(adapter: Any) -> list[int]:
    """The active document's selection: each selected object's ``swSelectType_e``."""
    model = _flagged(adapter.swApp.ActiveDoc, "IModelDoc2")
    manager = _flagged(model.SelectionManager, "ISelectionMgr")
    count = int(manager.GetSelectedObjectCount2(-1))
    return [int(manager.GetSelectedObjectType3(i, -1)) for i in range(1, count + 1)]


def _snapshot(adapter: Any) -> dict[str, Any]:
    state = _state(adapter)
    state["selection"] = _selection(adapter)
    return state


def _changes(before: Any, after: Any, path: str = "") -> list[str]:
    """What differs between two snapshots, as ``/path: before -> after`` lines."""
    if isinstance(before, dict) and isinstance(after, dict):
        found: list[str] = []
        for key in sorted(set(before) | set(after), key=str):
            found += _changes(before.get(key), after.get(key), f"{path}/{key}")
        return found
    return [] if before == after else [f"{path}: {before!r} -> {after!r}"]


def _raw(path: Path) -> dict[str, Any]:
    """What any DXF holds, whoever wrote it: version, units, entities by kind and layer."""
    doc = ezdxf.readfile(path)
    counts: dict[str, int] = {}
    for entity in doc.modelspace():
        key = f"{entity.dxftype()} on {entity.dxf.layer}"
        counts[key] = counts.get(key, 0) + 1
    return {
        "version": doc.dxfversion,
        "insunits": doc.header.get("$INSUNITS"),
        "entities": counts,
    }


def _summary(dxf: dict[str, Any]) -> dict[str, Any]:
    keep = ("version", "audit", "layers", "outline_mm", "hole_lengths_mm", "holes_mm",
            "area_mm2", "size_mm", "bends", "notes", "other", "bytes")  # fmt: skip
    found = {key: dxf[key] for key in keep}
    for key in ("outline_mm", "holes_mm", "area_mm2"):
        found[key] = round(found[key], 3)
    found["size_mm"] = [round(v, 3) for v in found["size_mm"]]
    found["holes"] = len(dxf["holes"])
    return found


def _root_folder(model: Any) -> Any:
    """The part's Solid Bodies folder, as an ``IBodyFolder``."""
    feature = _flagged(model, "IModelDoc2").FirstFeature()
    while feature is not None:
        feature = _flagged(feature, "IFeature")
        if feature.GetTypeName2() == "SolidBodyFolder":
            return _flagged(feature.GetSpecificFeature2(), "IBodyFolder")
        feature = feature.GetNextFeature()
    raise AssertionError("no Solid Bodies folder")


def _body(model: Any, name: str) -> Any:
    part = _flagged(model, "IPartDoc")
    for raw in _items(part.GetBodies2(0, False)):
        body = _flagged(raw, "IBody2")
        if str(body.Name) == name:
            return body
    raise AssertionError(f"no body {name}")


def _face_area_mm2(adapter: Any, model: Any, body_name: str) -> float:
    """SolidWorks' own area of a body's largest planar face, mm² (IFace2::GetArea)."""
    best = 0.0
    for raw in _items(_body(model, body_name).GetFaces()):
        face = _flagged(raw, "IFace2")
        surface = _flagged(face.GetSurface(), "ISurface")
        if bool(surface.IsPlane()):
            best = max(best, float(face.GetArea()) * 1e6)
    return best


async def test_plate_dxfs_in_a_hidden_solidworks(scratch: Any, tmp_path: Path) -> None:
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
    measured: dict[str, Any] = {}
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

    def save(name: str) -> str:
        path = str(folder / name)
        scratch.written_files.append(path)
        return path

    async def export(
        name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """One export: its reply, each DXF read back by file name, every document as it was, no window shown."""
        if guard is not None:
            shown.append(guard.visible())
        before = _snapshot(adapter)
        started = time.perf_counter()
        reply = await tools["export_plate_dxfs"](arguments)
        seconds = round(time.perf_counter() - started, 3)
        after = _snapshot(adapter)
        if guard is not None:
            shown.append(guard.visible())
        changed = _changes(before, after)
        checks[
            f"{name}: every open document as it was (the active one, its selection), no copy left"
        ] = not changed
        data = reply.get("dxfs") or {}
        read: dict[str, dict[str, Any]] = {}
        raw: dict[str, Any] = {}
        for entry in data.get("files") or []:
            path = Path(entry["file"])
            if path.is_file():
                read[path.name] = read_dxf(path)
                raw[path.name] = _raw(path)
        exports.append(
            {
                "name": name,
                "arguments": {k: v for k, v in arguments.items() if k != "output_dir"},
                "seconds": seconds,
                "status": reply.get("status"),
                "error_type": reply.get("error_type"),
                "message": reply.get("message"),
                "warning": reply.get("warning"),
                "changes": changed,
                "files": [
                    {
                        **{k: v for k, v in entry.items() if k != "file"},
                        "name": Path(entry["file"]).name,
                        "dxf": _summary(read[Path(entry["file"]).name])
                        if Path(entry["file"]).name in read
                        else None,
                        "raw": raw.get(Path(entry["file"]).name),
                    }
                    for entry in data.get("files") or []
                ],
                "skipped": data.get("skipped"),
                "removed": [Path(p).name for p in data.get("removed") or []],
                "grouped_by_shape": data.get("grouped_by_shape"),
            }
        )
        return reply, read

    def entries(reply: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """The reply's files by file name."""
        return {
            Path(entry["file"]).name: entry
            for entry in (reply.get("dxfs") or {}).get("files") or []
        }

    def judge(
        name: str,
        reply: dict[str, Any],
        read: dict[str, dict[str, Any]],
        names: list[str],
        drawn: dict[str, str],
    ) -> None:
        """Every file the reply lists: readable, a laser's, as its reply says; those in ``drawn`` as drawn."""
        files = entries(reply)
        checks[f"{name}: succeeded, writing {sorted(names)}"] = reply.get(
            "status"
        ) == "success" and sorted(files) == sorted(names)
        for file, entry in files.items():
            dxf = read.get(file)
            if dxf is None:
                checks[f"{name}, {file}: written"] = False
                continue
            checks.update(against_file(f"{name}, {file}", dxf))
            if all(key in entry for key in REPLY_KEYS):
                checks.update(against_reply(f"{name}, {file}", dxf, entry))
            else:
                checks[f"{name}, {file}: the reply says what the file holds"] = False
            if file in drawn:
                checks.update(as_drawn(f"{name}, {file}", dxf, entry, drawn[file]))

    # a. The frame.
    _ok(await tools["create_part"]({"name": "pd_frame"}))
    _ok(
        await tools["create_structural_members"](
            {
                **SHS,
                "segments": [
                    [x, 0, z, x, 3000, z] for x in (0, 4000) for z in (0, 3000)
                ],
                "grouping": "each",
                "name": "Columns",
                "folder": "Frame",
            }
        )
    )
    _ok(
        await tools["create_structural_members"](
            {
                **SHS,
                "segments": [
                    [0, 3000, 0, 4000, 3000, 0],
                    [4000, 3000, 0, 4000, 3000, 3000],
                    [4000, 3000, 3000, 0, 3000, 3000],
                    [0, 3000, 3000, 0, 3000, 0],
                ],
                "name": "Beams",
                "folder": "Frame",
            }
        )
    )
    holes = [
        {"diameter": 22, "positions": [[-85, -85], [85, -85], [85, 85], [-85, 85]]}
    ]
    base = [
        {
            "name": "Base plate",
            "mark": f"BP-{i + 1}",
            "thickness": 15,
            "width": 250,
            "height": 250,
            "origin": [x, 0, z],
            "normal": [0, -1, 0],
            "holes": holes,
        }
        for i, (x, z) in enumerate([(0, 0), (4000, 0), (0, 3000), (4000, 3000)])
    ]
    gusset = {
        "name": "Gusset",
        "mark": "GP-1",
        "thickness": 10,
        "outline": [[-100, -60], [100, -60], [100, 60], [-60, 60]],
        "origin": [2000, 1500, 0],
        "normal": [1, 1, 0],
        "holes": [{"diameter": 14, "positions": [[0, 0], [60, 0]]}],
    }
    _ok(await tools["create_plates"]({"plates": [*base, gusset]}))
    # A lug extruded from a slot: a body of its own, no mark.
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(
        await tools["add_slot"](
            {"kind": "straight", "width": 40, "start": [1500, 0], "end": [1600, 0]}
        )
    )
    _ok(await tools["add_circle"]({"center_x": 1550, "center_y": 0, "radius": 5}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_extrusion"]({"depth": 6, "merge_result": False}))
    # Rounded corners and a slotted hole: arcs whose circle may start its
    # parameter anywhere (pitfall #58).
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 2200, "y1": -50, "x2": 2400, "y2": 50}))
    _ok(
        await tools["add_sketch_fillet"](
            {
                "corners": [[2200, -50], [2400, -50], [2400, 50], [2200, 50]],
                "radius": 15,
            }
        )
    )
    _ok(
        await tools["add_slot"](
            {"kind": "straight", "width": 20, "start": [2260, 0], "end": [2340, 0]}
        )
    )
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_extrusion"]({"depth": 4, "merge_result": False}))
    # A flat sheet-metal plate with a hole.
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 1000, "y1": -30, "x2": 1100, "y2": 30}))
    _ok(await tools["add_circle"]({"center_x": 1050, "center_y": 0, "radius": 5}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_base_flange"]({"thickness": 2, "bend_radius": 2}))
    # A bent angle: a base flange from an open L, 100 mm deep, a hole in its long leg.
    _ok(await tools["create_sketch"]({"plane": "Front"}))
    _ok(await tools["add_line"]({"x1": 1300, "y1": 40, "x2": 1300, "y2": 0}))
    _ok(await tools["add_line"]({"x1": 1300, "y1": 0, "x2": 1380, "y2": 0}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(
        await tools["create_base_flange"](
            {"thickness": 2, "bend_radius": 2, "depth": 100}
        )
    )
    frame = save("pd_frame.SLDPRT")
    _ok(await tools["save_as"]({"file_path": frame}))
    model = _flagged(adapter.currentModel, "IModelDoc2")
    frame_items = _cut_list(adapter, model)
    measured["frame"] = {
        "cut_list": [{k: i[k] for k in ("item", "bodies")} for i in frame_items],
        "automatic_update": bool(_root_folder(model).GetAutomaticUpdate()),
    }
    sheet_item = next(i for i in frame_items if "Base-Flange1" in i["bodies"])
    # A cut renames the body it cuts (seen live): the angle's item is the one with a bend.
    angle_item = next(i for i in frame_items if _number(i["Bends"]) == 1.0)
    lug_item = next(
        i for i in frame_items if any(b.startswith("Boss-Extrude") for b in i["bodies"])
    )
    target = tmp_path / "frame.glb"
    _ok(await tools["export_web_model"]({"file_path": str(target)}))
    manifest = list(read_web_model(target)["manifest"]["plates"])

    def plate_of(thickness: float, size: list[float]) -> dict[str, Any] | None:
        return next(
            (
                p
                for p in manifest
                if abs(p["thickness"] - thickness) <= 0.01
                and all(
                    abs(a - b) <= 0.01
                    for a, b in zip(sorted(p["size"], reverse=True), size, strict=True)
                )
            ),
            None,
        )

    # A person's selection: the gusset's feature.
    feature = _flagged(model.FeatureByName("GP-1 Gusset"), "IFeature")
    measured["selected_before_the_first_export"] = bool(feature.Select2(False, 0))
    out_a = tmp_path / "dxf_a"
    reply, read = await export("a_frame", {"output_dir": str(out_a)})
    files = entries(reply)
    lug = next((f for f, e in files.items() if e.get("thickness_mm") == 6.0), "lug?")
    rounded = next(
        (f for f, e in files.items() if e.get("thickness_mm") == 4.0), "rounded?"
    )
    sheet = next(
        (
            f
            for f, e in files.items()
            if e.get("thickness_mm") == 2.0 and not e.get("bends")
        ),
        "sheet?",
    )
    bent = next((f for f, e in files.items() if e.get("bends")), "angle?")
    expected = {
        "BP-1_t15_x4.dxf": "BP-1",
        "GP-1_t10_x1.dxf": "GP-1",
        lug: "lug",
        rounded: "rounded",
        sheet: "sheet",
    }
    judge("a", reply, read, [*expected, bent], expected)
    checks["a: the lug's file is named by its cut-list item"] = (
        lug == f"{lug_item['item']}_t6_x1.dxf"
    )
    checks[
        "a: the two sheet-metal items, both described Sheet, get Sheet_ and Sheet-2_"
    ] = sheet == "Sheet_t2_x1.dxf" and bent == "Sheet-2_t2_x1.dxf"
    if bent in read:
        entry = files[bent]
        checks["a, angle: one bend, 100 mm, 90°, R2, from its flat pattern"] = [
            {k: b[k] for k in ("length", "angle", "radius")}
            for b in read[bent]["bends"]
        ] == [{"length": 100.0, "angle": 90.0, "radius": 2.0}] and entry.get(
            "source"
        ) == "flat_pattern"
        checks.update(against_cut_list("a, angle", read[bent], entry, angle_item))
        checks.update(
            against_manifest(
                "a, angle", read[bent], plate_of(2.0, read[bent]["size_mm"])
            )
        )
    for file, plate in expected.items():
        if file in read:
            checks.update(
                against_manifest(
                    f"a, {file}",
                    read[file],
                    plate_of(PLATES[plate]["thickness"], PLATES[plate]["size"]),
                )
            )
            if plate != "sheet":
                body = files[file].get("body") or ""
                face = _face_area_mm2(adapter, model, body) if body else -1.0
                checks[
                    f"a, {file}: area {read[file]['area_mm2']:.2f} mm², SolidWorks' face {face:.2f}"
                ] = abs(read[file]["area_mm2"] - face) <= FACE_MM2
    if sheet in read:
        checks.update(
            against_cut_list("a, sheet", read[sheet], files[sheet], sheet_item)
        )
    checks["a: no file left to remove, the members not exported"] = (
        reply.get("dxfs") or {}
    ).get("removed") == [] and not any(
        "TUBE" in (e.get("description") or "") for e in files.values()
    )
    with open(
        (reply.get("dxfs") or {}).get("csv", "missing"), encoding="utf-8"
    ) as handle:
        rows = list(csv.DictReader(handle))
    checks["a: plates.csv lists every file with its mark, thickness and quantity"] = (
        sorted(
            (
                r["file"],
                r["mark"],
                float(r["thickness_mm"]),
                int(r["quantity"]),
                r["part"],
            )
            for r in rows
        )
        == sorted(
            (
                f,
                e.get("mark"),
                float(e.get("thickness_mm") or 0),
                int(e.get("quantity") or 0),
                "pd_frame.SLDPRT",
            )
            for f, e in files.items()
        )
    )
    first = {f: (out_a / f).read_bytes() for f in files}

    again, _ = await export("a_frame_again", {"output_dir": str(out_a)})
    checks["a, again: the same files, the same bytes, nothing removed"] = (
        sorted(entries(again)) == sorted(first)
        and all((out_a / f).read_bytes() == data for f, data in first.items())
        and (again.get("dxfs") or {}).get("removed") == []
    )
    out_laser = tmp_path / "dxf_laser"
    laser, laser_read = await export(
        "a_frame_no_bend_lines", {"output_dir": str(out_laser), "bend_lines": False}
    )
    checks["a, no bend lines: only layer 0 in every file, the cuts the same"] = (
        laser.get("status") == "success"
        and sorted(laser_read) == sorted(first)
        and all(d["layers"] == ["0"] and not d["bends"] for d in laser_read.values())
        and all(
            laser_read[f]["outer"] == read[f]["outer"]
            and laser_read[f]["holes"] == read[f]["holes"]
            for f in laser_read
            if f in read
        )
        and all(
            (out_laser / f).read_bytes() == data
            for f, data in first.items()
            if f != bent
        )
    )
    # b. A sheet-metal part: the L bracket, its file export_flat_pattern's.
    _ok(await tools["create_part"]({"name": "pd_bracket"}))
    await _sheet(tools, "bracket", -50, -30, 50, 30, 2)
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, 30], "length": 20}))
    await _holes(tools, [0, 0, 0], [(-30.0, 0.0), (30.0, 0.0)], 5)
    _ok(await tools["save_as"]({"file_path": save("pd_bracket.SLDPRT")}))
    bracket_items = _cut_list(adapter, adapter.currentModel)
    out_b = tmp_path / "dxf_b"
    reply, read = await export("b_bracket", {"output_dir": str(out_b)})
    files = entries(reply)
    checks["b: one file, the bracket's blank with its bend"] = (
        reply.get("status") == "success" and len(files) == 1
    )
    for file, entry in files.items():
        if file in read:
            checks.update(against_file(f"b, {file}", read[file]))
            if all(key in entry for key in REPLY_KEYS):
                checks.update(against_reply(f"b, {file}", read[file], entry))
            checks.update(
                against_cut_list(f"b, {file}", read[file], entry, bracket_items[0])
            )
            own = tmp_path / "flat_pattern.dxf"
            _ok(await tools["export_flat_pattern"]({"file_path": str(own)}))
            checks["b: the same bytes as export_flat_pattern's file"] = (
                out_b / file
            ).read_bytes() == own.read_bytes()

    # c. One plate by create_plates.
    _ok(await tools["create_part"]({"name": "pd_single"}))
    _ok(
        await tools["create_plates"](
            {
                "plates": [
                    {
                        "name": "Base plate",
                        "mark": "SP-1",
                        "thickness": 20,
                        "width": 300,
                        "height": 300,
                        "origin": [0, 0, 0],
                        "normal": [0, 1, 0],
                        "holes": [
                            {"diameter": 18, "positions": [[-115, -115], [115, 115]]}
                        ],
                    }
                ]
            }
        )
    )
    _ok(await tools["save_as"]({"file_path": save("pd_single.SLDPRT")}))
    measured["single_cut_list"] = [
        {k: i[k] for k in ("item", "bodies")}
        for i in _cut_list(adapter, adapter.currentModel)
    ]
    reply, read = await export("c_single", {"output_dir": str(tmp_path / "dxf_c")})
    judge("c", reply, read, ["SP-1_t20_x1.dxf"], {"SP-1_t20_x1.dxf": "SP-1"})
    # A third hole, not saved: the file has it, the part stays modified.
    _ok(
        await tools["create_cuts"](
            {
                "cuts": [
                    {
                        "name": "SP-1 third hole",
                        "origin": [0, 0, 0],
                        "normal": [0, 1, 0],
                        "holes": [{"diameter": 18, "positions": [[115, -115]]}],
                        "depth": 60,
                    }
                ]
            }
        )
    )
    unsaved_state = _snapshot(adapter)
    reply, read = await export(
        "c_single_unsaved_hole", {"output_dir": str(tmp_path / "dxf_c_unsaved")}
    )
    single = read.get("SP-1_t20_x1.dxf")
    checks["c, unsaved: the file has the third hole, the part still modified"] = (
        single is not None
        and single["hole_lengths_mm"] == [_circle(18.0)] * 3
        and abs(single["area_mm2"] - (PLATES["SP-1"]["area"] - math.pi * 81.0))
        <= DRAWN_MM2
        and unsaved_state["documents"]["pd_single.SLDPRT"]["modified"] is True
    )

    # d. A plain plate part: no cut list.
    _ok(await tools["create_part"]({"name": "pd_plain"}))
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 0, "y1": 0, "x2": 150, "y2": 100}))
    _ok(await tools["add_circle"]({"center_x": 75, "center_y": 50, "radius": 9}))
    _ok(await tools["exit_sketch"]())
    _ok(await tools["create_extrusion"]({"depth": 8}))
    _ok(await tools["save_as"]({"file_path": save("pd_plain.SLDPRT")}))
    plain_body = str(
        _flagged(
            _items(_flagged(adapter.currentModel, "IPartDoc").GetBodies2(0, False))[0],
            "IBody2",
        ).Name
    )
    reply, read = await export("d_plain", {"output_dir": str(tmp_path / "dxf_d")})
    plain_file = f"{plain_body}_t8_x1.dxf"
    judge("d", reply, read, [plain_file], {plain_file: "plain"})

    # e. Twins, then the cut list left behind.
    _ok(await tools["create_part"]({"name": "pd_twins"}))
    twin = {
        "name": "Twin",
        "thickness": 10,
        "width": 200,
        "height": 100,
        "normal": [0, 1, 0],
        "holes": [{"diameter": 14, "positions": [[-60, 0], [60, 0]]}],
    }
    _ok(
        await tools["create_plates"](
            {
                "plates": [
                    {**twin, "mark": "T-1", "origin": [0, 0, 0]},
                    {**twin, "mark": "T-2", "origin": [0, 0, 500]},
                ]
            }
        )
    )
    _ok(await tools["save_as"]({"file_path": save("pd_twins.SLDPRT")}))
    model = _flagged(adapter.currentModel, "IModelDoc2")
    _root_folder(model).SetAutomaticUpdate(False)
    _ok(
        await tools["create_cuts"](
            {
                "cuts": [
                    {
                        "name": "T-2 middle hole",
                        "origin": [0, 0, 500],
                        "normal": [0, 1, 0],
                        "holes": [{"diameter": 20, "positions": [[0, 0]]}],
                        "depth": 30,
                    }
                ]
            }
        )
    )
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 300, "y1": -50, "x2": 420, "y2": 50}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_extrusion"]({"depth": 5, "merge_result": False}))
    _ok(await tools["save_file"]())
    stale = _cut_list(adapter, adapter.currentModel)
    loose = [
        str(_flagged(x, "IBody2").Name) for x in _items(_root_folder(model).GetBodies())
    ]
    measured["twins_cut_list_left_behind"] = {
        "items": [{k: i[k] for k in ("item", "bodies")} for i in stale],
        "bodies_in_no_item": loose,
        "automatic_update": bool(_root_folder(model).GetAutomaticUpdate()),
    }
    reply, read = await export(
        "e_twins_cut_list_left_behind", {"output_dir": str(tmp_path / "dxf_e")}
    )
    files = entries(reply)
    t2 = next(
        (
            f
            for f in files
            if f != "T-1_t10_x1.dxf" and files[f].get("thickness_mm") == 10.0
        ),
        "T-2?",
    )
    added = next((f for f in files if files[f].get("thickness_mm") == 5.0), "added?")
    twins = {"T-1_t10_x1.dxf": "T-1", t2: "T-2", added: "added"}
    judge("e", reply, read, list(twins), twins)
    checks["e: the twin cut since, and the plate added, are named by their bodies"] = (
        (
            t2 == f"{stale[0]['bodies'][1].replace(' ', '_')}_t10_x1.dxf"
            and added == f"{loose[0]}_t5_x1.dxf"
        )
        if stale and len(stale[0]["bodies"]) == 2 and loose
        else False
    )
    checks[
        "e: the reply says the cut list isn't up to date, the part's list left as it was"
    ] = (
        "cut list" in str(reply.get("warning") or "")
        and [
            {k: i[k] for k in ("item", "bodies")}
            for i in _cut_list(adapter, adapter.currentModel)
        ]
        == measured["twins_cut_list_left_behind"]["items"]
    )

    # f. Refusals.
    _ok(await tools["create_part"]({"name": "pd_unsaved"}))
    _ok(
        await tools["create_plates"](
            {
                "plates": [
                    {
                        "name": "Plate",
                        "mark": "U-1",
                        "thickness": 8,
                        "width": 100,
                        "height": 80,
                        "origin": [0, 0, 0],
                        "normal": [0, 1, 0],
                    }
                ]
            }
        )
    )
    reply, _ = await export("f_never_saved", {"output_dir": str(tmp_path / "dxf_f")})
    checks["f: a part never saved is refused, nothing written"] = (
        reply.get("error_type") == "invalid_input"
        and "never been saved" in (reply.get("message") or "")
        and not (tmp_path / "dxf_f").exists()
    )
    assert (await adapter.create_assembly()).is_success
    assert (
        await adapter.insert_component(str(folder / "pd_single.SLDPRT"), 0.0, 0.0, 0.0)
    ).is_success
    reply, _ = await export("f_assembly", {"output_dir": str(tmp_path / "dxf_g")})
    checks["f: an assembly is the wrong document"] = (
        reply.get("error_type") == "wrong_document_type"
    )

    if guard is not None:
        checks["SolidWorks hidden: no window on screen at any export"] = bool(
            shown
        ) and not any(shown)
    receipt["windows_on_screen_at_exports"] = shown
    seconds = [e["seconds"] for e in exports if e["status"] == "success"]
    receipt.update(
        {
            "measured": measured,
            "exports": exports,
            "seconds": {"fastest": min(seconds), "slowest": max(seconds), "count": len(seconds)},
            "state_after": _snapshot(adapter),
            "checks": checks,
            "passed": all(checks.values()),
        }
    )  # fmt: skip
    RECEIPT.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT.write_text(
        json.dumps(receipt, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    failed = [name for name, ok in checks.items() if not ok]
    assert not failed, failed
