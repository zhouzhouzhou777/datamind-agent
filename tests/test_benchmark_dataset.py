"""直接用 CSV 原文和 Decimal 复算参考答案，避免评测集与被测工具共用统计实现。"""

import csv
import json
import unittest
from collections import Counter, defaultdict
from decimal import Decimal
from itertools import groupby
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "benchmarks"
CATEGORIES = {
    "基础统计": 10, "组合筛选": 10, "分组统计": 10,
    "占比分析": 8, "边界处理": 10, "多轮追问": 12,
}


def aggregate(cells, operation):
    valid = [cell for cell in cells if cell]
    if operation == "count":
        return len(valid)
    if not valid:
        return None
    numbers = [Decimal(cell) for cell in valid]
    if operation == "mean":
        return round(sum(numbers) / len(numbers), 2)
    return {"sum": sum, "min": min, "max": max}[operation](numbers)


def reference(orders, query, shares):
    filters = query.get("filters", {})
    rows = [row for row in orders if all(row[k] == v for k, v in filters.items())]
    if not rows:
        return {"error": "no_match"}
    column, operation = query["column"], query["operation"]
    if operation != "count" and not any(row[column] for row in rows):
        return {"error": "all_missing"}
    group_by = query.get("group_by")
    if group_by is None:
        return {"value": aggregate([row[column] for row in rows], operation)}

    buckets = defaultdict(list)
    for row in rows:
        buckets[row[group_by]].append(row[column])
    groups = {key: aggregate(cells, operation) for key, cells in buckets.items()}
    if not shares:
        return {"groups": groups}
    if operation != "sum" or any(not row[column] for row in rows):
        raise ValueError("占比题需要完整的分组求和数据")
    total = sum(groups.values())
    if total <= 0 or min(groups.values()) < 0:
        raise ValueError("占比题需要正总额和非负分组值")
    return {"total": total, "shares": {k: round(v * 100 / total, 2) for k, v in groups.items()}}


class BenchmarkDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (DATA / "orders.csv").open(encoding="utf-8-sig", newline="") as f:
            cls.orders = list(csv.DictReader(f))
        with (DATA / "questions.jsonl").open(encoding="utf-8") as f:
            cls.cases = [json.loads(line, parse_float=Decimal) for line in f]

    def test_coverage_and_sessions(self):
        self.assertEqual(Counter(case["category"] for case in self.cases), CATEGORIES)
        self.assertEqual(len({case["id"] for case in self.cases}), len(self.cases))
        seen = set()
        for session, items in groupby(self.cases, key=lambda case: case["session"]):
            self.assertNotIn(session, seen, "同一会话的题目必须连续")
            seen.add(session)
            cases = list(items)
            if cases[0]["category"] == "多轮追问":
                self.assertIn(len(cases), (2, 3))
                self.assertTrue(all(case["category"] == "多轮追问" for case in cases))
            else:
                self.assertEqual(len(cases), 1)
                self.assertEqual(session, cases[0]["id"])

    def test_reference_answers(self):
        for case in self.cases:
            with self.subTest(case=case["id"], question=case["question"]):
                self.assertTrue(case["question"].strip())
                shares = case["category"] == "占比分析" or "shares" in case["expected"]
                self.assertEqual(case["expected"], reference(self.orders, case["query"], shares))
