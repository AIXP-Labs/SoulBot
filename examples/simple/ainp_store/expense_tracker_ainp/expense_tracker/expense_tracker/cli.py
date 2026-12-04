"""命令行层（cli）。

职责：解析命令行、调度 storage/stats/model，把结果打印给用户。
依赖方向：cli -> stats -> storage -> model（最外层，依赖全部内层）。

进程退出码约定（RF-6）：
    0 = 成功
    1 = 应用级拒绝（ValidationError：金额非正、日期非法、未知类型/分类为空、
        账本文件损坏等），错误信息写入 stderr。
    2 = 命令行用法错误（argparse 自身的用法错误，如缺参数、非数值 --参数），
        由 argparse 抛 SystemExit(2)，用法信息写入 stderr。

完全离线：只用标准库 argparse / sys / datetime，无任何网络访问。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date
from typing import Optional, Sequence

from . import __version__, export, stats
from .budget import build_budget, check_overspend
from .category import (
    add_custom,
    disable,
    enable,
    remove_custom,
)
from .ledger import LedgerRegistry
from .model import (
    TYPE_EXPENSE,
    TYPE_INCOME,
    ValidationError,
    build_transaction,
    cents_to_display,
    normalize_category,
    parse_amount_to_cents,
    validate_category,
    validate_date,
)
from .recurring import build_recurring_template, due_periods, upcoming
from .storage import (
    DEFAULT_DATA_FILENAME,
    Storage,
    default_store_dir,
)

PROG = "expense_tracker"


def _build_parser() -> argparse.ArgumentParser:
    """构建 argparse 解析器。

    子命令：add / list / report / categories / delete / edit（v1.1.0）
    + budget / export（v1.2.0）+ recurring（v1.3.0）+ search / monthly（v1.4.0）。
    categories 于 v1.3.0 重构为 list/add/rename/disable/enable/remove（裸 categories 仍为
    list 别名，向后兼容）。v1.4.0：list 新增组合搜索过滤标志（--note/--category-contains/
    --amount-min/--amount-max/--from/--to），并新增等价的 search 子命令（B1）；新增 monthly
    月度报表子命令（收支结余 + 环比/同比 + 分类支出排行，B2）。
    """
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="离线命令行记账工具：记录支出/收入，按月份与分类查询汇总。",
    )
    parser.add_argument(
        "--data-file",
        default=None,
        help="账本 JSON 文件路径（默认 ~/.expense_tracker/expenses.json）。",
    )
    # --version 全局标志（v1.7.0，A1-opt1）：打印当前包版本并退出。版本号经
    # `from . import __version__` 单源自 expense_tracker.__init__::__version__，
    # 绝不在此硬编码版本字面量（单源纪律：__init__.py 是唯一版本权威）。
    # argparse 的 _VersionAction 在解析期即写 stdout 并 exit 0——先于下面 required=True
    # 子命令校验触发，故 `expense_tracker --version` 无需子命令即可工作。
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="打印当前包版本并退出（版本号单源自 expense_tracker.__version__，不硬编码）。",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # add 子命令：新增一笔交易。
    add_parser = subparsers.add_parser("add", help="新增一笔支出或收入。")
    add_parser.add_argument(
        "type", choices=[TYPE_EXPENSE, TYPE_INCOME], help="交易类型。"
    )
    add_parser.add_argument("amount", help="金额（正数，如 12.34）。")
    add_parser.add_argument("category", help="分类（如 food / salary）。")
    add_parser.add_argument(
        "--date",
        default=None,
        help="日期 YYYY-MM-DD（默认今天）。",
    )
    add_parser.add_argument("--note", default="", help="备注（可选）。")

    # list 子命令：列出交易（可按 month/category/type 过滤 + v1.4.0 组合搜索过滤）。
    list_parser = subparsers.add_parser("list", help="列出交易明细。")
    list_parser.add_argument("--month", default=None, help="按月份过滤 YYYY-MM。")
    list_parser.add_argument("--category", default=None, help="按分类过滤（精确，归一化后相等）。")
    list_parser.add_argument(
        "--type",
        default=None,
        choices=[TYPE_EXPENSE, TYPE_INCOME],
        help="按类型过滤。",
    )
    # v1.4.0（B1）：组合搜索过滤——与既有 --month/--category/--type 叠加（AND）。
    _add_search_flags(list_parser)

    # search 子命令（v1.4.0，B1）：组合搜索过滤专用子命令。
    # 与 list 共享全部过滤条件（含新增的关键词/金额区间/日期区间），语义完全一致——
    # 提供独立子命令是为了让「检索」意图更显式；list 上也保留同一组标志以向后兼容。
    search_parser = subparsers.add_parser(
        "search", help="按关键词/金额区间/日期区间 + 月份/分类/类型组合检索交易。"
    )
    search_parser.add_argument("--month", default=None, help="按月份过滤 YYYY-MM。")
    search_parser.add_argument("--category", default=None, help="按分类过滤（精确，归一化后相等）。")
    search_parser.add_argument(
        "--type",
        default=None,
        choices=[TYPE_EXPENSE, TYPE_INCOME],
        help="按类型过滤。",
    )
    _add_search_flags(search_parser)

    # report 子命令：汇总统计（B3：month 与 category 可同时给）。
    report_parser = subparsers.add_parser("report", help="按月份/分类汇总统计。")
    report_parser.add_argument("--month", default=None, help="按月份过滤 YYYY-MM。")
    report_parser.add_argument("--category", default=None, help="按分类过滤。")

    # monthly 子命令（v1.4.0，B2）：月度报表——收支结余 + 环比/同比 + 分类支出排行。
    monthly_parser = subparsers.add_parser(
        "monthly", help="月度报表：收支结余 + 环比(MoM)/同比(YoY) + 分类支出排行。"
    )
    monthly_parser.add_argument(
        "--month", default=None, help="目标月份 YYYY-MM（默认当前月）。"
    )

    # categories 子命令（v1.3.0 重构）：分类注册表管理 list/add/rename/disable/enable/
    # remove。裸 `categories`（不带子命令）保留为 list 别名（向后兼容 v1.2.0 行为）。
    categories_parser = subparsers.add_parser(
        "categories",
        help="分类管理：list/add/rename/disable/enable/remove（裸 categories=list）。",
    )
    categories_sub = categories_parser.add_subparsers(dest="categories_command")

    categories_sub.add_parser(
        "list", help="列出全部分类（内置基线 + 自定义，标注 builtin/停用）。"
    )
    cat_add = categories_sub.add_parser("add", help="新增一个自定义分类。")
    cat_add.add_argument("name", help="自定义分类名（非空，<=64 字符）。")
    cat_rename = categories_sub.add_parser(
        "rename", help="分类改名（就地重写所有历史交易与定期模板的该分类）。"
    )
    cat_rename.add_argument("old", help="原分类名。")
    cat_rename.add_argument("new", help="新分类名。")
    cat_disable = categories_sub.add_parser(
        "disable", help="停用一个分类（内置可停用；停用后拦截新交易，历史保留）。"
    )
    cat_disable.add_argument("name", help="要停用的分类名。")
    cat_enable = categories_sub.add_parser("enable", help="启用（恢复）一个已停用分类。")
    cat_enable.add_argument("name", help="要启用的分类名。")
    cat_remove = categories_sub.add_parser(
        "remove", help="删除一个自定义分类（内置不可删除，只能 disable）。"
    )
    cat_remove.add_argument("name", help="要删除的自定义分类名。")

    # recurring 子命令（v1.3.0 新增）：定期交易模板 add-template/list-templates/
    # remove-template/apply。apply 幂等（同月重跑零重复）。
    recurring_parser = subparsers.add_parser(
        "recurring",
        help="定期交易：add-template/list-templates/remove-template/apply（幂等）。",
    )
    recurring_sub = recurring_parser.add_subparsers(
        dest="recurring_command", required=True
    )

    rec_add = recurring_sub.add_parser(
        "add-template", help="新增一个定期交易模板（按月周期）。"
    )
    rec_add.add_argument("--name", required=True, help="模板名（如 房租 / 工资）。")
    rec_add.add_argument(
        "--type", required=True, choices=[TYPE_EXPENSE, TYPE_INCOME], help="交易类型。"
    )
    rec_add.add_argument("--amount", required=True, help="金额（正数，如 12.34）。")
    rec_add.add_argument("--category", required=True, help="分类（如 housing）。")
    rec_add.add_argument(
        "--anchor", required=True, help="起始期数 YYYY-MM（从该月起按月到期）。"
    )
    rec_add.add_argument(
        "--period", default="monthly", choices=["monthly"], help="周期（目前仅 monthly）。"
    )

    recurring_sub.add_parser(
        "list-templates", help="列出全部定期模板与各自最后应用的月份。"
    )
    rec_remove = recurring_sub.add_parser(
        "remove-template", help="按 id 删除一个定期模板（并清理其 applied 记录）。"
    )
    rec_remove.add_argument("id", type=int, help="要删除的模板 id（正整数）。")

    rec_apply = recurring_sub.add_parser(
        "apply", help="结算定期模板到某月（幂等：同月重跑零重复）。"
    )
    rec_apply.add_argument(
        "--month", default=None, help="结算到的目标月份 YYYY-MM（默认当前月）。"
    )

    # reminders 子命令（v1.6.0，B1）：账单提醒——只读列出逾期/即将到期未应用的定期账单。
    # 纯离线只读查询，绝不入账、绝不写盘（区别于 apply）。
    rec_reminders = recurring_sub.add_parser(
        "reminders",
        help="列出逾期/即将到期且尚未应用的定期账单提醒（只读，绝不入账/写盘）。",
    )
    rec_reminders.add_argument(
        "--as-of",
        dest="as_of",
        default=None,
        help="以哪个月份为「今天所在月」YYYY-MM（默认当前月）。",
    )
    rec_reminders.add_argument(
        "--horizon",
        type=int,
        default=1,
        help="向前看几个月内的到期（>=0，默认 1）。",
    )

    # delete 子命令：按 id 删除一笔交易（v1.1.0）。
    delete_parser = subparsers.add_parser("delete", help="按 id 删除一笔交易。")
    delete_parser.add_argument(
        "id", type=int, help="要删除的交易 id（正整数，见 list 输出的 #<id>）。"
    )

    # edit 子命令：按 id 修改一笔交易的金额/分类/日期/备注（v1.1.0）。
    edit_parser = subparsers.add_parser(
        "edit", help="按 id 修改一笔交易的金额/分类/日期/备注。"
    )
    edit_parser.add_argument("id", type=int, help="要修改的交易 id（正整数）。")
    edit_parser.add_argument(
        "--amount", default=None, help="新的金额（正数，如 12.34）。不给则不改。"
    )
    edit_parser.add_argument(
        "--category", default=None, help="新的分类。不给则不改。"
    )
    edit_parser.add_argument(
        "--date", default=None, help="新的日期 YYYY-MM-DD。不给则不改。"
    )
    edit_parser.add_argument(
        "--note", default=None, help="新的备注。不给则不改（传空串可清空备注）。"
    )

    # budget 子命令（v1.2.0）：设置/查看预算（月度总预算 + 按分类预算）。
    budget_parser = subparsers.add_parser(
        "budget", help="设置或查看月度/分类预算与超支状态。"
    )
    budget_sub = budget_parser.add_subparsers(dest="budget_command", required=True)

    budget_set = budget_sub.add_parser(
        "set", help="设置月度总预算与/或某个分类的预算上限。"
    )
    budget_set.add_argument(
        "--monthly", default=None, help="月度总预算上限（正数，如 3000）。"
    )
    budget_set.add_argument(
        "--category", default=None, help="要设预算的分类（需与 --amount 同时给出）。"
    )
    budget_set.add_argument(
        "--amount", default=None, help="该分类的预算上限（正数，需与 --category 同时给出）。"
    )

    budget_status = budget_sub.add_parser(
        "status", help="查看各预算上限对比已花/剩余与超支状态。"
    )
    budget_status.add_argument(
        "--month", default=None, help="按月份过滤 YYYY-MM（默认当前月）。"
    )

    # export 子命令（v1.2.0）：导出交易为 CSV / JSON。
    export_parser = subparsers.add_parser(
        "export", help="把（过滤后的）交易导出为 CSV 或 JSON。"
    )
    export_parser.add_argument(
        "format", choices=["csv", "json"], help="导出格式。"
    )
    export_parser.add_argument(
        "--out", default=None, help="导出文件路径（不给则打印到标准输出）。"
    )
    export_parser.add_argument("--month", default=None, help="按月份过滤 YYYY-MM。")
    export_parser.add_argument("--category", default=None, help="按分类过滤。")
    export_parser.add_argument(
        "--type",
        default=None,
        choices=[TYPE_EXPENSE, TYPE_INCOME],
        help="按类型过滤。",
    )

    # ledger 子命令（v1.5.0，A1/B1-B4）：多账本注册表 list/create/switch/delete。
    # 每个账本有独立数据文件（默认账本沿用 expenses.json）；所有其它子命令都作用于当前
    # 活动账本（B5）。删除守卫用确定性离线标志 --force（非交互，绝不用 sys.io.confirm）。
    ledger_parser = subparsers.add_parser(
        "ledger",
        help="多账本管理：list/create/switch/delete（每个账本独立数据文件）。",
    )
    ledger_sub = ledger_parser.add_subparsers(dest="ledger_command", required=True)

    ledger_sub.add_parser(
        "list", help="列出全部账本（* 标注当前活动账本 + 各自交易数）。"
    )
    led_create = ledger_sub.add_parser(
        "create", help="创建一个新账本（不自动切换；用 switch 切换为活动账本）。"
    )
    led_create.add_argument(
        "name", help="账本名（字母/数字开头，允许字母数字/下划线/连字符，<=40 字符）。"
    )
    led_switch = ledger_sub.add_parser("switch", help="切换当前活动账本。")
    led_switch.add_argument("name", help="要切换到的账本名（须已存在）。")
    led_delete = ledger_sub.add_parser(
        "delete",
        help="删除一个账本（守卫：活动/非空账本需 --force；最后一个账本不可删）。",
    )
    led_delete.add_argument("name", help="要删除的账本名。")
    led_delete.add_argument(
        "--force",
        action="store_true",
        help="强制删除：覆盖「活动账本 / 非空账本」守卫（最后一个账本仍不可删）。",
    )

    # migrate 子命令（v1.5.0，B6/B7/B8）：单文件布局 -> 多账本布局，含完整性校验 + 备份回滚。
    subparsers.add_parser(
        "migrate",
        help="把 pre-1.5.0 单文件账本迁移为多账本布局（完整性三元组校验 + 时间戳备份回滚，幂等）。",
    )

    # chart 子命令（v1.6.0，B2）：导出图表数据序列（整数分）。
    # monthly=按月收支净额时间序列；category=按分类聚合序列。复用 stats 序列构造器 +
    # export 序列化 + export.write_export 原子写。
    chart_parser = subparsers.add_parser(
        "chart",
        help="导出图表数据序列：monthly（按月时间序列）/ category（分类聚合），整数分 JSON/CSV。",
    )
    chart_sub = chart_parser.add_subparsers(dest="chart_command", required=True)
    chart_monthly = chart_sub.add_parser(
        "monthly", help="按月收入/支出/净额时间序列（整数分）。"
    )
    chart_monthly.add_argument(
        "--format", choices=["csv", "json"], default="json", help="导出格式（默认 json）。"
    )
    chart_monthly.add_argument(
        "--out", default=None, help="导出文件路径（不给则打印到标准输出）。"
    )
    chart_category = chart_sub.add_parser(
        "category", help="按分类聚合金额序列（整数分，金额降序）。"
    )
    chart_category.add_argument(
        "--type",
        default=None,
        choices=[TYPE_EXPENSE, TYPE_INCOME],
        help="只聚合该类型（默认支出与收入分别聚合各自分类）。",
    )
    chart_category.add_argument(
        "--format", choices=["csv", "json"], default="json", help="导出格式（默认 json）。"
    )
    chart_category.add_argument(
        "--out", default=None, help="导出文件路径（不给则打印到标准输出）。"
    )

    # archive 子命令（v1.6.0，A2/B3）：按年归档当前活动账本的交易到不可变文件（可查不可改）。
    # year=归档某一年（主账本瘦身，计数器不回退，完整性校验 + 备份回滚）；list=列出已登记归档。
    archive_parser = subparsers.add_parser(
        "archive",
        help="按年归档当前活动账本交易：year（归档某年，可查不可改）/ list（列出已归档年份）。",
    )
    archive_sub = archive_parser.add_subparsers(dest="archive_command", required=True)
    arch_year = archive_sub.add_parser(
        "year",
        help="把某一年的交易归档到不可变文件（主账本移除该年，next_id/next_template_id 不回退）。",
    )
    arch_year.add_argument("year", help="要归档的年份 YYYY（如 2025）。")
    arch_year.add_argument(
        "--force",
        action="store_true",
        help="覆盖已存在的归档文件（默认可查不可改，拒绝覆盖）。覆盖走"
        "「备份+按 id 并集合并」无损路径，先前已归档交易绝不丢失。",
    )
    arch_year.add_argument(
        "--allow-current-year",
        action="store_true",
        help="允许归档当前年份（默认拒绝，避免把年内近期交易移出活动账本）。",
    )
    arch_year.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览将归档的笔数/剩余笔数/完整性，不实际写盘（零副作用）。",
    )
    archive_sub.add_parser(
        "list", help="列出当前活动账本已登记的归档记录（年份 / 笔数 / 金额合计 / 文件）。"
    )

    return parser


def _resolve_registry(data_file: Optional[str]) -> LedgerRegistry:
    """由 --data-file（或默认路径）构造多账本注册表（v1.5.0）。

    - 给了 --data-file：base_dir=该文件所在目录、default_filename=该文件名——多账本作用域
      相对用户指定的数据文件生效（测试临时目录同理）。
    - 未给：base_dir=~/.expense_tracker、default_filename=expenses.json。
    """
    if data_file:
        abs_path = os.path.abspath(data_file)
        return LedgerRegistry(
            os.path.dirname(abs_path) or ".", os.path.basename(abs_path)
        )
    return LedgerRegistry(default_store_dir(), DEFAULT_DATA_FILENAME)


def _resolve_storage(data_file: Optional[str]) -> Storage:
    """定位当前活动账本的数据文件并构造 Storage（B5：所有子命令都作用于活动账本）。

    向后兼容铁律：ledgers.json 不存在时，注册表解析出的路径与 v1.4.0 单文件路径逐字节
    一致（且不创建任何文件），因此「只有默认账本」时既有行为完全不变。
    """
    return Storage(_resolve_registry(data_file).resolve_active_data_path())


_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _validate_month_filter(month: Optional[str]) -> Optional[str]:
    """校验 --month 过滤值格式为 'YYYY-MM'（月份 01-12）。

    None -> None（不过滤）。非法格式抛 ValidationError（映射退出码 1）——避免非法月份
    静默返回空集，误导用户以为没有匹配的记录。
    """
    if month is None:
        return None
    text = str(month).strip()
    if not _MONTH_RE.match(text):
        raise ValidationError(f"月份必须是 YYYY-MM 格式: {month!r}")
    mm = int(text.split("-")[1])
    if not 1 <= mm <= 12:
        raise ValidationError(f"月份必须在 01-12 之间: {month!r}")
    return text


def _add_search_flags(parser: argparse.ArgumentParser) -> None:
    """给 list/search 子命令挂上 v1.4.0（B1）的组合搜索过滤标志。

    这些标志与既有的 --month/--category/--type 叠加（AND）。金额/日期的边界值在
    _collect_search_filters 里经 model 校验器解析校验（非法 -> 退出码 1，不静默空集）。
    """
    parser.add_argument(
        "--note", default=None, help="按备注关键词过滤（子串，大小写/空白不敏感）。"
    )
    parser.add_argument(
        "--category-contains",
        default=None,
        help="按分类名关键词过滤（子串，区别于精确的 --category）。",
    )
    parser.add_argument(
        "--amount-min", default=None, help="金额下界（含，正数，如 12.34）。"
    )
    parser.add_argument(
        "--amount-max", default=None, help="金额上界（含，正数，如 99.99）。"
    )
    parser.add_argument(
        "--from", dest="date_from", default=None, help="起始日期 YYYY-MM-DD（含）。"
    )
    parser.add_argument(
        "--to", dest="date_to", default=None, help="结束日期 YYYY-MM-DD（含）。"
    )


def _collect_search_filters(args: argparse.Namespace) -> dict:
    """把 list/search 的过滤参数收成 stats.filter_transactions 的 kwargs。

    边界值经 model 校验器强制（金额精度红线在此重新强制）：
    - --amount-min/--amount-max 经 parse_amount_to_cents 解析为**整数分**（非正/非数值
      -> ValidationError -> 退出码 1，不静默返回空集）；
    - --from/--to 经 validate_date 校验规范化（非法日历日 -> 退出码 1）；
    - --month 经 _validate_month_filter 校验（非 YYYY-MM -> 退出码 1）。
    另做区间自洽性校验：amount-min > amount-max 或 from > to 直接应用级拒绝（退出 1），
    而不是静默返回空集误导用户。
    """
    month = _validate_month_filter(getattr(args, "month", None))
    amount_min = (
        parse_amount_to_cents(args.amount_min) if args.amount_min is not None else None
    )
    amount_max = (
        parse_amount_to_cents(args.amount_max) if args.amount_max is not None else None
    )
    if (
        amount_min is not None
        and amount_max is not None
        and amount_min > amount_max
    ):
        raise ValidationError(
            f"金额区间非法：下界({args.amount_min}) 大于上界({args.amount_max})"
        )
    date_from = validate_date(args.date_from) if args.date_from is not None else None
    date_to = validate_date(args.date_to) if args.date_to is not None else None
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValidationError(
            f"日期区间非法：起始({date_from}) 晚于结束({date_to})"
        )
    return {
        "month": month,
        "category": args.category,
        "type": args.type,
        "note_contains": args.note,
        "category_contains": args.category_contains,
        "amount_cents_min": amount_min,
        "amount_cents_max": amount_max,
        "date_from": date_from,
        "date_to": date_to,
    }


def _cmd_add(args: argparse.Namespace) -> int:
    the_date = args.date or date.today().isoformat()
    txn = build_transaction(
        new_id=0,  # 占位，存储层会重新分配真实 id。
        type=args.type,
        amount_raw=args.amount,
        category=args.category,
        date_raw=the_date,
        note=args.note,
    )
    store = _resolve_storage(args.data_file)
    # B6（v1.3.0）：停用的分类拦截**新交易**——已知但被停用则应用级拒绝（退出码 1），
    # 历史交易保留（本层只做判定，不触碰任何已存交易）。未知的自定义分类不拦截（保持
    # B2 自由文本语义），仅显式停用是硬拦截。
    registry = store.load_categories()
    if registry.is_blocked_for_new_txn(txn.category):
        raise ValidationError(
            f"分类[{txn.category}]已停用，无法用于新交易"
            "（用 categories enable 恢复，或改用其他分类）"
        )
    saved = store.add(txn)
    print(
        f"已记录 #{saved.id} {saved.type} "
        f"{cents_to_display(saved.amount_cents)} {saved.category} "
        f"{saved.date}"
        + (f" ({saved.note})" if saved.note else "")
    )
    # B1（v1.2.0）：记录后检查该月是否超支，超支则打印**非阻断**警告，仍退出 0。
    _warn_overspend_after_add(store, saved.month)
    return 0


def _warn_overspend_after_add(store: Storage, month: str) -> None:
    """add 后对受影响月份做一次超支检查，超支则向 stderr 打印非阻断警告。

    这是提醒而非拒绝：无论是否超支都不改变退出码（记账动作已成功落盘）。任何预算读取
    异常都不应让一次成功的 add 反而失败——这里对既有数据不做额外抛错（load_budget 只在
    预算结构损坏时才抛，属需显式暴露的情形）。
    """
    budget = store.load_budget()
    reports = check_overspend(budget, store.load(), month=month)
    for rep in reports:
        if rep.is_over:
            scope_label = "月度总预算" if rep.scope == "monthly" else f"分类[{rep.scope}]"
            print(
                f"warning: {month} {scope_label}已超支——已花 "
                f"{cents_to_display(rep.spent_cents)} / 上限 "
                f"{cents_to_display(rep.cap_cents)}（超出 "
                f"{cents_to_display(rep.over_by_cents)}）",
                file=sys.stderr,
            )


def _print_transactions(filtered) -> int:
    """把过滤后的交易按 (date, id) 升序打印（list/search 共用）。空集打印占位提示。"""
    if not filtered:
        print("（无匹配的交易记录）")
        return 0
    for txn in sorted(filtered, key=lambda t: (t.date, t.id)):
        sign = "+" if txn.type == TYPE_INCOME else "-"
        line = (
            f"#{txn.id} {txn.date} {sign}{cents_to_display(txn.amount_cents)} "
            f"{txn.category}"
        )
        if txn.note:
            line += f"  {txn.note}"
        print(line)
    return 0


def _print_search_totals(filtered) -> None:
    """FB-USER-001（v1.7.0）：在 search 结果末尾追加 收入合计/支出合计/收支净额 合计行。

    **仅 search 子命令调用**（刻意不改共享的 _print_transactions，从而保证 `list` 输出
    逐字节不变——list 依旧只打印逐条明细、无合计行）。金额精度红线：合计经 stats.summary
    在**整数分**上聚合（income/expense/net），只在展示时经 cents_to_display 转 2 位小数——
    与 _cmd_report（收入合计/支出合计/收支净额）、_cmd_monthly 完全同款整数分口径，绝不引入
    float。空集不打印合计（由 _print_transactions 的「无匹配的交易记录」占位提示表达）。
    """
    if not filtered:
        return
    totals = stats.summary(filtered)
    print(f"收入合计: {cents_to_display(totals['income'])}")
    print(f"支出合计: {cents_to_display(totals['expense'])}")
    print(f"收支净额: {cents_to_display(totals['net'])}")


def _cmd_list(args: argparse.Namespace) -> int:
    # v1.4.0（B1）：list 现在同样接受组合搜索过滤标志（向后兼容——不给即等于旧行为）。
    filters = _collect_search_filters(args)
    txns = _resolve_storage(args.data_file).load()
    filtered = stats.filter_transactions(txns, **filters)
    return _print_transactions(filtered)


def _cmd_search(args: argparse.Namespace) -> int:
    """search 子命令（v1.4.0，B1）：与 list 同款组合过滤，语义完全一致。

    关键词（--note/--category-contains）子串匹配 + 金额区间（--amount-min/--amount-max，
    整数分）+ 日期区间（--from/--to）与既有 --month/--category/--type 叠加（AND）。边界值
    经 model 校验器强制，非法 -> 退出码 1（不静默返回空集）。

    v1.7.0（FB-USER-001）：逐条明细之后，在**非空**结果末尾追加一行收入合计/支出合计/
    收支净额（整数分口径，与 list/monthly/report 一致）——便于筛选后直接看总额。合计只影响
    search 输出，`list` 保持逐字节不变（见 _print_search_totals）。
    """
    filters = _collect_search_filters(args)
    txns = _resolve_storage(args.data_file).load()
    filtered = stats.filter_transactions(txns, **filters)
    rc = _print_transactions(filtered)
    # FB-USER-001（v1.7.0）：search 结果末尾追加合计行（整数分；仅 search，不改 list）。
    _print_search_totals(filtered)
    return rc


def _cmd_monthly(args: argparse.Namespace) -> int:
    """monthly 子命令（v1.4.0，B2）：月度报表——收支结余 + 环比/同比 + 分类支出排行。

    不给 --month 默认当前月。非法 --month（非 YYYY-MM）经 stats.monthly_report 的领域校验
    -> ValidationError -> 退出码 1。所有金额整数分，经 cents_to_display 展示；环比/同比的
    变化率为百分比字符串，基期为 0 时展示为「n/a（新基线）」（除零守卫）。
    """
    month = args.month or date.today().strftime("%Y-%m")
    # 复用 _validate_month_filter 先给出一致的格式错误信息（非法 -> 退出 1）。
    # QF-4（刻意的两层月份校验，纵深防御，勿"去重"）：此处 _validate_month_filter
    # （regex ^\d{4}-\d{2}$ + 范围 1..12）先在 CLI 边界拒非法月份并给统一错误信息；
    # 随后 stats.monthly_report 内部再经 stats._month_index（regex 直接排除 '00'/'13'）
    # 做一次领域层校验。二者都能拒 '2026-13' 等非法月份（各由 test_monthly_bad_month_returns_1
    # 与 test_invalid_month_raises 覆盖）。这是有意的双层守卫，未来读者请勿合并二者、
    # 以免误删 stats 领域层的月份守卫。
    month = _validate_month_filter(month) or month
    txns = _resolve_storage(args.data_file).load()
    data = stats.monthly_report(txns, month)
    summary = data["summary"]
    print(f"月度报表（{data['month']}）")
    print(f"  收入合计: {cents_to_display(summary['income'])}")
    print(f"  支出合计: {cents_to_display(summary['expense'])}")
    print(f"  收支结余: {cents_to_display(summary['net'])}")

    def _print_delta(label: str, block) -> None:
        print(f"  {label}（对照 {block['base_month']}）:")
        for key, cn in (("income", "收入"), ("expense", "支出"), ("net", "净额")):
            cell = block[key]
            delta = cell["delta"]
            sign = "+" if delta >= 0 else "-"
            pct = cell["pct"]
            # pct 为 None 表示基期为 0（除零守卫）。QF-5：进一步区分两种「基期 0」情形——
            # 基期 0 且当期也为 0（该指标两个月都无数据）展示为「n/a（无数据）」，
            # 与「基期 0 但当期 > 0」（全新出现的正值）的「n/a（新基线）」区分开。
            if pct is None:
                pct_text = (
                    "n/a（无数据）"
                    if cell["current"] == 0 and cell["base"] == 0
                    else "n/a（新基线）"
                )
            else:
                pct_text = f"{pct}%"
            print(
                f"    {cn}: {sign}{cents_to_display(abs(delta))} "
                f"（{pct_text}，基期 {cents_to_display(cell['base'])}）"
            )

    _print_delta("环比 MoM", data["mom"])
    _print_delta("同比 YoY", data["yoy"])

    ranking = data["expense_ranking"]
    if ranking:
        print("  分类支出排行:")
        for rank, (cat, cents) in enumerate(ranking, start=1):
            print(f"    {rank}. {cat}: {cents_to_display(cents)}")
    else:
        print("  分类支出排行: （本月无支出）")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    store = _resolve_storage(args.data_file)
    txns = store.load()
    data = stats.report(txns, month=args.month, category=args.category)
    scope = []
    if args.month:
        scope.append(f"月份={args.month}")
    if args.category:
        scope.append(f"分类={args.category}")
    scope_text = "（" + ", ".join(scope) + "）" if scope else "（全部）"
    summary = data["summary"]
    print(f"报表{scope_text}  共 {data['count']} 笔")
    print(f"  收入合计: {cents_to_display(summary['income'])}")
    print(f"  支出合计: {cents_to_display(summary['expense'])}")
    print(f"  收支净额: {cents_to_display(summary['net'])}")
    expense_by_cat = data["by_category_expense"]
    if expense_by_cat:
        print("  支出分类明细:")
        for cat, cents in expense_by_cat.items():
            print(f"    {cat}: {cents_to_display(cents)}")
    income_by_cat = data["by_category_income"]
    if income_by_cat:
        print("  收入分类明细:")
        for cat, cents in income_by_cat.items():
            print(f"    {cat}: {cents_to_display(cents)}")
    # B2（v1.2.0）：在报表中带出预算超支状态（月度 + 各分类 实际 vs 上限）。
    budget = store.load_budget()
    reports = check_overspend(budget, txns, month=args.month)
    if reports:
        print("  预算状态:")
        for rep in reports:
            scope_label = "月度总预算" if rep.scope == "monthly" else rep.scope
            mark = "超支" if rep.is_over else "未超"
            remaining = rep.cap_cents - rep.spent_cents
            detail = (
                f"已花 {cents_to_display(rep.spent_cents)} / 上限 "
                f"{cents_to_display(rep.cap_cents)}"
            )
            if rep.is_over:
                detail += f"（超出 {cents_to_display(rep.over_by_cents)}）"
            else:
                detail += f"（剩余 {cents_to_display(remaining)}）"
            print(f"    [{mark}] {scope_label}: {detail}")
    return 0


def _cmd_categories(args: argparse.Namespace) -> int:
    """categories list/add/rename/disable/enable/remove（v1.3.0 重构）。

    裸 `categories`（无子命令，categories_command is None）等价于 `categories list`——
    向后兼容 v1.2.0「打印内置基线」的行为（现改为打印完整注册表：内置 + 自定义）。
    改名 / 增删改经领域层 category.* 与 storage.* 落盘；改名会就地重写历史交易与定期
    模板的该分类。金额精度红线与本命令无关（分类不涉及金额）。退出码 0/1/2。
    """
    command = getattr(args, "categories_command", None)
    store = _resolve_storage(args.data_file)

    if command is None or command == "list":
        registry = store.load_categories()
        print("分类清单（内置基线 + 自定义；add 时仍可用任意自定义分类字符串）:")
        for entry in registry.list_entries():
            tags = ["内置" if entry.builtin else "自定义"]
            if not entry.active:
                tags.append("已停用")
            print(f"  {entry.display}  [{'/'.join(tags)}]")
        return 0

    if command == "add":
        registry = store.load_categories()
        updated = add_custom(registry, args.name)
        store.save_categories(updated)
        print(f"已新增自定义分类: {validate_category(args.name)}")
        return 0

    if command == "rename":
        rewritten = store.rename_category(args.old, args.new)
        print(
            f"已把分类[{args.old}]改名为[{validate_category(args.new)}]"
            f"，重写 {rewritten} 笔历史交易。"
        )
        return 0

    if command == "disable":
        registry = store.load_categories()
        updated = disable(registry, args.name)
        store.save_categories(updated)
        print(f"已停用分类[{normalize_category(args.name)}]（新交易将被拦截，历史保留）。")
        return 0

    if command == "enable":
        registry = store.load_categories()
        updated = enable(registry, args.name)
        store.save_categories(updated)
        print(f"已启用分类[{normalize_category(args.name)}]。")
        return 0

    # remove（argparse choices/dest 已限定命令空间，防御性 else）。
    registry = store.load_categories()
    updated = remove_custom(registry, args.name)
    store.save_categories(updated)
    print(f"已删除自定义分类[{normalize_category(args.name)}]。")
    return 0


def _cmd_recurring(args: argparse.Namespace) -> int:
    """recurring add-template/list-templates/remove-template/apply（v1.3.0 新增）。

    - add-template：新增按月定期模板（金额经 model 校验为正整数分，金额精度红线在此
      强制），落盘由第二个单调计数器 next_template_id 分配 id。
    - list-templates：列出模板与各自最后应用月份。
    - remove-template：按 id 删除模板并清理其 applied 记录（G2 卫生）。
    - apply：把到期期数逐条经 build_transaction + store.add（**唯一记账金额路径**，金额
      精度 / next_id 单调 / 原子写全部继承）入账，再 mark_applied 记账。幂等（B1）：同月
      重跑时该期数已在 applied -> due_periods 排除 -> 零重复。G2：apply **不**受 B6
      停用分类拦截——模板是预授权的记账意图，若因分类被停用而静默丢弃计划入账反而是
      数据完整性隐患；停用只拦截交互式新增（_cmd_add），不拦截定期结算。
    """
    store = _resolve_storage(args.data_file)
    command = args.recurring_command

    if command == "add-template":
        template = build_recurring_template(
            new_id=0,  # 占位，存储层用 next_template_id 重新分配。
            name=args.name,
            type=args.type,
            amount_raw=args.amount,
            category=args.category,
            anchor=args.anchor,
            period=args.period,
        )
        saved = store.add_template(template)
        sign = "+" if saved.type == TYPE_INCOME else "-"
        print(
            f"已新增定期模板 #{saved.id} {saved.name} "
            f"{sign}{cents_to_display(saved.amount_cents)} {saved.category} "
            f"（{saved.period}，起始 {saved.anchor}）"
        )
        return 0

    if command == "list-templates":
        state = store.load_recurring()
        if not state.templates:
            print("（尚无定期模板——用 recurring add-template 新增）")
            return 0
        for tpl in sorted(state.templates, key=lambda t: t.id):
            applied = state.applied.get(str(tpl.id), [])
            last = max(applied) if applied else "（未应用）"
            sign = "+" if tpl.type == TYPE_INCOME else "-"
            print(
                f"#{tpl.id} {tpl.name} {sign}{cents_to_display(tpl.amount_cents)} "
                f"{tpl.category} 起始 {tpl.anchor} 最后应用 {last}"
            )
        return 0

    if command == "remove-template":
        removed = store.remove_template(args.id)
        print(
            f"已删除定期模板 #{removed.id} {removed.name}"
            "（并清理其已应用记录）。"
        )
        return 0

    if command == "reminders":
        # B1（v1.6.0）：账单提醒——纯只读，绝不入账/写盘（区别于 apply）。
        as_of = args.as_of or date.today().strftime("%Y-%m")
        # as_of 恒为非 None（args.as_of 或今天），故 _validate_month_filter 恒返回校验后的
        # 字符串——直接赋值即可（F5：删去不可达的 `or as_of` 死枝）。非法 -> 退出 1（不静默空集）。
        as_of = _validate_month_filter(as_of)
        if args.horizon < 0:
            raise ValidationError(f"--horizon 不能为负: {args.horizon}")
        state = store.load_recurring()
        reminders = upcoming(
            state.templates,
            state.applied,
            as_of_month=as_of,
            horizon_months=args.horizon,
        )
        if not reminders:
            print(
                f"（截至 {as_of} 起未来 {args.horizon} 个月内无逾期/待应用的定期账单）"
            )
            return 0
        print(f"定期账单提醒（基准 {as_of}，向前看 {args.horizon} 个月）:")
        for rem in reminders:
            sign = "+" if rem["type"] == TYPE_INCOME else "-"
            tag = "【逾期】" if rem["overdue"] else "【待到期】"
            print(
                f"  {tag} {rem['period']} #{rem['template_id']} {rem['name']} "
                f"{sign}{cents_to_display(rem['amount_cents'])} {rem['category']}"
            )
        return 0

    # apply（默认当前月）。
    target_month = args.month or date.today().strftime("%Y-%m")
    # target_month 恒为非 None（args.month 或今天），_validate_month_filter 恒返回校验后的字符串——
    # 直接赋值（F5：删去不可达的 `or target_month` 死枝）。复用 _validate_month_filter 校验格式（非法 -> 退出 1）。
    target_month = _validate_month_filter(target_month)
    state = store.load_recurring()
    total_added = 0
    for tpl in state.templates:
        if not tpl.active:
            continue
        applied = state.applied.get(str(tpl.id), [])
        due = due_periods(tpl, current_month=target_month, applied=applied)
        for period in due:
            # 经唯一记账金额路径入账：build_transaction + store.add（金额精度/next_id/原子写
            # 全部继承）。G2：不查 is_blocked_for_new_txn——模板预授权，停用分类不拦截。
            txn = build_transaction(
                new_id=0,
                type=tpl.type,
                amount_raw=cents_to_display(tpl.amount_cents),
                category=tpl.category,
                date_raw=f"{period}-01",
                note=f"[定期] {tpl.name}",
            )
            store.add(txn)
            # 紧跟在 add 之后标记已应用——把「已入账」事实持久化，保证同月重跑幂等。
            store.mark_applied(tpl.id, period)
            total_added += 1
    print(
        f"定期结算完成（结算至 {target_month}）：新入账 {total_added} 笔"
        "（同月重跑不会重复）。"
    )
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    """按 id 删除一笔交易。id 不存在 -> ValidationError -> 退出码 1。"""
    removed = _resolve_storage(args.data_file).delete(args.id)
    print(
        f"已删除 #{removed.id} {removed.type} "
        f"{cents_to_display(removed.amount_cents)} {removed.category} "
        f"{removed.date}"
    )
    return 0


def _cmd_edit(args: argparse.Namespace) -> int:
    """按 id 修改一笔交易的金额/分类/日期/备注。

    在把字段交给存储层之前，先在 CLI 层经 model 校验器把用户输入的金额/日期/分类
    解析并校验为领域合法值——这样金额精度红线（整数分/Decimal/正数）与既有的日期、
    分类规则在编辑路径上被重新强制；任一失败抛 ValidationError -> 退出码 1。id 不存在
    同样 -> 退出码 1。至少要给一个 --amount/--category/--date/--note。
    """
    if (
        args.amount is None
        and args.category is None
        and args.date is None
        and args.note is None
    ):
        raise ValidationError(
            "edit 至少需要指定一个要修改的字段"
            "（--amount / --category / --date / --note 之一）"
        )
    # 经 model 校验器把原始输入解析为领域合法值（金额精度红线在此重新强制）。
    amount_cents = (
        parse_amount_to_cents(args.amount) if args.amount is not None else None
    )
    category = validate_category(args.category) if args.category is not None else None
    date = validate_date(args.date) if args.date is not None else None
    updated = _resolve_storage(args.data_file).edit(
        args.id,
        amount_cents=amount_cents,
        category=category,
        date=date,
        note=args.note,
    )
    print(
        f"已修改 #{updated.id} {updated.type} "
        f"{cents_to_display(updated.amount_cents)} {updated.category} "
        f"{updated.date}"
        + (f" ({updated.note})" if updated.note else "")
    )
    return 0


def _cmd_budget(args: argparse.Namespace) -> int:
    """budget set / status 子命令（v1.2.0）。

    - set：设置月度总预算与/或某个分类预算上限（金额经 model 校验为正整数分，金额精度
      红线在此强制），落盘保留既有交易与 next_id；空/无效 -> ValidationError -> 退出 1。
    - status：展示每个预算上限对比已花/剩余与超支状态，退出 0。
    """
    store = _resolve_storage(args.data_file)
    if args.budget_command == "set":
        existing = store.load_budget()
        updated = build_budget(
            existing,
            monthly_raw=args.monthly,
            category_raw=args.category,
            amount_raw=args.amount,
        )
        store.save_budget(updated)
        lines = ["已更新预算:"]
        if updated.monthly_cap_cents is not None:
            lines.append(f"  月度总预算上限: {cents_to_display(updated.monthly_cap_cents)}")
        for key, cap in updated.category_caps_cents.items():
            lines.append(f"  分类[{key}] 上限: {cents_to_display(cap)}")
        print("\n".join(lines))
        return 0

    # status（默认当前月）。
    month = args.month or date.today().strftime("%Y-%m")
    budget = store.load_budget()
    reports = check_overspend(budget, store.load(), month=month)
    print(f"预算状态（月份={month}）")
    if not reports:
        print("  （尚未设置任何预算——用 budget set 设置月度或分类预算）")
        return 0
    for rep in reports:
        scope_label = "月度总预算" if rep.scope == "monthly" else rep.scope
        mark = "超支" if rep.is_over else "未超"
        remaining = rep.cap_cents - rep.spent_cents
        detail = (
            f"已花 {cents_to_display(rep.spent_cents)} / 上限 "
            f"{cents_to_display(rep.cap_cents)}"
        )
        if rep.is_over:
            detail += f"（超出 {cents_to_display(rep.over_by_cents)}）"
        else:
            detail += f"（剩余 {cents_to_display(remaining)}）"
        print(f"  [{mark}] {scope_label}: {detail}")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    """export csv|json 子命令（v1.2.0）。

    先按 month/category/type 组合过滤（复用 stats.filter_transactions），再序列化：
    CSV 的 amount 为 2 位小数字符串、JSON 的 amount 为整数分。--out 给出则原子写文件、
    否则打印到标准输出，均退出 0；过滤值非法（如非法 --month 未被 argparse 拦下的场景）
    -> ValidationError -> 退出 1；未知 format -> argparse 退出 2。
    """
    # 过滤值校验：非法 --month（非 YYYY-MM）视为应用级拒绝 -> 退出 1（不静默返回空集）。
    month = _validate_month_filter(args.month)
    txns = _resolve_storage(args.data_file).load()
    if args.format == "csv":
        text = export.export_csv(
            txns, month=month, category=args.category, type=args.type
        )
    else:  # json（argparse choices 已限定只能是 csv/json）。
        text = export.export_json(
            txns, month=month, category=args.category, type=args.type
        )
    if args.out:
        export.write_export(text, args.out)
        print(f"已导出 {args.format} 到 {args.out}")
    else:
        # 打印到标准输出（末尾不额外加换行——CSV 自带行尾，JSON 由 print 补一个换行）。
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _cmd_ledger(args: argparse.Namespace) -> int:
    """ledger list/create/switch/delete（v1.5.0，A1/B1-B4）。

    - list：列出全部账本，* 标注当前活动账本并附各自交易数。
    - create：创建新账本（独立数据文件），不自动切换。
    - switch：切换当前活动账本。
    - delete：删除账本，带确定性离线守卫（活动/非空需 --force；最后一个不可删）；删除
      当前活动账本（--force）时活动指针确定性改到剩余首个账本。
    退出码 0/1（守卫拒绝 -> ValidationError -> 1）/2（argparse 用法错误）。
    """
    registry = _resolve_registry(args.data_file)
    command = args.ledger_command

    if command == "list":
        rows = registry.list_ledgers()
        print("账本清单（* = 当前活动账本）:")
        for row in rows:
            mark = "*" if row["active"] else " "
            print(
                f"  {mark} {row['name']}  [{row['count']} 笔]  （数据文件 {row['filename']}）"
            )
        return 0

    if command == "create":
        entry = registry.create(args.name)
        print(
            f"已创建账本 [{entry.name}]（数据文件 {entry.filename}）。"
            f"用 `ledger switch {entry.name}` 切换为活动账本。"
        )
        return 0

    if command == "switch":
        name = registry.switch(args.name)
        print(f"已切换当前活动账本为 [{name}]。")
        return 0

    # delete（argparse dest/required 已限定命令空间，此处为 delete）。
    info = registry.delete(args.name, force=args.force)
    msg = f"已删除账本 [{info['name']}]（含 {info['removed_count']} 笔交易）。"
    if info.get("reassigned_active"):
        msg += f" 当前活动账本已改为 [{info['reassigned_active']}]。"
    print(msg)
    return 0


def _cmd_migrate(args: argparse.Namespace) -> int:
    """migrate（v1.5.0，B6/B7/B8）：单文件布局 -> 多账本布局，完整性校验 + 备份回滚，幂等。

    迁移前后计算完整性三元组（交易数 / 金额分整数合计 / 交易列表 sha256）并断言相等；
    原始数据文件时间戳备份；任一步失败自动从备份回滚并抛错（退出码 1）。ledgers.json 已存在
    时为幂等 no-op（退出码 0）。
    """
    registry = _resolve_registry(args.data_file)
    report = registry.migrate()
    if report["status"] == "already_migrated":
        print(
            "账本已是多账本布局（ledgers.json 已存在），无需迁移"
            f"（当前活动账本 [{report.get('active_ledger')}]，共 {report.get('ledger_count')} 个账本）。"
        )
        return 0

    print("迁移完成：单文件布局 -> 多账本布局（store schema 3 -> 4）。")
    before = report.get("before")
    after = report.get("after")
    if before is not None:
        print(
            f"  迁移前: {before['transaction_count']} 笔，金额合计 "
            f"{before['sum_of_amount_cents']} 分，sha256 {before['sha256'][:12]}…"
        )
        print(
            f"  迁移后: {after['transaction_count']} 笔，金额合计 "
            f"{after['sum_of_amount_cents']} 分，sha256 {after['sha256'][:12]}…"
        )
        print("  完整性三元组一致（交易数据未被改动）。")
    else:
        print("  （无既有数据文件——已创建仅含空默认账本的注册表。）")
    if report.get("backup_path"):
        print(f"  已备份原始数据文件到 {report['backup_path']}。")
    print(f"  注册表已写入 {report['registry_path']}。")
    return 0


def _cmd_chart(args: argparse.Namespace) -> int:
    """chart monthly|category 子命令（v1.6.0，B2）：导出图表数据序列（整数分）。

    monthly：复用 stats.monthly_series（按月收支净额时间序列）；category：复用
    stats.category_series（分类聚合序列，可 --type 限定）。经 export.*_series_csv/json 无损
    序列化（整数分），--out 给出则用 export.write_export 原子写、否则打印到标准输出，均退出 0。
    """
    txns = _resolve_storage(args.data_file).load()
    if args.chart_command == "monthly":
        series = stats.monthly_series(txns)
        text = (
            export.monthly_series_csv(series)
            if args.format == "csv"
            else export.monthly_series_json(series)
        )
    else:  # category（argparse dest/required 已限定命令空间）。
        series = stats.category_series(txns, args.type)
        text = (
            export.category_series_csv(series)
            if args.format == "csv"
            else export.category_series_json(series)
        )
    if args.out:
        export.write_export(text, args.out)
        print(f"已导出图表数据（{args.chart_command}/{args.format}）到 {args.out}")
    else:
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
    return 0


def _cmd_archive(args: argparse.Namespace) -> int:
    """archive year|list 子命令（v1.6.0，A2/B3）：按年归档当前活动账本的交易。

    - year：把某一年的交易归档到不可变文件 archive/<ledger>_<year>.json（可查不可改），主账本
      瘦身且 next_id/next_template_id 计数器不回退；完整性三元组校验 + 时间戳备份回滚。
    - list：列出当前活动账本已登记的归档记录。
    退出码 0/1（守卫拒绝/完整性失败 -> ValidationError/LedgerMigrationError -> 1）/2（用法错误）。
    """
    registry = _resolve_registry(args.data_file)
    if args.archive_command == "year":
        info = registry.archive_year(
            args.year,
            force=args.force,
            allow_current_year=args.allow_current_year,
            dry_run=args.dry_run,
        )
        tri = info["integrity"]
        if info["status"] == "dry_run":
            # F4：预览（零副作用，不写盘）。
            merged = "（并入既有归档）" if info.get("merged_with_existing") else ""
            print(
                f"[dry-run] 账本 [{info['ledger']}] {info['year']} 年将归档 "
                f"{info['archived_count']} 笔{merged}"
                f"（金额合计 {tri['sum_of_amount_cents']} 分，sha256 {tri['sha256'][:12]}…）。"
            )
            print(
                f"  预览：主账本将剩余 {info['remaining_count']} 笔（未写盘，无任何副作用）。"
            )
            return 0
        print(
            f"已归档账本 [{info['ledger']}] {info['year']} 年：{info['archived_count']} 笔"
            f"（金额合计 {tri['sum_of_amount_cents']} 分，sha256 {tri['sha256'][:12]}…）。"
        )
        print(
            f"  主账本剩余 {info['remaining_count']} 笔"
            "（next_id/next_template_id 计数器保持不回退）。"
        )
        print(f"  归档文件（可查不可改）: {info['archive_file']}")
        print(f"  已备份原始主账本到 {info['backup_path']}。")
        return 0

    # list（argparse dest/required 已限定命令空间）。
    rows = registry.list_archives()
    if not rows:
        print("（当前活动账本尚无归档记录——用 archive year <YYYY> 归档某一年）")
        return 0
    print("归档记录（当前活动账本）:")
    for row in rows:
        print(
            f"  {row['year']} 年: {row['transaction_count']} 笔，金额合计 "
            f"{row['sum_of_amount_cents']} 分（{row['filename']}）"
        )
    return 0


_DISPATCH = {
    "add": _cmd_add,
    "list": _cmd_list,
    "search": _cmd_search,
    "report": _cmd_report,
    "monthly": _cmd_monthly,
    "categories": _cmd_categories,
    "delete": _cmd_delete,
    "edit": _cmd_edit,
    "budget": _cmd_budget,
    "export": _cmd_export,
    "recurring": _cmd_recurring,
    "ledger": _cmd_ledger,
    "migrate": _cmd_migrate,
    "chart": _cmd_chart,
    "archive": _cmd_archive,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 入口。返回进程退出码（0/1/2）。

    - argparse 用法错误 -> SystemExit(2) 直接向上传播（退出码 2）。
    - ValidationError（应用级拒绝）-> 打印到 stderr，返回 1。
    - 成功 -> 返回 0。
    """
    parser = _build_parser()
    args = parser.parse_args(argv)  # 用法错误在此抛 SystemExit(2)。
    handler = _DISPATCH.get(args.command)
    if handler is None:  # argparse required=True 已保证不会到这里，做防御。
        parser.error(f"未知子命令: {args.command}")
    try:
        return handler(args)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def run() -> None:
    """供 __main__ / 控制台脚本调用：执行 main 并以其返回值退出进程。"""
    sys.exit(main())
