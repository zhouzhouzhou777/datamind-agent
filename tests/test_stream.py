"""用本地 SSE 数据测试真实 SDK 的流式解析，无需网络和 API 密钥。"""

import json
import unittest

import httpx
from openai import OpenAI

from datamind.chat import MAX_CALLS_PER_STEP, MAX_STEPS, stream_reply
from examples.demo_tools import event, tool_delta


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.history = [
            {"role": "system", "content": "请简短回答。"},
            {"role": "user", "content": "我在上海。"},
            {"role": "assistant", "content": "知道了。"},
            {"role": "user", "content": "我在哪？"},
        ]

    def read_stream(self, *bodies):
        """为每次模型请求依次返回一份模拟响应，保留请求以便检查。"""
        self.requests = []

        def respond(request):
            self.requests.append(json.loads(request.content))
            body = bodies[len(self.requests) - 1]
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, content=body
            )

        with OpenAI(
            api_key="test-only",
            base_url="https://example.invalid/v1",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        ) as client:
            return list(stream_reply(client, "test-model", self.history))

    def test_sends_history_and_yields_only_text(self):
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
        parts = self.read_stream(body)
        self.assertEqual(self.requests[0]["messages"], expected)
        self.assertIs(self.requests[0]["stream"], True)
        self.assertEqual(self.requests[0]["model"], "test-model")
        self.assertEqual(parts, ["上", "海。"])
        self.assertEqual("".join(parts), "上海。")

    def test_length_limit_is_not_success(self):
        body = event({"content": "上"}) + event({}, "length") + "data: [DONE]\n\n"
        with self.assertRaises(RuntimeError):
            self.read_stream(body)

    def test_missing_finish_reason_is_not_success(self):
        with self.assertRaises(RuntimeError):
            self.read_stream(event({"content": "上"}))

    def test_interleaved_tool_arguments_and_results(self):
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
        self.assertEqual("".join(self.read_stream(first, second)), "30 和 7。")
        self.assertEqual(len(self.requests), 2)

        messages = self.requests[1]["messages"]
        self.assertEqual(messages[0], self.history[0])
        assistant, result_a, result_b = messages[1:]
        self.assertEqual(assistant["role"], "assistant")
        calls = assistant["tool_calls"]
        self.assertEqual([call["id"] for call in calls], ["call_A", "call_B"])
        for call, args in zip(calls, [{"a": 10, "b": 20}, {"a": 3, "b": 4}]):
            self.assertEqual(call["function"]["name"], "calculate_sum")
            self.assertEqual(json.loads(call["function"]["arguments"]), args)

        expected = [(result_a, "call_A", "30"), (result_b, "call_B", "7")]
        for result, call_id, value in expected:
            self.assertEqual(result["role"], "tool")
            self.assertEqual(result["tool_call_id"], call_id)
            self.assertEqual(result["content"], value)

    def test_repeated_arguments_stop_even_with_new_id_and_key_order(self):
        self.history = [{"role": "user", "content": "10+20 等于多少？"}]
        end = event({}, "tool_calls") + "data: [DONE]\n\n"
        first = tool_delta(0, '{"a":10,"b":20}', "call_A") + end
        second = tool_delta(0, '{"b":20, "a":10}', "call_B") + end
        with self.assertRaises(RuntimeError):
            self.read_stream(first, second)
        self.assertEqual(len(self.requests), 2)

    def test_different_arguments_still_hit_step_limit(self):
        repeated = [
            tool_delta(0, json.dumps({"a": 10, "b": i}), f"call_{i}")
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
            for i in range(MAX_STEPS)
        ]
        with self.assertRaises(RuntimeError):
            self.read_stream(*repeated)
        self.assertEqual(len(self.requests), MAX_STEPS)

    def test_last_step_can_still_finish(self):
        bodies = [
            tool_delta(0, json.dumps({"a": 10, "b": i}), f"call_{i}")
            + event({}, "tool_calls")
            + "data: [DONE]\n\n"
            for i in range(MAX_STEPS - 1)
        ]
        bodies.append(event({"content": "完成"}, "stop") + "data: [DONE]\n\n")
        self.assertEqual(self.read_stream(*bodies), ["完成"])

    def test_invalid_batch_does_not_trigger_second_request(self):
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
                self.read_stream(body + end)
            self.assertEqual(len(self.requests), 1)

    def test_model_can_correct_invalid_arguments(self):
        end = event({}, "tool_calls") + "data: [DONE]\n\n"
        first = tool_delta(0, '{"a":1}', "missing") + end
        second = tool_delta(0, '{"a":1,"b":2}', "fixed") + end
        final = event({"content": "3"}, "stop") + "data: [DONE]\n\n"
        self.assertEqual(self.read_stream(first, second, final), ["3"])
        self.assertIn("错误", self.requests[1]["messages"][-1]["content"])
        self.assertEqual(self.requests[2]["messages"][-1]["content"], "3")
