"""category 层单元测试（v1.3.0）：分类注册表增删改查、启停、改名（自由文本重写引用）。

category 是纯领域层（只依赖 model），无 I/O，因此可无夹具地单元测试。
核心：内置不可删除只可停用（B5）、停用拦截新交易判定（B6）、改名返回键（B4）+ 大小写-only
改名、重复添加拒绝（B7）。
"""

import unittest

from expense_tracker.category import (
    BUILTIN_KEYS,
    CategoryRegistry,
    add_custom,
    disable,
    enable,
    remove_custom,
    rename,
)
from expense_tracker.model import ValidationError, normalize_category


class BaselineTests(unittest.TestCase):
    def test_empty_registry_has_builtins(self):
        reg = CategoryRegistry()
        # 内置基线全部存在且默认启用。
        self.assertTrue(reg.has_key("food"))
        self.assertTrue(reg.has_key("salary"))
        self.assertTrue(reg.is_active("food"))
        self.assertTrue(reg.is_builtin("food"))

    def test_from_none_is_empty(self):
        reg = CategoryRegistry.from_dict(None)
        self.assertEqual(reg.custom, [])
        self.assertEqual(reg.disabled, set())
        # 但内置仍然可见（派生，不落盘）。
        self.assertTrue(reg.has_key(BUILTIN_KEYS[0]))

    def test_unknown_category_is_not_active(self):
        reg = CategoryRegistry()
        self.assertFalse(reg.is_active("nonexistent_xyz"))


class AddRemoveCustomTests(unittest.TestCase):
    def test_add_custom_appears_in_list(self):
        reg = add_custom(CategoryRegistry(), "订阅服务")
        keys = {e.key for e in reg.list_entries()}
        self.assertIn(normalize_category("订阅服务"), keys)

    def test_add_custom_duplicate_rejected(self):
        reg = add_custom(CategoryRegistry(), "gym")
        with self.assertRaises(ValidationError):
            add_custom(reg, "gym")

    def test_add_custom_duplicate_of_builtin_rejected(self):
        # 与内置键冲突（B7）——不得重复添加。
        with self.assertRaises(ValidationError):
            add_custom(CategoryRegistry(), "food")

    def test_add_custom_case_insensitive_duplicate_rejected(self):
        reg = add_custom(CategoryRegistry(), "Gym")
        with self.assertRaises(ValidationError):
            add_custom(reg, "gym ")

    def test_remove_custom_absent_after(self):
        reg = add_custom(CategoryRegistry(), "gym")
        reg2 = remove_custom(reg, "gym")
        self.assertFalse(reg2.has_key("gym"))

    def test_remove_builtin_rejected(self):
        # B5：内置不可删除，只可停用。
        with self.assertRaises(ValidationError):
            remove_custom(CategoryRegistry(), "food")

    def test_remove_unknown_rejected(self):
        with self.assertRaises(ValidationError):
            remove_custom(CategoryRegistry(), "nonexistent_xyz")


class DisableEnableTests(unittest.TestCase):
    def test_disable_builtin_is_legal_and_blocks(self):
        # B5：内置可停用（非删除）；B6：停用后拦截新交易。
        reg = disable(CategoryRegistry(), "food")
        self.assertFalse(reg.is_active("food"))
        self.assertTrue(reg.is_blocked_for_new_txn("food"))
        # 内置键仍然存在（未被删除）。
        self.assertTrue(reg.has_key("food"))

    def test_enable_restores(self):
        reg = disable(CategoryRegistry(), "food")
        reg2 = enable(reg, "food")
        self.assertTrue(reg2.is_active("food"))
        self.assertFalse(reg2.is_blocked_for_new_txn("food"))

    def test_disable_custom(self):
        reg = add_custom(CategoryRegistry(), "gym")
        reg = disable(reg, "gym")
        self.assertFalse(reg.is_active("gym"))
        self.assertTrue(reg.is_blocked_for_new_txn("gym"))

    def test_disable_unknown_rejected(self):
        with self.assertRaises(ValidationError):
            disable(CategoryRegistry(), "nonexistent_xyz")

    def test_enable_unknown_rejected(self):
        with self.assertRaises(ValidationError):
            enable(CategoryRegistry(), "nonexistent_xyz")

    def test_is_blocked_only_for_disabled_known(self):
        # 未知分类**不**被 is_blocked_for_new_txn 拦截（保留 B2 自由文本语义）。
        reg = CategoryRegistry()
        self.assertFalse(reg.is_blocked_for_new_txn("some_new_free_text"))

    def test_active_only_listing_excludes_disabled(self):
        reg = disable(CategoryRegistry(), "food")
        active_keys = {e.key for e in reg.list_entries(active_only=True)}
        self.assertNotIn("food", active_keys)


