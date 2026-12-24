"""让可控的回复函数替代网络，检查每一轮真正传递和保存的消息。"""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

import httpx
from openai import AsyncOpenAI

from datamind.agent.chat import chat_turn
from datamind.config import ModelConfig
from datamind.conversation.messages import new_history
from datamind.demo.fake_stream import event
from main import interactive, main


async def chunks(*parts):
    """模拟模型逐段返回文本。"""
    for part in parts:
        yield part


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def test_cli_reuses_async_client_and_closes_it_on_exit(self):
        requests = []

        async def respond(request):
            requests.append(json.loads(request.content)["messages"])
            body = event({"content": "收到"}, "stop") + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, content=body)

        http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        client = AsyncOpenAI(api_key="offline", base_url="https://example.invalid", http_client=http)
        output = StringIO()
        with (
            patch("sys.argv", ["main.py"]),
            patch("main.load_model_config", return_value=ModelConfig("offline", "deepseek-flash")),
            patch("main.create_client", return_value=client) as factory,
            patch("builtins.input", side_effect=["第一轮", "/trace", "第二轮", "/trace", "/clear", "/trace", "/exit"]),
            redirect_stdout(output),
        ):
            main()
        factory.assert_called_once()
        self.assertTrue(http.is_closed)
        self.assertEqual(output.getvalue().count("模型请求 1 次"), 2)
        self.assertEqual(output.getvalue().count("暂无执行轨迹"), 1)
        self.assertEqual([len(history) for history in requests], [2, 4])
        self.assertEqual(requests[1][-2], {"role": "assistant", "content": "收到"})

    async def test_second_turn_sends_the_first_turn(self):
        history = new_history()
        reply = Mock(side_effect=[chunks("上", "海"), chunks("北京")])
        output = StringIO()
        with redirect_stdout(output):
            await chat_turn(history, "哪个城市最高？", reply)
            self.assertEqual(output.getvalue(), "上海")
            await chat_turn(history, "只看五月呢？", reply)

        self.assertEqual(len(reply.call_args_list[0].args[0]), 2)
        self.assertEqual(reply.call_args.args[0], [
            history[0],
            {"role": "user", "content": "哪个城市最高？"},
            {"role": "assistant", "content": "上海"},
            {"role": "user", "content": "只看五月呢？"},
        ])
        self.assertEqual(len(history), 5)
        self.assertEqual(history[-1], {"role": "assistant", "content": "北京"})

    async def test_interruption_keeps_only_completed_turns(self):
        history = new_history()

        async def interrupted(request):
            yield "未完成"
            raise RuntimeError("连接中断")

        with redirect_stdout(StringIO()):
            await chat_turn(history, "你好", lambda request: chunks("你好！"))
            before = history.copy()
            with self.assertRaises(RuntimeError):
                await chat_turn(history, "新问题", interrupted)
        self.assertEqual(history, before)

    async def test_empty_reply_is_not_saved(self):
        history = new_history()
        with redirect_stdout(StringIO()), self.assertRaises(RuntimeError):
            await chat_turn(history, "问题", lambda request: chunks("  "))
        self.assertEqual(history, new_history())

    async def test_commands_do_not_call_model_and_clear_resets_history(self):
        reply = Mock(side_effect=lambda request: chunks("收到"))
        inputs = [" ", "/tools", "第一轮", "/history", "/clear", "第二轮", "/exit"]
        output = StringIO()
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            await interactive(reply)
        self.assertIn("[本地函数] calculate_sum", output.getvalue())
        self.assertIn("user: 第一轮\nassistant: 收到", output.getvalue())
        self.assertEqual(reply.call_count, 2)
        self.assertEqual(reply.call_args.args[0], [
            new_history()[0],
            {"role": "user", "content": "第二轮"},
        ])


if __name__ == "__main__":
    unittest.main()
