"""stats 层单元测试：按月份/分类聚合与收支净额（纯函数）。"""

import unittest

from expense_tracker import stats
from expense_tracker.model import TYPE_EXPENSE, TYPE_INCOME, Transaction


def _fixture():
    return [
        Transaction(1, TYPE_INCOME, 500000, "salary", "2026-06-01"),
        Transaction(2, TYPE_EXPENSE, 120000, "housing", "2026-06-03"),
        Transaction(3, TYPE_EXPENSE, 3500, "food", "2026-06-05", "午饭"),
        Transaction(4, TYPE_EXPENSE, 2500, "food", "2026-07-02"),
        Transaction(5, TYPE_INCOME, 10000, "other_income", "2026-07-04"),
        Transaction(6, TYPE_EXPENSE, 8000, "transport", "2026-07-06"),
    ]


class FilterTests(unittest.TestCase):
    def test_filter_by_month(self):
        result = stats.filter_transactions(_fixture(), month="2026-07")
        self.assertEqual({t.id for t in result}, {4, 5, 6})

    def test_filter_by_category(self):
        result = stats.filter_transactions(_fixture(), category="food")
        self.assertEqual({t.id for t in result}, {3, 4})

    def test_filter_month_and_category_combined(self):
        # B3：month 与 category 同时生效（与关系）。
        result = stats.filter_transactions(
            _fixture(), month="2026-06", category="food"
        )
        self.assertEqual({t.id for t in result}, {3})

    def test_filter_by_type(self):
        result = stats.filter_transactions(_fixture(), type=TYPE_INCOME)
        self.assertEqual({t.id for t in result}, {1, 5})


class SummaryTests(unittest.TestCase):
    def test_summary_totals_in_cents(self):
        summary = stats.summary(_fixture())
        self.assertEqual(summary["income"], 510000)
        self.assertEqual(summary["expense"], 134000)
        self.assertEqual(summary["net"], 376000)

    def test_net_can_be_negative(self):
        txns = [
            Transaction(1, TYPE_EXPENSE, 5000, "food", "2026-07-01"),
            Transaction(2, TYPE_INCOME, 1000, "salary", "2026-07-02"),
        ]
        self.assertEqual(stats.net_cents(txns), -4000)


class ByCategoryTests(unittest.TestCase):
    def test_by_category_expense_sorted_descending(self):
        result = stats.by_category(_fixture(), TYPE_EXPENSE)
        # housing(120000) > transport(8000) > food(3500+2500=6000)? -> 排序校验。
        items = list(result.items())
        self.assertEqual(items[0], ("housing", 120000))
        # food 合并两笔：3500 + 2500 = 6000。
        self.assertEqual(result["food"], 6000)

    def test_by_category_only_counts_given_type(self):
        result = stats.by_category(_fixture(), TYPE_INCOME)
        self.assertEqual(set(result.keys()), {"salary", "other_income"})

    def test_by_category_case_and_whitespace_insensitive(self):
        # RF-1：'Food' / 'food' / 'food ' 必须聚合进同一个分类桶，而不是被拆开。
        txns = [
            Transaction(1, TYPE_EXPENSE, 1000, "Food", "2026-07-01"),
            Transaction(2, TYPE_EXPENSE, 2000, "food", "2026-07-02"),
            Transaction(3, TYPE_EXPENSE, 500, "food ", "2026-07-03"),
        ]
        result = stats.by_category(txns, TYPE_EXPENSE)
        # 三笔归一化为同一分类：只有一个桶，合计 3500 分。
        self.assertEqual(len(result), 1)
        self.assertEqual(sum(result.values()), 3500)
        # 展示标签取首次出现的原始形态（保留用户大小写）。
        self.assertEqual(list(result.keys()), ["Food"])


