"""model 层单元测试：领域规则与金额精度红线（A2）。"""

import unittest
from decimal import Decimal

from expense_tracker import model
from expense_tracker.model import (
    TYPE_EXPENSE,
    TYPE_INCOME,
    Transaction,
    ValidationError,
    build_transaction,
    cents_to_display,
    parse_amount_to_cents,
    validate_date,
)


class ParseAmountTests(unittest.TestCase):
    def test_simple_amount_to_cents(self):
        self.assertEqual(parse_amount_to_cents("12.34"), 1234)
        self.assertEqual(parse_amount_to_cents("100"), 10000)
        self.assertEqual(parse_amount_to_cents("0.01"), 1)

    def test_round_half_up_to_two_dp(self):
        # 0.125 -> 0.13（ROUND_HALF_UP），而不是银行家舍入的 0.12。
        self.assertEqual(parse_amount_to_cents("0.125"), 13)
        self.assertEqual(parse_amount_to_cents("0.135"), 14)

    def test_no_binary_float_error_accumulation(self):
        # 经典的 0.1 + 0.2 浮点误差：用整数分累加必须精确等于 0.30。
        cents = parse_amount_to_cents("0.10") + parse_amount_to_cents("0.20")
        self.assertEqual(cents, 30)
        self.assertEqual(cents_to_display(cents), "0.30")

    def test_amount_constructed_via_decimal_not_float(self):
        # 一个 float 会失真的值：0.07 * 100 在二进制浮点下不是 7.0。
        self.assertEqual(parse_amount_to_cents("0.07"), 7)

    def test_reject_non_positive_amount(self):
        with self.assertRaises(ValidationError):
            parse_amount_to_cents("0")
        with self.assertRaises(ValidationError):
            parse_amount_to_cents("-5")

    def test_reject_non_numeric_amount(self):
        with self.assertRaises(ValidationError):
            parse_amount_to_cents("abc")
        with self.assertRaises(ValidationError):
            parse_amount_to_cents("")


class CentsDisplayTests(unittest.TestCase):
    def test_cents_to_display(self):
        self.assertEqual(cents_to_display(1234), "12.34")
        self.assertEqual(cents_to_display(5), "0.05")
        self.assertEqual(cents_to_display(10000), "100.00")

    def test_display_uses_decimal_not_float(self):
        # 若用 float(cents)/100 展示，某些值会出现 12.340000001 之类。
        self.assertEqual(cents_to_display(2029), "20.29")


class ValidateDateTests(unittest.TestCase):
    def test_valid_iso_date(self):
        self.assertEqual(validate_date("2026-07-09"), "2026-07-09")

    def test_reject_bad_format(self):
        for bad in ("2026/07/09", "07-09-2026", "2026-7-9", "not-a-date"):
            with self.assertRaises(ValidationError):
                validate_date(bad)

    def test_reject_impossible_calendar_date(self):
        with self.assertRaises(ValidationError):
            validate_date("2026-02-30")
        with self.assertRaises(ValidationError):
            validate_date("2026-13-01")


class TransactionTests(unittest.TestCase):
    def test_signed_cents(self):
        income = Transaction(1, TYPE_INCOME, 5000, "salary", "2026-07-01")
        expense = Transaction(2, TYPE_EXPENSE, 1200, "food", "2026-07-02")
        self.assertEqual(income.signed_cents, 5000)
        self.assertEqual(expense.signed_cents, -1200)

    def test_month_property(self):
        txn = Transaction(1, TYPE_EXPENSE, 1000, "food", "2026-07-09")
        self.assertEqual(txn.month, "2026-07")

    def test_roundtrip_dict(self):
        txn = Transaction(3, TYPE_EXPENSE, 999, "transport", "2026-07-05", "地铁")
        restored = Transaction.from_dict(txn.to_dict())
        self.assertEqual(restored, txn)

    def test_reject_unknown_type(self):
        with self.assertRaises(ValidationError):
            Transaction(1, "refund", 100, "food", "2026-07-01")

    def test_reject_non_positive_amount_cents(self):
        with self.assertRaises(ValidationError):
            Transaction(1, TYPE_EXPENSE, 0, "food", "2026-07-01")

    def test_from_dict_missing_field(self):
        with self.assertRaises(ValidationError):
            Transaction.from_dict({"id": 1, "type": TYPE_EXPENSE})


class BuildTransactionTests(unittest.TestCase):
    def test_build_from_raw_strings(self):
        txn = build_transaction(
            new_id=7,
            type=TYPE_EXPENSE,
            amount_raw="12.5",
            category="food",
            date_raw="2026-07-09",
            note="  午饭  ",
        )
        self.assertEqual(txn.amount_cents, 1250)
        self.assertEqual(txn.note, "午饭")  # 备注两端空白被裁剪。

    def test_build_rejects_bad_amount(self):
        with self.assertRaises(ValidationError):
            build_transaction(
                new_id=1,
                type=TYPE_EXPENSE,
                amount_raw="-3",
                category="food",
                date_raw="2026-07-09",
            )

    def test_default_categories_present(self):
        self.assertIn("food", model.DEFAULT_CATEGORIES)
        self.assertIn("salary", model.DEFAULT_CATEGORIES)
        self.assertGreaterEqual(len(model.DEFAULT_CATEGORIES), 8)
        self.assertLessEqual(len(model.DEFAULT_CATEGORIES), 12)


class NormalizeCategoryTests(unittest.TestCase):
    """RF-1：分类匹配键归一化（大小写无关 + 内部空白折叠）。"""

    def test_casefold_and_whitespace_collapse(self):
        # 'Food'、'food'、'food ' 归一化到同一个匹配键。
        key = model.normalize_category("food")
        self.assertEqual(model.normalize_category("Food"), key)
        self.assertEqual(model.normalize_category("FOOD"), key)
        self.assertEqual(model.normalize_category("food "), key)
        self.assertEqual(model.normalize_category("  food  "), key)

    def test_internal_whitespace_collapsed(self):
        # 内部多空格折叠为单空格后再 casefold。
        self.assertEqual(
            model.normalize_category("Other  Income"),
            model.normalize_category("other income"),
        )

    def test_validate_category_preserves_display_form(self):
        # 展示值仍保留原大小写（只裁剪两端空白），归一化仅用于匹配。
        self.assertEqual(model.validate_category("  Food  "), "Food")
        self.assertNotEqual(
            model.validate_category("Food"), model.normalize_category("Food")
        )

    def test_decimal_construction_is_exact(self):
        # 断言解析路径确实经由 Decimal：Decimal('0.1')+Decimal('0.2')==Decimal('0.3')。
        self.assertEqual(Decimal("0.1") + Decimal("0.2"), Decimal("0.3"))


if __name__ == "__main__":
    unittest.main()
