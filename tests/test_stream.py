"""用本地 SSE 数据测试真实 SDK 的流式解析，无需网络和 API 密钥。"""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import MAX_CALLS_PER_STEP, MAX_STEPS, stream_reply
from datamind.demo.fake_stream import event, tool_delta


class StreamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = [
            {"role": "system", "content": "请简短回答。"},
            {"role": "user", "content": "我在上海。"},
            {"role": "assistant", "content": "知道了。"},
            {"role": "user", "content": "我在哪？"},
        ]

    async def read_stream(self, *bodies, **options):
        """为每次模型请求依次返回一份模拟响应，保留请求以便检查。"""
        self.requests = []

        async def respond(request):
            self.requests.append(json.loads(request.content))
            body = bodies[len(self.requests) - 1]
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, content=body
            )

        async with AsyncOpenAI(
            api_key="test-only",
            base_url="https://example.invalid/v1",
            max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            stream = stream_reply(client, "test-model", self.history, **options)
            return [text async for text in stream]

    async def test_sends_history_and_yields_only_text(self):
        body = (
            event({"role": "assistant"})
            + event({"content": ""})
            + event({"content": "上"})
            + event({"content": "海。"})
            + event({}, "stop")
            + 'data: {"choices": []}\n\n'
            + "data: [DONE]\n\n"
        )
        expected = [message.copy() for message in self.history]
        parts = await self.read_stream(body)
        self.assertEqual(self.requests[0]["messages"], expected)
        self.assertIs(self.requests[0]["stream"], True)
        self.assertEqual(self.requests[0]["model"], "test-model")
        self.assertEqual(parts, ["上", "海。"])
        self.assertEqual("".join(parts), "上海。")

    async def test_length_limit_is_not_success(self):
        body = event({"content": "上"}) + event({}, "length") + "data: [DONE]\n\n"
        with self.assertRaises(RuntimeError):
            await self.read_stream(body)

    async def test_final_only_separates_tool_preface_and_keeps_normal_streaming(self):
        intro = "我会先检查数据，再计算。"
        first = (
            event({"content": intro})
            + tool_delta(0, '{"a":1,"b":2}', "add")
            + event({}, "tool_calls") + "data: [DONE]\n\n"
        )
        final = event({"content": '{"sum":'}) + event({"content": "3}"}, "stop") + "data: [DONE]\n\n"
        self.assertEqual(await self.read_stream(first, final), [intro, "\n", '{"sum":', "3}"])
        self.assertEqual(await self.read_stream(first, final, final_only=True), ['{"sum":3}'])
        self.assertEqual(self.requests[1]["messages"][-2]["content"], intro)

    async def test_missing_finish_reason_is_not_success(self):
        with self.assertRaises(RuntimeError):
            await self.read_stream(event({"content": "上"}))

    async def test_interleaved_tool_arguments_and_results(self):
        self.history = [{"role": "user", "content": "分别算 10+20 和 3+4。"}]
        # 第二次调用先传完。若按到达顺序拼接，两个算式就会串在一起。
        first = (
            tool_delta(0, '{"a":10,', "call_A")
            + tool_delta(1, '{"a":3,', "call_B")
            + tool_delta(1, '"b":4}')
            + tool_delta(0, '"b":20}')
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
        )
        second = (
            event({"content": "30 和 "})
            + event({"content": "7。"})
            + event({}, "stop")
            + "data: [DONE]\n\n"
        )
        self.assertEqual("".join(await self.read_stream(first, second)), "30 和 7。")
        self.assertEqual(len(self.requests), 2)

        messages = self.requests[1]["messages"]
        self.assertEqual(messages[0], self.history[0])
        assistant, result_a, result_b = messages[1:]
        self.assertEqual(assistant["role"], "assistant")
        calls = assistant["tool_calls"]
        self.assertEqual([call["id"] for call in calls], ["call_A", "call_B"])
        for call, args in zip(calls, [{"a": 10, "b": 20}, {"a": 3, "b": 4}], strict=True):
            self.assertEqual(call["function"]["name"], "calculate_sum")
            self.assertEqual(json.loads(call["function"]["arguments"]), args)

        expected = [(result_a, "call_A", "30"), (result_b, "call_B", "7")]
        for result, call_id, value in expected:
            self.assertEqual(result["role"], "tool")
            self.assertEqual(result["tool_call_id"], call_id)
            self.assertEqual(result["content"], value)

    async def run_tool_pair(self, execute):
        """模拟一次请求中的两个调用，读取下一次请求携带的工具结果。"""
        self.history = [{"role": "user", "content": "分别算 10+20 和 3+4。"}]
        first = (
            tool_delta(0, '{"a":10,"b":20}', "call_A")
            + tool_delta(1, '{"a":3,"b":4}', "call_B")
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
        )
        second = event({"content": "完成"}, "stop") + "data: [DONE]\n\n"
        with patch("datamind.agent.chat.execute_tool", new=execute):
            parts = await asyncio.wait_for(self.read_stream(first, second), timeout=3)
        self.assertEqual(parts, ["完成"])
        results = self.requests[1]["messages"][-2:]
        self.assertEqual([item["tool_call_id"] for item in results], ["call_A", "call_B"])
        return [item["content"] for item in results]

    async def test_concurrent_tools_keep_ids_when_second_finishes_first(self):
        # B 等 A 启动，A 等 B 完成。串行执行会超时，无需按耗时猜测并发。
        a_started = asyncio.Event()
        b_done = asyncio.Event()

        async def execute(name, arguments, *, registry):
            if json.loads(arguments)["a"] == 10:
                a_started.set()
                await b_done.wait()
                return "30"
            await a_started.wait()
            b_done.set()
            return "7"

        self.assertEqual(await self.run_tool_pair(execute), ["30", "7"])

    async def test_one_tool_exception_preserves_other_result(self):
        async def execute(name, arguments, *, registry):
            if json.loads(arguments)["a"] == 10:
                raise RuntimeError("模拟工具故障")
            return "7"

        failed, success = await self.run_tool_pair(execute)
        self.assertIn("错误", failed)
        self.assertEqual(success, "7")

    async def test_repeated_arguments_stop_even_with_new_id_and_key_order(self):
        self.history = [{"role": "user", "content": "10+20 等于多少？"}]
        end = event({}, "tool_calls") + "data: [DONE]\n\n"
        first = tool_delta(0, '{"a":10,"b":20}', "call_A") + end
        second = tool_delta(0, '{"b":20, "a":10}', "call_B") + end
        with self.assertRaises(RuntimeError):
            await self.read_stream(first, second)
        self.assertEqual(len(self.requests), 2)

    async def test_different_arguments_still_hit_step_limit(self):
        repeated = [
            tool_delta(0, json.dumps({"a": 10, "b": i}), f"call_{i}")
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
            for i in range(MAX_STEPS)
        ]
        with self.assertRaises(RuntimeError):
            await self.read_stream(*repeated)
        self.assertEqual(len(self.requests), MAX_STEPS)

    async def test_last_step_can_still_finish(self):
        bodies = [
            tool_delta(0, json.dumps({"a": 10, "b": i}), f"call_{i}")
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
            for i in range(MAX_STEPS - 1)
        ]
        bodies.append(event({"content": "完成"}, "stop") + "data: [DONE]\n\n")
        self.assertEqual(await self.read_stream(*bodies), ["完成"])

    async def test_invalid_batch_does_not_trigger_second_request(self):
        end = event({}, "tool_calls") + "data: [DONE]\n\n"
        invalid = {
            "empty": "",
            "duplicate_id": tool_delta(0, "{}", "same") + tool_delta(1, "{}", "same"),
            "too_many": "".join(
                tool_delta(i, "{}", f"id_{i}") for i in range(MAX_CALLS_PER_STEP + 1)
            ),
        }
        for case, body in invalid.items():
            with self.subTest(case=case), self.assertRaises(RuntimeError):
                await self.read_stream(body + end)
            self.assertEqual(len(self.requests), 1)

    async def test_model_can_correct_invalid_arguments(self):
        end = event({}, "tool_calls") + "data: [DONE]\n\n"
        first = tool_delta(0, '{"a":1}', "missing") + end
        second = tool_delta(0, '{"a":1,"b":2}', "fixed") + end
        final = event({"content": "3"}, "stop") + "data: [DONE]\n\n"
        self.assertEqual(await self.read_stream(first, second, final), ["3"])
        self.assertIn("错误", self.requests[1]["messages"][-1]["content"])
        self.assertEqual(self.requests[2]["messages"][-1]["content"], "3")
