"""scheduler 层单元测试 —— SM-2 算法核心与边界情形（承重测试）。

覆盖要点：
    * next_ease 的 SM-2 公式在 q=0..5 的准确值与 EF 下限 1.3。
    * q<3 重置 repetitions=0、间隔=1，但保留（不重置）EF。
    * 失败卡间隔是 1 天（不是 0）。
    * n=1 固定 1 天、n=2 固定 6 天（与 EF 无关）。
    * n>2 间隔 = ceil(prev_interval * EF')，向上取整。
    * q 边界 3：q=2 走重置支、q=3 走答对支。
    * ease-hell：连续 0 分不会把 EF 压破下限。
    * due = today + interval。
"""

import math
import unittest

from flashcards.card_model import EASE_FLOOR, INITIAL_EASE, build_card
from flashcards.scheduler import (
    FIRST_INTERVAL,
    LAPSE_INTERVAL,
    SECOND_INTERVAL,
    due_cards,
    next_ease,
    next_interval,
    review_card,
)


class NextEaseTests(unittest.TestCase):
    def test_ef_formula_per_quality(self):
        # EF' = EF + (0.1 - (5-q)*(0.08 + (5-q)*0.02))，起始 EF=2.5。
        expected = {
            5: 2.6,    # +0.1
            4: 2.5,    # +0.0
            3: 2.36,   # -0.14
            2: 2.18,   # -0.32
            1: 1.96,   # -0.54
            0: 1.7,    # -0.80
        }
        for q, ef in expected.items():
            self.assertAlmostEqual(next_ease(2.5, q), ef, places=6,
                                   msg=f"q={q}")

    def test_q4_leaves_ease_unchanged(self):
        self.assertAlmostEqual(next_ease(2.5, 4), 2.5, places=6)
        self.assertAlmostEqual(next_ease(1.8, 4), 1.8, places=6)

    def test_ease_floor_1_3(self):
        # 从已经很低的 EF 再打 0 分，不会跌破 1.3。
        self.assertEqual(next_ease(1.3, 0), EASE_FLOOR)
        self.assertEqual(next_ease(1.4, 0), EASE_FLOOR)  # 1.4-0.8=0.6 -> 夹到 1.3
        self.assertGreaterEqual(next_ease(2.5, 0), EASE_FLOOR)

    def test_ease_hell_repeated_zeros_never_below_floor(self):
        ease = INITIAL_EASE
        for _ in range(20):
            ease = next_ease(ease, 0)
            self.assertGreaterEqual(ease, EASE_FLOOR)
        self.assertEqual(ease, EASE_FLOOR)


class NextIntervalTests(unittest.TestCase):
    def test_failed_review_interval_is_one_not_zero(self):
        # q<3：间隔恒为 1 天（LAPSE_INTERVAL），绝不是 0。
        for q in (0, 1, 2):
            self.assertEqual(
                next_interval(repetitions_after=0, prev_interval=30,
                              ease_after=2.5, quality=q),
                LAPSE_INTERVAL,
            )
            self.assertNotEqual(
                next_interval(0, 30, 2.5, q), 0,
                msg="失败卡间隔不能为 0（会导致同日死循环）",
            )

    def test_first_and_second_intervals_fixed(self):
        # n=1 -> 1 天，n=2 -> 6 天，与 EF 无关。
        self.assertEqual(next_interval(1, 0, 2.5, 5), FIRST_INTERVAL)
        self.assertEqual(next_interval(1, 0, 1.3, 5), FIRST_INTERVAL)
        self.assertEqual(next_interval(2, 1, 2.5, 5), SECOND_INTERVAL)
        self.assertEqual(next_interval(2, 1, 1.3, 3), SECOND_INTERVAL)

    def test_n_gt_2_uses_ceil_of_prev_times_ease(self):
        # n>2：ceil(prev_interval * EF')。
        self.assertEqual(next_interval(3, 6, 2.5, 5), math.ceil(6 * 2.5))   # 15
        self.assertEqual(next_interval(3, 6, 2.36, 3), math.ceil(6 * 2.36))  # 15 (14.16->15)
        self.assertEqual(next_interval(4, 15, 2.5, 4), math.ceil(15 * 2.5))  # 38 (37.5->38)

    def test_ceil_rounds_up_not_down(self):
        # 13 * 1.3 = 16.9 -> 17（向上取整，保证间隔严格增长）。
        self.assertEqual(next_interval(3, 13, 1.3, 5), 17)


