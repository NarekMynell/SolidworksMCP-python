"""Welded tubes' seams turned to the hidden side and checked, on real SolidWorks.

The profiles are built from outlines (``build_weldment_profiles``): a square
tube 40 x 40 x 2 (R 4 outside) and a round one 42.4 x 2, both ``seam``
'welded'; the catalog's rectangular tube 80 x 60 x 2.7, welded, its seam on
a long side; the catalog's 57 x 3.5, seamless; and a cold-formed angle
50 x 50 x 3 (its bend R 3 inside, R 6 outside), no tube. Each is built as
the library is, its sketch fully defined (``define`` left at
``dimensions``): the 0.01 mm mark must come through Fully Define Sketch.

1. Each welded file carries ``Seam``, ``Seam angle`` and ``Seam turns``
   (``90``, ``any``, ``180``); the seamless one ``Seam`` only.
2. Built through ``create_structural_members`` with ``seams``: a gate frame
   of four square tubes in one closed chain, ``inside``; a round top rail,
   ``down``; a round post, toward the wall behind it (``toward [0, 0, -1]``);
   a rectangular beam with its profile mirrored, away from where people
   stand (``away_from_point``); the seamless pipe with no ``seams``. Every
   reply says each seam hidden, and the bodies read back (each seam off its
   body) within 1 degree of where the call turned it.
3. ``check_seams``: every welded seam hidden, the pipe counted seamless, the
   cut list's ``Seam`` on every member body; clean.
4. The gate's bottom rail turned half a turn about the model's z
   afterwards (``move_copy_body``): it lands at x -1000 to 0, its seam
   facing away from the frame's middle. ``check_seams`` names it (SolidWorks
   renames a moved body after the move feature; the way kept for the frame
   still holds for it), ``visible``, 180 degrees from the way the frame kept,
   and the part is no longer clean.
5. A welded round rail along an arc (a Top-plane sketch) and a member of
   the bent angle: the rail, drawn without ``seams``, is warned of as a
   welded tube; ``check_seams`` on those two lists the arc rail
   ``unclear`` (its faces aren't a straight tube's: nobody has checked its
   seam) and doesn't take the angle, whose bend is two cylinders round one
   axis like a round tube's, for a tube.

Writes ``docs/proofs/seams.json`` before it asserts.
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

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "seams.json"
CATALOG = Path(__file__).parent / "data" / "weldment_profiles" / "opus_profiles.json"
#: A seam read off its body lies this near (degrees) where the call turned it.
TURN_TOLERANCE_DEG = 1.0
#: The gate frame: 1000 square, drawn counter-clockwise in the xy plane.
GATE = [
    [0, 0, 0, 1000, 0, 0],
    [1000, 0, 0, 1000, 1000, 0],
    [1000, 1000, 0, 0, 1000, 0],
    [0, 1000, 0, 0, 0, 0],
]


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

    mcp = FastMCP("seams-live")
    await register_tools(mcp, adapter, {})
    return {t.name: t.fn for t in await mcp.list_tools()}


def _arc(a: list[float], b: list[float], c: list[float], r: float, ccw: bool) -> Any:
    return {"k": "arc", "a": a, "b": b, "c": c, "r": r, "ccw": ccw}


def _line(a: list[float], b: list[float]) -> Any:
    return {"k": "line", "a": a, "b": b}


def _rect_tube(b: float, h: float, t: float, ro: float) -> dict[str, Any]:
    """A rectangular tube b wide (x) and h high (y), corners R ``ro`` outside."""
    cx, cy, ri = b / 2 - ro, h / 2 - ro, ro - t
    x, y, xi, yi = b / 2, h / 2, b / 2 - t, h / 2 - t
    outer = [
        _arc([-x, -cy], [-cx, -y], [-cx, -cy], ro, True),
        _line([-cx, -y], [cx, -y]),
        _arc([cx, -y], [x, -cy], [cx, -cy], ro, True),
        _line([x, -cy], [x, cy]),
        _arc([x, cy], [cx, y], [cx, cy], ro, True),
        _line([cx, y], [-cx, y]),
        _arc([-cx, y], [-x, cy], [-cx, cy], ro, True),
        _line([-x, cy], [-x, -cy]),
    ]
    hole = [
        _arc([-xi, cy], [-cx, yi], [-cx, cy], ri, False),
        _line([-cx, yi], [cx, yi]),
        _arc([cx, yi], [xi, cy], [cx, cy], ri, False),
        _line([xi, cy], [xi, -cy]),
        _arc([xi, -cy], [cx, -yi], [cx, -cy], ri, False),
        _line([cx, -yi], [-cx, -yi]),
        _arc([-cx, -yi], [-xi, -cy], [-cx, -cy], ri, False),
        _line([-xi, -cy], [-xi, cy]),
    ]
    return {"outer": outer, "holes": [hole]}


def _round_tube(d: float, t: float) -> dict[str, Any]:
    r, ri = d / 2, d / 2 - t
    return {
        "outer": [
            _arc([r, 0], [-r, 0], [0, 0], r, True),
            _arc([-r, 0], [r, 0], [0, 0], r, True),
        ],
        "holes": [
            [
                _arc([ri, 0], [-ri, 0], [0, 0], ri, False),
                _arc([-ri, 0], [ri, 0], [0, 0], ri, False),
            ]
        ],
    }


def _bent_angle(b: float, t: float, r: float) -> dict[str, Any]:
    """A cold-formed angle: legs b along x and y from its heel at the origin, bent R ``r`` inside."""
    c, ro = r + t, r + t
    return {
        "outer": [
            _line([c, 0], [b, 0]),
            _line([b, 0], [b, t]),
            _line([b, t], [c, t]),
            _arc([c, t], [t, c], [c, c], r, False),
            _line([t, c], [t, b]),
            _line([t, b], [0, b]),
            _line([0, b], [0, c]),
            _arc([0, c], [c, 0], [c, c], ro, True),
        ],
        "holes": [],
    }


def _specs() -> list[dict[str, Any]]:
    catalog = {
        p["shape"]: p
        for p in json.loads(CATALOG.read_text(encoding="utf-8"))["profiles"]
    }
    rhs, chs = catalog["rect_tube"], catalog["round_tube"]
    return [
        {
            "path": "Seams/shs/40x2.sldlfp",
            "outline": _rect_tube(40, 40, 2, 4),
            "properties": {"Description": "40x40x2"},
            "seam": "welded",
        },
        {
            "path": "Seams/chs/42.4x2.sldlfp",
            "outline": _round_tube(42.4, 2),
            "properties": {"Description": "42.4x2"},
            "seam": "welded",
        },
        {
            "path": "Seams/rhs/80x60x2.7.sldlfp",
            "outline": rhs["outline"],
            "properties": {"Description": "80x60x2.7"},
            "seam": "welded",
        },
        {
            "path": "Seams/chs-seamless/57x3.5.sldlfp",
            "outline": chs["outline"],
            "properties": {"Description": "57x3.5"},
            "seam": "seamless",
        },
        {
            "path": "Seams/angle/50x50x3 bent.sldlfp",
            "outline": _bent_angle(50, 3, 3),
            "properties": {"Description": "50x50x3 bent"},
        },
    ]


def _profile_properties(adapter: Any, file: str) -> dict[str, str]:
    """A built profile file's properties, read in SolidWorks (read-only)."""
    from solidworks_mcp.adapters import sw_type_info
    from solidworks_mcp.adapters.solidworks.com_utils import as_list
    from solidworks_mcp.adapters.solidworks.io import _byref_int

    app = adapter.swApp
    model = app.OpenDoc6(file, 1, 1 | 2, "", _byref_int(), _byref_int())
    assert model is not None, f"SolidWorks didn't open {file}"
    sw_type_info.flag_doc(model, 1)
    try:
        manager = sw_type_info.flagged(
            model.Extension.CustomPropertyManager(""), "ICustomPropertyManager"
        )
        return {str(n): str(manager.Get(str(n))) for n in as_list(manager.GetNames())}
    finally:
        app.CloseDoc(str(model.GetTitle()))


