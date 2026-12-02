"""A small binary glTF 2.0 (GLB) writer: meshes, nodes with matrices, PBR colours and extras.

SolidWorks' own glTF export merges a component's bodies into one mesh, so a
viewer can't pick or light up one plate of a weldment. This writer takes
the triangles SolidWorks tessellated for each face and writes one mesh per
body, shared by every component that shows that body, with whatever the
caller puts in each node's ``extras``.

Everything is little-endian, as glTF requires and Windows is: positions and
normals as float32, indices as uint16 or uint32, each buffer view aligned
to 4 bytes (glTF 2.0, section 3.6.2.4).

Example:
    >>> mesh = Mesh([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 1.0] * 3, 0)
    >>> data = glb_bytes([Node("tri", mesh=0)], [mesh], [Material("steel", (0.5, 0.5, 0.5, 1.0))], [0])
    >>> data[:4]
    b'glTF'
"""

from __future__ import annotations

import json
import struct
from array import array
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

_FLOAT = 5126
_USHORT = 5123
_UINT = 5125
_ARRAY_BUFFER = 34962
_ELEMENT_ARRAY_BUFFER = 34963


@dataclass
class Mesh:
    """Triangles of one body: 3 floats per corner, 9 per triangle, unindexed, as SolidWorks gives them.

    Attributes:
        positions: x, y, z of each triangle's corners (m).
        normals: The normal at each corner, the same count.
        material: Index of the mesh's material.
    """

    positions: Sequence[float]
    normals: Sequence[float]
    material: int


@dataclass
class Material:
    """A metallic-roughness material: its name, linear RGBA base colour, metal and roughness."""

    name: str
    color: tuple[float, float, float, float]
    metallic: float = 0.0
    roughness: float = 0.6


@dataclass
class Node:
    """A node: a name, a mesh or children, a column-major 4x4 matrix, and extras."""

    name: str
    mesh: int | None = None
    children: list[int] = field(default_factory=list)
    matrix: list[float] | None = None
    extras: dict[str, Any] | None = None


def _indexed(mesh: Mesh) -> tuple[array[float], array[float], array[int]]:
    """Shared corners merged: a corner is shared when its position and normal are the same floats."""
    positions = array("f")
    normals = array("f")
    indices = array("I")
    seen: dict[tuple[float, ...], int] = {}
    source_p = mesh.positions
    source_n = mesh.normals
    for corner in range(len(source_p) // 3):
        at = corner * 3
        key = (
            source_p[at],
            source_p[at + 1],
            source_p[at + 2],
            source_n[at],
            source_n[at + 1],
            source_n[at + 2],
        )
        index = seen.get(key)
        if index is None:
            index = len(seen)
            seen[key] = index
            positions.extend(key[:3])
            normals.extend(key[3:])
        indices.append(index)
    return positions, normals, indices


def glb_bytes(
    nodes: Sequence[Node],
    meshes: Sequence[Mesh],
    materials: Sequence[Material],
    roots: Sequence[int],
    extras: dict[str, Any] | None = None,
    generator: str = "solidworks-mcp",
) -> bytes:
    """The GLB file of a scene.

    Args:
        nodes: Every node; children refer to them by index.
        meshes: Every mesh; nodes refer to them by index.
        materials: Every material; meshes refer to them by index.
        roots: The scene's top nodes.
        extras: The scene's extras (the asset's own data).
        generator: Written as the asset's generator.

    Returns:
        bytes: The GLB: header, JSON chunk, BIN chunk.

    Raises:
        ValueError: A mesh has positions and normals of different counts, or
            a count that isn't whole triangles.
    """
    binary = bytearray()
    views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []

    def view(data: bytes, target: int) -> int:
        while len(binary) % 4:
            binary.append(0)
        views.append(
            {
                "buffer": 0,
                "byteOffset": len(binary),
                "byteLength": len(data),
                "target": target,
            }
        )
        binary.extend(data)
        return len(views) - 1

    gl_meshes: list[dict[str, Any]] = []
    for mesh in meshes:
        if len(mesh.positions) != len(mesh.normals) or len(mesh.positions) % 9:
            raise ValueError("a mesh needs 9 position and 9 normal values a triangle")
        positions, normals, indices = _indexed(mesh)
        count = len(positions) // 3
        xs, ys, zs = positions[0::3], positions[1::3], positions[2::3]
        accessors.append(
            {
                "bufferView": view(positions.tobytes(), _ARRAY_BUFFER),
                "componentType": _FLOAT,
                "count": count,
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)] if count else [0.0, 0.0, 0.0],
                "max": [max(xs), max(ys), max(zs)] if count else [0.0, 0.0, 0.0],
            }
        )
        position_accessor = len(accessors) - 1
        accessors.append(
            {
                "bufferView": view(normals.tobytes(), _ARRAY_BUFFER),
                "componentType": _FLOAT,
                "count": count,
                "type": "VEC3",
            }
        )
        normal_accessor = len(accessors) - 1
        small = count <= 0xFFFF
        packed = array("H", indices).tobytes() if small else indices.tobytes()
        accessors.append(
            {
                "bufferView": view(packed, _ELEMENT_ARRAY_BUFFER),
                "componentType": _USHORT if small else _UINT,
                "count": len(indices),
                "type": "SCALAR",
            }
        )
        gl_meshes.append(
            {
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": position_accessor,
                            "NORMAL": normal_accessor,
                        },
                        "indices": len(accessors) - 1,
                        "material": mesh.material,
                        "mode": 4,
                    }
                ]
            }
        )
    while len(binary) % 4:
        binary.append(0)

    gl_nodes: list[dict[str, Any]] = []
    for node in nodes:
        entry: dict[str, Any] = {"name": node.name}
        if node.mesh is not None:
            entry["mesh"] = node.mesh
        if node.children:
            entry["children"] = list(node.children)
        if node.matrix is not None:
            entry["matrix"] = [float(v) for v in node.matrix]
        if node.extras:
            entry["extras"] = node.extras
        gl_nodes.append(entry)

    gl_materials = []
    for material in materials:
        entry = {
            "name": material.name,
            "pbrMetallicRoughness": {
                "baseColorFactor": list(material.color),
                "metallicFactor": material.metallic,
                "roughnessFactor": material.roughness,
            },
            "doubleSided": False,
        }
        if material.color[3] < 1.0:
            entry["alphaMode"] = "BLEND"
        gl_materials.append(entry)

    document: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": generator},
        "scene": 0,
        "scenes": [{"nodes": list(roots), **({"extras": extras} if extras else {})}],
        "nodes": gl_nodes,
        "meshes": gl_meshes,
        "materials": gl_materials,
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }
    text = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + len(binary)
    return b"".join(
        [
            struct.pack("<III", 0x46546C67, 2, total),
            struct.pack("<II", len(text), 0x4E4F534A),
            text,
            struct.pack("<II", len(binary), 0x004E4942),
            bytes(binary),
        ]
    )


def matrix_of(origin: Sequence[float], axes: Sequence[Sequence[float]]) -> list[float]:
    """The column-major glTF matrix of a placement: where the x, y and z axes go, and the origin."""
    x_axis, y_axis, z_axis = axes
    return [
        *x_axis[:3],
        0.0,
        *y_axis[:3],
        0.0,
        *z_axis[:3],
        0.0,
        *origin[:3],
        1.0,
    ]
