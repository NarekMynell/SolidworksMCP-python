"""export_web_model on real SolidWorks: bent sheet-metal parts become plates with their blanks and bends.

Built by the test itself, saved to its own folder:

a. An L bracket: a 100 x 60 x 2 mm base flange (radius 2, K 0.5), a 20 mm
   edge flange, two Ø10 holes. Its blank is 100 x 78.712 mm (60 + 22 - the
   bend deduction 3.288), one bend: 100 mm, 90°, R2. Then a third hole,
   unsaved: the blank has it, and the part stays modified as it was.
b. A U channel: a 200 x 80 x 2 base, 30 mm flanges both sides, a window cut
   across one bend and two Ø10 holes. Two bends, each 200 mm long (the
   window leaves one of them in two pieces: still one press stroke).
c. A multibody part: two base flanges (3 mm) apart, one with a 25 mm flange
   at 90°, the other a 40 mm one at 120°.
d. An assembly: the L bracket twice, the U channel, a plain 150 x 100 x 8
   plate with a hole (not sheet metal) and a member of an RHS profile built
   as the Opus platform builds its library: its ``code`` is the profile's
   ``Opus code``.

Each blank's area is checked against SolidWorks' own cut-list number
(``Bounding Box Area-Blank``, two decimals), its outline length against
``Cutting Length-Outer`` and its holes against ``Cutting Length-Inner`` and
``Cut Outs``, its bend count against ``Bends``. The flat plate keeps no
``bends`` and the key of a flat plate. After every export every open
document is as it was: not modified unless it was, its update stamp, active
configuration and flat patterns' suppression unchanged, the active document
the same, no document left open, no copy left in the temp folder. On
purpose, a failure inside the copy: the bodies are skipped with the reason,
and nothing is left changed either.

Run it bound to a hidden SolidWorks of its own::

    python tests/live/hidden_solidworks.py -- python -m pytest tests/live/test_live_sw_export_web_model_sheet_metal.py -q

Writes ``docs/proofs/export-web-model-sheet-metal.json`` before it asserts.
"""

from __future__ import annotations

import ctypes
import glob
import json
import math
import os
import tempfile
import threading
import time
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.live.test_live_sw_export_glb import _commit
from tests.live.test_live_sw_export_web_model import _ok, _tools, read_web_model

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).parents[2]
RECEIPT = ROOT / "docs" / "proofs" / "export-web-model-sheet-metal.json"
#: The Opus platform's profiles, as its library builds them (with an "Opus code").
SPEC = Path(__file__).parent / "data" / "weldment_profiles" / "opus_profiles.json"
#: SolidWorks' cut-list numbers have two decimals.
CUT_LIST_MM = 0.006
#: K 0.5: a 90 degree bend's allowance is pi / 2 (R + T / 2).
L_BLANK = (100.0, 60.0 - 4.0 + 22.0 - 4.0 + math.pi / 2.0 * 3.0)


class WindowGuard:
    """Keeps the test's SolidWorks off the screen, as a PC agent's guard does.

    A SolidWorks started with ``/embed`` shows its window once it has
    started (``ISldWorks.Visible = False`` doesn't hide it, seen live): every
    window of its process is hidden as it shows, so no view is drawn.
    """

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._user32 = ctypes.WinDLL("user32")
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def visible(self, hide: bool = False) -> list[str]:
        """The process's visible top-level windows (hidden first when ``hide``)."""
        found: list[str] = []
        user32 = self._user32

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd: Any, _: Any) -> bool:
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == self.pid and user32.IsWindowVisible(hwnd):
                if hide:
                    user32.ShowWindow(hwnd, 0)  # SW_HIDE
                else:
                    length = user32.GetWindowTextLengthW(hwnd)
                    title = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, title, length + 1)
                    found.append(title.value)
            return True

        user32.EnumWindows(each, 0)
        return found

    def _run(self) -> None:
        while not self._stop.wait(0.05):
            self.visible(hide=True)

    def __enter__(self) -> WindowGuard:
        self.visible(hide=True)
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        self._stop.set()
        self._thread.join(5)


def _flagged(obj: Any, name: str) -> Any:
    from solidworks_mcp.adapters import sw_type_info

    return sw_type_info.flagged(obj, name)


