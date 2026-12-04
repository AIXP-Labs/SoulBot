"""归档单元测试（v1.6.0，A1/A2/B3）：schema v4->v5 向后兼容 + LedgerEntry.archived 登记 +
不可变归档文件写守卫 + 按年归档（完整性校验 + 备份回滚 + 计数器不回退）+ CLI archive。

全部用 tempfile 隔离真实磁盘，绝不触碰用户主目录下的真实账本文件。红线核验：整数分金额、
model.py 领域不感知归档、崩溃安全原子写复用、双单调计数器不回退、完全离线。
"""

import contextlib
import glob
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import expense_tracker.ledger as ledger_mod
from expense_tracker.cli import main
from expense_tracker.ledger import (
    DEFAULT_LEDGER_NAME,
    LedgerEntry,
    LedgerMigrationError,
    LedgerRegistry,
    integrity_triple,
    validate_archive_year,
)
from expense_tracker.model import Transaction, ValidationError
from expense_tracker.recurring import build_recurring_template
from expense_tracker.storage import (
    STORE_SCHEMA_VERSION,
    Storage,
    archive_exists,
    archive_path,
    read_archive,
    write_archive,
)


def _txn(type, amount_cents, category, date):
    return Transaction(0, type, amount_cents, category, date)


# ---- A1：schema v4->v5 常量 + LedgerEntry.archived 登记元数据 --------------------


class SchemaBumpTests(unittest.TestCase):
    def test_store_schema_version_is_5(self):
        self.assertEqual(STORE_SCHEMA_VERSION, 5)  # v1.6.0：当前写盘 schema 升 5。

    def test_ledger_schema_version_is_5(self):
        self.assertEqual(ledger_mod.LEDGER_SCHEMA_VERSION, 5)


class LedgerEntryArchivedTests(unittest.TestCase):
    def test_roundtrip_with_archived_metadata(self):
        reg = {
            "year": "2025",
            "filename": "archive/default_2025.json",
            "transaction_count": 2,
            "sum_of_amount_cents": 3000,
            "sha256": "a" * 64,
            "archived_at": "2026-07-18T00:00:00+00:00",
        }
        entry = LedgerEntry("default", "expenses.json", "t", archived=(reg,))
        data = entry.to_dict()
        self.assertIn("archived", data)
        restored = LedgerEntry.from_dict(data)
        self.assertEqual(restored, entry)
        self.assertEqual(restored.archived[0]["sum_of_amount_cents"], 3000)

    def test_empty_archived_omitted_and_backward_compatible(self):
        # 无归档时 to_dict 不写 archived 键（与 v1.5.0 条目形态逐字节一致）。
        entry = LedgerEntry("default", "expenses.json", "t")
        self.assertNotIn("archived", entry.to_dict())
        # v5 之前的注册表条目（无 archived 键）读为空元组。
        self.assertEqual(
            LedgerEntry.from_dict({"name": "d", "filename": "f", "created_at": ""}).archived,
            (),
        )


