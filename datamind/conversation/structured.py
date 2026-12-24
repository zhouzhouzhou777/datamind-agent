"""CSV 结构化问答的公共格式与数值规则，不包含评测数据。"""

from datamind.tools.errors import CSV_ERROR_MESSAGES, error_signature

FORMAT = (
    "本轮为结构化统计，最终只输出一个 JSON 对象，不要标题、解释、代码块或额外字段。"
    "按原题指定列与等值条件调用 aggregate_csv，每题都重新统计。"
    '单值输出 {"value":数字}。普通分组输出 {"groups":{"组名":数字}}，列出所有实际分组。'
    '占比题同时查询总体与分组，输出 {"total":数字,"shares":{"组名":百分数}}，不带百分号。'
    "均值和百分数四舍五入到小数点后两位。count 只计目标列非空值，空组计数为 0。"
    '无匹配行输出 {"error":"no_match"}。目标列全空且无法计算时输出 {"error":"all_missing"}。'
    "部分分组无有效数值时该组填 null。不要编造补全、改换条件或省略分组。"
)

# 兼容旧接口：错误码 → 识别前缀。文案来源统一在 errors.CSV_ERROR_MESSAGES。
ERRORS = {code: error_signature(code) for code in CSV_ERROR_MESSAGES}


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 字段重复")
    return obj


def matches(actual, expected):
    """严格匹配键、空值和类型，避免 True == 1。"""
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and actual.keys() == expected.keys()
                and all(matches(actual[k], v) for k, v in expected.items()))
    if type(expected) in (int, float):
        return type(actual) in (int, float) and actual == expected
    return actual == expected


def rounded(value):
    return round(value, 2) if type(value) in (int, float) else value
