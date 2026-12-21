"""Weldment tools: structural members, the profile library, joints, end caps and the cut list.

What a steel fabricator builds a frame, truss or platform with: one call puts
a profile (IPE, HEB, SHS, RHS, UPN, angle...) from SolidWorks' weldment
library on many sketch segments, the joint check measures where members run
into each other or end in the air, end caps close hollow ends, and the cut
list gives every member's length, end angles, quantity and mass for the shop.
A materials catalog becomes profiles of that library in one call too.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from fastmcp import FastMCP
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from ..adapters.base import SolidWorksAdapter
from ..adapters.solidworks.plate_dxfs import OUT_OF_DATE
from ..adapters.solidworks.weldment_cuts import check_cut
from ..adapters.solidworks.weldment_plates import check_plate, plate_frame
from ..adapters.solidworks.weldment_profiles import (
    check_outline,
    check_path,
    lost_solidworks,
    net_area,
    path_key,
)
from ..adapters.solidworks.weldment_seams import (
    SEAM,
    SEAM_ANGLE,
    SEAM_TURNS,
    seam_properties,
    section_turns,
)
from .document_target import DocumentInput
from .file_writes import writes_file
from .input_compat import CompatInput
from .tool_boundary import (
    InvalidInputError,
    ToolOperationError,
    describe_validation_error,
    normalize_input,
    require_capability,
    require_success,
    with_tool_boundary,
)


class ListWeldmentProfilesInput(CompatInput):
    """Input schema for reading the weldment profile library.

    Attributes:
        standard (str | None): One standard's types and sizes.
        profile_type (str | None): One type's sizes (needs ``standard``).
        query (str | None): Words to search type and size names for.
        limit (int): The most search results.
    """

    standard: str | None = Field(
        default=None,
        description="A standard's folder, e.g. 'DIN', 'BSI', 'iso', 'ansi'",
    )
    profile_type: str | None = Field(
        default=None,
        description="A profile type of that standard, e.g. 'ipe', 'hea', 'shs'",
    )
    query: str | None = Field(
        default=None,
        description="Search words over every type and size, e.g. 'HEB400', "
        "'shs 250x250', 'ipe 300'",
    )
    limit: int = Field(default=50, ge=1, le=500, description="The most search results")

    @model_validator(mode="after")
    def _type_needs_standard(self) -> ListWeldmentProfilesInput:
        """A type is looked up within its standard."""
        if self.profile_type and not self.standard:
            raise ValueError("profile_type needs standard")
        return self


#: One straight segment: start and end point, mm.
Segment = list[float]
#: The most segments one call takes.
MAX_SEGMENTS = 2000


def check_segments(segments: list[Any], where: str = "segment") -> list[list[float]]:
    """Segments as six numbers each with a length, or ``ValueError`` naming the bad one."""
    checked = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, (list, tuple)) or len(segment) != 6:
            raise ValueError(
                f"{where} {index} isn't six numbers; give x1, y1, z1, x2, y2, z2"
            )
        try:
            values = [float(v) for v in segment]
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"{where} {index} has a value that isn't a number"
            ) from error
        if math.dist(values[:3], values[3:]) < 0.001:
            raise ValueError(f"{where} {index} has no length")
        checked.append(values)
    return checked


def load_segments(path: str) -> list[list[float]]:
    """The segments a JSON file holds: a list of six-number lists, or ``{"segments": [...]}``.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, or holds anything else.
    """
    if not os.path.isfile(path):
        raise InvalidInputError(f"segments_file {path!r} doesn't exist")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise InvalidInputError(
            f"segments_file {path!r} isn't readable JSON: {error}"
        ) from error
    if isinstance(data, dict):
        data = data.get("segments")
    if not isinstance(data, list) or not data:
        raise InvalidInputError(
            f"segments_file {path!r} must hold a list of [x1, y1, z1, x2, y2, z2] "
            'segments, or {"segments": [...]}'
        )
    if len(data) > MAX_SEGMENTS:
        raise InvalidInputError(
            f"segments_file {path!r} has {len(data)} segments; one call takes "
            f"{MAX_SEGMENTS}: split it"
        )
    try:
        return check_segments(data, "segments_file entry")
    except ValueError as error:
        raise InvalidInputError(f"{error} ({path})") from error


class SeamTarget(BaseModel):
    """Where welded tubes' seams should face: one direction or point.

    Attributes:
        toward (list[float] | None): A direction.
        toward_point (list[float] | None): A point to face, mm.
        away_from_point (list[float] | None): A point to face away from, mm.
    """

    model_config = ConfigDict(extra="forbid")

    toward: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="A direction, [x, y, z]: [0, -1, 0] down (a handrail's "
        "underside), [0, 0, -1] the back (against a wall)",
    )
    toward_point: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="A point to face, [x, y, z] mm: a frame's middle, the wall "
        "or cladding behind it",
    )
    away_from_point: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="A point to face away from, [x, y, z] mm: where people stand "
        "or look from",
    )

    @model_validator(mode="after")
    def _one_way(self) -> SeamTarget:
        """One of the three; a direction of some length."""
        given = [v for v in (self.toward, self.toward_point, self.away_from_point) if v]
        if len(given) != 1:
            raise ValueError("give one of toward, toward_point and away_from_point")
        if self.toward is not None and math.hypot(*self.toward) < 1e-9:
            raise ValueError("toward is a direction: give a vector of some length")
        return self


#: How a call asks seams to face: a word or a :class:`SeamTarget`.
Seams = Literal["inside", "down"] | SeamTarget

_SEAMS_HELP = (
    "Where welded tubes' seams face (the profile says it is welded: "
    "build_weldment_profiles' seam): 'inside' (toward the middle of the members "
    "drawn: a frame's inside), 'down' (against up: a handrail's or a beam's "
    "underside), or {toward: [x, y, z]}, {toward_point: [x, y, z] mm} or "
    "{away_from_point: [x, y, z] mm} (where people look from). The hidden side: "
    "inside a frame, against a wall, under cladding, downward"
)


class CreateStructuralMembersInput(CompatInput, DocumentInput):
    """Input schema for a structural member feature.

    Attributes:
        define (str): How the new 3D sketch is tied down.
        folder (str | None): The feature-tree folder for the new features.
        size (str): The profile size, e.g. ``IPE300``.
        standard (str | None): The library standard, e.g. ``DIN``.
        profile_type (str | None): The library type, e.g. ``ipe``.
        profile_path (str | None): A ``.sldlfp`` of your own instead.
        segments (list[list[float]] | None): Lines to draw, mm.
        sketch (str | None): An existing sketch to use instead.
        segment_names (list[str] | None): Only these segments of it.
        corner_treatment (str): Where segments of one chain meet.
        up (list[float] | None): Where each profile's height points.
        rotation (float): Profile turn about the member axis, degrees.
        mirror_profile (str): Mirror the profile about an axis.
        merge_arcs (bool): One body for tangent arc segments.
        grouping (str): How segments are grouped.
        name (str | None): The feature's name.
        sketch_name (str | None): The new 3D sketch's name.
        seams (str | SeamTarget | None): Where welded tubes' seams face.
    """

    size: str = Field(
        min_length=1,
        description="Profile size as the library names it, e.g. 'IPE300', 'HE400B', "
        "'RHS100x100x5' (list_weldment_profiles finds it)",
    )
    standard: str | None = Field(
        default=None, description="Library standard, e.g. 'DIN'"
    )
    profile_type: str | None = Field(
        default=None, description="Library profile type, e.g. 'ipe', 'hea', 'shs'"
    )
    profile_path: str | None = Field(
        default=None,
        description="A .sldlfp profile of your own instead of standard and "
        "profile_type; for a file of one size (a library with a file per size, "
        "as build_weldment_profiles writes), size is its file name",
    )
    segments: list[Segment] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_SEGMENTS,
        description="Member axes to draw as a new 3D sketch, each "
        "[x1, y1, z1, x2, y2, z2] in mm; draw a continuous member as one segment",
    )
    segments_file: str | None = Field(
        default=None,
        description="A .json file of segments instead of segments: a list of "
        '[x1, y1, z1, x2, y2, z2] in mm (or {"segments": [...]}), such as a '
        "script writes for a lattice",
    )
    sketch: str | None = Field(
        default=None,
        description="An existing sketch (2D or 3D) whose lines and arcs to use instead",
    )
    segment_names: list[str] | None = Field(
        default=None,
        description="Only these segments of sketch, e.g. ['Line1', 'Line4']",
    )
    corner_treatment: Literal["miter", "butt1", "butt2", "none"] = Field(
        default="miter",
        description="Where segments of one chain meet: 'miter', 'butt1', 'butt2' or 'none'",
    )
    up: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Which way each profile's height (its web, the 150 of an "
        "RHS 150x100) points, [x, y, z], taken square to each member. Default "
        "model y: beams, rafters and braces upright, sloped ones not rolled. "
        "Purlins square to a roof: the roof's normal; columns: the way their "
        "height faces in plan, e.g. [1, 0, 0] (up can't run along a member)",
    )
    rotation: float = Field(
        default=0.0,
        description="A further turn of the profile about the member's axis, "
        "degrees, after up (45 sets an angle's legs diagonal)",
    )
    mirror_profile: Literal["none", "horizontal", "vertical"] = Field(
        default="none",
        description="Mirror the profile about its horizontal or vertical axis",
    )
    merge_arcs: bool = Field(
        default=False, description="Make tangent arc segments one body"
    )
    grouping: Literal["auto", "single", "each"] = Field(
        default="auto",
        description="'auto' groups segments joined end to end (mitred corners); "
        "'single' one group; 'each' one group per segment",
    )
    name: str | None = Field(default=None, description="Name for the new feature")
    sketch_name: str | None = Field(
        default=None,
        description="Name for the new 3D sketch drawn from segments; default "
        "'<name> skeleton'",
    )
    define: Literal["dimensions", "none"] = Field(
        default="dimensions",
        description="'dimensions' ties every node of the new 3D sketch to the "
        "Right, Top and Front planes (its x, y and z as dimensions the user can "
        "edit; a Fix relation where SolidWorks refuses one), so the skeleton is "
        "fully defined and nothing moves when dragged; 'none' leaves it under "
        "defined, for a quick draft",
    )
    folder: str | None = Field(
        default=None,
        description="Put the member feature and its sketch in this feature-tree "
        "folder (made if missing), e.g. 'Tower' or 'Bracing'",
    )
    seams: Seams | None = Field(default=None, description=_SEAMS_HELP)

    @model_validator(mode="after")
    def _one_profile_one_path(self) -> CreateStructuralMembersInput:
        """A profile from the library or a file, on segments or a sketch."""
        if not self.profile_path and not (self.standard and self.profile_type):
            raise ValueError("give standard and profile_type, or profile_path")
        given = [
            x is not None for x in (self.segments, self.segments_file, self.sketch)
        ]
        if sum(given) != 1:
            raise ValueError("give segments, segments_file or sketch, one of them")
        check_segments(self.segments or [])
        if self.segment_names and not self.sketch:
            raise ValueError("segment_names needs sketch")
        if self.up is not None and math.hypot(*self.up) < 1e-9:
            raise ValueError("up is a direction: give a vector of some length")
        return self


class CreateTrimExtendInput(CompatInput, DocumentInput):
    """Input schema for trimming or extending structural members.

    Attributes:
        members (list[str]): The members to trim or extend.
        boundary (list[str]): The members they are trimmed to.
        corner_type (str): ``end_trim``, ``miter``, ``butt1`` or ``butt2``.
        cut (str): ``simple`` or ``coped``.
        weld_gap_mm (float): Gap left for the weld, mm.
        allow_extension (bool): Extend members that stop short.
        name (str | None): The feature's name.
    """

    members: list[str] = Field(
        min_length=1,
        description="Members to trim or extend: member feature names (all its "
        "bodies, e.g. 'Joists IPE160') or body names (e.g. 'Joists IPE160[3]')",
    )
    boundary: list[str] = Field(
        min_length=1,
        description="What they are trimmed to, the same kind of names, e.g. "
        "['Main beams IPE240']",
    )
    corner_type: Literal["end_trim", "miter", "butt1", "butt2"] = Field(
        default="end_trim",
        description="'end_trim' cuts every member at the boundary; 'miter', "
        "'butt1' and 'butt2' join one member to one boundary member at a corner",
    )
    cut: Literal["simple", "coped"] = Field(
        default="simple",
        description="'simple' cuts square at the boundary's nearest flat face; "
        "'coped' cuts to the boundary's shape (a joist notched round a beam's "
        "flanges, tops flush)",
    )
    weld_gap_mm: float = Field(
        default=0.0, ge=0, le=100, description="Gap left for the weld at each cut, mm"
    )
    allow_extension: bool = Field(
        default=True, description="Extend members that stop short of the boundary"
    )
    name: str | None = Field(
        default=None, description="Name for the new feature, e.g. 'Joists to beams'"
    )
    folder: str | None = Field(
        default=None,
        description="Feature-tree folder; default the last folder holding the "
        "members or boundary (a new numbered one when moving it there would put "
        "it before a later feature)",
    )

    @model_validator(mode="after")
    def _a_corner_joins_two(self) -> CreateTrimExtendInput:
        """A miter or butt corner is one member and one boundary member."""
        if self.corner_type != "end_trim" and (
            len(self.members),
            len(self.boundary),
        ) != (1, 1):
            raise ValueError(
                f"a {self.corner_type} corner joins one member to one boundary "
                "member; use end_trim for more"
            )
        return self


class CheckJointsInput(CompatInput):
    """Input schema for measuring a weldment's joints.

    Attributes:
        members (list[str] | None): Only these member features or bodies.
        overlap_mm3 (float): Shared volume that still counts as touching.
        contact_mm (float): How near an end must come to count as closed.
        max_listed (int): The most items each list gives.
    """

    members: list[str] | None = Field(
        default=None,
        description="Only these member features or bodies (e.g. 'Leg braces'): "
        "their overlaps, ends and contacts; every body when omitted",
    )
    overlap_mm3: float = Field(
        default=1.0,
        ge=0,
        description="Bodies sharing at most this volume, mm3, touch rather than overlap",
    )
    contact_mm: float = Field(
        default=0.5,
        gt=0,
        le=20,
        description="How near an end must come to another body to be closed, mm; "
        "raise it above a weld gap a trim left",
    )
    max_listed: int = Field(
        default=25,
        ge=1,
        le=500,
        description="The most overlaps, open ends and loose bodies listed (counts are complete)",
    )


class CreateEndCapsInput(CompatInput, DocumentInput):
    """Input schema for end caps on structural members.

    Attributes:
        ends (list[list[float]] | None): Points at the ends to cap, mm.
        open_ends (bool): Cap every open member end instead.
        thickness_mm (float): The cap's thickness.
        placement (str): ``inward``, ``outward`` or ``internal``.
        inset_mm (float): Inset of the cap's edges from the profile's outside.
        depth_mm (float): An internal cap's depth inside the end.
        contact_mm (float): How near an end must come to something to be closed.
        name (str | None): The feature's name.
    """

    ends: list[list[float]] | None = Field(
        default=None,
        min_length=1,
        max_length=500,
        description="Points [x, y, z] mm at the member ends to cap; each takes the "
        "member end face nearest it, within 20 mm",
    )
    open_ends: bool = Field(
        default=False,
        description="Cap every member end that touches nothing (check_joints' open ends)",
    )
    thickness_mm: float = Field(
        default=5.0, gt=0, le=100, description="Cap thickness, mm"
    )
    placement: Literal["inward", "outward", "internal"] = Field(
        default="inward",
        description="'inward' flush with the end (the member is shortened by the "
        "thickness, so the overall size stays); 'outward' on the end (adds the "
        "thickness); 'internal' inside the tube, depth_mm in",
    )
    inset_mm: float = Field(
        default=0.0,
        ge=0,
        le=50,
        description="Inset of the cap's edges from the profile's outside, mm (room "
        "for a fillet weld)",
    )
    depth_mm: float = Field(
        default=0.0,
        ge=0,
        le=500,
        description="'internal' caps: depth inside the end, mm",
    )
    contact_mm: float = Field(
        default=0.5,
        gt=0,
        le=20,
        description="With open_ends: how near an end must come to another body to be closed, mm",
    )
    name: str | None = Field(default=None, description="Name for the new feature")

    @model_validator(mode="after")
    def _ends_or_open_ends(self) -> CreateEndCapsInput:
        """Ends named by points, or every open end: one of them."""
        if bool(self.ends) == bool(self.open_ends):
            raise ValueError("give ends (points) or open_ends: true, one of them")
        for index, point in enumerate(self.ends or []):
            if len(point) != 3:
                raise ValueError(f"end {index} isn't [x, y, z]")
        return self


#: The most plates one call takes.
MAX_PLATES = 500


class PlateHoles(BaseModel):
    """Holes of one size in a plate.

    Attributes:
        diameter (float): The hole diameter, mm.
        positions (list[list[float]]): Hole centres in the plate's x/y, mm.
    """

    model_config = ConfigDict(extra="forbid")

    diameter: float = Field(
        gt=0,
        le=500,
        description="Hole diameter, mm: a bolt's normal clearance hole is the bolt "
        "plus 2 mm (M12-M24) or 3 mm (M27 and up), EN 1090-2",
    )
    positions: list[list[float]] = Field(
        min_length=1, description="Hole centres [x, y] in the plate's own x/y, mm"
    )

    @model_validator(mode="after")
    def _pairs(self) -> PlateHoles:
        """Each position is two numbers."""
        for position in self.positions:
            if len(position) != 2:
                raise ValueError("each hole position is [x, y]")
        return self


class PlateSpec(BaseModel):
    """One plate: what it is, its outline and holes, and where it sits.

    Attributes:
        name (str): What the plate is.
        mark (str | None): The shop mark.
        thickness (float): mm.
        origin (list[float]): The plate's reference point, mm.
        normal (list[float]): The thickness direction.
        x_axis (list[float] | None): The plate's own x direction.
        outline (list[list[float]] | None): Corners in the plate's x/y, mm.
        width (float | None): A centred rectangle's width, mm.
        height (float | None): A centred rectangle's height, mm.
        holes (list[PlateHoles]): Holes, by size.
        thickness_side (str): Which way the thickness grows.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1, description="What the plate is, e.g. 'Base plate', 'Splice plate'"
    )
    mark: str | None = Field(
        default=None,
        description="Shop mark, e.g. 'BP-1': names the plate, its cut-list item "
        "and its DXF",
    )
    thickness: float = Field(gt=0, le=200, description="Plate thickness, mm")
    origin: list[float] = Field(
        min_length=3,
        max_length=3,
        description="The plate's reference point [x, y, z] mm (its own x, y = 0), "
        "on the face the thickness grows from",
    )
    normal: list[float] = Field(
        min_length=3,
        max_length=3,
        description="Thickness direction [x, y, z], any length: [0, -1, 0] for a "
        "base plate under a column foot, the member's axis for a splice or cap plate",
    )
    x_axis: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="The plate's own x direction; default: model x for a level "
        "plate, otherwise the plate's y runs up",
    )
    outline: list[list[float]] | None = Field(
        default=None,
        min_length=3,
        description="Corners [x, y] in the plate's x/y, mm, in order, the first "
        "not repeated at the end",
    )
    width: float | None = Field(
        default=None,
        gt=0,
        description="A width x height rectangle centred on origin instead of "
        "outline, mm",
    )
    height: float | None = Field(
        default=None, gt=0, description="The rectangle's height, mm"
    )
    holes: list[PlateHoles] = Field(default_factory=list, description="Holes, by size")
    thickness_side: Literal["normal", "reverse", "mid"] = Field(
        default="normal",
        description="'normal' the thickness grows along normal from origin, "
        "'reverse' against it, 'mid' half each way",
    )

    @model_validator(mode="after")
    def _shape(self) -> PlateSpec:
        """An outline or a rectangle, with every hole inside the plate."""
        if (self.outline is None) == (self.width is None or self.height is None):
            raise ValueError("give outline, or width and height")
        if self.outline is not None and any(len(p) != 2 for p in self.outline):
            raise ValueError("each outline corner is [x, y]")
        check_plate(self.model_dump())
        plate_frame(self.origin, self.normal, self.x_axis)
        return self


