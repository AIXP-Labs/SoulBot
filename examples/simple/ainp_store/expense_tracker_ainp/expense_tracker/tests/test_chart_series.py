"""图表数据序列单元测试（v1.6.0，B2）：stats.monthly_series / category_series +
export.*_series_csv/json（整数分）+ CLI chart 子命令。

序列构造器是纯函数（复用 by_month()/by_category()），序列化保留**整数分**原始精度（不转展示
字符串）。CLI chart 复用 export.write_export 原子写落盘。用 tempfile 隔离真实磁盘。
"""

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest

from expense_tracker import export, stats
from expense_tracker.cli import main
from expense_tracker.model import TYPE_EXPENSE, Transaction
from expense_tracker.storage import Storage


def _txn(id, type, amount_cents, category, date):
    return Transaction(id, type, amount_cents, category, date)


SAMPLE = [
    _txn(1, "income", 500000, "salary", "2026-01-10"),
    _txn(2, "expense", 100000, "food", "2026-01-15"),
    _txn(3, "expense", 200000, "transport", "2026-02-05"),
    _txn(4, "expense", 50000, "food", "2026-02-20"),
]


class MonthlySeriesTests(unittest.TestCase):
    def test_ordered_by_month_with_integer_cents(self):
        series = stats.monthly_series(SAMPLE)
        self.assertEqual([r["month"] for r in series], ["2026-01", "2026-02"])
        jan = series[0]
        self.assertEqual(jan["income"], 500000)
        self.assertEqual(jan["expense"], 100000)
        self.assertEqual(jan["net"], 400000)
        feb = series[1]
        self.assertEqual(feb["income"], 0)
        self.assertEqual(feb["expense"], 250000)
        self.assertEqual(feb["net"], -250000)
        for row in series:
            for key in ("income", "expense", "net"):
                self.assertIsInstance(row[key], int)  # 整数分，绝不 float。

    def test_empty(self):
        self.assertEqual(stats.monthly_series([]), [])


class CategorySeriesTests(unittest.TestCase):
    def test_expense_series_amount_desc_integer_cents(self):
        series = stats.category_series(SAMPLE, TYPE_EXPENSE)
        # food 100000+50000=150000, transport 200000 -> 降序 transport, food。
        self.assertEqual([r["category"] for r in series], ["transport", "food"])
        self.assertEqual([r["amount_cents"] for r in series], [200000, 150000])
        for row in series:
            self.assertIsInstance(row["amount_cents"], int)


class ExportSeriesSerializationTests(unittest.TestCase):
    def test_monthly_json_preserves_integer_cents(self):
        series = stats.monthly_series(SAMPLE)
        parsed = json.loads(export.monthly_series_json(series))
        self.assertEqual(parsed[0]["income"], 500000)
        self.assertIsInstance(parsed[0]["income"], int)  # JSON 整数，非浮点。

    def test_monthly_csv_header_and_rows(self):
        series = stats.monthly_series(SAMPLE)
        text = export.monthly_series_csv(series)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["month", "income", "expense", "net"])
        self.assertEqual(rows[1], ["2026-01", "500000", "100000", "400000"])

    def test_category_json_and_csv_integer_cents(self):
        series = stats.category_series(SAMPLE, TYPE_EXPENSE)
        parsed = json.loads(export.category_series_json(series))
        self.assertEqual(parsed[0], {"category": "transport", "amount_cents": 200000})
        text = export.category_series_csv(series)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], ["category", "amount_cents"])
        self.assertEqual(rows[1], ["transport", "200000"])


class ChartCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_file = os.path.join(self._tmp.name, "expenses.json")
        # 预置样本交易到账本。
        store = Storage(self.data_file)
        for t in SAMPLE:
            store.add(Transaction(0, t.type, t.amount_cents, t.category, t.date))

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

    def test_chart_monthly_json_stdout_integer_cents(self):
        code, out, err = self.run_cli("chart", "monthly", "--format", "json")
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed[0]["month"], "2026-01")
        self.assertEqual(parsed[0]["income"], 500000)
        self.assertIsInstance(parsed[0]["income"], int)

    def test_chart_category_expense_csv_out_file(self):
        out_path = os.path.join(self._tmp.name, "cat.csv")
        code, out, err = self.run_cli(
            "chart", "category", "--type", "expense", "--format", "csv", "--out", out_path
        )
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(out_path))
        with open(out_path, "r", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual(rows[0], ["category", "amount_cents"])
        self.assertEqual(rows[1], ["transport", "200000"])

    def test_chart_bad_mode_exit_2(self):
        # 未知 chart 子命令 -> argparse 用法错误 -> 退出码 2。
        code, out, err = self.run_cli("chart", "bogus")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
