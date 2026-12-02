"""The model for a web viewer and for nesting: one GLB node per solid body, and every flat plate exactly.

SolidWorks' glTF export writes a component's bodies as one mesh, so a web
page can't light up one plate of a weldment or say which piece was clicked.
This export tessellates each body itself (``IFace2::GetTessTriangles``, the
triangles SolidWorks draws: on the Opus Test2 bus stop, 109 bodies, 1 750
faces and 83 784 triangles in 2 s in a hidden SolidWorks 2025, the count of
SolidWorks' own export, with no render) and writes:

- a root node, under it one node per component placed by its transform, and
  under that one node per solid body; a body's mesh is shared by every
  component showing the same part, configuration and colour. Each body
  node's ``extras.opus`` names its component, file, configuration, body,
  cut-list item and kind (``plate``, ``member`` or ``solid``), and ``key``,
  the distinct part it is a piece of;
- in the scene's ``extras.opus``, the plates (each distinct one once, with
  its exact outline in its canonical pose, :mod:`plate_outline`, thickness,
  material, marks and its pieces' nodes) and the structural members (profile,
  length, end angles, material, nodes).

A plate is a body as thick everywhere as its volume over its largest flat
face (:func:`~.weldment_plates._flat_thickness`). That face's loops are read
edge by edge (``ILoop2::GetEdges``): a line by its ends, a circle by its
centre and middle point (a true arc, written as a DXF bulge), another curve
as SolidWorks tessellates it (the plate is then ``approx``). The edges are
joined end to end, so SolidWorks' senses don't matter; the face is seen from
outside the plate. Congruent plates share a key; a straight prism (no bevel,
countersink, step or engraving) shares it with its mirror image, which is
the same piece turned over.

Hidden and suppressed components are left out. Components excluded from the
bill of materials, envelopes and parts made by others ("by others" in the
name) are drawn but counted in no plate or member. Colours: a component's
own appearance, else the body's, else the part's (face colours are not
read). The documents are not changed: the cut lists are read as they stand.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from .. import sw_type_info as _sw_type_info
from ..base import AdapterResult, AdapterResultStatus
from . import plate_outline as po
from .com_utils import as_list
from .documentation import _read_material
from .glb_writer import Material, Mesh, Node, glb_bytes, matrix_of
from .hole_check import placement_of
from .io import _byref_bstr
from .weldment_plates import _flat_thickness, _member_item, _text, _volume
from .weldments import _MM_PER_UNIT, _SW_UNITS_LINEAR, _cut_list_folders, number

Vector = tuple[float, float, float]

#: Points closer than this (mm) are one point when an outline's edges are joined.
JOIN_MM = 1e-3
#: Curves other than lines and circles are tessellated this close (m).
CHORD_M = 1e-5
#: A face is square to, or parallel with, the plate within this (cosine).
SQUARE = 1e-6
#: A straight plate's outline area times its thickness is its volume within this share
#: (an outline with a tessellated curve within the second).
VOLUME_SHARE, VOLUME_SHARE_APPROX = 1e-4, 1e-3
#: Words in a component or file name that mark a part bought or made by others.
BY_OTHERS = ("by-others", "by_others", "by others")
#: Words in a material's name that make it metal (drawn metallic).
METALS = (
    "steel", "iron", "aisi", "s235", "s275", "s355", "ст3", "st3", "09г2с",
    "inox", "alumin", "brass", "bronze", "copper", "zinc", "galvan", "metal",
    "12х18н10т",
)  # fmt: skip
#: ``swSurfaceTypes_e`` and ``swCurveTypes_e`` (``ISurface``/``ICurve::Identity``).
_PLANE, _CYLINDER = 4001, 4002
_LINE, _CIRCLE = 3001, 3002
#: The methods each object here is called by: flagging just these is far cheaper
#: than flagging every method of its interface on each of thousands of faces.
_BODY = ("GetFaces", "GetMassProperties", "GetExtremePoint", "GetMaterialPropertyName")
_FACE = ("GetSurface", "GetTessTriangles", "GetTessNorms", "GetArea", "GetLoops")
_FACE_SENSE = ("FaceInSurfaceSense",)
_SURFACE = ("Identity",)
_LOOP = ("GetEdges", "IsOuter")
_EDGE = ("GetCurve", "GetCurveParams3")
_CURVE = ("Identity", "Evaluate2", "GetTessPts")
#: ``swDocumentTypes_e``.
_PART, _ASSEMBLY = 1, 2
#: ``swBodyType_e.swSolidBody``; ``swInConfigurationOpts_e.swThisConfiguration``.
_SOLID, _THIS_CONFIGURATION = 0, 1
#: The grey of a body with no colour anywhere (sRGB).
_GREY = (0.62, 0.64, 0.66)


@dataclass
class Plate:
    """One distinct plate.

    Attributes:
        key: Its key (congruent plates of one thickness and material share it).
        form: Its outline in its canonical pose.
        thickness: Its thickness (mm).
        material: Its material's name.
        mirror: Whether its mirror image is the same piece (a straight prism).
        approx: Whether a curve other than a line or circle was tessellated.
        marks: The marks its cut-list items give it.
        descriptions: Their descriptions.
        nodes: The GLB nodes of its pieces.
    """

    key: str
    form: po.Canonical
    thickness: float
    material: str
    mirror: bool
    approx: bool
    marks: list[str] = field(default_factory=list)
    descriptions: list[str] = field(default_factory=list)
    nodes: list[int] = field(default_factory=list)


@dataclass
class BodyRead:
    """One body of a part, read once: its triangles, colour and what it is."""

    name: str
    positions: list[float]
    normals: list[float]
    metal: bool
    colour: list[float] | None
    kind: str = "solid"
    key: str | None = None
    item: str | None = None
    reason: str | None = None


@dataclass
class PartRead:
    """A part document in one configuration, read once for every component that shows it."""

    bodies: list[BodyRead]
    colour: list[float] | None


@dataclass
class FaceRead:
    """One face of a body, read once: its surface's kind, and for a plane its area
    (m2) and unit normal, for a cylinder its unit axis."""

    face: Any
    surface: Any
    kind: int
    area: float = 0.0
    normal: Vector | None = None
    axis: Vector | None = None


# ---------------------------------------------------------------------- small helpers


#: Each kind of object's DISPIDs (keyed by the names it is flagged with), learned
#: from its first object: objects of one kind answer one interface, whose
#: methods have the same DISPIDs on all of them.
_DISPIDS: dict[tuple[tuple[str, ...], str], int] = {}
#: A name the kind of object doesn't have.
_MISSING = -1


def _members(obj: Any, names: tuple[str, ...]) -> Any:
    """``obj`` with ``names`` flagged as methods (``None`` passes through).

    What ``CDispatch._FlagAsMethod`` does, but each name's DISPID is asked of
    SolidWorks once per kind of object, not once per object: flagging the
    thousands of faces and edges of an assembly otherwise costs a COM call
    per name on each (measured on Test2: 1.7 s of an 11 s export).
    """
    if obj is None:
        return obj
    table = getattr(getattr(obj, "_olerepr_", None), "mapFuncs", None)
    if (
        table is None
    ):  # not a late-bound dispatch (a test double, an early-bound wrapper)
        _sw_type_info.flag_members(obj, *names)
        return obj
    from win32com.client import build

    for name in names:
        dispid = _DISPIDS.get((names, name))
        if dispid is None:
            try:
                dispid = int(obj._oleobj_.GetIDsOfNames(0, name))
            except Exception:  # not on this kind of object's interface
                dispid = _MISSING
            _DISPIDS[(names, name)] = dispid
        if dispid != _MISSING:
            table[name] = build.MapEntry(dispid, (name,))
    return obj


def _vector(values: Any) -> Vector:
    items = [float(v) for v in as_list(values)]
    return (items[0], items[1], items[2])


def _dot(a: Vector, b: Vector) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _unit(a: Vector) -> Vector:
    length = math.sqrt(_dot(a, a))
    return (a[0] / length, a[1] / length, a[2] / length)


def srgb_to_linear(value: float) -> float:
    """A colour channel from SolidWorks' sRGB to glTF's linear light."""
    value = min(max(value, 0.0), 1.0)
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def is_metal(material: str) -> bool:
    """Whether a material's name names a metal."""
    text = material.lower()
    return any(word in text for word in METALS)


