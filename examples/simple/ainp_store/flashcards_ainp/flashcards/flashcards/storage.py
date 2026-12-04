"""存储层（storage）。

职责：把卡组（deck）与卡片（card）持久化到本地 JSON 文件，并提供崩溃安全的
原子写。依赖方向：storage -> card_model（只依赖领域层，不依赖 scheduler/
statistics/cli）。

崩溃安全原子写（RF-4 / RF-5）：
    1. 在「与目标文件同一目录」内写一个临时文件（tempfile.mkstemp）；
    2. flush + os.fsync 确保数据真正落盘；
    3. os.replace(tmp, target) 做原子替换；
    4. 尽力对「目标所在目录」做一次 fsync（Linux/类 Unix 生效，Windows 安全跳过）。

    os.replace 的原子性只在「同一文件系统 / 同一目录」下成立（RF-5 注意事项），
    因此临时文件必须与目标同目录，绝不能写到系统 /tmp 再跨盘 move。

    持久性局限（诚实说明）：Windows 不支持打开目录做 fsync，此步会被安全跳过
    （文件本身的 fsync 仍生效）；macOS 上 os.fsync 不强制刷新驱动器缓存，真正
    持久需 F_FULLFSYNC——出于「跨平台 + 仅标准库 + 完全离线」的范围约束不做特化。

    持久化边界（诚实说明 / 无 .bak 回退）：本层的唯一持久性保障就是上面的「崩溃
    安全原子写」——绝不额外维护任何 `.bak` 侧文件，也没有任何 `.bak` 恢复能力。
    写入前不复制旧账本、写入失败只清理临时文件（旧账本原封不动），因此原子写本身
    即是防丢保护，无需也不提供 `.bak` 备份/回退这一独立机制。

    完全离线：只用标准库 json / os / tempfile，无任何网络访问。

存盘文件结构（顶层对象，schema_version 2）::

    {
        "schema_version": 2,
        "decks": {
            "<deck name>": {
                "name": "...",
                "next_card_id": 4,
                "created": "2026-07-09",
                "cards": [ {...}, {...}, {...} ]
            },
            ...
        },
        "review_log": [
            {"deck": "<deck name>", "card_id": 1, "date": "2026-07-09"},
            ...
        ]
    }

next_card_id 是**每个卡组各自持久化的单调递增计数器**：add_card 消费当前
next_card_id 作为新卡 id 并前进；删除卡片不会把它回退（删掉当前最大 id 的卡再
新增也不复用那个 id）。load 向后兼容：缺失/非法 next_card_id 时回退 max(id)+1。

review_log 是**顶层的追加式复习日志**（append-only）：每次复习成功回写后，追加
一条 {deck, card_id, date} 记录（date 为复习发生当天的 ISO 日期）。它是「学习过的
日期」的唯一真源——statistics.study_streak 从它推导连续学习天数，从而修复「以每卡
last_reviewed 快照推导」在少卡/每日全量复习场景下系统性低估连胜的缺陷（单卡连续三
天复习曾恒为 1）。schema_version 从 1 升到 2 以标记该追加项。向后兼容（无数据丢失）：
schema_version 1 的旧账本没有 review_log 键，load 时以空日志读入，statistics 侧据此
回退到旧的 last_reviewed 日期集合推导——旧账本保持旧行为，无需迁移脚本。

    日志增长边界（诚实说明 / 无界增长）：review_log 是纯追加的，每次复习都会永久追加
    一条记录——**没有**任何压实（compaction）、裁剪或上限；study_streak 每次统计都会
    读整份日志并构建完整日期集合（时间复杂度 O(N)，N=历史复习总次数）。对本工具的
    「离线单用户」范围这是可接受的（多年使用规模仍很小），因此有意不做压实/分片，与
    上面的 fsync / 无 .bak 诚实边界一脉相承——如实标注局限，不引入非必要复杂度。

    数据源不变式（诚实说明 / 唯一权威）：当账本存在 v2 review_log 时，它是连续学习
    天数（study_streak）的**唯一权威**日期来源；last_reviewed 仅供展示 / 调度（下次
    到期计算），**绝不**再作为连胜的推导源（避免有损快照重新引入低估缺陷）。
"""

