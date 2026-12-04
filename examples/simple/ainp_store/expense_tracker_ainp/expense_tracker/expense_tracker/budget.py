"""预算层（budget）。

职责：纯领域层的「预算/超支」规则——月度总预算上限、按分类的预算上限，以及在给定
交易集合上判定是否超支。**只依赖 model**（budget -> model），不做任何 I/O、不联网、
不读写磁盘，因此可被独立单元测试而无需任何隔离夹具。

金额精度红线（A2，不可协商）：
    所有预算上限（cap）与已花金额（spent）一律以「整数分」(int, cents) 表示，严禁
    使用二进制浮点 float。原始金额字符串经 model.parse_amount_to_cents 解析（内部走
    ``decimal.Decimal``）为整数分，绝不 ``float(user_input)`` 再当钱用。

超支判定红线（A2，STRICT `>`）：
    ``is_over := spent_cents > cap_cents``——严格大于，**恰好等于上限不算超支**。这与
    整数分表示配套，保证「刚好花到预算」不会因为浮点误差被误判为超支。

依赖方向：budget -> model ONLY（不 import storage/stats/cli，避免上行依赖与环）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .model import (
    TYPE_EXPENSE,
    Transaction,
    ValidationError,
    normalize_category,
    parse_amount_to_cents,
)


def _validate_positive_cap(value: object, *, label: str) -> int:
    """校验一个预算上限：必须是正整数分（非 bool、非 float、> 0）。

    Raises:
        ValidationError: 当值不是正整数分时（拒绝 float / 布尔 / 非正）。
    """
    # bool 是 int 的子类，需显式排除（True/False 不是合法金额）。
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{label}上限必须是整数分，收到: {value!r}")
    if value <= 0:
        raise ValidationError(f"{label}上限必须为正整数分，收到: {value!r}")
    return value


@dataclass(frozen=True)
class BudgetConfig:
    """预算配置（不可变值对象）。

    Attributes:
        monthly_cap_cents: 月度总预算上限（整数分，正数）。None 表示未设月度上限。
        category_caps_cents: 按分类的预算上限，键为 normalize_category 归一化后的
            匹配键（RF-1），值为正整数分。
    """

    monthly_cap_cents: Optional[int] = None
    category_caps_cents: Dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.monthly_cap_cents is not None:
            _validate_positive_cap(self.monthly_cap_cents, label="月度预算")
        if not isinstance(self.category_caps_cents, dict):
            raise ValidationError("category_caps_cents 必须是 dict")
        for key, cap in self.category_caps_cents.items():
            _validate_positive_cap(cap, label=f"分类[{key}] 预算")

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict（金额以整数分存盘，绝不落 float）。"""
        return {
            "monthly_cap_cents": self.monthly_cap_cents,
            "category_caps_cents": dict(self.category_caps_cents),
        }

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "BudgetConfig":
        """从存盘 dict 反序列化，并重新校验（正整数分，拒绝 float/非正）。

        ``None`` 或空 dict -> DEFAULT_BUDGET（向后兼容缺失 budget 键的旧账本）。

        Raises:
            ValidationError: 当结构非法、或任一上限不是正整数分时。
        """
        if not data:
            return DEFAULT_BUDGET
        if not isinstance(data, dict):
            raise ValidationError("budget 结构非法：不是对象")
        monthly = data.get("monthly_cap_cents")
        if monthly is not None:
            monthly = _validate_positive_cap(monthly, label="月度预算")
        raw_caps = data.get("category_caps_cents", {})
        if not isinstance(raw_caps, dict):
            raise ValidationError("category_caps_cents 结构非法：不是对象")
        caps: Dict[str, int] = {}
        for key, cap in raw_caps.items():
            # 键在存盘时已归一化；这里再归一化一次以吸收手改的旧账本。
            norm_key = normalize_category(str(key))
            caps[norm_key] = _validate_positive_cap(
                cap, label=f"分类[{norm_key}] 预算"
            )
        return cls(monthly_cap_cents=monthly, category_caps_cents=caps)


# 空预算：未设任何上限。作为缺失/未配置时的安全默认值。
DEFAULT_BUDGET = BudgetConfig(monthly_cap_cents=None, category_caps_cents={})


def build_budget(
    existing: BudgetConfig,
    *,
    monthly_raw: Optional[str] = None,
    category_raw: Optional[str] = None,
    amount_raw: Optional[str] = None,
) -> BudgetConfig:
    """在已有预算配置上应用一次「设置」操作，返回新的 BudgetConfig（不可变更新）。

    - ``monthly_raw`` 非 None：把月度总预算上限设为该金额（经 parse_amount_to_cents
      解析为正整数分）。
    - ``category_raw`` 与 ``amount_raw`` 同时给出：把该分类（键经 normalize_category
      归一化，RF-1）的预算上限设为 amount_raw 解析出的正整数分。
    - 至少要设置月度或某个分类上限之一，否则视为无意义的空操作。

    复用 model.parse_amount_to_cents（raw -> 正整数分，金额精度红线在此强制）与
    model.normalize_category（分类键归一化）。

    Raises:
        ValidationError: 当既未设月度也未设分类上限、或只给了 category/amount 之一、
            或金额解析失败/非正时。
    """
    if monthly_raw is None and category_raw is None and amount_raw is None:
        raise ValidationError(
            "budget set 至少需要指定 --monthly 或 (--category 与 --amount)"
        )
    new_monthly = existing.monthly_cap_cents
    if monthly_raw is not None:
        new_monthly = parse_amount_to_cents(monthly_raw)  # 金额精度红线：正整数分。

    new_caps = dict(existing.category_caps_cents)
    if category_raw is not None or amount_raw is not None:
        if category_raw is None or amount_raw is None:
            raise ValidationError(
                "设置分类预算必须同时给出 --category 与 --amount"
            )
        key = normalize_category(category_raw)
        if key == "":
            raise ValidationError("分类不能为空")
        new_caps[key] = parse_amount_to_cents(amount_raw)  # 正整数分。

    return BudgetConfig(monthly_cap_cents=new_monthly, category_caps_cents=new_caps)


