"""``export_plate_dxfs``: each distinct plate of a part as a DXF for the cutting table, and plates.csv.

The plates are the part's cut-list items that are no structural member's:
each item gives one DXF of its plate, named
``<mark or description>_t<thickness>_x<quantity>.dxf``, and plates.csv lists
them (:func:`write_listing`). The server writes every file itself, so the call
works in a hidden SolidWorks, as a PC agent's is, and changes nothing in the
part:

- A plate is read as ``export_flat_pattern`` reads a blank
  (:func:`.flat_pattern.read_blanks_of`): a flat plate from its largest flat
  face, a sheet-metal body from its own flat pattern with its bend lines
  (every one from a single copy of the part, which is never flattened). It is
  laid in the canonical pose ``export_web_model``'s manifest gives the same
  plate and written by :mod:`.dxf_writer`: R12 in mm, every cut a closed
  contour on layer 0, the holes before the outline; bend lines on layers of
  their own, or none with ``bend_lines`` false.
- The cut list is read as it stands and never updated:
  ``IBodyFolder::UpdateCutList`` renames or regroups its items whenever it
  isn't current, which leaves the part modified. Bodies the list doesn't hold
  as it would now are grouped by their shape (:func:`plate_key`, the
  manifest's key): bodies in no item (a part without a cut list, or one not
  updated since the body was made) and the bodies of an item whose volumes
  differ (one changed since). A group of an item's shape joins that item; any
  other is named by its first body.
- Nothing is selected, activated or shown, and no SolidWorks export runs.

Until 2026-12-21 SolidWorks wrote each file (``IPartDoc::ExportToDWG2`` of the
plate's largest face, selected). In a hidden SolidWorks 2025 SP4 it ran, but
it cleared the person's selection, left a part modified through its cut-list
update (a list create_plates had just described was renamed, one left behind
regrouped), wrote each face as loose lines and arcs (R2000, a gusset's
outline before its holes), skipped a bent sheet-metal body as no flat plate,
and wrote nothing for a part without a cut list (pitfall #58).
"""

from __future__ import annotations

import csv
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from ...exceptions import InputRefused
from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult
from . import flat_pattern as fp
from . import plate_outline as po
from . import web_model
from .com_utils import as_list
from .weldment_plates import _is_member, _member_item, _text, _volume
from .weldments import _cut_list_folders, _need_part

#: ``swBodyType_e.swSolidBody``.
_SOLID = 0
#: What each body is asked: what reading its plate needs, and its features.
_BODY = (*web_model._BODY, "GetFeatures")
#: An item's bodies are one plate while their volumes agree within this share,
#: or this much (m³): one changed since the list was updated differs.
_SAME_SHARE, _SAME_M3 = 1e-6, 1e-12
#: plates.csv's columns: ``part`` is the part file each row's DXF came from.
_LISTING_FIELDS = [
    "file",
    "mark",
    "description",
    "thickness_mm",
    "quantity",
    "area_mm2",
    "part",
]
#: Why bodies were grouped by their shape (``grouped_by_shape.why``).
NO_CUT_LIST = "the part has no cut list"
OUT_OF_DATE = "the cut list isn't up to date"


@dataclass
class Item:
    """A cut-list item that is no member's, as the list stands.

    Attributes:
        name: The item's name.
        mark: Its ``MARK``, or "".
        description: Its ``Description``, else its name.
        bodies: Its bodies by name, in its order.
    """

    name: str
    mark: str
    description: str
    bodies: list[tuple[str, Any]]


@dataclass
class Plate:
    """One DXF: a plate read, what names it, and the bodies cut from it.

    Attributes:
        item: The cut-list item's name, or for bodies the list doesn't hold,
            the first one's.
        mark: The item's ``MARK``, or "".
        description: Its ``Description``, else its name.
        bodies: The bodies it is cut for, by name; the first is the one read.
        read: Its blank in its canonical pose.
        key: Its shape's key (:func:`plate_key`).
    """

    item: str
    mark: str
    description: str
    bodies: list[str]
    read: fp.BlankRead
    key: str


