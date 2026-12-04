"""导出层（export）。

职责：把交易集合按 month/category/type 组合过滤后，序列化为 CSV 或 JSON 文本；并
提供与 storage 同款的崩溃安全原子写落盘。

依赖方向：export -> model + stats（复用 stats.filter_transactions 做过滤，绝不
重新实现过滤逻辑）。**不 import cli**（保持依赖无环）。

金额精度红线（A2）：
    - CSV 的 amount 列用 model.cents_to_display 输出「2 位小数字符串」（走 Decimal，
      绝不 float）。
    - JSON 的 amount 字段直接输出「整数分」(int)，无损保留精度，反序列化可精确重建。

序列化核心是纯函数（返回字符串），唯一的 I/O 是 write_export（同目录临时文件 +
fsync + os.replace 原子替换，与 storage 同款模式）。
"""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from typing import Iterable, List, Optional

from . import stats
from .model import Transaction, cents_to_display

# 导出的列顺序（CSV 表头 / JSON 对象字段顺序均以此为准）。
EXPORT_COLUMNS = ("id", "date", "type", "amount", "category", "note")


def _filtered_sorted(
    expenses: Iterable[Transaction],
    *,
    month: Optional[str],
    category: Optional[str],
    type: Optional[str],
) -> List[Transaction]:
    """复用 stats.filter_transactions 过滤，再按 (date, id) 做确定性排序。

    过滤逻辑一律走 stats（RF-1 分类大小写/空白不敏感、month/type 组合过滤），本模块
    绝不重复实现过滤。
    """
    filtered = stats.filter_transactions(
        expenses, month=month, category=category, type=type
    )
    return sorted(filtered, key=lambda t: (t.date, t.id))


def export_csv(
    expenses: Iterable[Transaction],
    *,
    month: Optional[str] = None,
    category: Optional[str] = None,
    type: Optional[str] = None,
) -> str:
    """把（过滤后的）交易导出为 CSV 文本字符串（纯函数，无 I/O）。

    列：id,date,type,amount,category,note。amount 为 2 位小数字符串（经
    model.cents_to_display，绝不 float）。行顺序按 (date, id) 确定性排序。

    使用标准库 csv 模块并显式管理换行（``io.StringIO`` + 统一 ``\\n``），保证跨平台
    输出稳定、可重算。
    """
    rows = _filtered_sorted(expenses, month=month, category=category, type=type)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(EXPORT_COLUMNS))
    for txn in rows:
        writer.writerow(
            [
                txn.id,
                txn.date,
                txn.type,
                cents_to_display(txn.amount_cents),  # 2 位小数字符串，非 float。
                txn.category,
                txn.note,
            ]
        )
    return buffer.getvalue()