class V4BackwardReadabilityTests(unittest.TestCase):
    """A1 红线：v4 文件在 schema 升 5 后仍照常可读（_read_raw 不强校验 schema_version）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "expenses.json")

    def tearDown(self):
        self._tmp.cleanup()

    def test_v4_file_still_readable_then_lazy_bumps_to_5(self):
        legacy_v4 = {
            "schema_version": 4,
            "next_id": 3,
            "transactions": [
                {"id": 1, "type": "expense", "amount_cents": 1000, "category": "food", "date": "2025-03-01", "note": ""},
                {"id": 2, "type": "income", "amount_cents": 500000, "category": "salary", "date": "2026-01-01", "note": ""},
            ],
        }
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(legacy_v4, handle, ensure_ascii=False, indent=2)
        # v4 文件照常读取（升版不破坏读取路径）。
        txns = Storage(self.path).load()
        self.assertEqual(len(txns), 2)
        self.assertEqual(sum(t.amount_cents for t in txns), 501000)
        # 按需升版：下一次写盘（add）才把 schema 升到当前 5，且数据不丢。
        Storage(self.path).add(_txn("expense", 200, "transport", "2026-02-01"))
        with open(self.path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        self.assertEqual(raw["schema_version"], 5)
        self.assertEqual(len(Storage(self.path).load()), 3)


# ---- A2：不可变归档文件写守卫（可查不可改）------------------------------------


class ArchiveWriteGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_write_then_immutable_without_force(self):
        write_archive(self.base, "default", "2025", {"schema_version": 5, "transactions": []})
        self.assertTrue(archive_exists(self.base, "default", "2025"))
        self.assertTrue(os.path.exists(archive_path(self.base, "default", "2025")))
        # 写守卫：已存在且未 force -> 拒绝覆盖（可查不可改）。
        with self.assertRaises(ValidationError):
            write_archive(
                self.base, "default", "2025", {"schema_version": 5, "transactions": [{"x": 1}]}
            )

    def test_force_overwrite_allowed(self):
        write_archive(self.base, "default", "2025", {"schema_version": 5, "transactions": []})
        write_archive(
            self.base, "default", "2025",
            {"schema_version": 5, "transactions": [{"x": 1}]}, force=True,
        )
        data = read_archive(self.base, "default", "2025")
        self.assertEqual(data["transactions"], [{"x": 1}])

    def test_read_missing_raises(self):
        with self.assertRaises(ValidationError):
            read_archive(self.base, "default", "9999")

    def test_validate_archive_year(self):
        self.assertEqual(validate_archive_year(" 2025 "), "2025")
        for bad in ("", "20255", "abc", "202"):
            with self.assertRaises(ValidationError):
                validate_archive_year(bad)


# ---- B3：按年归档编排（完整性校验 + 备份回滚 + 计数器不回退）--------------------


class ArchiveYearTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name
        self.data_file = os.path.join(self.base, "expenses.json")
        self.registry = LedgerRegistry(self.base, "expenses.json")
        store = Storage(self.data_file)
        store.add(_txn("expense", 1000, "food", "2025-03-01"))       # id1
        store.add(_txn("expense", 2000, "transport", "2025-06-01"))  # id2
        store.add(_txn("income", 500000, "salary", "2026-01-01"))    # id3
        # 加一个定期模板，验证 next_template_id 归档后不回退。
        store.add_template(
            build_recurring_template(
                new_id=0, name="房租", type="expense", amount_raw="1000",
                category="housing", anchor="2026-01",
            )
        )  # next_template_id 1 -> 2

    def tearDown(self):
        self._tmp.cleanup()

    def _backups(self):
        return glob.glob(self.data_file + ".bak-*")

    def test_archive_year_slims_main_and_writes_immutable_file(self):
        info = self.registry.archive_year("2025")
        self.assertEqual(info["archived_count"], 2)
        self.assertEqual(info["remaining_count"], 1)
        # 主账本瘦身：仅剩 2026 那笔。
        main_txns = Storage(self.data_file).load()
        self.assertEqual(len(main_txns), 1)
        self.assertTrue(main_txns[0].date.startswith("2026"))
        # 归档文件写成 + 完整性三元组（整数分求和）。
        self.assertTrue(archive_exists(self.base, "default", "2025"))
        arch = read_archive(self.base, "default", "2025")
        self.assertEqual(len(arch["transactions"]), 2)
        self.assertEqual(arch["integrity"]["sum_of_amount_cents"], 3000)
        self.assertIsInstance(arch["integrity"]["sum_of_amount_cents"], int)
        # 备份留存。
        self.assertEqual(len(self._backups()), 1)

    def test_counters_do_not_regress_after_archive(self):
        self.registry.archive_year("2025")
        # next_id 不回退：归档掉 id1/id2 后再新增仍拿 id4（绝不复用已发放过的 id）。
        new = Storage(self.data_file).add(_txn("expense", 100, "food", "2026-02-01"))
        self.assertEqual(new.id, 4)
        # next_template_id 不回退：仍为 2（归档保留 recurring 状态）。
        self.assertEqual(Storage(self.data_file).load_recurring().next_template_id, 2)

    def test_registration_recorded_in_registry(self):
        self.registry.archive_year("2025")
        rows = self.registry.list_archives()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["year"], "2025")
        self.assertEqual(rows[0]["transaction_count"], 2)
        self.assertEqual(rows[0]["sum_of_amount_cents"], 3000)
        # 注册表内活动账本条目带 archived 登记。
        active, entries = self.registry.read()
        self.assertEqual(active, DEFAULT_LEDGER_NAME)
        entry = next(e for e in entries if e.name == active)
        self.assertEqual(len(entry.archived), 1)

    def test_no_transactions_for_year_rejected(self):
        with self.assertRaises(ValidationError):
            self.registry.archive_year("2099")

    def test_existing_archive_without_force_rejected(self):
        self.registry.archive_year("2025")
        # 手动放一笔 2025 交易回主账本，再归档同年 -> 归档文件已存在且未 force -> 拒绝。
        Storage(self.data_file).add(_txn("expense", 500, "food", "2025-09-01"))
        with self.assertRaises(ValidationError):
            self.registry.archive_year("2025")

    def test_rollback_restores_main_and_removes_archive_on_integrity_failure(self):
        original = Storage(self.data_file).load()
        orig_count = len(original)

        def bad_triple(raw):
            return {"transaction_count": 999, "sum_of_amount_cents": 999999, "sha256": "0" * 64}

        ledger_mod.integrity_triple = bad_triple
        try:
            with self.assertRaises(LedgerMigrationError):
                self.registry.archive_year("2025")
        finally:
            ledger_mod.integrity_triple = integrity_triple

        # 回滚：主账本逐笔恢复（3 笔），归档文件被清除，无归档登记。
        self.assertEqual(len(Storage(self.data_file).load()), orig_count)
        self.assertFalse(archive_exists(self.base, "default", "2025"))
        self.assertEqual(self.registry.list_archives(), [])

    def test_force_rearchive_after_readd_preserves_prior_archive(self):
        """F2 回归（WORM 无损红线）：某年归档后把该年新交易加回主账本，force 重归档同年，
        断言先前已归档的交易**绝不丢失**（合并而非覆盖）。此测试对修复前的代码会失败
        （旧代码用「仅新交易」覆盖归档文件，永久丢弃 id1/id2）。"""
        # 首次归档 2025：归档 id1(1000)+id2(2000)，主账本仅剩 2026 那笔(id3)。
        self.registry.archive_year("2025")
        arch1 = read_archive(self.base, "default", "2025")
        self.assertEqual({t["id"] for t in arch1["transactions"]}, {1, 2})
        # 把一笔新的 2025 交易加回主账本（单调 next_id -> id4，绝不复用已发放 id）。
        readded = Storage(self.data_file).add(_txn("expense", 777, "food", "2025-09-01"))
        self.assertEqual(readded.id, 4)
        # force 重归档 2025：既有归档的 id1/id2 绝不丢失，新 id4 无损并入。
        info = self.registry.archive_year("2025", force=True)
        arch2 = read_archive(self.base, "default", "2025")
        self.assertEqual({t["id"] for t in arch2["transactions"]}, {1, 2, 4})
        self.assertEqual(info["archived_count"], 3)
        # 完整性金额（整数分）：1000+2000+777；仍是 int（金额精度红线）。
        self.assertEqual(arch2["integrity"]["sum_of_amount_cents"], 3777)
        self.assertIsInstance(arch2["integrity"]["sum_of_amount_cents"], int)
        # 主账本仅剩 2026 那笔（瘦身正确）。
        main_txns = Storage(self.data_file).load()
        self.assertEqual(len(main_txns), 1)
        self.assertTrue(main_txns[0].date.startswith("2026"))
        # 注册表登记也更新为合并后（3 笔 / 3777 分）。
        rows = self.registry.list_archives()
        self.assertEqual(rows[0]["transaction_count"], 3)
        self.assertEqual(rows[0]["sum_of_amount_cents"], 3777)

    def test_dry_run_previews_without_side_effects(self):
        """F4：--dry-run 仅预览，不写归档文件 / 不瘦身主账本 / 不创建注册表（零副作用）。"""
        info = self.registry.archive_year("2025", dry_run=True)
        self.assertEqual(info["status"], "dry_run")
        self.assertEqual(info["archived_count"], 2)
        self.assertEqual(info["remaining_count"], 1)
        # 零副作用：归档文件未生成，主账本未瘦身（仍 3 笔），注册表未创建，无备份。
        self.assertFalse(archive_exists(self.base, "default", "2025"))
        self.assertEqual(len(Storage(self.data_file).load()), 3)
        self.assertFalse(self.registry.exists())
        self.assertEqual(len(self._backups()), 0)

    def test_current_year_archive_guarded(self):
        """F4：默认拒绝归档**当前年份**（会把年内近期交易移出活动账本）；显式 allow 才放行。"""
        current_year = datetime.now(timezone.utc).strftime("%Y")
        if not any(
            t.date[:4] == current_year for t in Storage(self.data_file).load()
        ):
            Storage(self.data_file).add(_txn("expense", 100, "food", f"{current_year}-01-15"))
        with self.assertRaises(ValidationError):
            self.registry.archive_year(current_year)
        # 显式放行：allow_current_year=True -> 归档成功。
        info = self.registry.archive_year(current_year, allow_current_year=True)
        self.assertEqual(info["status"], "archived")
        self.assertTrue(archive_exists(self.base, "default", current_year))


class ArchiveCliTests(unittest.TestCase):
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

    def test_cli_archive_year_then_list(self):
        self.run_cli("add", "expense", "10", "food", "--date", "2025-03-01")
        self.run_cli("add", "income", "5000", "salary", "--date", "2026-01-01")
        code, out, err = self.run_cli("archive", "year", "2025")
        self.assertEqual(code, 0)
        self.assertIn("已归档", out)
        self.assertIn("不回退", out)
        # 主账本瘦身为 1 笔。
        self.assertEqual(len(Storage(self.data_file).load()), 1)
        # list 显示 2025。
        code2, out2, err2 = self.run_cli("archive", "list")
        self.assertEqual(code2, 0)
        self.assertIn("2025", out2)

    def test_cli_archive_empty_year_exit_1(self):
        self.run_cli("add", "expense", "10", "food", "--date", "2026-03-01")
        code, out, err = self.run_cli("archive", "year", "2099")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
