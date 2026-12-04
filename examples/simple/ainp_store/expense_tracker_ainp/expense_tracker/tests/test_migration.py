"""迁移单元测试（v1.5.0，B6/B7/B8）：pre-1.5.0 单文件 -> 多账本布局。

覆盖：旧->新迁移、完整性三元组前后相等、注入失败时从备份回滚、幂等重跑、空目录迁移、
以及 CLI 级 migrate 退出路径。全部用 tempfile 隔离真实磁盘。
"""

import contextlib
import glob
import io
import json
import os
import tempfile
import unittest

import expense_tracker.ledger as ledger_mod
from expense_tracker.cli import main
from expense_tracker.ledger import (
    DEFAULT_LEDGER_NAME,
    LedgerMigrationError,
    LedgerRegistry,
    integrity_triple,
)
from expense_tracker.model import ValidationError


LEGACY_V3 = {
    "schema_version": 3,
    "next_id": 4,
    "budget": {"monthly_cap_cents": 300000, "category_caps_cents": {}},
    "recurring": {"next_template_id": 1, "templates": [], "applied": {}},
    "categories": {"custom": [], "disabled": []},
    "transactions": [
        {"id": 1, "type": "expense", "amount_cents": 1234, "category": "food", "date": "2026-07-01", "note": ""},
        {"id": 2, "type": "income", "amount_cents": 500000, "category": "salary", "date": "2026-07-02", "note": "月薪"},
        {"id": 3, "type": "expense", "amount_cents": 999, "category": "transport", "date": "2026-07-03", "note": ""},
    ],
}


