"""用可控的异步工具验证重试边界、并发调度和轨迹内容。"""

import asyncio
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import AsyncMock, patch

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import run_tools
from datamind.agent.trace import Trace
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.registry import RemoteTool
from examples.evaluate import CASES, evaluate_sales, grade
from main import main


def call(name):
    return {"id": f"secret-id-{name}", "function": {"name": name, "arguments": '{"data":"secret-input"}'}}


def remote(func, safe=True):
    return RemoteTool("测试", {"type": "object"}, func, retry_safe=safe)


class TraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_releases_slot_and_keeps_one_result_per_call(self):
        trace = Trace()
        query = AsyncMock(side_effect=[ConnectionError("secret-exception"), "secret-result"])
        total = AsyncMock(return_value="120")
        registry = {"query": remote(query), "total": remote(total)}
        messages = await run_tools(
            [call("query"), call("total")], registry=registry, trace=trace, max_concurrency=1,
        )
        self.assertEqual([m["tool_call_id"] for m in messages], ["secret-id-query", "secret-id-total"])
        self.assertEqual([m["content"] for m in messages], ["secret-result", "120"])
        self.assertEqual([(e.slot, e.attempt) for e in trace.events], [(1, 1), (2, 1), (1, 2)])
        self.assertEqual(trace.retries, 1)
        self.assertTrue(all(e.elapsed_ms >= 0 for e in trace.events))
        self.assertNotIn("secret", repr(trace.events))
        self.assertIn("连接异常，待重试", trace.render())

    async def test_timeout_has_only_one_retry(self):
        async def slow(_):
            await asyncio.Event().wait()

        trace = Trace()
        result, = await run_tools(
            [call("read")], registry={"read": remote(slow)}, timeout=0.02, trace=trace,
        )
        self.assertIn("超时", result["content"])
        self.assertEqual([e.status for e in trace.events], ["超时，待重试", "超时"])

    async def test_no_retry_for_ambiguous_side_effects_or_invalid_input(self):
        for safe, outcome in [
            (False, ConnectionError()), (True, "错误：缺少列名"), (True, RuntimeError()),
        ]:
            action = AsyncMock(side_effect=[outcome])
            trace = Trace()
            result, = await run_tools([call("tool")], registry={"tool": remote(action, safe)}, trace=trace)
            self.assertTrue(result["content"].startswith("错误"))
            action.assert_awaited_once()
            self.assertEqual(trace.retries, 0)

    async def test_cancellation_cannot_trigger_a_second_attempt(self):
        started = asyncio.Event()

        async def slow(_):
            started.set()
            await asyncio.Event().wait()

        trace = Trace()
        task = asyncio.create_task(run_tools([call("read")], registry={"read": remote(slow)}, trace=trace))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual([e.status for e in trace.events], ["取消"])

    async def test_unknown_tool_name_is_not_logged(self):
        trace = Trace()
        await run_tools([call("secret-name")], trace=trace)
        self.assertNotIn("secret", trace.render())

    def test_offline_replay_checks_follow_up_and_fault_recovery(self):
        output = StringIO()
        with (
            patch("sys.argv", ["main.py", "--eval"]),
            patch("main.load_model_config") as load_env,
            redirect_stdout(output),
        ):
            main()
        load_env.assert_not_called()
        self.assertNotIn("我会先检查", output.getvalue())
        self.assertIn("通过 2/2", output.getvalue())
        self.assertIn("工具重试 1 次", output.getvalue())
        self.assertIn("41.67", output.getvalue())

    async def test_two_turn_budget_stops_at_eight_requests(self):
        requests = []

        def respond(request):
            messages = json.loads(request.content)["messages"]
            requests.append(messages)
            number = len(requests)
            if number == 4:
                body = event({"content": json.dumps(CASES[0][1])}, "stop")
            else:
                # 每次换一个条件：同一轮内重复出现过的调用会被防循环检测提前拦下。
                city = "上海" if number % 2 else "北京"
                args = {"column": "城市", "operation": "count", "filters": {"城市": city},
                        "group_by": None if number < 3 else "城市"}
                if number > 4:
                    args["filters"]["城市"] += str(number)
                body = tool_delta(0, json.dumps(args), str(number), name="aggregate_csv")
                body += event({}, "tool_calls")
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, content=body + "data: [DONE]\n\n",
            )

        async with AsyncOpenAI(
            api_key="offline", base_url="https://example.invalid", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            with redirect_stdout(StringIO()):
                self.assertFalse(await evaluate_sales(client, "offline"))
        self.assertEqual(len(requests), 8)
        self.assertEqual([msg["role"] for msg in requests[4]], ["system", "user", "assistant", "user"])

    def test_grading_requires_real_tool_success_and_correct_numbers(self):
        _, expected = CASES[0]
        trace = Trace()
        self.assertNotEqual(grade(json.dumps(expected), expected, trace), "通过")
        with trace.track(1, slot=1, tool="aggregate_csv") as event:
            event.status = "成功"
        for answer in ("", "[]", json.dumps(dict(expected, total=240)), json.dumps(dict(expected, share="50"))):
            self.assertNotEqual(grade(answer, expected, trace), "通过")
        self.assertEqual(grade(json.dumps(expected), expected, trace), "通过")