def plate_key(read: fp.BlankRead, material: str) -> str:
    """A plate's key as the manifest makes it: its canonical outline (and bend lines), thickness and material."""
    return po.plate_key(read.form, round(read.thickness * 1000.0, 2), material)


def cut_list_items(adapter: Any, model: Any) -> tuple[list[Item], set[str]]:
    """The cut list as it stands: its items that are no member's, and every body any item holds.

    Mirrored and patterned members are members too: SolidWorks files them
    under a member item (:func:`.weldment_plates._member_item`).
    """
    items: list[Item] = []
    held: set[str] = set()
    for folder in _cut_list_folders(adapter, model, update=False):
        body_folder = _sw_type_info.flagged(folder.GetSpecificFeature2(), "IBodyFolder")
        raws = as_list(adapter._attempt(lambda f=body_folder: f.GetBodies()))
        if not raws:
            continue
        bodies = [(str(body.Name), body) for body in (_flag(raw) for raw in raws)]
        held.update(name for name, _ in bodies)
        if _member_item(adapter, body_folder, raws):
            continue
        properties = _sw_type_info.flagged(
            folder.CustomPropertyManager, "ICustomPropertyManager"
        )
        name = str(folder.Name)
        items.append(
            Item(
                name,
                _text(adapter, properties, "MARK"),
                _text(adapter, properties, "Description") or name,
                bodies,
            )
        )
    return items, held


def loose_bodies(adapter: Any, model: Any, held: set[str]) -> list[tuple[str, Any]]:
    """The part's solid bodies (hidden ones too) that no cut-list item holds, members left out."""
    part = _sw_type_info.flagged(model, "IPartDoc")
    found: list[tuple[str, Any]] = []
    for raw in as_list(adapter._attempt(lambda: part.GetBodies2(_SOLID, False))):
        body = _flag(raw)
        name = str(body.Name)
        if name not in held and not _is_member(adapter, body):
            found.append((name, body))
    return found


def agrees(adapter: Any, item: Item) -> bool:
    """Whether an item's bodies are one plate as far as their volumes tell.

    A cut list not updated since one of them changed (a hole cut in one twin)
    still holds them together; their volumes then differ. A volume that
    can't be read tells nothing: the item stands.
    """
    if len(item.bodies) < 2:
        return True
    volumes = [_volume(adapter, body) for _, body in item.bodies]
    first = volumes[0]
    if first is None:
        return True
    limit = max(_SAME_SHARE * abs(first), _SAME_M3)
    return all(volume is None or abs(volume - first) <= limit for volume in volumes)


def plates_of(
    adapter: Any, model: Any, configuration: str
) -> tuple[list[Plate], list[dict[str, str]], dict[str, Any] | None]:
    """The part's plates, the items and bodies that are none (with why), and what was grouped by shape.

    Args:
        adapter: The connected adapter.
        model: The part's ``IModelDoc2``.
        configuration: Its active configuration.

    Returns:
        tuple: The plates, in the cut list's order and then the groups;
        ``skipped`` (each ``item`` and ``reason``); and ``grouped_by_shape``
        (``why``, ``bodies`` and ``items``) when the list didn't hold some
        bodies as it would now, else None.
    """
    items, held = cut_list_items(adapter, model)
    whole: list[Item] = []
    split: list[Item] = []
    for item in items:
        (whole if agrees(adapter, item) else split).append(item)
    # A split item's first body keeps its names; the rest of it, and the bodies
    # in no item, are named by their own.
    leads = [item.bodies[0] for item in split]
    pool = leads + [b for item in split for b in item.bodies[1:]]
    pool += loose_bodies(adapter, model, held)
    chosen = [item.bodies[0] for item in whole] + pool
    found = fp.read_blanks_of(adapter, model, configuration, chosen)
    material = {
        name: web_model.body_material_of(adapter, body, configuration)
        for name, body in chosen
    }
    owner = {name: item for item in split for name, _ in item.bodies}
    leader = {item.bodies[0][0]: item for item in split}
    plates: list[Plate] = []
    skipped: list[dict[str, str]] = []
    by_key: dict[str, Plate] = {}
    for item in whole:
        name = item.bodies[0][0]
        read = found[name]
        if isinstance(read, fp.Unread):
            skipped.append({"item": item.name, "reason": _why(read)})
            continue
        plate = Plate(
            item.name,
            item.mark,
            item.description,
            [n for n, _ in item.bodies],
            read,
            plate_key(read, material[name]),
        )
        plates.append(plate)
        by_key.setdefault(plate.key, plate)
    for name, _ in pool:
        read = found[name]
        if isinstance(read, fp.Unread):
            skipped.append(
                {
                    "item": owner[name].name if name in owner else name,
                    "reason": _why(read),
                }
            )
            continue
        key = plate_key(read, material[name])
        if key in by_key:
            by_key[key].bodies.append(name)
            continue
        lead = leader.get(name)
        plate = (
            Plate(lead.name, lead.mark, lead.description, [name], read, key)
            if lead is not None
            else Plate(name, "", name, [name], read, key)
        )
        plates.append(plate)
        by_key[key] = plate
    grouped = None
    if pool:
        grouped = {
            "why": OUT_OF_DATE if held else NO_CUT_LIST,
            "bodies": [name for name, _ in pool],
            "items": [item.name for item in split],
        }
    return plates, skipped, grouped