def by_others(*names: str) -> bool:
    """Whether a component or file name marks a part made or bought by others."""
    return any(word in name.lower() for name in names for word in BY_OTHERS)


def colour_values(values: Any) -> list[float] | None:
    """SolidWorks' nine material values (RGB, ambient, diffuse, specular,
    shininess, transparency, emission), or None when they say "none" (-1s)."""
    numbers = [float(v) for v in as_list(values)]
    if len(numbers) < 9 or min(numbers[:3]) < 0.0:
        return None
    return numbers


# ---------------------------------------------------------------------- outlines

Piece = tuple[list[po.Vertex], po.Point]


def bulge(start: po.Point, middle: po.Point, end: po.Point) -> float:
    """The bulge of the arc from ``start`` through ``middle`` to ``end`` (positive: counter-clockwise).

    >>> round(bulge((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0)), 9)
    1.0
    """
    ax, ay = end[0] - start[0], end[1] - start[1]
    chord = math.hypot(ax, ay)
    sagitta = (ax * (middle[1] - start[1]) - ay * (middle[0] - start[0])) / chord
    return -2.0 * sagitta / chord


def _near(a: po.Point, b: po.Point) -> bool:
    return abs(a[0] - b[0]) <= JOIN_MM and abs(a[1] - b[1]) <= JOIN_MM