def _seconds(started: float) -> float:
    return round(time.perf_counter() - started, 2)


async def test_seams_turned_hidden_and_checked(scratch: Any, tmp_path: Path) -> None:
    from solidworks_mcp.adapters import sw_type_info
    from solidworks_mcp.adapters.solidworks import weldment_joints as joints
    from solidworks_mcp.adapters.solidworks.weldment_seams import UNREAD_NOTE
    from solidworks_mcp.adapters.solidworks.weldments import _cut_list_seams

    adapter = scratch.adapter
    tools = await _tools(adapter)
    receipt: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "solidworks": str(adapter._get_attr_or_call(adapter.swApp, "RevisionNumber")),
        "commit": _commit(),
    }
    checks: dict[str, bool] = {}
    try:
        spec = tmp_path / "seams.json"
        spec.write_text(json.dumps({"profiles": _specs()}), encoding="utf-8")
        library = tmp_path / "Weldment Profiles"
        started = time.perf_counter()
        # define left at "dimensions", as the library is built: Fully Define
        # Sketch must leave the bore 0.01 mm off centre.
        built = await tools["build_weldment_profiles"](
            {"spec_file": str(spec), "root": str(library)}
        )
        results = json.loads(
            Path(built["profiles"]["results_file"]).read_text(encoding="utf-8")
        )
        definitions = {
            i["path"]: i.get("definition") for i in results.get("profiles") or []
        }
        receipt["profiles"] = {
            "seconds": _seconds(started),
            "items": [
                {
                    **{k: i.get(k) for k in ("path", "status", "error", "seconds")},
                    "definition": definitions.get(i.get("path")),
                }
                for i in built["profiles"]["items"]
            ],
            "warning": built.get("warning"),
        }
        tubes = [i for i in receipt["profiles"]["items"] if "/angle/" not in i["path"]]
        checks["five profiles built, the tubes' sketches fully defined"] = built[
            "profiles"
        ]["built"] == 5 and all(i["definition"] == "fully defined" for i in tubes)
        files = {
            name: str(library / "Seams" / Path(name))
            for name in (
                "shs/40x2.sldlfp",
                "chs/42.4x2.sldlfp",
                "rhs/80x60x2.7.sldlfp",
                "chs-seamless/57x3.5.sldlfp",
                "angle/50x50x3 bent.sldlfp",
            )
        }
        properties = {
            name: _profile_properties(adapter, file)
            for name, file in files.items()
            if not name.startswith("angle/")
        }
        receipt["profile_properties"] = properties
        wanted = {
            "shs/40x2.sldlfp": ("welded", "0", "90"),
            "chs/42.4x2.sldlfp": ("welded", "0", "any"),
            "rhs/80x60x2.7.sldlfp": ("welded", "0", "180"),
        }
        checks["each welded file: Seam, Seam angle, Seam turns"] = all(
            (p.get("Seam"), p.get("Seam angle"), p.get("Seam turns")) == wanted[n]
            for n, p in properties.items()
            if n in wanted
        )
        seamless = properties["chs-seamless/57x3.5.sldlfp"]
        checks["the seamless file: Seam seamless, nothing else of a seam"] = (
            seamless.get("Seam") == "seamless" and "Seam angle" not in seamless
        )

        assert (await tools["create_part"]({"name": "seams_live"}))[
            "status"
        ] == "success"
        calls = {
            "Gate": {
                "profile_path": files["shs/40x2.sldlfp"],
                "size": "40x2",
                "segments": GATE,
                "seams": "inside",
            },
            "Top rail": {
                "profile_path": files["chs/42.4x2.sldlfp"],
                "size": "42.4x2",
                "segments": [[0, 1100, -600, 1000, 1100, -600]],
                "seams": "down",
            },
            "Post": {
                "profile_path": files["chs/42.4x2.sldlfp"],
                "size": "42.4x2",
                "segments": [[-200, 0, -600, -200, 1000, -600]],
                "seams": {"toward": [0, 0, -1]},
            },
            "Beam": {
                "profile_path": files["rhs/80x60x2.7.sldlfp"],
                "size": "80x60x2.7",
                "segments": [[0, -300, 600, 1500, -300, 600]],
                "mirror_profile": "vertical",
                "seams": {"away_from_point": [750, 0, 5000]},
            },
            "Pipe": {
                "profile_path": files["chs-seamless/57x3.5.sldlfp"],
                "size": "57x3.5",
                "segments": [[0, 0, 1500, 1000, 0, 1500]],
            },
        }
        made: dict[str, Any] = {}
        for name, call in calls.items():
            started = time.perf_counter()
            reply = await tools["create_structural_members"](
                {**call, "name": name, "define": "none"}
            )
            made[name] = {
                "status": reply["status"],
                "seconds": _seconds(started),
                "seams": (reply.get("members") or {}).get("seams"),
                "warning": reply.get("warning"),
                "message": reply.get("message"),
            }
        receipt["members"] = made
        turned = {n: m["seams"] or {} for n, m in made.items() if n != "Pipe"}
        checks["every call made its members"] = all(
            m["status"] == "success" for m in made.values()
        )
        checks["every reply: each welded seam hidden"] = all(
            s.get("hidden") == s.get("members") and s.get("members")
            for s in turned.values()
        )
        checks["the gate: four members, one chain turned"] = turned["Gate"].get(
            "members"
        ) == 4 and turned["Gate"].get("groups_turned") in (0, 1)
        checks[
            f"each seam read off its body within {TURN_TOLERANCE_DEG} degree of its turn"
        ] = all(
            s.get("checked_members")
            and s.get("max_measured_off_deg", 99) <= TURN_TOLERANCE_DEG
            for s in turned.values()
        )
        checks["the pipe: no seams asked, no seam to warn of"] = (
            made["Pipe"]["seams"] is None and made["Pipe"]["warning"] is None
        )

        model = sw_type_info.flagged(adapter.currentModel, "IModelDoc2")
        kinds = _cut_list_seams(adapter, model)
        receipt["cut_list_seams"] = kinds
        welded_bodies = [b for b, k in kinds.items() if k == "welded"]
        checks["the cut list: Seam welded on 7 bodies, seamless on the pipe"] = (
            len(welded_bodies) == 7 and list(kinds.values()).count("seamless") == 1
        )

        started = time.perf_counter()
        clean = await tools["check_seams"]()
        receipt["check_clean"] = {"reply": clean, "seconds": _seconds(started)}
        data = clean.get("seams") or {}
        checks["check_seams: 7 welded tubes, all hidden, the pipe seamless; clean"] = (
            data.get("welded") == 7
            and data.get("hidden") == 7
            and data.get("seamless") == 1
            and data.get("unmarked", {}).get("count") == 0
            and data.get("clean") is True
        )
        # A rectangular tube's seam faces a wall's normal: the beam's is off
        # the way from where people stand by that way's slant.
        slant = math.degrees(math.atan2(300.0, 4400.0))
        offs = {m.get("body"): m.get("off_deg") for m in data.get("members", [])}
        checks[
            f"check_seams: each seam within {TURN_TOLERANCE_DEG} degree of the way "
            "kept (the beam's: the slant of the way asked, "
            f"{slant:.1f} degrees)"
        ] = len(offs) == 7 and all(
            abs(
                float(off if off is not None else 99.0)
                - (slant if body == "Beam" else 0.0)
            )
            <= TURN_TOLERANCE_DEG
            for body, off in offs.items()
        )

        part = sw_type_info.flagged(adapter.currentModel, "IPartDoc")
        rail = next(
            b
            for b in joints.read_bodies(adapter, part)
            if joints.in_box((0.5, 0.0, 0.0), b.box, 0.001)
            and b.box[3] - b.box[0] > 0.5
        )
        receipt["turned_body"] = {
            "name": rail.name,
            "box_mm_before": [round(c * 1000.0, 3) for c in rail.box],
        }
        started = time.perf_counter()
        # Half a turn about the model's z through the origin: the rail lands
        # at x -1000 to 0, its seam facing -y, away from the frame's middle.
        moved = await tools["move_copy_body"](
            {"bodies": [rail.name], "rotate": [0, 0, 180]}
        )
        receipt["turned"] = {"reply": moved, "seconds": _seconds(started)}
        move = moved.get("move") or {}
        # SolidWorks names a moved body after the move feature.
        now = sorted(
            set(move.get("bodies_after") or []) - set(move.get("bodies_before") or [])
        ) or [rail.name]
        turned = next(
            (b for b in joints.read_bodies(adapter, part) if b.name == now[0]), None
        )
        box_after = (
            None if turned is None else [round(c * 1000.0, 3) for c in turned.box]
        )
        receipt["turned_body"].update(name_after=now[0], box_mm_after=box_after)
        checks["a gate rail turned half a turn about z, to x -1020 to 20"] = moved[
            "status"
        ] == "success" and box_after == [-1020.0, -20.0, -20.0, 20.0, 20.0, 20.0]
        started = time.perf_counter()
        caught = await tools["check_seams"]()
        receipt["check_turned"] = {"reply": caught, "seconds": _seconds(started)}
        found = caught.get("seams") or {}
        worst = (found.get("members") or [{}])[0]
        checks["check_seams: the turned rail first, visible, 180 degrees off"] = (
            worst.get("body") == now[0]
            and worst.get("at_mm") == [-500.0, 0.0, 0.0]
            and worst.get("verdict") == "visible"
            and abs((worst.get("off_deg") or 0.0) - 180.0) <= TURN_TOLERANCE_DEG
            and worst.get("asked") == "kept on Gate"
        )
        checks["check_seams: one visible, the rest hidden; not clean"] = (
            found.get("visible") == 1
            and found.get("hidden") == 6
            and found.get("clean") is False
        )

        # 5. An arc member the check can't read, and an angle that is no tube.
        sketch = await tools["create_sketch"](
            {"plane": "Top", "sketch_name": "Arc rail path"}
        )
        arc = await tools["add_arc"](
            {
                "kind": "center",
                "center_x": 2000,
                "center_y": 0,
                "start_x": 2500,
                "start_y": 0,
                "end_x": 2000,
                "end_y": 500,
            }
        )
        closed = await tools["exit_sketch"]()
        arc_rail = await tools["create_structural_members"](
            {
                "profile_path": files["chs/42.4x2.sldlfp"],
                "size": "42.4x2",
                "sketch": "Arc rail path",
                "name": "Arc rail",
            }
        )
        angle = await tools["create_structural_members"](
            {
                "profile_path": files["angle/50x50x3 bent.sldlfp"],
                "size": "50x50x3 bent",
                "segments": [[0, 0, 3000, 1000, 0, 3000]],
                "name": "Bent angle",
                "define": "none",
            }
        )
        receipt["arc_and_angle"] = {
            "made": [r.get("status") for r in (sketch, arc, closed, arc_rail, angle)],
            "warning": arc_rail.get("warning"),
            "messages": [
                r.get("message") for r in (sketch, arc, closed, arc_rail, angle)
            ],
        }
        started = time.perf_counter()
        odd = await tools["check_seams"]({"members": ["Arc rail", "Bent angle"]})
        receipt["check_arc_and_angle"] = {"reply": odd, "seconds": _seconds(started)}
        odd_data = odd.get("seams") or {}
        checks["an arc member and a bent angle made"] = all(
            status == "success" for status in receipt["arc_and_angle"]["made"]
        )
        checks["the arc rail, drawn without seams, warned of as welded tubes"] = (
            "these are welded tubes" in (arc_rail.get("warning") or "")
            and not angle.get("warning")
        )
        checks["check_seams: the arc rail unclear (not a straight tube); not clean"] = (
            [u.get("note") for u in odd_data.get("unclear") or []] == [UNREAD_NOTE]
            and odd_data.get("welded") == 1
            and odd_data.get("clean") is False
        )
        checks["check_seams: the bent angle is no tube"] = (
            odd_data.get("checked_bodies") == 2
            and odd_data.get("tubes") == 1
            and odd_data.get("plain") == 0
        )
        receipt["seconds_per_body"] = round(
            float(data.get("seconds", 0.0))
            / max(int(data.get("checked_bodies", 1)), 1),
            3,
        )
    finally:
        receipt["checks"] = checks
        receipt["passed"] = bool(checks) and all(checks.values())
        RECEIPT.write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
    assert receipt["passed"], {k: v for k, v in checks.items() if not v}
