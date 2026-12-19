import unittest

from messages import add_message, messages


class MessageTests(unittest.TestCase):
    def setUp(self):
        messages.clear()

    def test_store_role_and_content(self):
        add_message("user", "哪个城市的销售额最高？")
        self.assertEqual(messages, [
            {"role": "user", "content": "哪个城市的销售额最高？"},
        ])

    def test_keep_conversation_order(self):
        add_message("system", "只使用表格中的数据。")
        add_message("user", "哪个城市的销售额最高？")
        add_message("assistant", "请先提供表格。")

        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[2]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
