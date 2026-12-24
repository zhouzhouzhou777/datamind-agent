"""工具结果的错误约定集中在这里。

发给模型的 tool 消息只能是文本，所以仍用固定前缀标记失败；但判断、生成和
错误码映射都只走这里的函数，其他模块不再直接比较中文文案。
"""

ERROR_PREFIX = "错误："

# 可被核验和评测识别的 CSV 业务错误。文案只在这里定义一次，
# csv_analysis 抛出、structured/reflection/benchmarks 识别都引用同一份。
CSV_ERROR_MESSAGES = {
    "no_match": "没有符合条件的数据，请核对筛选条件，不能按 0 计算。",
    "all_missing": "匹配行的目标列全部为空，无法计算。",
}


class ToolConnectionError(ConnectionError):
    """工具的传输层断开（例如 MCP 子进程退出）。只读工具可以据此重试。"""


def tool_error(message):
    """生成一条发给模型的失败结果。"""
    return message if is_error(message) else ERROR_PREFIX + message


def is_error(text):
    return isinstance(text, str) and text.startswith(ERROR_PREFIX)


def error_signature(code):
    """错误码对应的识别前缀：前缀 + 文案第一句。后半句是给模型的建议，允许调整。"""
    return ERROR_PREFIX + CSV_ERROR_MESSAGES[code].split("，", 1)[0]


def error_code(text):
    """从工具结果中识别已知的 CSV 错误码，无法识别时返回 None。"""
    if not is_error(text):
        return None
    for code in CSV_ERROR_MESSAGES:
        if text.startswith(error_signature(code)):
            return code
    return None
