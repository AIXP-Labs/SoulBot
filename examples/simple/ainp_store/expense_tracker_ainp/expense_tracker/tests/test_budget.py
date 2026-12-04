"""budget 层单元测试：预算上限、超支边界矩阵与金额精度红线（A2）。

budget 是纯领域层（只依赖 model），无 I/O，因此可无夹具地单元测试。
核心：超支判定用 STRICT `>`——恰好等于上限**不算**超支。
"""

import unittest

from expense_tracker.budget import (
    DEFAULT_BUDGET,
    BudgetConfig,
    build_budget,
    check_overspend,
    spent_against_caps,
)
from expense_tracker.model import (
    TYPE_EXPENSE,
    TYPE_INCOME,
    Transaction,
    ValidationError,
)


def _exp(cents, cat="food", day="2026-07-01"):
    return Transaction(0, TYPE_EXPENSE, cents, cat, day)


def _inc(cents, cat="salary", day="2026-07-01"):
    return Transaction(0, TYPE_INCOME, cents, cat, day)


class BuildBudgetTests(unittest.TestCase):
    def test_set_monthly_cap(self):
        cfg = build_budget(DEFAULT_BUDGET, monthly_raw="3000")
        self.assertEqual(cfg.monthly_cap_cents, 300000)
        self.assertEqual(cfg.category_caps_cents, {})

    def test_set_category_cap_normalizes_key(self):
        # RF-1：分类键经 normalize_category 归一化（casefold + 空白折叠）。
        cfg = build_budget(DEFAULT_BUDGET, category_raw="  Food ", amount_raw="500")
        self.assertEqual(cfg.category_caps_cents, {"food": 50000})

    def test_set_both_monthly_and_category(self):
        cfg = build_budget(
            DEFAULT_BUDGET,
            monthly_raw="1000",
            category_raw="transport",
            amount_raw="200",
        )
        self.assertEqual(cfg.monthly_cap_cents, 100000)
        self.assertEqual(cfg.category_caps_cents, {"transport": 20000})

    def test_build_preserves_existing_caps(self):
        base = build_budget(DEFAULT_BUDGET, category_raw="food", amount_raw="500")
        updated = build_budget(base, monthly_raw="3000")
        self.assertEqual(updated.monthly_cap_cents, 300000)
        self.assertEqual(updated.category_caps_cents, {"food": 50000})  # 保留旧分类。

    def test_caps_are_int_cents_not_float(self):
        cfg = build_budget(DEFAULT_BUDGET, monthly_raw="12.34")
        self.assertIsInstance(cfg.monthly_cap_cents, int)
        self.assertEqual(cfg.monthly_cap_cents, 1234)

    def test_build_rejects_empty_operation(self):
        with self.assertRaises(ValidationError):
            build_budget(DEFAULT_BUDGET)

    def test_build_rejects_category_without_amount(self):
        with self.assertRaises(ValidationError):
            build_budget(DEFAULT_BUDGET, category_raw="food")

    def test_build_rejects_non_positive_amount(self):
        with self.assertRaises(ValidationError):
            build_budget(DEFAULT_BUDGET, monthly_raw="0")
        with self.assertRaises(ValidationError):
            build_budget(DEFAULT_BUDGET, monthly_raw="-5")

    def test_build_rejects_non_numeric_amount(self):
        with self.assertRaises(ValidationError):
            build_budget(DEFAULT_BUDGET, category_raw="food", amount_raw="abc")


class BudgetConfigRoundTripTests(unittest.TestCase):
    def test_to_from_dict_roundtrip(self):
        cfg = BudgetConfig(
            monthly_cap_cents=300000, category_caps_cents={"food": 50000}
        )
        restored = BudgetConfig.from_dict(cfg.to_dict())
        self.assertEqual(restored.monthly_cap_cents, 300000)
        self.assertEqual(restored.category_caps_cents, {"food": 50000})

    def test_from_dict_none_is_default(self):
        self.assertEqual(BudgetConfig.from_dict(None), DEFAULT_BUDGET)
        self.assertEqual(BudgetConfig.from_dict({}), DEFAULT_BUDGET)

    def test_from_dict_rejects_float_cap(self):
        # 金额精度红线：从盘反序列化时上限必须是整数分，float 被拒。
        with self.assertRaises(ValidationError):
            BudgetConfig.from_dict({"monthly_cap_cents": 12.5})
        with self.assertRaises(ValidationError):
            BudgetConfig.from_dict(
                {"category_caps_cents": {"food": 500.0}}
            )

    def test_from_dict_rejects_non_positive_cap(self):
        with self.assertRaises(ValidationError):
            BudgetConfig.from_dict({"monthly_cap_cents": 0})
        with self.assertRaises(ValidationError):
            BudgetConfig.from_dict({"category_caps_cents": {"food": -1}})

    def test_config_construction_rejects_float(self):
        with self.assertRaises(ValidationError):
            BudgetConfig(monthly_cap_cents=1.5)


