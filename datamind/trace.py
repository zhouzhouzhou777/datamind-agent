"""单轮执行轨迹。只保存调度信息和用量，不保存对话、工具参数或结果。"""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter


@dataclass
class Event:
    step: int
    slot: int = 0  # 0 表示请求模型，1 起表示同一批工具中的位置。
    tool: str = ""
    source: str = ""
    attempt: int = 1
    status: str = "中断"
    elapsed_ms: float = 0
    reflection: str = ""
    estimated_before: int = 0
    estimated_after: int = 0
    dropped_turns: int = 0
    summarized_turns: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

    def record_usage(self, usage):
        """流式用量是单次请求的快照，只取最后一份完整值，不能按片段相加。"""
        if self.slot or usage is None:
            return
        if isinstance(usage, dict):
            prompt = usage.get("prompt_tokens")
            completion = usage.get("completion_tokens")
        else:
            prompt = getattr(usage, "prompt_tokens", None)
            completion = getattr(usage, "completion_tokens", None)
        if all(type(n) is int and n >= 0 for n in (prompt, completion)):
            self.prompt_tokens = prompt
            self.completion_tokens = completion


class Trace:
    def __init__(self):
        self.events = []

    @contextmanager
    def track(self, step, *, slot=0, tool="", source="", attempt=1):
        event = Event(step, slot, tool, source, attempt)
        self.events.append(event)
        start = perf_counter()
        try:
            yield event
        except (asyncio.CancelledError, GeneratorExit):
            event.status = "取消"
            raise
        finally:
            event.elapsed_ms = (perf_counter() - start) * 1000

    @property
    def requests(self):
        return sum(e.slot == 0 for e in self.events)

    @property
    def retries(self):
        return sum(e.attempt > 1 for e in self.events)

    @property
    def tool_calls(self):
        return sum(e.slot > 0 and e.attempt == 1 for e in self.events)

    @property
    def reflection(self):
        return next((e.reflection for e in self.events if e.reflection), "")

    def token_stats(self):
        """每次请求都要计算输入量；同一轮历史被多次压缩时，记录单次最大轮数。"""
        models = [e for e in self.events if e.slot == 0]
        reported = [e for e in models if e.prompt_tokens is not None and e.completion_tokens is not None]
        complete = len(reported) == len(models) > 0
        return {
            "estimated_before": sum(e.estimated_before for e in models),
            "estimated_after": sum(e.estimated_after for e in models),
            "dropped_turns": max((e.dropped_turns for e in models), default=0),
            "summarized_turns": max((e.summarized_turns for e in models), default=0),
            "usage_requests": len(reported),
            "prompt_tokens": sum(e.prompt_tokens for e in reported) if complete else None,
            "completion_tokens": sum(e.completion_tokens for e in reported) if complete else None,
        }

    def render(self):
        if not self.events:
            return "暂无执行轨迹。"
        lines = [f"模型请求 {self.requests} 次 ｜ 工具调用 {self.tool_calls} 次 ｜ 额外重试 {self.retries} 次"]
        for e in self.events:
            label = f"第 {e.step} 步  模型"
            if e.slot:
                label = f"  {e.step}.{e.slot}  [{e.source}] {e.tool}  第 {e.attempt} 次尝试"
            lines.append(f"{label}  {e.status}  {e.elapsed_ms:.1f} ms")
        stats = self.token_stats()
        if stats["estimated_before"]:
            lines.append(f"本轮输入 Token 估算　压缩前 {stats['estimated_before']} → 发送时 {stats['estimated_after']}")
        if stats["dropped_turns"]:
            lines.append(f"单次最多省略 {stats['dropped_turns']} 轮原文，最多摘要 {stats['summarized_turns']} 轮")
        if stats["prompt_tokens"] is not None:
            lines.append(f"服务端 Token 用量　输入 {stats['prompt_tokens']} ｜ 输出 {stats['completion_tokens']}")
        elif self.requests:
            lines.append(f"服务端 Token 用量不完整（{stats['usage_requests']}/{self.requests} 次请求返回用量）")
        return "\n".join(lines)