def reverse(piece: Piece) -> Piece:
    """A piece of a loop run the other way (its arcs' bulges change sign)."""
    vertices, end = piece
    points = [(v[0], v[1]) for v in vertices] + [end]
    bulges = [-v[2] for v in reversed(vertices)]
    points.reverse()
    return [(*points[i], bulges[i]) for i in range(len(bulges))], points[-1]


def join(pieces: list[Piece]) -> po.Loop:
    """A loop from its edges, joined end to start whatever order and direction they come in.

    Raises:
        ValueError: The edges don't close into one loop.
    """
    todo = list(pieces)
    first = todo.pop(0)
    if todo and not any(
        _near(first[1], p[0][0][:2]) or _near(first[1], p[1]) for p in todo
    ):
        first = reverse(first)
    vertices, end = list(first[0]), first[1]
    while todo:
        chosen = _next_piece(todo, end)
        vertices.extend(chosen[0])
        end = chosen[1]
    if not _near(end, (vertices[0][0], vertices[0][1])):
        raise ValueError("its edges don't close")
    return vertices


def _next_piece(todo: list[Piece], end: po.Point) -> Piece:
    """Take from ``todo`` the piece that starts (or, run backwards, starts) at ``end``."""
    for index, piece in enumerate(todo):
        if _near((piece[0][0][0], piece[0][0][1]), end):
            return todo.pop(index)
        if _near(piece[1], end):
            return reverse(todo.pop(index))
    raise ValueError(f"its edges don't meet at {end[0]:.3f}, {end[1]:.3f} mm")


def _edge_piece(edge: Any, to2d: Callable[[Vector], po.Point]) -> tuple[Piece, bool]:
    """An edge in the face's plane, from its start, and whether it had to be tessellated."""
    data = edge.GetCurveParams3()
    start, end = _vector(data.StartPoint), _vector(data.EndPoint)
    a, b = to2d(start), to2d(end)
    kind = int(data.CurveType)
    if kind == _LINE:  # a line needs no more than its ends
        return ([(a[0], a[1], 0.0)], b), False
    curve = _members(edge.GetCurve(), _CURVE)
    if kind != _CIRCLE:
        kind = int(curve.Identity())
        if kind == _LINE:
            return ([(a[0], a[1], 0.0)], b), False
    if kind == _CIRCLE:
        params = [float(v) for v in as_list(curve.CircleParams)]
        centre = to2d((params[0], params[1], params[2]))
        if _near(a, b):  # a whole circle: two half arcs, turned the loop's way later
            opposite = (2.0 * centre[0] - a[0], 2.0 * centre[1] - a[1])
            return ([(a[0], a[1], 1.0), (opposite[0], opposite[1], 1.0)], a), False
        u0, u1 = float(data.UMinValue), float(data.UMaxValue)
        middle = to2d(_vector(as_list(curve.Evaluate2((u0 + u1) / 2.0, 0))[:3]))
        return ([(a[0], a[1], bulge(a, middle, b))], b), False
    flat = [
        float(v)
        for v in as_list(curve.GetTessPts(CHORD_M, 1e-3, list(start), list(end)))
    ]
    points = [
        to2d((flat[i], flat[i + 1], flat[i + 2])) for i in range(0, len(flat) - 2, 3)
    ]
    if len(points) < 2:
        return ([(a[0], a[1], 0.0)], b), True
    return ([(x, y, 0.0) for x, y in points[:-1]], points[-1]), True


def face_outline(
    adapter: Any, read: FaceRead
) -> tuple[po.Loop, list[po.Loop], bool, Vector]:
    """A planar face's outer loop and holes (mm, seen from outside the body), whether
    an edge was tessellated, and its outward normal.

    Raises:
        ValueError: A loop doesn't close, or the face has no outer loop.
    """
    face = _members(read.face, _FACE_SENSE)
    params = [float(v) for v in as_list(read.surface.PlaneParams)]
    normal = _unit((params[0], params[1], params[2]))
    if not adapter._attempt(lambda: bool(face.FaceInSurfaceSense()), default=True):
        normal = (-normal[0], -normal[1], -normal[2])
    origin = (params[3], params[4], params[5])
    helper = (1.0, 0.0, 0.0) if abs(normal[0]) < 0.9 else (0.0, 1.0, 0.0)
    x_axis = _unit(_cross(helper, normal))
    y_axis = _cross(normal, x_axis)

    def to2d(point: Vector) -> po.Point:
        d = (point[0] - origin[0], point[1] - origin[1], point[2] - origin[2])
        return (_dot(d, x_axis) * 1000.0, _dot(d, y_axis) * 1000.0)

    outer: po.Loop | None = None
    holes: list[po.Loop] = []
    approx = False
    for raw in as_list(face.GetLoops()):
        loop = _members(raw, _LOOP)
        pieces = []
        for raw_edge in as_list(loop.GetEdges()):
            piece, sampled = _edge_piece(_members(raw_edge, _EDGE), to2d)
            pieces.append(piece)
            approx = approx or sampled
        if not pieces:
            continue
        joined = join(pieces)
        if bool(loop.IsOuter()):
            outer = joined
        else:
            holes.append(joined)
    if outer is None:
        raise ValueError("the face has no outer loop")
    return outer, holes, approx, normal


