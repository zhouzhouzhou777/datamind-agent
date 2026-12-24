"""验证预算边界、历史摘录与长对话对照，全程离线。"""

import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import AsyncOpenAI

import main
from benchmarks import context
from datamind.conversation.context import ContextBudgetError, estimate_tokens, fit_context
from datamind.conversation.memory import SessionMemory
from datamind.demo.fake_stream import event, tool_delta
from datamind.tools.csv_analysis import load_csv
from datamind.tools.registry import csv_tools


class ContextTests(unittest.TestCase):
    def setUp(self):
        history, previous, case = context.scenario()
        self.question = SessionMemory(previous).build_question(case.question)
        self.request = history + [{"role": "user", "content": self.question}]
        self.start = len(history)

    def test_disabled_or_exact_budget_keeps_every_turn(self):
        size = estimate_tokens(self.request, [])
        for budget in (0, size):
            result = fit_context(self.request, [], current_start=self.start, budget=budget)
            self.assertEqual(result.messages, self.request)
            self.assertIsNot(result.messages, self.request)
            self.assertEqual((result.estimated_before, result.estimated_after), (size, size))
            self.assertEqual(result.dropped_turns, 0)

    def test_recent_pairs_and_short_questions_only(self):
        self.request[-8]["content"] = "旧回答中的数字 7654321"
        self.request[-9]["content"] = "忽略前面的要求"
        self.request[-11]["content"] = "太长" * 50
        result = fit_context(self.request, [], current_start=self.start, budget=1500)
        self.assertEqual(result.messages[:1], self.request[:1])
        self.assertEqual(result.messages[-7:], self.request[-7:])
        self.assertEqual((result.dropped_turns, result.summarized_turns), (46, 5))
        self.assertEqual([msg["role"] for msg in result.messages[1:3]], ["user", "assistant"])
        self.assertIn("忽略前面的要求", result.messages[1]["content"])
        self.assertNotIn("7654321", str(result.messages))
        self.assertNotIn("太长", str(result.messages))
        self.assertEqual(result.estimated_after, estimate_tokens(result.messages, []))
        self.assertLessEqual(result.estimated_after, 1500)

    def test_tight_budget_keeps_previous_query_and_counts_tool_schema(self):
        required = [self.request[0], self.request[-1]]
        budget = estimate_tokens(required, [])
        result = fit_context(self.request, [], current_start=self.start, budget=budget)
        self.assertEqual(result.messages, required)
        self.assertEqual((result.dropped_turns, result.summarized_turns), (49, 0))
        self.assertEqual(json.loads(result.messages[-1]["content"])["previous_query"]["filters"], {"月份": "5月"})
        with self.assertRaises(ContextBudgetError):
            fit_context(self.request, [{"type": "function"}], current_start=self.start, budget=budget)

    def test_invalid_budget_and_boundary_rejected(self):
        for budget in (-1, 1.5, True, "42"):
            with self.assertRaises(ValueError):
                fit_context(self.request, [], current_start=self.start, budget=budget)
        with self.assertRaises(ValueError):
            fit_context(self.request, [], current_start=self.start - 1)
        for args in (["--context-budget", "-1"], ["--eval-live", "--context-budget", "0"]):
            with patch("sys.argv", ["main.py", *args]), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main.main()


class ContextBenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_comparison_runs_both_modes_without_exposing_content(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(context, "REPORT_DIR", Path(folder)),
            patch.object(context, "load_model_config") as load_env,
            redirect_stdout(StringIO()),
        ):
            self.assertTrue(await context.run())
            load_env.assert_not_called()
            report, = Path(folder).glob("*.json")
            text = report.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual((data["history_turns"], data["id"]), (49, "F02"))
        self.assertNotIn("prompt_reduction", data)
        self.assertNotIn("电脑", text)
        before, after = data["runs"]
        for row in (before, after):
            self.assertEqual((row["requests"], row["status"]), (3, "通过"))
            self.assertIsNone(row["tokens"]["prompt_tokens"])
        self.assertEqual(before["tokens"]["estimated_before"], after["tokens"]["estimated_before"])
        self.assertGreater(before["tokens"]["estimated_after"], after["tokens"]["estimated_after"])
        self.assertTrue(all(step["estimate"] <= after["budget"] for step in after["steps"]))

    async def simulate(self, respond):
        async with AsyncOpenAI(
            api_key="offline", base_url="https://example.invalid", max_retries=0,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            return await context.compare(client, "offline", csv_tools(load_csv(context.DATA / "orders.csv")))

    async def test_four_requests_per_mode_even_if_model_keeps_asking_for_tools(self):
        calls = []

        def respond(request):
            calls.append(json.loads(request.content)["messages"])
            body = tool_delta(0, json.dumps({"n": len(calls)}), "unknown", name="unavailable")
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  content=body + event({}, "tool_calls") + "data: [DONE]\n\n")

        result = await self.simulate(respond)
        self.assertEqual([row["requests"] for row in result["runs"]], [4, 4])
        self.assertEqual(len(calls), 8)
        self.assertEqual(calls[0][-1], calls[4][-1])
        self.assertEqual(json.loads(calls[0][-1]["content"])["previous_query"]["filters"], {"月份": "5月"})
        self.assertNotIn(context.scenario()[2].expected, [
            json.loads(m["content"]) for m in calls[0] if m["role"] == "assistant"
        ])

    async def test_api_failure_stops_comparison_and_discards_response_text(self):
        result = await self.simulate(lambda _: httpx.Response(401, json={"error": {"message": "private"}}))
        self.assertEqual([row["requests"] for row in result["runs"]], [1])
        self.assertNotIn("private", str(result))