def _items(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _documents(adapter: Any) -> dict[str, dict[str, Any]]:
    """Every open document's state: what an export must leave as it was."""
    found: dict[str, dict[str, Any]] = {}
    for raw in _items(adapter._attempt(lambda: adapter.swApp.GetDocuments())):
        model = _flagged(raw, "IModelDoc2")
        state: dict[str, Any] = {
            "path": str(model.GetPathName()),
            "modified": bool(model.GetSaveFlag()),
            "update_stamp": int(model.GetUpdateStamp()),
            "configuration": str(
                adapter._attempt(
                    lambda m=model: m.ConfigurationManager.ActiveConfiguration.Name,
                    default="",
                )
            ),
            "visible": bool(model.Visible),
        }
        if int(model.GetType()) == 1:
            flats = []
            feature = model.FirstFeature()
            while feature is not None:
                feature = _flagged(feature, "IFeature")
                if feature.GetTypeName2() == "FlatPattern":
                    flats.append([str(feature.Name), bool(feature.IsSuppressed())])
                feature = feature.GetNextFeature()
            state["flat_patterns"] = flats
            part = _flagged(model, "IPartDoc")
            bodies = []
            for body in _items(part.GetBodies2(0, False)):
                body = _flagged(body, "IBody2")
                mass = _items(body.GetMassProperties(1.0))
                bodies.append([str(body.Name), round(float(mass[3]) * 1e9, 3)])
            state["bodies"] = sorted(bodies)
        found[str(model.GetTitle())] = state
    return found


def _state(adapter: Any) -> dict[str, Any]:
    app = adapter.swApp
    active = adapter._attempt(lambda: _flagged(app.ActiveDoc, "IModelDoc2").GetTitle())
    return {
        "documents": _documents(adapter),
        "active": str(active),
        "parts_open_visibly": bool(app.GetDocumentVisible(1)),
        "copies_in_temp": sorted(
            glob.glob(os.path.join(tempfile.gettempdir(), "sw-blanks-*"))
        ),
    }


def _cut_list(adapter: Any, model: Any) -> list[dict[str, Any]]:
    """Each sheet-metal cut-list item's own numbers, and its bodies."""
    from solidworks_mcp.adapters.solidworks.weldment_plates import _text

    found = []
    model = _flagged(model, "IModelDoc2")
    feature = model.FirstFeature()
    while feature is not None:
        feature = _flagged(feature, "IFeature")
        if feature.GetTypeName2() == "CutListFolder":
            manager = _flagged(feature.CustomPropertyManager, "ICustomPropertyManager")
            names = (
                "Bounding Box Length", "Bounding Box Width", "Sheet Metal Thickness",
                "Bounding Box Area-Blank", "Cutting Length-Outer", "Cutting Length-Inner",
                "Cut Outs", "Bends", "Bend Radius",
            )  # fmt: skip
            folder = _flagged(feature.GetSpecificFeature2(), "IBodyFolder")
            found.append(
                {
                    "item": str(feature.Name),
                    "bodies": [str(_flagged(b, "IBody2").Name) for b in _items(folder.GetBodies())],
                    **{name: _text(adapter, manager, name) for name in names},
                }
            )  # fmt: skip
        feature = feature.GetNextFeature()
    return found


def _number(text: str) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _loop_length(loop: list[list[float]]) -> float:
    from solidworks_mcp.adapters.solidworks import plate_outline as po

    return po.loop_length([tuple(v) for v in loop])  # type: ignore[misc]


def _against_cut_list(
    name: str, plate: dict[str, Any], item: dict[str, Any]
) -> dict[str, bool]:
    """A blank against SolidWorks' own numbers for its sheet-metal cut-list item."""
    inner = sum(_loop_length(hole) for hole in plate["holes"])
    box = sorted(plate["size"])
    listed = sorted(
        v for v in (_number(item["Bounding Box Length"]), _number(item["Bounding Box Width"])) if v is not None
    )  # fmt: skip
    return {
        f"{name}: area {plate['area']} mm² is the cut list's {item['Bounding Box Area-Blank']}": abs(
            plate["area"] - (_number(item["Bounding Box Area-Blank"]) or -1.0)
        ) <= CUT_LIST_MM,
        f"{name}: outline {_loop_length(plate['outer']):.3f} mm is the cut list's {item['Cutting Length-Outer']}": abs(
            _loop_length(plate["outer"]) - (_number(item["Cutting Length-Outer"]) or -1.0)
        ) <= CUT_LIST_MM,
        f"{name}: holes {inner:.3f} mm long, {len(plate['holes'])} of them, as the cut list's {item['Cutting Length-Inner']} and {item['Cut Outs']}": abs(
            inner - (_number(item["Cutting Length-Inner"]) or 0.0)
        ) <= CUT_LIST_MM and len(plate["holes"]) == int(_number(item["Cut Outs"]) or 0),
        f"{name}: {len(plate.get('bends', []))} bend(s), as the cut list's {item['Bends']}": len(
            plate.get("bends", [])
        ) == int(_number(item["Bends"]) or 0),
        f"{name}: thickness {plate['thickness']} is the cut list's {item['Sheet Metal Thickness']}": abs(
            plate["thickness"] - (_number(item["Sheet Metal Thickness"]) or -1.0)
        ) <= CUT_LIST_MM,
        f"{name}: size {box} is the cut list's box {listed}": len(listed) == 2 and all(
            abs(a - b) <= CUT_LIST_MM for a, b in zip(box, listed, strict=True)
        ),
    }  # fmt: skip


class Timer:
    """Wraps ``web_model.read_blanks``: each part's call, its bodies and seconds."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from solidworks_mcp.adapters.solidworks import web_model

        self.calls: list[dict[str, Any]] = []
        original = web_model.read_blanks

        def timed(adapter: Any, model: Any, configuration: str, names: Any) -> Any:
            started = time.perf_counter()
            found = original(adapter, model, configuration, names)
            self.calls.append(
                {
                    "bodies": list(names),
                    "seconds": round(time.perf_counter() - started, 3),
                    "per_body": {
                        name: (blank.seconds if not isinstance(blank, str) else blank)
                        for name, blank in found.items()
                    },
                }
            )
            return found

        monkeypatch.setattr(web_model, "read_blanks", timed)


async def _export_web_model(
    tools: dict[str, Any], target: Path, model_path: str | None = None
) -> tuple[dict[str, Any], dict[str, Any] | None, float]:
    arguments: dict[str, Any] = {"file_path": str(target)}
    if model_path:
        arguments["model_path"] = model_path
    started = time.perf_counter()
    reply = await tools["export_web_model"](arguments)
    seconds = round(time.perf_counter() - started, 3)
    read = read_web_model(target) if target.is_file() else None
    return reply, read, seconds


def _bent(read: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [
        p for p in (read or {}).get("manifest", {}).get("plates", []) if "bends" in p
    ]


async def _sheet(
    tools: dict[str, Any],
    name: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    thickness: float,
) -> None:
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": x1, "y1": y1, "x2": x2, "y2": y2}))
    _ok(await tools["exit_sketch"]())
    _ok(
        await tools["create_base_flange"](
            {"thickness": thickness, "bend_radius": thickness}
        )
    )


async def _holes(
    tools: dict[str, Any],
    face_point: list[float],
    centres: list[tuple[float, float]],
    radius: float,
) -> None:
    _ok(await tools["create_sketch"]({"face_point": face_point}))
    for x, y in centres:
        _ok(await tools["add_circle"]({"center_x": x, "center_y": y, "radius": radius}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_cut_extrude"]({"depth": 10, "end_condition": "ThroughAll"}))


async def test_bent_sheet_metal_parts_as_plates_with_blanks_and_bends(
    scratch: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bound to the test's own SolidWorks (hidden_solidworks.py), it runs hidden
    and draws no view, as a PC agent's does for a preview."""
    pid = os.getenv("SOLIDWORKS_MCP_PID", "").strip()
    if pid.isdigit():
        with WindowGuard(int(pid)) as guard:
            await _run(scratch, tmp_path, monkeypatch, guard)
    else:
        await _run(scratch, tmp_path, monkeypatch, None)


async def _run(
    scratch: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    guard: WindowGuard | None,
) -> None:
    from solidworks_mcp.adapters.solidworks import web_model

    adapter = scratch.adapter
    tools = await _tools(adapter)
    timer = Timer(monkeypatch)
    shown: list[list[str]] = []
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
    checks: dict[str, bool] = {}

    async def _export(
        tools: dict[str, Any], target: Path, model_path: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any] | None, float]:
        """The export, and the SolidWorks windows on screen as it starts and ends."""
        if guard is not None:
            shown.append(guard.visible())
        found = await _export_web_model(tools, target, model_path)
        if guard is not None:
            shown.append(guard.visible())
        return found

    folder = tmp_path / "models"
    folder.mkdir()

    def save(name: str) -> str:
        path = str(folder / name)
        scratch.written_files.append(path)
        return path

    # a. The L bracket, two holes.
    _ok(await tools["create_part"]({"name": "sm_bracket"}))
    await _sheet(tools, "bracket", -50, -30, 50, 30, 2)
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, 30], "length": 20}))
    await _holes(tools, [0, 0, 0], [(-30.0, 0.0), (30.0, 0.0)], 5)
    bracket = save("sm_bracket.SLDPRT")
    _ok(await tools["save_as"]({"file_path": bracket}))
    bracket_items = _cut_list(adapter, adapter.currentModel)
    before = _state(adapter)
    reply_a, read_a, seconds_a = await _export(tools, tmp_path / "a.glb")
    after = _state(adapter)
    plates_a = _bent(read_a)
    checks["a: the tool succeeded"] = reply_a.get("status") == "success"
    checks["a: one bent plate, nothing skipped"] = (
        len(plates_a) == 1 and (reply_a.get("export") or {}).get("skipped_count") == 0
    )
    if plates_a:
        plate = plates_a[0]
        checks["a: blank 100 x 78.712 mm, 2 mm"] = (
            all(
                abs(a - b) < 1e-3
                for a, b in zip(sorted(plate["size"]), sorted(L_BLANK), strict=True)
            )
            and plate["thickness"] == 2.0
        )
        checks["a: one bend, 100 mm, 90°, R2"] = plate["bends"] == [
            {"length": 100.0, "angle": 90.0, "radius": 2.0}
        ]
        checks["a: two Ø10 holes, true circles"] = len(plate["holes"]) == 2 and all(
            len(h) == 2 and abs(math.dist(h[0][:2], h[1][:2]) - 10.0) < 1e-6
            for h in plate["holes"]
        )
        checks["a: never its own mirror image, exact outline"] = (
            plate["mirror"] is False and plate["approx"] is False
        )
        checks.update(_against_cut_list("a", plate, bracket_items[0]))
    checks["a: every document as it was, nothing left open or behind"] = before == after
    # A third hole, unsaved: the blank has it, the part stays modified as it was.
    await _holes(tools, [0, 0, 0], [(0.0, 15.0)], 4)
    before_unsaved = _state(adapter)
    reply_u, read_u, seconds_u = await _export(tools, tmp_path / "a_unsaved.glb")
    after_unsaved = _state(adapter)
    plates_u = _bent(read_u)
    checks["a, unsaved: the blank has the third hole"] = (
        bool(plates_u) and len(plates_u[0]["holes"]) == 3
    )
    checks["a, unsaved: the part still modified, nothing else changed"] = (
        before_unsaved == after_unsaved
        and before_unsaved["documents"][next(iter(before_unsaved["documents"]))][
            "modified"
        ]
        is True
    )
    _ok(await tools["save_file"]())

    # b. The U channel: two bends, a window across one, two holes.
    _ok(await tools["create_part"]({"name": "sm_channel"}))
    await _sheet(tools, "channel", -100, -40, 100, 40, 2)
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, 40], "length": 30}))
    _ok(await tools["add_edge_flange"]({"edge_point": [0, 0, -40], "length": 30}))
    _ok(await tools["create_sketch"]({"plane": "Right"}))
    _ok(await tools["add_rectangle"]({"x1": 30, "y1": -5, "x2": 50, "y2": 8}))
    _ok(await tools["exit_sketch"]({"fully_define": False}))
    _ok(await tools["create_cut_extrude"]({"depth": 20, "both_directions": True}))
    await _holes(tools, [0, 0, 0], [(-60.0, 0.0), (60.0, 0.0)], 5)
    channel = save("sm_channel.SLDPRT")
    _ok(await tools["save_as"]({"file_path": channel}))
    channel_items = _cut_list(adapter, adapter.currentModel)
    before = _state(adapter)
    reply_b, read_b, seconds_b = await _export(tools, tmp_path / "b.glb")
    after = _state(adapter)
    plates_b = _bent(read_b)
    checks["b: one bent plate, nothing skipped"] = (
        len(plates_b) == 1 and (reply_b.get("export") or {}).get("skipped_count") == 0
    )
    if plates_b:
        plate = plates_b[0]
        checks["b: two bends, each 200 mm (the window's one whole), 90°, R2"] = plate[
            "bends"
        ] == [
            {"length": 200.0, "angle": 90.0, "radius": 2.0},
            {"length": 200.0, "angle": 90.0, "radius": 2.0},
        ]
        checks["b: the window is a hole of the blank, with the two holes"] = (
            len(plate["holes"]) == 3
        )
        checks.update(_against_cut_list("b", plate, channel_items[0]))
    checks["b: every document as it was, nothing left open or behind"] = before == after

    # c. Two sheet-metal bodies in one part.
    _ok(await tools["create_part"]({"name": "sm_two_bodies"}))
    await _sheet(tools, "first", 0, 0, 100, 60, 3)
    await _sheet(tools, "second", 200, 0, 320, 50, 3)
    _ok(await tools["add_edge_flange"]({"edge_point": [50, 0, -60], "length": 25}))
    _ok(
        await tools["add_edge_flange"](
            {"edge_point": [260, 0, 0], "length": 40, "angle": 120}
        )
    )
    two = save("sm_two_bodies.SLDPRT")
    _ok(await tools["save_as"]({"file_path": two}))
    two_items = _cut_list(adapter, adapter.currentModel)
    before = _state(adapter)
    reply_c, read_c, seconds_c = await _export(tools, tmp_path / "c.glb")
    after = _state(adapter)
    plates_c = sorted(
        _bent(read_c), key=lambda p: p["bends"][0]["length"] if p["bends"] else 0
    )
    checks["c: two bent plates, nothing skipped"] = (
        len(plates_c) == 2 and (reply_c.get("export") or {}).get("skipped_count") == 0
    )
    if len(plates_c) == 2:
        checks["c: one 100 mm bend at 90°, R3; one 120 mm at 120°, R3"] = [
            p["bends"] for p in plates_c
        ] == [
            [{"length": 100.0, "angle": 90.0, "radius": 3.0}],
            [{"length": 120.0, "angle": 120.0, "radius": 3.0}],
        ]
        for name, plate in zip(("c (100 mm)", "c (120 mm)"), plates_c, strict=True):
            longest = max(plate["size"])
            item = next(
                (
                    i
                    for i in two_items
                    if abs((_number(i["Bounding Box Length"]) or 0.0) - longest)
                    <= CUT_LIST_MM
                ),
                None,
            )
            checks[f"{name}: its cut-list item is found"] = item is not None
            if item is not None:
                checks.update(_against_cut_list(name, plate, item))
    checks["c: every document as it was, nothing left open or behind"] = before == after

    # d. The assembly: the bracket twice, the channel, a plain plate, a member.
    _ok(await tools["create_part"]({"name": "flat_plate"}))
    _ok(await tools["create_sketch"]({"plane": "Top"}))
    _ok(await tools["add_rectangle"]({"x1": 0, "y1": 0, "x2": 150, "y2": 100}))
    _ok(await tools["add_circle"]({"center_x": 75, "center_y": 50, "radius": 9}))
    _ok(await tools["exit_sketch"]())
    _ok(await tools["create_extrusion"]({"depth": 8}))
    flat = save("flat_plate.SLDPRT")
    _ok(await tools["save_as"]({"file_path": flat}))
    reply_f, read_f, _ = await _export(tools, tmp_path / "flat.glb")
    flat_plates = (read_f or {}).get("manifest", {}).get("plates", [])
    # The member's profile built as the Opus platform builds its library:
    # its "Opus code" property reaches the cut list, and the manifest.
    profile = json.loads(SPEC.read_text(encoding="utf-8"))["profiles"][0]
    spec = tmp_path / "profiles.json"
    spec.write_text(json.dumps({"profiles": [profile]}), encoding="utf-8")
    root = tmp_path / "Weldment Profiles"
    _ok(
        await tools["build_weldment_profiles"](
            {"spec_file": str(spec), "root": str(root), "define": "none"}
        )
    )
    profile_file = str(root.joinpath(*profile["path"].split("/")))
    _ok(await tools["create_part"]({"name": "member"}))
    _ok(
        await tools["create_structural_members"](
            {"size": Path(profile_file).stem, "profile_path": profile_file,
             "segments": [[0, 0, 0, 600, 0, 0]], "name": "Post", "define": "none"}
        )
    )  # fmt: skip
    member = save("member.SLDPRT")
    _ok(await tools["save_as"]({"file_path": member}))
    assert (await adapter.create_assembly()).is_success
    for path, x in (
        (bracket, 0.0),
        (bracket, 300.0),
        (channel, 700.0),
        (flat, 1200.0),
        (member, 1600.0),
    ):
        assert (await adapter.insert_component(path, x, 0.0, 0.0)).is_success
    assembly = save("sm_assembly.SLDASM")
    assert (await adapter.save_file(assembly)).is_success
    before = _state(adapter)
    reply_d, read_d, seconds_d = await _export(tools, tmp_path / "d.glb")
    after = _state(adapter)
    manifest_d = (read_d or {}).get("manifest", {})
    plates_d = manifest_d.get("plates", [])
    bent_d = _bent(read_d)
    flat_d = [p for p in plates_d if "bends" not in p]
    checks["d: the tool succeeded, nothing skipped"] = (
        reply_d.get("status") == "success"
        and (reply_d.get("export") or {}).get("skipped_count") == 0
    )
    checks["d: two bent plates: the bracket in 2 pieces, the channel in 1"] = sorted(
        (len(p["bends"]), len(p["nodes"])) for p in bent_d
    ) == [(1, 2), (2, 1)]
    # The bracket was saved with its third hole: its export with it is the one.
    checks["d: the bracket's key as in its own part's export"] = bool(plates_u) and any(
        p["key"] == plates_u[0]["key"] for p in bent_d
    )
    checks["d: the channel's key as in its own part's export"] = bool(plates_b) and any(
        p["key"] == plates_b[0]["key"] for p in bent_d
    )
    checks["d: one member, in one piece"] = [
        len(m["nodes"]) for m in manifest_d.get("members", [])
    ] == [1]
    checks[
        f"d: the member's code is its profile's Opus code, {profile['properties']['Opus code']}"
    ] = [m.get("code") for m in manifest_d.get("members", [])] == [
        profile["properties"]["Opus code"]
    ]
    checks["d: the flat plate: no bends, a prism, its own part's key and outline"] = (
        len(flat_d) == 1
        and len(flat_plates) == 1
        and "bends" not in flat_plates[0]
        and flat_d[0]["mirror"] is True
        and {k: flat_d[0][k] for k in ("key", "outer", "holes", "area", "size")}
        == {k: flat_plates[0][k] for k in ("key", "outer", "holes", "area", "size")}
    )
    if flat_d:
        from solidworks_mcp.adapters.solidworks import plate_outline as po

        form = po.canonical(
            [tuple(v) for v in flat_d[0]["outer"]],  # type: ignore[misc]
            [[tuple(v) for v in h] for h in flat_d[0]["holes"]],  # type: ignore[misc]
            True,
        )
        checks["d: the flat plate's key is a flat plate's (no bends in it)"] = (
            po.plate_key(form, flat_d[0]["thickness"], flat_d[0]["material"])
            == flat_d[0]["key"]
        )
    checks["d: every document as it was, nothing left open or behind"] = before == after

    # e. On purpose: reading a flattened body fails inside the copy.
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("injected failure")

    monkeypatch.setattr(web_model, "_read_blank", broken)
    before = _state(adapter)
    reply_e, read_e, _ = await _export(tools, tmp_path / "e.glb")
    after = _state(adapter)
    skipped = (reply_e.get("export") or {}).get("skipped", [])
    checks["e: the export still succeeds, the bent bodies skipped with why"] = (
        reply_e.get("status") == "success"
        and not _bent(read_e)
        and len(skipped) == 3
        and all("injected failure" in s["reason"] for s in skipped)
    )
    checks["e: every document as it was, the copy closed and deleted"] = before == after

    if guard is not None:
        checks[
            "SolidWorks hidden, no view drawn: no window on screen at any export"
        ] = bool(shown) and not any(shown)
    receipt["windows_on_screen_at_exports"] = shown
    receipt.update(
        {
            "bracket": {"reply": reply_a.get("export"), "seconds": seconds_a, "plates": plates_a, "cut_list": bracket_items,
                        "unsaved_hole": {"seconds": seconds_u, "holes": len(plates_u[0]["holes"]) if plates_u else None}},
            "channel": {"reply": reply_b.get("export"), "seconds": seconds_b, "plates": plates_b, "cut_list": channel_items},
            "two_bodies": {"reply": reply_c.get("export"), "seconds": seconds_c, "plates": plates_c, "cut_list": two_items},
            "assembly": {"reply": reply_d.get("export"), "seconds": seconds_d,
                         "plates": [{k: p.get(k) for k in ("key", "thickness", "size", "area", "mirror", "bends")} | {"pieces": len(p["nodes"])} for p in plates_d],
                         "members": [{"profile": m["profile"], "code": m.get("code"), "length": m["length"], "pieces": len(m["nodes"])} for m in manifest_d.get("members", [])]},
            "injected_failure": {"skipped": skipped},
            "blank_reads": timer.calls,
            "state_after_assembly": after,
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
