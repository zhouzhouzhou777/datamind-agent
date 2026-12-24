"""只读取用户启动时选中的 CSV，模型提供列名和统计条件。"""

import csv
import io
import math
from pathlib import Path
from statistics import fmean

import pandas as pd

from .errors import CSV_ERROR_MESSAGES

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 50
MAX_GROUPS = 20
REFERENCE = {"sum": math.fsum, "mean": fmean, "min": min, "max": max}


class CsvError(ValueError):
    """可以直接展示给用户或模型的错误，不包含文件路径和单元格原文。"""

    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code

    @classmethod
    def known(cls, code):
        """按错误码抛出可被核验识别的业务错误，文案来自 errors.CSV_ERROR_MESSAGES。"""
        return cls(CSV_ERROR_MESSAGES[code], code=code)


def load_csv(path):
    """保留原始文本，避免把 001 变成 1，或把城市代码 NA 当成空值。"""
    path = Path(path)
    try:
        if path.suffix.lower() != ".csv" or not path.is_file():
            raise CsvError("请指定一个存在的本地 .csv 文件。")
        with path.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise CsvError("CSV 大小不能超过 5 MiB。")
        text = raw.decode("utf-8-sig")
        if "\x00" in text:
            raise CsvError("CSV 包含无效字符，请另存为 UTF-8。")
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        columns = [name.strip() for name in next(reader, [])]
        if not columns or len(columns) > MAX_COLUMNS:
            raise CsvError("CSV 需要表头，最多支持 50 列。")
        if any(not name or len(name) > 64 for name in columns) or len(set(columns)) != len(columns):
            raise CsvError("列名不能为空、重复或超过 64 个字符。")

        rows = []
        for row in reader:
            if not row:
                continue
            if len(row) != len(columns):
                raise CsvError(f"CSV 第 {reader.line_num} 行的字段数量与表头不一致。")
            if len(rows) >= MAX_ROWS:
                raise CsvError("CSV 最多支持 50000 行数据。")
            rows.append([cell.strip() or None for cell in row])
    except UnicodeDecodeError:
        raise CsvError("CSV 编码不正确，请使用 UTF-8 或 UTF-8 BOM。") from None
    except (OSError, csv.Error):
        raise CsvError("无法读取 CSV，请检查文件权限、引号和字段长度。") from None
    if not rows:
        raise CsvError("CSV 没有可分析的数据行。")
    return CsvDataset(pd.DataFrame(rows, columns=columns, dtype="string"))


def checked_value(series, operation, numeric=None):
    """Pandas 计算后，用原始非空值和 Python 标准库逐组复算。

    numeric 是整列预先解析好的数值版本（按行索引对齐），传入时不再重复解析文本。
    """
    raw = series.dropna()
    if operation == "count":
        value = int(series.count())
        reference = len(raw)
    elif operation not in REFERENCE:
        raise CsvError("不支持该统计方式。")
    elif raw.empty:
        return None
    else:
        numbers = numeric.loc[raw.index] if numeric is not None else pd.to_numeric(raw, errors="coerce")
        if numbers.isna().any() or not all(math.isfinite(x) for x in numbers):
            raise CsvError("目标列含非数字或非有限值，请检查列名或缩小筛选范围。")
        if any(abs(float(x)) >= 2**53 for x in numbers):
            raise CsvError("数值超出安全计算范围，请先换算单位。")
        value = float(numbers.agg(operation))
        reference = REFERENCE[operation](float(item) for item in raw)

    if abs(reference) >= 2**53 or not math.isclose(value, reference, rel_tol=1e-12, abs_tol=1e-12):
        raise CsvError("统计结果超出范围或复算不一致，已停止返回该结果。")
    return value


class CsvDataset:
    def __init__(self, frame):
        self.frame = frame
        self._numeric = {}              # 列名 → 数值版本，数据集只读，首次使用时解析一次

    def numeric(self, column):
        """整列的数值解析结果，无法解析的单元格为 NaN。多线程重复计算也只会得到同样的值。"""
        values = self._numeric.get(column)
        if values is None:
            values = pd.to_numeric(self.frame[column], errors="coerce")
            self._numeric[column] = values
        return values

    def inspect_csv(self):
        """查看当前 CSV 的行数、列名、推断类型、缺失和去重数量，不返回原始数据行。"""
        columns = []
        for name, series in self.frame.items():
            valid = series.dropna()
            kind = "文本"
            if valid.empty:
                kind = "空列"
            else:
                numbers = self.numeric(name).loc[valid.index]
                if numbers.notna().all() and all(math.isfinite(x) for x in numbers):
                    kind = "数值"
            columns.append({
                "name": name,
                "type": kind,
                "missing": int(series.isna().sum()),
                "unique": int(valid.nunique()),
            })
        return {"rows": len(self.frame), "columns": columns}

    def aggregate_csv(self, column, operation, filters=None, group_by=None):
        """按原文等值筛选后统计一列。最多 20 组，按值降序。count 计非空值，分组求和时可返回占比。"""
        data = self.frame
        filters = filters or {}
        required = {column, *filters}
        if group_by is not None:
            required.add(group_by)
        if not required.issubset(data.columns):
            raise CsvError("列名不存在，请先调用 inspect_csv 核对列名。")
        for name, value in filters.items():
            data = data[data[name] == value]
        if data.empty:
            raise CsvError.known("no_match")
        if operation != "count" and not data[column].notna().any():
            raise CsvError.known("all_missing")

        if group_by is None:
            groups = [(None, data)]
        else:
            labels = data[group_by]
            if labels.nunique(dropna=False) > MAX_GROUPS or labels.str.len().gt(80).any():
                raise CsvError("分组超过 20 组或组名超过 80 个字符，请缩小范围或更换分组列。")
            groups = data.groupby(group_by, dropna=False, sort=False)

        results = []
        numeric = self.numeric(column) if operation != "count" else None
        for label, group in groups:
            series = group[column]
            results.append({
                "group": None if pd.isna(label) else label,
                "value": checked_value(series, operation, numeric),
                "valid_rows": int(series.count()),
            })
        results.sort(key=lambda row: (row["value"] is None, -(row["value"] or 0)))
        missing = int(data[column].isna().sum())
        # 只有完整、非负且总和大于零的分组结果才适合展示构成占比。
        if group_by is not None and operation == "sum" and not missing:
            total = math.fsum(row["value"] for row in results)
            if total > 0 and all(row["value"] >= 0 for row in results):
                for row in results:
                    row["share_percent"] = round(row["value"] / total * 100, 2)
        return {
            "column": column,
            "operation": operation,
            "group_by": group_by,
            "matched_rows": len(data),
            "missing_rows": missing,
            "results": results,
            "verified": True,
        }
