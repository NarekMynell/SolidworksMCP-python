"""glb_writer: a GLB 2.0 laid out as the spec says, read back chunk by chunk."""

from __future__ import annotations

import json
import struct
from typing import Any

import pytest

from solidworks_mcp.adapters.solidworks.glb_writer import (
    Material,
    Mesh,
    Node,
    glb_bytes,
    matrix_of,
)

GREY = Material("steel", (0.5, 0.5, 0.5, 1.0), 0.8, 0.4)


def _read(data: bytes) -> tuple[dict[str, Any], bytes]:
    magic, version, length = struct.unpack("<4sII", data[:12])
    assert (magic, version, length) == (b"glTF", 2, len(data))
    json_length, json_kind = struct.unpack("<I4s", data[12:20])
    assert json_kind == b"JSON" and json_length % 4 == 0
    document = json.loads(data[20 : 20 + json_length])
    at = 20 + json_length
    bin_length, bin_kind = struct.unpack("<I4s", data[at : at + 8])
    assert bin_kind == b"BIN\x00" and bin_length % 4 == 0
    assert at + 8 + bin_length == len(data)
    return document, data[at + 8 :]


def _square() -> Mesh:
    """Two triangles sharing an edge, normals all +z: four corners once merged."""
    a, b, c, d = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)
    positions = [*a, *b, *c, *a, *c, *d]
    return Mesh(positions, [0.0, 0.0, 1.0] * 6, 0)


def test_a_square_is_written_with_shared_corners_and_its_box() -> None:
    document, binary = _read(glb_bytes([Node("sq", mesh=0)], [_square()], [GREY], [0]))
    primitive = document["meshes"][0]["primitives"][0]
    position = document["accessors"][primitive["attributes"]["POSITION"]]
    indices = document["accessors"][primitive["indices"]]
    assert position["count"] == 4 and indices["count"] == 6
    assert position["min"] == [0.0, 0.0, 0.0] and position["max"] == [1.0, 1.0, 0.0]
    assert indices["componentType"] == 5123  # unsigned short
    view = document["bufferViews"][indices["bufferView"]]
    assert list(struct.unpack_from("<6H", binary, view["byteOffset"])) == [
        0,
        1,
        2,
        0,
        2,
        3,
    ]
    assert all(v["byteOffset"] % 4 == 0 for v in document["bufferViews"])
    assert document["buffers"][0]["byteLength"] == len(binary)
    assert primitive["mode"] == 4 and primitive["material"] == 0


def test_corners_with_other_normals_stay_apart() -> None:
    mesh = _square()
    normals = list(mesh.normals)
    normals[9:12] = [0.0, 1.0, 0.0]  # the second triangle's first corner
    document, _ = _read(
        glb_bytes([Node("sq", mesh=0)], [Mesh(mesh.positions, normals, 0)], [GREY], [0])
    )
    assert document["accessors"][0]["count"] == 5


def test_large_meshes_take_32_bit_indices() -> None:
    triangles = 22_000  # 66 000 distinct corners: more than 16 bits count
    positions = [float(i) for i in range(triangles * 9)]
    document, _ = _read(
        glb_bytes(
            [Node("big", mesh=0)],
            [Mesh(positions, [0.0, 0.0, 1.0] * (triangles * 3), 0)],
            [GREY],
            [0],
        )
    )
    assert document["accessors"][2]["componentType"] == 5125


def test_nodes_carry_matrices_children_and_extras_and_the_scene_its_extras() -> None:
    nodes = [
        Node("root", children=[1]),
        Node("part", mesh=0, matrix=matrix_of((1.0, 2.0, 3.0), ((0.0, 1.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0))), extras={"opus": {"key": "p:1"}}),
    ]  # fmt: skip
    document, _ = _read(
        glb_bytes(nodes, [_square()], [GREY], [0], {"opus": {"version": 1}})
    )
    assert document["scenes"][0] == {"nodes": [0], "extras": {"opus": {"version": 1}}}
    assert document["nodes"][0] == {"name": "root", "children": [1]}
    assert document["nodes"][1]["matrix"] == [
        0.0,
        1.0,
        0.0,
        0.0,
        -1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        1.0,
        2.0,
        3.0,
        1.0,
    ]
    assert document["nodes"][1]["extras"] == {"opus": {"key": "p:1"}}


def test_a_see_through_material_blends() -> None:
    glass = Material("glass", (0.2, 0.3, 0.4, 0.5))
    document, _ = _read(glb_bytes([Node("g", mesh=0)], [_square()], [glass], [0]))
    material = document["materials"][0]
    assert material["alphaMode"] == "BLEND"
    assert material["pbrMetallicRoughness"]["baseColorFactor"] == [0.2, 0.3, 0.4, 0.5]


def test_a_mesh_that_is_not_whole_triangles_is_refused() -> None:
    with pytest.raises(ValueError, match="9 position"):
        glb_bytes([Node("bad", mesh=0)], [Mesh([0.0] * 6, [0.0] * 6, 0)], [GREY], [0])
