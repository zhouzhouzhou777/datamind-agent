"""本次重构的回归测试：月份不依赖列名、错误码单一来源、MCP 断线可重试、防循环。"""

import json
import unittest
from unittest.mock import AsyncMock

import anyio
from mcp import McpError
from mcp.types import CONNECTION_CLOSED, CallToolResult, ErrorData, ListToolsResult, TextContent, Tool, ToolAnnotations

from datamind.agent.chat import run_tools
from datamind.agent.reflection import Issue, months_in, question_context, review
from datamind.conversation.memory import ToolStep, TurnMemory
from datamind.mcp.client import call_mcp, discover_tools
from datamind.tools.csv_analysis import CsvError
from datamind.tools.errors import CSV_ERROR_MESSAGES, ToolConnectionError, error_code, is_error, tool_error


def record(args, result):
    return ToolStep(1, "call", "aggregate_csv", json.dumps(args), result)


def total(column="销售额", filters=None, value=100):
    args = {"column": column, "operation": "sum", "filters": filters or {}}
    result = {"column": column, "operation": "sum", "group_by": None, "matched_rows": 1,
              "missing_rows": 0, "results": [{"group": None, "value": value, "valid_rows": 1}],
              "verified": True}
    return record(args, json.dumps(result, ensure_ascii=False))


class MonthTests(unittest.TestCase):
    def test_month_formats_are_normalized(self):
        self.assertEqual(months_in("05月销售额"), {5})
        self.assertEqual(months_in("2026年5月"), {5})
        self.assertEqual(months_in("2026-05"), {5})
        self.assertEqual(months_in("2026/5/01"), {5})
        self.assertEqual(months_in("12个月"), set())
        self.assertEqual(question_context("05月销售额")[1], 5)

    def test_month_column_name_does_not_matter(self):
        for filters in ({"月份": "5月"}, {"month": "2026-05"}, {"统计月份": "05月"}):
            with self.subTest(filters=filters):
                turn = TurnMemory([total(filters=filters)])
                self.assertIsNone(review("5月销售额合计？", '{"value":100}', turn))
        wrong = TurnMemory([total(filters={"month": "2026-04"})])
        self.assertEqual(review("5月销售额合计？", '{"value":100}', wrong), Issue.MONTH)

    def test_follow_up_inherits_month_from_any_column(self):
        context = json.dumps({"previous_query": {"filters": {"month": "2026-05"}}, "question": "只看电脑呢？"})
        self.assertEqual(question_context(context)[1], 5)


class ErrorCodeTests(unittest.TestCase):
    def test_csv_errors_and_recognition_share_one_source(self):
        for code in CSV_ERROR_MESSAGES:
            exc = CsvError.known(code)
            self.assertEqual(exc.code, code)
            self.assertEqual(error_code(tool_error(str(exc))), code)
        self.assertIsNone(error_code(tool_error("工具执行超时。")))
        self.assertIsNone(error_code('{"ok": true}'))
        self.assertTrue(is_error(tool_error("x")))
        self.assertEqual(tool_error(tool_error("x")), "错误：x")


def mcp_registry_session(side_effect):
    session = AsyncMock()
    listing = ListToolsResult(tools=[Tool(
        name="inspect_csv", description="查看", inputSchema={"type": "object"},
        annotations=ToolAnnotations(readOnlyHint=True),
    )])
    session.list_tools.return_value = listing
    session.call_tool.side_effect = side_effect
    return session


class McpRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_errors_become_connection_errors(self):
        for exc in (anyio.ClosedResourceError(), anyio.BrokenResourceError(),
                    McpError(ErrorData(code=CONNECTION_CLOSED, message="Connection closed"))):
            session = AsyncMock()
            session.call_tool.side_effect = exc
            with self.subTest(exc=type(exc).__name__), self.assertRaises(ToolConnectionError):
                await call_mcp(session, "inspect_csv", {})

    async def test_read_only_tool_retries_after_disconnect(self):
        ok = CallToolResult(content=[TextContent(type="text", text="成功")])
        session = mcp_registry_session([anyio.ClosedResourceError(), ok])
        registry = await discover_tools(session)
        calls = [{"id": "1", "function": {"name": "inspect_csv", "arguments": "{}"}}]
        results = await run_tools(calls, registry=registry)
        self.assertEqual(results[0]["content"], "成功")
        self.assertEqual(session.call_tool.await_count, 2)


if __name__ == "__main__":
    unittest.main()