class CategoryConsistencyTests(unittest.TestCase):
    """RF-1：分类过滤/报表在大小写与内部空白上应保持一致。"""

    def _mixed_case_fixture(self):
        return [
            Transaction(1, TYPE_EXPENSE, 1000, "Food", "2026-07-01"),
            Transaction(2, TYPE_EXPENSE, 2000, "food", "2026-07-02"),
            Transaction(3, TYPE_EXPENSE, 8000, "transport", "2026-07-06"),
        ]

    def test_filter_by_category_case_insensitive(self):
        # 用 'FOOD' 过滤应命中 'Food' 与 'food' 两笔。
        result = stats.filter_transactions(self._mixed_case_fixture(), category="FOOD")
        self.assertEqual({t.id for t in result}, {1, 2})

    def test_report_category_filter_case_insensitive(self):
        data = stats.report(self._mixed_case_fixture(), category="food")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["summary"]["expense"], 3000)


class ByMonthTests(unittest.TestCase):
    def test_by_month_buckets(self):
        result = stats.by_month(_fixture())
        self.assertEqual(list(result.keys()), ["2026-06", "2026-07"])
        june = result["2026-06"]
        self.assertEqual(june["income"], 500000)
        self.assertEqual(june["expense"], 123500)
        self.assertEqual(june["net"], 376500)


class ReportTests(unittest.TestCase):
    def test_report_full(self):
        data = stats.report(_fixture())
        self.assertEqual(data["count"], 6)
        self.assertEqual(data["summary"]["net"], 376000)

    def test_report_combined_filter(self):
        # B3：report 同时按 month 与 category 过滤。
        data = stats.report(_fixture(), month="2026-06", category="food")
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["summary"]["expense"], 3500)
        self.assertEqual(data["filter"], {"month": "2026-06", "category": "food"})


