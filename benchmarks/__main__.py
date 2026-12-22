"""批量评测，默认离线。只有显式传入 --live 才读取密钥并访问模型。"""

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from functools import partial
from time import perf_counter

import httpx
from dotenv import load_dotenv
from openai import APIError, AsyncOpenAI

from datamind.chat import chat_turn, stream_reply
from datamind.mcp_client import McpStartupError, open_csv_mcp
from datamind.memory import SessionMemory
from datamind.messages import new_history
from datamind.trace import Trace

from .grading import DATA, check_answer, check_evidence, load_cases
from .replay import Replay

MAX_REQUESTS = 4
REPORT_DIR = DATA.parent / "outputs"
FORMAT = (
    "本轮为结构化评测，最终只输出一个 JSON 对象，不要标题、解释、代码块或额外字段。"
    "按原题指定列与等值条件调用 aggregate_csv，每题都重新统计。"
    '单值输出 {"value":数字}。普通分组输出 {"groups":{"组名":数字}}，列出所有实际分组。'
    '占比题同时查询总体与分组，输出 {"total":数字,"shares":{"组名":百分数}}，不带百分号。'
    "均值和百分数四舍五入到小数点后两位。count 只计目标列非空值，空组计数为 0。"
    '无匹配行输出 {"error":"no_match"}。目标列全空且无法计算时输出 {"error":"all_missing"}。'
    "部分分组无有效数值时该组填 null。不要编造补全、改换条件或省略分组。"
)


async def evaluate(cases, client, model, registry):
    """同一组追问共享上下文。只给模型传问题，参考查询和答案留在评分端。"""
    records = []
    session = None
    blocked = abort = False
    for case in cases:
        if session != case.session:
            session = case.session
            history = new_history(csv_enabled=True)
            history[0]["content"] += FORMAT
            memory = SessionMemory()
            blocked = False

        trace = Trace()
        reply = partial(stream_reply, client, model, registry=registry, trace=trace,
                        max_steps=MAX_REQUESTS, final_only=True)
        start = perf_counter()
        answer = evidence = "未评分"
        if abort or blocked:
            status = "未运行" if abort else "前轮中断"
        else:
            try:
                turn = await chat_turn(history, case.question, reply, memory=memory, display=False)
            except (APIError, httpx.HTTPError) as exc:
                # 鉴权、额度或网络异常时立即停发请求，报告只保留错误类型。
                status = type(exc).__name__
                if getattr(exc, "status_code", None):
                    status += f" HTTP {exc.status_code}"
                abort = True
            except (RuntimeError, ValueError):
                status = "执行中断"
                blocked = True
            else:
                answer = check_answer(history[-1]["content"], case.expected)
                evidence = check_evidence(case, turn)
                status = "通过" if answer == evidence == "通过" else "未通过"
        records.append({
            "id": case.id, "category": case.category, "session": session,
            "status": status, "answer": answer, "evidence": evidence,
            "requests": trace.requests, "retries": trace.retries,
            "elapsed_ms": round((perf_counter() - start) * 1000, 1),
        })
        if status != "通过" and trace.requests:
            print(f"{case.id}  {status} ｜ 回答 {answer} ｜ 工具证据 {evidence}", flush=True)
    return records


def summarize(records):
    return {
        "scheduled": len(records),
        "attempted": sum(row["requests"] > 0 for row in records),
        "scored": sum(row["answer"] != "未评分" for row in records),
        "answer_ok": sum(row["answer"] == "通过" for row in records),
        "evidence_ok": sum(row["evidence"] == "通过" for row in records),
        "passed": sum(row["status"] == "通过" for row in records),
        "requests": sum(row["requests"] for row in records),
        "retries": sum(row["retries"] for row in records),
    }


def report(records, mode, model):
    summary = summarize(records)
    groups = {}
    for category in dict.fromkeys(row["category"] for row in records):
        group = summarize([row for row in records if row["category"] == category])
        groups[category] = group
        print(f"{category}　{group['passed']}/{group['scheduled']}")
    print(f"通过 {summary['passed']}/{summary['scheduled']} ｜ 已评分 {summary['scored']} ｜ "
          f"回答正确 {summary['answer_ok']} ｜ 工具证据正确 {summary['evidence_ok']}")
    if mode == "live" and summary["scored"] == summary["scheduled"]:
        print(f"本次样本严格通过率 {summary['passed'] / summary['scheduled']:.1%}")
    source = "DeepSeek" if mode == "live" else "模拟模型"
    print(f"{source}请求 {summary['requests']} 次 ｜ 工具重试 {summary['retries']} 次")
    now = datetime.now(timezone.utc)
    result = {
        "mode": mode, "model": model, "timestamp": now.isoformat(),
        "summary": summary, "categories": groups, "cases": records,
    }
    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"benchmark-{mode}-{now:%Y%m%dT%H%M%S%fZ}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("逐题报告", path)
    return summary["passed"] == summary["scheduled"]


async def run(*, live=False, sample=False):
    cases = load_cases(sample)
    if live:
        load_dotenv(DATA.parent / ".env")
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise SystemExit("在线评测需配置 DEEPSEEK_API_KEY。")
        model = os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"
        url = "https://api.deepseek.com"
        transport = None
        print(f"DeepSeek 实测，共 {len(cases)} 题，最多 {len(cases) * MAX_REQUESTS} 次请求，可能产生费用。")
    else:
        key, model, url = "offline", "replay", "https://example.invalid"
        transport = httpx.MockTransport(Replay(cases))
        print(f"离线回放 {len(cases)} 题，预设工具选择，真实 MCP 统计。通过数不代表模型准确率。")
    async with (
        open_csv_mcp(DATA / "orders.csv") as registry,
        AsyncOpenAI(api_key=key, base_url=url, timeout=60, max_retries=0,
                    http_client=httpx.AsyncClient(transport=transport, follow_redirects=False)) as client,
    ):
        records = await evaluate(cases, client, model, registry)
    return report(records, "live" if live else "offline", model)


def main():
    parser = argparse.ArgumentParser(description="销售问答评测，默认离线运行全部 60 题")
    parser.add_argument("--sample", action="store_true", help="只用固定的 8 题，覆盖六类与一段三轮对话")
    parser.add_argument("--live", action="store_true", help="使用 DeepSeek，最多每题 4 次请求，会产生费用")
    args = parser.parse_args()
    try:
        if not asyncio.run(run(live=args.live, sample=args.sample)):
            raise SystemExit(1)
    except McpStartupError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