class IntegrityTripleTests(unittest.TestCase):
    def test_triple_uses_integer_cent_sum_not_float(self):
        triple = integrity_triple(LEGACY_V3["transactions"])
        self.assertEqual(triple["transaction_count"], 3)
        self.assertEqual(triple["sum_of_amount_cents"], 1234 + 500000 + 999)
        self.assertIsInstance(triple["sum_of_amount_cents"], int)  # 金额精度红线：整数分。
        self.assertEqual(len(triple["sha256"]), 64)

    def test_triple_missing_amount_maps_to_validation_error(self):
        # QY-1：损坏交易（缺 amount_cents）必须映射为 ValidationError（CLI -> 干净退出 1），
        # 绝不逃逸成裸 KeyError/traceback。
        with self.assertRaises(ValidationError):
            integrity_triple(
                [{"id": 1, "type": "expense", "category": "food", "date": "2026-07-01"}]
            )

    def test_triple_nonint_amount_maps_to_validation_error(self):
        # amount_cents 非法值（非数字）同样映射为 ValidationError，非裸 ValueError。
        with self.assertRaises(ValidationError):
            integrity_triple([{"id": 1, "amount_cents": "not-a-number"}])

    def test_triple_stable_and_order_independent_of_dict_key_order(self):
        # 规范序列化（sort_keys）——键顺序不同不改变哈希。
        reordered = [
            {"note": "", "date": "2026-07-01", "category": "food", "amount_cents": 1234, "type": "expense", "id": 1},
        ]
        straight = [
            {"id": 1, "type": "expense", "amount_cents": 1234, "category": "food", "date": "2026-07-01", "note": ""},
        ]
        self.assertEqual(integrity_triple(reordered)["sha256"], integrity_triple(straight)["sha256"])


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.data_file = os.path.join(self.base, "expenses.json")
        self.registry = LedgerRegistry(self.base, "expenses.json")

    def tearDown(self):
        self._tmp.cleanup()

    def _write_legacy(self):
        with open(self.data_file, "w", encoding="utf-8") as handle:
            json.dump(LEGACY_V3, handle, ensure_ascii=False, indent=2)

    def _registry_path(self):
        return os.path.join(self.base, "ledgers.json")

    def _backups(self):
        return glob.glob(self.data_file + ".bak-*")

    def test_migrate_creates_registry_and_bumps_schema(self):
        self._write_legacy()
        report = self.registry.migrate()
        self.assertEqual(report["status"], "migrated")
        # 注册表建立，默认账本就地指向既有 expenses.json。
        self.assertTrue(os.path.exists(self._registry_path()))
        active, entries = self.registry.read()
        self.assertEqual(active, DEFAULT_LEDGER_NAME)
        self.assertEqual(entries[0].filename, "expenses.json")
        # 数据文件 schema 升到 4。
        with open(self.data_file, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], 4)

    def test_migrate_integrity_triple_before_equals_after(self):
        self._write_legacy()
        report = self.registry.migrate()
        self.assertEqual(report["before"], report["after"])
        # 交易数据逐笔保留（数量/金额合计不变）。
        self.assertEqual(report["after"]["transaction_count"], 3)
        self.assertEqual(report["after"]["sum_of_amount_cents"], 1234 + 500000 + 999)

    def test_migrate_makes_backup(self):
        self._write_legacy()
        self.assertEqual(self._backups(), [])
        self.registry.migrate()
        backups = self._backups()
        self.assertEqual(len(backups), 1)
        # 备份内容 == 迁移前原始（schema 3）。
        with open(backups[0], "r", encoding="utf-8") as handle:
            backed = json.load(handle)
        self.assertEqual(backed["schema_version"], 3)
        self.assertEqual(len(backed["transactions"]), 3)

    def test_migrate_idempotent_rerun_is_noop(self):
        self._write_legacy()
        self.registry.migrate()
        backups_after_first = self._backups()
        report2 = self.registry.migrate()
        self.assertEqual(report2["status"], "already_migrated")
        self.assertIsNone(report2["before"])
        self.assertIsNone(report2["backup_path"])
        # 幂等：不产生新备份、数据文件仍 schema 4、交易未变。
        self.assertEqual(self._backups(), backups_after_first)
        with open(self.data_file, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], 4)
        self.assertEqual(len(raw["transactions"]), 3)

    def test_migrate_fresh_dir_creates_empty_default_registry(self):
        # 无既有数据文件：创建仅含空默认账本的注册表，无备份。
        report = self.registry.migrate()
        self.assertEqual(report["status"], "migrated")
        self.assertIsNone(report["before"])
        self.assertIsNone(report["backup_path"])
        active, entries = self.registry.read()
        self.assertEqual(active, DEFAULT_LEDGER_NAME)
        self.assertEqual(len(entries), 1)
        self.assertEqual(self._backups(), [])

    def test_rollback_restores_data_and_removes_registry_on_inconsistency(self):
        """注入完整性不一致 -> 抛 LedgerMigrationError，从备份回滚数据 + 清除半成品注册表。"""
        self._write_legacy()
        with open(self.data_file, "rb") as handle:
            original_bytes = handle.read()

        # 注入：让迁移前后的完整性三元组人为不一致，强制走 B8 回滚分支。
        counter = {"n": 0}

        def diverging_triple(transactions_raw):
            counter["n"] += 1
            return {
                "transaction_count": counter["n"],  # 前后两次调用返回不同值
                "sum_of_amount_cents": counter["n"],
                "sha256": f"{counter['n']:064d}",
            }

        ledger_mod.integrity_triple = diverging_triple
        try:
            with self.assertRaises(LedgerMigrationError):
                self.registry.migrate()
        finally:
            ledger_mod.integrity_triple = integrity_triple

        # 回滚后：注册表被清除，数据文件逐字节恢复为原始（schema 3、schema 升版被撤销）。
        self.assertFalse(os.path.exists(self._registry_path()))
        with open(self.data_file, "rb") as handle:
            self.assertEqual(handle.read(), original_bytes)
        # 备份仍保留（回滚不删备份）。
        self.assertEqual(len(self._backups()), 1)

    def test_migrate_corrupt_transaction_raises_validation_error_not_keyerror(self):
        # QY-1：手改损坏的数据文件（某笔交易缺 amount_cents）迁移时映射为 ValidationError
        # （CLI 层 except ValidationError -> 干净退出 1），而非裸 KeyError/traceback。
        # before=integrity_triple 在任何备份/写注册表之前失败 -> 不留半成品注册表、无备份。
        corrupt = {
            "schema_version": 3,
            "transactions": [
                {"id": 1, "type": "expense", "amount_cents": 1234, "category": "food", "date": "2026-07-01"},
                {"id": 2, "type": "expense", "category": "transport", "date": "2026-07-02"},  # 缺 amount_cents
            ],
        }
        with open(self.data_file, "w", encoding="utf-8") as handle:
            json.dump(corrupt, handle, ensure_ascii=False, indent=2)
        with self.assertRaises(ValidationError):
            self.registry.migrate()
        # 失败发生在备份/注册表写盘之前：无半成品注册表、无备份文件。
        self.assertFalse(os.path.exists(self._registry_path()))
        self.assertEqual(self._backups(), [])

    def test_data_readable_after_migration(self):
        # 迁移后经正常 Storage 读取交易仍完整（升版不破坏读取路径）。
        from expense_tracker.storage import Storage

        self._write_legacy()
        self.registry.migrate()
        txns = Storage(self.data_file).load()
        self.assertEqual(len(txns), 3)
        self.assertEqual(sum(t.amount_cents for t in txns), 1234 + 500000 + 999)


class MigrationCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.data_file = os.path.join(self.base, "expenses.json")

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

    def _write_legacy(self):
        with open(self.data_file, "w", encoding="utf-8") as handle:
            json.dump(LEGACY_V3, handle, ensure_ascii=False, indent=2)

    def test_cli_migrate_success_then_idempotent(self):
        self._write_legacy()
        code, out, err = self.run_cli("migrate")
        self.assertEqual(code, 0)
        self.assertIn("迁移完成", out)
        self.assertIn("完整性三元组一致", out)
        self.assertTrue(os.path.exists(os.path.join(self.base, "ledgers.json")))
        # 幂等重跑。
        code2, out2, err2 = self.run_cli("migrate")
        self.assertEqual(code2, 0)
        self.assertIn("无需迁移", out2)


if __name__ == "__main__":
    unittest.main()
