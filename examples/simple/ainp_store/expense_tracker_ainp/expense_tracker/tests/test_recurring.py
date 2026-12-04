"""recurring 层单元测试（v1.3.0）：定期模板、按月周期跨年翻转、幂等到期期数。

recurring 是纯领域层（只依赖 model），无 I/O，因此可无夹具地单元测试。
核心：due_periods 的幂等（applied 集合去重）、next_period 跨年翻转、金额为整数分非 float。
"""

import unittest

from expense_tracker.model import ValidationError
from expense_tracker.recurring import (
    PERIOD_MONTHLY,
    RecurringState,
    RecurringTemplate,
    build_recurring_template,
    due_periods,
    materialize,
    next_period,
    validate_period_key,
)


def _tpl(anchor="2026-01", amount_cents=100000, type="expense", cat="housing"):
    return RecurringTemplate(
        id=1,
        name="房租",
        type=type,
        amount_cents=amount_cents,
        category=cat,
        anchor=anchor,
    )


class NextPeriodTests(unittest.TestCase):
    def test_simple_increment(self):
        self.assertEqual(next_period("2026-01"), "2026-02")

    def test_year_rollover(self):
        # B2 核心：12 月推进到次年 1 月。
        self.assertEqual(next_period("2026-12"), "2027-01")

    def test_multi_year_chain(self):
        p = "2025-11"
        for expected in ("2025-12", "2026-01", "2026-02"):
            p = next_period(p)
            self.assertEqual(p, expected)

    def test_bad_period_rejected(self):
        with self.assertRaises(ValidationError):
            next_period("2026-13")
        with self.assertRaises(ValidationError):
            next_period("2026-00")
        with self.assertRaises(ValidationError):
            next_period("not-a-date")


class ValidatePeriodKeyTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_period_key(" 2026-07 "), "2026-07")

    def test_month_out_of_range(self):
        with self.assertRaises(ValidationError):
            validate_period_key("2026-13")

    def test_empty(self):
        with self.assertRaises(ValidationError):
            validate_period_key("")


class DuePeriodsTests(unittest.TestCase):
    def test_current_equals_anchor_yields_one(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            due_periods(tpl, current_month="2026-01", applied=set()), ["2026-01"]
        )

    def test_current_before_anchor_yields_empty(self):
        tpl = _tpl(anchor="2026-05")
        self.assertEqual(
            due_periods(tpl, current_month="2026-03", applied=set()), []
        )

    def test_multi_month_span_ordered(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            due_periods(tpl, current_month="2026-03", applied=set()),
            ["2026-01", "2026-02", "2026-03"],
        )

    def test_multi_year_span_across_two_rollovers(self):
        # Research2 G3：跨多年 due_periods 有序正确（含两次年翻转）。
        tpl = _tpl(anchor="2024-11")
        result = due_periods(tpl, current_month="2025-02", applied=set())
        self.assertEqual(
            result, ["2024-11", "2024-12", "2025-01", "2025-02"]
        )

    def test_idempotency_excludes_applied(self):
        # B1：applied 中的期数被排除（同月重跑=零重复的机制核心）。
        tpl = _tpl(anchor="2026-01")
        applied = {"2026-01", "2026-02"}
        self.assertEqual(
            due_periods(tpl, current_month="2026-03", applied=applied), ["2026-03"]
        )

    def test_all_applied_yields_empty(self):
        tpl = _tpl(anchor="2026-01")
        applied = {"2026-01", "2026-02", "2026-03"}
        self.assertEqual(
            due_periods(tpl, current_month="2026-03", applied=applied), []
        )

    def test_applied_accepts_list(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            due_periods(tpl, current_month="2026-02", applied=["2026-01"]),
            ["2026-02"],
        )

    def test_none_applied_treated_as_empty(self):
        tpl = _tpl(anchor="2026-01")
        self.assertEqual(
            due_periods(tpl, current_month="2026-01", applied=None), ["2026-01"]
        )


