"""统计层（statistics）—— 学习数据画像（纯函数）。

职责：从卡组 / 卡片计算学习统计指标。依赖方向：statistics -> card_model
（只依赖领域层，不做 I/O、不联网）。全部为纯函数，便于独立单元测试。

三类指标：
    1. 今日到期数（today_due_count）——今天到期（due <= today）的卡片张数。
    2. 连续学习天数（study_streak）——从今天往回数，连续每天都有复习记录的天数。
       「学习过的日期」优先取自存储层的 append-only 复习日志（review_log，每次复习追加
       一条学习日期）；给不出 review_log 的旧账本（schema_version 1）回退到以卡片
       last_reviewed 快照推导的旧口径。今天没复习则从昨天起算，允许「今天还没学」不
       打断已有连胜（宽限当天）。
       （改用 review_log 修复了旧口径的有损计数缺陷：last_reviewed 是每卡的单值快照，
       复习会覆盖旧日期，少卡且每日全量复习时学习日期集合被压缩，连胜被系统性低估——
       极端例单卡连续三天每天复习旧口径恒为 1；review_log 逐次追加则忠实保留每一天。）
    3. 掌握度分布（mastery_distribution）——把卡片按 SM-2 状态分成
       new / learning / young / mature 四档，返回各档张数。
           new      : 从未成功复习（is_new：repetitions==0 且 interval_days==0）
           learning : repetitions>=1 但间隔 < 7 天（仍在学习步 / 短间隔）
           young    : 7 <= 间隔 < 21 天
           mature   : 间隔 >= 21 天（已进入长期记忆）
"""

from __future__ import annotations

from datetime import date, timedelta

from .card_model import Card, validate_date

# 掌握度分档的间隔阈值（天）。
LEARNING_MAX = 7    # [1, 7)   天：learning
YOUNG_MAX = 21      # [7, 21)  天：young；>=21：mature

MASTERY_BUCKETS = ("new", "learning", "young", "mature")


def _all_cards(decks):
    """把 {deck_name: Deck} 或 Deck 可迭代摊平成卡片列表。"""
    cards = []
    if isinstance(decks, dict):
        iterable = decks.values()
    else:
        iterable = decks
    for deck in iterable:
        cards.extend(deck.cards)
    return cards


def today_due_count(decks, today: str) -> int:
    """今天到期（due <= today）的卡片总数。"""
    today_iso = validate_date(today)
    return sum(1 for c in _all_cards(decks) if c.due <= today_iso)


def mastery_of(card: Card) -> str:
    """返回单张卡片的掌握度档位（new/learning/young/mature）。"""
    if card.is_new:
        return "new"
    if card.interval_days < LEARNING_MAX:
        return "learning"
    if card.interval_days < YOUNG_MAX:
        return "young"
    return "mature"


def mastery_distribution(decks) -> dict:
    """掌握度分布：返回 {new, learning, young, mature} 各档的张数。"""
    dist = {bucket: 0 for bucket in MASTERY_BUCKETS}
    for card in _all_cards(decks):
        dist[mastery_of(card)] += 1
    return dist


def _reviewed_dates(decks, review_log=None) -> set:
    """收集「学习过的日期」（ISO 字符串）的集合。

    优先来源：给定的 append-only 复习日志 review_log（每项含 "date"）——它逐次追加
    记录学习日期，是无损的日期真源。缺省（review_log 为 None，如旧账本 / 纯函数调用者
    未提供日志）时回退到旧口径：以各卡片的 last_reviewed 快照组成日期集合（有损，复习
    覆盖旧日期）。仅「日期来源」不同，下游连胜计数规则完全一致。

    跨卡组语义（有意的全局指标 / scope guard）：study_streak 是**有意的跨卡组全局
    指标**——review_log 每条虽带 deck 字段，这里**有意忽略** deck，只收集日期集合，
    因此「一天就是一天」，任一卡组在某天有复习即计入当天，多个卡组同日复习去重为一天。
    deck 字段被保留仅用于**溯源 / 未来分析**（不影响当前 study_streak）。这是确认的
    MINOR 范围内的行为：**不**新增「每卡组连胜」（那属于范围蔓延，另需按 deck 过滤日志）。
    """
    if review_log is not None:
        dates = set()
        for entry in review_log:
            raw = entry.get("date") if isinstance(entry, dict) else None
            if raw:
                dates.add(str(raw))
        return dates
    dates = set()
    for card in _all_cards(decks):
        if card.last_reviewed:
            dates.add(card.last_reviewed)
    return dates


def study_streak(decks, today: str, review_log=None) -> int:
    """连续学习天数：从今天往回数连续每天都有复习记录的天数。

    规则：以「学习过的日期集合」从今天开始往回逐日检查；若今天没有复习记录，则允许
    从昨天起算（宽限当天，不打断既有连胜）。一旦遇到某天没有复习记录即停止。返回连续
    天数（今天有学则含今天）。

    日期集合优先取自 append-only review_log（无损，修复少卡/每日全量复习的低估缺陷）；
    未给 review_log 时回退到旧的 last_reviewed 快照推导（向后兼容旧账本）。计数四不变式
    （往回逐日走 / 宽限当天 / 遇缺口停止 / 同日多次只算一天）在两种来源下逐字节一致——
    只有日期来源变了。

    不变式（唯一权威 / 勿从 last_reviewed 重新推导）：存在 v2 review_log 时它是连胜的
    **唯一权威**来源，last_reviewed 仅供展示 / 调度，切勿再据其推导连胜（否则重引低估）。

    示例：今天有学 + 昨天有学 + 前天有学 -> 3；今天没学但昨天/前天有学 -> 2。
    """
    today_iso = validate_date(today)
    reviewed = _reviewed_dates(decks, review_log)
    if not reviewed:
        return 0

    year, month, day = (int(p) for p in today_iso.split("-"))
    cursor = date(year, month, day)

    # 宽限当天：若今天没学，从昨天开始数（今天还没学不算断）。
    if cursor.isoformat() not in reviewed:
        cursor = cursor - timedelta(days=1)

    streak = 0
    while cursor.isoformat() in reviewed:
        streak += 1
        cursor = cursor - timedelta(days=1)
    return streak


def deck_summary(deck, today: str) -> dict:
    """单个卡组的统计摘要：总卡数、今日到期数、掌握度分布。"""
    return {
        "name": deck.name,
        "total_cards": len(deck.cards),
        "due_today": today_due_count([deck], today),
        "mastery": mastery_distribution([deck]),
    }


def overall_stats(decks, today: str, review_log=None) -> dict:
    """全局学习统计画像（供 CLI 的 stats 子命令渲染）。

    review_log 给定时 study_streak 以其为学习日期真源（无损口径）；未给时回退旧的
    last_reviewed 快照推导（向后兼容）。
    """
    all_cards = _all_cards(decks)
    return {
        "total_decks": len(decks) if isinstance(decks, dict) else len(list(decks)),
        "total_cards": len(all_cards),
        "due_today": today_due_count(decks, today),
        "study_streak": study_streak(decks, today, review_log),
        "mastery": mastery_distribution(decks),
    }
