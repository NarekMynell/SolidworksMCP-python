"""The base adapter's connection check: nothing stops a tool."""

from __future__ import annotations

import pytest

from .test_base_part_features import _bare


@pytest.mark.asyncio
async def test_the_base_adapter_has_no_connection_problem() -> None:
    assert await _bare().connection_problem() is None
