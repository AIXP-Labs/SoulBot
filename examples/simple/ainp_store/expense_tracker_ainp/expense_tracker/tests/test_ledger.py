"""ledger 层单元测试（v1.5.0）：多账本注册表 create/switch/list/delete + 守卫 +
向后兼容解析 + CLI 级「所有子命令作用于活动账本」（B5）。

用 tempfile.TemporaryDirectory 隔离真实磁盘，绝不触碰用户主目录下的真实账本文件。
"""

import contextlib
import io
import json
import os
import tempfile
import unittest

from expense_tracker.cli import main
from expense_tracker.ledger import (
    DEFAULT_LEDGER_NAME,
    LedgerRegistry,
    ledger_filename,
    validate_ledger_name,
)
from expense_tracker.model import ValidationError
from expense_tracker.storage import STORE_SCHEMA_VERSION, Storage


class LedgerNameValidationTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ("default", "work", "personal-2026", "a", "Ab_c-1"):
            self.assertEqual(validate_ledger_name(name), name)

    def test_strips_surrounding_whitespace(self):
        self.assertEqual(validate_ledger_name("  work  "), "work")

    def test_rejects_empty(self):
        with self.assertRaises(ValidationError):
            validate_ledger_name("   ")

    def test_rejects_path_traversal_and_separators(self):
        # 安全红线：账本名会拼进文件名，绝不允许路径分隔符 / '..' / 空格等越界字符。
        for bad in ("../evil", "a/b", "a\\b", "a.b", "foo bar", "-lead", "_lead", "x" * 41):
            with self.assertRaises(ValidationError):
                validate_ledger_name(bad)

    def test_filename_derivation(self):
        # 默认账本沿用 default_filename（向后兼容）；其它账本用 ledger_<name>.json。
        self.assertEqual(ledger_filename(DEFAULT_LEDGER_NAME, "expenses.json"), "expenses.json")
        self.assertEqual(ledger_filename("work", "expenses.json"), "ledger_work.json")


class LedgerRegistryUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.registry = LedgerRegistry(self.base, "expenses.json")

    def tearDown(self):
        self._tmp.cleanup()

    def _registry_path(self):
        return os.path.join(self.base, "ledgers.json")

    def test_resolve_backward_compat_no_registry_no_side_effect(self):
        # 向后兼容铁律：无 ledgers.json 时解析出默认路径，且**不创建任何文件**。
        path = self.registry.resolve_active_data_path()
        self.assertEqual(path, os.path.join(self.base, "expenses.json"))
        self.assertFalse(os.path.exists(self._registry_path()))

    def test_create_adds_ledger_without_switching(self):
        entry = self.registry.create("work")
        self.assertEqual(entry.name, "work")
        self.assertEqual(entry.filename, "ledger_work.json")
        # create 不切换：活动账本仍是 default。
        active, entries = self.registry.read()
        self.assertEqual(active, DEFAULT_LEDGER_NAME)
        self.assertEqual({e.name for e in entries}, {"default", "work"})

    def test_create_duplicate_rejected(self):
        self.registry.create("work")
        with self.assertRaises(ValidationError):
            self.registry.create("work")

    def test_create_case_insensitive_collision_rejected(self):
        # 安全红线（QG-1）：NTFS/APFS 默认大小写不敏感，'Work' 与 'work' 推导出的
        # ledger_Work.json / ledger_work.json 是同一物理文件——若允许两者共存会静默覆盖
        # =财务数据丢失。create 必须以 casefold 比较拒绝大小写碰撞（不产生第二个账本）。
        self.registry.create("Work")
        with self.assertRaises(ValidationError):
            self.registry.create("work")
        # 注册表未被第二次创建污染：仍只有 default + Work 两个账本、无 ledger_work.json 覆盖。
        _active, entries = self.registry.read()
        self.assertEqual({e.name for e in entries}, {"default", "Work"})
        self.assertEqual(
            {e.filename for e in entries}, {"expenses.json", "ledger_Work.json"}
        )

    def test_create_invalid_name_rejected(self):
        with self.assertRaises(ValidationError):
            self.registry.create("../evil")

    def test_switch_changes_active(self):
        self.registry.create("work")
        self.assertEqual(self.registry.switch("work"), "work")
        active, _ = self.registry.read()
        self.assertEqual(active, "work")

    def test_switch_nonexistent_rejected(self):
        with self.assertRaises(ValidationError):
            self.registry.switch("ghost")

    def test_resolve_after_switch_points_to_new_ledger_file(self):
        self.registry.create("work")
        self.registry.switch("work")
        self.assertEqual(
            self.registry.resolve_active_data_path(),
            os.path.join(self.base, "ledger_work.json"),
        )

    def test_registry_written_with_schema_version(self):
        self.registry.create("work")
        with open(self._registry_path(), "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], STORE_SCHEMA_VERSION)
        self.assertEqual(raw["active_ledger"], DEFAULT_LEDGER_NAME)
        self.assertEqual(len(raw["ledgers"]), 2)

    def test_list_marks_active_and_counts(self):
        # default 里放 1 笔，work 里放 2 笔，验证 count 与 active 标记。
        self.registry.create("work")
        Storage(os.path.join(self.base, "expenses.json")).add(
            _txn(1000, "food")
        )
        work_store = Storage(os.path.join(self.base, "ledger_work.json"))
        work_store.add(_txn(2000, "transport"))
        work_store.add(_txn(3000, "salary", type_="income"))
        rows = {r["name"]: r for r in self.registry.list_ledgers()}
        self.assertEqual(rows["default"]["count"], 1)
        self.assertEqual(rows["work"]["count"], 2)
        self.assertTrue(rows["default"]["active"])
        self.assertFalse(rows["work"]["active"])

    def test_list_synthesizes_implicit_default_before_registry(self):
        # 迁移前（无注册表）也能列出隐式默认账本 + 真实交易数。
        Storage(os.path.join(self.base, "expenses.json")).add(_txn(500, "food"))
        rows = self.registry.list_ledgers()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], DEFAULT_LEDGER_NAME)
        self.assertTrue(rows[0]["active"])
        self.assertEqual(rows[0]["count"], 1)
        self.assertFalse(rows[0]["registered"])

    # ---- 删除守卫（B4）----------------------------------------------------

    def test_delete_last_remaining_always_refused(self):
        self.registry.ensure_initialized()  # 仅 default 一个账本。
        with self.assertRaises(ValidationError):
            self.registry.delete(DEFAULT_LEDGER_NAME, force=True)  # 即便 force 也拒。

    def test_delete_active_refused_without_force(self):
        self.registry.create("work")  # active 仍为 default
        with self.assertRaises(ValidationError):
            self.registry.delete(DEFAULT_LEDGER_NAME)  # default 是活动账本

    def test_delete_nonempty_refused_without_force(self):
        self.registry.create("work")
        Storage(os.path.join(self.base, "ledger_work.json")).add(_txn(1000, "food"))
        with self.assertRaises(ValidationError):
            self.registry.delete("work")  # 非活动但非空

    def test_delete_empty_nonactive_succeeds(self):
        self.registry.create("work")
        info = self.registry.delete("work")
        self.assertEqual(info["removed_count"], 0)
        self.assertIsNone(info["reassigned_active"])
        _active, entries = self.registry.read()
        self.assertEqual({e.name for e in entries}, {"default"})

    def test_delete_active_with_force_reassigns_active(self):
        self.registry.create("work")  # default active
        info = self.registry.delete(DEFAULT_LEDGER_NAME, force=True)
        self.assertEqual(info["reassigned_active"], "work")
        active, entries = self.registry.read()
        self.assertEqual(active, "work")
        self.assertEqual({e.name for e in entries}, {"work"})

    def test_delete_force_removes_data_file(self):
        self.registry.create("work")
        work_path = os.path.join(self.base, "ledger_work.json")
        Storage(work_path).add(_txn(1000, "food"))
        self.assertTrue(os.path.exists(work_path))
        info = self.registry.delete("work", force=True)
        self.assertEqual(info["removed_count"], 1)
        self.assertTrue(info["data_file_removed"])
        self.assertFalse(os.path.exists(work_path))

    def test_delete_nonexistent_rejected(self):
        self.registry.ensure_initialized()
        with self.assertRaises(ValidationError):
            self.registry.delete("ghost")


