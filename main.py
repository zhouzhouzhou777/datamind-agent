"""DataMind 命令行入口。运行 python main.py --help 查看离线演示。"""

import argparse
import asyncio
import os
import signal
from contextlib import nullcontext
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openai import APIError, APIStatusError, AsyncOpenAI

from datamind.agent_tools import REGISTRY, RemoteTool, csv_registry
from datamind.chat import chat_turn, stream_reply
from datamind.context import DEFAULT_CONTEXT_BUDGET
from datamind.csv_analysis import CsvError, load_csv
from datamind.mcp_client import McpStartupError, open_csv_mcp
from datamind.memory import SessionMemory
from datamind.messages import new_history, print_history
from datamind.trace import Trace


def read_question():
    # 两轮之间没有执行中的请求。让 Ctrl+C 立即中断主线程的 input，随后正常关闭会话。
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return input("你 > ").strip()
    except (KeyboardInterrupt, EOFError):
        print("\n对话结束。")
        return "/exit"
    finally:
        signal.signal(signal.SIGINT, previous)


async def interactive(reply, *, registry=REGISTRY, csv_enabled=False, trace=None, reflect=False):
    history = new_history(csv_enabled=csv_enabled, structured=reflect)
    memory = SessionMemory() if csv_enabled else None
    trace = trace if trace is not None else Trace()
    print("输入问题开始对话。/tools 查看工具，/trace 查看上轮轨迹，/history 查看历史，"
          "/memory 查看查询条件，/clear 清空，/exit 退出。")
    while True:
        question = read_question()
        if not question:
            continue
        if question == "/exit":
            return
        if question == "/tools":
            for name, entry in registry.items():
                source = "MCP" if isinstance(entry, RemoteTool) else "本地函数"
                print(f"[{source}] {name}")
            continue
        if question == "/history":
            print_history(history)
            continue
        if question == "/trace":
            print(trace.render())
            continue
        if question == "/memory":
            print(memory.render() if memory is not None else "加载 CSV 后可使用查询记忆。")
            continue
        if question == "/clear":
            history = new_history(csv_enabled=csv_enabled, structured=reflect)
            memory = SessionMemory() if csv_enabled else None
            trace.events.clear()
            print("已清空对话、查询记忆和轨迹，保留系统提示。")
            continue

        trace.events.clear()
        print("DataMind > ", end="", flush=True)
        try:
            await chat_turn(history, question, reply, memory=memory)
            print()
        except APIStatusError as exc:
            hints = {
                401: "请检查本机 .env 中的 DEEPSEEK_API_KEY。",
                402: "请检查 DeepSeek 账户余额。",
                429: "请求过于频繁，请稍后重试。",
            }
            hint = hints.get(exc.status_code, "请检查模型配置或稍后重试。")
            print(f"\n请求失败（HTTP {exc.status_code}）。{hint}本轮未保存。")
        except (APIError, httpx.HTTPError, ValueError):
            print("\n网络或响应异常，本轮未保存，请重试。")
        except RuntimeError as exc:
            print(f"\n{exc}本轮未保存。")


async def chat_session(client, model, tools, *, csv_enabled, reflect=False,
                       context_budget=DEFAULT_CONTEXT_BUDGET):
    # MCP 的连接、提问和关闭都在同一任务中进行，整个会话只启动一次服务。
    async with tools as registry:
        trace = Trace()
        if csv_enabled:
            print("在线分析会将列名、筛选条件、分组值和统计结果发给 DeepSeek。")
        if reflect:
            print("结构化统计模式，只显示核验通过的 JSON。纠错最多追加 2 次模型请求，可用 /trace 查看。")
        policy = f"每次请求输入预算约 {context_budget} Token" if context_budget else "已关闭历史压缩"
        print(f"DataMind · {model}｜会话上下文将发送给 DeepSeek，{policy}。")

        def reply(messages, *, turn=None):
            return stream_reply(client, model, messages, registry=registry, trace=trace,
                                turn=turn, reflect=reflect, context_budget=context_budget)

        await interactive(reply, registry=registry, csv_enabled=csv_enabled, trace=trace, reflect=reflect)


