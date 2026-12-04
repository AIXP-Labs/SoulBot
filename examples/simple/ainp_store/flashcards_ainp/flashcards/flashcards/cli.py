"""命令行层（cli）—— argparse 子命令，进程退出码 0/1/2。

依赖方向：cli -> statistics / scheduler / storage / card_model（最外层，聚合所有层）。

子命令：
    new-deck <name>                         新建卡组
    decks                                   列出全部卡组
    add <deck> --front Q --back A           向卡组新增一张卡片
    delete <deck> <card_id>                 按 id 删除一张卡片
    review <deck> [--today DATE] [--limit N] 复习到期卡片（交互评分 0..5）
    grade <deck> <card_id> <quality>        对单张卡片打分（非交互，脚本/测试友好）
    stats [<deck>] [--today DATE]           查看学习统计

退出码约定：
    0 = 成功
    1 = 应用级拒绝（ValidationError：卡组/卡片不存在、质量越界、日期非法、空问题等）
    2 = argparse 用法错误（缺子命令 / 缺参数 / 非法 choice / id 非整数）

--today 允许在测试或脱机场景下固定「今天」（默认取系统当天）。
--data-file 可覆盖数据文件路径（默认 ~/.flashcards/flashcards.json）。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date

from . import scheduler, statistics
from .card_model import ValidationError, validate_date, validate_quality
from .storage import Storage, default_data_path


def _today_or_default(value) -> str:
    """返回校验后的 today（给定则用给定值，否则系统当天）。"""
    if value:
        return validate_date(value)
    return date.today().isoformat()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flashcards",
        description="离线命令行间隔重复（SM-2）记忆卡片工具。",
    )
    parser.add_argument(
        "--data-file",
        default=None,
        help="数据文件路径（默认 ~/.flashcards/flashcards.json）。",
    )
    parser.add_argument(
        "--today",
        default=None,
        help="把『今天』固定为某个 ISO 日期 YYYY-MM-DD（默认系统当天）。",
    )
    sub = parser.add_subparsers(dest="command", metavar="command")

    p_newdeck = sub.add_parser("new-deck", help="新建一个卡组")
    p_newdeck.add_argument("name", help="卡组名称")

    sub.add_parser("decks", help="列出全部卡组")

    p_add = sub.add_parser("add", help="向卡组新增一张卡片")
    p_add.add_argument("deck", help="卡组名称")
    p_add.add_argument("--front", required=True, help="正面（问题）")
    p_add.add_argument("--back", required=True, help="背面（答案）")

    p_del = sub.add_parser("delete", help="按 id 删除一张卡片")
    p_del.add_argument("deck", help="卡组名称")
    p_del.add_argument("card_id", type=int, help="卡片 id（整数）")

    p_review = sub.add_parser("review", help="复习到期卡片（交互评分 0..5）")
    p_review.add_argument("deck", help="卡组名称")
    p_review.add_argument("--limit", type=int, default=None, help="最多复习几张")

    p_grade = sub.add_parser("grade", help="对单张卡片打分（非交互）")
    p_grade.add_argument("deck", help="卡组名称")
    p_grade.add_argument("card_id", type=int, help="卡片 id（整数）")
    p_grade.add_argument("quality", type=int, help="复习质量 0..5")

    p_stats = sub.add_parser("stats", help="查看学习统计")
    p_stats.add_argument("deck", nargs="?", default=None, help="卡组名（省略则全局）")

    return parser


# ---- 各子命令处理函数（返回 0 表示成功；抛 ValidationError 由 main 映射为 1） ----


def _cmd_new_deck(store: Storage, args, today: str, out) -> int:
    deck = store.create_deck(args.name, today)
    print(f"已创建卡组: {deck.name}", file=out)
    return 0


def _cmd_decks(store: Storage, args, today: str, out) -> int:
    names = store.deck_names()
    if not names:
        print("（暂无卡组，用 new-deck 新建）", file=out)
        return 0
    for name in names:
        deck = store.load_deck(name)
        print(f"{name}  ({len(deck.cards)} 张卡片)", file=out)
    return 0


def _cmd_add(store: Storage, args, today: str, out) -> int:
    card = store.add_card(args.deck, args.front, args.back, today)
    print(f"已添加卡片 #{card.id} 到卡组 {args.deck}: {card.front}", file=out)
    return 0


def _cmd_delete(store: Storage, args, today: str, out) -> int:
    card = store.delete_card(args.deck, args.card_id)
    print(f"已删除卡片 #{card.id}: {card.front}", file=out)
    return 0


def _cmd_grade(store: Storage, args, today: str, out) -> int:
    quality = validate_quality(args.quality)  # 越界 -> ValidationError -> 退出 1。
    deck = store.load_deck(args.deck)
    card = deck.card_by_id(args.card_id)
    updated = scheduler.review_card(card, quality, today)
    store.update_card(args.deck, updated)
    # 追加复习日志（append-only）：study_streak 以此为无损的学习日期真源。
    store.append_review(args.deck, updated.id, today)
    print(
        f"已评分卡片 #{updated.id} q={quality}: 下次复习 {updated.due}"
        f"（间隔 {updated.interval_days} 天, ease {updated.ease}）",
        file=out,
    )
    return 0


def _cmd_review(store: Storage, args, today: str, out, in_stream) -> int:
    deck = store.load_deck(args.deck)
    due = scheduler.due_cards(deck.cards, today)
    if args.limit is not None:
        if args.limit < 0:
            raise ValidationError("--limit 必须是非负整数")
        due = due[: args.limit]
    if not due:
        print(f"卡组 {args.deck} 今天没有到期卡片。", file=out)
        return 0
    print(f"卡组 {args.deck} 今天有 {len(due)} 张到期卡片：", file=out)
    reviewed = 0
    for card in due:
        print(f"\n[#{card.id}] 问题: {card.front}", file=out)
        line = in_stream.readline()
        if line == "":  # EOF：中止复习（已复习的已逐张落盘）。
            print("（输入结束，停止复习）", file=out)
            break
        answer = line.strip()
        if answer == "":  # 空行：跳过本卡。
            print("（跳过）", file=out)
            continue
        print(f"答案: {card.back}", file=out)
        quality = validate_quality(answer)  # 越界 -> ValidationError -> 退出 1。
        updated = scheduler.review_card(card, quality, today)
        store.update_card(args.deck, updated)
        # 追加复习日志（append-only）：逐张复习各记一条学习日期，无损供连胜推导。
        store.append_review(args.deck, updated.id, today)
        reviewed += 1
        print(
            f"  已记录 q={quality}: 下次 {updated.due}（间隔 {updated.interval_days} 天）",
            file=out,
        )
    print(f"\n本次复习了 {reviewed} 张卡片。", file=out)
    return 0


def _cmd_stats(store: Storage, args, today: str, out) -> int:
    if args.deck is not None:
        deck = store.load_deck(args.deck)
        summary = statistics.deck_summary(deck, today)
        print(f"卡组 {summary['name']} 统计：", file=out)
        print(f"  总卡数: {summary['total_cards']}", file=out)
        print(f"  今日到期: {summary['due_today']}", file=out)
        m = summary["mastery"]
    else:
        decks = store.load_all()
        # 传入 append-only 复习日志，让连续学习天数走无损的日志推导口径。
        stats = statistics.overall_stats(decks, today, store.review_log())
        print("全局学习统计：", file=out)
        print(f"  卡组数: {stats['total_decks']}", file=out)
        print(f"  总卡数: {stats['total_cards']}", file=out)
        print(f"  今日到期: {stats['due_today']}", file=out)
        print(f"  连续学习天数: {stats['study_streak']}", file=out)
        m = stats["mastery"]
    print(
        f"  掌握度分布: 新卡 {m['new']} / 学习中 {m['learning']} / "
        f"年轻 {m['young']} / 成熟 {m['mature']}",
        file=out,
    )
    return 0


_DISPATCH = {
    "new-deck": lambda s, a, t, out, _in: _cmd_new_deck(s, a, t, out),
    "decks": lambda s, a, t, out, _in: _cmd_decks(s, a, t, out),
    "add": lambda s, a, t, out, _in: _cmd_add(s, a, t, out),
    "delete": lambda s, a, t, out, _in: _cmd_delete(s, a, t, out),
    "grade": lambda s, a, t, out, _in: _cmd_grade(s, a, t, out),
    "review": lambda s, a, t, out, _in: _cmd_review(s, a, t, out, _in),
    "stats": lambda s, a, t, out, _in: _cmd_stats(s, a, t, out),
}


def main(argv=None, *, out=None, err=None, in_stream=None) -> int:
    """程序入口。返回进程退出码 0（成功）/ 1（应用级拒绝）/ 2（用法错误）。

    out/err/in_stream 可注入，便于测试在进程内驱动而不 fork 子进程。
    """
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    in_stream = in_stream if in_stream is not None else sys.stdin

    parser = _build_parser()
    try:
        # argparse 在 error/-h 时调用 sys.exit(2/0)；捕获 SystemExit 映射退出码。
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    if not args.command:
        parser.print_usage(err)
        print("error: 缺少子命令", file=err)
        return 2

    try:
        today = _today_or_default(args.today)
        data_path = args.data_file or default_data_path()
        store = Storage(data_path)
        handler = _DISPATCH[args.command]
        return handler(store, args, today, out, in_stream)
    except ValidationError as exc:
        print(f"error: {exc}", file=err)
        return 1


def run() -> int:
    """供 __main__ 使用的薄封装。"""
    return main(sys.argv[1:])