class RenameTests(unittest.TestCase):
    def test_rename_custom_returns_keys(self):
        reg = add_custom(CategoryRegistry(), "gym")
        reg2, old_key, new_display = rename(reg, "gym", "健身")
        self.assertEqual(old_key, "gym")
        self.assertEqual(new_display, "健身")
        self.assertTrue(reg2.has_key(normalize_category("健身")))
        self.assertFalse(reg2.has_key("gym"))

    def test_casing_only_rename_same_bucket(self):
        # 大小写-only 改名：键不变（同桶），仅换展示串。
        reg = add_custom(CategoryRegistry(), "gym")
        reg2, old_key, new_display = rename(reg, "gym", "Gym")
        self.assertEqual(old_key, normalize_category("gym"))
        self.assertEqual(normalize_category(new_display), old_key)  # 同桶。
        self.assertEqual(new_display, "Gym")
        # 展示串已更新为新写法。
        displays = {e.display for e in reg2.list_entries() if e.key == old_key}
        self.assertIn("Gym", displays)

    def test_rename_collision_rejected(self):
        # 不同键改名碰到已有分类 -> 拒绝（不静默合并）。
        reg = add_custom(CategoryRegistry(), "gym")
        with self.assertRaises(ValidationError):
            rename(reg, "gym", "food")  # food 是内置，已存在。

    def test_rename_unknown_old_rejected(self):
        with self.assertRaises(ValidationError):
            rename(CategoryRegistry(), "nonexistent_xyz", "whatever")

    def test_rename_builtin_keeps_builtin_key(self):
        # 内置改名：内置键保留（仍可 disable），新展示登记为 custom 覆盖。
        reg2, old_key, new_display = rename(CategoryRegistry(), "food", "餐饮")
        self.assertEqual(old_key, "food")
        self.assertEqual(new_display, "餐饮")
        # 内置键仍在。
        self.assertTrue(reg2.is_builtin("food"))
        self.assertTrue(reg2.has_key("food"))

    def test_rename_empty_new_rejected(self):
        reg = add_custom(CategoryRegistry(), "gym")
        with self.assertRaises(ValidationError):
            rename(reg, "gym", "   ")


class SerializationTests(unittest.TestCase):
    def test_roundtrip_preserves_custom_and_disabled(self):
        reg = add_custom(CategoryRegistry(), "gym")
        reg = disable(reg, "food")
        restored = CategoryRegistry.from_dict(reg.to_dict())
        self.assertTrue(restored.has_key("gym"))
        self.assertFalse(restored.is_active("food"))

    def test_from_dict_drops_builtin_from_custom(self):
        # 混入内置键的 custom 被忽略（内置派生，不重复持久）。
        reg = CategoryRegistry.from_dict({"custom": ["food", "gym"], "disabled": []})
        self.assertEqual([normalize_category(c) for c in reg.custom], ["gym"])

    def test_from_dict_bad_custom_raises(self):
        with self.assertRaises(ValidationError):
            CategoryRegistry.from_dict({"custom": "not-a-list"})


if __name__ == "__main__":
    unittest.main()
