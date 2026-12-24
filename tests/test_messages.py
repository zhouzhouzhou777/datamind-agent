import unittest
from contextlib import redirect_stdout
from io import StringIO

from datamind.conversation.messages import add_message, new_history, print_history


class MessageTests(unittest.TestCase):
    def test_store_role_and_content(self):
        messages = []
        add_message(messages, "user", "哪个城市的销售额最高？")
        self.assertEqual(messages, [
            {"role": "user", "content": "哪个城市的销售额最高？"},
        ])

    def test_separate_conversations(self):
        first = new_history()
        second = new_history()
        add_message(first, "user", "你好")
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["role"], "system")

    def test_print_history_in_order(self):
        messages = []
        add_message(messages, "user", "哪个城市的销售额最高？")
        add_message(messages, "assistant", "请先提供表格。")
        output = StringIO()
        with redirect_stdout(output):
            print_history(messages)
        self.assertEqual(output.getvalue(), "user: 哪个城市的销售额最高？\nassistant: 请先提供表格。\n")

    def test_print_empty_history(self):
        output = StringIO()
        with redirect_stdout(output):
            print_history([])
        self.assertEqual(output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
