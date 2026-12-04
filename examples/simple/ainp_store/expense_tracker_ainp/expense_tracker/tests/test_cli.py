"""cli 层单元测试：main(argv) 的三条进程退出路径（0/1/2）。

全部在进程内驱动 main(argv)（stdlib io.StringIO + contextlib.redirect_*，
不 fork 子进程），并用 tempfile 隔离账本文件（不触碰真实主目录）。
"""

import contextlib
import io
import os
import tempfile
import unittest

from expense_tracker.cli import main


class CliTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_file = os.path.join(self._tmp.name, "expenses.json")

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, argv):
        """在进程内运行 main(argv)，捕获退出码 / stdout / stderr。

        argparse 用法错误会抛 SystemExit，这里捕获它并返回其 code，
        以便断言退出码 2。
        """
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(argv)
            except SystemExit as exc:  # argparse 用法错误 -> 退出码 2。
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def base_argv(self, *rest):
        return ["--data-file", self.data_file, *rest]


class ExitCode0Tests(CliTestBase):
    def test_add_success_returns_0(self):
        code, out, err = self.run_cli(
            self.base_argv("add", "expense", "12.34", "food", "--date", "2026-07-09")
        )
        self.assertEqual(code, 0)
        self.assertIn("已记录 #1", out)
        self.assertIn("12.34", out)
        self.assertEqual(err, "")

    def test_list_after_add_returns_0(self):
        self.run_cli(
            self.base_argv("add", "income", "5000", "salary", "--date", "2026-07-01")
        )
        code, out, err = self.run_cli(self.base_argv("list"))
        self.assertEqual(code, 0)
        self.assertIn("+5000.00", out)
        self.assertIn("salary", out)

    def test_report_combined_filter_returns_0(self):
        # B3：report --month --category 组合过滤成功退出 0。
        self.run_cli(
            self.base_argv("add", "expense", "20", "food", "--date", "2026-07-02")
        )
        self.run_cli(
            self.base_argv("add", "expense", "80", "transport", "--date", "2026-07-03")
        )
        code, out, err = self.run_cli(
            self.base_argv("report", "--month", "2026-07", "--category", "food")
        )
        self.assertEqual(code, 0)
        self.assertIn("支出合计: 20.00", out)
        self.assertEqual(err, "")

    def test_categories_returns_0(self):
        code, out, _ = self.run_cli(self.base_argv("categories"))
        self.assertEqual(code, 0)
        self.assertIn("food", out)
        self.assertIn("salary", out)