@dataclass
class OverspendReport:
    """单个预算范围（scope）的超支报告。

    Attributes:
        scope: 'monthly'（月度总预算）或某个分类的展示名。
        cap_cents: 该范围的预算上限（整数分）。
        spent_cents: 该范围已花的支出合计（整数分，只计 expense 类型）。
        over_by_cents: 超出上限的金额（整数分）：max(0, spent - cap)，恰好等于时为 0。
        is_over: 是否超支（STRICT `>`：spent > cap 才为 True，恰好等于不算超）。
    """

    scope: str
    cap_cents: int
    spent_cents: int
    over_by_cents: int
    is_over: bool


def _expenses_only(transactions: Iterable[Transaction]) -> List[Transaction]:
    """只保留 expense 类型（支出）的交易——收入不计入支出预算。"""
    return [t for t in transactions if t.type == TYPE_EXPENSE]


def spent_against_caps(
    cfg: BudgetConfig,
    expenses: Iterable[Transaction],
    *,
    month: Optional[str] = None,
) -> List[Tuple[str, int]]:
    """计算每个已配置预算范围的「已花金额」（整数分）。

    只统计 ``expense`` 类型的交易（收入不消耗支出预算）。若给出 ``month``，则只统计该
    月（'YYYY-MM'）内的支出。全部在整数分上聚合，绝不引入浮点。

    为守住「budget 只依赖 model」这条依赖红线，本函数在此就地做整数分累加，不 import
    stats（避免 budget -> stats 的上行依赖）。

    Returns:
        [(scope, spent_cents), ...]：monthly 范围（若配置了月度上限）+ 每个已配置分类
        上限对应的 scope。scope 用分类的展示形态（首次出现的原始写法），无匹配则用
        归一化键。
    """
    txns = _expenses_only(expenses)
    if month is not None:
        txns = [t for t in txns if t.month == month]

    result: List[Tuple[str, int]] = []

    if cfg.monthly_cap_cents is not None:
        monthly_spent = sum(t.amount_cents for t in txns)
        result.append(("monthly", monthly_spent))

    # 按归一化键聚合每个分类的支出（RF-1），并记录首次出现的展示标签。
    per_key_spent: Dict[str, int] = {}
    display: Dict[str, str] = {}
    for t in txns:
        key = normalize_category(t.category)
        per_key_spent[key] = per_key_spent.get(key, 0) + t.amount_cents
        display.setdefault(key, t.category)

    for key in cfg.category_caps_cents:
        label = display.get(key, key)
        result.append((label, per_key_spent.get(key, 0)))

    return result


def check_overspend(
    cfg: BudgetConfig,
    expenses: Iterable[Transaction],
    *,
    month: Optional[str] = None,
) -> List[OverspendReport]:
    """判定每个已配置预算范围是否超支，返回 OverspendReport 列表。

    超支判定红线（STRICT `>`）：``is_over := spent_cents > cap_cents``——恰好等于上限
    **不**算超支。``over_by_cents = max(0, spent - cap)``。

    只统计 expense 类型的支出（收入不消耗支出预算）；给出 month 则限定该月。
    """
    txns = list(expenses)
    spent_pairs = spent_against_caps(cfg, txns, month=month)
    # 把 scope -> spent 拆开：第一个可能是 monthly，其余是各分类展示名。
    reports: List[OverspendReport] = []
    idx = 0
    if cfg.monthly_cap_cents is not None:
        scope, spent = spent_pairs[idx]
        idx += 1
        cap = cfg.monthly_cap_cents
        over_by = max(0, spent - cap)
        reports.append(
            OverspendReport(
                scope=scope,
                cap_cents=cap,
                spent_cents=spent,
                over_by_cents=over_by,
                is_over=spent > cap,  # STRICT >：恰好等于不算超支。
            )
        )
    # 分类上限：spent_pairs 的其余项与 cfg.category_caps_cents 顺序一致。
    for key, cap in cfg.category_caps_cents.items():
        scope, spent = spent_pairs[idx]
        idx += 1
        over_by = max(0, spent - cap)
        reports.append(
            OverspendReport(
                scope=scope,
                cap_cents=cap,
                spent_cents=spent,
                over_by_cents=over_by,
                is_over=spent > cap,  # STRICT >。
            )
        )
    return reports