class BuildTemplateTests(unittest.TestCase):
    def test_amount_is_integer_cents_not_float(self):
        # 金额精度红线：'12.34' -> 1234 整数分（int，绝不 float）。
        tpl = build_recurring_template(
            new_id=1,
            name="订阅",
            type="expense",
            amount_raw="12.34",
            category="entertainment",
            anchor="2026-01",
        )
        self.assertIsInstance(tpl.amount_cents, int)
        self.assertEqual(tpl.amount_cents, 1234)
        self.assertNotIsInstance(tpl.amount_cents, float)

    def test_non_positive_amount_rejected(self):
        with self.assertRaises(ValidationError):
            build_recurring_template(
                new_id=1, name="x", type="expense", amount_raw="0",
                category="food", anchor="2026-01",
            )

    def test_non_numeric_amount_rejected(self):
        with self.assertRaises(ValidationError):
            build_recurring_template(
                new_id=1, name="x", type="expense", amount_raw="abc",
                category="food", anchor="2026-01",
            )

    def test_bad_type_rejected(self):
        with self.assertRaises(ValidationError):
            build_recurring_template(
                new_id=1, name="x", type="refund", amount_raw="10",
                category="food", anchor="2026-01",
            )

    def test_bad_anchor_rejected(self):
        with self.assertRaises(ValidationError):
            build_recurring_template(
                new_id=1, name="x", type="expense", amount_raw="10",
                category="food", anchor="2026-13",
            )

    def test_default_period_monthly(self):
        tpl = build_recurring_template(
            new_id=1, name="x", type="income", amount_raw="5000",
            category="salary", anchor="2026-01",
        )
        self.assertEqual(tpl.period, PERIOD_MONTHLY)


class TemplateValidationTests(unittest.TestCase):
    def test_float_amount_rejected_at_construction(self):
        with self.assertRaises(ValidationError):
            RecurringTemplate(
                id=1, name="x", type="expense", amount_cents=12.5,
                category="food", anchor="2026-01",
            )

    def test_bool_amount_rejected(self):
        with self.assertRaises(ValidationError):
            RecurringTemplate(
                id=1, name="x", type="expense", amount_cents=True,
                category="food", anchor="2026-01",
            )

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            RecurringTemplate(
                id=1, name="   ", type="expense", amount_cents=100,
                category="food", anchor="2026-01",
            )

    def test_roundtrip_to_from_dict(self):
        tpl = _tpl(anchor="2026-07")
        restored = RecurringTemplate.from_dict(tpl.to_dict())
        self.assertEqual(restored, tpl)
        self.assertIsInstance(restored.amount_cents, int)


class MaterializeTests(unittest.TestCase):
    def test_date_is_first_of_month(self):
        tpl = _tpl(anchor="2026-01")
        m = materialize(tpl, "2026-03")
        self.assertEqual(m["date"], "2026-03-01")

    def test_amount_is_int_cents(self):
        tpl = _tpl(anchor="2026-01", amount_cents=100000)
        m = materialize(tpl, "2026-01")
        self.assertIsInstance(m["amount_cents"], int)
        self.assertEqual(m["amount_cents"], 100000)

    def test_carries_type_and_category(self):
        tpl = _tpl(anchor="2026-01", type="income", cat="salary")
        m = materialize(tpl, "2026-01")
        self.assertEqual(m["type"], "income")
        self.assertEqual(m["category"], "salary")

    def test_bad_period_rejected(self):
        with self.assertRaises(ValidationError):
            materialize(_tpl(), "2026-13")


class RecurringStateTests(unittest.TestCase):
    def test_empty_from_none(self):
        state = RecurringState.from_dict(None)
        self.assertEqual(state.next_template_id, 1)
        self.assertEqual(state.templates, [])
        self.assertEqual(state.applied, {})

    def test_next_template_id_floor_above_max_id(self):
        # 存盘 next_template_id 落后于现存模板 -> 用安全下界重算（max id + 1）。
        data = {
            "next_template_id": 1,
            "templates": [_tpl(anchor="2026-01").to_dict()],
            "applied": {},
        }
        # 让模板 id=5 以验证下界。
        data["templates"][0]["id"] = 5
        state = RecurringState.from_dict(data)
        self.assertEqual(state.next_template_id, 6)

    def test_roundtrip(self):
        state = RecurringState(
            next_template_id=3,
            templates=[_tpl(anchor="2026-01")],
            applied={"1": ["2026-01"]},
        )
        restored = RecurringState.from_dict(state.to_dict())
        self.assertEqual(restored.next_template_id, 3)
        self.assertEqual(restored.applied, {"1": ["2026-01"]})
        self.assertEqual(len(restored.templates), 1)

    def test_bad_templates_structure_raises(self):
        with self.assertRaises(ValidationError):
            RecurringState.from_dict({"templates": "not-a-list"})


if __name__ == "__main__":
    unittest.main()
