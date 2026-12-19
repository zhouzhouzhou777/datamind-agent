"""命令行入口。运行 python main.py --demo 可离线体验两轮对话。"""

import argparse
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv
from openai import APIError, APIStatusError, OpenAI

from chat import chat_turn, stream_reply
from messages import new_history, print_history


def demo():
    print("DataMind · 离线演示｜回复为预设文本，不会发送网络请求。")
    history = new_history()
    examples = [
        ("4 月上海 80 万，5 月上海 20 万、北京 60 万。合计哪个城市最高？",
         ["上海最高，", "合计 80 + 20 = 100 万。"]),
        ("只看五月呢？", ["北京最高，", "60 万，高于上海的 20 万。"]),
    ]
    for question, parts in examples:
        def replay(request):
            print(f"本轮请求有 {len(request)} 条消息")
            print_history(request)
            print("本轮回复 → ", end="")
            return parts

        chat_turn(history, question, replay)
        print("\n")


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
    parser.add_argument("--demo", action="store_true", help="离线查看两轮请求和预设回答")
    if parser.parse_args().demo:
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
