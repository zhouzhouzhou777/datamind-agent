"""用本地 SSE 数据测试真实 SDK 的流式解析，无需网络和 API 密钥。"""

import json
import unittest

import httpx
from openai import OpenAI

from chat import stream_reply


def event(delta, finish_reason=None):
    """生成一个 SSE 事件，空行表示这个事件结束。"""
    chunk = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "test-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return "data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n"


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.history = [
            {"role": "system", "content": "请简短回答。"},
            {"role": "user", "content": "我在上海。"},
            {"role": "assistant", "content": "知道了。"},
            {"role": "user", "content": "我在哪？"},
        ]

    def read_stream(self, body):
        def respond(request):
            self.request_body = json.loads(request.content)
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, content=body
            )

        with OpenAI(
            api_key="test-only",
            base_url="https://example.invalid/v1",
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
        self.assertEqual(self.request_body["messages"], expected)
        self.assertIs(self.request_body["stream"], True)
        self.assertEqual(self.request_body["model"], "test-model")
        self.assertEqual(parts, ["上", "海。"])
        self.assertEqual("".join(parts), "上海。")

    def test_length_limit_is_not_success(self):
        body = event({"content": "上"}) + event({}, "length") + "data: [DONE]\n\n"
        with self.assertRaises(RuntimeError):
            self.read_stream(body)

    def test_missing_finish_reason_is_not_success(self):
        with self.assertRaises(RuntimeError):
            self.read_stream(event({"content": "上"}))
