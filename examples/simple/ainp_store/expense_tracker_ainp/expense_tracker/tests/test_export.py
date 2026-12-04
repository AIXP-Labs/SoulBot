"""export 层单元测试：过滤组合矩阵 + CSV/JSON 序列化与金额精度红线（A2）。

export 复用 stats.filter_transactions 做过滤（不重复实现），CSV 的 amount 为 2 位小数
字符串、JSON 的 amount 为整数分（无损）。序列化核心是纯函数（返回字符串），只有
write_export 落盘——用 tempfile 隔离真实磁盘。
"""

import csv
import io
import json
import os
import tempfile
import unittest

from expense_tracker import export
from expense_tracker.model import TYPE_EXPENSE, TYPE_INCOME, Transaction


def _fixture():
    return [
        Transaction(1, TYPE_INCOME, 500000, "salary", "2026-06-01"),
        Transaction(2, TYPE_EXPENSE, 120000, "housing", "2026-06-03"),
        Transaction(3, TYPE_EXPENSE, 3500, "food", "2026-06-05", "午饭"),
        Transaction(4, TYPE_EXPENSE, 2500, "Food", "2026-07-02"),
        Transaction(5, TYPE_INCOME, 10000, "other_income", "2026-07-04"),
        Transaction(6, TYPE_EXPENSE, 8000, "transport", "2026-07-06"),
    ]


def _parse_csv_ids(text):
    reader = csv.DictReader(io.StringIO(text))
    return [int(row["id"]) for row in reader]


class FilterCombinationMatrixTests(unittest.TestCase):
    """过滤组合矩阵：month/category/type 的各种单一与组合，以及空/全量。"""

    def _json_ids(self, **kw):
        records = json.loads(export.export_json(_fixture(), **kw))
        return [r["id"] for r in records]

    def test_no_filter_returns_all(self):
        self.assertEqual(sorted(self._json_ids()), [1, 2, 3, 4, 5, 6])

    def test_month_only(self):
        self.assertEqual(sorted(self._json_ids(month="2026-07")), [4, 5, 6])

    def test_category_only_case_insensitive(self):
        # RF-1：'food' 命中 id=3(food) 与 id=4(Food)。
        self.assertEqual(sorted(self._json_ids(category="food")), [3, 4])

    def test_type_only(self):
        self.assertEqual(sorted(self._json_ids(type=TYPE_INCOME)), [1, 5])

    def test_month_and_category(self):
        self.assertEqual(sorted(self._json_ids(month="2026-06", category="food")), [3])

    def test_month_and_type(self):
        self.assertEqual(
            sorted(self._json_ids(month="2026-07", type=TYPE_EXPENSE)), [4, 6]
        )

    def test_category_and_type(self):
        self.assertEqual(
            sorted(self._json_ids(category="food", type=TYPE_EXPENSE)), [3, 4]
        )

    def test_all_three_filters(self):
        self.assertEqual(
            sorted(
                self._json_ids(
                    month="2026-07", category="food", type=TYPE_EXPENSE
                )
            ),
            [4],
        )

    def test_empty_result(self):
        self.assertEqual(self._json_ids(category="nonexistent"), [])


