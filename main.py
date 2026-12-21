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
from datamind.csv_analysis import CsvError, load_csv
from datamind.mcp_client import McpStartupError, open_csv_mcp
from datamind.messages import new_history, print_history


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


async def interactive(reply, *, registry=REGISTRY, csv_enabled=False):
    history = new_history(csv_enabled=csv_enabled)
    print("输入问题开始对话。/tools 查看工具，/history 查看历史，/clear 清空历史，/exit 退出。")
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
        if question == "/clear":
            history = new_history(csv_enabled=csv_enabled)
            print("已清空对话，保留系统提示。")
            continue

        print("DataMind > ", end="", flush=True)
        try:
            await chat_turn(history, question, reply)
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


async def online(key, model, tools, *, csv_enabled):
    # MCP 的连接、提问和关闭都在同一任务中进行，整个会话只启动一次服务。
    async with tools as registry, AsyncOpenAI(
        api_key=key, base_url="https://api.deepseek.com", timeout=60, max_retries=0
    ) as client:
        if csv_enabled:
            print("在线分析会将列名、分组值和统计结果发给 DeepSeek。")
        print(f"DataMind · {model}｜每次提问会将当前会话历史发送给 DeepSeek。")

        def reply(messages):
            return stream_reply(client, model, messages, registry=registry)

        await interactive(reply, registry=registry, csv_enabled=csv_enabled)


def main():
    parser = argparse.ArgumentParser(description="DataMind 多轮对话")
    demos = parser.add_mutually_exclusive_group()
    demos.add_argument("--demo", action="store_true", help="离线查看两轮请求和预设回答")
    demos.add_argument("--demo-tools", action="store_true", help="离线查看工具调用和重复调用检测")
    demos.add_argument("--demo-concurrency", action="store_true", help="离线比较串行和并发工具的耗时")
    demos.add_argument("--demo-csv", action="store_true", help="离线分析示例销售数据")
    demos.add_argument("--demo-mcp", action="store_true", help="通过真实 MCP 子进程离线分析示例数据")
    demos.add_argument("--csv", type=Path, metavar="FILE", help="在线分析指定 CSV，工具结果将发送给模型")
    demos.add_argument("--mcp-csv", type=Path, metavar="FILE", help="通过本地 MCP 服务在线分析指定 CSV")
    args = parser.parse_args()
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
        asyncio.run(online(key, model, tools, csv_enabled=bool(args.csv or args.mcp_csv)))
    except McpStartupError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\n对话结束。")
