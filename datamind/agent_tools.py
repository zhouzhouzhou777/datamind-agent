"""模型能看到工具说明，只有这里登记过的 Python 函数可以执行。"""

import json
import math
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SumArgs(ToolArgs):
    a: int | float
    b: int | float


class AverageArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


class CalculateMaxArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


def calculate_sum(a, b):
    """计算两个数字的和。"""
    return a + b


def calculate_average(numbers):
    """计算一组数字的算术平均值。"""
    return math.fsum(numbers) / len(numbers)


def calculate_max(numbers):
    """查出一组数字的最大值"""
    return max(numbers)


def get_current_time():
    """获取运行程序的电脑的当前时间，包含时区偏移。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


# 用同一份参数定义生成工具说明和校验实际输入。
REGISTRY = {
    "calculate_sum": (calculate_sum, SumArgs),
    "calculate_average": (calculate_average, AverageArgs),
    "get_current_time": (get_current_time, ToolArgs),
    "calculate_max": (calculate_max, CalculateMaxArgs),
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": function.__doc__,
            "parameters": schema.model_json_schema(),
        },
    }
    for name, (function, schema) in REGISTRY.items()
]


def execute_tool(name, arguments):
    """把结果或可供模型纠错的错误信息作为文本返回。"""
    if name not in REGISTRY:
        return "错误：工具不存在，请选择已提供的工具。"
    function, schema = REGISTRY[name]
    try:
        args = schema.model_validate_json(arguments)
        result = function(**args.model_dump())
        if isinstance(result, str):
            return result
        return json.dumps(result, allow_nan=False)
    except ValidationError:
        return "错误：请按工具定义检查 JSON、参数名、类型和取值。"
    except (OverflowError, ValueError):
        return "错误：计算结果超出支持的数值范围。"
