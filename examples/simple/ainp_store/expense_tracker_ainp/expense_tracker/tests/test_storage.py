"""storage 层单元测试：JSON 持久化与崩溃安全原子写。

用 tempfile.TemporaryDirectory 隔离真实磁盘（C1：storage 测试隔离），
绝不触碰用户主目录下的真实账本文件。
"""

import json
import os
import tempfile
import unittest

from expense_tracker.model import (
    TYPE_EXPENSE,
    TYPE_INCOME,
    Transaction,
    ValidationError,
)
from expense_tracker.budget import DEFAULT_BUDGET, BudgetConfig
from expense_tracker.category import CategoryRegistry, add_custom
from expense_tracker.recurring import RecurringTemplate
from expense_tracker.storage import STORE_SCHEMA_VERSION, Storage


class StorageTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_load_missing_file_returns_empty(self):
        self.assertEqual(self.store.load(), [])

    def test_add_assigns_incrementing_ids(self):
        t1 = self.store.add(
            Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01")
        )
        t2 = self.store.add(
            Transaction(0, TYPE_INCOME, 5000, "salary", "2026-07-02")
        )
        self.assertEqual(t1.id, 1)
        self.assertEqual(t2.id, 2)

    def test_persist_and_reload(self):
        self.store.add(Transaction(0, TYPE_EXPENSE, 1200, "food", "2026-07-01"))
        reloaded = Storage(self.path).load()
        self.assertEqual(len(reloaded), 1)
        self.assertEqual(reloaded[0].amount_cents, 1200)

    def test_amount_persisted_as_integer_cents_not_float(self):
        # 直接读原始 JSON，断言金额是整数分（int），绝不落浮点。
        self.store.add(Transaction(0, TYPE_EXPENSE, 1234, "food", "2026-07-01"))
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], STORE_SCHEMA_VERSION)
        amount = raw["transactions"][0]["amount_cents"]
        self.assertIsInstance(amount, int)
        self.assertEqual(amount, 1234)

    def test_atomic_write_leaves_no_temp_files(self):
        self.store.add(Transaction(0, TYPE_EXPENSE, 100, "food", "2026-07-01"))
        leftovers = [
            name
            for name in os.listdir(self._tmp.name)
            if name.startswith(".expenses-") and name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])

    def test_atomic_write_preserves_old_file_on_failure(self):
        # 先写入一条正常记录，再模拟写盘中途失败，断言旧文件仍完好。
        self.store.add(Transaction(0, TYPE_EXPENSE, 500, "food", "2026-07-01"))
        original = Storage(self.path).load()

        class Boom(Exception):
            pass

        # 用一个会在序列化后抛错的对象触发写失败路径。
        broken = Storage(self.path)
        real_atomic = broken._atomic_write

        def failing_atomic(_text):
            raise Boom("simulated disk failure")

        broken._atomic_write = failing_atomic  # type: ignore[assignment]
        with self.assertRaises(Boom):
            broken.save_all(original + [
                Transaction(0, TYPE_INCOME, 999, "salary", "2026-07-02")
            ])
        # 旧账本必须原封不动（原子替换从未发生）。
        self.assertEqual(Storage(self.path).load(), original)
        del real_atomic

    def test_corrupt_file_raises(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{ this is not valid json")
        with self.assertRaises(ValidationError):
            Storage(self.path).load()

    def test_missing_transactions_key_raises(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1}, handle)
        with self.assertRaises(ValidationError):
            Storage(self.path).load()

    def test_empty_path_rejected(self):
        with self.assertRaises(ValidationError):
            Storage("")


class NextIdMonotonicTests(unittest.TestCase):
    """v1.1.0：next_id 持久化单调递增 + delete 后不复用 id 的回归测试。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def _add(self, cents=1000, cat="food", day="2026-07-01"):
        return self.store.add(Transaction(0, TYPE_EXPENSE, cents, cat, day))

    def test_next_id_persisted_after_add(self):
        # 新增两笔后，存盘的 next_id 应前进到 3（已发放 1、2）。
        self._add()
        self._add()
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["next_id"], 3)

    def test_delete_does_not_roll_back_next_id_then_add_no_reuse(self):
        # 核心回归：删除当前最大 id 后再新增，绝不复用那个已发放过的 id。
        self._add()  # id=1
        t2 = self._add()  # id=2（当前最大）
        self.store.delete(t2.id)
        t3 = self._add()  # 必须是 3，而不是复用 2。
        self.assertEqual(t3.id, 3)
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["next_id"], 4)
        ids = [t.id for t in Storage(self.path).load()]
        self.assertEqual(sorted(ids), [1, 3])  # 2 被删且未被复用。

    def test_delete_returns_removed_and_persists(self):
        self._add()
        t2 = self._add(cents=5000, cat="salary")
        removed = self.store.delete(t2.id)
        self.assertEqual(removed.id, 2)
        self.assertEqual(removed.amount_cents, 5000)
        self.assertEqual([t.id for t in Storage(self.path).load()], [1])

    def test_delete_unknown_id_raises(self):
        self._add()
        with self.assertRaises(ValidationError):
            self.store.delete(999)

    def test_edit_updates_fields_and_reruns_validation(self):
        t = self._add(cents=1000, cat="food", day="2026-07-01")
        updated = self.store.edit(
            t.id, amount_cents=2550, category="transport", date="2026-07-05"
        )
        self.assertEqual(updated.amount_cents, 2550)
        self.assertEqual(updated.category, "transport")
        self.assertEqual(updated.date, "2026-07-05")
        # 落盘生效。
        reloaded = Storage(self.path).load()[0]
        self.assertEqual(reloaded.amount_cents, 2550)
        self.assertEqual(reloaded.category, "transport")

    def test_edit_rejects_non_positive_amount(self):
        # 金额精度红线在编辑路径重新强制：非正金额分 -> ValidationError。
        t = self._add()
        with self.assertRaises(ValidationError):
            self.store.edit(t.id, amount_cents=0)

    def test_edit_rejects_bad_date(self):
        t = self._add()
        with self.assertRaises(ValidationError):
            self.store.edit(t.id, date="2026-02-30")

    def test_edit_unknown_id_raises(self):
        self._add()
        with self.assertRaises(ValidationError):
            self.store.edit(999, note="x")

    def test_edit_requires_at_least_one_field(self):
        t = self._add()
        with self.assertRaises(ValidationError):
            self.store.edit(t.id)

    def test_edit_does_not_change_id_or_next_id(self):
        t = self._add()
        self._add()  # next_id 现在应为 3。
        self.store.edit(t.id, note="改备注")
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["next_id"], 3)  # edit 不推进也不回退 next_id。

    def test_load_next_id_backward_compatible_with_missing_field(self):
        # 旧账本（无 next_id 字段）仍能安全 add，不复用现存 id。
        legacy = {
            "schema_version": 1,
            "transactions": [
                {
                    "id": 5,
                    "type": TYPE_EXPENSE,
                    "amount_cents": 100,
                    "category": "food",
                    "date": "2026-07-01",
                    "note": "",
                }
            ],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(legacy, handle)
        added = self.store.add(
            Transaction(0, TYPE_INCOME, 200, "salary", "2026-07-02")
        )
        self.assertEqual(added.id, 6)  # 回退到 max(id)+1 = 6，不与现存 id=5 冲突。

    def test_load_next_id_ignores_stale_low_value(self):
        # 存盘 next_id 落后于现存记录（被外部改坏）-> 用安全下界重算，不发冲突 id。
        broken = {
            "schema_version": 1,
            "next_id": 1,
            "transactions": [
                {
                    "id": 3,
                    "type": TYPE_EXPENSE,
                    "amount_cents": 100,
                    "category": "food",
                    "date": "2026-07-01",
                    "note": "",
                }
            ],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(broken, handle)
        added = self.store.add(
            Transaction(0, TYPE_INCOME, 200, "salary", "2026-07-02")
        )
        self.assertEqual(added.id, 4)  # max(3)+1，不复用/不冲突。


class BudgetPersistenceTests(unittest.TestCase):
    """v1.2.0：schema_version==2、budget 持久化与向后兼容 v1 账本（追加）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_schema_version_is_5(self):
        # v1.6.0：schema 4->5（归档登记；顶层形态不变，仅当前写盘版本号升 5）。
        self.assertEqual(STORE_SCHEMA_VERSION, 5)
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], 5)

    def test_load_budget_missing_key_returns_default(self):
        # v1 旧账本（无 budget 键）-> DEFAULT_BUDGET，绝不报错、不丢交易。
        legacy = {
            "schema_version": 1,
            "next_id": 2,
            "transactions": [
                {
                    "id": 1,
                    "type": TYPE_EXPENSE,
                    "amount_cents": 100,
                    "category": "food",
                    "date": "2026-07-01",
                    "note": "",
                }
            ],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(legacy, handle)
        self.assertEqual(self.store.load_budget(), DEFAULT_BUDGET)
        # 交易仍可读，未丢失。
        self.assertEqual(len(self.store.load()), 1)

    def test_load_budget_missing_file_returns_default(self):
        self.assertEqual(self.store.load_budget(), DEFAULT_BUDGET)

    def test_save_budget_preserves_transactions_and_next_id(self):
        # 先造两笔交易（next_id -> 3），再 save_budget，断言交易与 next_id 都保留。
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        self.store.add(Transaction(0, TYPE_INCOME, 5000, "salary", "2026-07-02"))
        cfg = BudgetConfig(
            monthly_cap_cents=300000, category_caps_cents={"food": 50000}
        )
        self.store.save_budget(cfg)
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(len(raw["transactions"]), 2)  # 交易未丢。
        self.assertEqual(raw["next_id"], 3)  # next_id 未回退。
        self.assertEqual(raw["budget"]["monthly_cap_cents"], 300000)

    def test_budget_roundtrip(self):
        cfg = BudgetConfig(
            monthly_cap_cents=200000, category_caps_cents={"transport": 30000}
        )
        self.store.save_budget(cfg)
        reloaded = Storage(self.path).load_budget()
        self.assertEqual(reloaded.monthly_cap_cents, 200000)
        self.assertEqual(reloaded.category_caps_cents, {"transport": 30000})

    def test_add_preserves_existing_budget(self):
        # 设预算后再 add：add 走 save_all(budget=None) 应保留已设预算，绝不抹掉。
        self.store.save_budget(BudgetConfig(monthly_cap_cents=10000))
        self.store.add(Transaction(0, TYPE_EXPENSE, 500, "food", "2026-07-01"))
        self.assertEqual(self.store.load_budget().monthly_cap_cents, 10000)

    def test_budget_amount_persisted_as_integer_cents_not_float(self):
        self.store.save_budget(BudgetConfig(monthly_cap_cents=1234))
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        cap = raw["budget"]["monthly_cap_cents"]
        self.assertIsInstance(cap, int)
        self.assertEqual(cap, 1234)

    def test_save_budget_atomic_leaves_no_temp_file(self):
        self.store.save_budget(BudgetConfig(monthly_cap_cents=5000))
        leftovers = [
            name
            for name in os.listdir(self._tmp.name)
            if name.startswith(".expenses-") and name.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])


