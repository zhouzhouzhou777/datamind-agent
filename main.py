"""DataMind 的命令行入口。可用 --demo 或 --demo-tools 运行离线演示。"""

import argparse
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openai import APIError, APIStatusError, OpenAI

from datamind.chat import chat_turn, stream_reply
from datamind.messages import new_history, print_history


def interactive(reply):
    history = new_history()
    print("输入问题开始对话。/history 查看历史，/clear 清空历史，/exit 退出。")
    while True:
        question = input("你 > ").strip()
        if not question:
            continue
        if question == "/exit":
            return
        if question == "/history":
            print_history(history)
            continue
        if question == "/clear":
            history = new_history()
            print("已清空对话，保留系统提示。")
            continue

        print("DataMind > ", end="", flush=True)
        try:
            chat_turn(history, question, reply)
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


def main():
    parser = argparse.ArgumentParser(description="DataMind 多轮对话")
    demos = parser.add_mutually_exclusive_group()
    demos.add_argument("--demo", action="store_true", help="离线查看两轮请求和预设回答")
    demos.add_argument("--demo-tools", action="store_true", help="离线查看工具调用和重复调用检测")
    args = parser.parse_args()
    if args.demo:
        from examples.demo_chat import demo

        demo()
        return
    if args.demo_tools:
        from examples.demo_tools import demo

        demo()
        return

    load_dotenv(Path(__file__).with_name(".env"))
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise SystemExit("请在项目的 .env 中设置 DEEPSEEK_API_KEY，或运行 python main.py --demo。")
    model = os.getenv("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"
    print(f"DataMind · {model}｜每次提问会将当前会话历史发送给 DeepSeek。")
    with OpenAI(api_key=key, base_url="https://api.deepseek.com", timeout=60, max_retries=0) as client:
        def reply(messages):
            return stream_reply(client, model, messages)

        interactive(reply)


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\n对话结束。")