class CreatePlatesInput(CompatInput, DocumentInput):
    """Input schema for plates in a weldment part.

    Attributes:
        plates (list[PlateSpec] | None): The plates.
        plates_file (str | None): A JSON file of them instead.
        folder (str | None): The feature-tree folder.
        define (str): How the plate sketches are tied down.
    """

    plates: list[PlateSpec] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_PLATES,
        description="The plates, each with name, thickness, origin, normal and "
        "outline (or width and height), holes and mark",
    )
    plates_file: str | None = Field(
        default=None,
        description="A .json file of plates instead (a list, or "
        '{"plates": [...]}), such as a script writes for many splice plates',
    )
    folder: str | None = Field(
        default="Plates",
        description="Feature-tree folder for the plates (made if missing); null for none",
    )
    define: Literal["dimensions", "none"] = Field(
        default="dimensions",
        description="'dimensions' dimensions every corner and hole of each plate "
        "from the origin and each hole's diameter (fully defined sketches); "
        "'none' leaves them under defined",
    )

    @model_validator(mode="after")
    def _one_source(self) -> CreatePlatesInput:
        """Plates or a file of them, not both."""
        if (self.plates is None) == (self.plates_file is None):
            raise ValueError("give plates or plates_file, one of them")
        return self


def _read_items(path: str, key: str, source: str, most: int | None = None) -> list[Any]:
    """The items a JSON file holds: a list, or ``{key: [...]}``, unchecked.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, holds no list of
            items, or more than ``most``.
    """
    if not os.path.isfile(path):
        raise InvalidInputError(f"{source} {path!r} doesn't exist")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise InvalidInputError(
            f"{source} {path!r} isn't readable JSON: {error}"
        ) from error
    if isinstance(data, dict):
        data = data.get(key)
    if not isinstance(data, list) or not data:
        raise InvalidInputError(
            f'{source} {path!r} must hold a list of {key}, or {{"{key}": [...]}}'
        )
    if most is not None and len(data) > most:
        raise InvalidInputError(
            f"{source} {path!r} has {len(data)} {key}; one call takes {most}: split it"
        )
    return data


