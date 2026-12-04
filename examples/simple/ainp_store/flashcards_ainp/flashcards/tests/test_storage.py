"""storage 层单元测试 —— 用 tempfile 隔离真实磁盘。

覆盖：持久化往返、崩溃安全原子写不留临时文件、损坏文件报错、每个卡组各自的
next_card_id 单调持久（删除后不复用 id 的回归）、更新卡片回写、旧账本向后兼容。
"""

import json
import os
import tempfile
import unittest

from flashcards.card_model import ValidationError
from flashcards.storage import STORE_SCHEMA_VERSION, Storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "cards.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_empty_when_no_file(self):
        self.assertEqual(self.store.load_all(), {})
        self.assertEqual(self.store.deck_names(), [])

    def test_create_and_load_deck(self):
        self.store.create_deck("日语 N5", "2026-07-09")
        deck = self.store.load_deck("日语 N5")
        self.assertEqual(deck.name, "日语 N5")
        self.assertEqual(len(deck.cards), 0)
        self.assertEqual(self.store.deck_names(), ["日语 N5"])

    def test_duplicate_deck_rejected(self):
        self.store.create_deck("d", "2026-07-09")
        with self.assertRaises(ValidationError):
            self.store.create_deck("d", "2026-07-09")

    def test_add_card_roundtrip(self):
        self.store.create_deck("d", "2026-07-09")
        card = self.store.add_card("d", "问题?", "答案", "2026-07-09")
        self.assertEqual(card.id, 1)
        deck = self.store.load_deck("d")
        self.assertEqual(len(deck.cards), 1)
        self.assertEqual(deck.cards[0].front, "问题?")
        self.assertEqual(deck.next_card_id, 2)

    def test_add_card_to_missing_deck_rejected(self):
        with self.assertRaises(ValidationError):
            self.store.add_card("nope", "Q", "A", "2026-07-09")

    def test_next_card_id_is_monotonic(self):
        self.store.create_deck("d", "2026-07-09")
        c1 = self.store.add_card("d", "Q1", "A1", "2026-07-09")
        c2 = self.store.add_card("d", "Q2", "A2", "2026-07-09")
        c3 = self.store.add_card("d", "Q3", "A3", "2026-07-09")
        self.assertEqual([c1.id, c2.id, c3.id], [1, 2, 3])
        self.assertEqual(self.store.load_deck("d").next_card_id, 4)

    def test_delete_does_not_reuse_id(self):
        # 核心回归：删掉当前最大 id 后再 add，不复用该 id。
        self.store.create_deck("d", "2026-07-09")
        self.store.add_card("d", "Q1", "A1", "2026-07-09")   # id=1
        c2 = self.store.add_card("d", "Q2", "A2", "2026-07-09")  # id=2
        self.store.delete_card("d", c2.id)                    # 删掉最大 id=2
        deck = self.store.load_deck("d")
        self.assertEqual([c.id for c in deck.cards], [1])
        self.assertEqual(deck.next_card_id, 3, "删除不应回退 next_card_id")
        c3 = self.store.add_card("d", "Q3", "A3", "2026-07-09")
        self.assertEqual(c3.id, 3, "删除后新增必须得到全新 id，不复用 2")

    def test_delete_missing_card_rejected(self):
        self.store.create_deck("d", "2026-07-09")
        with self.assertRaises(ValidationError):
            self.store.delete_card("d", 999)

    def test_update_card_writes_back(self):
        from flashcards.scheduler import review_card
        self.store.create_deck("d", "2026-07-09")
        card = self.store.add_card("d", "Q", "A", "2026-07-09")
        reviewed = review_card(card, 5, "2026-07-09")
        self.store.update_card("d", reviewed)
        again = self.store.load_deck("d").card_by_id(card.id)
        self.assertEqual(again.repetitions, 1)
        self.assertEqual(again.interval_days, 1)
        self.assertEqual(again.last_reviewed, "2026-07-09")

    def test_update_missing_card_rejected(self):
        from flashcards.card_model import build_card
        self.store.create_deck("d", "2026-07-09")
        ghost = build_card(new_id=42, front="Q", back="A", today="2026-07-09")
        with self.assertRaises(ValidationError):
            self.store.update_card("d", ghost)

    def test_corrupt_file_raises(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{ this is not valid json ")
        with self.assertRaises(ValidationError):
            self.store.load_all()

    def test_missing_decks_key_rejected(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"schema_version": 1}, fh)
        with self.assertRaises(ValidationError):
            self.store.load_all()

    def test_atomic_write_leaves_no_temp_files(self):
        self.store.create_deck("d", "2026-07-09")
        self.store.add_card("d", "Q", "A", "2026-07-09")
        leftovers = [f for f in os.listdir(self._tmp.name) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [], "原子写不应遗留临时文件")

    def test_on_disk_schema_version(self):
        self.store.create_deck("d", "2026-07-09")
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["schema_version"], STORE_SCHEMA_VERSION)

    def test_backward_compat_legacy_ledger_missing_next_id(self):
        # 手写一个缺失 next_card_id 的旧账本 -> 回退 max(id)+1，且不冲突。
        legacy = {
            "schema_version": 1,
            "decks": {
                "d": {
                    "name": "d",
                    "created": "2026-07-01",
                    "cards": [
                        {"id": 5, "front": "Q5", "back": "A5", "ease": 2.5,
                         "interval_days": 0, "repetitions": 0, "due": "2026-07-01",
                         "created": "2026-07-01", "last_reviewed": None},
                    ],
                }
            },
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(legacy, fh, ensure_ascii=False)
        deck = self.store.load_deck("d")
        self.assertEqual(deck.next_card_id, 6)
        new = self.store.add_card("d", "Q6", "A6", "2026-07-09")
        self.assertEqual(new.id, 6, "旧账本新增 id 应从 max(id)+1 起，不与既有冲突")


class ReviewLogTests(unittest.TestCase):
    """append-only review_log 的持久化与旧账本向后兼容（B0）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "cards.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_append_review_persists_entries_in_order(self):
        self.store.create_deck("d", "2026-07-09")
        self.store.add_card("d", "Q", "A", "2026-07-07")
        e1 = self.store.append_review("d", 1, "2026-07-07")
        e2 = self.store.append_review("d", 1, "2026-07-08")
        self.assertEqual(e1, {"deck": "d", "card_id": 1, "date": "2026-07-07"})
        # 追加是纯增量：两条按追加顺序落盘，且 review_log() 能读回。
        log = self.store.review_log()
        self.assertEqual(len(log), 2)
        self.assertEqual([r["date"] for r in log], ["2026-07-07", "2026-07-08"])
        self.assertEqual(log[1], e2)

    def test_append_review_survives_reload(self):
        # 落盘的 review_log 应能被一个全新的 Storage 实例读回（真持久化）。
        self.store.create_deck("d", "2026-07-09")
        self.store.add_card("d", "Q", "A", "2026-07-09")
        self.store.append_review("d", 1, "2026-07-09")
        fresh = Storage(self.path)
        self.assertEqual(len(fresh.review_log()), 1)
        self.assertEqual(fresh.review_log()[0]["date"], "2026-07-09")

    def test_append_review_rejects_bad_date(self):
        self.store.create_deck("d", "2026-07-09")
        with self.assertRaises(ValidationError):
            self.store.append_review("d", 1, "2026-02-30")  # 非法日历日 -> 拒绝。

    def test_deck_writes_preserve_existing_log(self):
        # 追加日志后再做一次写卡组操作（add_card），既有 review_log 不能被清空。
        self.store.create_deck("d", "2026-07-09")
        self.store.add_card("d", "Q1", "A1", "2026-07-09")
        self.store.append_review("d", 1, "2026-07-09")
        self.store.add_card("d", "Q2", "A2", "2026-07-09")  # 写卡组，不应清空日志。
        self.assertEqual(len(self.store.review_log()), 1)

    def test_on_disk_schema_version_is_two(self):
        self.store.create_deck("d", "2026-07-09")
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["schema_version"], 2)
        self.assertIn("review_log", raw)  # v2 账本落盘即带 review_log 键。

    def test_backward_compat_v1_ledger_without_review_log(self):
        # 手写一个 schema_version 1 的旧账本（无 review_log 键）：读入回退空日志，
        # 不报错、不丢数据；追加一条后升级为带日志的 v2 落盘。
        legacy = {
            "schema_version": 1,
            "decks": {
                "d": {
                    "name": "d",
                    "next_card_id": 2,
                    "created": "2026-07-01",
                    "cards": [
                        {"id": 1, "front": "Q1", "back": "A1", "ease": 2.5,
                         "interval_days": 0, "repetitions": 0, "due": "2026-07-01",
                         "created": "2026-07-01", "last_reviewed": None},
                    ],
                }
            },
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(legacy, fh, ensure_ascii=False)
        # 旧账本无 review_log -> 读回空日志（legacy 回退，零数据丢失）。
        self.assertEqual(self.store.review_log(), [])
        # 旧账本仍能正常加载卡组（无迁移脚本）。
        self.assertEqual(len(self.store.load_deck("d").cards), 1)
        # 追加一条复习后，日志有 1 条，且落盘 schema 升级为 2。
        self.store.append_review("d", 1, "2026-07-09")
        self.assertEqual(len(self.store.review_log()), 1)
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["schema_version"], 2)

    def test_v1_ledger_non_review_write_silently_upgrades_no_data_loss(self):
        # Q4：非复习写（add_card）对既有 v1 账本触发静默 schema 1->2 升级，
        # 且保留既有 deck/card、review_log 保持 []（零数据丢失）。
        legacy = {
            "schema_version": 1,
            "decks": {
                "d": {
                    "name": "d",
                    "next_card_id": 2,
                    "created": "2026-07-01",
                    "cards": [
                        {"id": 1, "front": "旧卡Q", "back": "旧卡A", "ease": 2.5,
                         "interval_days": 6, "repetitions": 2, "due": "2026-07-15",
                         "created": "2026-07-01", "last_reviewed": "2026-07-09"},
                    ],
                }
            },
        }
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(legacy, fh, ensure_ascii=False)
        # 前置：读回时旧账本无 review_log -> 空日志（不改盘）。
        self.assertEqual(self.store.review_log(), [])

        # 一次纯「非复习」写：add_card（不经 append_review）。
        new = self.store.add_card("d", "新卡Q", "新卡A", "2026-07-10")
        self.assertEqual(new.id, 2, "新卡 id 应消费 next_card_id=2")

        # 落盘的 schema 静默升级为 2。
        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["schema_version"], 2, "非复习写应把盘上 schema 升级为 2")
        self.assertIn("review_log", raw, "升级后落盘应带 review_log 键")

        # 零数据丢失：原有卡片仍在（含其 SM-2 状态），新卡也在。
        deck = self.store.load_deck("d")
        by_id = {c.id: c for c in deck.cards}
        self.assertEqual(sorted(by_id.keys()), [1, 2])
        self.assertEqual(by_id[1].front, "旧卡Q")
        self.assertEqual(by_id[1].repetitions, 2, "既有卡的 SM-2 状态不能丢")
        self.assertEqual(by_id[1].last_reviewed, "2026-07-09")

        # review_log 在这次非复习写后仍为空（升级不凭空造复习记录）。
        self.assertEqual(self.store.review_log(), [])


if __name__ == "__main__":
    unittest.main()
