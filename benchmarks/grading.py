"""分开核对最终回答和本轮工具证据。两者都符合才通过。"""

import json
import math
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from datamind.agent_tools import AggregateArgs
from datamind.memory import TurnMemory

DATA = Path(__file__).resolve().parent
SAMPLE_IDS = ("A02", "B03", "C01", "D01", "E01", "F01", "F02", "F03")
ERRORS = {
    "no_match": "错误：没有符合条件的数据",
    "all_missing": "错误：匹配行的目标列全部为空",
}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    id: str
    category: str
    session: str
    question: str
    query: AggregateArgs
    expected: dict


def load_cases(sample=False):
    lines = (DATA / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    cases = [Case.model_validate_json(line) for line in lines]
    by_id = {case.id: case for case in cases}
    if len(cases) != 60 or len(by_id) != len(cases):
        raise ValueError("评测集应有 60 个唯一题号。")
    return [by_id[key] for key in SAMPLE_IDS] if sample else cases


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 字段重复")
    return obj


def matches(actual, expected):
    """严格匹配键、空值和类型，避免 True == 1。题库约定数值最多两位小数。"""
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(matches(actual[k], v) for k, v in expected.items()))
    if type(expected) in (int, float):
        return type(actual) in (int, float) and actual == expected
    return actual == expected


def check_answer(text, expected):
    try:
        answer = json.loads(text, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return "JSON 无效"
    if not isinstance(answer, dict) or answer.keys() != expected.keys():
        return "字段不符"
    return "通过" if matches(answer, expected) else "答案不符"


def check_error(case, turn):
    # 错误消息不能进入 verified_queries，需单独核对实际调用参数与错误类型。
    for step in turn.steps:
        if step.name != "aggregate_csv":
            continue
        try:
            query = AggregateArgs.model_validate_json(step.arguments)
        except ValueError:
            continue
        if query == case.query and step.result.startswith(ERRORS[case.expected["error"]]):
            return "通过"
    return "缺少对应的空结果或全空列错误"


def check_groups(rows, expected):
    groups = {}
    for row in rows:
        label = row.get("group")
        if not isinstance(label, str) or label in groups or "value" not in row:
            return False
        groups[label] = rounded(row["value"])
    if "shares" not in expected:
        return matches(groups, expected["groups"])
    if any(type(value) not in (int, float) or value < 0 for value in groups.values()):
        return False
    total = expected["total"]
    if total <= 0 or not matches(math.fsum(groups.values()), total):
        return False
    shares = {name: round(value / total * 100, 2) for name, value in groups.items()}
    reported = {row["group"]: row.get("share_percent") for row in rows}
    return matches(shares, expected["shares"]) and matches(reported, shares)


def check_evidence(case: Case, turn: TurnMemory):
    expected = case.expected
    if "error" in expected:
        return check_error(case, turn)

    # 占比还需同一筛选条件下的总额，防止使用了错误的分母。
    total_query = case.query.model_copy(update={"group_by": None})
    total_ok = "shares" not in expected
    found = result_ok = False
    for query, result in turn.verified_queries():
        rows = result["results"]
        if not total_ok and query == total_query and len(rows) == 1:
            total_ok = matches(rows[0].get("value"), expected["total"])
        if query != case.query:
            continue
        found = True
        if "value" in expected:
            if len(rows) == 1 and matches(rounded(rows[0].get("value")), expected["value"]):
                result_ok = True
        elif check_groups(rows, expected):
            result_ok = True

    if not found:
        return "缺少匹配的查询"
    if not result_ok:
        return "工具结果不符"
    return "通过" if total_ok else "缺少同条件总额"


def rounded(value):
    return round(value, 2) if type(value) in (int, float) else value