class OverspendBoundaryTests(unittest.TestCase):
    """超支边界矩阵：under / exactly-at-cap / over（STRICT `>`）。"""

    def _monthly(self, cap_cents):
        return BudgetConfig(monthly_cap_cents=cap_cents)

    def test_under_cap_is_not_over(self):
        cfg = self._monthly(10000)  # 上限 100.00
        reports = check_overspend(cfg, [_exp(5000)], month="2026-07")
        self.assertEqual(len(reports), 1)
        rep = reports[0]
        self.assertFalse(rep.is_over)
        self.assertEqual(rep.spent_cents, 5000)
        self.assertEqual(rep.over_by_cents, 0)

    def test_exactly_at_cap_is_not_over_strict_gt(self):
        # 核心红线：spent == cap -> is_over False（证明用 STRICT `>`，非 `>=`）。
        cfg = self._monthly(10000)
        reports = check_overspend(cfg, [_exp(10000)], month="2026-07")
        rep = reports[0]
        self.assertEqual(rep.spent_cents, 10000)
        self.assertFalse(rep.is_over)
        self.assertEqual(rep.over_by_cents, 0)

    def test_over_cap_is_over_with_correct_over_by(self):
        cfg = self._monthly(10000)
        reports = check_overspend(
            cfg, [_exp(6000), _exp(6000)], month="2026-07"
        )
        rep = reports[0]
        self.assertEqual(rep.spent_cents, 12000)
        self.assertTrue(rep.is_over)
        self.assertEqual(rep.over_by_cents, 2000)  # 12000 - 10000

    def test_one_cent_over_is_over(self):
        # 差一分也算超支（边界的另一侧）。
        cfg = self._monthly(10000)
        reports = check_overspend(cfg, [_exp(10001)], month="2026-07")
        self.assertTrue(reports[0].is_over)
        self.assertEqual(reports[0].over_by_cents, 1)


class MonthlyVsCategoryIndependenceTests(unittest.TestCase):
    def test_monthly_and_category_caps_independent(self):
        cfg = BudgetConfig(
            monthly_cap_cents=30000,  # 300.00
            category_caps_cents={"food": 5000},  # 50.00
        )
        # food 花 80.00（超 food 分类上限），transport 花 100.00；月度合计 180 < 300 未超。
        expenses = [
            _exp(8000, "food"),
            _exp(10000, "transport"),
        ]
        reports = check_overspend(cfg, expenses, month="2026-07")
        by_scope = {r.scope: r for r in reports}
        self.assertFalse(by_scope["monthly"].is_over)  # 180 < 300
        self.assertTrue(by_scope["food"].is_over)  # 80 > 50
        self.assertEqual(by_scope["food"].over_by_cents, 3000)

    def test_category_cap_key_case_insensitive(self):
        # RF-1：分类上限键归一化，'Food'/'food ' 的支出计入同一个 food 桶。
        cfg = build_budget(DEFAULT_BUDGET, category_raw="Food", amount_raw="100")
        expenses = [_exp(6000, "food"), _exp(5000, "FOOD ")]  # 合计 110.00
        reports = check_overspend(cfg, expenses, month="2026-07")
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0].is_over)  # 110 > 100
        self.assertEqual(reports[0].spent_cents, 11000)


class IncomeExcludedTests(unittest.TestCase):
    def test_income_not_counted_against_spend_caps(self):
        # 收入不消耗支出预算：只有 expense 计入 spent。
        cfg = BudgetConfig(monthly_cap_cents=10000)
        expenses = [_exp(5000), _inc(100000)]  # 收入 1000.00 不计入。
        reports = check_overspend(cfg, expenses, month="2026-07")
        self.assertEqual(reports[0].spent_cents, 5000)
        self.assertFalse(reports[0].is_over)

    def test_spent_against_caps_month_filter(self):
        cfg = BudgetConfig(monthly_cap_cents=10000)
        expenses = [
            _exp(5000, day="2026-07-01"),
            _exp(9000, day="2026-08-01"),  # 别的月，不计入 2026-07。
        ]
        pairs = spent_against_caps(cfg, expenses, month="2026-07")
        self.assertEqual(pairs, [("monthly", 5000)])


class NoBudgetTests(unittest.TestCase):
    def test_no_caps_yields_no_reports(self):
        reports = check_overspend(DEFAULT_BUDGET, [_exp(999999)], month="2026-07")
        self.assertEqual(reports, [])


if __name__ == "__main__":
    unittest.main()
