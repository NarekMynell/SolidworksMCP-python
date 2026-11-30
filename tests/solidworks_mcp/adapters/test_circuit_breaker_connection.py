"""The circuit breaker passes the connection check through, and counts nothing for it."""

from __future__ import annotations

import pytest

from solidworks_mcp.adapters.circuit_breaker import CircuitBreakerAdapter
from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter


class _Unreachable(MockSolidWorksAdapter):
    async def connection_problem(self) -> str | None:
        return "SolidWorks 9 is gone (SOLIDWORKS_MCP_PID=9)"


@pytest.mark.asyncio
async def test_the_wrapped_adapters_problem_comes_through() -> None:
    breaker = CircuitBreakerAdapter(adapter=_Unreachable({}), failure_threshold=1)

    for _ in range(3):
        assert (
            await breaker.connection_problem()
            == "SolidWorks 9 is gone (SOLIDWORKS_MCP_PID=9)"
        )

    assert breaker.failure_count == 0
    assert (
        await CircuitBreakerAdapter(
            adapter=MockSolidWorksAdapter({})
        ).connection_problem()
        is None
    )
