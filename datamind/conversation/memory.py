"""一次提问保留工具调用的细节，跨轮只保留一份 CSV 查询条件。"""

import json
from dataclasses import dataclass, field

from datamind.tools.errors import is_error
from datamind.tools.registry import AggregateArgs

MAX_QUERY_CHARS = 1024


@dataclass(frozen=True)
class ToolStep:
    step: int
    tool_call_id: str
    name: str
    arguments: str
    result: str

    def aggregate_query(self):
        if self.name == "aggregate_csv":
            try:
                return AggregateArgs.model_validate_json(self.arguments)
            except ValueError:
                return None
        return None


@dataclass
class TurnMemory:
    """每个问题新建一份。重试过程由 Trace 记录，这里只收最终结果。"""

    steps: list[ToolStep] = field(default_factory=list)
    evidence_start: int = 0

    @property
    def evidence(self):
        """查错条件后保留旧步骤供追踪，核验、评分、记忆只采用重查的证据。"""
        return self.steps[self.evidence_start:]

    def record_batch(self, step, calls, results):
        by_id = {msg["tool_call_id"]: msg["content"] for msg in results}
        ids = {call["id"] for call in calls}
        if len(ids) != len(calls) or len(by_id) != len(results) or ids != by_id.keys():
            raise RuntimeError("工具调用与结果无法按 ID 一一配对。")
        for call in calls:
            function = call["function"]
            self.steps.append(ToolStep(
                step, call["id"], function["name"], function["arguments"], by_id[call["id"]],
            ))

    def verified_queries(self):
        """只从本轮已复算的聚合调用提取查询条件，不解析模型回答。"""
        for item in self.evidence:
            query = item.aggregate_query()
            if query is None or is_error(item.result):
                continue
            try:
                result = json.loads(item.result)
            except ValueError:
                continue
            if not isinstance(result, dict) or result.get("verified") is not True:
                continue
            if (result.get("column"), result.get("operation"), result.get("group_by")) != (
                query.column, query.operation, query.group_by,
            ):
                continue
            rows = result.get("results")
            if isinstance(rows, list) and rows and all(isinstance(row, dict) for row in rows):
                yield query, result


@dataclass
class SessionMemory:
    """每次打开 CSV 新建一份，与当前会话和数据集同寿命。"""

    previous_query: AggregateArgs | None = None

    def commit(self, turn):
        queries = [query for query, _ in turn.verified_queries()]
        if not queries:
            return

        # 同一问题可能既查分组又查总额。保留分组，不依赖并发调用的先后顺序。
        candidate = next((q for q in queries if q.group_by), queries[0])
        for query in queries:
            if (
                query.column != candidate.column
                or query.operation != candidate.operation
                or query.filters != candidate.filters
                or query.group_by not in (None, candidate.group_by)
            ):
                # 例如同时比较 4 月和 5 月。旧条件也不能代表这次比较。
                self.previous_query = None
                return
        self.previous_query = candidate if len(candidate.model_dump_json()) <= MAX_QUERY_CHARS else None

    def build_question(self, question):
        """只包装发给模型的本轮问题，原始问题照常写入 history。"""
        if self.previous_query is None:
            return question
        return json.dumps({
            "previous_query": self.previous_query.model_dump(),
            "question": question,
        }, ensure_ascii=False)

    def render(self):
        if self.previous_query is None:
            return "暂无可沿用的查询条件。"
        return "上次查询条件  " + self.previous_query.model_dump_json()
