"""statistics 层单元测试 —— 今日到期 / 连续学习天数 / 掌握度分布。"""

import unittest
from dataclasses import replace

from flashcards.card_model import Deck, build_card
from flashcards.statistics import (
    mastery_distribution,
    mastery_of,
    overall_stats,
    study_streak,
    today_due_count,
)


def _card(cid, *, due="2026-07-09", interval=0, reps=0, last=None):
    c = build_card(new_id=cid, front=f"Q{cid}", back="A", today="2026-07-01")
    return replace(
        c, due=due, interval_days=interval, repetitions=reps, last_reviewed=last
    )


def _deck(name, cards):
    max_id = max((c.id for c in cards), default=0)
    return Deck(name=name, cards=tuple(cards), next_card_id=max_id + 1,
                created="2026-07-01")


class TodayDueTests(unittest.TestCase):
    def test_counts_cards_due_on_or_before_today(self):
        deck = _deck("d", [
            _card(1, due="2026-07-08"),
            _card(2, due="2026-07-09"),
            _card(3, due="2026-07-10"),
        ])
        self.assertEqual(today_due_count({"d": deck}, "2026-07-09"), 2)

    def test_accepts_deck_iterable_and_dict(self):
        deck = _deck("d", [_card(1, due="2026-07-09")])
        self.assertEqual(today_due_count([deck], "2026-07-09"), 1)
        self.assertEqual(today_due_count({"d": deck}, "2026-07-09"), 1)


class MasteryTests(unittest.TestCase):
    def test_mastery_of_each_bucket(self):
        self.assertEqual(mastery_of(_card(1, interval=0, reps=0)), "new")
        self.assertEqual(mastery_of(_card(2, interval=1, reps=1)), "learning")
        self.assertEqual(mastery_of(_card(3, interval=6, reps=2)), "learning")
        self.assertEqual(mastery_of(_card(4, interval=7, reps=3)), "young")
        self.assertEqual(mastery_of(_card(5, interval=20, reps=4)), "young")
        self.assertEqual(mastery_of(_card(6, interval=21, reps=5)), "mature")
        self.assertEqual(mastery_of(_card(7, interval=100, reps=9)), "mature")

    def test_distribution_counts(self):
        deck = _deck("d", [
            _card(1, interval=0, reps=0),    # new
            _card(2, interval=3, reps=1),    # learning
            _card(3, interval=10, reps=3),   # young
            _card(4, interval=30, reps=5),   # mature
            _card(5, interval=0, reps=0),    # new
        ])
        dist = mastery_distribution({"d": deck})
        self.assertEqual(dist, {"new": 2, "learning": 1, "young": 1, "mature": 1})


class StreakTests(unittest.TestCase):
    def test_no_reviews_zero_streak(self):
        deck = _deck("d", [_card(1)])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 0)

    def test_consecutive_days_including_today(self):
        deck = _deck("d", [
            _card(1, last="2026-07-09"),
            _card(2, last="2026-07-08"),
            _card(3, last="2026-07-07"),
        ])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 3)

    def test_grace_when_today_not_yet_studied(self):
        # 今天还没学，但昨天/前天学过 -> 连胜从昨天起算，不算断。
        deck = _deck("d", [
            _card(1, last="2026-07-08"),
            _card(2, last="2026-07-07"),
        ])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 2)

    def test_broken_streak_stops_at_gap(self):
        deck = _deck("d", [
            _card(1, last="2026-07-09"),
            _card(2, last="2026-07-08"),
            # 缺 2026-07-07
            _card(3, last="2026-07-06"),
        ])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 2)

    def test_duplicate_review_dates_count_once(self):
        deck = _deck("d", [
            _card(1, last="2026-07-09"),
            _card(2, last="2026-07-09"),   # 同一天多张，只算一天
            _card(3, last="2026-07-08"),
        ])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 2)


