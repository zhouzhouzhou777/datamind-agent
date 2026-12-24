"""一轮可能有多次模型请求，每次流式响应最多计一份完整用量。"""

import unittest
from types import SimpleNamespace

from datamind.agent.trace import Trace


class TokenTraceTests(unittest.TestCase):
    def test_sum_model_usage_but_do_not_double_count_old_turns_or_tools(self):
        trace = Trace()
        with trace.track(1) as first:
            first.estimated_before, first.estimated_after = 500, 300
            first.dropped_turns, first.summarized_turns = 2, 2
            first.record_usage(SimpleNamespace(prompt_tokens=290, completion_tokens=10))
        with trace.track(1, slot=1, tool="inspect_csv") as tool:
            tool.estimated_before = tool.dropped_turns = 999
            tool.record_usage({"prompt_tokens": 999, "completion_tokens": 999})
        with trace.track(2) as second:
            second.estimated_before, second.estimated_after = 630, 330
            second.dropped_turns, second.summarized_turns = 3, 1
            second.record_usage({"prompt_tokens": 320, "completion_tokens": 20})

        self.assertEqual(trace.token_stats(), {
            "estimated_before": 1130, "estimated_after": 630,
            "dropped_turns": 3, "summarized_turns": 2,
            "usage_requests": 2, "prompt_tokens": 610, "completion_tokens": 30,
        })
        self.assertIn("压缩前 1130 → 发送时 630", trace.render())
        self.assertIn("输入 610 ｜ 输出 30", trace.render())

    def test_only_last_complete_snapshot_is_kept_and_no_other_fields_leak(self):
        trace = Trace()
        with trace.track(1) as event:
            event.record_usage({"prompt_tokens": 20, "completion_tokens": 1})
            usage = SimpleNamespace(prompt_tokens=20, completion_tokens=5, text="private-text")
            event.record_usage(usage)
            event.record_usage(usage)
            event.record_usage(None)
            event.record_usage({"prompt_tokens": 88, "text": "private-field"})
        self.assertEqual((event.prompt_tokens, event.completion_tokens), (20, 5))
        self.assertNotIn("private", repr(trace.events) + trace.render())

    def test_missing_or_malformed_usage_cannot_be_counted_as_zero(self):
        trace = Trace()
        with trace.track(1) as event:
            for value in (None, False, -1, 1.5, "12"):
                event.record_usage({"prompt_tokens": value, "completion_tokens": 0})
            event.record_usage({"prompt_tokens": 20})
            event.record_usage({"completion_tokens": 3})
        self.assertIn("0/1 次请求返回用量", trace.render())
        with trace.track(2) as event:
            event.record_usage({"prompt_tokens": 20, "completion_tokens": 0})
        self.assertIn("1/2 次请求返回用量", trace.render())
        self.assertIsNone(trace.token_stats()["prompt_tokens"])
        self.assertIsNone(trace.token_stats()["completion_tokens"])

    def test_clear_resets_estimates_and_reported_totals(self):
        trace = Trace()
        empty = trace.token_stats()
        self.assertIsNone(empty["prompt_tokens"])
        with trace.track(1) as event:
            event.estimated_before = 100
            event.record_usage({"prompt_tokens": 86, "completion_tokens": 0})
        self.assertIn("输入 86 ｜ 输出 0", trace.render())
        trace.events.clear()
        self.assertEqual(trace.token_stats(), empty)
        self.assertEqual(trace.render(), "暂无执行轨迹。")