async def run_online(key, model, tools, *, csv_enabled, evaluate=False, reflect=False,
                     context_budget=DEFAULT_CONTEXT_BUDGET):
    async with AsyncOpenAI(
        api_key=key, base_url="https://api.deepseek.com", timeout=60, max_retries=0,
        http_client=httpx.AsyncClient(follow_redirects=False),
    ) as client:
        if evaluate:
            from examples.evaluate import evaluate_sales

            print("在线评测 · 仅使用示例 CSV，共两轮，每轮最多 4 次 DeepSeek 请求。")
            if not await evaluate_sales(client, model):
                raise SystemExit("在线评测未全部通过。")
        else:
            await chat_session(client, model, tools, csv_enabled=csv_enabled, reflect=reflect,
                               context_budget=context_budget)


def main():
    parser = argparse.ArgumentParser(description="DataMind 多轮对话")
    demos = parser.add_mutually_exclusive_group()
    demos.add_argument("--demo", action="store_true", help="离线查看两轮请求和预设回答")
    demos.add_argument("--demo-tools", action="store_true", help="离线查看工具调用和重复调用检测")
    demos.add_argument("--demo-concurrency", action="store_true", help="离线比较串行和并发工具的耗时")
    demos.add_argument("--demo-csv", action="store_true", help="离线分析示例销售数据")
    demos.add_argument("--demo-mcp", action="store_true", help="通过真实 MCP 子进程离线分析示例数据")
    demos.add_argument("--eval", action="store_true", help="离线回放两轮 CSV 问答，验证重试并查看执行轨迹")
    demos.add_argument("--eval-live", action="store_true", help="用示例 CSV 实测 DeepSeek，最多 8 次请求，会产生费用")
    demos.add_argument("--csv", type=Path, metavar="FILE", help="在线分析指定 CSV，工具结果将发送给模型")
    demos.add_argument("--mcp-csv", type=Path, metavar="FILE", help="通过本地 MCP 服务在线分析指定 CSV")
    parser.add_argument("--reflect", action="store_true", help="对 CSV 统计的 JSON 回答进行核验，最多纠错一次")
    parser.add_argument("--context-budget", type=int, metavar="N",
                        help=f"交互对话每次请求的估算输入 Token 上限，默认 {DEFAULT_CONTEXT_BUDGET}，0 关闭压缩")
    args = parser.parse_args()
    if args.context_budget is None:
        args.context_budget = DEFAULT_CONTEXT_BUDGET
    elif args.context_budget < 0:
        parser.error("--context-budget 必须是非负整数。")
    elif any((args.demo, args.demo_tools, args.demo_concurrency, args.demo_csv,
              args.demo_mcp, args.eval, args.eval_live)):
        parser.error("--context-budget 仅适用于交互对话。")
    if args.reflect and not (args.csv or args.mcp_csv):
        parser.error("--reflect 需与 --csv 或 --mcp-csv 一起使用。")
    if args.eval:
        from examples.evaluate import offline

        try:
            if not asyncio.run(offline()):
                raise SystemExit("离线评测未全部通过。")
        except McpStartupError as exc:
            raise SystemExit(str(exc)) from None
        return
    if args.demo:
        from examples.demo_chat import demo

        asyncio.run(demo())
        return
    if args.demo_tools:
        from examples.demo_tools import demo

        asyncio.run(demo())
        return
    if args.demo_concurrency:
        from examples.demo_concurrency import demo

        asyncio.run(demo())
        return
    if args.demo_csv or args.demo_mcp:
        from examples.demo_csv import demo

        try:
            asyncio.run(demo(use_mcp=args.demo_mcp))
        except McpStartupError as exc:
            raise SystemExit(str(exc)) from None
        return

    tools = nullcontext(REGISTRY)
    if args.csv is not None:
        try:
            dataset = load_csv(args.csv)
        except CsvError as exc:
            parser.error(str(exc))
        tools = nullcontext(csv_registry(dataset))
        print(f"已加载 {len(dataset.frame)} 行。")
    elif args.mcp_csv is not None:
        tools = open_csv_mcp(args.mcp_csv)
    load_dotenv(Path(__file__).with_name(".env"))
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise SystemExit("请在项目的 .env 中设置 DEEPSEEK_API_KEY，或运行 python main.py --demo。")
    model = os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"
    try:
        asyncio.run(run_online(
            key, model, tools, csv_enabled=bool(args.csv or args.mcp_csv), evaluate=args.eval_live,
            reflect=args.reflect, context_budget=args.context_budget,
        ))
    except McpStartupError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\n对话结束。")
