"""``export_flat_pattern``: a part's cutting blank as a DXF the server writes itself.

SolidWorks' own export (``IPartDoc::ExportToDWG2``) leaves the part modified,
refuses a part that isn't the active document (a component's), fails with
forward slashes in its paths, and in a SolidWorks whose windows are hidden, as
a PC agent's are, threw ``RPC_E_SERVERFAULT`` and broke the calls after it
(COM pitfall #57). So SolidWorks exports nothing here: the blank is read as
``export_web_model`` reads its plates, and :mod:`.dxf_writer` writes the file.

- A sheet-metal body: its own flat pattern, read from a copy of the part saved
  as it stands in memory and opened unseen (:func:`.web_model.read_blanks`),
  with its bend lines (where each runs, which way and how far it bends, its
  inner radius).
- Any other body: a flat plate's largest flat face
  (:func:`.web_model.read_flat_plate`); a body that is no flat plate is
  refused, with why.

The blank is laid in its canonical pose (:func:`.plate_outline.canonical`: the
smallest box round it, the long side along x, the box's corner at the origin),
the pose ``export_web_model``'s manifest gives the same plate. Nothing is
selected, flattened, activated or shown: every open document keeps its state.
A component of the active assembly is read from its own part document, in the
configuration the assembly uses.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from ...exceptions import InputRefused
from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult, AdapterResultStatus
from . import dxf_writer, web_model
from . import plate_outline as po
from .com_utils import as_list
from .io import _doc_type, _wrap_component

#: ``swDocumentTypes_e``.
_PART, _ASSEMBLY = 1, 2
#: ``swBodyType_e.swSolidBody``.
_SOLID = 0
#: A refusal lists at most this many names.
_LISTED = 20


@dataclass(frozen=True)
class Target:
    """The part a blank is read from.

    Attributes:
        model: The part's ``IModelDoc2`` (a component's own document too).
        configuration: The configuration its bodies are shown in.
        bodies: Its visible solid bodies, by name.
        label: What the messages call it: the part's title, or the component.
        component: The component's name, when one was asked for.
    """

    model: Any
    configuration: str
    bodies: list[tuple[str, Any]]
    label: str
    component: str | None = None


@dataclass(frozen=True)
class BlankRead:
    """A body's blank in its canonical pose, and where it came from.

    Attributes:
        form: The outline, holes and bend lines (None for a flat plate).
        thickness: The sheet's thickness, m.
        approx: Whether a curve other than a line or circle was tessellated.
        source: ``flat_pattern`` (a sheet-metal body) or ``face`` (a flat plate).
        face_area: A flat plate's face area as SolidWorks gives it (m²).
    """

    form: po.Canonical
    thickness: float
    approx: bool
    source: str
    face_area: float | None = None


def _listed(names: Sequence[str]) -> str:
    """Names for a message: the first :data:`_LISTED`, and how many more."""
    shown = ", ".join(names[:_LISTED]) or "none"
    more = len(names) - _LISTED
    return f"{shown} and {more} more" if more > 0 else shown


def _bodies(raws: Any) -> list[tuple[str, Any]]:
    """Solid bodies by name, flagged for what the reading calls on them."""
    found = []
    for raw in as_list(raws):
        body = web_model._members(raw, web_model._BODY)
        found.append((str(body.Name), body))
    return found


def part_target(adapter: Any, model: Any) -> Target:
    """The active part: its visible solid bodies in its active configuration."""
    model = _sw_type_info.flagged(model, "IModelDoc2")
    part = _sw_type_info.flagged(model, "IPartDoc")
    configuration = str(
        adapter._attempt(
            lambda: model.ConfigurationManager.ActiveConfiguration.Name, default=""
        )
        or ""
    )
    title = str(adapter._attempt(lambda: model.GetTitle(), default="") or "the part")
    bodies = _bodies(
        adapter._attempt(lambda: part.GetBodies2(_SOLID, True), default=None)
    )
    return Target(model, configuration, bodies, title)


def component_target(adapter: Any, model: Any, name: str) -> Target:
    """A component of the active assembly, by its name (``bracket-1``, or
    ``frame-1/bracket-1`` inside a sub-assembly): its part, in the configuration
    the assembly uses, never opened in a window or activated.

    Raises:
        LookupError: No component has the name.
        InputRefused: It is suppressed, not loaded, or an assembly.
    """
    assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
    names: list[str] = []
    component = None
    for raw in as_list(
        adapter._attempt(lambda: assembly.GetComponents(False), default=None)
    ):
        # Name2 is a property: only the component asked for is flagged.
        wrapped = _wrap_component(adapter, raw)
        found = str(adapter._attempt(lambda w=wrapped: w.Name2, default="") or "")
        names.append(found)
        if found == name:
            component = _sw_type_info.flagged(wrapped, "IComponent2")
            break
    if component is None:
        raise LookupError(
            f"Component not found: {name}. The assembly holds: {_listed(names)}."
        )
    if adapter._attempt(lambda: bool(component.IsSuppressed()), default=False):
        raise InputRefused(
            f"Component {name} is suppressed: unsuppress it to export its blank."
        )
    document = adapter._attempt(lambda: component.GetModelDoc2())
    if document is None:
        raise InputRefused(
            f"Component {name} is lightweight, so its part isn't loaded: resolve "
            "it, then export its blank."
        )
    document = _sw_type_info.flagged(document, "IModelDoc2")
    if int(adapter._attempt(lambda: document.GetType(), default=0) or 0) != _PART:
        raise InputRefused(
            f"Component {name} is an assembly: name one of its parts, as "
            f"{name}/<part>-1."
        )
    configuration = str(
        adapter._attempt(lambda: component.ReferencedConfiguration, default="") or ""
    )
    bodies = _bodies(
        adapter._attempt(lambda: component.GetBodies2(_SOLID), default=None)
    )
    return Target(document, configuration, bodies, name, name)


def pick_body(target: Target, wanted: str | None) -> tuple[str, Any]:
    """The body to export: the one named, else the part's only one.

    Raises:
        InputRefused: No body, no body of that name, or several and none named.
    """
    names = [name for name, _ in target.bodies]
    if not names:
        raise InputRefused(
            f"{target.label} shows no solid body, so no file was written."
        )
    if wanted is not None:
        for name, body in target.bodies:
            if name == wanted:
                return name, body
        raise InputRefused(
            f"No body named '{wanted}' in {target.label}; its bodies: {_listed(names)}."
        )
    if len(names) > 1:
        raise InputRefused(
            f"{target.label} has {len(names)} solid bodies ({_listed(names)}): name "
            "one with body. Each blank is a file of its own."
        )
    return target.bodies[0]


@dataclass(frozen=True)
class Unread:
    """Why a body has no blank.

    Attributes:
        sheet_metal: Whether it is sheet metal (its flat pattern couldn't be
            read), or a body that is no flat plate.
        reason: Why, as :func:`.web_model.read_blanks` or
            :func:`.web_model.read_flat_plate` says it.
    """

    sheet_metal: bool
    reason: str


def read_blanks_of(
    adapter: Any, model: Any, configuration: str, bodies: Sequence[tuple[str, Any]]
) -> dict[str, BlankRead | Unread]:
    """Each body's blank in its canonical pose, by name, or why it has none.

    A sheet-metal body's comes from its own flat pattern, every one of them
    from one copy of the part (:func:`.web_model.read_blanks`); any other
    body must be a flat plate, read from its largest flat face.

    Args:
        adapter: The connected adapter.
        model: The part's ``IModelDoc2`` (a component's own document too).
        configuration: The configuration the bodies are shown in.
        bodies: The bodies by name, flagged as :data:`.web_model._BODY` says.

    Returns:
        dict[str, BlankRead | Unread]: For each name, its blank or why not.
    """
    found: dict[str, BlankRead | Unread] = {}
    sheet: list[str] = []
    for name, body in bodies:
        if adapter._attempt(lambda b=body: bool(b.IsSheetMetal()), default=False):
            sheet.append(name)
            continue
        _, _, faces = web_model.read_body(adapter, body, True, triangles=False)
        plate = web_model.read_flat_plate(adapter, body, faces)
        if isinstance(plate, str):
            found[name] = Unread(False, plate)
            continue
        form = po.canonical(plate.outer, plate.holes, plate.mirror)
        found[name] = BlankRead(
            form, plate.thickness, plate.approx, "face", plate.face_area
        )
    if sheet:
        blanks = web_model.read_blanks(adapter, model, configuration, sheet)
        for name in sheet:
            blank = blanks.get(name, "it wasn't read")
            if isinstance(blank, str):
                found[name] = Unread(True, blank)
                continue
            # Looked at from both sides: one pose whichever side it was flattened from.
            form = po.canonical(blank.outer, blank.holes, True, blank.bends)
            found[name] = BlankRead(form, blank.thickness, blank.approx, "flat_pattern")
    return found


def read_blank(adapter: Any, target: Target, name: str, body: Any) -> BlankRead:
    """A body's blank in its canonical pose: a sheet-metal body's flat pattern, a flat plate's face.

    Raises:
        InputRefused: The body is neither sheet metal nor a flat plate.
        ValueError: A sheet-metal body's blank can't be read, and why.
    """
    blanks = read_blanks_of(adapter, target.model, target.configuration, [(name, body)])
    found = blanks[name]
    if isinstance(found, BlankRead):
        return found
    if found.sheet_metal:
        raise ValueError(f"The blank of {name} can't be read: {found.reason}")
    raise InputRefused(
        f"{name} is neither sheet metal nor a flat plate ({found.reason}), so it "
        "has no blank to cut."
    )


def blank_summary(read: BlankRead, bend_lines: bool) -> dict[str, Any]:
    """What a blank's file holds, in mm: what the reply says and a cut list compares.

    ``outline_mm`` and ``holes_mm`` are the cut lengths (SolidWorks' cut list
    names them Cutting Length-Outer and -Inner), ``bends`` one entry per bend
    line in the file's order, and ``layers`` the layers the file uses.
    """
    form = read.form
    bends = list(form.bends or [])
    area = abs(po.loop_area(form.outer)) - sum(
        abs(po.loop_area(hole)) for hole in form.holes
    )
    summary: dict[str, Any] = {
        "source": read.source,
        "thickness_mm": round(read.thickness * 1000.0, 3),
        "size_mm": [round(form.width, 3), round(form.height, 3)],
        "area_mm2": round(area, 2),
        "outline_mm": round(po.loop_length(form.outer), 3),
        "holes": len(form.holes),
        "holes_mm": round(sum(po.loop_length(hole) for hole in form.holes), 3),
        "bends": [
            {
                "length": round(line.length, 2),
                "angle": round(line.angle, 4) + 0.0,
                "radius": round(line.radius, 4) + 0.0,
                "direction": "up" if line.up else "down",
            }
            for line in bends
        ],
        "layers": dxf_writer.layers_of(bends if bend_lines else []),
        "approx": read.approx,
    }
    if read.face_area is not None:
        summary["face_area_mm2"] = round(read.face_area * 1e6, 1)
    return summary


def blank_file(read: BlankRead, bend_lines: bool) -> bytes:
    """The blank's DXF, its bend lines left out unless ``bend_lines``."""
    form = read.form
    return dxf_writer.blank_dxf(
        form.outer, form.holes, list(form.bends or []) if bend_lines else []
    )


