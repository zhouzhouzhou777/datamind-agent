"""通过临时文件验证 CSV 边界、统计口径与独立复算。"""

import asyncio
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from datamind.tools.csv_analysis import CsvError, load_csv
from datamind.tools.registry import csv_registry, execute_tool
from examples.demo_csv import demo


class CsvTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "orders.csv"

    def dataset(self, text):
        self.path.write_text(text, encoding="utf-8")
        return load_csv(self.path)

    def test_bom_commas_newlines_and_missing_counts(self):
        data = self.dataset('\ufeff城市,金额,备注\n上海,12.5,"甲,乙"\n北京, ,"第一行\n第二行"\n')
        profile = data.inspect_csv()
        self.assertEqual(profile["rows"], 2)
        self.assertEqual(profile["columns"][1], {
            "name": "金额", "type": "数值", "missing": 1, "unique": 1,
        })
        self.assertNotIn("第一行", str(profile))

    def test_malformed_files_are_rejected(self):
        for text in ("", "A,B\n", "A, A\n1,2", "A,\n1,2", "A,B\n1", 'A\n"open', "A\n\x00"):
            with self.subTest(text=text), self.assertRaises(CsvError):
                self.dataset(text)
        self.path.write_bytes(b"A\n\xff")
        with self.assertRaisesRegex(CsvError, "UTF-8"):
            load_csv(self.path)

    def test_size_and_row_limits_reject_instead_of_truncating(self):
        with patch("datamind.tools.csv_analysis.MAX_BYTES", 2), self.assertRaisesRegex(CsvError, "MiB"):
            self.dataset("A\n1")
        with patch("datamind.tools.csv_analysis.MAX_ROWS", 1), self.assertRaisesRegex(CsvError, "行"):
            self.dataset("A\n1\n2")

    def test_filters_match_text_and_combine_with_and(self):
        data = self.dataset("编号,地区,金额\n001,NA,7\n1,NA,13\n001,北京,17")
        result = data.aggregate_csv("金额", "sum", filters={"编号": "001", "地区": "NA"})
        self.assertEqual(result["matched_rows"], 1)
        self.assertEqual(result["results"][0]["value"], 7)

    def test_all_operations_ignore_blanks_and_keep_negative_numbers(self):
        data = self.dataset("城市,金额\n上海,-1.5\n北京,4.5\n广州,")
        for op, expected in {"sum": 3, "mean": 1.5, "min": -1.5, "max": 4.5, "count": 2}.items():
            with self.subTest(operation=op):
                result = data.aggregate_csv("金额", op)
                self.assertTrue(result["verified"])
                self.assertEqual(result["missing_rows"], 1)
                self.assertEqual(result["results"][0]["value"], expected)

    def test_group_sort_and_missing_values(self):
        data = self.dataset("城市,金额\n上海,-5\n北京,8\n北京,7\n广州,\n,3")
        results = data.aggregate_csv("金额", "sum", group_by="城市")["results"]
        self.assertEqual([(r["group"], r["value"]) for r in results], [
            ("北京", 15), (None, 3), ("上海", -5), ("广州", None),
        ])
        data = self.dataset("城市,金额\n,1\n,2")
        self.assertEqual(data.aggregate_csv("金额", "sum", group_by="城市")["results"], [
            {"group": None, "value": 3, "valid_rows": 2, "share_percent": 100},
        ])

    def test_shares_use_filtered_groups_and_skip_undefined_cases(self):
        data = self.dataset("城市,金额\n上海,1\n北京,2")
        rows = data.aggregate_csv("金额", "sum", group_by="城市")["results"]
        self.assertEqual([item["share_percent"] for item in rows], [66.67, 33.33])
        for amounts in ("上海,0\n北京,0", "上海,\n北京,12", "上海,-1\n北京,12"):
            data = self.dataset("城市,金额\n" + amounts)
            rows = data.aggregate_csv("金额", "sum", group_by="城市")["results"]
            self.assertTrue(all("share_percent" not in row for row in rows))

    def test_empty_and_invalid_inputs_do_not_turn_into_zero(self):
        for item in ("", "无", "inf", "NaN", "1e500", "9007199254740993"):
            data = self.dataset(f"城市,金额\n上海,{item}")
            with self.subTest(item=item), self.assertRaises(CsvError):
                data.aggregate_csv("金额", "sum")
        with self.assertRaisesRegex(CsvError, "没有符合"):
            data.aggregate_csv("金额", "sum", filters={"城市": "北京"})

    def test_too_many_groups_are_rejected(self):
        data = self.dataset("城市,金额\n" + "".join(f"{i},1\n" for i in range(21)))
        with self.assertRaisesRegex(CsvError, "分组"):
            data.aggregate_csv("金额", "sum", group_by="城市")

    def test_wrong_pandas_result_is_not_returned(self):
        data = self.dataset("金额\n10\n20")
        with patch("pandas.Series.agg", return_value=31), self.assertRaisesRegex(CsvError, "复算"):
            data.aggregate_csv("金额", "sum")

    async def test_model_cannot_pick_another_file_or_execute_expressions(self):
        registry = csv_registry(self.dataset("金额\n42"))
        for tool, args in [
            ("inspect_csv", {"path": "other.csv"}),
            ("aggregate_csv", {"operation": "sum", "column": "金额", "code": "1+1"}),
            ("aggregate_csv", {"operation": "eval", "column": "金额"}),
            ("aggregate_csv", {"operation": "sum", "column": "错误列名"}),
            ("aggregate_csv", {"operation": "sum", "column": "金额", "filters": {"金额": 42}}),
        ]:
            with self.subTest(args=args):
                result = await execute_tool(tool, json.dumps(args), registry=registry)
                self.assertTrue(result.startswith("错误"))
        self.assertIn("工具不存在", await execute_tool("inspect_csv", "{}"))

    async def test_concurrent_sessions_keep_their_own_snapshots(self):
        first = csv_registry(self.dataset("金额\n1"))
        second = csv_registry(self.dataset("金额\n99"))
        results = await asyncio.gather(*(
            execute_tool("aggregate_csv", '{"column":"金额","operation":"sum"}', registry=registry)
            for registry in (first, second)
        ))
        self.assertEqual([json.loads(r)["results"][0]["value"] for r in results], [1, 99])

    async def test_offline_demo_uses_real_csv_tools(self):
        output = StringIO()
        with redirect_stdout(output):
            await demo()
        for fact in ("5 条记录", "120 万元", "北京 60 万元", "广州 40 万元", "上海 20 万元", "50%"):
            self.assertIn(fact, output.getvalue())
