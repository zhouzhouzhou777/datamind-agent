"""真实 stdio 子进程和本地工具共用一次会话，测试无需模型密钥。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from datamind.agent.chat import run_tools
from datamind.mcp.client import open_csv_mcp
from datamind.tools.registry import REGISTRY, execute_tool, tool_definitions
from examples.demo_csv import demo


def call(call_id, name, **args):
    return {"id": call_id, "function": {"name": name, "arguments": json.dumps(args)}}


class McpIntegrationTests(unittest.IsolatedAsyncioTestCase):
    # 禁止主进程直接执行 CSV 统计，确保请求实际经过 MCP。
    @patch("datamind.tools.csv_analysis.CsvDataset.aggregate_csv", side_effect=AssertionError)
    async def test_discovery_and_mixed_calls_use_the_server_snapshot(self, local_csv):
        original = REGISTRY.copy()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "临时 订单.csv"
        path.write_text("地区,金额\n上海,11\n北京,3\n上海,6\n", encoding="utf-8")
        async with open_csv_mcp(path) as registry:
            self.assertEqual(REGISTRY, original)
            tools = {t["function"]["name"]: t["function"] for t in tool_definitions(registry)}
            self.assertEqual(set(tools), {*original, "inspect_csv", "aggregate_csv"})
            self.assertNotIn(path.name, json.dumps(tools, ensure_ascii=False))
            schema = tools["aggregate_csv"]["parameters"]
            self.assertEqual(set(schema["required"]), {"column", "operation"})
            self.assertFalse(schema["additionalProperties"])
            self.assertNotIn("path", schema["properties"])

            path.write_text("地区,金额\n上海,999\n", encoding="utf-8")
            calls = [
                call("schema", "inspect_csv"),
                call("local", "calculate_sum", a=2, b=6),
                call("remote", "aggregate_csv", column="金额", operation="sum", filters={"地区": "上海"}),
            ]
            messages = await run_tools(calls, registry=registry)
            self.assertEqual([m["tool_call_id"] for m in messages], ["schema", "local", "remote"])
            self.assertEqual(json.loads(messages[0]["content"])["rows"], 3)
            self.assertEqual(messages[1]["content"], "8")
            result = json.loads(messages[2]["content"])
            self.assertTrue(result["verified"])
            self.assertEqual(result["results"][0]["value"], 17)

            for name, args in [
                ("inspect_csv", {"path": "other.csv"}),
                ("aggregate_csv", {"column": "金额", "operation": "sum", "path": "other.csv"}),
                ("aggregate_csv", {"column": "不存在", "operation": "sum"}),
            ]:
                response = await execute_tool(name, json.dumps(args), registry=registry)
                self.assertTrue(response.startswith("错误"))
                self.assertNotIn("other.csv", response)
        local_csv.assert_not_called()
        self.assertEqual(REGISTRY, original)

    async def test_mock_model_calls_real_mcp_tools(self):
        output = StringIO()
        with redirect_stdout(output):
            await demo(use_mcp=True)
        for fact in ("inspect_csv", "aggregate_csv", "120 万元", "北京 60 万元", "50%"):
            self.assertIn(fact, output.getvalue())
