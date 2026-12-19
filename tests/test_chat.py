"""让可控的回复函数替代网络，检查每一轮真正传递和保存的消息。"""

import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from datamind.chat import chat_turn
from datamind.messages import new_history
from main import interactive


class ChatTests(unittest.TestCase):
    def test_second_turn_sends_the_first_turn(self):
        history = new_history()
        reply = Mock(side_effect=[["上", "海"], ["北京"]])
        output = StringIO()
        with redirect_stdout(output):
            chat_turn(history, "哪个城市最高？", reply)
            self.assertEqual(output.getvalue(), "上海")
            chat_turn(history, "只看五月呢？", reply)

        self.assertEqual(len(reply.call_args_list[0].args[0]), 2)
        self.assertEqual(reply.call_args.args[0], [
            history[0],
            {"role": "user", "content": "哪个城市最高？"},
            {"role": "assistant", "content": "上海"},
            {"role": "user", "content": "只看五月呢？"},
        ])
        self.assertEqual(len(history), 5)
        self.assertEqual(history[-1], {"role": "assistant", "content": "北京"})

    def test_interruption_keeps_only_completed_turns(self):
        history = new_history()

        def interrupted(request):
            yield "未完成"
            raise RuntimeError("连接中断")

        with redirect_stdout(StringIO()):
            chat_turn(history, "你好", lambda request: ["你好！"])
            before = history.copy()
            with self.assertRaises(RuntimeError):
                chat_turn(history, "新问题", interrupted)
        self.assertEqual(history, before)

    def test_empty_reply_is_not_saved(self):
        history = new_history()
        with redirect_stdout(StringIO()), self.assertRaises(RuntimeError):
            chat_turn(history, "问题", lambda request: ["  "])
        self.assertEqual(history, new_history())

    def test_commands_do_not_call_model_and_clear_resets_history(self):
        reply = Mock(return_value=["收到"])
        inputs = [" ", "第一轮", "/history", "/clear", "第二轮", "/exit"]
        output = StringIO()
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            interactive(reply)
        self.assertIn("user: 第一轮\nassistant: 收到", output.getvalue())
        self.assertEqual(reply.call_count, 2)
        self.assertEqual(reply.call_args.args[0], [
            new_history()[0],
            {"role": "user", "content": "第二轮"},
        ])


if __name__ == "__main__":
    unittest.main()
