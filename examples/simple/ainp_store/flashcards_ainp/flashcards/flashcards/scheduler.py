"""调度算法层（scheduler）—— SM-2 类间隔重复算法的核心。

这是整个工具的算法心脏，也是测试重点（尤其边界情形）。依赖方向：
scheduler -> card_model（只依赖领域层，不做 I/O、不联网）。

SM-2 算法（SuperMemo-2，Piotr Woźniak）规范实现
=================================================

给定一张卡片当前的记忆状态 (repetitions n, ease EF, interval I) 和本次复习质量
q ∈ {0,1,2,3,4,5}，计算下一次复习的新状态：

1. 更新 ease factor（EF），无论 q 大小都先更新：

       EF' = EF + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))

   然后夹到下限：EF' = max(EF', 1.3)。
   直觉：q=5 时 EF' = EF + 0.1（变容易）；q=4 时 EF' = EF（不变）；
   q=3 时 EF' = EF - 0.14（变难）；q 越低降得越多。EF 只有下限 1.3，无上限。

2. 更新间隔 I 与连续答对次数 n：

   - 若 q < 3（没答对，MIN_PASS_QUALITY=3 是「通过线」）：
         重置 repetitions n -> 0，间隔 I -> 1 天（明天再来）。
         **保留（不重置）EF' —— 只重置进度，不惩罚容易度到初值**（规范语义）。
   - 若 q >= 3（答对）：
         n -> n + 1，并按 n 算间隔：
             n == 1 -> I = 1 天
             n == 2 -> I = 6 天
             n >  2 -> I = ceil(I_prev * EF')   （用更新后的 EF'）

3. 下次到期日 due = today + I 天。

关键边界（测试承重点）：
    * q<3 重置 n=0、I=1，但 **保留 EF'**（不回到 2.5）。
    * 失败卡的间隔是 1 天（不是 0 天——0 会导致「同一天无限复习」死循环）。
    * EF 下限 1.3（连续低分不会把 EF 压到 0 或负数造成间隔崩塌 / ease-hell）。
    * n=1 固定 1 天、n=2 固定 6 天（与 EF 无关，SM-2 规范的两个「学习步」）。
    * n>2 的间隔用 math.ceil 向上取整（避免间隔停滞不前）。
    * q 边界 3（通过/不通过的临界）：q=2 走重置支、q=3 走答对支。
"""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date, timedelta

from .card_model import EASE_FLOOR, Card, validate_date, validate_quality

# 通过线：q >= 3 视为「答对」，q < 3 视为「没答对」（需要重来）。
MIN_PASS_QUALITY = 3

# 前两个「学习步」的固定间隔（天），与 EF 无关（SM-2 规范）。
FIRST_INTERVAL = 1
SECOND_INTERVAL = 6

# 没答对时的重试间隔（天）——1 天而非 0 天，避免同日死循环。
LAPSE_INTERVAL = 1


def next_ease(ease: float, quality: int) -> float:
    """按 SM-2 公式计算更新后的 ease factor，并夹到下限 1.3。

    EF' = EF + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)), 然后 max(EF', 1.3)。

    Raises:
        ValidationError: 若 quality 不在 0..5。
    """
    q = validate_quality(quality)
    delta = 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02)
    updated = ease + delta
    if updated < EASE_FLOOR:
        updated = EASE_FLOOR
    # 6 位小数四舍五入，避免二进制浮点尾巴污染存盘/断言。
    return round(updated, 6)


def next_interval(repetitions_after: int, prev_interval: int, ease_after: float, quality: int) -> int:
    """计算更新后的复习间隔（天）。

    Args:
        repetitions_after: **更新后**的连续答对次数（q>=3 时为 n+1；q<3 时为 0）。
        prev_interval: 更新前的间隔（天）。
        ease_after: 更新后的 ease factor（用于 n>2 的间隔计算）。
        quality: 本次复习质量 0..5。

    Returns:
        新的间隔天数（>= 1）。
    """
    q = validate_quality(quality)
    if q < MIN_PASS_QUALITY:
        # 没答对：明天再来（间隔 1 天，不是 0）。
        return LAPSE_INTERVAL
    # 答对：按更新后的连续答对次数 n 决定间隔。
    if repetitions_after <= 1:
        return FIRST_INTERVAL
    if repetitions_after == 2:
        return SECOND_INTERVAL
    # n > 2：上一间隔 × 更新后的 EF，向上取整（保证严格增长、不停滞）。
    return int(math.ceil(prev_interval * ease_after))


def _add_days(iso_date: str, days: int) -> str:
    """在 ISO 日期上加 days 天，返回 ISO 日期字符串。"""
    clean = validate_date(iso_date)
    year, month, day = (int(p) for p in clean.split("-"))
    result = date(year, month, day) + timedelta(days=days)
    return result.isoformat()


def review_card(card: Card, quality, today: str) -> Card:
    """对一张卡片应用一次 SM-2 复习，返回更新记忆状态后的新卡片。

    这是本层对外的主入口：把 ease / interval / repetitions / due / last_reviewed
    全部按 SM-2 规范更新（见模块 docstring）。原卡片不可变——返回一个新 Card。

    Args:
        card: 被复习的卡片（当前记忆状态）。
        quality: 复习质量 0..5（越界抛 ValidationError）。
        today: 复习发生的日期（ISO 8601）——下次到期日以此为基准计算。

    Returns:
        更新后的新 Card（due = today + 新间隔）。
    """
    q = validate_quality(quality)
    today_iso = validate_date(today)

    ease_after = next_ease(card.ease, q)

    if q < MIN_PASS_QUALITY:
        # 没答对：重置连续答对次数为 0（进度归零），但保留更新后的 EF。
        repetitions_after = 0
    else:
        repetitions_after = card.repetitions + 1

    interval_after = next_interval(
        repetitions_after=repetitions_after,
        prev_interval=card.interval_days,
        ease_after=ease_after,
        quality=q,
    )

    due_after = _add_days(today_iso, interval_after)

    return replace(
        card,
        ease=ease_after,
        interval_days=interval_after,
        repetitions=repetitions_after,
        due=due_after,
        last_reviewed=today_iso,
    )


def due_cards(cards, today: str):
    """从一组卡片中筛出「今天到期」的卡片（due <= today），按 due 升序稳定排序。

    Args:
        cards: 可迭代的 Card 集合。
        today: 今天日期（ISO 8601）。

    Returns:
        到期卡片的 list（due 早的排前面；due 相同按 id 升序稳定）。
    """
    today_iso = validate_date(today)
    due = [c for c in cards if c.due <= today_iso]
    return sorted(due, key=lambda c: (c.due, c.id))
