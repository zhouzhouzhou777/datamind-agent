import unittest
from datetime import datetime

from datamind.agent_tools import TOOLS, execute_tool


class ToolTests(unittest.TestCase):
    def test_tool_names_and_results(self):
        names = {tool["function"]["name"] for tool in TOOLS}
        self.assertEqual(names, {"calculate_sum", "calculate_average", "get_current_time"})
        self.assertEqual(execute_tool("calculate_sum", '{"a":123456,"b":789012}'), "912468")
        self.assertEqual(execute_tool("calculate_average", '{"numbers":[1,2,3,4]}'), "2.5")

    def test_clock_includes_timezone(self):
        result = execute_tool("get_current_time", "{}")
        self.assertIsNotNone(datetime.fromisoformat(result).utcoffset())

    def test_invalid_arguments_are_reported_to_model(self):
        cases = [
            ("calculate_sum", '{"a":1,'),
            ("calculate_sum", '{"a":true,"b":1}'),
            ("calculate_sum", '{"a":"10","b":20}'),
            ("calculate_sum", '{"a":1e500,"b":20}'),
            ("calculate_average", '{"numbers":[]}'),
            ("get_current_time", '{"extra":1}'),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, args=arguments):
                self.assertIn("错误", execute_tool(name, arguments))

    def test_unknown_function(self):
        self.assertIn("工具不存在", execute_tool("unknown", "{}"))
