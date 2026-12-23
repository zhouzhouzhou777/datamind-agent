"""固定一段模拟历史，对比同一追问在关闭和开启压缩时的输入量。"""

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from functools import partial

import httpx
from dotenv import load_dotenv
from openai import APIError, AsyncOpenAI

from datamind.agent_tools import AggregateArgs
from datamind.chat import chat_turn, stream_reply
from datamind.mcp_client import McpStartupError, open_csv_mcp
from datamind.memory import SessionMemory
from datamind.messages import add_message, new_history
from datamind.trace import Trace
from examples.demo_tools import event, tool_delta

from .grading import DATA, check_answer, check_evidence, load_cases
from .replay import answer_from_tools

TEST_BUDGET = 2200
MAX_REQUESTS = 4
REPORT_DIR = DATA.parent / "outputs"


def scenario():
    """用题库里更早的 49 组问答模拟已完成的历史，待测追问 F02 单独留给评分。"""
    cases = load_cases()
    by_id = {case.id: case for case in cases}
    history = new_history(csv_enabled=True, structured=True)
    past = [case for case in cases if not case.id.startswith("F")]
    for case in [*past, by_id["F01"]]:
        add_message(history, "user", case.question)
        add_message(history, "assistant", json.dumps(case.expected, ensure_ascii=False))
    return history, by_id["F01"].query, by_id["F02"]


def replay(request):
    """离线时从实际请求继承查询条件，再加品类筛选。结果来自本次调用的工具。"""
    messages = json.loads(request.content)["messages"]
    index = max(i for i, msg in enumerate(messages) if msg["role"] == "user")
    context = json.loads(messages[index]["content"])
    query = AggregateArgs.model_validate(context["previous_query"])
    if context["question"] != "只看电脑呢？":
        raise ValueError("缺少预期的追问。")
    query.filters["品类"] = "电脑"
    tools = {m["tool_call_id"]: m["content"] for m in messages[index + 1:] if m["role"] == "tool"}
    if "profile" not in tools:
        body = tool_delta(0, "{}", "profile", name="inspect_csv") + event({}, "tool_calls")
    elif "query" not in tools:
        body = tool_delta(0, query.model_dump_json(), "query", name="aggregate_csv") + event({}, "tool_calls")
    else:
        answer = answer_from_tools(tools, query)
        body = event({"content": json.dumps(answer, ensure_ascii=False)}, "stop")
    return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                          content=body + "data: [DONE]\n\n")


async def compare(client, model, registry):
    original, previous, case = scenario()
    records = []
    for budget in (0, TEST_BUDGET):
        history = original.copy()
        memory = SessionMemory(previous_query=previous)
        trace = Trace()
        reply = partial(stream_reply, client, model, registry=registry, trace=trace,
                        max_steps=MAX_REQUESTS, final_only=True, context_budget=budget)
        answer = evidence = "未评分"
        abort = False
        try:
            turn = await chat_turn(history, case.question, reply, memory=memory, display=False)
        except (APIError, httpx.HTTPError) as exc:
            status = type(exc).__name__
            if getattr(exc, "status_code", None):
                status += f" HTTP {exc.status_code}"
            abort = True
        except (RuntimeError, ValueError) as exc:
            status = type(exc).__name__
        else:
            answer = check_answer(history[-1]["content"], case.expected)
            evidence = check_evidence(case, turn)
            status = "通过" if answer == evidence == "通过" else "未通过"
        records.append({
            "budget": budget, "requests": trace.requests, "status": status,
            "answer": answer, "evidence": evidence, "tokens": trace.token_stats(),
            "steps": [{"estimate": e.estimated_after, "prompt_tokens": e.prompt_tokens,
                       "completion_tokens": e.completion_tokens} for e in trace.events if not e.slot],
        })
        if abort:
            break
    return {"history_turns": (len(original) - 1) // 2, "id": case.id, "runs": records}


def report(result, mode, model):
    records = result["runs"]
    for row in records:
        stats = row["tokens"]
        measured = stats["prompt_tokens"] if stats["prompt_tokens"] is not None else "无完整数据"
        print(f"预算 {row['budget'] or '关闭'} ｜ {row['status']} ｜ 回答 {row['answer']} ｜ 工具证据 {row['evidence']}"
              f" ｜ 请求 {row['requests']} 次 ｜ 估算输入 {stats['estimated_after']} ｜ 实测输入 {measured}")
    ok = (len(records) == 2 and all(row["status"] == "通过" for row in records)
          and records[1]["tokens"]["dropped_turns"] > 0)
    if ok:
        before, after = (row["tokens"]["prompt_tokens"] for row in records)
        if before and after is not None:
            result["prompt_reduction"] = 1 - after / before
            print(f"本次追问累计输入 Token 减少 {result['prompt_reduction']:.1%}")
    now = datetime.now(timezone.utc)
    result.update(mode=mode, model=model, timestamp=now.isoformat())
    path = REPORT_DIR / f"context-{mode}-{now:%Y%m%dT%H%M%S%fZ}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("对照报告", path)
    return ok


async def run(live=False):
    if live:
        load_dotenv(DATA.parent / ".env")
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise SystemExit("在线对照需配置 DEEPSEEK_API_KEY。")
        model = os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"
        url, transport = "https://api.deepseek.com", None
        print(f"DeepSeek 对照，两组合计最多 {2 * MAX_REQUESTS} 次请求，可能产生费用。")
    else:
        key, model, url = "offline", "replay", "https://example.invalid"
        transport = httpx.MockTransport(replay)
        print("离线对照，预设工具选择，实际调用 MCP。仅报告本地估算。")
    async with (
        open_csv_mcp(DATA / "orders.csv") as registry,
        AsyncOpenAI(api_key=key, base_url=url, max_retries=0, timeout=60,
                    http_client=httpx.AsyncClient(transport=transport, follow_redirects=False)) as client,
    ):
        csv_tools = {name: registry[name] for name in ("inspect_csv", "aggregate_csv")}
        result = await compare(client, model, csv_tools)
    return report(result, "live" if live else "offline", model)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="模拟 49 轮历史后追问「只看电脑呢？」")
    parser.add_argument("--live", action="store_true", help="调用 DeepSeek，最多 8 次请求，会产生费用")
    try:
        if not asyncio.run(run(parser.parse_args().live)):
            raise SystemExit(1)
    except McpStartupError as exc:
        raise SystemExit(str(exc)) from None