class LedgerCliScopingTests(unittest.TestCase):
    """CLI 级（B5）：ledger create/switch 后，add 等子命令作用于活动账本、默认账本不受影响。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_file = os.path.join(self._tmp.name, "expenses.json")

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *rest):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--data-file", self.data_file, *rest]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(argv)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def _load(self, path):
        return Storage(path).load()

    def test_add_writes_to_active_ledger_default_untouched(self):
        # 在 default 记 1 笔，创建并切换 work，再记 1 笔——两文件各 1 笔，互不串味。
        self.assertEqual(self.run_cli("add", "expense", "10", "food", "--date", "2026-07-01")[0], 0)
        self.assertEqual(self.run_cli("ledger", "create", "work")[0], 0)
        self.assertEqual(self.run_cli("ledger", "switch", "work")[0], 0)
        self.assertEqual(self.run_cli("add", "expense", "20", "transport", "--date", "2026-07-02")[0], 0)

        default_txns = self._load(self.data_file)
        work_txns = self._load(os.path.join(self._tmp.name, "ledger_work.json"))
        self.assertEqual(len(default_txns), 1)
        self.assertEqual(default_txns[0].category, "food")
        self.assertEqual(len(work_txns), 1)
        self.assertEqual(work_txns[0].category, "transport")

    def test_per_ledger_independent_next_id(self):
        # 每个账本文件有独立的单调 next_id 计数器：两个账本各自从 1 起。
        self.run_cli("add", "expense", "10", "food", "--date", "2026-07-01")
        self.run_cli("add", "expense", "11", "food", "--date", "2026-07-01")
        self.run_cli("ledger", "create", "work")
        self.run_cli("ledger", "switch", "work")
        self.run_cli("add", "expense", "20", "transport", "--date", "2026-07-02")
        work_txns = self._load(os.path.join(self._tmp.name, "ledger_work.json"))
        self.assertEqual([t.id for t in work_txns], [1])  # work 自身从 1 起，与 default 独立

    def test_ledger_list_cli_output(self):
        self.run_cli("add", "expense", "10", "food")
        self.run_cli("ledger", "create", "work")
        code, out, err = self.run_cli("ledger", "list")
        self.assertEqual(code, 0)
        self.assertIn("default", out)
        self.assertIn("work", out)
        self.assertIn("*", out)  # default 是活动账本，带 * 标记

    def test_ledger_delete_active_without_force_exit_1(self):
        self.run_cli("ledger", "create", "work")  # active 仍 default
        code, out, err = self.run_cli("ledger", "delete", "default")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_ledger_create_duplicate_exit_1(self):
        self.run_cli("ledger", "create", "work")
        code, out, err = self.run_cli("ledger", "create", "work")
        self.assertEqual(code, 1)
        self.assertIn("已存在", err)

    def test_bare_add_backward_compatible_no_registry(self):
        # 只用 add（从不碰 ledger 命令）时，绝不产生 ledgers.json——行为与 v1.4.0 逐字节一致。
        self.run_cli("add", "expense", "10", "food", "--date", "2026-07-01")
        self.assertFalse(os.path.exists(os.path.join(self._tmp.name, "ledgers.json")))


def _txn(amount_cents, category, type_="expense", date_="2026-07-01"):
    from expense_tracker.model import Transaction

    return Transaction(0, type_, amount_cents, category, date_)


if __name__ == "__main__":
    unittest.main()