from __future__ import annotations

import json
import os
import tempfile

from .card_model import Card, Deck, ValidationError, build_card, validate_date

# 存盘文件的 schema 版本，便于未来演进时做迁移判断。
# v1 -> v2 迁移：新增顶层 append-only review_log[]（复习日志，学习日期唯一真源）。
# v1 旧账本无该键，load 以空日志读入并由 statistics 回退到 last_reviewed 推导，向后兼容。
STORE_SCHEMA_VERSION = 2

# 默认数据文件名。CLI 层可用 --data-file 覆盖。
DEFAULT_DATA_FILENAME = "flashcards.json"


def default_data_path() -> str:
    """返回默认数据文件的绝对路径：~/.flashcards/flashcards.json。"""
    base = os.path.join(os.path.expanduser("~"), ".flashcards")
    return os.path.join(base, DEFAULT_DATA_FILENAME)


def _atomic_write_json(path: str, payload: dict) -> None:
    """把 payload 以 JSON 崩溃安全地原子写到 path。"""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".flashcards-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)  # 同目录原子替换。
        tmp = None
    finally:
        if tmp is not None and os.path.exists(tmp):
            # 写失败：清理临时文件，绝不破坏旧数据文件。
            try:
                os.remove(tmp)
            except OSError:
                pass
    # 尽力 fsync 目录（重命名的元数据落盘）；不支持的平台安全跳过。
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except (OSError, AttributeError):
        pass  # Windows 等平台不支持目录 fsync，跳过（文件 fsync 已生效）。