def _load(
    path: str, key: str, spec: type[BaseModel], most: int
) -> list[dict[str, Any]]:
    """The items a JSON file holds (a list, or ``{key: [...]}``), each checked by ``spec``.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, holds too many
            items, or an item is wrong.
    """
    source = f"{key}_file"
    items = []
    for index, item in enumerate(_read_items(path, key, source, most)):
        try:
            items.append(spec.model_validate(item).model_dump())
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(p) for p in first.get("loc", ()))
            raise InvalidInputError(
                f"{source} entry {index}{' ' + where if where else ''}: "
                f"{first.get('msg')} ({path})"
            ) from error
    return items


def load_plates(path: str) -> list[dict[str, Any]]:
    """The plates a JSON file holds, each checked like ``plates``.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, or a plate is wrong.
    """
    return _load(path, "plates", PlateSpec, MAX_PLATES)


#: The most cuts one call takes.
MAX_CUTS = 500


class CutSpec(BaseModel):
    """One cut in the members: holes, a cope or a notch, where it sits and how deep.

    Attributes:
        name (str): What the cut is.
        origin (list[float]): The cut's reference point, mm.
        normal (list[float]): The direction it goes through.
        x_axis (list[float] | None): The cut's own x direction.
        outline (list[list[float]] | None): The steel to remove, in its x/y.
        width (float | None): A centred rectangle's width, mm.
        height (float | None): A centred rectangle's height, mm.
        holes (list[PlateHoles]): Holes, by size.
        depth (float): How far it reaches, half each side, mm.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        description="What the cut is, e.g. 'FJ-1 end cope', 'MB-1 web holes A'",
    )
    origin: list[float] = Field(
        min_length=3,
        max_length=3,
        description="The cut's reference point [x, y, z] mm (its own x, y = 0), in "
        "the middle of the steel it cuts: on the web's centre plane for web "
        "holes or a cope",
    )
    normal: list[float] = Field(
        min_length=3,
        max_length=3,
        description="The direction the cut goes through [x, y, z], any length: "
        "square to the web for web holes and copes, along the bolts",
    )
    x_axis: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="The cut's own x direction; default: model x for a level cut, "
        "otherwise its y runs up",
    )
    outline: list[list[float]] | None = Field(
        default=None,
        min_length=3,
        description="Corners [x, y] of the steel to remove, in the cut's x/y, mm, "
        "in order: a cope or notch, drawn past the member's end and flange",
    )
    width: float | None = Field(
        default=None,
        gt=0,
        description="A width x height opening centred on origin instead of outline, mm",
    )
    height: float | None = Field(
        default=None, gt=0, description="The opening's height, mm"
    )
    holes: list[PlateHoles] = Field(
        default_factory=list,
        description="Holes, by size, in the cut's x/y; none inside the outline",
    )
    depth: float = Field(
        gt=0,
        le=5000,
        description="How far the cut reaches, mm, half each side of origin's "
        "plane: through the web and a plate on it, short of the next member",
    )

    @model_validator(mode="after")
    def _shape(self) -> CutSpec:
        """An outline or an opening (or neither, for holes), and holes clear of it."""
        if self.outline is not None and (self.width or self.height):
            raise ValueError("give outline, or width and height, not both")
        if (self.width is None) != (self.height is None):
            raise ValueError("give width and height together")
        if self.outline is not None and any(len(p) != 2 for p in self.outline):
            raise ValueError("each outline corner is [x, y]")
        check_cut(self.model_dump())
        plate_frame(self.origin, self.normal, self.x_axis)
        return self


class CreateCutsInput(CompatInput, DocumentInput):
    """Input schema for holes, copes and notches in weldment members.

    Attributes:
        cuts (list[CutSpec] | None): The cuts.
        cuts_file (str | None): A JSON file of them instead.
        folder (str | None): The feature-tree folder.
        define (str): How the cut sketches are tied down.
    """

    cuts: list[CutSpec] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_CUTS,
        description="The cuts, each with name, origin, normal, depth and an "
        "outline (or width and height), holes, or both",
    )
    cuts_file: str | None = Field(
        default=None,
        description='A .json file of cuts instead (a list, or {"cuts": [...]}), '
        "such as a script writes for every joist end",
    )
    folder: str | None = Field(
        default="Cuts",
        description="Feature-tree folder for the cuts (made if missing); null for none",
    )
    define: Literal["dimensions", "none"] = Field(
        default="dimensions",
        description="'dimensions' dimensions every corner and hole of each cut "
        "from the origin and each hole's diameter (fully defined sketches); "
        "'none' leaves them under defined",
    )

    @model_validator(mode="after")
    def _one_source(self) -> CreateCutsInput:
        """Cuts or a file of them, not both."""
        if (self.cuts is None) == (self.cuts_file is None):
            raise ValueError("give cuts or cuts_file, one of them")
        return self


def load_cuts(path: str) -> list[dict[str, Any]]:
    """The cuts a JSON file holds, each checked like ``cuts``.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, or a cut is wrong.
    """
    return _load(path, "cuts", CutSpec, MAX_CUTS)


class PatternStep(BaseModel):
    """Copies in a row: which way, how far apart, how many.

    Attributes:
        direction (list[float]): The way the copies go.
        spacing (float): Distance between instances, mm.
        count (int): Instances, the original included.
    """

    model_config = ConfigDict(extra="forbid")

    direction: list[float] = Field(
        min_length=3,
        max_length=3,
        description="[x, y, z], any length: the way the copies go from the original",
    )
    spacing: float = Field(gt=0, le=1e6, description="Distance between instances, mm")
    count: int = Field(ge=2, le=1000, description="Instances, the original included")

    @model_validator(mode="after")
    def _has_length(self) -> PatternStep:
        """A direction of some length."""
        if math.hypot(*self.direction) < 1e-9:
            raise ValueError("direction has no length")
        return self


class PatternAround(BaseModel):
    """Copies around an axis.

    Attributes:
        axis (list[float]): The axis direction.
        point (list[float]): A point on the axis, mm.
        count (int): Instances, the original included.
        angle (float): The total angle, degrees.
    """

    model_config = ConfigDict(extra="forbid")

    axis: list[float] = Field(
        min_length=3,
        max_length=3,
        description="The axis [x, y, z]; copies turn about it by the right hand",
    )
    point: list[float] = Field(
        default_factory=lambda: [0.0, 0.0, 0.0],
        min_length=3,
        max_length=3,
        description="A point on the axis, mm",
    )
    count: int = Field(ge=2, le=360, description="Instances, the original included")
    angle: float = Field(
        default=360.0,
        gt=0,
        le=360,
        description="Total angle, degrees: 360 spaces them evenly all round; less "
        "spreads them from the original to the last",
    )

    @model_validator(mode="after")
    def _has_length(self) -> PatternAround:
        """An axis of some length."""
        if math.hypot(*self.axis) < 1e-9:
            raise ValueError("axis has no length")
        return self


class CreateWeldBeadsInput(CompatInput, DocumentInput):
    """Input schema for ``create_weld_beads``.

    Attributes:
        throat_mm (float): The fillet weld's throat ``a`` (EN ISO 2553).
        members (list[str] | None): Only these members' or plates' joints.
    """

    throat_mm: float = Field(
        gt=0,
        le=30,
        description="Fillet weld throat a in mm (a4 = 4; the leg is a x 1.414)",
    )
    members: list[str] | None = Field(
        default=None,
        description="Only the joints of these members, bodies or plates; all when omitted",
    )


class PatternMirror(BaseModel):
    """A mirror plane: a main plane, or one through a point.

    Attributes:
        plane (str | None): ``Front``, ``Top`` or ``Right``.
        point (list[float] | None): A point on the plane, mm.
        normal (list[float] | None): The plane's normal, any direction.
    """

    model_config = ConfigDict(extra="forbid")

    plane: str | None = Field(
        default=None, description="'Front', 'Top' or 'Right' (or 'xy', 'xz', 'yz')"
    )
    point: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="Instead of plane: a point on the mirror plane, mm",
    )
    normal: list[float] | None = Field(
        default=None,
        min_length=3,
        max_length=3,
        description="With point: the plane's normal, any direction (a tilted plane too)",
    )

    @model_validator(mode="after")
    def _one_plane(self) -> PatternMirror:
        """A named plane, or a point and a normal."""
        if (self.plane is None) == (self.point is None or self.normal is None):
            raise ValueError("give plane, or point and normal")
        return self


class PatternMembersInput(CompatInput, DocumentInput):
    """Input schema for copying weldment bodies instead of drawing them again.

    Attributes:
        members (list[str]): What to copy.
        along (PatternStep | None): Copies in a row.
        along2 (PatternStep | None): A second row direction: a grid.
        around (PatternAround | None): Copies around an axis.
        mirror (PatternMirror | None): A mirrored copy.
        skip (list | None): Linear instances to leave out.
        name (str | None): The pattern feature's name.
        folder (str | None): The feature-tree folder.
    """

    members: list[str] = Field(
        min_length=1,
        description="What to copy: member features (every body), body names, plates "
        "('BP-1 Base plate'), end-cap features; finish the original first (trims, "
        "plates, cuts, caps): they are copied as they are",
    )
    along: PatternStep | None = Field(
        default=None, description="Copies in a row: direction, spacing, count"
    )
    along2: PatternStep | None = Field(
        default=None, description="With along: a second direction, for a grid"
    )
    around: PatternAround | None = Field(
        default=None, description="Copies around an axis: axis, point, count, angle"
    )
    mirror: PatternMirror | None = Field(
        default=None, description="A mirrored copy: plane, or point and normal"
    )
    skip: list[int | list[int]] | None = Field(
        default=None,
        description="Instances of a row to leave out, 1-based (the original is 1): "
        "[4, 5]; on a grid [[2, 3]] (along, along2)",
    )
    name: str | None = Field(
        default=None, description="The pattern's name, e.g. 'Frames pattern'"
    )
    folder: str | None = Field(
        default=None,
        description="Feature-tree folder; default the folder holding the first member",
    )

    @model_validator(mode="after")
    def _one_pattern(self) -> PatternMembersInput:
        """One of along, around or mirror; along2 and skip with along only."""
        if sum(x is not None for x in (self.along, self.around, self.mirror)) != 1:
            raise ValueError("give along, around or mirror, one of them")
        if self.along2 is not None and self.along is None:
            raise ValueError("along2 needs along")
        if self.skip:
            if self.along is None:
                raise ValueError("skip works with along only")
            counts = [self.along.count] + ([self.along2.count] if self.along2 else [])
            for item in self.skip:
                position = item if isinstance(item, list) else [item]
                if len(position) != len(counts):
                    raise ValueError(
                        f"skip entry {item} needs {len(counts)} number(s), one per "
                        "direction"
                    )
                if all(p == 1 for p in position):
                    raise ValueError("the original (instance 1) can't be skipped")
                if any(p < 1 or p > c for p, c in zip(position, counts, strict=True)):
                    raise ValueError(f"skip entry {item} is outside the pattern")
        return self


class CreateVentHolesInput(CompatInput, DocumentInput):
    """Input schema for galvanizing vent and drain holes.

    Attributes:
        members (list[str]): Member feature or body names.
        diameter (float): Hole diameter, mm.
        from_end_mm (float): Hole centre from the member's end, mm.
        hang (list[float]): Up while the piece hangs in the bath.
        folder (str | None): The feature-tree folder.
        define (str): How the hole sketches are tied down.
    """

    members: list[str] = Field(
        min_length=1,
        description="Hollow members: structural member feature names (every body "
        "of them) or body names, as create_trim_extend takes them",
    )
    diameter: float = Field(
        gt=0,
        le=100,
        description="Hole diameter, mm: the galvanizer's table; never under 10 mm",
    )
    from_end_mm: float = Field(
        default=30.0,
        ge=5.0,
        description="Hole centre from the member's end, mm: as near the joint as "
        "the weld allows",
    )
    hang: list[float] = Field(
        default_factory=lambda: [0.0, 1.0, 0.0],
        min_length=3,
        max_length=3,
        description="Which way is up while the piece hangs in the zinc bath; "
        "the vent goes near the higher end, the drain near the lower",
    )
    folder: str | None = Field(
        default="Vent holes",
        description="Feature-tree folder for the holes (made if missing); null for none",
    )
    define: Literal["dimensions", "none"] = Field(
        default="dimensions",
        description="'dimensions' dimensions each hole's sketch from the origin "
        "(fully defined); 'none' leaves it under defined",
    )


async def plate_listing(input_data: Any) -> str | None:
    """The plates.csv ``export_plate_dxfs`` writes beside its DXFs: what its reply's
    ``written_this_run`` is about (it is written on every export).

    Args:
        input_data: The tool's input, a model or a dictionary.

    Returns:
        str | None: ``<output_dir>/<prefix>plates.csv``, or None without a folder.
    """

    def given(name: str) -> Any:
        if isinstance(input_data, dict):
            return input_data.get(name)
        return getattr(input_data, name, None)

    folder = given("output_dir")
    if not folder:
        return None
    return os.path.join(str(folder), f"{given('prefix') or ''}plates.csv")


class ExportPlateDxfsInput(CompatInput, DocumentInput):
    """Input schema for the plates' DXFs.

    Attributes:
        output_dir (str): Where the DXFs and the list go.
        prefix (str | None): Put before every file name.
        bend_lines (bool): Whether a bent plate's bend lines are written.
    """

    output_dir: str = Field(
        min_length=1, description="Folder for the DXFs and plates.csv (made if missing)"
    )
    prefix: str | None = Field(
        default=None,
        description="Put before every file name, e.g. the job number 'OP-2026-014_'",
    )
    bend_lines: bool = Field(
        default=True,
        description=(
            "true: a bent sheet-metal plate's bend lines on layers BEND_UP and "
            "BEND_DOWN, with notes on BEND_NOTES; false: only the cuts, on "
            "layer 0 (a laser's file)"
        ),
    )


class GetCutListInput(CompatInput, DocumentInput):
    """Input schema for reading the cut list.

    Attributes:
        update (bool): Update the cut list first.
        export_path (str | None): Also write it to this CSV file.
    """

    update: bool = Field(
        default=True, description="Update the cut list before reading it"
    )
    export_path: str | None = Field(
        default=None, description="Also write the cut list to this .csv file"
    )


#: The most profiles one call builds; ``only`` picks some of a bigger spec.
MAX_PROFILES = 2000
#: The outline's area (or mass) and the spec's may differ by this share, 0.2 %.
AREA_TOLERANCE = 0.002
#: Steel's mass per metre of section, kg per mm² (7850 kg/m³).
_STEEL_KG_PER_M_PER_MM2 = 7850e-6


class CheckSeamsInput(CompatInput):
    """Input schema for checking where welded tubes' seams face.

    Attributes:
        seams (str | SeamTarget | None): The way they should face.
        members (list[str] | None): Only these member features or bodies.
        max_listed (int): The most members listed.
    """

    seams: Seams | None = Field(
        default=None,
        description="The way the seams should face, as create_structural_members "
        "takes it ('inside' is toward the middle of the tubes checked); default "
        "the way each member feature was made with",
    )
    members: list[str] | None = Field(
        default=None,
        description="Only these member features or bodies (e.g. 'Gate frame'); "
        "every body when omitted",
    )
    max_listed: int = Field(
        default=25,
        ge=1,
        le=500,
        description="The most members listed, worst first (counts are complete)",
    )


class BuildWeldmentProfilesInput(CompatInput):
    """Input schema for building weldment profiles from a catalog.

    Attributes:
        spec_file (str): The JSON file of profiles.
        root (str | None): The library folder the paths are under.
        overwrite (bool): Rebuild profiles whose file exists.
        only (list[str] | None): Only these paths of the spec.
        define (str): How each profile's sketch is tied down.
    """

    spec_file: str = Field(
        min_length=1,
        description='A .json file of profiles, {"profiles": [...]}: each a path '
        "(<standard>/<type>/<size>.sldlfp under root), an outline (outer and holes, "
        "lines and arcs in mm) and properties; designation, shape, dims, area_mm2, "
        "mass_per_m and a tube's seam ('welded' with seam_angle, or 'seamless') "
        "optional; meta (the caller's own data) comes back in the results file",
    )
    root: str | None = Field(
        default=None,
        description="The library folder the paths go under; default the first "
        "folder of SolidWorks' Tools > Options > File Locations > Weldment Profiles",
    )
    overwrite: bool = Field(
        default=False,
        description="Build profiles whose file exists again; false skips them",
    )
    only: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Only these paths of the spec, e.g. "
        "['Opus/angles/L63x40x5.sldlfp']; all of them when omitted",
    )
    define: Literal["dimensions", "none"] = Field(
        default="dimensions",
        description="'dimensions' runs SolidWorks' Fully Define Sketch on each "
        "profile's sketch (some outlines stay under defined: each profile's "
        "definition is reported); 'none' leaves it as drawn, under defined",
    )


class WeldmentProfileSpec(BaseModel):
    """One profile of a spec file: where its file goes, its outline and properties.

    Attributes:
        path (str): ``<standard>/<type>/<size>.sldlfp`` under the root.
        designation (str | None): The catalog's name for the size.
        shape (str | None): The kind of section.
        dims (dict[str, Any] | None): The catalog's dimensions.
        area_mm2 (float | None): The expected area, checked.
        mass_per_m (float | None): The expected steel mass, checked.
        outline (dict[str, Any]): The outer loop and the holes.
        properties (dict[str, str | int | float]): The file's custom properties.
        seam (str | None): A tube's seam: welded or seamless.
        seam_angle (float | None): Where a welded tube's seam is, degrees.
        meta (dict[str, Any] | None): The caller's own data, returned as is.
    """

    model_config = ConfigDict(extra="forbid")

    path: str = Field(
        description="Where the file goes under root: <standard>/<type>/<size>.sldlfp"
    )
    designation: str | None = Field(
        default=None, description="The catalog's name for the size, e.g. '80×60×2.7'"
    )
    shape: str | None = Field(
        default=None, description="The kind of section, e.g. 'rect_tube'"
    )
    dims: dict[str, Any] | None = Field(
        default=None, description="The catalog's dimensions, mm"
    )
    area_mm2: float | None = Field(
        default=None, gt=0, description="The expected area, mm², checked"
    )
    mass_per_m: float | None = Field(
        default=None,
        gt=0,
        description="The expected mass of steel (7850 kg/m³), kg/m, checked",
    )
    outline: dict[str, Any] = Field(
        description="outer (counter-clockwise) and holes (clockwise): lists of "
        'segments, {"k": "line", "a", "b"} or {"k": "arc", "a", "b", "c", "r", '
        '"ccw"}, mm'
    )
    properties: dict[str, str | int | float] = Field(
        default_factory=dict,
        description="The file's custom properties; a cut list takes them over",
    )
    seam: Literal["welded", "seamless"] | None = Field(
        default=None,
        description="A tube's seam: 'welded' (rolled and welded along its "
        "length: the bore is drawn 0.01 mm toward the seam, the file gets the "
        "properties Seam, Seam angle and Seam turns, and create_structural_members "
        "can turn the seam to the hidden side, check_seams find it), or "
        "'seamless' (property Seam only); leave it out when unknown",
    )
    seam_angle: float | None = Field(
        default=None,
        ge=-360,
        le=360,
        description="Where a welded tube's seam is: degrees counter-clockwise "
        "from the profile's x (default 0, the middle of its +x side)",
    )
    meta: dict[str, Any] | None = Field(
        default=None,
        description="Anything the caller keeps with the profile (a catalog "
        "item's id, say); written to its row of the results file as is",
    )

    @field_validator("path")
    @classmethod
    def _readable_path(cls, path: str) -> str:
        """A path SolidWorks reads as standard, type and size, with ``/``."""
        return check_path(path)

    @field_validator("outline")
    @classmethod
    def _closed_outline(cls, outline: dict[str, Any]) -> dict[str, Any]:
        """Closed loops, the outer one counter-clockwise, the holes inside it."""
        check_outline(outline)
        return outline

    @field_validator("properties")
    @classmethod
    def _named(
        cls, properties: dict[str, str | int | float]
    ) -> dict[str, str | int | float]:
        """Every property has a name."""
        if any(not name.strip() for name in properties):
            raise ValueError("every property needs a name")
        return properties

    @model_validator(mode="after")
    def _seam_on_a_tube(self) -> WeldmentProfileSpec:
        """A welded seam on a hollow section, its properties written from ``seam``."""
        if self.seam_angle is not None and self.seam != "welded":
            raise ValueError("seam_angle is for a welded seam: give seam 'welded'")
        if self.seam is None:
            return self
        given = sorted(set(self.properties) & {SEAM, SEAM_ANGLE, SEAM_TURNS})
        if given:
            raise ValueError(
                f"properties {', '.join(given)} are written from seam: leave them out"
            )
        if self.seam == "welded" and not check_outline(self.outline).holes:
            raise ValueError(
                "seam 'welded' is for a hollow section (its bore marks the seam): "
                "the outline has no hole"
            )
        return self


def load_profile_spec(path: str) -> list[Any]:
    """The profile entries a spec file holds: ``{"profiles": [...]}``, or a list.

    Raises:
        InvalidInputError: The file is missing, isn't JSON, or holds no profiles.
    """
    return _read_items(path, "profiles", "spec_file")


def _entry_error(error: ValidationError) -> str:
    """A spec entry's problems in words: ``outline: outer[3] ends at ...``."""
    return describe_validation_error(error).replace("Value error, ", "")


