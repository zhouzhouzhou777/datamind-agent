"""单轮执行轨迹。只保存调度信息，不保存对话、工具参数或结果。"""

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
    def reflection(self):
        return next((e.reflection for e in self.events if e.reflection), "")

    def render(self):
        if not self.events:
            return "暂无执行轨迹。"
        calls = len(self.events) - self.requests - self.retries
        lines = [f"模型请求 {self.requests} 次 ｜ 工具调用 {calls} 次 ｜ 额外重试 {self.retries} 次"]
        for e in self.events:
            label = f"第 {e.step} 步  模型"
            if e.slot:
                label = f"  {e.step}.{e.slot}  [{e.source}] {e.tool}  第 {e.attempt} 次尝试"
            lines.append(f"{label}  {e.status}  {e.elapsed_ms:.1f} ms")
        return "\n".join(lines)