class Storage:
    """基于本地 JSON 文件的卡组 / 卡片存储。

    每个卡组各自持有一个持久化的单调 next_card_id 计数器（见模块 docstring）。
    """

    def __init__(self, path: str) -> None:
        if not path or not str(path).strip():
            raise ValidationError("数据文件路径不能为空")
        self.path = os.path.abspath(str(path))

    # ---- 底层读写 ---------------------------------------------------------

    def _read_raw(self) -> dict:
        """读取原始顶层 dict；文件不存在返回空账本；损坏则显式报错。

        向后兼容：schema_version 1 的旧账本没有顶层 review_log 键——读入时补一个
        空列表（不改写磁盘），使上层无需区分新旧账本即可安全消费 review_log。
        """
        if not os.path.exists(self.path):
            return {
                "schema_version": STORE_SCHEMA_VERSION,
                "decks": {},
                "review_log": [],
            }
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"数据文件无法读取或已损坏: {exc}") from exc
        if not isinstance(data, dict) or "decks" not in data:
            raise ValidationError("数据文件结构非法：缺少 decks 顶层键")
        # v1 旧账本缺 review_log（或类型非法）时回退空日志——旧账本零数据丢失。
        if not isinstance(data.get("review_log"), list):
            data["review_log"] = []
        return data

    def load_all(self) -> dict:
        """加载全部卡组，返回 {deck_name: Deck}。"""
        raw = self._read_raw()
        decks = {}
        for name, deck_dict in raw.get("decks", {}).items():
            deck = Deck.from_dict(deck_dict)
            decks[deck.name] = deck
        return decks

    def _save_all(self, decks: dict, review_log=None) -> None:
        """把 {deck_name: Deck} 落盘（崩溃安全原子写）。

        review_log 为 None 时保留磁盘上既有的复习日志（读旧账本→回填），避免任何写
        卡组的操作把追加日志清空；给定时用给定值覆盖（供 append_review 复用）。
        """
        if review_log is None:
            review_log = self._read_raw().get("review_log", [])
        payload = {
            "schema_version": STORE_SCHEMA_VERSION,
            "decks": {name: deck.to_dict() for name, deck in decks.items()},
            "review_log": list(review_log),
        }
        _atomic_write_json(self.path, payload)

    # ---- 复习日志（append-only review_log） -------------------------------

    def review_log(self) -> list:
        """返回顶层 append-only 复习日志（列表，每项 {deck, card_id, date}）。

        v1 旧账本无此键时返回空列表（statistics 侧据此回退旧 last_reviewed 推导）。
        """
        return list(self._read_raw().get("review_log", []))

    def append_review(self, deck_name: str, card_id: int, date: str) -> dict:
        """向复习日志追加一条 {deck, card_id, date} 记录并崩溃安全落盘。

        这是「学习过的日期」的唯一真源（study_streak 据此推导连续天数）。日期经
        ISO 校验；追加是纯增量——读现有日志、拼一条、单次原子写（复用 _atomic_write_json）。
        """
        clean_date = validate_date(date)
        entry = {"deck": str(deck_name), "card_id": int(card_id), "date": clean_date}
        raw = self._read_raw()
        log = raw.get("review_log", [])
        log.append(entry)
        # 单次原子写整个 payload（decks 原样回写 + 追加后的日志），保持崩溃安全一致性。
        payload = {
            "schema_version": STORE_SCHEMA_VERSION,
            "decks": raw.get("decks", {}),
            "review_log": log,
        }
        _atomic_write_json(self.path, payload)
        return entry

    # ---- 卡组操作 ---------------------------------------------------------

    def load_deck(self, name: str) -> Deck:
        """按名加载一个卡组；不存在抛 ValidationError。"""
        decks = self.load_all()
        if name not in decks:
            raise ValidationError(f"卡组不存在: {name!r}")
        return decks[name]

    def create_deck(self, name: str, today: str) -> Deck:
        """新建一个空卡组并落盘；同名已存在抛 ValidationError。"""
        decks = self.load_all()
        deck = Deck(name=name, cards=(), next_card_id=1, created=today)
        if deck.name in decks:
            raise ValidationError(f"卡组已存在: {deck.name!r}")
        decks[deck.name] = deck
        self._save_all(decks)
        return deck

    def deck_names(self):
        """返回全部卡组名（按名称升序）。"""
        return sorted(self.load_all().keys())

    # ---- 卡片操作 ---------------------------------------------------------

    def add_card(self, deck_name: str, front: str, back: str, today: str) -> Card:
        """向指定卡组新增一张卡片，返回新建的卡片。

        消费卡组持久化的 next_card_id 作为新卡 id 并把计数器前进（单调不复用）。
        """
        decks = self.load_all()
        deck = decks.get(deck_name)
        if deck is None:
            raise ValidationError(f"卡组不存在: {deck_name!r}")
        new_id = deck.next_card_id
        card = build_card(new_id=new_id, front=front, back=back, today=today)
        updated = deck.with_cards(
            tuple(deck.cards) + (card,), next_card_id=new_id + 1
        )
        decks[deck_name] = updated
        self._save_all(decks)
        return card

    def delete_card(self, deck_name: str, card_id: int) -> Card:
        """按 id 删除一张卡片，返回被删对象；不回退 next_card_id（单调保持）。"""
        decks = self.load_all()
        deck = decks.get(deck_name)
        if deck is None:
            raise ValidationError(f"卡组不存在: {deck_name!r}")
        target = deck.card_by_id(card_id)  # 不存在会抛 ValidationError。
        remaining = tuple(c for c in deck.cards if c.id != card_id)
        # next_card_id 保持不变——删除当前最大 id 后再 add 不复用该 id。
        decks[deck_name] = deck.with_cards(remaining)
        self._save_all(decks)
        return target

    def update_card(self, deck_name: str, card: Card) -> Card:
        """用给定 card（同 id）替换卡组内对应卡片并落盘（复习后回写用）。"""
        decks = self.load_all()
        deck = decks.get(deck_name)
        if deck is None:
            raise ValidationError(f"卡组不存在: {deck_name!r}")
        found = False
        new_cards = []
        for existing in deck.cards:
            if existing.id == card.id:
                new_cards.append(card)
                found = True
            else:
                new_cards.append(existing)
        if not found:
            raise ValidationError(
                f"卡组 {deck_name!r} 中不存在卡片 id={card.id}，无法更新"
            )
        decks[deck_name] = deck.with_cards(tuple(new_cards))
        self._save_all(decks)
        return card