def is_prism(faces: list[FaceRead], normal: Vector) -> bool:
    """Whether a plate is a straight prism: two faces across its thickness, every other one square to them.

    A countersink (a cone), a bevel (a slanted plane), a rounded edge (a torus
    or a cylinder across the plate) or a step (a third parallel face) makes
    the plate's sides differ, so it is no longer the same piece as its mirror
    image.
    """
    parallel = 0
    for face in faces:
        if face.kind == _PLANE and face.normal is not None:
            along = abs(_dot(face.normal, normal))
            if along > 1.0 - SQUARE:
                parallel += 1
            elif along > SQUARE:
                return False
        elif face.kind == _CYLINDER and face.axis is not None:
            if abs(_dot(face.axis, normal)) < 1.0 - SQUARE:
                return False
        else:
            return False
    return parallel == 2


# ---------------------------------------------------------------------- meshes and colours


def add_triangles(
    positions: list[float],
    normals: list[float],
    corners: list[float],
    shading: list[float],
) -> None:
    """Append a face's triangles, each turned to face the way its normals point."""
    for at in range(0, len(corners) - 8, 9):
        p = corners[at : at + 9]
        n = shading[at : at + 9]
        ux, uy, uz = p[3] - p[0], p[4] - p[1], p[5] - p[2]
        vx, vy, vz = p[6] - p[0], p[7] - p[1], p[8] - p[2]
        facing = (
            (uy * vz - uz * vy) * (n[0] + n[3] + n[6])
            + (uz * vx - ux * vz) * (n[1] + n[4] + n[7])
            + (ux * vy - uy * vx) * (n[2] + n[5] + n[8])
        )
        if facing < 0.0:
            p = p[0:3] + p[6:9] + p[3:6]
            n = n[0:3] + n[6:9] + n[3:6]
        positions.extend(p)
        normals.extend(n)


def read_body(
    adapter: Any, body: Any, surfaces: bool
) -> tuple[list[float], list[float], list[FaceRead]]:
    """A body's triangles as SolidWorks draws them (m, the part's axes) and their
    normals, and, when ``surfaces``, each face's surface: one pass over its faces."""
    positions: list[float] = []
    normals: list[float] = []
    faces: list[FaceRead] = []
    for raw in as_list(body.GetFaces()):
        face = _members(raw, _FACE)
        corners = [float(v) for v in as_list(face.GetTessTriangles(True))]
        shading = [float(v) for v in as_list(face.GetTessNorms())] if corners else []
        if corners and len(shading) == len(corners):
            add_triangles(positions, normals, corners, shading)
        if not surfaces:
            continue
        surface = _members(face.GetSurface(), _SURFACE)
        kind = int(adapter._attempt(lambda s=surface: s.Identity(), default=0) or 0)
        read = FaceRead(face, surface, kind)
        if kind == _PLANE:
            read.area = float(
                adapter._attempt(lambda f=face: f.GetArea(), default=0.0) or 0.0
            )
            read.normal = _unit(_vector(face.Normal))
        elif kind == _CYLINDER:
            read.axis = _unit(_vector(as_list(surface.CylinderParams)[3:6]))
        faces.append(read)
    return positions, normals, faces


class Palette:
    """The GLB's materials: one per colour, transparency and metalness."""

    def __init__(self) -> None:
        self.materials: list[Material] = []
        self._index: dict[tuple[Any, ...], int] = {}

    def of(self, values: list[float] | None, metal: bool) -> int:
        """The material for SolidWorks' nine values (a neutral grey for none)."""
        red, green, blue = _GREY if values is None else values[:3]
        alpha = (
            1.0 if values is None else max(0.05, 1.0 - min(max(values[7], 0.0), 1.0))
        )
        key = (round(red, 3), round(green, 3), round(blue, 3), round(alpha, 3), metal)
        if key not in self._index:
            self._index[key] = len(self.materials)
            colour = (
                srgb_to_linear(red),
                srgb_to_linear(green),
                srgb_to_linear(blue),
                alpha,
            )
            name = f"{'metal' if metal else 'matte'}-{len(self.materials)}"
            if metal:
                self.materials.append(Material(name, colour, 0.85, 0.42))
            else:
                self.materials.append(Material(name, colour, 0.0, 0.6))
        return self._index[key]


# ---------------------------------------------------------------------- the export