def write_plates(
    plates: Sequence[Plate], out_dir: str, prefix: str, bend_lines: bool
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Write each plate's DXF; the files' entries, and the plates whose file couldn't be written.

    A name another plate of this export took gets ``-2``, ``-3``... after its
    mark or description (two items marked alike would otherwise share a file).
    """
    files: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    taken: set[str] = set()
    for plate in plates:
        read = plate.read
        thickness_mm = read.thickness * 1000.0
        stem = _free_stem(
            prefix,
            plate.mark or plate.description,
            thickness_mm,
            len(plate.bodies),
            taken,
        )
        path = os.path.join(out_dir, f"{stem}.dxf")
        try:
            fp.write_file(path, fp.blank_file(read, bend_lines))
        except OSError as error:
            failed.append(
                {"item": plate.item, "reason": f"its DXF couldn't be written: {error}"}
            )
            continue
        summary = fp.blank_summary(read, bend_lines)
        files.append(
            {
                "file": path,
                "mark": plate.mark,
                "description": plate.description,
                "thickness_mm": round(thickness_mm, 2),
                "quantity": len(plate.bodies),
                "area_mm2": summary["area_mm2"],
                "item": plate.item,
                "body": plate.bodies[0],
                "bodies": list(plate.bodies),
                **{
                    key: value
                    for key, value in summary.items()
                    if key not in ("thickness_mm", "area_mm2")
                },
            }
        )
    return files, failed


def _free_stem(
    prefix: str, base: str, thickness_mm: float, quantity: int, taken: set[str]
) -> str:
    """``<prefix><base>_t<thickness>_x<quantity>`` as a safe file name, ``-2``... after ``base`` once taken."""
    count = 1
    while True:
        name = base if count == 1 else f"{base}-{count}"
        stem = _slug(f"{prefix}{name}_t{thickness_mm:g}_x{quantity}")
        if stem.casefold() not in taken:
            taken.add(stem.casefold())
            return stem
        count += 1


def _why(read: fp.Unread) -> str:
    """A skipped body's reason, as the reply gives it."""
    return (
        f"its blank can't be read: {read.reason}" if read.sheet_metal else read.reason
    )


def _flag(raw: Any) -> Any:
    return web_model._members(raw, _BODY)


def write_listing(
    out_dir: str, prefix: str, part: str, files: list[dict[str, Any]]
) -> dict[str, Any]:
    """Write plates.csv for ``part``'s DXFs, and remove the DXFs its last export left.

    A DXF the last export of the same part listed and this one didn't write
    (its plate deleted, or its quantity changed) is removed, so nobody cuts
    it. Only names the list gave, plain file names ending ``.dxf`` in
    ``out_dir``, are touched; a list another part wrote is replaced and its
    DXFs left.

    Args:
        out_dir: The DXFs' folder.
        prefix: Put before the list's name, as before the DXFs'.
        part: The part file the DXFs came from.
        files: The DXFs written (each ``file`` and its list columns; other
            keys are not listed).

    Returns:
        dict[str, Any]: ``csv`` and ``removed``; ``kept_stale`` (a DXF that
        couldn't be removed, open elsewhere) and ``listing_was`` (the other
        part whose list was replaced) when they apply.
    """
    listing = os.path.join(out_dir, f"{prefix}plates.csv")
    owner, listed = _read_listing(listing)
    with open(listing, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=_LISTING_FIELDS, extrasaction="ignore"
        )
        writer.writeheader()
        for row in files:
            writer.writerow(
                {**row, "file": os.path.basename(row["file"]), "part": part}
            )
    data: dict[str, Any] = {"csv": listing, "removed": []}
    if owner is None:
        return data
    if owner.casefold() != part.casefold():
        data["listing_was"] = owner
        return data
    written = {os.path.basename(row["file"]).casefold() for row in files}
    kept: list[str] = []
    for name in listed:
        if (
            name.casefold() in written
            or os.path.basename(name) != name
            or not name.casefold().endswith(".dxf")
        ):
            continue
        path = os.path.join(out_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            os.remove(path)
        except OSError:
            kept.append(path)
        else:
            data["removed"].append(path)
    if kept:
        data["kept_stale"] = kept
    return data


def _read_listing(path: str) -> tuple[str | None, list[str]]:
    """The part a plates.csv was written for and the DXFs it lists.

    ``None`` for no list, an unreadable one, one from before the ``part``
    column, or one naming more than one part.
    """
    try:
        with open(path, newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
    except (OSError, UnicodeDecodeError, csv.Error):
        return None, []
    owners = {(row.get("part") or "").strip() for row in rows}
    names = [(row.get("file") or "").strip() for row in rows]
    if len(owners) != 1 or "" in owners:
        return None, []
    return owners.pop(), [name for name in names if name]


def _slug(text: str) -> str:
    """A file name from free text: letters, digits, dot, dash and underscore."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")


class SolidWorksPlateDxfsMixin:
    """``export_plate_dxfs``: each distinct plate's DXF, written by the server."""

    async def export_plate_dxfs(
        self, params: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Write a DXF of each distinct plate of the active part (no member's), and plates.csv.

        Args:
            params: ``output_dir``; optionally ``prefix`` and ``bend_lines``
                (false leaves the bend lines out).

        Returns:
            AdapterResult[dict[str, Any]]: ``files`` (each ``file``,
            ``mark``, ``description``, ``thickness_mm``, ``quantity``,
            ``area_mm2``, ``item``, ``body``, ``bodies`` and what the file
            holds, as :func:`.flat_pattern.blank_summary` says it),
            ``skipped`` (each ``item`` and ``reason``), ``csv`` and
            ``removed``; ``grouped_by_shape``, ``kept_stale`` and
            ``listing_was`` when they apply.
        """
        adapter: Any = self
        if wrong := _need_part(adapter, "export_plate_dxfs"):
            return wrong
        out_dir = str(params["output_dir"])
        prefix = str(params.get("prefix") or "")
        bend_lines = params.get("bend_lines", True) is not False

        def run() -> dict[str, Any]:
            model = _sw_type_info.flagged(adapter.currentModel, "IModelDoc2")
            model_path = str(
                adapter._attempt(lambda: model.GetPathName(), default="") or ""
            )
            if not model_path:
                raise InputRefused(
                    "The part has never been saved; save it with save_file, then "
                    "export its plates."
                )
            configuration = str(
                adapter._attempt(
                    lambda: model.ConfigurationManager.ActiveConfiguration.Name,
                    default="",
                )
                or ""
            )
            plates, skipped, grouped = plates_of(adapter, model, configuration)
            os.makedirs(out_dir, exist_ok=True)
            files, failed = write_plates(plates, out_dir, prefix, bend_lines)
            listed = write_listing(out_dir, prefix, os.path.basename(model_path), files)
            data: dict[str, Any] = {
                "files": files,
                "skipped": skipped + failed,
                **listed,
            }
            if grouped is not None:
                data["grouped_by_shape"] = grouped
            return data

        return cast(
            "AdapterResult[dict[str, Any]]",
            adapter._handle_com_operation("export_plate_dxfs", run),
        )
