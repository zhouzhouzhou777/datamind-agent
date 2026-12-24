"""给评分器喂入错误证据，验证不会因碰巧报对数字而得分。"""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

from benchmarks import __main__ as runner
from benchmarks.grading import DATA, check_answer, check_evidence, load_cases
from datamind.conversation.memory import ToolStep, TurnMemory
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.csv_analysis import load_csv
from datamind.tools.registry import csv_registry

CASES = {case.id: case for case in load_cases()}
DATASET = load_csv(DATA / "orders.csv")


def step(query, **overrides):
    result = DATASET.aggregate_csv(**query.model_dump())
    result.update(overrides)
    return ToolStep(2, "call", "aggregate_csv", query.model_dump_json(), json.dumps(result))


class GradingTests(unittest.TestCase):
    def test_same_total_wrong_month(self):
        april, may = CASES["A01"], CASES["A02"]
        self.assertEqual(check_answer(json.dumps(april.expected), may.expected), "通过")
        self.assertEqual(check_evidence(may, TurnMemory([step(april.query)])), "缺少匹配的查询")
        self.assertNotEqual(check_evidence(may, TurnMemory([step(may.query, verified=False)])), "通过")

    def test_shares_require_correct_denominator_and_consistent_values(self):
        case = CASES["D01"]
        grouped = step(case.query)
        total = step(case.query.model_copy(update={"group_by": None}))
        for other in ([], [step(CASES["A02"].query)]):
            self.assertEqual(check_evidence(case, TurnMemory([grouped, *other])), "缺少同条件总额")
        self.assertEqual(check_evidence(case, TurnMemory([grouped, total])), "通过")
        rows = json.loads(grouped.result)["results"]
        rows[0]["value"] += 1
        forged = step(case.query, results=rows)
        self.assertEqual(check_evidence(case, TurnMemory([forged, total])), "工具结果不符")

    def test_missing_and_zero_are_distinct(self):
        case = CASES["E01"]
        self.assertNotEqual(check_answer('{"value":0}', case.expected), "通过")
        for msg in ("错误：匹配行的目标列全部为空，无法计算。", "错误：工具执行超时。"):
            error = ToolStep(2, "fail", "aggregate_csv", case.query.model_dump_json(), msg)
            self.assertNotEqual(check_evidence(case, TurnMemory([error])), "通过")
        self.assertNotEqual(check_answer('{"value":false}', CASES["E06"].expected), "通过")

    def test_strict_json_including_group_keys(self):
        for text in ('{"value":"1"}', '{"value":true}', '{"value":1,"value":1}',
                     '{"value":1,"extra":true}', '{"value":NaN}', 'invalid'):
            self.assertNotEqual(check_answer(text, {"value": 1}), "通过")
        self.assertNotEqual(check_answer('{"groups":{"北京":1}}', {"groups": {"北京": 1, "上海": None}}), "通过")


def sse(body):
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                          content=body + "data: [DONE]\n\n")


async def simulate(cases, respond):
    async with AsyncOpenAI(
        api_key="offline", base_url="https://example.invalid", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
    ) as client:
        with redirect_stdout(StringIO()):
            return await runner.evaluate(cases, client, "offline", csv_registry(DATASET))


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_request_limit_blocks_only_dependent_questions(self):
        calls = []

        def respond(request):
            calls.append(json.loads(request.content)["messages"])
            if len(calls) == 5:
                return sse(event({"content": '{"value":120000}'}, "stop"))
            args = CASES[f"A0{len(calls)}"].query.model_dump_json()
            return sse(tool_delta(0, args, "q", name="aggregate_csv") + event({}, "tool_calls"))

        records = await simulate([CASES[k] for k in ("F01", "F02", "F03", "A02")], respond)
        self.assertEqual([row["requests"] for row in records], [4, 0, 0, 1])
        self.assertEqual([row["status"] for row in records], ["执行中断", "前轮中断", "前轮中断", "未通过"])
        self.assertEqual(len(calls[-1]), 2)
        self.assertEqual(calls[-1][-1]["content"], CASES["A02"].question)
        self.assertNotIn("120000", json.dumps(calls[-1]))
        self.assertEqual(records[-1]["answer"], "通过")
        self.assertEqual(runner.summarize(records)["passed"], 0)

    async def test_api_failure_stops_further_calls_without_recording_server_message(self):
        def denied(request):
            return httpx.Response(401, json={"error": {"message": "private detail"}})

        records = await simulate(load_cases(sample=True), denied)
        summary = runner.summarize(records)
        self.assertEqual((summary["scheduled"], summary["requests"], summary["scored"]), (8, 1, 0))
        self.assertNotIn("private detail", str(records))
        self.assertIn("401", records[0]["status"])
        self.assertEqual(records[-1]["status"], "未运行")

    async def test_full_offline_replay_uses_mcp_without_loading_keys(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(runner, "load_model_config") as load_env,
            patch.object(runner, "REPORT_DIR", Path(folder)),
            redirect_stdout(StringIO()),
        ):
            self.assertTrue(await runner.run())
            load_env.assert_not_called()
            report, = Path(folder).glob("*.json")
            data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["mode"], "offline")
        self.assertEqual(data["summary"]["passed"], 60)
        self.assertEqual(data["summary"]["requests"], 180)
        self.assertEqual(len(data["categories"]), 6)
        self.assertEqual(len({row["session"] for row in data["cases"]}), 52)
        self.assertNotIn("question", data["cases"][0])
