"""在 CSV 结构化回答提交前，用当前问题和工具记录核验草稿。"""

import json
import math
import re
from enum import Enum

from datamind.conversation.memory import TurnMemory
from datamind.conversation.structured import matches, rounded, unique_fields
from datamind.tools.errors import error_code, is_error

REPAIR_STEPS = 2  # 一次补查 + 一次重新回答


class Issue(Enum):
    MONTH = "月份条件不符。按原问题指定的月份重新调用 aggregate_csv。"
    QUERY = "缺少可用的统计结果或查询条件冲突。按原题重查一次，确保指标和分组一致。"
    TOTAL = "缺少相同条件的总额。保留分组结果，去掉 group_by 补查总额。"
    FORMAT = "最终输出必须是约定的单个 JSON 对象，不能包含重复键或额外文字。"
    VALUE = "数值、分组或空值与工具结果不符。逐项核对已有结果，重新输出完整 JSON。"

    @property
    def feedback(self):
        return "【核验反馈】" + self.value + "仅修正当前问题，不要更换统计口径。"


class ReflectionError(RuntimeError):
    """草稿经过一次修正仍未通过核验。"""


_MONTH_PATTERNS = (
    re.compile(r"(?<!\d)(0?[1-9]|1[0-2])\s*月"),                       # 5月、05 月、2026年5月
    re.compile(r"(?<!\d)\d{4}\s*[-/.]\s*(0?[1-9]|1[0-2])(?!\d)"),     # 2026-05、2026/5、2026-05-01
)


def months_in(text):
    """提取文本中出现的月份并归一化为整数，05月与5月视为同一个月。"""
    if not isinstance(text, str):
        return set()
    return {int(m) for pattern in _MONTH_PATTERNS for m in pattern.findall(text)}


def filter_months(filters):
    """不依赖列名：月份可能放在“月份”“month”“日期”等任意列里。"""
    found = set()
    for value in filters.values():
        found |= months_in(value)
    return found


def question_context(message):
    """从临时消息中取出原问题，短追问可以沿用上次的月份。返回 (问题, 月份整数或 None)。"""
    previous = {}
    if message.startswith("{"):
        try:
            data = json.loads(message)
            filters = data["previous_query"]["filters"]
            if isinstance(filters, dict) and isinstance(data["question"], str):
                previous = filters
                message = data["question"]
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
    months = months_in(message)
    month = next(iter(months)) if len(months) == 1 else None
    if not months and any(
        word in message for word in ("只看", "其中", "不变", "沿用", "仍然", "同样")
    ):
        inherited = filter_months(previous)
        month = next(iter(inherited)) if len(inherited) == 1 else None
    return message, month


def check_shares(answer, query, result, values, verified):
    if query.operation != "sum" or not query.group_by:
        return Issue.QUERY
    overall = query.model_copy(update={"group_by": None})
    totals = [r["results"][0].get("value") for q, r in verified if q == overall and len(r["results"]) == 1]
    if not totals:
        return Issue.TOTAL
    total = totals[-1]
    if (type(total) not in (float, int) or total <= 0 or result.get("missing_rows")
            or any(v is None or v < 0 for v in values.values())
            or not math.isclose(math.fsum(values.values()), total, rel_tol=1e-12, abs_tol=1e-12)):
        return Issue.QUERY
    percentages = {label: round(value / total * 100, 2) for label, value in values.items()}
    reported = {row["group"]: row.get("share_percent") for row in result["results"]}
    if not matches(reported, percentages):
        return Issue.QUERY
    if not matches(answer, {"total": total, "shares": percentages}):
        return Issue.VALUE
    return None


def review(message: str, draft: str, turn: TurnMemory) -> Issue | None:
    """只核验一项统计及其可选总额。不接收题号、参考查询或标准答案。"""
    question, month = question_context(message)
    verified = list(turn.verified_queries())
    # 必须有目标月份的工具证据，不能仅靠总额相同放行。
    errors = []
    for step in turn.evidence:
        if is_error(step.result) and (query := step.aggregate_query()) is not None:
            if (code := error_code(step.result)) is not None:
                errors.append((query, code))
    queries = [q for q, _ in verified] + [q for q, _ in errors]
    if not queries:
        return Issue.QUERY
    if month and any(filter_months(q.filters) != {month} for q in queries):
        return Issue.MONTH
    try:
        answer = json.loads(draft, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return Issue.FORMAT
    if not isinstance(answer, dict):
        return Issue.FORMAT

    if not verified:
        if any(error != errors[0] for error in errors):
            return Issue.QUERY
        return None if answer == {"error": errors[-1][1]} else Issue.VALUE

    # 在一批或多批调用中找到分组统计，允许同时查询相同条件的总额。
    query, result = next(((q, r) for q, r in verified if q.group_by), verified[-1])
    overall = query.model_copy(update={"group_by": None})
    if errors or any(q not in (query, overall) for q in queries):
        return Issue.QUERY
    rows = result["results"]
    values = {}
    for row in rows:
        name = row.get("group")
        value = row.get("value")
        if "value" not in row or (value is not None and (
                type(value) not in (int, float) or not math.isfinite(value))):
            return Issue.QUERY
        if (query.group_by and not isinstance(name, str)) or (not query.group_by and name is not None):
            return Issue.QUERY
        if name in values:
            return Issue.QUERY
        values[name] = value

    if "shares" in answer or "占比" in question or "百分比" in question:
        return check_shares(answer, query, result, values, verified)
    if query.group_by:
        expected = {"groups": {name: rounded(value) for name, value in values.items()}}
    elif len(rows) == 1 and None in values:
        expected = {"value": rounded(values[None])}
    else:
        return Issue.QUERY
    return None if matches(answer, expected) else Issue.VALUE
