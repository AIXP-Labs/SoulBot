"""账单提醒单元测试（v1.6.0，B1）：recurring.upcoming / next_unapplied_period + CLI reminders。

recurring 的提醒是纯领域层（只依赖 model）、纯只读、按注入的 as-of 日期计算——无 I/O、无夹具，
且**绝不写盘**。CLI reminders 子命令的只读性（不改动任何交易/定期状态）用 tempfile 隔离验证。
核心：复用 due_periods + applied 幂等集合；逾期/待到期标注；金额为整数分（禁 float）。
"""

import contextlib
import io
import os
import tempfile
import unittest

from expense_tracker.cli import main
from expense_tracker.model import ValidationError
from expense_tracker.recurring import (
    RecurringTemplate,
    next_unapplied_period,
    shift_period,
    upcoming,
)
from expense_tracker.storage import Storage


def _tpl(id=1, anchor="2026-01", amount_cents=100000, type="expense", cat="housing", name="房租", active=True):
    return RecurringTemplate(
        id=id,
        name=name,
        type=type,
        amount_cents=amount_cents,
        category=cat,
        anchor=anchor,
        active=active,
    )


class ShiftPeriodTests(unittest.TestCase):
    def test_forward_and_backward_with_rollover(self):
        self.assertEqual(shift_period("2026-01", 1), "2026-02")
        self.assertEqual(shift_period("2026-12", 1), "2027-01")
        self.assertEqual(shift_period("2026-01", -1), "2025-12")
        self.assertEqual(shift_period("2026-06", 0), "2026-06")


class NextUnappliedPeriodTests(unittest.TestCase):
    def test_earliest_gap_is_anchor_when_none_applied(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            next_unapplied_period(tpl, as_of_month="2026-03", applied=set()),
            "2026-01",
        )

    def test_skips_applied_to_first_gap(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            next_unapplied_period(
                tpl, as_of_month="2026-03", applied={"2026-01", "2026-02"}
            ),
            "2026-03",
        )

    def test_all_applied_yields_next_future_period(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            next_unapplied_period(
                tpl, as_of_month="2026-02", applied={"2026-01", "2026-02"}
            ),
            "2026-03",
        )

    def test_before_anchor_yields_anchor(self):
        tpl = _tpl(anchor="2026-05")
        self.assertEqual(
            next_unapplied_period(tpl, as_of_month="2026-01", applied=set()),
            "2026-05",
        )


class UpcomingTests(unittest.TestCase):
    def test_includes_overdue_and_marks_it(self):
        # anchor 2026-01，as_of 2026-03，未应用 -> 2026-01/02 逾期、03 待到期。
        tpl = _tpl(anchor="2026-01")
        rem = upcoming([tpl], {}, as_of_month="2026-03", horizon_months=0)
        periods = [(r["period"], r["overdue"]) for r in rem]
        self.assertEqual(
            periods, [("2026-01", True), ("2026-02", True), ("2026-03", False)]
        )

    def test_horizon_includes_future_periods(self):
        tpl = _tpl(anchor="2026-01")
        rem = upcoming(
            [tpl], {"1": ["2026-01", "2026-02", "2026-03"]},
            as_of_month="2026-03", horizon_months=2,
        )
        # 03 之前都已应用；horizon=2 -> 看到 04、05 两个未来待到期期。
        self.assertEqual([r["period"] for r in rem], ["2026-04", "2026-05"])
        self.assertTrue(all(r["overdue"] is False for r in rem))

    def test_applied_idempotency_excludes(self):
        tpl = _tpl(anchor="2026-01")
        rem = upcoming(
            [tpl], {"1": ["2026-01", "2026-02", "2026-03"]},
            as_of_month="2026-03", horizon_months=0,
        )
        self.assertEqual(rem, [])  # 全部已应用 -> 零提醒（幂等）。

    def test_inactive_template_skipped(self):
        tpl = _tpl(anchor="2026-01", active=False)
        self.assertEqual(upcoming([tpl], {}, as_of_month="2026-03"), [])

    def test_sorted_by_period_then_template_id(self):
        a = _tpl(id=2, anchor="2026-02", name="A")
        b = _tpl(id=1, anchor="2026-01", name="B")
        rem = upcoming([a, b], {}, as_of_month="2026-02", horizon_months=0)
        self.assertEqual(
            [(r["period"], r["template_id"]) for r in rem],
            [("2026-01", 1), ("2026-02", 1), ("2026-02", 2)],
        )

    def test_amount_is_integer_cents_not_float(self):
        tpl = _tpl(anchor="2026-01", amount_cents=123456)
        rem = upcoming([tpl], {}, as_of_month="2026-01", horizon_months=0)
        self.assertEqual(rem[0]["amount_cents"], 123456)
        self.assertIsInstance(rem[0]["amount_cents"], int)
        self.assertNotIsInstance(rem[0]["amount_cents"], float)

    def test_negative_horizon_rejected(self):
        with self.assertRaises(ValidationError):
            upcoming([_tpl()], {}, as_of_month="2026-01", horizon_months=-1)

    def test_bad_as_of_rejected(self):
        with self.assertRaises(ValidationError):
            upcoming([_tpl()], {}, as_of_month="2026-13")


class RemindersCliTests(unittest.TestCase):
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

    def test_reminders_lists_overdue_and_upcoming(self):
        self.assertEqual(
            self.run_cli(
                "recurring", "add-template", "--name", "房租", "--type", "expense",
                "--amount", "1000", "--category", "housing", "--anchor", "2026-01",
            )[0],
            0,
        )
        code, out, err = self.run_cli(
            "recurring", "reminders", "--as-of", "2026-03", "--horizon", "0"
        )
        self.assertEqual(code, 0)
        self.assertIn("2026-01", out)
        self.assertIn("逾期", out)
        self.assertIn("待到期", out)

    def test_reminders_is_read_only_no_transactions_added(self):
        # 只读铁律：reminders 绝不入账——运行后账本交易数仍为 0。
        self.run_cli(
            "recurring", "add-template", "--name", "房租", "--type", "expense",
            "--amount", "1000", "--category", "housing", "--anchor", "2026-01",
        )
        self.run_cli("recurring", "reminders", "--as-of", "2026-06")
        txns = Storage(self.data_file).load()
        self.assertEqual(len(txns), 0)  # 零入账、零写交易。

    def test_reminders_empty_when_all_applied(self):
        self.run_cli(
            "recurring", "add-template", "--name", "房租", "--type", "expense",
            "--amount", "1000", "--category", "housing", "--anchor", "2026-01",
        )
        # 先 apply 到 2026-01，再查同月提醒 -> 无待应用。
        self.run_cli("recurring", "apply", "--month", "2026-01")
        code, out, err = self.run_cli(
            "recurring", "reminders", "--as-of", "2026-01", "--horizon", "0"
        )
        self.assertEqual(code, 0)
        self.assertIn("无逾期/待应用", out)

    def test_reminders_bad_month_exit_1(self):
        code, out, err = self.run_cli("recurring", "reminders", "--as-of", "2026-13")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