class CsvSerializationTests(unittest.TestCase):
    def test_csv_header_and_deterministic_order(self):
        text = export.export_csv(_fixture())
        lines = text.splitlines()
        self.assertEqual(lines[0], "id,date,type,amount,category,note")
        # 行顺序按 (date, id) 确定性排序。
        ids = _parse_csv_ids(text)
        self.assertEqual(ids, [1, 2, 3, 4, 5, 6])

    def test_csv_amount_is_two_decimal_string_not_float(self):
        text = export.export_csv([_fixture()[2]])  # id=3, 3500 分
        reader = csv.DictReader(io.StringIO(text))
        row = next(reader)
        self.assertEqual(row["amount"], "35.00")  # 2 位小数字符串，非 float。

    def test_csv_amount_precision_edge(self):
        text = export.export_csv(
            [Transaction(1, TYPE_EXPENSE, 7, "food", "2026-07-01")]
        )
        reader = csv.DictReader(io.StringIO(text))
        self.assertEqual(next(reader)["amount"], "0.07")

    def test_csv_empty_has_only_header(self):
        text = export.export_csv(_fixture(), category="nonexistent")
        self.assertEqual(text.strip(), "id,date,type,amount,category,note")

    def test_csv_special_chars_roundtrip_byte_for_byte(self):
        """Q1（测试加固）：含逗号/引号/换行/Unicode 的字段经 csv.writer 导出后，
        再由 csv.DictReader 解析必须逐字节还原（RFC 4180 引号转义），amount 仍是
        2 位小数字符串（非 float）。"""
        # 每个字段各自塞入一个 CSV 结构敏感字符 + Unicode，压测转义正确性。
        note = 'a,b "quoted" \n换行 café ☕'  # 逗号 + 双引号 + 换行 + Unicode
        category = 'Home, "Sweet"\nHome 家'   # 分类里也有逗号/引号/换行/Unicode
        txn = Transaction(
            id=42,
            type=TYPE_EXPENSE,
            amount_cents=123456,  # -> "1234.56"
            category=category,
            date="2026-06-15",
            note=note,
        )
        text = export.export_csv([txn])
        # 用 csv.DictReader 解析（默认方言与 csv.writer 对称）——含换行的字段应
        # 被引号包裹并作为单条记录读回，不被误拆成多行。
        reader = csv.DictReader(io.StringIO(text))
        rows = list(reader)
        self.assertEqual(len(rows), 1)  # 内嵌换行不得把一条记录拆成多条。
        row = rows[0]
        # 每个字段逐字节还原（含逗号/引号/换行/Unicode）。
        self.assertEqual(row["id"], "42")
        self.assertEqual(row["date"], "2026-06-15")
        self.assertEqual(row["type"], TYPE_EXPENSE)
        self.assertEqual(row["category"], category)
        self.assertEqual(row["note"], note)
        # amount 仍是 2 位小数字符串，绝非 float 展示。
        self.assertEqual(row["amount"], "1234.56")


class JsonSerializationTests(unittest.TestCase):
    def test_json_amount_is_integer_cents(self):
        records = json.loads(export.export_json([_fixture()[2]]))  # id=3, 3500 分
        self.assertEqual(len(records), 1)
        amount = records[0]["amount"]
        self.assertIsInstance(amount, int)  # 整数分，无损保留精度。
        self.assertEqual(amount, 3500)

    def test_json_deterministic_order(self):
        records = json.loads(export.export_json(_fixture()))
        self.assertEqual([r["id"] for r in records], [1, 2, 3, 4, 5, 6])

    def test_json_roundtrips_to_equivalent_records(self):
        # JSON 导出可精确重建为等价交易（金额无损：整数分 -> Transaction.amount_cents）。
        records = json.loads(export.export_json(_fixture()))
        rebuilt = [
            Transaction(
                id=r["id"],
                type=r["type"],
                amount_cents=r["amount"],
                category=r["category"],
                date=r["date"],
                note=r["note"],
            )
            for r in records
        ]
        self.assertEqual(
            {t.id: t.amount_cents for t in rebuilt},
            {t.id: t.amount_cents for t in _fixture()},
        )

    def test_json_has_all_columns(self):
        records = json.loads(export.export_json([_fixture()[0]]))
        self.assertEqual(
            set(records[0].keys()),
            {"id", "date", "type", "amount", "category", "note"},
        )


class WriteExportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_write_export_creates_file_atomically(self):
        path = os.path.join(self.dir, "out.csv")
        text = export.export_csv(_fixture())
        export.write_export(text, path)
        with open(path, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), text)
        # 原子写不留临时文件。
        leftovers = [
            n for n in os.listdir(self.dir)
            if n.startswith(".export-") and n.endswith(".tmp")
        ]
        self.assertEqual(leftovers, [])

    def test_write_export_json_roundtrip(self):
        path = os.path.join(self.dir, "out.json")
        text = export.export_json(_fixture(), type=TYPE_EXPENSE)
        export.write_export(text, path)
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertTrue(all(r["type"] == TYPE_EXPENSE for r in data))


if __name__ == "__main__":
    unittest.main()
