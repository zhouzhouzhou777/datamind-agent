"""在同一套工具执行逻辑下，比较 8 次独立查询的串行和并发耗时。"""

import asyncio
from time import perf_counter
from unittest.mock import patch

from datamind.agent.chat import run_tools
from datamind.tools.registry import MAX_CONCURRENCY, REGISTRY, ToolArgs


async def measure(limit):
    active = peak = 0

    async def query():
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.1)
            return "完成"
        finally:
            active -= 1

    calls = [
        {"id": f"call_{i}", "function": {"name": "query", "arguments": "{}"}}
        for i in range(8)
    ]
    # 模拟工具只在本次演示中注册，不会提供给在线模型。
    with patch.dict(REGISTRY, {"query": (query, ToolArgs)}):
        start = perf_counter()
        results = await run_tools(calls, max_concurrency=limit)
        elapsed = perf_counter() - start

    completed = sum(item["content"] == "完成" for item in results)
    print(f"并发上限 {limit} ｜ 实测峰值 {peak} ｜ 完成 {completed}/{len(calls)} ｜ {elapsed:.3f} 秒")


async def demo():
    print("离线模拟 8 次独立查询，每次等待 100 毫秒。")
    await measure(1)
    await measure(MAX_CONCURRENCY)


if __name__ == "__main__":
    asyncio.run(demo())
