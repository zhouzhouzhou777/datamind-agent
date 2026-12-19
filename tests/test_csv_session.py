"""通过模拟的 HTTP 响应验证命令行会话实际发出的请求。"""

import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

from datamind.messages import new_history
from examples.demo_tools import event, tool_delta
from main import main


def run_session(args, inputs, replies):
    requests = []

    async def respond(request):
        requests.append(json.loads(request.content))
        body = replies[len(requests) - 1] + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    client = AsyncOpenAI(api_key="offline", base_url="https://example.invalid", http_client=http)
    with (
        patch("sys.argv", ["main.py", *args]),
        patch("main.load_dotenv"),
        patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline"}),
        patch("main.AsyncOpenAI", return_value=client),
        patch("builtins.input", side_effect=[*inputs, "/exit"]),
        redirect_stdout(StringIO()),
    ):
        main()
    return requests


class CsvSessionTests(unittest.TestCase):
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