class RecurringPersistenceTests(unittest.TestCase):
    """v1.3.0：schema_version==3、recurring 状态持久化与向后兼容 v2 账本（追加）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def _template(self, anchor="2026-01", cat="housing"):
        return RecurringTemplate(
            id=0, name="房租", type=TYPE_EXPENSE, amount_cents=100000,
            category=cat, anchor=anchor,
        )

    def test_load_recurring_missing_key_returns_empty(self):
        # v2 旧账本（无 recurring 键）-> 空 RecurringState，绝不报错、不丢交易。
        legacy = {
            "schema_version": 2,
            "next_id": 2,
            "budget": DEFAULT_BUDGET.to_dict(),
            "transactions": [
                {
                    "id": 1, "type": TYPE_EXPENSE, "amount_cents": 100,
                    "category": "food", "date": "2026-07-01", "note": "",
                }
            ],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(legacy, handle)
        state = self.store.load_recurring()
        self.assertEqual(state.next_template_id, 1)
        self.assertEqual(state.templates, [])
        self.assertEqual(state.applied, {})
        # 交易仍可读，未丢失。
        self.assertEqual(len(self.store.load()), 1)

    def test_add_template_assigns_independent_monotonic_id(self):
        # next_template_id 是独立于 next_id 的第二个单调计数器。
        self.store.add(Transaction(0, TYPE_EXPENSE, 100, "food", "2026-07-01"))
        t1 = self.store.add_template(self._template())
        t2 = self.store.add_template(self._template(anchor="2026-02"))
        self.assertEqual(t1.id, 1)
        self.assertEqual(t2.id, 2)
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["recurring"]["next_template_id"], 3)
        # 交易的 next_id 独立、不受模板影响（仍为 2：发放过 id=1）。
        self.assertEqual(raw["next_id"], 2)

    def test_remove_template_does_not_reuse_id_and_drops_applied(self):
        # G2：remove-template 丢弃 applied['<tid>']；next_template_id 不回退。
        t1 = self.store.add_template(self._template())
        self.store.mark_applied(t1.id, "2026-01")
        self.store.remove_template(t1.id)
        state = self.store.load_recurring()
        self.assertEqual(state.templates, [])
        self.assertNotIn(str(t1.id), state.applied)  # applied 记录被清理。
        # 再加一个模板得到全新 id（不复用 1）。
        t2 = self.store.add_template(self._template(anchor="2026-03"))
        self.assertEqual(t2.id, 2)

    def test_remove_unknown_template_raises(self):
        with self.assertRaises(ValidationError):
            self.store.remove_template(999)

    def test_mark_applied_accumulates_idempotently(self):
        t1 = self.store.add_template(self._template())
        self.store.mark_applied(t1.id, "2026-01")
        self.store.mark_applied(t1.id, "2026-02")
        self.store.mark_applied(t1.id, "2026-01")  # 重复标记幂等，不产生重复项。
        state = self.store.load_recurring()
        self.assertEqual(state.applied[str(t1.id)], ["2026-01", "2026-02"])

    def test_save_recurring_preserves_transactions_and_next_id(self):
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        self.store.add(Transaction(0, TYPE_INCOME, 5000, "salary", "2026-07-02"))
        self.store.add_template(self._template())
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(len(raw["transactions"]), 2)  # 交易未丢。
        self.assertEqual(raw["next_id"], 3)  # next_id 未回退。

    def test_add_preserves_existing_recurring(self):
        # add 交易走 save_all(recurring=None) 应保留已有模板，绝不抹掉。
        self.store.add_template(self._template())
        self.store.add(Transaction(0, TYPE_EXPENSE, 500, "food", "2026-07-01"))
        self.assertEqual(len(self.store.load_recurring().templates), 1)

    def test_recurring_amount_persisted_as_integer_cents_not_float(self):
        self.store.add_template(self._template())
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        amount = raw["recurring"]["templates"][0]["amount_cents"]
        self.assertIsInstance(amount, int)
        self.assertEqual(amount, 100000)


class CategoryPersistenceTests(unittest.TestCase):
    """v1.3.0：categories 注册表持久化 + rename 重写历史交易与模板（追加）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")
        self.store = Storage(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_load_categories_missing_key_returns_empty(self):
        legacy = {
            "schema_version": 2,
            "next_id": 1,
            "budget": DEFAULT_BUDGET.to_dict(),
            "transactions": [],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(legacy, handle)
        reg = self.store.load_categories()
        self.assertEqual(reg.custom, [])
        self.assertEqual(reg.disabled, set())

    def test_save_categories_roundtrip_preserves_transactions(self):
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        reg = add_custom(CategoryRegistry(), "gym")
        self.store.save_categories(reg)
        self.assertTrue(self.store.load_categories().has_key("gym"))
        self.assertEqual(len(self.store.load()), 1)  # 交易未丢。

    def test_rename_rewrites_history_atomic_no_temp_file(self):
        # B4：rename_category 就地重写所有匹配交易，单次原子写、无临时文件残留。
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        self.store.add(Transaction(0, TYPE_EXPENSE, 2000, "Food", "2026-07-02"))
        self.store.add(Transaction(0, TYPE_INCOME, 5000, "salary", "2026-07-03"))
        rewritten = self.store.rename_category("food", "餐饮")
        self.assertEqual(rewritten, 2)  # 两笔 food/Food（RF-1 同桶）被重写。
        reloaded = Storage(self.path).load()
        cats = sorted(t.category for t in reloaded)
        self.assertEqual(cats, ["salary", "餐饮", "餐饮"])
        # next_id 不变。
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["next_id"], 4)
        leftovers = [
            n for n in os.listdir(self._tmp.name)
            if n.startswith(".expenses-") and n.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])

    def test_rename_also_rewrites_recurring_template_category(self):
        # G4：rename 同时重写匹配的定期模板 category（避免下次 apply 复活旧名）。
        self.store.add_template(
            RecurringTemplate(
                id=0, name="午餐", type=TYPE_EXPENSE, amount_cents=3000,
                category="food", anchor="2026-01",
            )
        )
        self.store.rename_category("food", "餐饮")
        tpl = self.store.load_recurring().templates[0]
        self.assertEqual(tpl.category, "餐饮")

    def test_casing_only_rename_rewrites_display(self):
        # 大小写-only 改名：历史交易 category 换成新写法，桶不变。
        self.store.add(Transaction(0, TYPE_EXPENSE, 1000, "food", "2026-07-01"))
        self.store.rename_category("food", "Food")
        reloaded = Storage(self.path).load()
        self.assertEqual(reloaded[0].category, "Food")

    def test_schema_version_5_with_recurring_and_categories_keys(self):
        # 直接读原始 JSON，断言 schema 5 结构完整 + 金额仍为整数分（顶层形态自 v3 不变）。
        self.store.add(Transaction(0, TYPE_EXPENSE, 1234, "food", "2026-07-01"))
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], 5)
        self.assertIn("recurring", raw)
        self.assertIn("categories", raw)
        self.assertIn("next_template_id", raw["recurring"])
        self.assertIsInstance(raw["transactions"][0]["amount_cents"], int)


if __name__ == "__main__":
    unittest.main()
