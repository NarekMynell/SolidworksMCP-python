"""register_tools: every tool that needs SolidWorks running asks the adapter first."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest
from fastmcp import FastMCP

from solidworks_mcp.adapters.mock_adapter import MockSolidWorksAdapter
from solidworks_mcp.tools import register_tools

_MISSING = (
    "No SolidWorks with process id 9 can be reached (SOLIDWORKS_MCP_PID=9): no "
    "process 9 is running."
)


class _Unreachable(MockSolidWorksAdapter):
    """A mock adapter whose binding can't reach its SolidWorks."""

    asked = 0

    async def connection_problem(self) -> str | None:
        type(self).asked += 1
        return _MISSING


@pytest.mark.asyncio
async def test_a_tool_that_needs_solidworks_returns_the_adapters_problem() -> None:
    mcp = FastMCP("gated")
    adapter = _Unreachable({})
    await adapter.connect()
    await register_tools(mcp, adapter, {})

    model = await mcp.call_tool("get_model_info", {})
    vba = await mcp.call_tool(
        "generate_vba_code", {"input_data": {"operation_description": "extrude"}}
    )

    assert model.structured_content["error_type"] == "solidworks_instance_missing"
    assert model.structured_content["message"] == _MISSING
    assert vba.structured_content["status"] == "success"  # needs no SolidWorks
    assert _Unreachable.asked == 1


@pytest.mark.asyncio
async def test_an_adapter_without_a_coroutine_check_gates_nothing() -> None:
    mcp = FastMCP("ungated")
    adapter: Any = MockSolidWorksAdapter({})
    await adapter.connect()
    adapter.connection_problem = Mock(return_value=_MISSING)  # not a coroutine

    count = await register_tools(mcp, adapter, {})
    model = await mcp.call_tool("get_model_info", {})

    assert count == len(await mcp.list_tools())
    assert model.structured_content.get("message") != _MISSING  # the tool ran
    adapter.connection_problem.assert_not_called()
