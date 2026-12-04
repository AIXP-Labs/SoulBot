"""cli 层单元测试 —— 进程内驱动 main(argv)，覆盖退出码 0/1/2。

用 io.StringIO 注入 out/err/in_stream，不 fork 子进程；用 tempfile 隔离账本。
"""

import io
import os
import tempfile
import unittest

from flashcards.cli import main


class CliTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self._tmp.name, "cards.json")

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, args, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        in_stream = io.StringIO(stdin)
        base = ["--data-file", self.data, "--today", "2026-07-09"]
        code = main(base + args, out=out, err=err, in_stream=in_stream)
        return code, out.getvalue(), err.getvalue()


class ExitCodeZeroTests(CliTestBase):
    def test_new_deck_and_add_and_decks(self):
        code, out, err = self.run_cli(["new-deck", "d"])
        self.assertEqual(code, 0)
        self.assertIn("已创建卡组", out)
        code, out, _ = self.run_cli(
            ["add", "d", "--front", "问题?", "--back", "答案"])
        self.assertEqual(code, 0)
        self.assertIn("#1", out)
        code, out, _ = self.run_cli(["decks"])
        self.assertEqual(code, 0)
        self.assertIn("d", out)

    def test_grade_success(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q", "--back", "A"])
        code, out, err = self.run_cli(["grade", "d", "1", "5"])
        self.assertEqual(code, 0)
        self.assertIn("下次复习", out)
        self.assertEqual(err, "")

    def test_stats_global_and_deck(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q", "--back", "A"])
        code, out, _ = self.run_cli(["stats"])
        self.assertEqual(code, 0)
        self.assertIn("今日到期", out)
        self.assertIn("连续学习天数", out)
        code, out, _ = self.run_cli(["stats", "d"])
        self.assertEqual(code, 0)
        self.assertIn("掌握度分布", out)

    def test_delete_then_add_no_reuse_end_to_end(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q1", "--back", "A1"])   # id 1
        self.run_cli(["add", "d", "--front", "Q2", "--back", "A2"])   # id 2
        code, out, _ = self.run_cli(["delete", "d", "2"])
        self.assertEqual(code, 0)
        self.assertIn("已删除卡片 #2", out)
        code, out, _ = self.run_cli(["add", "d", "--front", "Q3", "--back", "A3"])
        self.assertEqual(code, 0)
        self.assertIn("#3", out)   # 不复用 id 2

    def test_review_interactive_grades(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q1", "--back", "A1"])
        self.run_cli(["add", "d", "--front", "Q2", "--back", "A2"])
        # 两张到期卡，分别打 5 和 3。
        code, out, err = self.run_cli(["review", "d"], stdin="5\n3\n")
        self.assertEqual(code, 0)
        self.assertIn("本次复习了 2 张", out)
        self.assertEqual(err, "")

    def test_review_no_due(self):
        self.run_cli(["new-deck", "d"])
        # 空卡组，没有到期卡。
        code, out, _ = self.run_cli(["review", "d"])
        self.assertEqual(code, 0)
        self.assertIn("没有到期卡片", out)


class ExitCodeOneTests(CliTestBase):
    def test_add_to_missing_deck(self):
        code, _, err = self.run_cli(["add", "nope", "--front", "Q", "--back", "A"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_empty_front_rejected(self):
        self.run_cli(["new-deck", "d"])
        code, _, err = self.run_cli(["add", "d", "--front", "   ", "--back", "A"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_grade_quality_out_of_range(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q", "--back", "A"])
        code, _, err = self.run_cli(["grade", "d", "1", "6"])
        self.assertEqual(code, 1)
        self.assertIn("error:", err)

    def test_grade_unknown_card(self):
        self.run_cli(["new-deck", "d"])
        code, _, err = self.run_cli(["grade", "d", "99", "5"])
        self.assertEqual(code, 1)

    def test_delete_unknown_card(self):
        self.run_cli(["new-deck", "d"])
        code, _, err = self.run_cli(["delete", "d", "99"])
        self.assertEqual(code, 1)

    def test_stats_missing_deck(self):
        code, _, err = self.run_cli(["stats", "nope"])
        self.assertEqual(code, 1)

    def test_bad_today_date(self):
        out, err = io.StringIO(), io.StringIO()
        code = main(
            ["--data-file", self.data, "--today", "2026-02-30", "decks"],
            out=out, err=err, in_stream=io.StringIO(),
        )
        self.assertEqual(code, 1)

    def test_review_bad_quality_input(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q", "--back", "A"])
        code, _, err = self.run_cli(["review", "d"], stdin="9\n")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


class ExitCodeTwoTests(CliTestBase):
    def test_no_subcommand(self):
        out, err = io.StringIO(), io.StringIO()
        code = main([], out=out, err=err, in_stream=io.StringIO())
        self.assertEqual(code, 2)
        self.assertIn("error:", err.getvalue())

    def test_unknown_subcommand(self):
        code, _, _ = self.run_cli(["frobnicate"])
        self.assertEqual(code, 2)

    def test_missing_required_option(self):
        self.run_cli(["new-deck", "d"])
        code, _, _ = self.run_cli(["add", "d", "--front", "Q"])  # 缺 --back
        self.assertEqual(code, 2)

    def test_non_integer_card_id(self):
        self.run_cli(["new-deck", "d"])
        code, _, _ = self.run_cli(["delete", "d", "abc"])
        self.assertEqual(code, 2)

    def test_grade_non_integer_quality(self):
        self.run_cli(["new-deck", "d"])
        self.run_cli(["add", "d", "--front", "Q", "--back", "A"])
        code, _, _ = self.run_cli(["grade", "d", "1", "notanumber"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
