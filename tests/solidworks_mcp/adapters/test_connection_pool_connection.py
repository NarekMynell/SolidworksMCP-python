"""The connection pool asks each pooled adapter once for its connection problem."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.connection_pool import ConnectionPoolAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


class _Counted(MockSolidWorksAdapter):
    def __init__(self, problem: str | None) -> None:
        super().__init__({})
        self.problem = problem
        self.asked = 0

    async def connection_problem(self) -> str | None:
        self.asked += 1
        return self.problem


@pytest.mark.asyncio
async def test_the_first_pooled_problem_comes_through_each_adapter_asked_once() -> None:
    shared = _Counted("SolidWorks 9 is gone (SOLIDWORKS_MCP_PID=9)")
    pool = ConnectionPoolAdapter(adapter_factory=lambda: shared, max_size=3)
    await pool.connect()
    try:
        problem = await pool.connection_problem()
    finally:
        await pool.disconnect()

    assert problem == "SolidWorks 9 is gone (SOLIDWORKS_MCP_PID=9)"
    assert shared.asked == 1  # three slots, one adapter


@pytest.mark.asyncio
async def test_a_healthy_or_empty_pool_has_no_problem() -> None:
    healthy = ConnectionPoolAdapter(adapter_factory=lambda: _Counted(None), max_size=2)
    await healthy.connect()
    try:
        assert await healthy.connection_problem() is None
    finally:
        await healthy.disconnect()

    assert (
        await ConnectionPoolAdapter(
            adapter_factory=lambda: _Counted("x")
        ).connection_problem()
        is None
    )