def export_json(
    expenses: Iterable[Transaction],
    *,
    month: Optional[str] = None,
    category: Optional[str] = None,
    type: Optional[str] = None,
) -> str:
    """把（过滤后的）交易导出为 JSON 数组文本（纯函数，无 I/O）。

    每条记录含 id/date/type/amount/category/note；其中 ``amount`` 为**整数分**(int)，
    无损保留精度（区别于 CSV 的展示字符串）。行顺序按 (date, id) 确定性排序。
    """
    rows = _filtered_sorted(expenses, month=month, category=category, type=type)
    records = [
        {
            "id": txn.id,
            "date": txn.date,
            "type": txn.type,
            "amount": txn.amount_cents,  # 整数分，无损保留精度。
            "category": txn.category,
            "note": txn.note,
        }
        for txn in rows
    ]
    return json.dumps(records, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# B2（v1.6.0）：图表数据序列的整数分序列化（JSON/CSV）。
#
# 与交易导出不同，图表数据保留**整数分**(int) 原始精度（不转 2 位小数展示字符串）——绘图端
# 需要可精确重算的原始整数。序列化核心是纯函数（返回字符串），落盘复用**既有**的
# :func:`write_export`（同目录临时文件 + fsync + os.replace 原子写），绝不新增第二套原子写。
# 输入序列由 stats.monthly_series / stats.category_series 提供。
# ---------------------------------------------------------------------------

MONTHLY_SERIES_COLUMNS = ("month", "income", "expense", "net")
CATEGORY_SERIES_COLUMNS = ("category", "amount_cents")

# 内部契约（F6，v1.6.0）：图表序列行由 stats.monthly_series / stats.category_series 产出，字段恒
# 齐全。本层仍把行的 key 直取包进 ValidationError——对齐全仓「损坏输入 -> ValidationError -> CLI
# 退出 1」约定（cf. ledger.integrity_triple 把 KeyError/TypeError 收敛为 ValidationError），绝不让
# 裸 KeyError/TypeError 逃逸成难看 traceback（即便是内部专用路径也守约定一致）。


def _series_error(kind: str, source: str, exc: BaseException) -> "Exception":
    from .model import ValidationError

    return ValidationError(
        f"图表{kind}序列行结构非法（应由 {source} 产出，字段齐全）: {exc}"
    )


def monthly_series_csv(series: Iterable[dict]) -> str:
    """把按月时间序列（stats.monthly_series）导出为 CSV 文本（整数分，纯函数，无 I/O）。

    列：month,income,expense,net。金额列为**整数分**(int)——图表数据保留原始精度。行顺序即
    输入序列顺序（stats.monthly_series 已按月份升序）。统一 ``\\n`` 行尾，跨平台稳定。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(MONTHLY_SERIES_COLUMNS))
    try:
        for row in series:
            writer.writerow(
                [row["month"], row["income"], row["expense"], row["net"]]
            )
    except (KeyError, TypeError) as exc:
        raise _series_error("按月", "stats.monthly_series", exc) from exc
    return buffer.getvalue()


def monthly_series_json(series: Iterable[dict]) -> str:
    """把按月时间序列导出为 JSON 数组文本（整数分，纯函数，无 I/O）。"""
    try:
        records = [
            {
                "month": row["month"],
                "income": row["income"],
                "expense": row["expense"],
                "net": row["net"],
            }
            for row in series
        ]
    except (KeyError, TypeError) as exc:
        raise _series_error("按月", "stats.monthly_series", exc) from exc
    return json.dumps(records, ensure_ascii=False, indent=2)


def category_series_csv(series: Iterable[dict]) -> str:
    """把分类聚合序列（stats.category_series）导出为 CSV 文本（整数分，纯函数，无 I/O）。

    列：category,amount_cents。金额列为**整数分**(int)。行顺序即输入序列顺序
    （stats.category_series 已按金额降序）。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(CATEGORY_SERIES_COLUMNS))
    try:
        for row in series:
            writer.writerow([row["category"], row["amount_cents"]])
    except (KeyError, TypeError) as exc:
        raise _series_error("分类聚合", "stats.category_series", exc) from exc
    return buffer.getvalue()


def category_series_json(series: Iterable[dict]) -> str:
    """把分类聚合序列导出为 JSON 数组文本（整数分，纯函数，无 I/O）。"""
    try:
        records = [
            {"category": row["category"], "amount_cents": row["amount_cents"]}
            for row in series
        ]
    except (KeyError, TypeError) as exc:
        raise _series_error("分类聚合", "stats.category_series", exc) from exc
    return json.dumps(records, ensure_ascii=False, indent=2)


def write_export(text: str, path: str) -> None:
    """把导出文本原子地写到 path（与 storage 同款崩溃安全原子写）。

    同目录临时文件 + flush + os.fsync + os.replace 原子替换；尽力对目标目录做一次
    fsync（仅支持 os.O_DIRECTORY 的平台生效，Windows 安全跳过）。写失败时清理临时
    文件，绝不留半截垃圾、绝不破坏已有目标文件。这是本模块唯一的 I/O。
    """
    if not path or not str(path).strip():
        from .model import ValidationError

        raise ValidationError("导出路径不能为空")
    target = os.path.abspath(str(path))
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".export-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        _fsync_dir(directory)
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _fsync_dir(directory: str) -> None:
    """尽力对目录做一次 fsync（仅 Linux/类 Unix 生效，Windows 安全跳过）。

    与 storage._fsync_dir 同款「尽力而为」语义：任何异常都吞掉，绝不因它让一次成功
    的写入反而失败。
    """
    dir_flag = getattr(os, "O_DIRECTORY", None)
    if dir_flag is None:
        return
    try:
        dir_fd = os.open(directory, dir_flag)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass
