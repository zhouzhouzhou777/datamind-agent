"""用与题库不同的工具数值检查回放，确保草稿和修复都来自本轮消息。"""

import json
import unittest

import httpx

from benchmarks.grading import load_cases
from benchmarks.replay import Replay

CASES = {case.id: case for case in load_cases(sample=True)}


class FaultReplayTests(unittest.TestCase):
    def respond(self):
        request = httpx.Request("POST", "https://example.invalid", json={"messages": self.messages})
        response = self.replay(request)
        deltas = [json.loads(line[6:])["choices"][0]["delta"]
                  for line in response.iter_lines() if line.startswith("data: {")]
        calls = [call for delta in deltas for call in delta.get("tool_calls", [])]
        if calls:
            self.messages.append({"role": "assistant", "content": "", "tool_calls": calls})
            return {call["id"]: json.loads(call["function"]["arguments"]) for call in calls}
        text = deltas[0]["content"]
        self.messages.append({"role": "assistant", "content": text})
        return json.loads(text)

    def start(self, case_id, *, inject_errors=True):
        case = CASES[case_id]
        self.replay = Replay([case], inject_errors=inject_errors)
        self.messages = [{"role": "system", "content": ""}, {"role": "user", "content": case.question}]
        self.assertEqual(self.respond(), {"profile": {}})
        self.messages.append({"role": "tool", "tool_call_id": "profile", "content": "{}"})
        return self.respond()

    def result(self, call_id, *rows):
        self.messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps({"results": rows})})
        return self.respond()

    def feedback(self):
        self.messages.append({"role": "user", "content": "【核验反馈】请检查本轮工具记录。"})
        return self.respond()

    def test_normal_replay_keeps_the_month_and_queries_both_totals(self):
        self.assertEqual(self.start("A02", inject_errors=False)["query"]["filters"], {"月份": "5月"})
        self.assertEqual(set(self.start("D01", inject_errors=False)), {"query", "total"})

    def test_wrong_month_requires_a_distinct_call_and_uses_new_result(self):
        self.assertEqual(self.start("A02")["query"]["filters"], {"月份": "4月"})
        self.assertEqual(self.result("query", {"value": 11}), {"value": 11})
        self.assertEqual(self.feedback()["fixed_query"]["filters"], {"月份": "5月"})
        self.assertEqual(self.result("fixed_query", {"value": 23}), {"value": 23})

    def test_copy_and_omission_errors_reuse_existing_results(self):
        self.start("B03")
        self.assertEqual(self.result("query", {"value": 5.5}), {"value": 6.5})
        self.assertEqual(self.feedback(), {"value": 5.5})
        self.start("C01")
        draft = self.result("query", {"group": "甲", "value": 15}, {"group": "乙", "value": 5})
        self.assertEqual(draft, {"groups": {"甲": 15}})
        self.assertEqual(self.feedback(), {"groups": {"甲": 15, "乙": 5}})

    def test_missing_denominator_requests_only_the_overall_sum(self):
        calls = self.start("D01")
        self.assertEqual(set(calls), {"query"})
        draft = self.result("query", {"group": "甲", "value": 15, "share_percent": 75},
                            {"group": "乙", "value": 5, "share_percent": 25})
        self.assertEqual(draft, {"total": 20, "shares": {"甲": 75, "乙": 25}})
        overall = {key: val for key, val in calls["query"].items() if key != "group_by"}
        self.assertEqual(self.feedback(), {"total": overall})
        # 故意给一个不同的分母，证明回放采用新工具结果，矛盾由运行时核验。
        self.assertEqual(self.result("total", {"value": 21}), dict(draft, total=21))