@dataclass
class ProfileSelection:
    """The entries of a spec a call builds.

    Attributes:
        plans: ``(index, profile)`` for each entry to build, in spec order.
        refused: Each refused entry's result, by its index in the spec.
        expected: Each entry's outline area and what the spec says of it, by index.
        keys: Every entry's path key, in spec order (``profiles[i]`` for one
            with no path).
    """

    plans: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    refused: dict[int, dict[str, Any]] = field(default_factory=dict)
    expected: dict[int, dict[str, Any]] = field(default_factory=dict)
    keys: list[str] = field(default_factory=list)


def _refused(path: str, error: str) -> dict[str, Any]:
    """The result of an entry that was never built."""
    return {
        "path": path,
        "file": None,
        "status": "error",
        "error": error,
        "seconds": 0.0,
        "sha256": None,
        "bytes": None,
        "definition": None,
    }


def select_profiles(entries: list[Any], only: list[str] | None) -> ProfileSelection:
    """Check each entry ``only`` picks; a bad one is refused alone, with why.

    Two entries for one path are both refused: which one is meant can't be
    told.

    Raises:
        InvalidInputError: ``only`` names a path the spec doesn't have.
    """
    labels = [
        e["path"] if isinstance(e, dict) and isinstance(e.get("path"), str) else ""
        for e in entries
    ]
    wanted = {path_key(p) for p in only or []}
    known = {path_key(label) for label in labels if label}
    missing = [p for p in only or [] if path_key(p) not in known]
    if missing:
        raise InvalidInputError(
            f"only names {len(missing)} path(s) the spec doesn't have: "
            f"{', '.join(missing[:5])}; it has {len(entries)} profile(s)"
        )
    selection = ProfileSelection(
        keys=[path_key(label or f"profiles[{i}]") for i, label in enumerate(labels)]
    )
    owners: dict[str, list[int]] = {}
    for index, (entry, label) in enumerate(zip(entries, labels, strict=True)):
        if wanted and path_key(label) not in wanted:
            continue
        name = label or f"profiles[{index}]"
        try:
            profile = WeldmentProfileSpec.model_validate(entry)
        except ValidationError as error:
            selection.refused[index] = _refused(name, _entry_error(error))
            continue
        owners.setdefault(path_key(profile.path), []).append(index)
        outline = check_outline(profile.outline)
        properties = {k: str(v) for k, v in profile.properties.items()}
        if profile.seam is not None:
            properties.update(
                seam_properties(
                    profile.seam, profile.seam_angle or 0.0, section_turns(outline)
                )
            )
        selection.expected[index] = {
            "area_mm2": round(net_area(outline), 4),
            "expected_area_mm2": profile.area_mm2,
            "expected_mass_per_m": profile.mass_per_m,
            "designation": profile.designation,
            "shape": profile.shape,
            "dims": profile.dims,
            "properties": properties,
        }
        if profile.meta is not None:
            selection.expected[index]["meta"] = profile.meta
        plan: dict[str, Any] = {
            "path": profile.path,
            "outline": profile.outline,
            "properties": properties,
        }
        if profile.seam == "welded":
            plan["seam"] = {"kind": "welded", "angle_deg": profile.seam_angle or 0.0}
        selection.plans.append((index, plan))
    for indexes in owners.values():
        if len(indexes) < 2:
            continue
        where = ", ".join(f"profiles[{i}]" for i in indexes)
        for index in indexes:
            path = next(p["path"] for i, p in selection.plans if i == index)
            selection.refused[index] = _refused(
                path, f"{where} all go to {path}: give each profile its own path"
            )
    selection.plans = [(i, p) for i, p in selection.plans if i not in selection.refused]
    return selection


