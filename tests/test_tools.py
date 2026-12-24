import unittest
from datetime import datetime

from datamind.tools.registry import TOOLS, execute_tool


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_names_and_results(self):
        names = {tool["function"]["name"] for tool in TOOLS}
        self.assertEqual(names, {"calculate_sum", "calculate_average", "get_current_time", "calculate_max"})
        self.assertEqual(await execute_tool("calculate_sum", '{"a":123456,"b":789012}'), "912468")
        self.assertEqual(await execute_tool("calculate_average", '{"numbers":[1,2,3,4]}'), "2.5")

    async def test_max_requires_a_nonempty_number_list(self):
        tools = {tool["function"]["name"]: tool["function"] for tool in TOOLS}
        schema = tools["calculate_max"]["parameters"]
        self.assertIn("numbers", schema["required"])
        self.assertEqual(schema["properties"]["numbers"]["minItems"], 1)

    async def test_max_through_registry(self):
        self.assertEqual(await execute_tool("calculate_max", '{"numbers":[85,92,78,96]}'), "96")
        self.assertEqual(await execute_tool("calculate_max", '{"numbers":[-8,-3.5,-6]}'), "-3.5")

    async def test_clock_includes_timezone(self):
        result = await execute_tool("get_current_time", "{}")
        self.assertIsNotNone(datetime.fromisoformat(result).utcoffset())

    async def test_invalid_arguments_are_reported_to_model(self):
        cases = [
            ("calculate_sum", '{"a":1,'),
            ("calculate_sum", '{"a":true,"b":1}'),
            ("calculate_sum", '{"a":"10","b":20}'),
            ("calculate_sum", '{"a":1e500,"b":20}'),
            ("calculate_average", '{"numbers":[]}'),
            ("calculate_max", '{}'),
            ("calculate_max", '{"numbers":[]}'),
            ("calculate_max", '{"numbers":[85,"96"]}'),
            ("get_current_time", '{"extra":1}'),
        ]
        for name, arguments in cases:
            with self.subTest(name=name, args=arguments):
                self.assertIn("错误", await execute_tool(name, arguments))

    async def test_unknown_function(self):
        self.assertIn("工具不存在", await execute_tool("unknown", "{}"))
