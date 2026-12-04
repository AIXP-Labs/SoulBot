"""领域模型层（model）。

本模块是纯领域层：只定义数据结构与领域规则，不做任何 I/O、不联网、不读写磁盘，
因此可以被独立单元测试而无需任何隔离夹具。

金额精度红线（A2，不可协商）：
    金额一律以「整数分」(int, cents) 表示，严禁使用二进制浮点 float 作为金额的
    权威内部表示。对外解析/展示时用 ``decimal.Decimal``（以字符串构造）并按
    ``ROUND_HALF_UP`` 量化到 2 位小数。绝不写 ``float(user_input)`` 再当钱用——
    经典的 0.1 + 0.2 != 0.3 会累积记账误差。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# 交易类型两枚举值。
TYPE_EXPENSE = "expense"
TYPE_INCOME = "income"
VALID_TYPES = (TYPE_EXPENSE, TYPE_INCOME)

# B2：内置的常见分类基线（固定支出 / 可变支出 / 收入三类共 10 项）。
# 这是「建议基线」而非强制枚举——用户可以传入任意自定义分类字符串（见 B2）。
DEFAULT_CATEGORIES = (
    # 固定支出
    "housing",   # 房租/房贷
    "utilities",  # 水电燃气网
    "insurance",  # 保险
    # 可变支出
    "food",       # 餐饮
    "transport",  # 交通
    "shopping",   # 购物
    "medical",    # 医疗
    "entertainment",  # 娱乐
    # 收入
    "salary",     # 工资
    "other_income",  # 其他收入
)

# ISO 8601 日期（YYYY-MM-DD）。存储层与 CLI 层均以此为日期规范。
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(ValueError):
    """领域校验失败（金额非正、日期非法、类型未知等）。

    CLI 层捕获它并映射为进程退出码 1（应用级拒绝），区别于 argparse 用法错误的
    退出码 2。
    """


def parse_amount_to_cents(raw: str) -> int:
    """把用户输入的金额字符串解析为「整数分」。

    - 用 ``Decimal(str)`` 构造（绝不经由 ``float``），避免二进制浮点误差。
    - 按 ROUND_HALF_UP 量化到 2 位小数后 ×100 转为整数分。
    - 金额必须严格为正（B1：正数金额校验）。

    Raises:
        ValidationError: 当输入无法解析为数值，或量化后金额 <= 0 时。
    """
    if raw is None:
        raise ValidationError("金额不能为空")
    text = str(raw).strip()
    if text == "":
        raise ValidationError("金额不能为空")
    try:
        # Decimal 以字符串构造——这是金额精度红线的核心。
        value = Decimal(text)
    except InvalidOperation:
        raise ValidationError(f"金额不是合法数值: {raw!r}")
    if not value.is_finite():
        raise ValidationError(f"金额不是有限数值: {raw!r}")
    # 量化到 2 位小数（分），四舍五入采用 ROUND_HALF_UP。
    quantized = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    cents = int(quantized * 100)
    if cents <= 0:
        raise ValidationError(f"金额必须为正数: {raw!r}")
    return cents


def cents_to_display(cents: int) -> str:
    """把「整数分」转回带 2 位小数的展示字符串（如 1234 -> '12.34'）。

    展示同样走 Decimal，绝不用 float 除法。
    """
    if not isinstance(cents, int):
        raise ValidationError(f"金额分必须是整数: {cents!r}")
    quantized = (Decimal(cents) / Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return str(quantized)


def validate_date(raw: str) -> str:
    """校验并规范化 ISO 8601 日期字符串（YYYY-MM-DD）。

    Returns:
        规范化后的日期字符串。

    Raises:
        ValidationError: 当格式不匹配或不是真实存在的日历日期时（如 2026-02-30）。
    """
    if raw is None or str(raw).strip() == "":
        raise ValidationError("日期不能为空")
    text = str(raw).strip()
    if not _ISO_DATE_RE.match(text):
        raise ValidationError(f"日期必须是 YYYY-MM-DD 格式: {raw!r}")
    try:
        year, month, day = (int(part) for part in text.split("-"))
        date(year, month, day)  # 触发真实日历校验（如 2 月 30 日会抛错）。
    except ValueError:
        raise ValidationError(f"日期不是有效的日历日期: {raw!r}")
    return text


def validate_category(raw: str) -> str:
    """校验分类字符串（B2：非强制，允许自定义分类，只做非空与长度约束）。

    返回「展示形态」：仅裁剪两端空白，保留用户原本的大小写与内部空白，作为
    Transaction.category 的存盘/展示值。分类的「匹配/聚合」不用这里的展示值，
    而用 :func:`normalize_category` 归一化后的键（见 RF-1）。
    """
    if raw is None or str(raw).strip() == "":
        raise ValidationError("分类不能为空")
    text = str(raw).strip()
    if len(text) > 64:
        raise ValidationError(f"分类过长（>64 字符）: {text[:16]!r}...")
    return text


def normalize_category(raw: str) -> str:
    """把分类字符串归一化为「匹配键」（RF-1：分类一致性）。

    统计与过滤按「分类」聚合时，'Food'、'food'、'food ' 应视为同一个分类桶，
    否则会静默把同一分类的合计拆开（经典的精确匹配/SUMIF 一致性问题）。展示值
    仍由 :func:`validate_category` 保留原样，只有聚合/过滤时才用本函数的键。

    归一化规则（不改变展示，只用于分组/比较）：
        - ``casefold()`` 做大小写无关折叠（比 ``lower()`` 更彻底，覆盖 Unicode）；
        - 把内部连续空白折叠为单个空格，并裁剪两端空白。

    对 ``None`` / 空白返回 ``""``（调用方在有实际分类时才会传入非空值）。
    """
    if raw is None:
        return ""
    return " ".join(str(raw).split()).casefold()


@dataclass(frozen=True)
class Transaction:
    """一笔交易（支出或收入）。不可变值对象。

    Attributes:
        id: 交易的唯一标识（正整数，由存储层分配）。
        type: 'expense' 或 'income'。
        amount_cents: 金额，以整数分表示（永远为正；支出/收入的方向由 type 决定）。
        category: 分类字符串。
        date: ISO 8601 日期（YYYY-MM-DD）。
        note: 备注（可空字符串）。
    """

    id: int
    type: str
    amount_cents: int
    category: str
    date: str
    note: str = ""

    def __post_init__(self) -> None:
        if self.type not in VALID_TYPES:
            raise ValidationError(
                f"交易类型必须是 {VALID_TYPES} 之一，收到: {self.type!r}"
            )
        if not isinstance(self.amount_cents, int) or self.amount_cents <= 0:
            raise ValidationError(
                f"金额分必须是正整数，收到: {self.amount_cents!r}"
            )
        # 复用日期/分类校验，保证任何构造路径都受同一套规则约束。
        validate_date(self.date)
        validate_category(self.category)

    @property
    def signed_cents(self) -> int:
        """带符号金额分：支出为负、收入为正。用于净额统计。"""
        return self.amount_cents if self.type == TYPE_INCOME else -self.amount_cents

    @property
    def month(self) -> str:
        """所属月份，'YYYY-MM'（取 date 的前 7 个字符）。"""
        return self.date[:7]

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict（金额以整数分存盘，绝不落 float）。"""
        return {
            "id": self.id,
            "type": self.type,
            "amount_cents": self.amount_cents,
            "category": self.category,
            "date": self.date,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Transaction":
        """从存盘 dict 反序列化。缺字段或类型错误将抛 ValidationError。"""
        try:
            return cls(
                id=int(data["id"]),
                type=str(data["type"]),
                amount_cents=int(data["amount_cents"]),
                category=str(data["category"]),
                date=str(data["date"]),
                note=str(data.get("note", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(f"交易记录字段非法: {exc}") from exc


def build_transaction(
    *,
    new_id: int,
    type: str,
    amount_raw: str,
    category: str,
    date_raw: str,
    note: str = "",
) -> Transaction:
    """从原始（用户输入的）字符串安全地构造一笔 Transaction。

    这是 CLI 层新增交易时应当调用的唯一工厂：它把金额解析、日期校验、分类校验、
    类型校验全部串起来，任一失败都抛 ValidationError（映射到退出码 1）。
    """
    if type not in VALID_TYPES:
        raise ValidationError(
            f"交易类型必须是 {VALID_TYPES} 之一，收到: {type!r}"
        )
    amount_cents = parse_amount_to_cents(amount_raw)
    clean_date = validate_date(date_raw)
    clean_category = validate_category(category)
    return Transaction(
        id=new_id,
        type=type,
        amount_cents=amount_cents,
        category=clean_category,
        date=clean_date,
        note=(note or "").strip(),
    )


def with_id(transaction: Transaction, new_id: int) -> Transaction:
    """返回一个替换了 id 的新 Transaction（不可变对象的更新方式）。"""
    return replace(transaction, id=new_id)
