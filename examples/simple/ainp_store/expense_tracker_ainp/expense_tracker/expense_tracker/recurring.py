"""定期交易领域层（recurring）。

职责：纯领域层的「定期（周期）交易模板」规则——按月周期的模板定义、周期推进
（含跨年翻转）、幂等的「到期期数」计算（applied 已应用集合去重），以及把模板在某个
期数上「物化」(materialize) 成一条 Transaction 形状的数据。**只依赖 model**
（recurring -> model ONLY），不做任何 I/O、不联网、不读写磁盘，因此可被独立单元
测试而无需任何隔离夹具（与 budget.py 同款分层）。

金额精度红线（A2，不可协商）：
    模板金额一律以「整数分」(int, cents) 表示，严禁使用二进制浮点 float。原始金额
    字符串经 model.parse_amount_to_cents 解析（内部走 ``decimal.Decimal`` +
    ROUND_HALF_UP）为整数分，绝不 ``float(user_input)`` 再当钱用。物化出的交易同样
    携带整数分，真正入账（apply）时由 cli 经 model.build_transaction + storage.add
    这条**唯一记账金额路径**落盘，因此金额精度红线在定期交易上被自动继承、无从绕过。

幂等红线（B1）：
    定期 apply 的幂等性建立在**已应用期数集合**（applied set，键为 'YYYY-MM'）之上，
    而非时间戳：``due_periods`` 返回「从 anchor 到目标月份、减去 applied」的有序期数
    列表——同月重复 apply 时该期数已在 applied 中 -> 被排除 -> 零重复入账。这与
    Google SRE 分布式周期调度「宁可跳过、也不双发」的实践一致：先查后写、把已应用
    标记记录到持久集合。

依赖方向：recurring -> model ONLY（不 import storage/cli/category，避免上行依赖与环）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Set

from .model import (
    VALID_TYPES,
    ValidationError,
    parse_amount_to_cents,
    validate_category,
)

# 目前仅支持按月周期。预留 period 字段，未来可扩展 weekly/yearly。
PERIOD_MONTHLY = "monthly"
VALID_PERIODS = (PERIOD_MONTHLY,)

# 期数键（'YYYY-MM'，月份 01-12）。与 model 的 Transaction.month 语义一致。
_PERIOD_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def validate_period_key(raw: str) -> str:
    """校验并规范化「期数键」字符串（'YYYY-MM'，月份 01-12）。

    Returns:
        规范化（裁剪空白）后的期数键。

    Raises:
        ValidationError: 当格式不匹配或月份不在 01-12 之间时。
    """
    if raw is None or str(raw).strip() == "":
        raise ValidationError("期数（anchor/月份）不能为空")
    text = str(raw).strip()
    if not _PERIOD_KEY_RE.match(text):
        raise ValidationError(f"期数必须是 YYYY-MM 格式（月份 01-12）: {raw!r}")
    return text


def next_period(period_key: str) -> str:
    """给定 'YYYY-MM'，返回下一个月的期数键（B2：按月推进，含跨年翻转）。

    12 月推进到次年 1 月（如 '2026-12' -> '2027-01'）。用整数月份算术推进，绝不做
    day-out-of-range 的日期替换（materialize 固定用当月 1 号，天然规避闰年 2/29 陷阱）。

    Raises:
        ValidationError: 当输入不是合法的 'YYYY-MM' 期数键时。
    """
    text = validate_period_key(period_key)
    year, month = int(text[:4]), int(text[5:7])
    # 用「从 0 起的月序号」做进位：month-1 再 +1，除 12 得年、余 12 得月。
    index = (year * 12 + (month - 1)) + 1
    new_year, new_month0 = divmod(index, 12)
    return f"{new_year:04d}-{new_month0 + 1:02d}"


def _period_index(period_key: str) -> int:
    """把 'YYYY-MM' 映射为可比较/可排序的整数月序号（内部用）。"""
    text = validate_period_key(period_key)
    year, month = int(text[:4]), int(text[5:7])
    return year * 12 + (month - 1)


@dataclass(frozen=True)
class RecurringTemplate:
    """一个定期交易模板（不可变值对象）。

    Attributes:
        id: 模板唯一标识（正整数，由存储层的第二个单调计数器 next_template_id 分配）。
        name: 模板名（人类可读，如「房租」「工资」），非空、<=64 字符。
        type: 'expense' 或 'income'（与 Transaction.type 同枚举）。
        amount_cents: 金额，以整数分表示（永远为正；方向由 type 决定）。禁 float。
        category: 分类字符串（走 model.validate_category，与交易分类同一套规则）。
        period: 周期，目前仅 'monthly'。
        anchor: 起始期数键 'YYYY-MM'（从该月起按周期到期）。
        active: 是否启用（False 表示暂停，apply 时跳过；预留，remove 才真正删除）。
    """

    id: int
    name: str
    type: str
    amount_cents: int
    category: str
    period: str = PERIOD_MONTHLY
    anchor: str = ""
    active: bool = True

    def __post_init__(self) -> None:
        if self.type not in VALID_TYPES:
            raise ValidationError(
                f"模板类型必须是 {VALID_TYPES} 之一，收到: {self.type!r}"
            )
        # bool 是 int 的子类，需显式排除；金额精度红线：正整数分。
        if isinstance(self.amount_cents, bool) or not isinstance(
            self.amount_cents, int
        ) or self.amount_cents <= 0:
            raise ValidationError(
                f"模板金额分必须是正整数，收到: {self.amount_cents!r}"
            )
        if self.period not in VALID_PERIODS:
            raise ValidationError(
                f"周期必须是 {VALID_PERIODS} 之一，收到: {self.period!r}"
            )
        # 复用领域校验，保证任何构造路径都受同一套规则约束。
        validate_category(self.category)
        validate_period_key(self.anchor)
        if not str(self.name).strip():
            raise ValidationError("模板名不能为空")
        if len(str(self.name).strip()) > 64:
            raise ValidationError("模板名过长（>64 字符）")

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict（金额以整数分存盘，绝不落 float）。"""
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "amount_cents": self.amount_cents,
            "category": self.category,
            "period": self.period,
            "anchor": self.anchor,
            "active": self.active,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RecurringTemplate":
        """从存盘 dict 反序列化。缺字段或类型错误将抛 ValidationError。"""
        try:
            return cls(
                id=int(data["id"]),
                name=str(data["name"]),
                type=str(data["type"]),
                amount_cents=int(data["amount_cents"]),
                category=str(data["category"]),
                period=str(data.get("period", PERIOD_MONTHLY)),
                anchor=str(data["anchor"]),
                active=bool(data.get("active", True)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(f"定期模板字段非法: {exc}") from exc


def build_recurring_template(
    *,
    new_id: int,
    name: str,
    type: str,
    amount_raw: str,
    category: str,
    anchor: str,
    period: str = PERIOD_MONTHLY,
    active: bool = True,
) -> RecurringTemplate:
    """从原始（用户输入的）字符串安全地构造一个 RecurringTemplate。

    这是 CLI 层新增定期模板时应当调用的唯一工厂：它把金额解析（金额精度红线单一入口
    parse_amount_to_cents，与 build_transaction 对齐）、类型/分类/周期/期数校验全部串起来，
    任一失败都抛 ValidationError（映射到退出码 1）。
    """
    if type not in VALID_TYPES:
        raise ValidationError(
            f"模板类型必须是 {VALID_TYPES} 之一，收到: {type!r}"
        )
    amount_cents = parse_amount_to_cents(amount_raw)  # 金额精度红线：正整数分。
    clean_category = validate_category(category)
    clean_anchor = validate_period_key(anchor)
    clean_name = validate_category(name)  # 复用非空 + <=64 校验（同款约束）。
    return RecurringTemplate(
        id=new_id,
        name=clean_name,
        type=type,
        amount_cents=amount_cents,
        category=clean_category,
        period=period,
        anchor=clean_anchor,
        active=active,
    )


def due_periods(
    template: RecurringTemplate,
    *,
    current_month: str,
    applied: "Set[str] | List[str] | None" = None,
) -> List[str]:
    """计算某模板到 ``current_month`` 为止、尚未应用（不在 applied 中）的到期期数列表。

    幂等红线（B1）：返回「从 anchor 到 current_month（含）逐月」减去 ``applied``（已应用
    期数集合）后的**升序** 'YYYY-MM' 列表。同月重复调用时该期数已在 applied -> 被排除
    -> 空列表 -> 零重复入账。current_month 早于 anchor 时返回空列表（尚未起始）。

    这是刻意的「补账（catch-up）」语义：若很久没 apply，会一次性列出 anchor 以来所有
    缺失的月份（有界：受 anchor 与 current_month 夹逼，不会失控）；与 Google SRE「优先
    跳过缺失周期」不同，但更贴合个人记账「补记这几个月」的直觉，且幂等、可重算。

    Args:
        template: 定期模板。
        current_month: 结算到的目标月份 'YYYY-MM'（含）。
        applied: 已应用期数集合（'YYYY-MM' 的集合/列表）。None 视为空集。

    Returns:
        升序的到期期数列表（已排除 applied）。
    """
    applied_set: Set[str] = set(applied or ())
    anchor_index = _period_index(template.anchor)
    target_index = _period_index(current_month)
    if target_index < anchor_index:
        return []
    result: List[str] = []
    idx = anchor_index
    while idx <= target_index:
        year, month0 = divmod(idx, 12)
        key = f"{year:04d}-{month0 + 1:02d}"
        if key not in applied_set:
            result.append(key)
        idx += 1
    return result


def materialize(template: RecurringTemplate, period_key: str) -> Dict[str, object]:
    """把模板在某个期数上「物化」为一条 Transaction 形状的数据（当月 1 号入账）。

    返回 dict（type/amount_cents/category/date/note），日期固定为该期数的当月 1 号
    （'YYYY-MM-01'），天然规避「当月无 29/30/31 号」的 day-out-of-range 陷阱。金额仍是
    整数分（绝不 float）。真正落盘由 cli 用 model.build_transaction + storage.add 完成
    （复用唯一记账金额路径），本函数只产出确定性的入账内容，无任何 I/O。

    Raises:
        ValidationError: 当 period_key 不是合法期数键时。
    """
    key = validate_period_key(period_key)
    return {
        "type": template.type,
        "amount_cents": template.amount_cents,  # 整数分，绝不 float。
        "category": template.category,
        "date": f"{key}-01",
        "note": f"[定期] {template.name}",
    }


# ---------------------------------------------------------------------------
# B1（v1.6.0）：账单提醒 —— 纯离线、只读、按注入的 as-of 日期计算的到期提醒查询。
#
# 复用既有原语（红线：reuse existing primitives）：due_periods（anchor→目标月、减 applied 的
# 幂等到期期数）+ applied 幂等集合。**零后台进程、零存储写入、零联网**——只做确定性计算，as-of
# 日期由调用方（cli）注入（默认当前月），因此可无夹具地单元测试且可重算。依赖方向不变
# （recurring -> model ONLY）。
# ---------------------------------------------------------------------------


def _month_key(index: int) -> str:
    """把整数月序号还原为 'YYYY-MM'（含跨年翻转），是 _period_index 的逆函数。"""
    year, month0 = divmod(index, 12)
    return f"{year:04d}-{month0 + 1:02d}"


def shift_period(period_key: str, months: int) -> str:
    """把期数键按整数月数前/后移（months 可负），含跨年翻转。复用整数月序号算术。"""
    return _month_key(_period_index(period_key) + int(months))


def next_unapplied_period(
    template: RecurringTemplate,
    *,
    as_of_month: str,
    applied: "Set[str] | List[str] | None" = None,
) -> str:
    """返回该模板**最早一个尚未应用**的到期期数（'YYYY-MM'）。

    语义（纯只读、幂等）：从 anchor 起逐月扫描到 max(as_of, anchor)，返回第一个不在 applied
    的期数——即「最该被提醒的那一期」（可能是逾期补账缺口、也可能就是当期）。若截至 as_of 的
    每一期都已应用，则返回 as-of 之后按周期推进的**下一个**期数（尚未起始时即为 anchor 本身）。
    绝不写盘、绝不联网。

    Args:
        template: 定期模板。
        as_of_month: 基准月份 'YYYY-MM'（提醒以此为「今天所在月」）。
        applied: 已应用期数集合（'YYYY-MM' 的集合/列表）。None 视为空集。
    """
    applied_set: Set[str] = set(applied or ())
    anchor_index = _period_index(template.anchor)
    as_of_index = _period_index(as_of_month)
    upper = max(as_of_index, anchor_index)
    idx = anchor_index
    while idx <= upper:
        key = _month_key(idx)
        if key not in applied_set:
            return key
        idx += 1
    # 截至 as_of 全部已应用 -> 下一个未来期数（as_of 之后按周期推进）。
    return _month_key(upper + 1)


def upcoming(
    templates: "List[RecurringTemplate]",
    applied_map: "Dict[str, List[str]] | None" = None,
    *,
    as_of_month: str,
    horizon_months: int = 1,
) -> "List[Dict[str, object]]":
    """列出所有 active 模板在 [anchor, as_of + horizon] 内**尚未应用**的到期提醒（只读）。

    复用 :func:`due_periods`（current_month=as_of 前移 horizon 个月）——因此结果**天然包含**逾期
    缺口（早于 as_of 的未应用期）、当期、以及未来 horizon 个月内的到期期，全部减去 applied
    幂等集合。每项标注 ``overdue``（该期是否早于 as_of）。金额一律整数分（禁 float）。按
    (period, template_id) 升序稳定排序，便于 cli 直接展示。**零存储写入、零联网**。

    Args:
        templates: 定期模板列表。
        applied_map: {'<template_id>': ['YYYY-MM', ...]} 已应用期数集合映射。None 视为空。
        as_of_month: 基准月份 'YYYY-MM'。
        horizon_months: 向前看的月数（>=0，默认 1）。

    Raises:
        ValidationError: horizon_months 为负、或 as_of_month 非合法期数键时。
    """
    if isinstance(horizon_months, bool) or not isinstance(horizon_months, int):
        raise ValidationError(f"horizon_months 必须是整数，收到: {horizon_months!r}")
    if horizon_months < 0:
        raise ValidationError(f"horizon_months 不能为负: {horizon_months!r}")
    applied_map = applied_map or {}
    as_of = validate_period_key(as_of_month)
    horizon = shift_period(as_of, horizon_months)
    reminders: List[Dict[str, object]] = []
    for tpl in templates:
        if not tpl.active:  # 暂停的模板不提醒。
            continue
        applied = applied_map.get(str(tpl.id), [])
        for period in due_periods(tpl, current_month=horizon, applied=applied):
            reminders.append(
                {
                    "template_id": tpl.id,
                    "name": tpl.name,
                    "type": tpl.type,
                    "amount_cents": tpl.amount_cents,  # 整数分，绝不 float。
                    "category": tpl.category,
                    "period": period,
                    "overdue": _period_index(period) < _period_index(as_of),
                }
            )
    reminders.sort(key=lambda r: (r["period"], r["template_id"]))
    return reminders


@dataclass
class RecurringState:
    """定期交易的可序列化状态（存储层的 'recurring' 顶层键的结构映射）。

    Attributes:
        next_template_id: 第二个单调递增计数器（独立于 next_id，advance-only 不复用）。
        templates: RecurringTemplate 列表。
        applied: {'<template_id>': ['YYYY-MM', ...]} 已应用期数集合（幂等的持久载体）。
    """

    next_template_id: int = 1
    templates: List[RecurringTemplate] = field(default_factory=list)
    applied: Dict[str, List[str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict。"""
        return {
            "next_template_id": self.next_template_id,
            "templates": [t.to_dict() for t in self.templates],
            "applied": {
                str(tid): list(periods) for tid, periods in self.applied.items()
            },
        }

    @classmethod
    def from_dict(cls, data: "dict | None") -> "RecurringState":
        """从存盘 dict 反序列化。

        ``None`` 或缺键 -> 空状态（next_template_id=1，无模板，无 applied）——这是
        向后兼容缺 'recurring' 键的旧账本（schema<3）的机制，绝不因此丢失数据。

        Raises:
            ValidationError: 当结构非法（如 templates 不是列表、模板字段非法）时。
        """
        if not data:
            return cls()
        if not isinstance(data, dict):
            raise ValidationError("recurring 结构非法：不是对象")
        raw_templates = data.get("templates", [])
        if not isinstance(raw_templates, list):
            raise ValidationError("recurring.templates 结构非法：不是列表")
        templates = [RecurringTemplate.from_dict(item) for item in raw_templates]
        raw_applied = data.get("applied", {})
        if not isinstance(raw_applied, dict):
            raise ValidationError("recurring.applied 结构非法：不是对象")
        applied: Dict[str, List[str]] = {}
        for tid, periods in raw_applied.items():
            if not isinstance(periods, list):
                raise ValidationError(
                    f"recurring.applied[{tid!r}] 结构非法：不是列表"
                )
            applied[str(tid)] = [str(p) for p in periods]
        # next_template_id 的单调下界：至少要大于任何现存模板 id（避免复用/冲突）。
        floor = max((t.id for t in templates), default=0) + 1
        raw_next = data.get("next_template_id")
        if isinstance(raw_next, bool) or not isinstance(raw_next, int) or raw_next < floor:
            next_template_id = floor
        else:
            next_template_id = raw_next
        return cls(
            next_template_id=next_template_id,
            templates=templates,
            applied=applied,
        )
