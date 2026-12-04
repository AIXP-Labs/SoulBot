"""统计层（stats）。

职责：对交易列表做按月份 / 按分类的聚合与收支净额计算。
依赖方向：stats -> model（只依赖领域层）。全部为纯函数：输入交易列表、输出
统计结果，不做任何 I/O，因此可无夹具地单元测试。

所有金额运算都在「整数分」上进行（int 加减），绝不引入浮点误差；只有在最终
展示时才经 model.cents_to_display 转成 2 位小数字符串。
"""

from __future__ import annotations

import re
from collections import OrderedDict
from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, Iterable, List, Optional

from .model import (
    TYPE_EXPENSE,
    TYPE_INCOME,
    Transaction,
    ValidationError,
    normalize_category,
)


def filter_transactions(
    transactions: Iterable[Transaction],
    *,
    month: Optional[str] = None,
    category: Optional[str] = None,
    type: Optional[str] = None,
    note_contains: Optional[str] = None,
    category_contains: Optional[str] = None,
    amount_cents_min: Optional[int] = None,
    amount_cents_max: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> List[Transaction]:
    """按月份 / 分类 / 类型 / 关键词 / 金额区间 / 日期区间过滤交易。

    任一过滤条件为 None 时该维度不过滤，全部条件是「与」（AND）关系，因此新增维度
    与既有的 month/category/type 过滤天然叠加（B1：组合搜索过滤）。所有新增参数都是
    keyword-only 且默认 None——既有调用方（cli.list、export.py）不传即完全向后兼容。

    Args:
        month: 'YYYY-MM'，只保留该月的交易（精确月份）。
        category: 分类字符串，**精确**（归一化后相等）匹配。匹配对大小写与内部空白
            不敏感（RF-1：'Food' 与 'food' 视为同一分类），归一化规则见
            model.normalize_category。
        type: 'expense' 或 'income'。
        note_contains: 备注子串关键词。命中「备注（归一化后）包含该子串」的交易；
            匹配对大小写与内部空白不敏感（同 RF-1 归一化），空串被视为不过滤。
        category_contains: 分类**子串**关键词（区别于精确的 ``category``）。命中「分类
            名（归一化后）包含该子串」的交易；同 RF-1 归一化，空串视为不过滤。
        amount_cents_min: 金额下界（整数分，**含**）。金额精度红线：区间比较全程在
            整数分上进行，绝不引入 float。
        amount_cents_max: 金额上界（整数分，**含**）。
        date_from: 起始日期 'YYYY-MM-DD'（**含**）。按 ISO 日期字符串字典序比较——
            ISO 8601 定长零填充格式下字典序与时间序一致，无需解析为 date 对象。
        date_to: 结束日期 'YYYY-MM-DD'（**含**）。

    Note:
        金额区间的边界解析（parse_amount_to_cents）与日期区间的边界校验
        （validate_date）由调用方（cli 层）经 model 校验器完成——本纯函数只接收已经
        校验过的整数分 / 规范化日期，保持 stats 只依赖 model、无 I/O 的分层约束。

        归一化边界（QF-1，显式说明）：note_contains / category_contains 的子串匹配只做
        **casefold（大小写折叠）+ 内部空白折叠**（经 model.normalize_category），**不**在此处
        再施加 Unicode NFKC/NFKD 规范化。规范的 Unicode 组合（NFC）由输入边界统一处理
        （main.aisop.json Start 对用户输入做 NFC 归一化，model 层校验器亦在写入前归一化），
        本函数不重复施加——由此保持 by_category / normalize_category 全仓一致的匹配语义。
        因此视觉相等但组合形式不同的字符串（如 composed vs decomposed 重音字符、全角 vs
        半角）是否命中，取决于输入边界的归一化结果，而非本函数额外的 NFKC 折叠。
    """
    # RF-1：分类匹配用归一化键，'Food'/'food'/'food ' 命中同一桶。
    category_key = normalize_category(category) if category is not None else None
    # 关键词也归一化后做子串匹配；空串（归一化后为 ''）视为「不过滤」而非「匹配全部空」。
    note_key = normalize_category(note_contains) if note_contains else None
    category_sub = normalize_category(category_contains) if category_contains else None
    result: List[Transaction] = []
    for txn in transactions:
        if month is not None and txn.month != month:
            continue
        if category_key is not None and normalize_category(txn.category) != category_key:
            continue
        if type is not None and txn.type != type:
            continue
        if note_key is not None and note_key not in normalize_category(txn.note):
            continue
        if category_sub is not None and category_sub not in normalize_category(
            txn.category
        ):
            continue
        # 金额区间全程整数分比较（含端点），绝不引入 float（金额精度红线）。
        if amount_cents_min is not None and txn.amount_cents < amount_cents_min:
            continue
        if amount_cents_max is not None and txn.amount_cents > amount_cents_max:
            continue
        # 日期区间按 ISO 字符串字典序比较（YYYY-MM-DD 定长零填充 => 字典序即时间序）。
        if date_from is not None and txn.date < date_from:
            continue
        if date_to is not None and txn.date > date_to:
            continue
        result.append(txn)
    return result


def total_by_type(transactions: Iterable[Transaction], txn_type: str) -> int:
    """某一类型（expense/income）的金额合计（整数分）。"""
    return sum(t.amount_cents for t in transactions if t.type == txn_type)


def net_cents(transactions: Iterable[Transaction]) -> int:
    """收支净额（整数分）：收入合计 - 支出合计。可能为负。"""
    return sum(t.signed_cents for t in transactions)


def summary(transactions: Iterable[Transaction]) -> Dict[str, int]:
    """收支总览：返回 {income, expense, net}，均为整数分。"""
    txns = list(transactions)
    income = total_by_type(txns, TYPE_INCOME)
    expense = total_by_type(txns, TYPE_EXPENSE)
    return {"income": income, "expense": expense, "net": income - expense}


def by_category(
    transactions: Iterable[Transaction], txn_type: Optional[str] = None
) -> "OrderedDict[str, int]":
    """按分类汇总金额（整数分）。

    Args:
        txn_type: 若指定则只统计该类型；None 则支出与收入分别累加各自分类。

    Returns:
        分类 -> 金额分 的有序字典，按「金额降序、同额按分类名升序」稳定排序，
        便于 CLI 直接展示 Top 分类。

    RF-1：按分类聚合时对大小写/内部空白不敏感（'Food'、'food'、'food ' 累加进
    同一个桶），避免同一分类的合计被静默拆开。展示用的分类标签取「首次出现」的
    原始形态（保留用户的大小写），聚合键则用 model.normalize_category 归一化值。
    """
    # 归一化键 -> 累计金额分；归一化键 -> 首次出现的展示标签。
    sums: Dict[str, int] = {}
    display: Dict[str, str] = {}
    for txn in transactions:
        if txn_type is not None and txn.type != txn_type:
            continue
        key = normalize_category(txn.category)
        sums[key] = sums.get(key, 0) + txn.amount_cents
        display.setdefault(key, txn.category)
    ordered = OrderedDict(
        (display[key], amount)
        for key, amount in sorted(sums.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return ordered


def by_month(transactions: Iterable[Transaction]) -> "OrderedDict[str, Dict[str, int]]":
    """按月份汇总收入 / 支出 / 净额（整数分），月份升序排列。

    Returns:
        'YYYY-MM' -> {income, expense, net} 的有序字典。
    """
    months: Dict[str, Dict[str, int]] = {}
    for txn in transactions:
        bucket = months.setdefault(
            txn.month, {"income": 0, "expense": 0, "net": 0}
        )
        if txn.type == TYPE_INCOME:
            bucket["income"] += txn.amount_cents
        else:
            bucket["expense"] += txn.amount_cents
        bucket["net"] = bucket["income"] - bucket["expense"]
    return OrderedDict(sorted(months.items(), key=lambda kv: kv[0]))


def report(
    transactions: Iterable[Transaction],
    *,
    month: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, object]:
    """生成一份报表数据结构（B3：支持 --month 与 --category 组合过滤）。

    先按 month/category 过滤，再在过滤后的集合上计算总览与分类汇总。
    返回纯数据（整数分），展示格式化交给 CLI 层。
    """
    filtered = filter_transactions(transactions, month=month, category=category)
    return {
        "filter": {"month": month, "category": category},
        "count": len(filtered),
        "summary": summary(filtered),
        "by_category_expense": dict(by_category(filtered, TYPE_EXPENSE)),
        "by_category_income": dict(by_category(filtered, TYPE_INCOME)),
    }


# ---------------------------------------------------------------------------
# B2（v1.4.0）：月度报表 —— 环比（MoM）/同比（YoY）+ 分类支出排行。
# ---------------------------------------------------------------------------

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _month_index(month: str) -> int:
    """把 'YYYY-MM' 映射为可加减的整数月序号（内部用）。

    与 recurring._period_index 同款「year*12 + (month-1)」算术，便于做「上一个月 / 去年
    同月」的期数推进——不做 day-out-of-range 的日期替换（月度报表只按月聚合，不涉及日）。

    Raises:
        ValidationError: 当 month 不是合法的 'YYYY-MM'（月份 01-12）时。
    """
    if month is None or not _MONTH_RE.match(str(month).strip()):
        raise ValidationError(f"月份必须是 YYYY-MM 格式（月份 01-12）: {month!r}")
    text = str(month).strip()
    return int(text[:4]) * 12 + (int(text[5:7]) - 1)


def _month_from_index(index: int) -> str:
    """把整数月序号还原为 'YYYY-MM'（_month_index 的逆函数，含跨年翻转）。"""
    year, month0 = divmod(index, 12)
    return f"{year:04d}-{month0 + 1:02d}"


def prev_month(month: str) -> str:
    """上一个月（环比对照月），含跨年回卷（如 '2026-01' -> '2025-12'）。"""
    return _month_from_index(_month_index(month) - 1)


def same_month_last_year(month: str) -> str:
    """去年同月（同比对照月），如 '2026-03' -> '2025-03'。"""
    return _month_from_index(_month_index(month) - 12)


def _pct_change(current_cents: int, base_cents: int) -> Optional[str]:
    """相对变化率（百分比，2 位小数字符串），全程整数分，除零守卫。

    返回 ``None`` 表示「基期为 0，无从计算百分比」（新基线/无对照）——由展示层解释为
    'n/a（新基线）'。用 Decimal 计算百分比（绝不用 float 除法），量化到 2 位小数。
    分子 (current-base) 与分母 base 都是整数分，比值无量纲、精度无损。
    """
    if base_cents == 0:
        return None
    pct = (Decimal(current_cents - base_cents) / Decimal(base_cents) * Decimal(100))
    return str(pct.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _delta_block(
    buckets: "OrderedDict[str, Dict[str, int]]", month: str, base_month: str
) -> Dict[str, object]:
    """针对某个对照基期，计算收入/支出/净额三项的「差额（整数分）+ 变化率」。

    当期缺失的桶视为全 0；基期缺失同样视为全 0（此时百分比为 None=新基线）。
    """
    cur = buckets.get(month, {"income": 0, "expense": 0, "net": 0})
    base = buckets.get(base_month, {"income": 0, "expense": 0, "net": 0})
    block: Dict[str, object] = {"base_month": base_month}
    for key in ("income", "expense", "net"):
        cur_v, base_v = cur[key], base[key]
        block[key] = {
            "current": cur_v,          # 整数分
            "base": base_v,            # 整数分
            "delta": cur_v - base_v,   # 整数分差额（可负）
            "pct": _pct_change(cur_v, base_v),  # 2 位小数字符串或 None（新基线）
        }
    return block


def monthly_report(
    transactions: Iterable[Transaction], month: str
) -> Dict[str, object]:
    """生成某月的月度报表数据结构（B2）：收支结余 + 环比/同比 + 分类支出排行。

    - 收支：复用 :func:`by_month` 得到该月 {income, expense, net}（整数分）。
    - 环比（MoM）：与上一个月比（含跨年回卷 2026-01 vs 2025-12）。
    - 同比（YoY）：与去年同月比（2026-03 vs 2025-03）。
      两者都给「差额（整数分）+ 变化率（2 位小数百分比字符串，基期为 0 时为 None=新基线，
      规避除零）」。
    - 分类支出排行：复用 :func:`by_category` 在该月支出上做「金额降序」排名。

    全程整数分运算，绝不引入 float；百分比经 Decimal 计算并量化 2 位小数。返回纯数据，
    展示格式化交给 CLI 层。

    Raises:
        ValidationError: 当 month 不是合法的 'YYYY-MM'（月份 01-12）时。
    """
    # 先校验 month 合法（非法 -> ValidationError -> CLI 映射退出码 1，不静默空报表）。
    _month_index(month)
    buckets = by_month(transactions)
    this_month = buckets.get(month, {"income": 0, "expense": 0, "net": 0})
    prev_m = prev_month(month)
    last_year_m = same_month_last_year(month)
    # 该月的分类支出排行（by_month 已含收支，这里单独取该月的支出明细并排名）。
    this_month_txns = filter_transactions(transactions, month=month)
    expense_ranking = by_category(this_month_txns, TYPE_EXPENSE)
    return {
        "month": month,
        "summary": dict(this_month),           # {income, expense, net} 整数分
        "mom": _delta_block(buckets, month, prev_m),        # 环比（vs 上月）
        "yoy": _delta_block(buckets, month, last_year_m),   # 同比（vs 去年同月）
        "expense_ranking": list(expense_ranking.items()),   # [(分类, 分), ...] 降序
    }


# ---------------------------------------------------------------------------
# B2（v1.6.0）：图表数据序列 —— 供绘图/导出的整数分时间序列与分类聚合序列。
#
# 纯函数、复用既有聚合器（红线：reuse existing primitives）：monthly_series 复用 by_month()、
# category_series 复用 by_category()，绝不重新实现聚合。所有金额一律「整数分」(int)——图表数据
# 保留原始整数精度（不转展示字符串），由 export 层无损序列化为 JSON/CSV。无任何 I/O。
# ---------------------------------------------------------------------------


def monthly_series(transactions: Iterable[Transaction]) -> List[Dict[str, object]]:
    """按月时间序列：``[{month, income, expense, net}]``，月份升序，均为整数分。

    复用 :func:`by_month`（已按 'YYYY-MM' 升序、逐月累加收入/支出/净额），只把其有序桶摊平成
    适合绘图/导出的行序列（每行一个月点）。返回纯数据，序列化/绘制交给上层。
    """
    return [
        {
            "month": month,
            "income": bucket["income"],
            "expense": bucket["expense"],
            "net": bucket["net"],
        }
        for month, bucket in by_month(transactions).items()
    ]


def category_series(
    transactions: Iterable[Transaction], txn_type: Optional[str] = None
) -> List[Dict[str, object]]:
    """按分类聚合序列：``[{category, amount_cents}]``，金额降序，整数分。

    复用 :func:`by_category`（已做 RF-1 大小写/空白不敏感归一化聚合 + 金额降序稳定排序）。
    ``txn_type`` 指定则只聚合该类型（如只看支出分类占比），None 则支出与收入各自分类累加。
    返回纯数据，适合作为饼图/柱状图的分类数据序列。
    """
    return [
        {"category": category, "amount_cents": amount}
        for category, amount in by_category(transactions, txn_type).items()
    ]