class Export:
    """Builds the GLB's nodes, meshes, plates and members while the model's parts are read."""

    def __init__(self, adapter: Any) -> None:
        self.adapter = adapter
        self.nodes: list[Node] = []
        self.meshes: list[Mesh] = []
        self.palette = Palette()
        self.plates: dict[str, Plate] = {}
        self.members: dict[str, dict[str, Any]] = {}
        self.skipped: list[dict[str, Any]] = []
        self._parts: dict[tuple[str, str], PartRead] = {}
        self._meshes: dict[tuple[int, int], int] = {}

    def _try(self, call: Any, default: Any = None) -> Any:
        return self.adapter._attempt(call, default=default)

    # -- parts

    def part(self, model: Any, bodies: list[Any], configuration: str) -> PartRead:
        """Read a part's solid bodies (in the part's axes) once per file and configuration."""
        path = str(self._try(lambda: model.GetPathName(), "") or "")
        key = (path.casefold() or str(id(model)), configuration)
        if key in self._parts:
            return self._parts[key]
        part = _sw_type_info.flagged(model, "IPartDoc")
        material = self._try(lambda: _read_material(part, configuration)[0], "") or ""
        items = self._cut_list(model)
        read: list[BodyRead] = []
        for raw in bodies:
            body = _members(raw, _BODY)
            name = str(body.Name)
            item = items.get(name)
            member = bool(item and item["member"])
            positions, normals, faces = read_body(self.adapter, body, not member)
            if not positions:
                self.skipped.append(
                    {
                        "file": os.path.basename(path),
                        "body": name,
                        "reason": "no triangles",
                    }
                )
                continue
            body_material = self._body_material(body, configuration) or material
            info = BodyRead(
                name,
                positions,
                normals,
                is_metal(body_material),
                colour_values(self._try(lambda b=body: b.MaterialPropertyValues2)),
            )
            if item:
                info.item = item["name"]
            if item and member:
                info.kind = "member"
                info.key = self._member(item, body_material)
            else:
                self._plate(body, faces, info, item, body_material)
            read.append(info)
        colour = colour_values(self._try(lambda: model.MaterialPropertyValues))
        self._parts[key] = PartRead(read, colour)
        return self._parts[key]

    def _body_material(self, body: Any, configuration: str) -> str:
        database = _byref_bstr()
        raw = self._try(
            lambda: body.GetMaterialPropertyName(configuration, database), ""
        )
        if isinstance(raw, (list, tuple)):
            raw = next((s for s in raw if isinstance(s, str)), "")
        return raw.strip() if isinstance(raw, str) else ""

    def _cut_list(self, model: Any) -> dict[str, dict[str, Any]]:
        """Each body's cut-list item (name, member or not, mark, description, length, angles), as it stands."""
        part = _sw_type_info.flagged(model, "IPartDoc")
        if not self._try(lambda: bool(part.IsWeldment()), False):
            return {}
        unit = self._try(
            lambda: int(model.GetUserPreferenceIntegerValue(_SW_UNITS_LINEAR)), 0
        )
        to_mm = _MM_PER_UNIT.get(int(unit or 0), 1.0)
        found: dict[str, dict[str, Any]] = {}
        for folder in _cut_list_folders(self.adapter, model, False):
            body_folder = _sw_type_info.flagged(
                folder.GetSpecificFeature2(), "IBodyFolder"
            )
            bodies = as_list(self._try(lambda f=body_folder: f.GetBodies()))
            if not bodies:
                continue
            manager = _sw_type_info.flagged(
                folder.CustomPropertyManager, "ICustomPropertyManager"
            )

            def read(name: str, m: Any = manager) -> str:
                return _text(self.adapter, m, name)

            length = number(read("LENGTH"))
            entry = {
                "name": str(folder.Name),
                "member": _member_item(self.adapter, body_folder, bodies),
                "mark": read("MARK"),
                "description": read("Description"),
                "length": None if length is None else round(length * to_mm, 3),
                "angles": [number(read("ANGLE1")), number(read("ANGLE2"))],
                "material": read("MATERIAL"),
            }
            for raw in bodies:
                found[str(_sw_type_info.flagged(raw, "IBody2").Name)] = entry
        return found

    def _member(self, item: dict[str, Any], material: str) -> str:
        material = material or item["material"]
        text = f"{item['description']}#{item['length']}#{item['angles']}#{material}"
        key = "m:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        if key not in self.members:
            self.members[key] = {
                "key": key,
                "mark": item["mark"],
                "profile": item["description"],
                "length": item["length"],
                "angles": item["angles"],
                "material": material,
                "nodes": [],
            }
        return key

    def _plate(
        self,
        body: Any,
        faces: list[FaceRead],
        info: BodyRead,
        item: dict[str, Any] | None,
        material: str,
    ) -> None:
        """Make ``info`` a plate's piece when the body is a flat plate, else say why not."""
        planes = [face for face in faces if face.kind == _PLANE and face.area > 0.0]
        volume = _volume(self.adapter, body)
        if not planes or volume is None:
            info.reason = "no flat face"
            return
        largest = max(planes, key=lambda face: face.area)
        thickness_m, why = _flat_thickness(
            self.adapter, body, (largest.area, largest.face), volume
        )
        if why:
            info.reason = why
            return
        try:
            outer, holes, approx, normal = face_outline(self.adapter, largest)
        except (ValueError, IndexError, ZeroDivisionError) as error:
            info.reason = f"its outline can't be read: {error}"
            return
        mirror = is_prism(faces, normal)
        area = abs(po.loop_area(outer)) - sum(abs(po.loop_area(hole)) for hole in holes)
        share = VOLUME_SHARE_APPROX if approx else VOLUME_SHARE
        if mirror and abs(area * 1e-6 * thickness_m - volume) > share * volume:
            # A straight prism's volume is its outline's area times its thickness.
            info.reason = (
                f"its outline ({area:.1f} mm2) times its thickness is not its volume"
            )
            return
        thickness = round(thickness_m * 1000.0, 2)
        form = po.canonical(outer, holes, mirror)
        key = po.plate_key(form, thickness, material)
        plate = self.plates.get(key)
        if plate is None:
            plate = self.plates[key] = Plate(
                key, form, thickness, material, mirror, approx
            )
        if item:
            for value, bucket in (
                (item["mark"], plate.marks),
                (item["description"], plate.descriptions),
            ):
                if value and value not in bucket:
                    bucket.append(value)
        info.kind = "plate"
        info.key = key

    # -- nodes

    def _mesh(self, body: BodyRead, colour: list[float] | None) -> int:
        material = self.palette.of(colour, body.metal)
        key = (id(body), material)
        if key not in self._meshes:
            self._meshes[key] = len(self.meshes)
            self.meshes.append(Mesh(body.positions, body.normals, material))
        return self._meshes[key]

    def node(self, node: Node) -> int:
        """Add a node; return its index."""
        self.nodes.append(node)
        return len(self.nodes) - 1

    def occurrence(
        self,
        parent: int,
        name: str,
        file: str,
        configuration: str,
        part: PartRead,
        colour: list[float] | None,
        counted: bool,
    ) -> None:
        """Body nodes under ``parent`` for one component (or the part itself); its pieces are
        counted in their plate or member unless ``counted`` is false."""
        for body in part.bodies:
            extras: dict[str, Any] = {
                "component": name,
                "file": file,
                "configuration": configuration,
                "body": body.name,
                "kind": body.kind,
            }
            if body.key:
                extras["key"] = body.key
            if body.item:
                extras["item"] = body.item
            if not counted:
                extras["counted"] = False
            mesh = self._mesh(body, colour or body.colour or part.colour)
            index = self.node(Node(body.name, mesh=mesh, extras={"opus": extras}))
            self.nodes[parent].children.append(index)
            if not counted:
                continue
            if body.kind == "plate" and body.key:
                self.plates[body.key].nodes.append(index)
            elif body.kind == "member" and body.key:
                self.members[body.key]["nodes"].append(index)
            elif body.reason:
                self.skipped.append(
                    {
                        "node": index,
                        "component": name,
                        "body": body.name,
                        "reason": body.reason,
                    }
                )

    def manifest(self, source: dict[str, Any]) -> dict[str, Any]:
        """The scene's ``extras.opus``: the source, the plates with their outlines, the members.

        Marks are listed in natural order (G-2 before G-10) and a plate is named
        by the first, so the names don't depend on the order SolidWorks lists
        the components in.
        """
        plates = []
        ordered = sorted(
            self.plates.values(),
            key=lambda p: (
                p.thickness,
                p.material,
                -p.form.width * p.form.height,
                p.key,
            ),
        )
        for plate in ordered:
            if not plate.nodes:
                continue
            area = po.loop_area(plate.form.outer) + sum(
                po.loop_area(h) for h in plate.form.holes
            )
            marks = sorted(plate.marks, key=natural)
            descriptions = sorted(plate.descriptions, key=natural)
            plates.append(
                {
                    "key": plate.key,
                    "mark": (marks or descriptions or [""])[0],
                    "marks": marks,
                    "descriptions": descriptions,
                    "thickness": plate.thickness,
                    "material": plate.material,
                    "mirror": plate.mirror,
                    "approx": plate.approx,
                    "size": [round(plate.form.width, 4), round(plate.form.height, 4)],
                    "area": round(area, 3),
                    "outer": po.rounded(plate.form.outer),
                    "holes": [po.rounded(hole) for hole in plate.form.holes],
                    "nodes": plate.nodes,
                }
            )
        return {
            "version": 1,
            "units": {"model": "m", "outlines": "mm"},
            "source": source,
            "plates": plates,
            "members": [m for m in self.members.values() if m["nodes"]],
            "skipped": self.skipped,
        }


def natural(text: str) -> tuple[tuple[int, int | str], ...]:
    """A sort key that orders the numbers inside text by value: G-2 before G-10.

    >>> sorted(["G-10", "G-2", "BP-1", "g-1"], key=natural)
    ['BP-1', 'g-1', 'G-2', 'G-10']
    """
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in re.split(r"(\d+)", text)
        if part
    )


def box_mesh(size: Vector, material: int) -> Mesh:
    """A box from the origin to ``size`` (m): 12 triangles, outward normals."""
    sx, sy, sz = size
    corners = [(x, y, z) for x in (0.0, sx) for y in (0.0, sy) for z in (0.0, sz)]
    # Each side: its four corners counter-clockwise seen from outside, and its normal.
    sides = (
        ((0, 1, 3, 2), (-1.0, 0.0, 0.0)),
        ((4, 6, 7, 5), (1.0, 0.0, 0.0)),
        ((0, 4, 5, 1), (0.0, -1.0, 0.0)),
        ((2, 3, 7, 6), (0.0, 1.0, 0.0)),
        ((0, 2, 6, 4), (0.0, 0.0, -1.0)),
        ((1, 5, 7, 3), (0.0, 0.0, 1.0)),
    )
    positions: list[float] = []
    normals: list[float] = []
    for (a, b, c, d), normal in sides:
        for triangle in ((a, b, c), (a, c, d)):
            for corner in triangle:
                positions.extend(corners[corner])
                normals.extend(normal)
    return Mesh(positions, normals, material)


def sample_web_model(title: str = "Sample") -> tuple[bytes, dict[str, Any]]:
    """A small web model without SolidWorks (for the mock adapter and tests).

    Two 100 x 50 x 5 mm plates with a 10 mm hole, the second turned over (the
    same piece: one key, two pieces), and a 500 mm SHS 40x40x3 member.

    Returns:
        tuple[bytes, dict[str, Any]]: The GLB, and what it holds as
        :func:`write_web_model` reports it.
    """
    export = Export(adapter=None)
    steel = export.palette.of(None, True)
    plate_mesh = len(export.meshes)
    export.meshes.append(box_mesh((0.1, 0.05, 0.005), steel))
    member_mesh = len(export.meshes)
    export.meshes.append(box_mesh((0.5, 0.04, 0.04), steel))
    hole = [(55.0, 25.0, 1.0), (45.0, 25.0, 1.0)]
    outer = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0), (100.0, 50.0, 0.0), (0.0, 50.0, 0.0)]
    form = po.canonical(outer, [hole], True)
    key = po.plate_key(form, 5.0, "S235")
    export.plates[key] = Plate(key, form, 5.0, "S235", True, False, ["P-1"], ["PL5"])
    member = {"name": "Cut-List-Item2", "member": True, "mark": "M-1",
              "description": "SHS 40x40x3", "length": 500.0, "angles": [0.0, 0.0],
              "material": "S235"}  # fmt: skip
    member_key = export._member(member, "S235")
    root = export.node(Node(title))
    holder = export.node(Node(f"{title}-1"))
    export.nodes[root].children.append(holder)
    bodies = (
        ("Plate1", plate_mesh, "plate", key, None),
        ("Plate2", plate_mesh, "plate", key, matrix_of((0.0, 0.1, 0.005), ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)))),
        ("Member1", member_mesh, "member", member_key, matrix_of((0.0, 0.0, 0.1), ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))),
    )  # fmt: skip
    for name, mesh, kind, part_key, matrix in bodies:
        extras = {"component": f"{title}-1", "file": f"{title}.SLDPRT", "configuration": "Default",
                  "body": name, "kind": kind, "key": part_key}  # fmt: skip
        index = export.node(
            Node(name, mesh=mesh, matrix=matrix, extras={"opus": extras})
        )
        export.nodes[holder].children.append(index)
        if kind == "plate":
            export.plates[part_key].nodes.append(index)
        else:
            export.members[part_key]["nodes"].append(index)
    manifest = export.manifest(
        {"file": f"{title}.SLDPRT", "kind": "part", "configuration": "Default"}
    )
    data = glb_bytes(
        export.nodes,
        export.meshes,
        export.palette.materials,
        [root],
        {"opus": manifest},
    )
    summary = {
        "nodes": len(export.nodes),
        "meshes": len(export.meshes),
        "triangles": sum(len(mesh.positions) // 9 for mesh in export.meshes),
        "plates": len(manifest["plates"]),
        "plate_pieces": sum(len(p["nodes"]) for p in manifest["plates"]),
        "members": len(manifest["members"]),
        "member_pieces": sum(len(m["nodes"]) for m in manifest["members"]),
        "skipped": [],
        "seconds": 0.0,
    }
    return data, summary


def write_web_model(adapter: Any, model: Any, path: str) -> dict[str, Any]:
    """Write the web model of an open part or assembly to ``path`` (a .glb); return what it holds.

    Raises:
        ValueError: The document is no part or assembly, or shows no body.
    """
    started = time.perf_counter()
    model = _sw_type_info.flagged(model, "IModelDoc2")
    export = Export(adapter)
    kind = int(model.GetType())
    title = str(model.GetTitle())
    file = os.path.basename(
        str(adapter._attempt(lambda: model.GetPathName(), default="") or title)
    )
    configuration = str(
        adapter._attempt(
            lambda: model.ConfigurationManager.ActiveConfiguration.Name, default=""
        )
        or ""
    )
    root = export.node(Node(title))
    if kind == _ASSEMBLY:
        assembly = _sw_type_info.flagged(model, "IAssemblyDoc")
        adapter._attempt(lambda: assembly.ResolveAllLightweightComponents(False))
        math_utility = _sw_type_info.flagged(
            adapter.swApp.GetMathUtility(), "IMathUtility"
        )
        for raw in as_list(assembly.GetComponents(False)):
            component = _sw_type_info.flagged(raw, "IComponent2")
            if component.IsSuppressed() or component.Visible == 0:
                continue
            document = adapter._attempt(lambda c=component: c.GetModelDoc2())
            if document is not None:
                document = _sw_type_info.flagged(document, "IModelDoc2")
            if document is None or int(document.GetType()) != _PART:
                continue  # a sub-assembly's own parts come as components of their own
            bodies = as_list(adapter._attempt(lambda c=component: c.GetBodies2(_SOLID)))
            if not bodies:
                continue
            name = str(component.Name2)
            part_file = os.path.basename(str(component.GetPathName()))
            config = str(component.ReferencedConfiguration or "")
            part = export.part(document, bodies, config)
            colour = colour_values(
                adapter._attempt(
                    lambda c=component: c.GetMaterialPropertyValues2(
                        _THIS_CONFIGURATION, None
                    )
                )
            )
            counted = not (
                adapter._attempt(
                    lambda c=component: bool(c.ExcludeFromBOM), default=False
                )
                or adapter._attempt(
                    lambda c=component: bool(c.IsEnvelope()), default=False
                )
                or by_others(name, part_file)
            )
            placement = placement_of(math_utility, component.Transform2)
            holder = export.node(
                Node(name, matrix=matrix_of(placement.shift, placement.axes))
            )
            export.nodes[root].children.append(holder)
            export.occurrence(holder, name, part_file, config, part, colour, counted)
    elif kind == _PART:
        part_doc = _sw_type_info.flagged(model, "IPartDoc")
        bodies = as_list(adapter._attempt(lambda: part_doc.GetBodies2(_SOLID, True)))
        part = export.part(model, bodies, configuration)
        export.occurrence(
            root, title, file, configuration, part, None, not by_others(title, file)
        )
    else:
        raise ValueError(f"{title} is not a part or an assembly")
    triangles = sum(len(mesh.positions) // 9 for mesh in export.meshes)
    if triangles == 0:
        raise ValueError(f"{title} shows no solid body, so no file was written")
    source = {
        "file": file,
        "kind": "assembly" if kind == _ASSEMBLY else "part",
        "configuration": configuration,
    }
    manifest = export.manifest(source)
    data = glb_bytes(
        export.nodes,
        export.meshes,
        export.palette.materials,
        [root],
        {"opus": manifest},
    )
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    partial = f"{path}.partial"
    with open(partial, "wb") as handle:
        handle.write(data)
    os.replace(partial, path)
    return {
        "file_path": path,
        "size_bytes": len(data),
        "nodes": len(export.nodes),
        "meshes": len(export.meshes),
        "triangles": triangles,
        "plates": len(manifest["plates"]),
        "plate_pieces": sum(len(p["nodes"]) for p in manifest["plates"]),
        "members": len(manifest["members"]),
        "member_pieces": sum(len(m["nodes"]) for m in manifest["members"]),
        "skipped": manifest["skipped"],
        "seconds": round(time.perf_counter() - started, 2),
    }


class SolidWorksWebModelMixin:
    """``export_web_model``: the GLB a web page shows, picks in and nests from."""

    @staticmethod
    def _adapter(obj: Any) -> Any:
        """Return the runtime adapter object for dynamic attribute access."""
        return cast(Any, obj)

    async def export_web_model(
        self, params: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Write the active part's or assembly's web model.

        Args:
            params: ``file_path``, the .glb to write.

        Returns:
            AdapterResult[dict[str, Any]]: What the file holds (see :func:`write_web_model`).
        """
        adapter = self._adapter(self)
        if not adapter.currentModel:
            return AdapterResult(
                status=AdapterResultStatus.ERROR,
                error="No open document: open a part or assembly first",
            )
        path = str(params["file_path"])

        def run() -> dict[str, Any]:
            model = getattr(adapter.swApp, "ActiveDoc", None) or adapter.currentModel
            return write_web_model(adapter, model, path)

        return cast(
            AdapterResult[dict[str, Any]],
            adapter._handle_com_operation("export_web_model", run),
        )