def write_file(path: str, data: bytes) -> None:
    """Write ``data`` to ``path`` whole or not at all (a partial file, then a rename)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    partial = f"{path}.partial"
    try:
        with open(partial, "wb") as handle:
            handle.write(data)
        os.replace(partial, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(partial)
        raise


def sample_flat_pattern(bend_lines: bool = True) -> tuple[bytes, dict[str, Any]]:
    """A blank's DXF without SolidWorks (for the mock adapter and tests).

    The 2 mm L bracket of :func:`.web_model.sample_web_model`: its 100 x
    78.712 mm blank (60 mm and a 20 mm flange, radius 2, K 0.5), one 90 degree
    bend, down as its canonical pose shows the blank.

    Returns:
        tuple[bytes, dict[str, Any]]: The file, and what it holds as
        :func:`blank_summary` says it, with its ``body``.
    """
    outer = [
        (0.0, 0.0, 0.0),
        (100.0, 0.0, 0.0),
        (100.0, 78.7124, 0.0),
        (0.0, 78.7124, 0.0),
    ]
    bend = po.BendLine((0.0, 58.3562), (100.0, 58.3562), True, 90.0, 2.0)
    read = BlankRead(
        po.canonical(outer, [], True, [bend]), 0.002, False, "flat_pattern"
    )
    return blank_file(read, bend_lines), {
        "body": "Bracket1",
        **blank_summary(read, bend_lines),
    }


class SolidWorksFlatPatternMixin:
    """``export_flat_pattern``: a blank's DXF, read without SolidWorks' export."""

    async def export_flat_pattern(
        self, params: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Write the blank of the active part, or of a component of the active assembly, as a DXF.

        Args:
            params: ``file_path`` (a .dxf); optionally ``component`` (a
                component of the active assembly), ``body`` (one body of a
                part of several) and ``bend_lines`` (false leaves them out).

        Returns:
            AdapterResult[dict[str, Any]]: ``file_path``, ``size_bytes``,
            ``body``, ``configuration`` (and ``component``), and what the file
            holds (:func:`blank_summary`).
        """
        adapter: Any = self
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="No active model"
            )
        path = os.path.abspath(str(params["file_path"]))
        if os.path.splitext(path)[1].lower() != ".dxf":
            return AdapterResult(
                status=AdapterResultStatus.ERROR, error="file_path must end in .dxf"
            )
        component = str(params.get("component") or "").strip() or None
        wanted = str(params.get("body") or "").strip() or None
        bend_lines = params.get("bend_lines", True) is not False
        kind = _doc_type(adapter)
        if kind != (_ASSEMBLY if component else _PART):
            names = {_PART: "a part", _ASSEMBLY: "an assembly", 3: "a drawing"}
            needed = (
                "an active assembly document when component is given"
                if component
                else "an active part document, or an assembly with component"
            )
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error=(
                    f"export_flat_pattern needs {needed} (the active document "
                    f"is {names.get(kind or 0, 'of an unknown kind')})."
                ),
            )

        def run() -> dict[str, Any]:
            model = adapter.currentModel
            target = (
                component_target(adapter, model, component)
                if component
                else part_target(adapter, model)
            )
            name, body = pick_body(target, wanted)
            read = read_blank(adapter, target, name, body)
            data = blank_file(read, bend_lines)
            write_file(path, data)
            found: dict[str, Any] = {
                "file_path": path,
                "size_bytes": len(data),
                "body": name,
                "configuration": target.configuration,
            }
            if target.component:
                found["component"] = target.component
            return {**found, **blank_summary(read, bend_lines)}

        return cast(
            "AdapterResult[dict[str, Any]]",
            adapter._handle_com_operation("export_flat_pattern", run),
        )