class ReviewCardTests(unittest.TestCase):
    def _new(self):
        return build_card(new_id=1, front="Q", back="A", today="2026-07-09")

    def test_first_correct_review(self):
        card = self._new()
        r = review_card(card, 5, "2026-07-09")
        self.assertEqual(r.repetitions, 1)
        self.assertEqual(r.interval_days, 1)
        self.assertEqual(r.due, "2026-07-10")   # today + 1
        self.assertEqual(r.last_reviewed, "2026-07-09")
        self.assertAlmostEqual(r.ease, 2.6, places=6)

    def test_second_and_third_correct_reviews(self):
        card = self._new()
        r1 = review_card(card, 4, "2026-07-09")   # n=1, I=1, ease 2.5
        r2 = review_card(r1, 4, "2026-07-10")     # n=2, I=6
        self.assertEqual(r2.repetitions, 2)
        self.assertEqual(r2.interval_days, 6)
        self.assertEqual(r2.due, "2026-07-16")
        r3 = review_card(r2, 4, "2026-07-16")     # n=3, I=ceil(6*2.5)=15
        self.assertEqual(r3.repetitions, 3)
        self.assertEqual(r3.interval_days, 15)
        self.assertEqual(r3.due, "2026-07-31")

    def test_q_below_3_resets_reps_and_interval_but_keeps_ease(self):
        # 先积累进度，再打低分 -> reps 归 0、间隔 1，但 EF 只按公式降、不回初值。
        card = self._new()
        r1 = review_card(card, 5, "2026-07-09")    # ease 2.6, n=1
        r2 = review_card(r1, 5, "2026-07-10")      # ease 2.7, n=2, I=6
        self.assertEqual(r2.repetitions, 2)
        r3 = review_card(r2, 2, "2026-07-16")      # q<3 -> 重置
        self.assertEqual(r3.repetitions, 0, "q<3 应重置 repetitions 为 0")
        self.assertEqual(r3.interval_days, 1, "q<3 间隔应为 1 天")
        self.assertEqual(r3.due, "2026-07-17")
        # 关键：EF 是「保留并按公式演进」，不是重置回 2.5。
        expected_ease = next_ease(r2.ease, 2)      # 2.7 - 0.32 = 2.38
        self.assertAlmostEqual(r3.ease, expected_ease, places=6)
        self.assertNotEqual(r3.ease, INITIAL_EASE)

    def test_q3_is_pass_boundary(self):
        # q=3 走答对支（reps 前进），q=2 走重置支。
        card = self._new()
        pass3 = review_card(card, 3, "2026-07-09")
        self.assertEqual(pass3.repetitions, 1)
        self.assertEqual(pass3.interval_days, 1)
        fail2 = review_card(card, 2, "2026-07-09")
        self.assertEqual(fail2.repetitions, 0)
        self.assertEqual(fail2.interval_days, 1)

    def test_review_returns_new_object_original_unchanged(self):
        card = self._new()
        review_card(card, 5, "2026-07-09")
        self.assertEqual(card.repetitions, 0)  # 原对象不变（不可变值对象）。
        self.assertEqual(card.interval_days, 0)

    def test_bad_quality_rejected(self):
        from flashcards.card_model import ValidationError
        card = self._new()
        for bad in (-1, 6, "x"):
            with self.assertRaises(ValidationError):
                review_card(card, bad, "2026-07-09")


class DueCardsTests(unittest.TestCase):
    def _card(self, cid, due):
        c = build_card(new_id=cid, front=f"Q{cid}", back="A", today="2026-07-01")
        from dataclasses import replace
        return replace(c, due=due)

    def test_filters_and_sorts_by_due_then_id(self):
        cards = [
            self._card(1, "2026-07-10"),
            self._card(2, "2026-07-08"),
            self._card(3, "2026-07-09"),
            self._card(4, "2026-07-08"),
        ]
        due = due_cards(cards, "2026-07-09")
        # due <= 2026-07-09 -> cards 2,3,4（不含 1）；按 (due, id) 排序。
        self.assertEqual([c.id for c in due], [2, 4, 3])

    def test_none_due(self):
        cards = [self._card(1, "2026-08-01")]
        self.assertEqual(due_cards(cards, "2026-07-09"), [])


if __name__ == "__main__":
    unittest.main()
