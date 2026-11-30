"""The mock adapter's GLB: a valid, empty glTF 2.0 binary."""

from __future__ import annotations

import json
import struct

from solidworks_mcp.adapters.mock_adapter import mock_glb


def test_the_mock_glb_is_a_glb_2_with_a_json_chunk() -> None:
    data = mock_glb()

    magic, version, length = struct.unpack("<4sII", data[:12])
    chunk_length, chunk_type = struct.unpack("<I4s", data[12:20])
    document = json.loads(data[20 : 20 + chunk_length])

    assert (magic, version, length) == (b"glTF", 2, len(data))
    assert chunk_type == b"JSON" and chunk_length % 4 == 0
    assert document["asset"]["version"] == "2.0"
    assert document["scenes"] == [{"nodes": []}]
