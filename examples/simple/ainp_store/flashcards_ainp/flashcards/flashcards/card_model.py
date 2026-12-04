"""卡片模型层（card_model）。

本模块是纯领域层：只定义数据结构与领域规则，不做任何 I/O、不联网、不读写磁盘，
因此可以被独立单元测试而无需任何隔离夹具。依赖方向：无（最内层）。

核心概念：
    Card（卡片）—— 正面问题 / 背面答案，外加 SM-2 间隔重复的记忆状态
        （ease factor、interval_days、repetitions、due date）。
    Deck（卡组）—— 一组卡片的集合，带名称与元数据。

不可协商的领域红线：
    1. 复习质量 q 必须是 0..5 的整数（SM-2 评分域）；越界即 ValidationError。
    2. Card 的 SM-2 状态字段（ease、interval_days、repetitions）永远是「合法初值/
       合法演进值」——ease >= EASE_FLOOR(1.3)、interval_days >= 0、repetitions >= 0。
       实际的 SM-2 演进算法在 scheduler 层，本层只做「结构与取值域」的校验，保证任何
       构造路径（新建 / 反序列化 / 调度更新）产出的 Card 都自洽。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date

# SM-2 ease factor（记忆容易度）的下限。低于 1.3 会让间隔崩塌为「地狱难度」，
# 因此这是 scheduler 与 card_model 共同遵守的硬下限（RF-EASE-FLOOR）。
EASE_FLOOR = 1.3
# 新卡片的初始 ease factor（SM-2 规范值 2.5）。
INITIAL_EASE = 2.5

# 复习质量评分的合法取值域（SM-2：0..5 的整数）。
MIN_QUALITY = 0
MAX_QUALITY = 5

# ISO 8601 日期（YYYY-MM-DD）。存储层与 CLI 层均以此为日期规范。
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(ValueError):
    """领域校验失败（问题/答案为空、质量越界、日期非法、ease 越界等）。

    CLI 层捕获它并映射为进程退出码 1（应用级拒绝），区别于 argparse 用法错误的
    退出码 2。
    """


def validate_quality(raw) -> int:
    """校验复习质量评分，返回 0..5 的整数。

    SM-2 评分含义（供 CLI/README 参考）：
        0 = 完全不记得       1 = 记错，但看到答案有印象
        2 = 记错，答案很熟    3 = 勉强记对（有些吃力）
        4 = 记对（略有迟疑）  5 = 完全记对（脱口而出）

    Raises:
        ValidationError: 当无法解析为整数，或不在 0..5 范围内时。
    """
    if isinstance(raw, bool):  # bool 是 int 的子类，显式拒绝以免 True 被当作 1。
        raise ValidationError(f"质量评分必须是 0..5 的整数，收到布尔值: {raw!r}")
    try:
        q = int(raw)
    except (TypeError, ValueError):
        raise ValidationError(f"质量评分必须是 0..5 的整数，收到: {raw!r}")
    if q < MIN_QUALITY or q > MAX_QUALITY:
        raise ValidationError(
            f"质量评分必须在 {MIN_QUALITY}..{MAX_QUALITY} 之间，收到: {q}"
        )
    return q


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


def _clean_text(raw: str, *, field_name: str, max_len: int = 2000) -> str:
    """裁剪两端空白并做非空/长度校验，返回展示形态。"""
    if raw is None:
        raise ValidationError(f"{field_name}不能为空")
    text = str(raw).strip()
    if text == "":
        raise ValidationError(f"{field_name}不能为空")
    if len(text) > max_len:
        raise ValidationError(f"{field_name}过长（>{max_len} 字符）")
    return text


@dataclass(frozen=True)
class Card:
    """一张记忆卡片（正面问题 / 背面答案 + SM-2 记忆状态）。不可变值对象。

    Attributes:
        id: 卡片在其所属卡组内的唯一标识（正整数，由存储层分配）。
        front: 正面（问题）。
        back: 背面（答案）。
        ease: SM-2 容易度因子（>= EASE_FLOOR，新卡为 INITIAL_EASE=2.5）。
        interval_days: 当前复习间隔（天，>= 0；新卡为 0 表示尚未安排）。
        repetitions: 连续答对（q>=3）的次数（>= 0；q<3 会重置为 0）。
        due: 下次复习到期日（ISO 8601；新卡默认今天，表示立即可复习）。
        created: 创建日期（ISO 8601）。
        last_reviewed: 最近一次复习日期（ISO 8601；从未复习为 None）。
    """

    id: int
    front: str
    back: str
    ease: float = INITIAL_EASE
    interval_days: int = 0
    repetitions: int = 0
    due: str = ""
    created: str = ""
    last_reviewed: object = None  # Optional[str]

    def __post_init__(self) -> None:
        if not isinstance(self.id, int) or isinstance(self.id, bool) or self.id <= 0:
            raise ValidationError(f"卡片 id 必须是正整数，收到: {self.id!r}")
        # front/back 复用文本校验；用 object.__setattr__ 写回裁剪后的值（frozen）。
        object.__setattr__(self, "front", _clean_text(self.front, field_name="正面(问题)"))
        object.__setattr__(self, "back", _clean_text(self.back, field_name="背面(答案)"))
        if not isinstance(self.ease, (int, float)) or isinstance(self.ease, bool):
            raise ValidationError(f"ease 必须是数值，收到: {self.ease!r}")
        if float(self.ease) < EASE_FLOOR:
            raise ValidationError(
                f"ease 不得低于下限 {EASE_FLOOR}，收到: {self.ease!r}"
            )
        if not isinstance(self.interval_days, int) or isinstance(self.interval_days, bool) or self.interval_days < 0:
            raise ValidationError(
                f"interval_days 必须是非负整数，收到: {self.interval_days!r}"
            )
        if not isinstance(self.repetitions, int) or isinstance(self.repetitions, bool) or self.repetitions < 0:
            raise ValidationError(
                f"repetitions 必须是非负整数，收到: {self.repetitions!r}"
            )
        object.__setattr__(self, "created", validate_date(self.created))
        object.__setattr__(self, "due", validate_date(self.due))
        if self.last_reviewed is not None:
            object.__setattr__(
                self, "last_reviewed", validate_date(self.last_reviewed)
            )
        # ease 统一存为 float，避免 int/float 混用造成的序列化抖动。
        object.__setattr__(self, "ease", round(float(self.ease), 6))

    @property
    def is_new(self) -> bool:
        """是否为「新卡」（从未成功复习过：repetitions==0 且 interval_days==0）。"""
        return self.repetitions == 0 and self.interval_days == 0

    def is_due_on(self, on_date: str) -> bool:
        """给定某个「今天」日期（ISO），本卡是否到期（due <= on_date）。"""
        return self.due <= validate_date(on_date)

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict。"""
        return {
            "id": self.id,
            "front": self.front,
            "back": self.back,
            "ease": self.ease,
            "interval_days": self.interval_days,
            "repetitions": self.repetitions,
            "due": self.due,
            "created": self.created,
            "last_reviewed": self.last_reviewed,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Card":
        """从存盘 dict 反序列化。缺字段或类型错误将抛 ValidationError。"""
        try:
            return cls(
                id=int(data["id"]),
                front=str(data["front"]),
                back=str(data["back"]),
                ease=float(data.get("ease", INITIAL_EASE)),
                interval_days=int(data.get("interval_days", 0)),
                repetitions=int(data.get("repetitions", 0)),
                due=str(data["due"]),
                created=str(data["created"]),
                last_reviewed=(
                    None
                    if data.get("last_reviewed") in (None, "")
                    else str(data["last_reviewed"])
                ),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(f"卡片记录字段非法: {exc}") from exc


@dataclass(frozen=True)
class Deck:
    """一个卡组（一组卡片的集合）。不可变值对象。

    Attributes:
        name: 卡组名称（唯一，用于命令行按名引用）。
        cards: 卡片列表（tuple，保证不可变）。
        next_card_id: 该卡组内下一张卡片的 id（持久化的单调计数器，见 storage）。
        created: 创建日期（ISO 8601）。
    """

    name: str
    cards: tuple = field(default_factory=tuple)
    next_card_id: int = 1
    created: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "name", _clean_text(self.name, field_name="卡组名称", max_len=128)
        )
        object.__setattr__(self, "cards", tuple(self.cards))
        for card in self.cards:
            if not isinstance(card, Card):
                raise ValidationError(f"卡组的元素必须是 Card，收到: {type(card)!r}")
        if (
            not isinstance(self.next_card_id, int)
            or isinstance(self.next_card_id, bool)
            or self.next_card_id <= 0
        ):
            raise ValidationError(
                f"next_card_id 必须是正整数，收到: {self.next_card_id!r}"
            )
        # next_card_id 必须严格大于已存在卡片的最大 id（单调不复用语义）。
        if self.cards:
            max_id = max(c.id for c in self.cards)
            if self.next_card_id <= max_id:
                raise ValidationError(
                    f"next_card_id({self.next_card_id}) 必须大于最大卡片 id({max_id})"
                )
        object.__setattr__(self, "created", validate_date(self.created))

    def card_by_id(self, card_id: int) -> "Card":
        """按 id 取卡片；不存在抛 ValidationError。"""
        for card in self.cards:
            if card.id == card_id:
                return card
        raise ValidationError(f"卡组 {self.name!r} 中不存在卡片 id={card_id}")

    def with_cards(self, cards, *, next_card_id: int = None) -> "Deck":
        """返回一个替换了卡片列表（及可选 next_card_id）的新 Deck。"""
        return replace(
            self,
            cards=tuple(cards),
            next_card_id=self.next_card_id if next_card_id is None else next_card_id,
        )

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict。"""
        return {
            "name": self.name,
            "next_card_id": self.next_card_id,
            "created": self.created,
            "cards": [c.to_dict() for c in self.cards],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Deck":
        """从存盘 dict 反序列化。"""
        try:
            cards = tuple(Card.from_dict(c) for c in data.get("cards", []))
            # 向后兼容：缺失/非法 next_card_id 时回退到 max(id)+1。
            raw_next = data.get("next_card_id")
            floor = (max((c.id for c in cards), default=0)) + 1
            try:
                next_id = int(raw_next)
                if next_id < floor:
                    next_id = floor
            except (TypeError, ValueError):
                next_id = floor
            return cls(
                name=str(data["name"]),
                cards=cards,
                next_card_id=next_id,
                created=str(data["created"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(f"卡组记录字段非法: {exc}") from exc


def build_card(
    *,
    new_id: int,
    front: str,
    back: str,
    today: str,
) -> Card:
    """从原始输入安全地构造一张「新卡」。

    新卡的 SM-2 初值：ease=INITIAL_EASE(2.5)、interval_days=0、repetitions=0，
    due=today（今天即到期，可立即复习），created=today，last_reviewed=None。
    """
    return Card(
        id=new_id,
        front=front,
        back=back,
        ease=INITIAL_EASE,
        interval_days=0,
        repetitions=0,
        due=validate_date(today),
        created=validate_date(today),
        last_reviewed=None,
    )