class CombinedSearchFilterTests(unittest.TestCase):
    """v1.4.0（B1）：组合搜索过滤——关键词/金额区间/日期区间与既有过滤叠加（AND）。"""

    def _fixture(self):
        return [
            Transaction(1, TYPE_INCOME, 500000, "salary", "2026-06-01", "六月工资"),
            Transaction(2, TYPE_EXPENSE, 120000, "housing", "2026-06-03", "monthly rent"),
            Transaction(3, TYPE_EXPENSE, 3500, "food", "2026-06-05", "午饭"),
            Transaction(4, TYPE_EXPENSE, 2500, "fast food", "2026-07-02"),
            Transaction(5, TYPE_INCOME, 10000, "other_income", "2026-07-04", "rebate"),
            Transaction(6, TYPE_EXPENSE, 8000, "transport", "2026-07-06"),
        ]

    def test_note_contains_case_insensitive_substring(self):
        # 备注子串匹配，大小写不敏感（RF-1 归一化）。
        result = stats.filter_transactions(self._fixture(), note_contains="RENT")
        self.assertEqual({t.id for t in result}, {2})

    def test_note_contains_empty_string_is_no_filter(self):
        # 空关键词视为「不过滤」，返回全部，而非匹配空备注。
        result = stats.filter_transactions(self._fixture(), note_contains="")
        self.assertEqual(len(result), 6)

    def test_category_contains_substring_distinct_from_exact(self):
        # --category-contains 'food' 命中 'food' 与 'fast food' 两笔（子串）。
        result = stats.filter_transactions(self._fixture(), category_contains="food")
        self.assertEqual({t.id for t in result}, {3, 4})
        # 精确 category='food' 只命中 'food'（不含 'fast food'）。
        exact = stats.filter_transactions(self._fixture(), category="food")
        self.assertEqual({t.id for t in exact}, {3})

    def test_amount_range_inclusive_integer_cents(self):
        # 金额区间含端点、整数分比较：3500..8000 命中 #3(3500) #6(8000)。
        result = stats.filter_transactions(
            self._fixture(), amount_cents_min=3500, amount_cents_max=8000
        )
        self.assertEqual({t.id for t in result}, {3, 6})

    def test_amount_min_only(self):
        result = stats.filter_transactions(self._fixture(), amount_cents_min=10000)
        self.assertEqual({t.id for t in result}, {1, 2, 5})

    def test_date_range_inclusive(self):
        # 日期区间含端点：2026-07-01..2026-07-04 命中 #4 #5。
        result = stats.filter_transactions(
            self._fixture(), date_from="2026-07-01", date_to="2026-07-04"
        )
        self.assertEqual({t.id for t in result}, {4, 5})

    def test_all_new_filters_stack_with_existing(self):
        # 组合：2026-06 月 + 支出 + category 子串 'food' + 金额上界 5000 -> 只有 #3。
        result = stats.filter_transactions(
            self._fixture(),
            month="2026-06",
            type=TYPE_EXPENSE,
            category_contains="food",
            amount_cents_max=5000,
        )
        self.assertEqual({t.id for t in result}, {3})

    def test_no_new_filters_is_backward_compatible(self):
        # 不给任何新参数时，行为与既有 month/category/type 过滤完全一致。
        base = stats.filter_transactions(self._fixture(), month="2026-07")
        self.assertEqual({t.id for t in base}, {4, 5, 6})

    def test_amount_range_single_point_inclusive(self):
        # QF-3：单点金额区间 amount_cents_min == amount_cents_max（含端点契约）——
        # 恰在边界（amount_cents == X）的交易应被保留，且只命中该金额的交易。
        result = stats.filter_transactions(
            self._fixture(), amount_cents_min=3500, amount_cents_max=3500
        )
        self.assertEqual({t.id for t in result}, {3})  # 只有 #3 恰为 3500 分
        # 不存在该金额时单点区间返回空集（而非因 min==max 误判命中）。
        empty = stats.filter_transactions(
            self._fixture(), amount_cents_min=9999, amount_cents_max=9999
        )
        self.assertEqual(empty, [])

    def test_date_from_lower_bound_inclusive(self):
        # QF-3（下界含端点）：恰在 date_from 当天的交易必须被保留（含下界）。
        # 直接钉住 date_from 的「含」语义——过滤实现用 `txn.date < date_from` 排除，
        # 因此 date_from 当天的交易不被排除；若把比较改为 `<=`（inclusive->exclusive
        # 变异），此断言会失败，从而杀掉该变异（此前 pytest 仅覆盖 from==to 与上界）。
        result = stats.filter_transactions(self._fixture(), date_from="2026-07-02")
        # #4 恰在 2026-07-02（下界当天）应被保留；#5(07-04)、#6(07-06) 在其后。
        self.assertIn(4, {t.id for t in result})
        self.assertEqual({t.id for t in result}, {4, 5, 6})
        # 反向确认：下界当天之前的 6 月交易被排除（不误纳）。
        self.assertNotIn(3, {t.id for t in result})


