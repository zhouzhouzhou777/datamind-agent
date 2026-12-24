"""通过模拟的 HTTP 响应验证命令行会话实际发出的请求。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

from datamind.config import ModelConfig
from datamind.conversation.messages import new_history
from datamind.demo.fake_stream import event, tool_delta
from main import main


def run_session(args, inputs, replies, *, output=None):
    requests = []

    async def respond(request):
        requests.append(json.loads(request.content))
        body = replies[len(requests) - 1] + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    client = AsyncOpenAI(api_key="offline", base_url="https://example.invalid", http_client=http)
    with (
        patch("sys.argv", ["main.py", *args]),
        patch("main.load_model_config", return_value=ModelConfig("offline", "deepseek-flash")),
        patch("main.create_client", return_value=client),
        patch("builtins.input", side_effect=[*inputs, "/exit"]),
        redirect_stdout(output if output is not None else StringIO()),
    ):
        main()
    return requests


class CsvSessionTests(unittest.TestCase):
    def test_memory_is_for_requests_only_and_clear_drops_it(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "sales.csv"
        args = {"column": "销售额（万元）", "operation": "sum", "filters": {"月份": "5月"}, "group_by": "城市"}
        replies = [
            tool_delta(0, json.dumps(args), "cities", name="aggregate_csv") + event({}, "tool_calls"),
            event({"content": "已统计。"}, "stop"),
            event({"content": "请确认。"}, "stop"),
            event({"content": "新问题。"}, "stop"),
        ]
        output = StringIO()
        requests = run_session(
            ["--csv", str(path)],
            ["统计5月", "/memory", "只看电脑呢？", "/history", "/clear", "/memory", "重新开始"],
            replies, output=output,
        )
        self.assertEqual(len(requests), 4)
        follow_up = requests[2]["messages"]
        self.assertEqual([m["role"] for m in follow_up], ["system", "user", "assistant", "user"])
        self.assertEqual(json.loads(follow_up[-1]["content"]), {
            "question": "只看电脑呢？", "previous_query": args,
        })
        self.assertNotIn("verified", json.dumps(follow_up))
        self.assertNotIn("share_percent", follow_up[-1]["content"])
        self.assertIn("上次查询条件", output.getvalue())
        self.assertIn("user: 只看电脑呢？", output.getvalue())
        self.assertIn("暂无可沿用的查询条件", output.getvalue())
        self.assertEqual(requests[-1]["messages"], [
            *new_history(csv_enabled=True), {"role": "user", "content": "重新开始"},
        ])

    def test_truncated_answer_does_not_commit_a_successful_tool_call(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "sales.csv"

        def query(month):
            args = {"column": "城市", "operation": "count", "filters": {"月份": month}}
            return tool_delta(0, json.dumps(args), "count", name="aggregate_csv") + event({}, "tool_calls")

        requests = run_session(["--csv", str(path)], ["查5月", "查4月", "继续"], [
            query("5月"), event({"content": "完成。"}, "stop"),
            query("4月"), event({"content": "中途截断。"}, "length"),
            event({"content": "继续。"}, "stop"),
        ])
        self.assertTrue(json.loads(requests[3]["messages"][-1]["content"])["verified"])
        messages = requests[4]["messages"]
        self.assertEqual(json.loads(messages[-1]["content"])["previous_query"]["filters"], {"月份": "5月"})
        self.assertNotIn("4月", json.dumps(messages, ensure_ascii=False))

    def test_clear_keeps_dataset_and_only_sends_requested_statistics(self):
        args = '{"column":"金额","operation":"sum","filters":{"城市":"上海"}}'
        replies = [
            tool_delta(0, "{}", "inspect", name="inspect_csv") + event({}, "tool_calls"),
            event({"content": "表格有三列。"}, "stop"),
            tool_delta(0, args, "sum", name="aggregate_csv") + event({}, "tool_calls"),
            event({"content": "统计完成。"}, "stop"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private-orders.csv"
            path.write_text(
                "城市,金额,备注\n上海,12,secret-A\n北京,99,secret-B\n上海,5,secret-C\n",
                encoding="utf-8",
            )
            requests = run_session(["--csv", str(path)], ["有哪些列？", "/clear", "上海金额合计？"], replies)

        self.assertEqual(len(requests), 4)
        for request in requests:
            tools = {tool["function"]["name"] for tool in request["tools"]}
            self.assertTrue({"inspect_csv", "aggregate_csv"} <= tools)
            payload = json.dumps(request)
            self.assertNotIn(path.name, payload)
            self.assertNotIn("secret-", payload)
        profile = json.loads(requests[1]["messages"][-1]["content"])
        self.assertEqual(profile["rows"], 3)
        self.assertEqual(requests[2]["messages"], [
            *new_history(csv_enabled=True),
            {"role": "user", "content": "上海金额合计？"},
        ])
        result = json.loads(requests[3]["messages"][-1]["content"])
        self.assertTrue(result["verified"])
        self.assertEqual(result["matched_rows"], 2)
        self.assertEqual(result["results"][0]["value"], 17)

    def test_plain_session_has_no_csv_tools(self):
        request, = run_session([], ["你好"], [event({"content": "你好"}, "stop")])
        tools = {tool["function"]["name"] for tool in request["tools"]}
        self.assertTrue({"inspect_csv", "aggregate_csv"}.isdisjoint(tools))

    def test_mcp_session_survives_clear_and_reuses_discovery(self):
        from datamind.mcp.client import discover_tools

        path = Path(__file__).resolve().parents[1] / "examples" / "sales.csv"
        replies = [
            tool_delta(0, "{}", "info", name="inspect_csv") + event({}, "tool_calls"),
            event({"content": "九条记录。"}, "stop"),
            tool_delta(0, '{"operation":"count","column":"城市"}', "num", name="aggregate_csv")
            + event({}, "tool_calls"),
            event({"content": "九条非空记录。"}, "stop"),
        ]
        with patch("datamind.mcp.client.discover_tools", wraps=discover_tools) as discover:
            requests = run_session(["--mcp-csv", str(path)], ["/tools", "多少行？", "/clear", "城市非空数？"], replies)
        discover.assert_awaited_once()
        self.assertEqual(len(requests), 4)
        self.assertNotIn(path.name, json.dumps(requests))
        self.assertEqual(len(requests[2]["messages"]), 2)
        self.assertEqual(json.loads(requests[1]["messages"][-1]["content"])["rows"], 9)
        self.assertEqual(json.loads(requests[3]["messages"][-1]["content"])["results"][0]["value"], 9)