def _mismatch(expected: dict[str, Any]) -> str | None:
    """Where an outline's area disagrees with the spec's area or steel mass."""
    area = float(expected["area_mm2"])
    notes = []
    given = expected.get("expected_area_mm2")
    if given and abs(area - given) > AREA_TOLERANCE * given:
        notes.append(
            f"the outline's area is {area:g} mm², area_mm2 says {given:g} "
            f"({(area - given) / given * 100:+.2f} %)"
        )
    mass = expected.get("expected_mass_per_m")
    if mass and abs(area * _STEEL_KG_PER_M_PER_MM2 - mass) > AREA_TOLERANCE * mass:
        steel = area * _STEEL_KG_PER_M_PER_MM2
        notes.append(
            f"its steel weighs {steel:.4f} kg/m, mass_per_m says {mass:g} "
            f"({(steel - mass) / mass * 100:+.2f} %)"
        )
    return "; ".join(notes) or None


def results_path(spec_file: str) -> str:
    """The results file beside a spec: ``profiles.json`` -> ``profiles.results.json``."""
    base, extension = os.path.splitext(spec_file)
    return (base if extension.lower() == ".json" else spec_file) + ".results.json"


def merged_results(
    path: str, keys: list[str], items: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], str | None]:
    """This call's results, with what an earlier call wrote for the spec's other profiles.

    A spec built in parts (``only``) keeps one results file listing every
    profile built so far, in spec order; a profile no longer in the spec
    drops out.

    Args:
        path: The results file.
        keys: The spec's path keys, in order.
        items: This call's results.

    Returns:
        tuple[list[dict[str, Any]], str | None]: The results to write, and a
        note when the old file couldn't be read (it is then replaced).
    """
    now = {path_key(i["path"]): i for i in items}
    old: dict[str, dict[str, Any]] = {}
    note = None
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8-sig") as handle:
                earlier = json.load(handle).get("profiles") or []
            old = {
                path_key(i["path"]): i
                for i in earlier
                if isinstance(i, dict) and isinstance(i.get("path"), str)
            }
        except (OSError, ValueError, AttributeError) as error:
            note = (
                f"the old results file couldn't be read ({error}); it now lists "
                "this call's profiles only"
            )
    listed = []
    for key in dict.fromkeys(keys):
        if key in now or key in old:
            listed.append(now.get(key) or old[key])
    return listed, note


def write_results(path: str, document: dict[str, Any]) -> str | None:
    """Write the results file for an upload step; why it couldn't be, or None."""
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except OSError as error:
        return f"the results file couldn't be written: {error}"
    return None


#: The fields of each profile in the tool's reply; the results file has every field.
_REPLY_FIELDS = ("path", "status", "error", "seconds", "sha256")


def profile_reply(
    spec_file: str,
    root: str | None,
    selection: ProfileSelection,
    found: dict[int, dict[str, Any]],
    define: str,
    execution_time: float,
) -> dict[str, Any]:
    """The tool's reply for one call, with the results file written beside the spec.

    Args:
        spec_file: The spec, absolute.
        root: The library folder the profiles went to (None when none was built).
        selection: What the spec asked for.
        found: Each entry's result by its index in the spec: built, skipped
            or refused.
        define: The call's ``define``.
        execution_time: The adapter's time.

    Returns:
        dict[str, Any]: ``status``, ``message``, ``profiles`` and, when
        something needs a look, ``warning``.

    Raises:
        ToolOperationError: No profile was built or skipped; ``data.profiles``
            still has every result and the results file was written.
    """
    written = datetime.now(UTC).isoformat(timespec="seconds")
    items = []
    mismatched = []
    for index in sorted(found):
        item = {**found[index], **selection.expected.get(index, {}), "at": written}
        if item["status"] == "built":
            item["define"] = define
        note = _mismatch(item) if index in selection.expected else None
        if note:
            item["warning"] = note
            mismatched.append(f"{item['path']}: {note}")
        items.append(item)
    counts = {
        status: sum(1 for i in items if i["status"] == status)
        for status in ("built", "skipped", "error")
    }
    results_file: str | None = results_path(spec_file)
    listed, unread = merged_results(str(results_file), selection.keys, items)
    unwritten = write_results(
        str(results_file),
        {
            "spec_file": spec_file,
            "root": root,
            "written": written,
            "built": sum(1 for i in listed if i["status"] == "built"),
            "skipped": sum(1 for i in listed if i["status"] == "skipped"),
            "failed": sum(1 for i in listed if i["status"] == "error"),
            "profiles": listed,
        },
    )
    notes = [n for n in (unread, unwritten) if n]
    if unwritten:
        results_file = None
    payload = {
        "root": root,
        "spec_file": spec_file,
        "results_file": results_file,
        "built": counts["built"],
        "skipped": counts["skipped"],
        "failed": counts["error"],
        "seconds": round(sum(float(i.get("seconds") or 0.0) for i in items), 2),
        "items": [
            {
                **{k: i.get(k) for k in _REPLY_FIELDS},
                **({"warning": i["warning"]} if i.get("warning") else {}),
            }
            for i in items
        ],
    }
    failed = [i for i in items if i["status"] == "error"]
    gone = next((i for i in failed if lost_solidworks(i["error"])), None)
    if failed and not counts["built"] and not counts["skipped"]:
        raise ToolOperationError(
            f"SolidWorks stopped answering while the profiles were built: "
            f"{gone['error']}; restart it (and the MCP server) and build again"
            if gone
            else f"No weldment profile was built: {len(failed)} failed; each "
            "one's error is in data.profiles.items",
            execution_time=execution_time,
            data={"profiles": payload, "notes": notes},
        )
    if gone:
        notes.insert(
            0,
            f"SolidWorks stopped answering at {gone['path']}: restart it (and the "
            "MCP server), then build the failed paths again with only",
        )
    if failed:
        notes.append(
            f"{len(failed)} profile(s) failed: "
            + "; ".join(f"{i['path']}: {i['error']}" for i in failed[:3])
        )
    if mismatched:
        notes.append(
            f"{len(mismatched)} outline(s) disagree with their area_mm2 or "
            f"mass_per_m by more than {AREA_TOLERANCE * 100:g} %: "
            + "; ".join(mismatched[:3])
        )
    loose = [
        i["path"]
        for i in items
        if i["status"] == "built" and i.get("definition") != "fully defined"
    ]
    if loose and define == "dimensions":
        notes.append(
            f"{len(loose)} sketch(es) Fully Define Sketch left under defined "
            "(the profiles work the same): " + ", ".join(loose[:10])
        )
    reply: dict[str, Any] = {
        "status": "success",
        "message": f"Built {counts['built']}, skipped {counts['skipped']}, failed "
        f"{counts['error']} of {len(items)} weldment profile(s) under {root}",
        "profiles": payload,
        "execution_time": execution_time,
    }
    if notes:
        reply["warning"] = "; ".join(notes).rstrip(".") + "."
    return reply


