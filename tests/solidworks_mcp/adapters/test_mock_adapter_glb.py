"""The mock adapter's GLB: a valid glTF 2.0 binary holding one triangle."""

from __future__ import annotations

import json
import struct

import pytest

from solidworks_mcp.adapters.mock_adapter import mock_glb


def test_the_mock_glb_is_a_glb_2_with_one_triangle() -> None:
    data = mock_glb()

    magic, version, length = struct.unpack("<4sII", data[:12])
    chunk_length, chunk_type = struct.unpack("<I4s", data[12:20])
    document = json.loads(data[20 : 20 + chunk_length])
    bin_length, bin_type = struct.unpack(
        "<I4s", data[20 + chunk_length : 28 + chunk_length]
    )
    corners = struct.unpack("<9f", data[28 + chunk_length :])

    assert (magic, version, length) == (b"glTF", 2, len(data))
    assert chunk_type == b"JSON" and chunk_length % 4 == 0
    assert (bin_type, bin_length) == (b"BIN\x00", 36)
    assert document["asset"]["version"] == "2.0"
    assert document["scenes"] == [{"nodes": [0]}]
    assert document["meshes"] == [
        {"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]}
    ]
    assert document["accessors"][0]["count"] == 3
    assert document["buffers"] == [{"byteLength": 36}]
    assert max(corners) == pytest.approx(0.01)  # 10 mm, a float32 in metres
    assert min(corners) == 0.0
