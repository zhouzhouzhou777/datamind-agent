"""验证调用配对、跨轮条件、记忆隔离和离线评测。"""

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from datamind.agent.trace import Trace
from datamind.conversation.memory import MAX_QUERY_CHARS, SessionMemory, TurnMemory
from datamind.tools.csv_analysis import load_csv
from examples.evaluate import CASES, EXPECTED_FILTERS, grade, offline


class MemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_csv(Path(__file__).resolve().parents[1] / "examples" / "sales.csv")

    def batch(self, month="5月", groups=("城市", None)):
        calls, results = [], []
        for index, group_by in enumerate(groups):
            args = {
                "column": "销售额（万元）", "operation": "sum",
                "filters": {"月份": month}, "group_by": group_by,
            }
            function = {"name": "aggregate_csv", "arguments": json.dumps(args)}
            calls.append({"id": str(index), "function": function})
            result = self.data.aggregate_csv(**args)
            results.append({"tool_call_id": str(index), "content": json.dumps(result)})
        return calls, results

    def test_pairs_by_id_and_keeps_grouping_in_either_order(self):
        for groups in (("城市", None), (None, "城市")):
            calls, results = self.batch(groups=groups)
            turn = TurnMemory()
            turn.record_batch(2, calls, results[::-1])
            self.assertEqual([s.result for s in turn.steps], [r["content"] for r in results])
            self.assertEqual([(s.step, s.tool_call_id) for s in turn.steps], [(2, "0"), (2, "1")])
            session = SessionMemory()
            session.commit(turn)
            self.assertEqual(session.previous_query.group_by, "城市")
            self.assertEqual(session.previous_query.filters, {"月份": "5月"})
            self.assertIsNone(SessionMemory().previous_query)
            self.assertEqual(TurnMemory().steps, [])

    def test_missing_or_duplicate_result_id_rejects_entire_batch(self):
        calls, results = self.batch()
        turn = TurnMemory()
        for broken in (results[:1], results + results[:1], [results[0], results[0]]):
            with self.assertRaises(RuntimeError):
                turn.record_batch(1, calls, broken)
            self.assertEqual(turn.steps, [])

    def test_errors_unverified_results_and_plain_chat_do_not_replace_memory(self):
        session = SessionMemory()
        first = TurnMemory()
        first.record_batch(1, *self.batch())
        session.commit(first)
        session.commit(TurnMemory())
        calls, results = self.batch("4月", groups=(None,))
        raw = json.loads(results[0]["content"])
        for bad in ("错误：无匹配", "{}", "bad", json.dumps(dict(raw, verified=False)),
                    json.dumps(dict(raw, column="其他列"))):
            turn = TurnMemory()
            turn.record_batch(1, calls, [{"tool_call_id": "0", "content": bad}])
            session.commit(turn)
            self.assertEqual(session.previous_query.filters, {"月份": "5月"})
            self.assertNotIn(bad, session.render())

    def test_conflicting_queries_do_not_pick_a_default_or_reuse_stale_filter(self):
        session = SessionMemory()
        turn = TurnMemory()
        turn.record_batch(1, *self.batch())
        session.commit(turn)
        turn.record_batch(2, *self.batch("4月"))
        session.commit(turn)
        self.assertEqual(session.build_question("只看电脑呢？"), "只看电脑呢？")
        other = TurnMemory()
        other.record_batch(1, *self.batch(groups=("城市", "产品")))
        session.commit(other)
        self.assertIsNone(session.previous_query)

    def test_long_filter_is_dropped_without_truncating_the_value(self):
        calls, results = self.batch(groups=(None,))
        args = json.loads(calls[0]["function"]["arguments"])
        args["filters"] = {"备注": "长" * MAX_QUERY_CHARS}
        calls[0]["function"]["arguments"] = json.dumps(args)
        turn = TurnMemory()
        turn.record_batch(1, calls, results)
        session = SessionMemory()
        session.commit(turn)
        self.assertIsNone(session.previous_query)

    def test_right_answer_with_wrong_month_or_missing_total_fails_grading(self):
        expected = CASES[0][1]
        trace = Trace()
        with trace.track(1, slot=1, tool="aggregate_csv") as event:
            event.status = "成功"
        for batch in (self.batch("4月"), self.batch(groups=("城市",))):
            turn = TurnMemory()
            turn.record_batch(1, *batch)
            result = grade(json.dumps(expected), expected, trace, turn=turn, filters=EXPECTED_FILTERS[0])
            self.assertIn("筛选条件", result)


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_follow_up_fails_when_previous_query_is_removed(self):
        with patch.object(SessionMemory, "build_question", lambda self, q: q), redirect_stdout(StringIO()):
            self.assertFalse(await offline())