class ExitCode1Tests(CliTestBase):
    def test_add_non_positive_amount_returns_1(self):
        code, out, err = self.run_cli(
            self.base_argv("add", "expense", "-5", "food")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_add_bad_date_returns_1(self):
        code, out, err = self.run_cli(
            self.base_argv("add", "expense", "10", "food", "--date", "2026-02-30")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_corrupt_data_file_returns_1(self):
        with open(self.data_file, "w", encoding="utf-8") as handle:
            handle.write("{ broken json")
        code, out, err = self.run_cli(self.base_argv("list"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


class ExitCode2Tests(CliTestBase):
    def test_missing_subcommand_returns_2(self):
        code, _, err = self.run_cli(self.base_argv())  # 无子命令。
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_missing_positional_arg_returns_2(self):
        # add 缺 category 位置参数 -> argparse 用法错误退出码 2。
        code, _, err = self.run_cli(self.base_argv("add", "expense", "10"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_invalid_type_choice_returns_2(self):
        # type 只能是 expense/income，非法 choice -> 退出码 2。
        code, _, err = self.run_cli(
            self.base_argv("add", "refund", "10", "food")
        )
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())


class DeleteEditTests(CliTestBase):
    """v1.1.0：delete / edit 子命令的三条退出路径（0/1/2）。"""

    def _seed(self, *args):
        """先 add 一笔并返回其 (code, out)；默认 id=1。"""
        return self.run_cli(
            self.base_argv("add", "expense", "12.34", "food", "--date", "2026-07-01")
        )

    # ---- delete ----------------------------------------------------------
    def test_delete_existing_returns_0(self):
        self._seed()
        code, out, err = self.run_cli(self.base_argv("delete", "1"))
        self.assertEqual(code, 0)
        self.assertIn("已删除 #1", out)
        self.assertEqual(err, "")
        # 删除后 list 应为空。
        _, out2, _ = self.run_cli(self.base_argv("list"))
        self.assertIn("无匹配", out2)

    def test_delete_then_add_does_not_reuse_id(self):
        # CLI 端到端验证单调 id：删掉唯一记录后再 add 得到 id=2，不复用 1。
        self._seed()
        self.run_cli(self.base_argv("delete", "1"))
        code, out, _ = self.run_cli(
            self.base_argv("add", "income", "5000", "salary", "--date", "2026-07-02")
        )
        self.assertEqual(code, 0)
        self.assertIn("已记录 #2", out)

    def test_delete_unknown_id_returns_1(self):
        self._seed()
        code, out, err = self.run_cli(self.base_argv("delete", "999"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_delete_non_integer_id_returns_2(self):
        # id type=int，非整数 -> argparse 用法错误退出码 2。
        code, _, err = self.run_cli(self.base_argv("delete", "abc"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_delete_missing_id_returns_2(self):
        code, _, err = self.run_cli(self.base_argv("delete"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    # ---- edit ------------------------------------------------------------
    def test_edit_amount_and_category_returns_0(self):
        self._seed()
        code, out, err = self.run_cli(
            self.base_argv("edit", "1", "--amount", "50.00", "--category", "transport")
        )
        self.assertEqual(code, 0)
        self.assertIn("已修改 #1", out)
        self.assertIn("50.00", out)
        self.assertIn("transport", out)
        self.assertEqual(err, "")

    def test_edit_date_and_note_returns_0(self):
        self._seed()
        code, out, _ = self.run_cli(
            self.base_argv("edit", "1", "--date", "2026-08-15", "--note", "改过")
        )
        self.assertEqual(code, 0)
        self.assertIn("2026-08-15", out)
        self.assertIn("改过", out)

    def test_edit_non_positive_amount_returns_1(self):
        # 金额精度红线在编辑路径重新强制：非正金额 -> 退出码 1。
        self._seed()
        code, out, err = self.run_cli(
            self.base_argv("edit", "1", "--amount", "-5")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_edit_non_numeric_amount_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(
            self.base_argv("edit", "1", "--amount", "abc")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_edit_bad_date_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(
            self.base_argv("edit", "1", "--date", "2026-02-30")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_edit_unknown_id_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(
            self.base_argv("edit", "999", "--note", "x")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_edit_no_fields_returns_1(self):
        # 至少要给一个可改字段，否则应用级拒绝 -> 退出码 1。
        self._seed()
        code, _, err = self.run_cli(self.base_argv("edit", "1"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_edit_missing_id_returns_2(self):
        code, _, err = self.run_cli(self.base_argv("edit", "--note", "x"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())


class BudgetExportCliTests(CliTestBase):
    """v1.2.0：budget / export 子命令的退出路径（0/1/2）。"""

    def _seed_expense(self, amount, cat="food", day="2026-07-01"):
        return self.run_cli(
            self.base_argv("add", "expense", amount, cat, "--date", day)
        )

    # ---- budget set ------------------------------------------------------
    def test_budget_set_monthly_returns_0(self):
        code, out, err = self.run_cli(
            self.base_argv("budget", "set", "--monthly", "3000")
        )
        self.assertEqual(code, 0)
        self.assertIn("月度总预算上限: 3000.00", out)
        self.assertEqual(err, "")

    def test_budget_set_category_returns_0(self):
        code, out, _ = self.run_cli(
            self.base_argv(
                "budget", "set", "--category", "food", "--amount", "500"
            )
        )
        self.assertEqual(code, 0)
        self.assertIn("food", out)
        self.assertIn("500.00", out)

    def test_budget_set_empty_returns_1(self):
        # 空操作（既无 --monthly 也无 --category/--amount）-> 应用级拒绝退出 1。
        code, out, err = self.run_cli(self.base_argv("budget", "set"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_budget_set_negative_returns_1(self):
        code, _, err = self.run_cli(
            self.base_argv("budget", "set", "--monthly", "-5")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    # ---- budget status ---------------------------------------------------
    def test_budget_status_returns_0(self):
        self.run_cli(self.base_argv("budget", "set", "--monthly", "100"))
        self._seed_expense("50", day="2026-07-01")
        code, out, err = self.run_cli(
            self.base_argv("budget", "status", "--month", "2026-07")
        )
        self.assertEqual(code, 0)
        self.assertIn("月度总预算", out)
        self.assertIn("未超", out)
        self.assertEqual(err, "")

    def test_budget_status_missing_subcommand_returns_2(self):
        code, _, err = self.run_cli(self.base_argv("budget"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    # ---- add with overspend (non-blocking warning) -----------------------
    def test_add_with_overspend_warns_but_exits_0(self):
        self.run_cli(self.base_argv("budget", "set", "--monthly", "100"))
        code, out, err = self._seed_expense("150", day="2026-07-01")
        self.assertEqual(code, 0)  # 超支仅告警，仍成功退出 0。
        self.assertIn("已记录", out)
        self.assertIn("warning", err.lower())
        self.assertIn("超支", err)

    def test_budget_preserved_across_adds(self):
        # 端到端：设预算后连续 add，预算不被抹掉（budget status 仍能读到）。
        self.run_cli(self.base_argv("budget", "set", "--monthly", "100"))
        self._seed_expense("30", day="2026-07-01")
        self._seed_expense("30", day="2026-07-02")
        code, out, _ = self.run_cli(
            self.base_argv("budget", "status", "--month", "2026-07")
        )
        self.assertEqual(code, 0)
        self.assertIn("100.00", out)

    # ---- export ----------------------------------------------------------
    def test_export_csv_to_stdout_returns_0(self):
        self._seed_expense("12.34", day="2026-07-01")
        code, out, err = self.run_cli(
            self.base_argv("export", "csv", "--month", "2026-07")
        )
        self.assertEqual(code, 0)
        self.assertIn("id,date,type,amount,category,note", out)
        self.assertIn("12.34", out)  # CSV amount 为 2 位小数。
        self.assertEqual(err, "")

    def test_export_json_to_stdout_returns_0(self):
        self._seed_expense("12.34", day="2026-07-01")
        code, out, _ = self.run_cli(self.base_argv("export", "json"))
        self.assertEqual(code, 0)
        self.assertIn('"amount": 1234', out)  # JSON amount 为整数分。

    def test_export_csv_to_file_returns_0(self):
        self._seed_expense("50", day="2026-07-01")
        out_path = os.path.join(self._tmp.name, "out.csv")
        code, out, err = self.run_cli(
            self.base_argv("export", "csv", "--out", out_path)
        )
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(out_path))
        with open(out_path, "r", encoding="utf-8") as handle:
            self.assertIn("50.00", handle.read())

    def test_export_bad_month_returns_1(self):
        # 非法 --month 过滤值（非 YYYY-MM）-> 应用级拒绝退出 1（不静默返回空集）。
        self._seed_expense("50", day="2026-07-01")
        code, out, err = self.run_cli(
            self.base_argv("export", "csv", "--month", "1")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_export_corrupt_file_returns_1(self):
        with open(self.data_file, "w", encoding="utf-8") as handle:
            handle.write("{ broken json")
        code, _, err = self.run_cli(self.base_argv("export", "csv"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_export_unknown_format_returns_2(self):
        code, _, err = self.run_cli(self.base_argv("export", "xml"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())


class RecurringCliTests(CliTestBase):
    """v1.3.0：recurring add-template/list-templates/remove-template/apply 退出路径 + 幂等。"""

    def _add_template(self, name="房租", type="expense", amount="1000",
                      category="housing", anchor="2026-01"):
        return self.run_cli(
            self.base_argv(
                "recurring", "add-template", "--name", name, "--type", type,
                "--amount", amount, "--category", category, "--anchor", anchor,
            )
        )

    def test_add_template_returns_0(self):
        code, out, err = self._add_template()
        self.assertEqual(code, 0)
        self.assertIn("已新增定期模板 #1", out)
        self.assertIn("房租", out)
        self.assertEqual(err, "")

    def test_list_templates_returns_0(self):
        self._add_template()
        code, out, _ = self.run_cli(self.base_argv("recurring", "list-templates"))
        self.assertEqual(code, 0)
        self.assertIn("#1", out)
        self.assertIn("房租", out)

    def test_list_templates_empty_returns_0(self):
        code, out, _ = self.run_cli(self.base_argv("recurring", "list-templates"))
        self.assertEqual(code, 0)
        self.assertIn("尚无定期模板", out)

    def test_remove_template_returns_0(self):
        self._add_template()
        code, out, _ = self.run_cli(
            self.base_argv("recurring", "remove-template", "1")
        )
        self.assertEqual(code, 0)
        self.assertIn("已删除定期模板 #1", out)

    def test_remove_unknown_template_returns_1(self):
        code, _, err = self.run_cli(
            self.base_argv("recurring", "remove-template", "999")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_remove_template_non_integer_returns_2(self):
        code, _, err = self.run_cli(
            self.base_argv("recurring", "remove-template", "abc")
        )
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_add_template_bad_amount_returns_1(self):
        code, _, err = self._add_template(amount="-5")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_add_template_bad_anchor_returns_1(self):
        code, _, err = self._add_template(anchor="2026-13")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_add_template_missing_required_returns_2(self):
        # 缺 --anchor 必填 -> argparse 退出码 2。
        code, _, err = self.run_cli(
            self.base_argv(
                "recurring", "add-template", "--name", "x", "--type", "expense",
                "--amount", "10", "--category", "food",
            )
        )
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_recurring_missing_subcommand_returns_2(self):
        code, _, err = self.run_cli(self.base_argv("recurring"))
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_apply_posts_due_and_is_idempotent(self):
        # B1：apply 幂等——同月重跑第二次零重复。
        self._add_template(anchor="2026-01")
        code, out, _ = self.run_cli(
            self.base_argv("recurring", "apply", "--month", "2026-03")
        )
        self.assertEqual(code, 0)
        self.assertIn("新入账 3 笔", out)  # 2026-01/02/03。
        # 第二次同月 apply：零重复。
        code2, out2, _ = self.run_cli(
            self.base_argv("recurring", "apply", "--month", "2026-03")
        )
        self.assertEqual(code2, 0)
        self.assertIn("新入账 0 笔", out2)
        # 端到端确认交易总数仍为 3（未翻倍）。
        _, list_out, _ = self.run_cli(self.base_argv("list"))
        self.assertEqual(list_out.count("housing"), 3)

    def test_apply_routes_through_add_amount_precise(self):
        # 定期入账金额经唯一记账金额路径，精度正确、id 单调。
        self._add_template(amount="12.34", category="food", anchor="2026-05")
        self.run_cli(self.base_argv("recurring", "apply", "--month", "2026-05"))
        _, out, _ = self.run_cli(self.base_argv("list"))
        self.assertIn("-12.34", out)
        self.assertIn("#1", out)

    def test_apply_bad_month_returns_1(self):
        self._add_template()
        code, _, err = self.run_cli(
            self.base_argv("recurring", "apply", "--month", "1")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


class CategoriesCliTests(CliTestBase):
    """v1.3.0：categories list/add/rename/disable/enable/remove + 裸别名 + B6/G2。"""

    def test_bare_categories_is_list_alias(self):
        # 向后兼容：裸 categories == list，仍打印内置基线。
        code, out, _ = self.run_cli(self.base_argv("categories"))
        self.assertEqual(code, 0)
        self.assertIn("food", out)
        self.assertIn("salary", out)

    def test_categories_list_returns_0(self):
        code, out, _ = self.run_cli(self.base_argv("categories", "list"))
        self.assertEqual(code, 0)
        self.assertIn("内置", out)

    def test_categories_add_and_list(self):
        code, out, _ = self.run_cli(
            self.base_argv("categories", "add", "健身")
        )
        self.assertEqual(code, 0)
        self.assertIn("已新增自定义分类", out)
        _, list_out, _ = self.run_cli(self.base_argv("categories", "list"))
        self.assertIn("健身", list_out)

    def test_categories_add_duplicate_returns_1(self):
        code, _, err = self.run_cli(self.base_argv("categories", "add", "food"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_categories_remove_builtin_returns_1(self):
        # B5：内置不可删除，只可 disable。
        code, _, err = self.run_cli(self.base_argv("categories", "remove", "food"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_categories_remove_custom_returns_0(self):
        self.run_cli(self.base_argv("categories", "add", "gym"))
        code, out, _ = self.run_cli(self.base_argv("categories", "remove", "gym"))
        self.assertEqual(code, 0)
        self.assertIn("已删除自定义分类", out)

    def test_categories_disable_enable_returns_0(self):
        code, out, _ = self.run_cli(self.base_argv("categories", "disable", "food"))
        self.assertEqual(code, 0)
        self.assertIn("已停用", out)
        code2, out2, _ = self.run_cli(self.base_argv("categories", "enable", "food"))
        self.assertEqual(code2, 0)
        self.assertIn("已启用", out2)

    def test_categories_disable_unknown_returns_1(self):
        code, _, err = self.run_cli(
            self.base_argv("categories", "disable", "nonexistent_xyz")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_categories_rename_rewrites_history(self):
        # B4：改名后 report/list 显示新名，历史被重写。
        self.run_cli(
            self.base_argv("add", "expense", "20", "food", "--date", "2026-07-01")
        )
        code, out, _ = self.run_cli(
            self.base_argv("categories", "rename", "food", "餐饮")
        )
        self.assertEqual(code, 0)
        self.assertIn("重写 1 笔", out)
        _, list_out, _ = self.run_cli(self.base_argv("list"))
        self.assertIn("餐饮", list_out)
        self.assertNotIn("food ", list_out)

    def test_categories_rename_collision_returns_1(self):
        self.run_cli(self.base_argv("categories", "add", "gym"))
        code, _, err = self.run_cli(
            self.base_argv("categories", "rename", "gym", "food")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_add_txn_with_disabled_category_returns_1(self):
        # B6：停用分类拦截新交易（退出码 1），历史保留。
        self.run_cli(
            self.base_argv("add", "expense", "10", "food", "--date", "2026-07-01")
        )
        self.run_cli(self.base_argv("categories", "disable", "food"))
        code, out, err = self.run_cli(
            self.base_argv("add", "expense", "20", "food", "--date", "2026-07-02")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertIn("已停用", err)
        self.assertEqual(out, "")
        # 历史第一笔仍在。
        _, list_out, _ = self.run_cli(self.base_argv("list"))
        self.assertIn("#1", list_out)

    def test_recurring_apply_not_blocked_by_disabled_category(self):
        # G2：定期 apply 不受 B6 停用分类拦截（模板预授权）。
        self.run_cli(
            self.base_argv(
                "recurring", "add-template", "--name", "午餐", "--type", "expense",
                "--amount", "30", "--category", "food", "--anchor", "2026-05",
            )
        )
        self.run_cli(self.base_argv("categories", "disable", "food"))
        code, out, _ = self.run_cli(
            self.base_argv("recurring", "apply", "--month", "2026-05")
        )
        self.assertEqual(code, 0)  # 停用不拦截定期结算。
        self.assertIn("新入账 1 笔", out)


class SearchCliTests(CliTestBase):
    """v1.4.0（B1）：search 子命令 + list 组合搜索标志的退出路径与叠加语义。"""

    def _seed(self):
        self.run_cli(
            self.base_argv(
                "add", "expense", "120.00", "housing", "--date", "2026-06-03",
                "--note", "monthly rent",
            )
        )
        self.run_cli(
            self.base_argv(
                "add", "expense", "35.00", "food", "--date", "2026-06-05", "--note", "午饭"
            )
        )
        self.run_cli(
            self.base_argv("add", "expense", "25.00", "fast food", "--date", "2026-07-02")
        )
        self.run_cli(
            self.base_argv("add", "income", "100.00", "other_income", "--date", "2026-07-04")
        )
        self.run_cli(
            self.base_argv("add", "expense", "80.00", "transport", "--date", "2026-07-06")
        )

    def test_search_by_note_returns_0(self):
        self._seed()
        code, out, err = self.run_cli(self.base_argv("search", "--note", "rent"))
        self.assertEqual(code, 0)
        self.assertIn("housing", out)
        self.assertNotIn("transport", out)
        self.assertEqual(err, "")

    def test_search_by_category_contains_substring(self):
        self._seed()
        # 子串 'food' 命中 food 与 fast food 两笔。
        code, out, _ = self.run_cli(
            self.base_argv("search", "--category-contains", "food")
        )
        self.assertEqual(code, 0)
        self.assertIn("food", out)
        self.assertIn("fast food", out)

    def test_search_amount_range_returns_0(self):
        self._seed()
        code, out, _ = self.run_cli(
            self.base_argv("search", "--amount-min", "30", "--amount-max", "90")
        )
        self.assertEqual(code, 0)
        self.assertIn("35.00", out)
        self.assertIn("80.00", out)
        self.assertNotIn("120.00", out)

    def test_search_date_range_returns_0(self):
        self._seed()
        code, out, _ = self.run_cli(
            self.base_argv("search", "--from", "2026-07-01", "--to", "2026-07-31")
        )
        self.assertEqual(code, 0)
        self.assertIn("2026-07-02", out)
        self.assertNotIn("2026-06", out)

    def test_search_stacked_filters_and(self):
        self._seed()
        # 2026-06 月 + 支出 + category 子串 food -> 只有 #2 food 35.00。
        code, out, _ = self.run_cli(
            self.base_argv(
                "search", "--month", "2026-06", "--type", "expense",
                "--category-contains", "food",
            )
        )
        self.assertEqual(code, 0)
        self.assertIn("35.00", out)
        self.assertNotIn("120.00", out)
        self.assertNotIn("transport", out)

    def test_list_with_search_flags_backward_compatible(self):
        self._seed()
        # list 也接受新标志（B1）；不给时行为不变。
        code, out, _ = self.run_cli(self.base_argv("list", "--note", "rent"))
        self.assertEqual(code, 0)
        self.assertIn("housing", out)
        self.assertNotIn("transport", out)

    def test_search_bad_amount_returns_1(self):
        self._seed()
        # 非正/非数值金额边界 -> 应用级拒绝退出 1（不静默空集）。
        code, out, err = self.run_cli(
            self.base_argv("search", "--amount-min", "-5")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertEqual(out, "")

    def test_search_bad_amount_range_returns_1(self):
        self._seed()
        # 下界 > 上界 -> 退出 1（不静默返回空集误导）。
        code, _, err = self.run_cli(
            self.base_argv("search", "--amount-min", "90", "--amount-max", "30")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_search_bad_date_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(
            self.base_argv("search", "--from", "2026-02-30")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_search_bad_date_range_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(
            self.base_argv("search", "--from", "2026-07-31", "--to", "2026-07-01")
        )
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_search_empty_result_returns_0(self):
        self._seed()
        code, out, _ = self.run_cli(self.base_argv("search", "--note", "nonexistent_xyz"))
        self.assertEqual(code, 0)
        self.assertIn("无匹配", out)

    # --- FB-USER-001（v1.7.0）：search 结果末尾合计行（收入/支出/净额，整数分）。 ---

    def test_search_shows_totals_line(self):
        # 2026-07: 支出 25(fast food)+80(transport)=105.00、收入 100.00、净额 -5.00。
        self._seed()
        code, out, err = self.run_cli(
            self.base_argv("search", "--from", "2026-07-01", "--to", "2026-07-31")
        )
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("收入合计: 100.00", out)
        self.assertIn("支出合计: 105.00", out)
        self.assertIn("收支净额: -5.00", out)

    def test_search_totals_use_integer_cents_precision(self):
        # 金额精度红线：合计口径与 report/monthly 一致（整数分聚合，展示 2 位小数）。
        self._seed()
        # 全量 search（无过滤）：支出 120+35+25+80=260.00、收入 100.00、净额 -160.00。
        code, out, _ = self.run_cli(self.base_argv("search"))
        self.assertEqual(code, 0)
        self.assertIn("收入合计: 100.00", out)
        self.assertIn("支出合计: 260.00", out)
        self.assertIn("收支净额: -160.00", out)

    def test_search_empty_result_has_no_totals(self):
        # 空集：只打印占位提示，不打印合计行（避免对零匹配展示合计）。
        self._seed()
        code, out, _ = self.run_cli(
            self.base_argv("search", "--note", "nonexistent_xyz")
        )
        self.assertEqual(code, 0)
        self.assertIn("无匹配", out)
        self.assertNotIn("收入合计", out)
        self.assertNotIn("收支净额", out)

    def test_list_has_no_totals_line(self):
        # 红线：合计只加在 search，`list` 输出保持不变（不含合计行）。
        self._seed()
        code, out, _ = self.run_cli(self.base_argv("list"))
        self.assertEqual(code, 0)
        self.assertNotIn("收入合计", out)
        self.assertNotIn("支出合计", out)
        self.assertNotIn("收支净额", out)


class VersionFlagCliTests(CliTestBase):
    """A1-opt1 + B1（v1.7.0）：`--version` 全局标志 + 版本号单源漂移守卫。"""

    def test_version_flag_exits_0_without_subcommand(self):
        # argparse action=version 在解析期即退出（先于 required 子命令校验）——
        # 故 `--version` 无需子命令即可工作，退出码 0。
        code, out, err = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        # Python 3.4+ 的 version action 打印到 stdout。
        self.assertIn("expense_tracker", out)
        self.assertEqual(err, "")

    def test_version_flag_matches_package_version_single_source(self):
        # 单源漂移守卫（B1）：CLI 打印的版本号必须**动态**等于 expense_tracker.__version__，
        # 而非硬编码字面量副本。若将来有人在 cli.py 里硬编码一个漂移的版本串，本断言即失败。
        import expense_tracker

        code, out, _ = self.run_cli(["--version"])
        self.assertEqual(code, 0)
        self.assertEqual(
            out.strip(), f"expense_tracker {expense_tracker.__version__}"
        )


class MonthlyCliTests(CliTestBase):
    """v1.4.0（B2）：monthly 月度报表子命令——收支结余 + 环比/同比 + 分类支出排行。"""

    def _seed(self):
        # 去年同月支出 60.00。
        self.run_cli(
            self.base_argv("add", "expense", "60.00", "food", "--date", "2025-07-10")
        )
        # 上月：支出 1235.00、收入 5000.00。
        self.run_cli(
            self.base_argv("add", "income", "5000.00", "salary", "--date", "2026-06-01")
        )
        self.run_cli(
            self.base_argv("add", "expense", "1200.00", "housing", "--date", "2026-06-03")
        )
        self.run_cli(
            self.base_argv("add", "expense", "35.00", "food", "--date", "2026-06-05")
        )
        # 当期 2026-07：支出 105.00、收入 100.00。
        self.run_cli(
            self.base_argv("add", "expense", "25.00", "food", "--date", "2026-07-02")
        )
        self.run_cli(
            self.base_argv("add", "income", "100.00", "other_income", "--date", "2026-07-04")
        )
        self.run_cli(
            self.base_argv("add", "expense", "80.00", "transport", "--date", "2026-07-06")
        )

    def test_monthly_returns_0_with_summary(self):
        self._seed()
        code, out, err = self.run_cli(self.base_argv("monthly", "--month", "2026-07"))
        self.assertEqual(code, 0)
        self.assertIn("月度报表（2026-07）", out)
        self.assertIn("收入合计: 100.00", out)
        self.assertIn("支出合计: 105.00", out)
        self.assertIn("收支结余: -5.00", out)
        self.assertEqual(err, "")

    def test_monthly_shows_mom_and_yoy(self):
        self._seed()
        _, out, _ = self.run_cli(self.base_argv("monthly", "--month", "2026-07"))
        self.assertIn("环比 MoM（对照 2026-06）", out)
        self.assertIn("同比 YoY（对照 2025-07）", out)
        # 同比支出 105 vs 60 -> +75.00%。
        self.assertIn("75.00%", out)

    def test_monthly_shows_category_ranking(self):
        self._seed()
        _, out, _ = self.run_cli(self.base_argv("monthly", "--month", "2026-07"))
        self.assertIn("分类支出排行", out)
        self.assertIn("1. transport: 80.00", out)
        self.assertIn("2. food: 25.00", out)

    def test_monthly_new_baseline_shown_when_base_zero(self):
        self._seed()
        _, out, _ = self.run_cli(self.base_argv("monthly", "--month", "2026-07"))
        # 上月无收入以外——去年同月无收入 -> 新基线提示。
        self.assertIn("新基线", out)

    def test_monthly_empty_month_returns_0(self):
        self._seed()
        code, out, _ = self.run_cli(self.base_argv("monthly", "--month", "2030-01"))
        self.assertEqual(code, 0)
        self.assertIn("收入合计: 0.00", out)
        self.assertIn("本月无支出", out)

    def test_monthly_bad_month_returns_1(self):
        self._seed()
        code, _, err = self.run_cli(self.base_argv("monthly", "--month", "2026-13"))
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_monthly_default_month_returns_0(self):
        # 不给 --month 默认当前月，无数据也应正常退出 0。
        code, out, _ = self.run_cli(self.base_argv("monthly"))
        self.assertEqual(code, 0)
        self.assertIn("月度报表", out)


if __name__ == "__main__":
    unittest.main()
