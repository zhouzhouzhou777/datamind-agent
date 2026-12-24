"""运行时只看问题与本轮工具记录，标准答案只参与事后评分。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from benchmarks import __main__ as runner
from benchmarks.grading import DATA
from datamind.agent.reflection import Issue, review
from datamind.conversation.memory import ToolStep, TurnMemory
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.csv_analysis import load_csv
from tests.test_csv_session import run_session


def record(args, result):
    return ToolStep(1, "call", "aggregate_csv", json.dumps(args), result)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.csv = load_csv(DATA / "orders.csv")
        self.args = {"column": "销售额（元）", "operation": "sum", "filters": {"月份": "4月"}}
        self.total = record(self.args, json.dumps(self.csv.aggregate_csv(**self.args)))
        self.turn = TurnMemory([self.total])

    def test_no_evidence_and_invalid_drafts(self):
        self.assertEqual(review("总额", '{"value":120000}', TurnMemory()), Issue.QUERY)
        for draft in ('{"value":120000,"value":120000}', '不是 JSON', '[]'):
            self.assertEqual(review("总额", draft, self.turn), Issue.FORMAT)
        self.assertEqual(review("总额", '{"value":true}', self.turn), Issue.VALUE)

    def test_follow_up_checks_month_and_allows_explicit_change(self):
        def ask(question):
            context = {"previous_query": {"filters": {"月份": "5月"}}, "question": question}
            return review(json.dumps(context), '{"value":120000}', self.turn)
        self.assertEqual(ask("只看电脑呢？"), Issue.MONTH)
        self.assertIsNone(ask("换成 4 月的全部订单呢？"))

    def test_error_must_match_actual_tool_error(self):
        args = dict(self.args, filters={"月份": "8月"})
        empty = TurnMemory([record(args, "错误：没有符合条件的数据，请核对筛选条件。")])
        self.assertIsNone(review("8月", '{"error":"no_match"}', empty))
        self.assertEqual(review("8月", '{"value":0}', empty), Issue.VALUE)
        self.assertEqual(review("8月", '{"error":"all_missing"}', empty), Issue.VALUE)
        self.assertEqual(review("9月", '{"error":"no_match"}', empty), Issue.MONTH)
        timeout = TurnMemory([record(args, "错误：工具执行超时。")])
        self.assertEqual(review("8月", '{"error":"no_match"}', timeout), Issue.QUERY)

    def test_shares_need_same_filters_valid_total_and_tool_percentages(self):
        args = dict(self.args, group_by="品类")
        result = self.csv.aggregate_csv(**args)
        draft = '{"total":120000,"shares":{"手机":36.67,"电脑":55,"耳机":8.33}}'
        def check(*others):
            return review("4月各品类占比", draft, TurnMemory([record(args, json.dumps(result)), *others]))
        self.assertEqual(check(), Issue.TOTAL)
        self.assertIsNone(check(self.total))
        other = dict(self.args, filters={"月份": "5月"})
        self.assertEqual(check(record(other, self.total.result)), Issue.MONTH)
        result["results"][0]["share_percent"] = 66.0
        self.assertEqual(check(self.total), Issue.QUERY)

    def test_cli_trace_is_local_and_clear_keeps_structured_mode(self):
        output = StringIO()
        call = tool_delta(0, json.dumps(self.args), "query", name="aggregate_csv") + event({}, "tool_calls")
        success = event({"content": '{"value":120000}'}, "stop")
        requests = run_session(
            ["--csv", str(DATA / "orders.csv"), "--reflect"],
            ["4月销售额", "/trace", "/history", "/clear", "4月销售额"],
            [call, event({"content": '{"value":120001}'}, "stop"), success, call, success],
            output=output,
        )
        self.assertIn("纠错通过", output.getvalue())
        self.assertNotIn("120001", output.getvalue())
        self.assertNotIn("【核验反馈】", output.getvalue())
        self.assertEqual(requests[0]["messages"], requests[3]["messages"])


class ReflectionBenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_rejects_injection_before_loading_env(self):
        with patch.object(runner, "load_model_config") as load, self.assertRaises(SystemExit):
            await runner.run(live=True, sample=True, inject_errors=True)
        load.assert_not_called()

    async def test_injected_faults_and_clean_replay(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(runner, "REPORT_DIR", Path(folder)),
            patch.object(runner, "load_model_config") as load,
            redirect_stdout(StringIO()),
        ):
            self.assertFalse(await runner.run(sample=True, inject_errors=True))
            self.assertTrue(await runner.run(sample=True, inject_errors=True, reflect=True))
            self.assertTrue(await runner.run(reflect=True))
            load.assert_not_called()
            reports = {}
            for path in Path(folder).glob("*.json"):
                doc = json.loads(path.read_text(encoding="utf-8"))
                reports[doc["reflect"], doc["inject_errors"]] = doc
        baseline = reports[False, True]["summary"]
        repaired = reports[True, True]
        clean = reports[True, False]["summary"]
        self.assertEqual((baseline["passed"], baseline["requests"]), (4, 24))
        self.assertEqual(repaired["summary"]["passed_after_reflection"], 4)
        self.assertEqual(repaired["summary"]["requests"], 30)
        reasons = {r["id"]: r["reflection"] for r in repaired["cases"] if r["reflection"]}
        self.assertEqual(reasons, {"A02": "MONTH", "B03": "VALUE", "C01": "VALUE", "D01": "TOTAL"})
        self.assertEqual((clean["passed"], clean["reflections"], clean["requests"]), (60, 0, 180))
