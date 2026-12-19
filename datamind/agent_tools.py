"""模型能看到工具说明，只有这里登记过的 Python 函数可以执行。"""

import asyncio
import inspect
import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .csv_analysis import CsvError

MAX_CONCURRENCY = 3
# 超时不会终止已经运行的同步函数，固定线程数可以限制它们占用的资源。
_SYNC_WORKERS = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY, thread_name_prefix="tool")


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SumArgs(ToolArgs):
    a: int | float
    b: int | float


class AverageArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


class CalculateMaxArgs(ToolArgs):
    numbers: list[int | float] = Field(min_length=1)


class AggregateArgs(ToolArgs):
    column: str = Field(min_length=1, max_length=64, description="待统计的列名，必须与表头一致")
    operation: Literal["sum", "mean", "min", "max", "count"]
    filters: dict[str, str] = Field(
        default_factory=dict, max_length=8,
        description='列名到文本值的映射，例如 {"月份":"5月"}，多个条件同时满足',
    )
    group_by: str | None = Field(default=None, min_length=1, max_length=64, description="可选分组列名")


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


def csv_registry(dataset):
    """在当前会话绑定数据集，不改全局注册表，也不给模型传入路径的权限。"""
    return {
        **REGISTRY,
        "inspect_csv": (dataset.inspect_csv, ToolArgs),
        "aggregate_csv": (dataset.aggregate_csv, AggregateArgs),
    }


def tool_definitions(registry):
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": function.__doc__,
                "parameters": schema.model_json_schema(),
            },
        }
        for name, (function, schema) in registry.items()
    ]


TOOLS = tool_definitions(REGISTRY)


async def execute_tool(name, arguments, *, registry=REGISTRY):
    """把结果或可供模型纠错的错误信息作为文本返回。"""
    if name not in registry:
        return "错误：工具不存在，请选择已提供的工具。"
    function, schema = registry[name]
    try:
        kwargs = schema.model_validate_json(arguments).model_dump()
    except ValidationError:
        return "错误：请按工具定义检查 JSON、参数名、类型和取值。"

    try:
        if inspect.iscoroutinefunction(function):
            result = await function(**kwargs)
        else:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(_SYNC_WORKERS, partial(function, **kwargs))
        if isinstance(result, str):
            return result
        return json.dumps(result, allow_nan=False, ensure_ascii=False)
    except CsvError as exc:
        return f"错误：{exc}"
    except (OverflowError, ValueError):
        return "错误：计算结果超出支持的数值范围。"
