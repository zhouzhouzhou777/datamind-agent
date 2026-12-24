"""在项目根目录运行 python -m benchmarks.verify_sales。

固定随机种子生成 5 万笔模拟订单。通过 MCP 调用现有 CSV 统计工具，
用 SQLite 独立分组并以整数分核对金额，以 Decimal 核对占比。
只验证统计工具，不评估模型选参或自然语言回答。全程无须 API Key。
"""

import asyncio
import csv
import json
import random
import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from datamind.agent.chat import run_tools
from datamind.mcp.client import open_csv_mcp

MONTHS = tuple(f"{m}月" for m in range(1, 13))
PRODUCTS = ("电脑", "手机", "耳机")
CITIES = ("北京", "上海", "广州", "深圳", "杭州", "成都", "武汉", "天津", "南京", "西安")
ROWS = 50_000
SEED = 202612


def make_orders(path):
    rng = random.Random(SEED)
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["月份", "品类", "城市", "金额分"])
        for _ in range(ROWS):
            writer.writerow([rng.choice(MONTHS), rng.choice(PRODUCTS),
                             rng.choice(CITIES), rng.randint(1, 100_000)])


def reference(path):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE orders (month TEXT, category TEXT, city TEXT, cents INTEGER)")
        with path.open(encoding="utf-8", newline="") as f:
            rows = csv.reader(f)
            next(rows)
            db.executemany("INSERT INTO orders VALUES (?,?,?,?)", rows)
        return {(m, p, c): (n, amount) for m, p, c, n, amount in db.execute(
            "SELECT month, category, city, count(*), sum(cents) FROM orders GROUP BY month, category, city"
        )}


def check(ok, where):
    if not ok:
        raise AssertionError(f"核对失败，位置为 {where}")


async def verify(path):
    expected = reference(path)
    check(len(expected) == len(MONTHS) * len(PRODUCTS) * len(CITIES), "分组覆盖")
    check(sum(n for n, _ in expected.values()) == ROWS, "订单行数")
    totals = groups = 0
    async with open_csv_mcp(path) as registry:
        for month in MONTHS:
            for product in PRODUCTS:
                args = {"column": "金额分", "operation": "sum", "filters": {"月份": month, "品类": product}}
                calls = [
                    {"id": label, "function": {"name": "aggregate_csv", "arguments": json.dumps(params)}}
                    for label, params in (("total", args), ("cities", dict(args, group_by="城市")))
                ]
                messages = await run_tools(calls, registry=registry)
                output = {msg["tool_call_id"]: json.loads(msg["content"]) for msg in messages}
                where = f"{month} {product}"
                total = sum(expected[month, product, c][1] for c in CITIES)
                check(all(out["verified"] is True for out in output.values()), where)
                check(output["total"]["results"][0]["value"] == total, where + " 总额")
                totals += 1
                rows = output["cities"]["results"]
                check(len(rows) == len(CITIES) and {row["group"] for row in rows} == set(CITIES), where)
                for row in rows:
                    city = row["group"]
                    count, amount = expected[month, product, city]
                    share = (Decimal(amount * 100) / total).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                    check(row["valid_rows"] == count and row["value"] == amount, where + city + " 笔数与销售额")
                    check(Decimal(str(row["share_percent"])) == share, where + city + " 占比")
                    groups += 1
    print(f"模拟订单 {ROWS:,} 行，随机种子 {SEED}。MCP 与 SQLite 独立核算结果一致。")
    print(f"核对 {totals} 个总额和 {groups} 组城市笔数、销售额、占比。占比保留两位小数。")
    print("未调用大模型，本结果只适用于这份合成数据的工具统计。")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        path = Path(folder) / "orders.csv"
        make_orders(path)
        asyncio.run(verify(path))