async def register_weldment_tools(
    mcp: FastMCP, adapter: SolidWorksAdapter, config: Any
) -> int:
    """Register the weldment tools.

    Args:
        mcp (FastMCP): The server.
        adapter (SolidWorksAdapter): The SolidWorks adapter.
        config (Any): Configuration values for the operation.

    Returns:
        int: How many tools were registered.
    """
    mcp = with_tool_boundary(mcp)

    @mcp.tool()
    async def list_weldment_profiles(
        input_data: ListWeldmentProfilesInput | None = None,
    ) -> dict[str, Any]:
        """List SolidWorks' weldment profile library: standards, profile types and sizes, or search it.

        Use it before `create_structural_members` to find the exact size name: the
        library names sizes its own way (DIN 'HE400B' for HEB400, BSI 'RHS250x250x12.5'
        for SHS 250x250x12.5), so search with `query`. No input lists the standards
        and their types; `standard` lists its types with their sizes;
        `standard` and `profile_type` list one type's sizes. Needs: SolidWorks
        running. Read-only. Returns: `profiles` with `roots` (the library folders)
        and `standards`, `types`, `sizes` or `matches` (`standard`, `type`, `size`,
        `path`).

        Args:
            input_data: Optional `standard`, `profile_type`, `query` and `limit`.

        Returns:
            dict[str, Any]: The library listing or the search matches.
        """
        input_data = normalize_input(input_data, ListWeldmentProfilesInput)
        require_capability(
            adapter, "list_weldment_profiles", "Active adapter has no weldment library"
        )
        result = await adapter.list_weldment_profiles(
            input_data.standard,
            input_data.profile_type,
            input_data.query,
            input_data.limit,
        )
        require_success(result, context="Failed to read the weldment profiles")
        data = result.data or {}
        if "matches" in data:
            message = (
                f"{len(data['matches'])} profile size(s) match {input_data.query!r}"
            )
        elif "sizes" in data:
            message = f"{len(data['sizes'])} size(s) of {data.get('type')}"
        elif "types" in data:
            message = f"{len(data['types'])} profile type(s) in {data.get('standard')}"
        else:
            message = f"{len(data.get('standards', []))} weldment profile standard(s)"
        return {
            "status": "success",
            "message": message,
            "profiles": data,
            "execution_time": result.execution_time,
        }

    @mcp.tool()
    async def build_weldment_profiles(
        input_data: BuildWeldmentProfilesInput,
    ) -> dict[str, Any]:
        """Build weldment profiles (.sldlfp) from exact section outlines, many in one call: a materials catalog as a SolidWorks profile library.

        Use it to make a catalog's tubes, angles, channels, beams and bars
        into profiles for `create_structural_members` (`profile_path`, or
        `standard` and `profile_type` once `root` is a SolidWorks profile
        folder). `spec_file` lists them: each a `path`
        (`<standard>/<type>/<size>.sldlfp`), an `outline` (lines and arcs,
        mm, outer loop counter-clockwise, holes clockwise) and `properties`
        for the cut list; `seam` 'welded' marks a tube's seam (for `seams`
        and `check_seams`). Each becomes a part: one Front-plane sketch of
        those lines and true arcs with pierce points, saved and closed. A
        bad profile fails
        alone and leaves no file; existing files are skipped unless
        `overwrite`. Needs: SolidWorks running. Changes: writes the files and
        `<spec>.results.json`. Returns: `profiles` with `root`,
        `results_file`, `built`, `skipped`, `failed` and `items` (each
        `path`, `status`, `error`, `seconds`, `sha256`).

        Args:
            input_data: `spec_file` is required; `root` (SolidWorks' profile
                folder), `overwrite` (false), `only` and `define` have
                defaults.

        Returns:
            dict[str, Any]: What was built, skipped or failed, per profile.
        """
        input_data = normalize_input(input_data, BuildWeldmentProfilesInput)
        require_capability(
            adapter,
            "build_weldment_profiles",
            "Active adapter can't build weldment profiles",
        )
        spec_file = os.path.abspath(input_data.spec_file)
        selection = select_profiles(load_profile_spec(spec_file), input_data.only)
        if len(selection.plans) > MAX_PROFILES:
            raise InvalidInputError(
                f"{len(selection.plans)} profiles in one call; it takes "
                f"{MAX_PROFILES}: give only, or split the spec"
            )
        found: dict[int, dict[str, Any]] = dict(selection.refused)
        root = os.path.abspath(input_data.root) if input_data.root else None
        execution_time = 0.0
        if selection.plans:
            result = await adapter.build_weldment_profiles(
                {
                    "root": root,
                    "overwrite": input_data.overwrite,
                    "define": input_data.define,
                    "profiles": [profile for _, profile in selection.plans],
                }
            )
            require_success(result, context="Failed to build the weldment profiles")
            data = result.data or {}
            root = data.get("root") or root
            execution_time = result.execution_time or 0.0
            found.update(
                zip(
                    (index for index, _ in selection.plans),
                    data.get("items") or [],
                    strict=True,
                )
            )
        return profile_reply(
            spec_file, root, selection, found, input_data.define, execution_time
        )

    @mcp.tool()
    async def create_structural_members(
        input_data: CreateStructuralMembersInput,
    ) -> dict[str, Any]:
        """Put a weldment profile (IPE, HEB, SHS, RHS, UPN, angle...) on many segments in one call: columns, beams, truss chords and web members.

        Each segment ([x1, y1, z1, x2, y2, z2] mm, centre lines, y up) becomes
        a member with its cut-list length and end angles; or give a `sketch`.
        Segments joined end to end are mitred, except where a column already
        stands; one call is one profile. Each profile's height points `up`
        (default model y); columns need an `up` across them. Draw one of a
        repeated member and copy it with `pattern_members`. Then
        `create_trim_extend` where members meet; sizes from
        `list_weldment_profiles`; many segments go in a `segments_file`. The
        new sketch is fully defined (`define`). Give `name` and `folder`;
        draw members before plates. `seams` turns welded tubes' seams to the
        hidden side, kept for `check_seams`. Needs: an open part. Changes: adds a weldment feature
        (first time), a 3D sketch, the members and, with `seams`, a part
        property. Returns: `members` (`feature`, `profile`, `sketch`,
        `segments`, `groups`, `bodies_after`, `orientation`, `seams`,
        `skeleton`, `folder`); a
        `warning` when a member couldn't face `up` or its seam the way
        asked.

        Args:
            input_data: `size` plus `standard` and `profile_type` (or
                `profile_path`), and `segments`, `segments_file` or `sketch`;
                corner, rotation and grouping options have defaults.

        Returns:
            dict[str, Any]: The new structural member feature.
        """
        input_data = normalize_input(input_data, CreateStructuralMembersInput)
        require_capability(
            adapter, "create_structural_members", "Active adapter can't make weldments"
        )
        params = input_data.model_dump(exclude_none=True)
        if input_data.segments_file:
            params["segments"] = load_segments(input_data.segments_file)
            params.pop("segments_file", None)
        result = await adapter.create_structural_members(params)
        require_success(result, context="Failed to create the structural members")
        data = result.data or {}
        profile = data.get("profile") or {}
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Added {data.get('segments')} {profile.get('size')} member(s) "
            f"as {data.get('feature')}",
            "members": data,
            "execution_time": result.execution_time,
        }
        warnings = [
            (data.get(key) or {}).get("warning") for key in ("orientation", "seams")
        ]
        if any(warnings):
            reply["warning"] = "; ".join(w for w in warnings if w)
        return reply

    @mcp.tool()
    async def create_trim_extend(
        input_data: CreateTrimExtendInput,
    ) -> dict[str, Any]:
        """Trim or extend structural members where they meet: beams to columns, joists coped to beams, braces to the frame (Trim/Extend).

        Use it after `create_structural_members` wherever members meet: members
        drawn centre line to centre line run into each other until trimmed, and
        the cut list then gives centre-line lengths, not cut lengths.
        `end_trim` cuts every member at the `boundary` members; `cut` 'coped'
        notches them to the boundary's shape (joists with tops flush with the
        beams they frame into), 'simple' cuts square. 'miter', 'butt1' and
        'butt2' join one member to one other at a corner. `weld_gap_mm` leaves
        room for the weld. Names are member features (all their bodies) or
        bodies (`Joists IPE160[3]`). Needs: an open weldment part. Changes: adds
        a Trim/Extend feature. Returns: `trim` with `feature`, `members` (each
        body's `name`, `now`, its name after the trim, which SolidWorks changes,
        `volume_change_mm3` and `changed`), `boundary`, `unchanged` (members it didn't
        reach, also named in a `warning`) and `bodies_after`; `get_cut_list`
        then gives the new lengths. Member feature names keep working after.

        Args:
            input_data: `members` and `boundary` (names); `corner_type`
                (end_trim), `cut` (simple), `weld_gap_mm` (0),
                `allow_extension` (true) and `name` have defaults.

        Returns:
            dict[str, Any]: The Trim/Extend feature and what it changed.
        """
        input_data = normalize_input(input_data, CreateTrimExtendInput)
        require_capability(
            adapter, "create_trim_extend", "Active adapter can't trim members"
        )
        result = await adapter.create_trim_extend(
            input_data.model_dump(exclude_none=True)
        )
        require_success(result, context="Failed to trim the structural members")
        data = dict(result.data or {})
        warning = data.pop("warning", None)
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Trimmed {len(data.get('members', []))} member body(ies) to "
            f"{len(data.get('boundary', []))} boundary body(ies) as "
            f"{data.get('feature')}",
            "trim": data,
            "execution_time": result.execution_time,
        }
        if warning:
            reply["warning"] = warning
        return reply

    @mcp.tool()
    async def check_joints(
        input_data: CheckJointsInput | None = None,
    ) -> dict[str, Any]:
        """Check a weldment's joints: members that run into each other, member ends left open, bodies touching nothing.

        Use it after trimming, before calling a frame done: centre lines drawn
        node to node overlap until `create_trim_extend` cuts them, and a
        picture doesn't show a brace buried in a chord. `overlaps` lists each
        pair sharing volume (mm3, and where); `open_ends` the member ends that
        touch nothing (cap them with `create_end_caps`, or say why they stay
        open); `partly_open_ends` ends that hang off what they meet; `loose`
        the bodies touching nothing; `groups` how many separate pieces there
        are; `holes.closed` the holes steel shuts (a root radius, a body laid
        on one), each with `toward` and `shift_mm`. `clean` means no overlap,
        no loose body, no end half off, no closed hole. About 0.2 s a body:
        give `members` to check one group. Needs: an open weldment part.
        Read-only. Returns: `joints` with `bodies`, `checked_bodies`,
        `members`, `overlaps` (`count`, `volume_mm3`, `pairs`), `open_ends`,
        `partly_open_ends`, `loose`, `loose_count`, `groups`, `group_sizes`,
        `clean`, `pairs_checked`, `holes` and `seconds`.

        Args:
            input_data: Optional `members`, `overlap_mm3` (1), `contact_mm`
                (0.5) and `max_listed` (25).

        Returns:
            dict[str, Any]: The joint check.
        """
        input_data = normalize_input(input_data, CheckJointsInput)
        require_capability(adapter, "check_joints", "Active adapter can't check joints")
        result = await adapter.check_joints(input_data.model_dump(exclude_none=True))
        require_success(result, context="Failed to check the joints")
        data = result.data or {}
        overlaps = data.get("overlaps", {}).get("count", 0)
        open_ends = data.get("open_ends", {}).get("count", 0)
        holes = data.get("holes") or {}
        closed = int(holes.get("closed_count") or 0)
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"{overlaps} overlapping pair(s), {open_ends} open end(s), "
            f"{data.get('loose_count', 0)} loose body(ies)"
            + (f", {closed} closed hole(s)" if closed else "")
            + f" in {data.get('checked_bodies')} of {data.get('bodies')} bodies"
            + ("; clean" if data.get("clean") else ""),
            "joints": data,
            "execution_time": result.execution_time,
        }
        if holes and not holes.get("checked", True):
            reply["warning"] = f"The holes were not checked: {holes.get('reason')}"
        return reply

    @mcp.tool()
    async def check_seams(
        input_data: CheckSeamsInput | None = None,
    ) -> dict[str, Any]:
        """Check where welded tubes' seams face: each one's direction, and those not on the side asked.

        Use it after building with welded tubes (profiles built with `seam`
        'welded') and after turning, mirroring or patterning members: a seam
        belongs on the hidden side (inside a frame, against a wall, under
        cladding, downward). Each seam is read off its body (its bore sits
        0.01 mm toward it), so it holds after trims and copies. The
        side asked is `seams`, else the one `create_structural_members` kept
        for the member feature. `members` lists each welded member worst
        first: `at_mm`, `seam` (its direction), `toward`, `off_deg` and `verdict`
        (`hidden` within 46 degrees, `side`, `visible` from 134, `no side`
        when none was asked or the way asked runs along it). `unmarked`
        names welded tubes (by their cut list) whose profile carries no
        mark: build it again. `clean` means every welded seam is hidden.
        About 0.06 s a body: give `members` to check one group. Needs: an
        open weldment part. Read-only. Returns: `seams` with `bodies`,
        `checked_bodies`, `tubes`, `welded`, `hidden`, `side`, `visible`,
        `no_side`, `unmarked`, `seamless`, `plain`, `unclear`, `members`,
        `asked`, `clean` and `seconds`.

        Args:
            input_data: Optional `seams`, `members` and `max_listed` (25).

        Returns:
            dict[str, Any]: The seam check.
        """
        input_data = normalize_input(input_data, CheckSeamsInput)
        require_capability(adapter, "check_seams", "Active adapter can't check seams")
        result = await adapter.check_seams(input_data.model_dump(exclude_none=True))
        require_success(result, context="Failed to check the seams")
        data = result.data or {}
        wrong = int(data.get("visible", 0)) + int(data.get("side", 0))
        unmarked = int((data.get("unmarked") or {}).get("count", 0))
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"{data.get('welded', 0)} welded tube(s): "
            f"{data.get('hidden', 0)} seam(s) hidden, {wrong} not on the side "
            f"asked ({data.get('visible', 0)} on the far side), "
            f"{data.get('no_side', 0)} with no side asked"
            + (f", {unmarked} unmarked" if unmarked else "")
            + ("; clean" if data.get("clean") else ""),
            "seams": data,
            "execution_time": result.execution_time,
        }
        if data.get("stale"):
            reply["warning"] = (
                "The part keeps seams for member features it no longer has: "
                + ", ".join(data["stale"])
            )
        return reply

    @mcp.tool()
    async def create_end_caps(input_data: CreateEndCapsInput) -> dict[str, Any]:
        """Close the open ends of hollow structural members with end caps (End Cap).

        Use it on the ends `check_joints` lists as open, before the frame goes
        to the shop: an open tube fills with water, and a sealed one bursts in
        the galvanizing bath (so galvanized work also needs vent holes). Give
        `ends` (a point at each end, mm) or `open_ends: true` for every open
        end. `placement` 'inward' keeps the overall size (the member gets
        shorter by the cap); 'outward' adds the cap's thickness; 'internal'
        sets it `depth_mm` inside. One feature caps them all, and each cap is a
        cut-list plate. Needs: an open weldment part. Changes: adds an End Cap
        feature and one body per cap. Returns: `caps` with `feature`, `caps`
        (the count), `ends` (`body`, `at_mm`), `placement`, `thickness_mm`,
        `inset_mm` and `bodies_after`.

        Args:
            input_data: `ends` or `open_ends`; `thickness_mm` (5),
                `placement` (inward), `inset_mm` (0), `depth_mm`,
                `contact_mm` and `name` have defaults.

        Returns:
            dict[str, Any]: The End Cap feature and the ends it capped.
        """
        input_data = normalize_input(input_data, CreateEndCapsInput)
        require_capability(
            adapter, "create_end_caps", "Active adapter can't add end caps"
        )
        result = await adapter.create_end_caps(input_data.model_dump(exclude_none=True))
        require_success(result, context="Failed to add the end caps")
        data = dict(result.data or {})
        warning = data.pop("warning", None)
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Capped {data.get('caps')} end(s) as {data.get('feature')}",
            "caps": data,
            "execution_time": result.execution_time,
        }
        if warning:
            reply["warning"] = warning
        return reply

    @mcp.tool()
    async def create_plates(input_data: CreatePlatesInput) -> dict[str, Any]:
        """Add plates to a weldment in one call: base, splice, cap, gusset and connection plates, with their bolt holes.

        Use it for every plate of a frame or truss instead of planes, sketches and
        extrusions one by one. Each plate is an `outline` (or `width` x `height`)
        and `holes` in its own x/y, placed by `origin`, `normal` (the thickness
        direction) and optionally `x_axis`. Each becomes its own body (never
        merged into the members), named '<mark> <name>', described in the cut
        list ('PL15 250x250', with MARK and THICKNESS), on a sketch dimensioned
        from the origin (fully defined) and a plane tied to the main planes
        (plates on one level share it), all in `folder`. Many plates: write them
        to a JSON file and give `plates_file`. Draw the members first. A hole
        a member or plate already there would lie on (or fill) refuses the
        whole call before anything is made, naming the hole and how far to
        move it. Needs: an open part, no sketch open. Changes: adds planes,
        sketches and one extrusion per plate. Returns: `plates` (each `name`, `feature`, `sketch`,
        `plane`, `body`, `description`, `thickness_mm`, `holes`,
        `definition`), `planes_made`, `folder` and `bodies_after`.

        Args:
            input_data: `plates` (or `plates_file`); `folder` ('Plates') and
                `define` ('dimensions') have defaults.

        Returns:
            dict[str, Any]: The plates made.
        """
        input_data = normalize_input(input_data, CreatePlatesInput)
        require_capability(adapter, "create_plates", "Active adapter can't add plates")
        params = input_data.model_dump(exclude={"plates_file"})
        if input_data.plates_file:
            params["plates"] = load_plates(input_data.plates_file)
        result = await adapter.create_plates(params)
        require_success(result, context="Failed to add the plates")
        data = result.data or {}
        plates = data.get("plates") or []
        loose = [
            p["name"]
            for p in plates
            if p.get("definition") not in ("fully defined", "not checked")
        ]
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Added {len(plates)} plate(s), "
            f"{sum(p.get('holes', 0) for p in plates)} hole(s)",
            "plates": data,
            "execution_time": result.execution_time,
        }
        if loose:
            reply["warning"] = f"Not fully defined: {', '.join(loose[:10])}"
        return reply

    @mcp.tool()
    async def create_cuts(input_data: CreateCutsInput) -> dict[str, Any]:
        """Cut bolt holes, copes and notches in weldment members in one call.

        Use it for the holes a bolted joint needs in a beam's web or flange
        and for the copes at beam ends, instead of sketches and cuts one by
        one; a plate's own holes go in `create_plates`. Each cut is an
        `outline` (or `width` x `height`), `holes`, or both, in its own x/y,
        placed by `origin` (on the middle of the steel it cuts), `normal` (the
        way it goes through) and optionally `x_axis`, and reaching `depth`
        mm, half each side: through a web and the fin plate on it, short of
        the next member. Each sketch is fully defined on a plane tied to the
        main planes, the cut is named, and `bodies` lists what it went
        through. Many cuts: give `cuts_file`. Holes are measured first: one
        the cut would leave steel in (a root radius past `depth`), a body
        lies on, or off the steel refuses the call, saying where to move it.
        Needs: an open part with the members in, no sketch open. Changes:
        adds planes, sketches and one cut per entry, in `folder`. Returns:
        `cuts` with `cuts` (each `name`, `feature`, `sketch`, `plane`,
        `holes`, `bodies`, `definition`), `planes_made` and `folder`.

        Args:
            input_data: `cuts` (or `cuts_file`); `folder` ('Cuts') and
                `define` ('dimensions') have defaults.

        Returns:
            dict[str, Any]: The cuts made.
        """
        input_data = normalize_input(input_data, CreateCutsInput)
        require_capability(adapter, "create_cuts", "Active adapter can't cut members")
        params = input_data.model_dump(exclude={"cuts_file"})
        if input_data.cuts_file:
            params["cuts"] = load_cuts(input_data.cuts_file)
        result = await adapter.create_cuts(params)
        require_success(result, context="Failed to cut the members")
        data = result.data or {}
        cuts = data.get("cuts") or []
        loose = [
            c["name"]
            for c in cuts
            if c.get("definition") not in ("fully defined", "not checked")
        ]
        bodies = {b for c in cuts for b in c.get("bodies") or []}
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Made {len(cuts)} cut(s), "
            f"{sum(c.get('holes', 0) for c in cuts)} hole(s)"
            + (f", through {len(bodies)} body(ies)" if bodies else ""),
            "cuts": data,
            "execution_time": result.execution_time,
        }
        if loose:
            reply["warning"] = f"Not fully defined: {', '.join(loose[:10])}"
        return reply

    @mcp.tool()
    async def pattern_members(input_data: PatternMembersInput) -> dict[str, Any]:
        """Copy finished members, plates or caps in a row, a grid, around an axis, or mirrored, instead of drawing each.

        Use it whenever an element repeats inside one piece: balusters, frames
        on a pitch, purlins per bay, stiffeners, base plates under a row of
        columns, the other hand of a symmetric frame. Build and finish one
        original (trims, plates, cuts, caps), then copy it with `along`
        (`direction`, `spacing`, `count`; `along2` for a grid; `skip` leaves
        instances out, e.g. at a door), `around` (`axis`, `point`, `count`,
        `angle`) or `mirror` (`plane`, or `point` and `normal`). The copies are
        one SolidWorks pattern feature on a named main axis or a fully defined
        direction line: a specialist changes the pitch or count in one place,
        and the cut list counts the copies with their original. Identical
        separate pieces are better one part placed N times in an assembly
        (`add_components`). Needs: an open weldment part with the original
        built, no sketch open. Changes: adds the pattern (and its axis or
        direction line) in `folder`. Returns: `pattern` with `feature`,
        `kind`, `instances`, `seed_bodies`, `bodies_added`, `bodies_after`,
        `references` and `folder`; a `warning` when the body count is off.

        Args:
            input_data: `members` and one of `along` (+ `along2`, `skip`),
                `around` or `mirror`; `name` and `folder` optional.

        Returns:
            dict[str, Any]: The pattern made.
        """
        input_data = normalize_input(input_data, PatternMembersInput)
        require_capability(
            adapter, "pattern_members", "Active adapter can't pattern bodies"
        )
        result = await adapter.pattern_members(input_data.model_dump(exclude_none=True))
        require_success(result, context="Failed to copy the members")
        data = dict(result.data or {})
        warning = data.pop("warning", None)
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"{data.get('kind')} pattern {data.get('feature')}: "
            f"{data.get('instances')} instance(s), {data.get('bodies_added')} "
            "body(ies) added",
            "pattern": data,
            "execution_time": result.execution_time,
        }
        if warning:
            reply["warning"] = warning
        return reply

    @mcp.tool()
    async def create_weld_beads(input_data: CreateWeldBeadsInput) -> dict[str, Any]:
        """Put a cosmetic fillet weld on every shop joint of a weldment, and measure the weld length.

        Use it when a piece is finished and checked: every member end landing on a
        plate or member, and every plate edge landing on a member or plate, gets a
        fillet bead of throat `throat_mm` (a4: 4) all round where they meet. Inside a
        piece every joint is a shop weld; site joints between pieces are bolted, in
        the assembly. `members` limits it to their joints. The beads go in the
        weld folder, with SolidWorks' weld symbols; `total_length_mm` is every
        bead in the part, for costing and the drawing's weld note. Needs: an open weldment
        part, no sketch open. Changes: adds the beads. Returns: `welds` with
        `beads`, `throat_mm`, `leg_mm`, `total_length_mm` and each weld's `from`,
        `to` and `length_mm`; `failed` and `not_welded` (bodies touching side by
        side only) when some joint got no bead.

        Args:
            input_data: `throat_mm` is required; `members` optional.

        Returns:
            dict[str, Any]: The welds made.
        """
        input_data = normalize_input(input_data, CreateWeldBeadsInput)
        require_capability(
            adapter, "create_weld_beads", "Active adapter can't add weld beads"
        )
        result = await adapter.create_weld_beads(
            input_data.model_dump(exclude_none=True)
        )
        require_success(result, context="Failed to weld the joints")
        data = dict(result.data or {})
        added = sum(w.get("length_mm") or 0.0 for w in data.get("welds") or [])
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"{data.get('beads')} weld bead(s), throat a{data.get('throat_mm'):g}, "
            f"{round(added, 1):g} mm; {data.get('total_length_mm')} mm in the part",
            "welds": data,
            "execution_time": result.execution_time,
        }
        missing = len(data.get("failed") or []) + len(data.get("not_welded") or [])
        if missing:
            reply["warning"] = (
                f"{missing} joint(s) got no bead: see failed and not_welded; a lapped "
                "member's side welds need a weld note on the drawing"
            )
        return reply

    @mcp.tool()
    async def create_vent_holes(input_data: CreateVentHolesInput) -> dict[str, Any]:
        """Cut the vent and drain holes hot-dip galvanizing needs in closed hollow members (RHS, SHS).

        Use it on every member whose inside the zinc can't reach otherwise,
        before the cut list and drawings: a sealed tube bursts in the bath.
        For each member it finds the walls from the body itself, then cuts a
        vent near the end that hangs higher, through the wall facing up, and
        a drain near the lower end, through the wall facing down (diagonally
        opposite, as EN ISO 14713-2 asks). Each hole goes through the near
        wall only. Size and number come from the galvanizer; `hang` is up in
        the bath. Round tubes are skipped (no flat wall). Needs: an open
        weldment part, no sketch open. Changes: one cut per hole, in `folder`.
        Returns: `vents` with `holes` (each `member`, `kind`, `feature`,
        `at_mm`), `skipped` and `folder`.

        Args:
            input_data: `members` and `diameter`; `from_end_mm` (30), `hang`
                (up), `folder` and `define` have defaults.

        Returns:
            dict[str, Any]: The holes cut and the members skipped.
        """
        input_data = normalize_input(input_data, CreateVentHolesInput)
        require_capability(
            adapter, "create_vent_holes", "Active adapter can't cut vent holes"
        )
        result = await adapter.create_vent_holes(input_data.model_dump())
        require_success(result, context="Failed to cut the vent holes")
        data = result.data or {}
        holes = data.get("holes") or []
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"Cut {len(holes)} vent and drain hole(s)",
            "vents": data,
            "execution_time": result.execution_time,
        }
        if data.get("skipped"):
            reply["warning"] = (
                f"{len(data['skipped'])} member(s) skipped; see skipped for why"
            )
        return reply

    @mcp.tool()
    @writes_file(plate_listing)
    async def export_plate_dxfs(input_data: ExportPlateDxfsInput) -> dict[str, Any]:
        """Write a DXF of every distinct plate in the part for the laser or plasma table, with a plates.csv list.

        Use it after the plates are in and the part is saved: each cut-list item
        that is a plate (plates, caps, gussets, bent sheet metal; not members)
        gives one 1:1 DXF named '<mark or description>_t<thickness>_x<quantity>.dxf',
        listed in plates.csv. Every cut is a closed contour on layer 0, holes
        first, arcs exact, in mm; a bent plate is its flat blank, its bend lines
        on their own layers (`bend_lines` false: none). Works in a hidden
        SolidWorks; nothing in the part is selected or updated, and bodies the
        cut list doesn't hold as it would now are grouped by shape
        (`grouped_by_shape`). Needs: an open part saved to disk. Changes: writes
        files; removes the DXFs this part's last export listed and this one
        didn't write. Returns: `files` (each `file`, `mark`, `description`,
        `thickness_mm`, `quantity`, `area_mm2`, `size_mm`, `holes`, `bends`...),
        `csv`, `skipped` (each `item`, `reason`) and `removed`; and
        `written_this_run` and `size_bytes`, of plates.csv.

        Args:
            input_data: `output_dir`, and optionally `prefix` and `bend_lines`.

        Returns:
            dict[str, Any]: The DXFs written.
        """
        input_data = normalize_input(input_data, ExportPlateDxfsInput)
        require_capability(
            adapter, "export_plate_dxfs", "Active adapter can't export plates"
        )
        result = await adapter.export_plate_dxfs(
            input_data.model_dump(exclude_none=True)
        )
        require_success(result, context="Failed to export the plates")
        data = result.data or {}
        files = data.get("files") or []
        message = (
            f"Wrote {len(files)} plate DXF(s), "
            f"{sum(f.get('quantity', 0) for f in files)} plate(s) to cut"
        )
        if data.get("removed"):
            message += f"; removed {len(data['removed'])} DXF(s) the last export left"
        reply: dict[str, Any] = {
            "status": "success",
            "message": message,
            "dxfs": data,
            "execution_time": result.execution_time,
        }
        notes = []
        if data.get("skipped"):
            notes.append(
                f"{len(data['skipped'])} cut-list item(s) not exported; see skipped for why"
            )
        if data.get("kept_stale"):
            notes.append(
                f"{len(data['kept_stale'])} DXF(s) of the last export could not be "
                "removed (open in another program?); see kept_stale"
            )
        if data.get("listing_was"):
            notes.append(
                f"the list named {data['listing_was']}'s plates and now names this "
                "part's; their DXFs are left: give each part its own prefix"
            )
        grouped = data.get("grouped_by_shape") or {}
        if grouped.get("why") == OUT_OF_DATE:
            notes.append(
                f"{OUT_OF_DATE} ({len(grouped.get('bodies') or [])} body(ies) in no "
                "item or in one whose bodies now differ): they were grouped by "
                "their shape; get_cut_list updates the list"
            )
        if notes:
            reply["warning"] = "; ".join(notes)
        return reply

    @mcp.tool()
    async def get_cut_list(input_data: GetCutListInput | None = None) -> dict[str, Any]:
        """Read the active weldment part's cut list: every member size with its quantity, length, end angles and mass, ready for the shop.

        Use it after `create_structural_members` to check the build and to hand
        the cutting list on: items group identical members. `export_path` also
        writes it as CSV. Masses use the part's material (`set_material` first; with
        none, SolidWorks' default density is used and a `warning` says so). Needs:
        an open weldment part. Changes: updates the cut list. Returns: `cut_list`
        with `items` (`item`, `name`, `description`, `quantity`, `length_mm`,
        `angle1_deg`, `angle2_deg`, `total_length_mm`, `profile_total_length_mm`,
        `material`, `mass_each_kg`, `mass_total_kg`), `pieces`, `total_length_mm`
        and `total_mass_kg`.

        Args:
            input_data: Optional `update` (true) and `export_path` (.csv).

        Returns:
            dict[str, Any]: The cut list.
        """
        input_data = normalize_input(input_data, GetCutListInput)
        require_capability(adapter, "get_cut_list", "Active adapter has no cut list")
        result = await adapter.get_cut_list(input_data.update, input_data.export_path)
        require_success(result, context="Failed to read the cut list")
        data = dict(result.data or {})
        warning = data.pop("warning", None)
        reply: dict[str, Any] = {
            "status": "success",
            "message": f"{data.get('item_count', 0)} cut list item(s), "
            f"{data.get('pieces', 0)} piece(s), {data.get('total_mass_kg')} kg",
            "cut_list": data,
            "execution_time": result.execution_time,
        }
        if warning:
            reply["warning"] = warning
        return reply

    return 13
