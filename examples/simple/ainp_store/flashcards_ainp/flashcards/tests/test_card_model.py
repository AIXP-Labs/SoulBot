"""card_model 层单元测试：取值域校验、Card/Deck 构造与序列化。"""

import unittest

from flashcards.card_model import (
    EASE_FLOOR,
    INITIAL_EASE,
    Card,
    Deck,
    ValidationError,
    build_card,
    validate_date,
    validate_quality,
)


class ValidateQualityTests(unittest.TestCase):
    def test_valid_range(self):
        for q in range(0, 6):
            self.assertEqual(validate_quality(q), q)
            self.assertEqual(validate_quality(str(q)), q)

    def test_out_of_range_rejected(self):
        for bad in (-1, 6, 10, -5):
            with self.assertRaises(ValidationError):
                validate_quality(bad)

    def test_non_integer_rejected(self):
        for bad in ("x", "", None, "3.5"):
            with self.assertRaises(ValidationError):
                validate_quality(bad)

    def test_bool_rejected(self):
        # bool 是 int 子类，必须显式拒绝以免 True 被当作 1。
        with self.assertRaises(ValidationError):
            validate_quality(True)


class ValidateDateTests(unittest.TestCase):
    def test_valid_iso(self):
        self.assertEqual(validate_date("2026-07-09"), "2026-07-09")
        self.assertEqual(validate_date("  2026-01-01 "), "2026-01-01")

    def test_bad_format_rejected(self):
        for bad in ("2026/07/09", "26-7-9", "July 9", ""):
            with self.assertRaises(ValidationError):
                validate_date(bad)

    def test_impossible_calendar_date_rejected(self):
        for bad in ("2026-02-30", "2026-13-01", "2026-00-10"):
            with self.assertRaises(ValidationError):
                validate_date(bad)


class CardTests(unittest.TestCase):
    def test_build_new_card_defaults(self):
        card = build_card(new_id=1, front="Q?", back="A", today="2026-07-09")
        self.assertEqual(card.id, 1)
        self.assertEqual(card.front, "Q?")
        self.assertEqual(card.back, "A")
        self.assertEqual(card.ease, INITIAL_EASE)
        self.assertEqual(card.interval_days, 0)
        self.assertEqual(card.repetitions, 0)
        self.assertEqual(card.due, "2026-07-09")
        self.assertTrue(card.is_new)
        self.assertIsNone(card.last_reviewed)

    def test_empty_front_or_back_rejected(self):
        with self.assertRaises(ValidationError):
            build_card(new_id=1, front="   ", back="A", today="2026-07-09")
        with self.assertRaises(ValidationError):
            build_card(new_id=1, front="Q", back="", today="2026-07-09")

    def test_bad_id_rejected(self):
        for bad in (0, -1, True):
            with self.assertRaises(ValidationError):
                Card(id=bad, front="Q", back="A", due="2026-07-09", created="2026-07-09")

    def test_ease_floor_enforced(self):
        with self.assertRaises(ValidationError):
            Card(
                id=1, front="Q", back="A", ease=EASE_FLOOR - 0.01,
                due="2026-07-09", created="2026-07-09",
            )

    def test_negative_interval_or_reps_rejected(self):
        with self.assertRaises(ValidationError):
            Card(id=1, front="Q", back="A", interval_days=-1,
                 due="2026-07-09", created="2026-07-09")
        with self.assertRaises(ValidationError):
            Card(id=1, front="Q", back="A", repetitions=-1,
                 due="2026-07-09", created="2026-07-09")

    def test_serialization_roundtrip(self):
        card = build_card(new_id=7, front="正面", back="背面", today="2026-07-09")
        restored = Card.from_dict(card.to_dict())
        self.assertEqual(card, restored)

    def test_is_due_on(self):
        card = build_card(new_id=1, front="Q", back="A", today="2026-07-09")
        self.assertTrue(card.is_due_on("2026-07-09"))
        self.assertTrue(card.is_due_on("2026-07-10"))
        self.assertFalse(card.is_due_on("2026-07-08"))


class DeckTests(unittest.TestCase):
    def _card(self, cid, due="2026-07-09"):
        return build_card(new_id=cid, front=f"Q{cid}", back=f"A{cid}", today="2026-07-09")

    def test_empty_deck(self):
        deck = Deck(name="日语", created="2026-07-09")
        self.assertEqual(deck.name, "日语")
        self.assertEqual(deck.cards, ())
        self.assertEqual(deck.next_card_id, 1)

    def test_next_id_must_exceed_max_card_id(self):
        c1, c2 = self._card(1), self._card(2)
        with self.assertRaises(ValidationError):
            Deck(name="d", cards=(c1, c2), next_card_id=2, created="2026-07-09")
        # 合法：next_card_id > max id。
        deck = Deck(name="d", cards=(c1, c2), next_card_id=3, created="2026-07-09")
        self.assertEqual(deck.next_card_id, 3)

    def test_card_by_id(self):
        c1 = self._card(1)
        deck = Deck(name="d", cards=(c1,), next_card_id=2, created="2026-07-09")
        self.assertIs(deck.card_by_id(1), c1)
        with self.assertRaises(ValidationError):
            deck.card_by_id(99)

    def test_deck_roundtrip(self):
        c1 = self._card(1)
        deck = Deck(name="d", cards=(c1,), next_card_id=2, created="2026-07-09")
        restored = Deck.from_dict(deck.to_dict())
        self.assertEqual(deck, restored)

    def test_from_dict_backward_compat_next_id(self):
        # 旧账本缺失 next_card_id -> 回退 max(id)+1。
        c1 = self._card(3)
        raw = {"name": "d", "created": "2026-07-09", "cards": [c1.to_dict()]}
        deck = Deck.from_dict(raw)
        self.assertEqual(deck.next_card_id, 4)
        # 存盘 next_id 落后 -> 提升到 max(id)+1。
        raw2 = {"name": "d", "next_card_id": 2, "created": "2026-07-09",
                "cards": [c1.to_dict()]}
        deck2 = Deck.from_dict(raw2)
        self.assertEqual(deck2.next_card_id, 4)


if __name__ == "__main__":
    unittest.main()