class MonthlyReportTests(unittest.TestCase):
    """v1.4.0（B2）：月度报表——环比(MoM)/同比(YoY) + 分类支出排行，全程整数分。"""

    def _fixture(self):
        return [
            # 2025-07（去年同月）：支出 60.00。
            Transaction(1, TYPE_EXPENSE, 6000, "food", "2025-07-10"),
            # 2026-06（上月）：支出 1235.00、收入 5000.00。
            Transaction(2, TYPE_INCOME, 500000, "salary", "2026-06-01"),
            Transaction(3, TYPE_EXPENSE, 120000, "housing", "2026-06-03"),
            Transaction(4, TYPE_EXPENSE, 3500, "food", "2026-06-05"),
            # 2026-07（当期）：支出 105.00、收入 100.00。
            Transaction(5, TYPE_EXPENSE, 2500, "food", "2026-07-02"),
            Transaction(6, TYPE_INCOME, 10000, "other_income", "2026-07-04"),
            Transaction(7, TYPE_EXPENSE, 8000, "transport", "2026-07-06"),
        ]

    def test_prev_month_year_rollover(self):
        self.assertEqual(stats.prev_month("2026-01"), "2025-12")
        self.assertEqual(stats.prev_month("2026-07"), "2026-06")

    def test_same_month_last_year(self):
        self.assertEqual(stats.same_month_last_year("2026-03"), "2025-03")
        self.assertEqual(stats.same_month_last_year("2026-01"), "2025-01")

    def test_summary_integer_cents(self):
        data = stats.monthly_report(self._fixture(), "2026-07")
        self.assertEqual(data["summary"]["income"], 10000)
        self.assertEqual(data["summary"]["expense"], 10500)
        self.assertEqual(data["summary"]["net"], -500)

    def test_mom_delta_and_pct(self):
        data = stats.monthly_report(self._fixture(), "2026-07")
        mom = data["mom"]
        self.assertEqual(mom["base_month"], "2026-06")
        # 支出 10500 vs 上月 123500 -> delta = -113000。
        self.assertEqual(mom["expense"]["delta"], 10500 - 123500)
        # 变化率为 2 位小数字符串（不是 float）。
        self.assertIsInstance(mom["expense"]["pct"], str)

    def test_yoy_delta_and_pct(self):
        data = stats.monthly_report(self._fixture(), "2026-07")
        yoy = data["yoy"]
        self.assertEqual(yoy["base_month"], "2025-07")
        # 支出 10500 vs 去年同月 6000 -> delta +4500，pct +75.00。
        self.assertEqual(yoy["expense"]["delta"], 4500)
        self.assertEqual(yoy["expense"]["pct"], "75.00")

    def test_prev_zero_pct_guard_returns_none(self):
        # 基期为 0（无对照数据）-> 变化率为 None（新基线），规避除零。
        data = stats.monthly_report(self._fixture(), "2026-07")
        # 去年同月无收入 -> yoy income 基期 0 -> pct None。
        self.assertEqual(data["yoy"]["income"]["base"], 0)
        self.assertIsNone(data["yoy"]["income"]["pct"])

    def test_expense_ranking_descending_integer_cents(self):
        data = stats.monthly_report(self._fixture(), "2026-07")
        ranking = data["expense_ranking"]
        # 2026-07 支出：transport 8000 > food 2500。
        self.assertEqual(ranking[0], ("transport", 8000))
        self.assertEqual(ranking[1], ("food", 2500))

    def test_empty_month_zero_summary(self):
        # 无任何交易的月份 -> 全 0 汇总、空排行，pct 全 None（基期 0）。
        data = stats.monthly_report(self._fixture(), "2030-01")
        self.assertEqual(data["summary"], {"income": 0, "expense": 0, "net": 0})
        self.assertEqual(data["expense_ranking"], [])

    def test_invalid_month_raises(self):
        from expense_tracker.model import ValidationError

        with self.assertRaises(ValidationError):
            stats.monthly_report(self._fixture(), "2026-13")
        with self.assertRaises(ValidationError):
            stats.monthly_report(self._fixture(), "not-a-month")

    def test_full_drop_to_zero_pct_is_minus_100(self):
        # QF-2：base>0 且 current==0 的对称边界——某指标去年同月有值、当期跌到 0，
        # 变化率应为精确的 -100.00%（跌到零），差额应为 -base（全额减少），而非 None。
        txns = [
            # 去年同月（2025-07）有收入 200.00，当期（2026-07）无任何收入。
            Transaction(1, TYPE_INCOME, 20000, "salary", "2025-07-15"),
            # 当期（2026-07）只有支出，收入为 0 -> YoY income 由 200.00 跌到 0。
            Transaction(2, TYPE_EXPENSE, 5000, "food", "2026-07-03"),
        ]
        data = stats.monthly_report(txns, "2026-07")
        yoy_income = data["yoy"]["income"]
        self.assertEqual(yoy_income["current"], 0)       # 当期收入 0
        self.assertEqual(yoy_income["base"], 20000)       # 去年同月收入 200.00
        self.assertEqual(yoy_income["delta"], -20000)     # 差额 = -base（整数分）
        self.assertEqual(yoy_income["pct"], "-100.00")    # 全额跌零 = -100.00%


if __name__ == "__main__":
    unittest.main()
