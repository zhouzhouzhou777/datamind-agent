"""用不同的工具清单检验动态发现、调用绑定和错误处理。"""

import json
import unittest
from unittest.mock import AsyncMock, call

from mcp.types import CallToolResult, ListToolsResult, PaginatedRequestParams, TextContent, Tool, ToolAnnotations

from datamind.agent.chat import run_tools
from datamind.mcp.client import McpStartupError, discover_tools
from datamind.tools.registry import REGISTRY, execute_tool, tool_definitions


def page(*names, cursor=None):
    return ListToolsResult(
        tools=[Tool(name=name, description=f"查询 {name}", inputSchema={"type": "object"}) for name in names],
        nextCursor=cursor,
    )


def content(text):
    return TextContent(type="text", text=text)


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_requires_both_known_csv_tool_and_read_only_hint(self):
        session = AsyncMock()
        listing = page("inspect_csv", "aggregate_csv", "other")
        listing.tools[0].annotations = ToolAnnotations(readOnlyHint=True)
        listing.tools[2].annotations = ToolAnnotations(readOnlyHint=True)
        session.list_tools.return_value = listing
        registry = await discover_tools(session)
        self.assertTrue(registry["inspect_csv"].retry_safe)
        self.assertFalse(registry["aggregate_csv"].retry_safe)
        self.assertFalse(registry["other"].retry_safe)

    async def test_new_tools_on_multiple_pages_keep_their_own_names(self):
        session = AsyncMock()
        session.list_tools.side_effect = [page("orders", cursor="next"), page("sales")]
        session.call_tool.side_effect = [
            CallToolResult(content=[content("文本副本")], structuredContent={"数量": 2}),
            CallToolResult(content=[content("销售额"), content("100")]),
        ]
        registry = await discover_tools(session)
        session.list_tools.assert_has_awaits([
            call(params=PaginatedRequestParams(cursor=None)),
            call(params=PaginatedRequestParams(cursor="next")),
        ])
        specs = [item["function"] for item in tool_definitions(registry)]
        self.assertEqual(specs[-2]["description"], "查询 orders")
        first = await execute_tool("orders", '{"id":1}', registry=registry)
        second = await execute_tool("sales", "{}", registry=registry)
        self.assertEqual(json.loads(first), {"数量": 2})
        self.assertEqual(second, "销售额\n100")
        session.call_tool.assert_has_awaits([call("orders", {"id": 1}), call("sales", {})])
        self.assertNotIn("orders", REGISTRY)

    async def test_bad_lists_never_replace_local_tools(self):
        for pages in (
            [page()], [page("calculate_sum")], [page("bad name")], [page("dup", "dup")],
            [page("a", cursor="same"), page("b", cursor="same")],
        ):
            session = AsyncMock()
            session.list_tools.side_effect = pages
            with self.subTest(pages=pages), self.assertRaises(McpStartupError):
                await discover_tools(session)
        self.assertEqual(await execute_tool("calculate_sum", '{"a":1,"b":2}'), "3")

    async def test_malformed_arguments_do_not_reach_the_server(self):
        session = AsyncMock()
        session.list_tools.return_value = page("orders")
        registry = await discover_tools(session)
        for arguments in ("{", "[]", "null", '{"v": NaN}', '{"v": 1e500}'):
            result = await execute_tool("orders", arguments, registry=registry)
            self.assertTrue(result.startswith("错误"))
        session.call_tool.assert_not_awaited()

    async def test_errors_are_isolated_from_other_results(self):
        session = AsyncMock()
        session.list_tools.return_value = page("orders")
        session.call_tool.side_effect = [
            CallToolResult(content=[content("private details")], isError=True),
            CallToolResult(content=[]),
            ConnectionError("private details"),
            CallToolResult(content=[content("成功")]),
        ]
        registry = await discover_tools(session)
        calls = [
            {"id": str(i), "function": {"name": "orders", "arguments": "{}"}}
            for i in range(4)
        ]
        results = await run_tools(calls, registry=registry)
        self.assertTrue(all(r["content"].startswith("错误") for r in results[:3]))
        self.assertNotIn("private details", str(results))
        self.assertEqual(results[3]["content"], "成功")