class StreakReviewLogTests(unittest.TestCase):
    """连续学习天数改用 append-only review_log 后的回归（缺陷闭合）。

    旧口径以每卡 last_reviewed 快照推导：单卡连续三天每天复习时，last_reviewed 只保留
    最后一天，学习日期集合被压缩为 {今天} -> streak 恒为 1（有损低估）。改以 review_log
    逐次追加的学习日期推导后，同一场景应正确得到 3。
    """

    def test_single_card_three_consecutive_days_from_log(self):
        # 单卡连续三天每天复习：last_reviewed 只剩最后一天（旧口径会低估为 1）。
        deck = _deck("d", [_card(1, last="2026-07-09")])
        review_log = [
            {"deck": "d", "card_id": 1, "date": "2026-07-07"},
            {"deck": "d", "card_id": 1, "date": "2026-07-08"},
            {"deck": "d", "card_id": 1, "date": "2026-07-09"},
        ]
        # 缺陷闭合：日志推导得到真实连胜 3（旧口径的 last_reviewed 推导只会给 1）。
        self.assertEqual(
            study_streak({"d": deck}, "2026-07-09", review_log), 3
        )
        # 反证旧口径：不传 review_log（回退 last_reviewed 快照）时正是被修复的低估 1。
        self.assertEqual(study_streak({"d": deck}, "2026-07-09"), 1)

    def test_log_preserves_all_four_counting_invariants(self):
        # 日期来源换成 review_log 后，四条计数不变式必须逐条仍然成立。
        base_deck = _deck("d", [_card(1, last="2026-07-09")])

        def log(*dates):
            return [{"deck": "d", "card_id": 1, "date": d} for d in dates]

        # (1) 往回逐日 + 含今天：今天/昨天/前天都有 -> 3。
        self.assertEqual(
            study_streak({"d": base_deck}, "2026-07-09",
                         log("2026-07-07", "2026-07-08", "2026-07-09")), 3)
        # (2) 宽限当天：今天没学但昨天/前天有 -> 从昨天起算 2，不算断。
        self.assertEqual(
            study_streak({"d": base_deck}, "2026-07-09",
                         log("2026-07-07", "2026-07-08")), 2)
        # (3) 遇缺口停止：缺 07-07 -> 只数到 07-08 停，得 2。
        self.assertEqual(
            study_streak({"d": base_deck}, "2026-07-09",
                         log("2026-07-06", "2026-07-08", "2026-07-09")), 2)
        # (4) 同日多条只算一天：同一天两条日志不重复计数 -> 2（07-08/07-09）。
        self.assertEqual(
            study_streak({"d": base_deck}, "2026-07-09",
                         log("2026-07-09", "2026-07-09", "2026-07-08")), 2)

    def test_empty_log_yields_zero_streak(self):
        # 空日志（有卡但从未复习）-> 0，与旧口径「无复习记录」一致。
        deck = _deck("d", [_card(1)])
        self.assertEqual(study_streak({"d": deck}, "2026-07-09", []), 0)

    def test_overall_stats_uses_review_log_when_given(self):
        # overall_stats 传入 review_log 时，study_streak 走无损日志口径。
        deck = _deck("d", [_card(1, due="2026-07-09", last="2026-07-09")])
        review_log = [
            {"deck": "d", "card_id": 1, "date": "2026-07-08"},
            {"deck": "d", "card_id": 1, "date": "2026-07-09"},
        ]
        stats = overall_stats({"d": deck}, "2026-07-09", review_log)
        self.assertEqual(stats["study_streak"], 2)
        # 不传 review_log 时回退旧口径（单卡快照）-> 1，证明来源切换真实生效。
        self.assertEqual(overall_stats({"d": deck}, "2026-07-09")["study_streak"], 1)

    def test_cross_deck_dates_dedupe_and_span_streak(self):
        # Q3：study_streak 是有意的跨卡组全局指标——deck 字段被忽略，一天即一天。
        decks = {
            "deckA": _deck("deckA", [_card(1)]),
            "deckB": _deck("deckB", [_card(1)]),
        }
        # 不同卡组在相邻两天各复习 -> 连胜跨卡组延展为 2。
        adjacent = [
            {"deck": "deckA", "card_id": 1, "date": "2026-07-08"},
            {"deck": "deckB", "card_id": 1, "date": "2026-07-09"},
        ]
        self.assertEqual(study_streak(decks, "2026-07-09", adjacent), 2)
        # 同一天两个不同卡组各复习一次 -> 去重为 1 个学习日（同日只算一天）。
        same_day = [
            {"deck": "deckA", "card_id": 1, "date": "2026-07-09"},
            {"deck": "deckB", "card_id": 1, "date": "2026-07-09"},
        ]
        self.assertEqual(study_streak(decks, "2026-07-09", same_day), 1)

    def test_streak_crosses_month_boundary_via_log(self):
        # Q5（LEVEL_C）：连胜跨月边界 06-30 -> 07-01 用 date 运算，不因字符串减法出错。
        deck = _deck("d", [_card(1)])
        review_log = [
            {"deck": "d", "card_id": 1, "date": "2026-06-30"},
            {"deck": "d", "card_id": 1, "date": "2026-07-01"},
        ]
        self.assertEqual(study_streak({"d": deck}, "2026-07-01", review_log), 2)

    def test_duplicate_log_entry_is_idempotent(self):
        # Q5（LEVEL_C）：同 deck/card/date 的重复日志条目对连胜幂等（集合去重）。
        deck = _deck("d", [_card(1)])
        review_log = [
            {"deck": "d", "card_id": 1, "date": "2026-07-09"},
            {"deck": "d", "card_id": 1, "date": "2026-07-09"},  # 完全重复
            {"deck": "d", "card_id": 1, "date": "2026-07-08"},
        ]
        # 重复条目不额外计天 -> 仍是 2（07-08 / 07-09）。
        self.assertEqual(study_streak({"d": deck}, "2026-07-09", review_log), 2)


class OverallStatsTests(unittest.TestCase):
    def test_overall_shape(self):
        d1 = _deck("a", [_card(1, due="2026-07-09", last="2026-07-09")])
        d2 = _deck("b", [_card(1, due="2026-07-10", interval=30, reps=5)])
        stats = overall_stats({"a": d1, "b": d2}, "2026-07-09")
        self.assertEqual(stats["total_decks"], 2)
        self.assertEqual(stats["total_cards"], 2)
        self.assertEqual(stats["due_today"], 1)
        self.assertEqual(stats["study_streak"], 1)
        self.assertEqual(stats["mastery"]["mature"], 1)
        self.assertEqual(stats["mastery"]["new"], 1)


if __name__ == "__main__":
    unittest.main()
