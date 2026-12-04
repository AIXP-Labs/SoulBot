"""账本注册表层（ledger）—— 多账本（file-per-ledger）注册、解析与迁移。

v1.5.0 新增能力（A1/A2 + B1..B8）。核心思想：**一个 store 根目录下可容纳多个账本**，
每个账本的交易存在各自独立的数据文件里；一个位于 store 根目录的注册表文件 ``ledgers.json``
记录 { schema_version, active_ledger, ledgers:[{name, filename, created_at}] }。

    - 默认账本（name="default"）**沿用既有的 expenses.json 文件名**（向后兼容——历史用户的
      账本无需搬动即可继续使用）；
    - 其它账本使用 ``ledger_<name>.json``。

依赖方向（单向无环，红线）：``cli -> ledger -> storage``。ledger 复用 storage 的模块级
原子写 :func:`storage.atomic_write_text` 与 ``STORE_SCHEMA_VERSION``，storage **绝不**反向
依赖 ledger。账本作用域完全落在「存储/注册表层」，**绝不进入 model**——Transaction 不含任何
ledger_id 字段（红线：model.py 字节冻结、领域层不感知多账本）。

金额精度红线：迁移完整性三元组的金额求和一律用「整数分」(int)，绝不经由 float。
崩溃安全红线：注册表写盘与迁移升版都走 storage 的同目录临时文件 + fsync + os.replace 原子写。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .model import ValidationError
from .storage import (
    DEFAULT_DATA_FILENAME,
    MULTI_LEDGER_BASELINE_SCHEMA,
    STORE_SCHEMA_VERSION,
    Storage,
    archive_exists,
    archive_path,
    archive_relpath,
    atomic_write_text,
    read_archive,
    write_archive,
)

# 注册表文件名（位于 store 根目录，与各账本数据文件同级）。
LEDGER_REGISTRY_FILENAME = "ledgers.json"
# 注册表 schema 版本（与账本数据文件当前写盘 schema 对齐——v1.6.0 归档登记升到 5）。
LEDGER_SCHEMA_VERSION = 5
# 默认账本名（沿用既有 expenses.json 文件名，向后兼容）。
DEFAULT_LEDGER_NAME = "default"

# 账本名约束：字母开头/数字，随后允许 字母/数字/下划线/连字符，长度 1..40。
# 严格白名单——账本名会被拼进文件名 ledger_<name>.json，必须文件系统安全且不含路径分隔符
# 或 '..' 遍历（安全红线：绝不让账本名越出 store 根目录）。
_LEDGER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")

# 归档年份约束：恰好 4 位数字（YYYY）。归档文件名 archive/<ledger>_<year>.json 会拼入 year，
# 必须文件系统安全且与 Transaction.date 前四位（date[:4]）一致。
_ARCHIVE_YEAR_RE = re.compile(r"^\d{4}$")


def validate_archive_year(raw: str) -> str:
    """校验并返回归档年份字符串（恰好 4 位数字 YYYY）。

    Raises:
        ValidationError: 年份为空或不是 4 位数字时。
    """
    if raw is None or str(raw).strip() == "":
        raise ValidationError("归档年份不能为空")
    text = str(raw).strip()
    if not _ARCHIVE_YEAR_RE.match(text):
        raise ValidationError(f"归档年份必须是 4 位数字 YYYY: {raw!r}")
    return text


class LedgerMigrationError(ValidationError):
    """迁移失败（完整性三元组不一致、备份/回滚异常等）。

    继承 ValidationError，因此 CLI 层现有的 except ValidationError 会把它映射为退出码 1
    （应用级拒绝）。抛出前迁移逻辑已尽力从备份回滚数据文件并清除半成品注册表。
    """


def validate_ledger_name(raw: str) -> str:
    """校验并返回规范化后的账本名（仅裁剪两端空白，大小写敏感保留）。

    Raises:
        ValidationError: 名字为空、含非法字符、或超长时。
    """
    if raw is None or str(raw).strip() == "":
        raise ValidationError("账本名不能为空")
    text = str(raw).strip()
    if not _LEDGER_NAME_RE.match(text):
        raise ValidationError(
            f"账本名非法: {raw!r}（只允许字母/数字/下划线/连字符，需字母或数字开头，<=40 字符）"
        )
    return text


def ledger_filename(name: str, default_filename: str) -> str:
    """由账本名推导其数据文件名。

    默认账本沿用 default_filename（通常 expenses.json，向后兼容）；其余账本用
    ledger_<name>.json。name 已由 :func:`validate_ledger_name` 保证文件系统安全。
    """
    if name == DEFAULT_LEDGER_NAME:
        return default_filename
    return f"ledger_{name}.json"


def integrity_triple(transactions_raw: List[dict]) -> Dict[str, object]:
    """计算交易列表的完整性三元组（B7）：{transaction_count, sum_of_amount_cents, sha256}。

    - transaction_count：交易条数；
    - sum_of_amount_cents：金额分之**整数**求和（金额精度红线——绝不用 float）；
    - sha256：交易列表**规范序列化**（sort_keys + 紧凑分隔符）后的 SHA-256 十六进制。

    迁移前后各算一次并断言相等，从而证明「升版/登记账本」没有动过任何一笔交易数据。
    """
    canonical = json.dumps(
        transactions_raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    total = 0
    for item in transactions_raw:
        # 直接取存盘的整数分；缺字段/非法值映射为 ValidationError（CLI 层 except
        # ValidationError -> 干净退出 1），绝不让裸 KeyError/TypeError/ValueError 逃逸成
        # 难看的 traceback（金额精度红线 + 损坏账本 -> ValidationError -> 退出1 约定）。
        try:
            total += int(item["amount_cents"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(
                f"账本数据文件结构非法：交易缺少/非法 amount_cents ({exc})"
            ) from exc
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {
        "transaction_count": len(transactions_raw),
        "sum_of_amount_cents": total,
        "sha256": digest,
    }


@dataclass(frozen=True)
class LedgerEntry:
    """注册表中的一条账本记录（不可变值对象）。

    v1.6.0（A1）新增**可选**的 ``archived`` 归档登记元数据：一个只增不改的元组，每项是一条
    归档记录 {year, filename, transaction_count, sum_of_amount_cents, sha256, archived_at}。
    向后兼容——v4/v5 旧注册表缺 ``archived`` 键时读为空元组 ``()``；to_dict 仅在**非空**时才
    写出 ``archived`` 键，因此从不产生归档的注册表其条目形态与 v1.5.0 逐字节一致（纯追加）。
    """

    name: str
    filename: str
    created_at: str
    archived: tuple = ()

    def to_dict(self) -> dict:
        data: dict = {
            "name": self.name,
            "filename": self.filename,
            "created_at": self.created_at,
        }
        # 可选字段：仅非空时写出，保证无归档的注册表条目与 v1.5.0 形态一致（纯追加、向后兼容）。
        if self.archived:
            data["archived"] = [dict(item) for item in self.archived]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "LedgerEntry":
        try:
            raw_archived = data.get("archived", [])
            if not isinstance(raw_archived, list):
                raise ValidationError("账本注册表记录 archived 字段非法：不是列表")
            archived = tuple(dict(item) for item in raw_archived)
            return cls(
                name=str(data["name"]),
                filename=str(data["filename"]),
                created_at=str(data.get("created_at", "")),
                archived=archived,
            )
        except (KeyError, TypeError) as exc:
            raise ValidationError(f"账本注册表记录字段非法: {exc}") from exc


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class LedgerRegistry:
    """多账本注册表管理器：解析活动账本数据文件、增删改账本、执行迁移。

    以 ``base_dir``（store 根目录）+ ``default_filename``（默认账本数据文件名）构造。
    CLI 层用 ``--data-file`` 时，base_dir=该文件所在目录、default_filename=该文件名——因此
    多账本作用域相对于用户指定的数据文件生效（测试用临时目录亦然）。

    向后兼容铁律：**当 ledgers.json 不存在时**，:meth:`resolve_active_data_path` 直接返回
    ``base_dir/default_filename``（与 v1.4.0 单文件行为逐字节一致），并且**普通命令不会隐式
    创建注册表**——只有 ledger/migrate 命令才会写 ledgers.json。
    """

    def __init__(self, base_dir: str, default_filename: str = DEFAULT_DATA_FILENAME):
        if not base_dir or not str(base_dir).strip():
            raise ValidationError("账本根目录不能为空")
        if not default_filename or not str(default_filename).strip():
            raise ValidationError("默认账本文件名不能为空")
        self.base_dir = os.path.abspath(str(base_dir))
        self.default_filename = str(default_filename)

    # ---- 路径 --------------------------------------------------------------

    @property
    def registry_path(self) -> str:
        return os.path.join(self.base_dir, LEDGER_REGISTRY_FILENAME)

    def data_path_for(self, entry: LedgerEntry) -> str:
        return os.path.join(self.base_dir, entry.filename)

    def exists(self) -> bool:
        return os.path.exists(self.registry_path)

    # ---- 读 ----------------------------------------------------------------

    def _read_registry_raw(self) -> Optional[dict]:
        """读取 ledgers.json 顶层对象；不存在 -> None；损坏 -> ValidationError。"""
        if not self.exists():
            return None
        try:
            with open(self.registry_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"账本注册表读取/解析失败: {exc}") from exc
        if not isinstance(data, dict) or "ledgers" not in data:
            raise ValidationError("账本注册表结构非法：缺少 ledgers 字段")
        if not isinstance(data.get("ledgers"), list):
            raise ValidationError("账本注册表结构非法：ledgers 不是列表")
        return data

    def read(self) -> Optional[Tuple[str, List[LedgerEntry]]]:
        """返回 (active_ledger, entries)；注册表不存在 -> None。"""
        data = self._read_registry_raw()
        if data is None:
            return None
        entries = [LedgerEntry.from_dict(e) for e in data["ledgers"]]
        active = str(data.get("active_ledger") or "")
        if not entries:
            raise ValidationError("账本注册表结构非法：ledgers 为空")
        names = {e.name for e in entries}
        if active not in names:
            raise ValidationError(
                f"账本注册表结构非法：active_ledger={active!r} 不在已登记账本中"
            )
        return active, entries

    @staticmethod
    def _read_data_raw(path: str) -> dict:
        """读取某账本数据文件顶层对象；不存在 -> 空账本等价结构；损坏 -> ValidationError。"""
        if not os.path.exists(path):
            return {"transactions": []}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"账本数据文件读取/解析失败: {exc}") from exc
        if not isinstance(data, dict) or "transactions" not in data:
            raise ValidationError("账本数据文件结构非法：缺少 transactions 字段")
        if not isinstance(data.get("transactions"), list):
            raise ValidationError("账本数据文件结构非法：transactions 不是列表")
        return data

    def _count_transactions(self, path: str) -> int:
        """统计某账本数据文件的交易条数（不构造 Transaction，避免依赖 storage 领域校验）。"""
        return len(self._read_data_raw(path).get("transactions", []))

    # ---- 写 ----------------------------------------------------------------

    def _write_registry(self, active: str, entries: List[LedgerEntry]) -> None:
        payload = {
            "schema_version": LEDGER_SCHEMA_VERSION,
            "active_ledger": active,
            "ledgers": [e.to_dict() for e in entries],
        }
        atomic_write_text(
            self.registry_path, json.dumps(payload, ensure_ascii=False, indent=2)
        )

    def ensure_initialized(self) -> Tuple[str, List[LedgerEntry]]:
        """确保注册表存在：不存在则以默认账本（指向 default_filename）就地登记。

        这是 ledger create/switch/delete/list 的轻量前置——**只新建 ledgers.json**，绝不触碰
        既有数据文件（纯追加，天然安全）。区别于 migrate：migrate 是显式、带完整性校验 +
        备份 + 升版的审计路径（B6/B7/B8）。
        """
        current = self.read()
        if current is not None:
            return current
        entries = [
            LedgerEntry(DEFAULT_LEDGER_NAME, self.default_filename, _now_iso())
        ]
        self._write_registry(DEFAULT_LEDGER_NAME, entries)
        return DEFAULT_LEDGER_NAME, entries

    # ---- 解析活动账本（B5 的核心：普通命令据此定位数据文件）--------------------

    def resolve_active_data_path(self) -> str:
        """返回当前活动账本的数据文件绝对路径。

        注册表不存在 -> 直接返回 base_dir/default_filename（与 v1.4.0 单文件行为逐字节
        一致，且**不创建任何文件**——普通命令保持零副作用向后兼容）。存在 -> 活动账本
        条目对应的数据文件。
        """
        current = self.read()
        if current is None:
            return os.path.join(self.base_dir, self.default_filename)
        active, entries = current
        entry = next((e for e in entries if e.name == active), None)
        if entry is None:  # read() 已保证 active 有效，此处为防御。
            raise ValidationError(f"活动账本 {active!r} 未登记")
        return self.data_path_for(entry)

    # ---- 账本管理（B1..B4）--------------------------------------------------

    def list_ledgers(self) -> List[dict]:
        """列出全部账本（B3）：每项 {name, filename, active, count, created_at}。

        注册表不存在时合成一个隐式默认账本（活动、count 取 default_filename 现有交易数），
        使 `ledger list` 在迁移前也能给出真实概览。
        """
        current = self.read()
        if current is None:
            path = os.path.join(self.base_dir, self.default_filename)
            return [
                {
                    "name": DEFAULT_LEDGER_NAME,
                    "filename": self.default_filename,
                    "active": True,
                    "count": self._count_transactions(path),
                    "created_at": "",
                    "registered": False,
                }
            ]
        active, entries = current
        rows: List[dict] = []
        for entry in entries:
            rows.append(
                {
                    "name": entry.name,
                    "filename": entry.filename,
                    "active": entry.name == active,
                    "count": self._count_transactions(self.data_path_for(entry)),
                    "created_at": entry.created_at,
                    "registered": True,
                }
            )
        return rows

    def create(self, name: str) -> LedgerEntry:
        """创建一个新账本（B1），**不**自动切换为活动账本。

        Raises:
            ValidationError: 名字非法、已存在、或推导出的数据文件名与既有账本冲突时。
        """
        clean = validate_ledger_name(name)
        active, entries = self.ensure_initialized()
        # 大小写不敏感碰撞守卫（安全红线）：NTFS/APFS 默认大小写不敏感——'Work' 与 'work'
        # 推导出的 ledger_Work.json / ledger_work.json 是同一物理文件，若只做大小写敏感比较
        # 会静默串味/覆盖=财务数据丢失。账本名与推导文件名一律用 casefold() 比对。
        if any(e.name.casefold() == clean.casefold() for e in entries):
            raise ValidationError(
                f"账本 [{clean}] 已存在（账本名大小写不敏感，与既有账本碰撞）"
            )
        filename = ledger_filename(clean, self.default_filename)
        if any(e.filename.casefold() == filename.casefold() for e in entries):
            raise ValidationError(
                f"账本 [{clean}] 的数据文件名 {filename} 与既有账本冲突"
                "（大小写不敏感文件系统上会指向同一物理文件、静默覆盖）"
            )
        entry = LedgerEntry(clean, filename, _now_iso())
        self._write_registry(active, list(entries) + [entry])
        return entry

    def switch(self, name: str) -> str:
        """切换当前活动账本（B2）。

        Raises:
            ValidationError: 目标账本未登记时。
        """
        clean = validate_ledger_name(name)
        _active, entries = self.ensure_initialized()
        if not any(e.name == clean for e in entries):
            raise ValidationError(
                f"账本 [{clean}] 不存在（用 ledger create {clean} 先创建）"
            )
        self._write_registry(clean, entries)
        return clean

    def delete(self, name: str, force: bool = False) -> dict:
        """删除一个账本（B4），带确定性离线守卫（非交互，绝不用 sys.io.confirm）。

        守卫：
            - 目标不存在 -> 拒绝；
            - 目标是**最后一个**账本 -> **始终**拒绝（哪怕 --force——删光会破坏解析）；
            - 目标是**当前活动**账本且未给 --force -> 拒绝（应先 switch 或显式 --force）；
            - 目标**非空**（有交易）且未给 --force -> 拒绝。
        给了 --force 时才允许删活动/非空账本；删掉活动账本时把活动指针确定性地改到剩余
        列表的第一个账本。删除成功后尽力移除其数据文件。

        Returns:
            dict: {name, removed_count, reassigned_active(或 None), data_file_removed}。
        """
        clean = validate_ledger_name(name)
        active, entries = self.ensure_initialized()
        target = next((e for e in entries if e.name == clean), None)
        if target is None:
            raise ValidationError(f"账本 [{clean}] 不存在，无法删除")
        if len(entries) == 1:
            raise ValidationError(
                f"账本 [{clean}] 是唯一账本，不能删除（至少保留一个账本）"
            )
        is_active = clean == active
        if is_active and not force:
            raise ValidationError(
                f"账本 [{clean}] 是当前活动账本——请先 switch 到其它账本，或用 --force 强制删除"
            )
        count = self._count_transactions(self.data_path_for(target))
        if count > 0 and not force:
            raise ValidationError(
                f"账本 [{clean}] 非空（{count} 笔交易），用 --force 强制删除以防误删"
            )
        remaining = [e for e in entries if e.name != clean]
        new_active = active
        if is_active:  # 仅在 force 路径可达——把活动指针确定性移到剩余首个。
            new_active = remaining[0].name
        self._write_registry(new_active, remaining)
        # 尽力移除该账本的数据文件（注册表已先落盘，即便此步崩溃也只留孤儿文件、无悬空指针）。
        data_file_removed = False
        data_path = self.data_path_for(target)
        try:
            if os.path.exists(data_path):
                os.remove(data_path)
                data_file_removed = True
        except OSError:
            pass
        return {
            "name": clean,
            "removed_count": count,
            "reassigned_active": new_active if is_active else None,
            "data_file_removed": data_file_removed,
        }

    # ---- 迁移（B6/B7/B8）----------------------------------------------------

    def migrate(self) -> dict:
        """把 pre-1.5.0 单文件布局迁移为多账本布局（B6），带完整性校验（B7）+ 备份回滚（B8）。

        流程：
            1. 若 ledgers.json 已存在 -> **幂等**：直接返回 already_migrated，绝不重复动数据。
            2. 计算迁移前完整性三元组（若默认数据文件存在）。
            3. 把默认数据文件**时间戳备份**（copy2，保留元数据）。
            4. 写 ledgers.json，就地登记默认账本指向既有 default_filename（不搬动数据）。
            5. 把默认数据文件的 schema_version 就地升到 4（顶层其余字段原样保留），再计算迁移后
               完整性三元组并断言与迁移前相等。
            6. 任一步失败/不一致 -> 从备份**恢复**数据文件 + 清除半成品注册表，抛
               LedgerMigrationError（原子、崩溃安全）。

        Returns:
            dict: {status, before, after, backup_path, registry_path, data_file}。
        """
        default_path = os.path.join(self.base_dir, self.default_filename)

        # (1) 幂等：已迁移则无操作。
        current = self.read()
        if current is not None:
            active, entries = current
            return {
                "status": "already_migrated",
                "before": None,
                "after": None,
                "backup_path": None,
                "registry_path": self.registry_path,
                "data_file": default_path,
                "active_ledger": active,
                "ledger_count": len(entries),
            }

        data_exists = os.path.exists(default_path)
        before = None
        backup_path = None

        if data_exists:
            raw = self._read_data_raw(default_path)
            before = integrity_triple(raw.get("transactions", []))
            # (3) 时间戳备份。
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            backup_path = f"{default_path}.bak-{ts}"
            try:
                shutil.copy2(default_path, backup_path)
            except OSError as exc:
                raise LedgerMigrationError(
                    f"迁移中止：备份数据文件失败: {exc}"
                ) from exc

        try:
            # (4) 写注册表（就地登记默认账本，不搬动数据）。
            entries = [
                LedgerEntry(DEFAULT_LEDGER_NAME, self.default_filename, _now_iso())
            ]
            self._write_registry(DEFAULT_LEDGER_NAME, entries)

            after = None
            if data_exists:
                # (5) 就地升 schema 到多账本布局基线（4），顶层其余字段原样保留。
                # 注意（v1.6.0）：这里刻意锚定 MULTI_LEDGER_BASELINE_SCHEMA（4）而非当前写盘
                # 版本 STORE_SCHEMA_VERSION（已升到 5）——单文件->多账本迁移只做「标记受注册表
                # 管理」这一最小、可回滚的一步；v5 归档升版是随后按需（archive/save_all）才施加
                # 的增量。这样 pre-1.5.0 文件迁移后是干净的 v4，且「v4 文件照常可读」红线成立。
                raw["schema_version"] = MULTI_LEDGER_BASELINE_SCHEMA
                atomic_write_text(
                    default_path,
                    json.dumps(raw, ensure_ascii=False, indent=2),
                )
                after_raw = self._read_data_raw(default_path)
                after = integrity_triple(after_raw.get("transactions", []))
                if after != before:
                    raise LedgerMigrationError(
                        "迁移完整性校验失败：交易在迁移前后不一致（已回滚）"
                    )
            return {
                "status": "migrated",
                "before": before,
                "after": after,
                "backup_path": backup_path,
                "registry_path": self.registry_path,
                "data_file": default_path if data_exists else None,
            }
        except BaseException:
            # (6) 回滚：先恢复数据文件，再清除半成品注册表。
            if backup_path and os.path.exists(backup_path):
                try:
                    shutil.copy2(backup_path, default_path)
                except OSError:
                    pass
            try:
                if self.exists():
                    os.remove(self.registry_path)
            except OSError:
                pass
            raise

    # ---- 按年/账本归档（v1.6.0，A2/B3）--------------------------------------

    def archive_year(
        self,
        year: str,
        *,
        force: bool = False,
        allow_current_year: bool = False,
        dry_run: bool = False,
    ) -> dict:
        """把**当前活动账本**中某一年的交易归档到不可变文件，并从主账本瘦身（B3）。

        复用既有原语（红线：reuse existing primitives）：
            - :func:`integrity_triple` 计算被归档子集的完整性三元组（交易数 / 整数分金额合计 /
              交易列表 sha256），并在归档前后各校验一次证明「无损」；
            - storage.:func:`write_archive` 经模块级 atomic_write_text 原子写不可变归档文件
              （写守卫「可查不可改」——已存在且未给 force 则拒绝覆盖）；
            - migrate 同款「时间戳备份 + 失败回滚」保护主账本瘦身这一破坏性写入。

        主账本瘦身用 Storage.save_all 且**显式传入迁移前的 next_id**——单调保护确保
        next_id/next_template_id 计数器**绝不回退**（归档掉大 id 的交易后，再新增也不会复用
        已发放过的 id）；budget/recurring/categories 由 save_all 从盘上原样保留。

        依赖 A1（LedgerEntry.archived 登记）+ A2（不可变归档文件）——两者均已就位。

        **WORM 无损归档（v1.6.0 修复，可查不可改红线）**：``force`` 覆盖既有归档前，先把既有归档
        文件**时间戳备份**（与主账本 ``.bak`` 对称），并把既有归档交易与本次待归档集合**按 id 并集
        合并**——既有归档条目为权威（不可改），本次仅追加未出现过的 id，因此**先前已归档的任何一笔
        交易绝不会被 force 重归档丢弃**。无损校验也随之扩展：把既有归档的交易数/整数分金额合计
        纳入「原始」基线（``原始主账本 + 既有归档`` == ``瘦身后主账本 + 合并归档``），使覆盖丢失
        再也无法被「只核对当前主账本」的旧校验掩盖。

        Args:
            year: 目标年份 YYYY。
            force: 覆盖已存在的归档文件（默认可查不可改，拒绝覆盖）。覆盖时走上述「备份 + 合并」
                无损路径。
            allow_current_year: 允许归档**当前年份**。默认拒绝——归档当前年份会把年内近期交易移出
                活动账本（破坏性瘦身），需调用方显式确认（F4 破坏性操作守卫）。
            dry_run: 仅**预览**（archived_count/remaining_count/integrity），**不做任何写入/备份/瘦身**
                （F4）。返回 status='dry_run' 的预览 dict，零副作用（连注册表都不创建）。

        Returns:
            dict: {status, ledger, year, archived_count, remaining_count, archive_file,
                   backup_path, integrity}；dry_run 时 status='dry_run' 且省略 archive_file/
                   backup_path，另含 current_year/merged_with_existing 两个预览标志。

        Raises:
            ValidationError: 年份非法、归档当前年份未给 allow_current_year、该年无可归档交易、
                或归档文件已存在且未给 force 时。
            LedgerMigrationError: 归档前后完整性不一致时（已从备份回滚主账本 + 恢复既有归档）。
        """
        year = validate_archive_year(year)

        # 只读解析活动账本 + 数据文件路径。**刻意不走 ensure_initialized**（它会写 ledgers.json），
        # 以保证 dry_run 与各守卫拒绝路径零副作用；真正写入前才 ensure_initialized 取注册表条目。
        current = self.read()
        if current is None:
            active = DEFAULT_LEDGER_NAME
            data_path = os.path.join(self.base_dir, self.default_filename)
        else:
            active, entries_ro = current
            entry = next((e for e in entries_ro if e.name == active), None)
            if entry is None:  # read() 已保证 active 有效，此处为防御。
                raise ValidationError(f"活动账本 {active!r} 未登记")
            data_path = self.data_path_for(entry)

        # 当前年份守卫（F4，破坏性操作）：归档当前年份会把年内近期交易移出活动账本——
        # 除非显式 allow_current_year，否则拒绝（确定性离线守卫，不弹交互确认）。
        current_year = datetime.now(timezone.utc).strftime("%Y")
        is_current_year = year == current_year
        if is_current_year and not allow_current_year:
            raise ValidationError(
                f"{year} 是当前年份，归档会把年内近期交易移出活动账本；"
                "如确需归档当前年份请加 --allow-current-year（或先 --dry-run 预览）"
            )

        # 写守卫先行（可查不可改）：归档文件已存在且未 force -> 拒绝（不动任何数据）。
        existing_archive = archive_exists(self.base_dir, active, year)
        if existing_archive and not force:
            raise ValidationError(
                f"账本 [{active}] {year} 年的归档已存在，可查不可改（如确需覆盖请用 --force）"
            )

        store = Storage(data_path)
        all_txns = store.load()
        preserved_next_id = store._load_next_id()  # 迁移前计数器，瘦身时保持不回退。
        to_archive = [t for t in all_txns if t.date[:4] == year]
        to_keep = [t for t in all_txns if t.date[:4] != year]
        if not to_archive:
            raise ValidationError(f"账本 [{active}] 在 {year} 年没有可归档的交易")

        # F1（WORM 无损）：force 覆盖既有归档时，先读出既有归档交易，与本次待归档集合按 id 并集
        # 合并——既有归档条目为权威（不可改），本次仅追加未出现过的 id，先前已归档交易绝不丢失。
        pre_existing_raw: List[dict] = []
        if existing_archive and force:
            pre_existing_raw = list(read_archive(self.base_dir, active, year).get("transactions", []))

        new_archive_raw = [t.to_dict() for t in to_archive]
        merged_raw: List[dict] = list(pre_existing_raw)  # 既有归档在前（权威、只增不改）。
        seen_ids = {item.get("id") for item in pre_existing_raw}
        for item in new_archive_raw:
            if item.get("id") not in seen_ids:
                merged_raw.append(item)
                seen_ids.add(item.get("id"))

        triple = integrity_triple(merged_raw)  # 复用完整性三元组（整数分求和，禁 float）。
        # 既有归档基线（纳入无损校验的「原始」侧）；无既有归档时为零（与旧行为逐字节一致）。
        pre_triple = (
            integrity_triple(pre_existing_raw)
            if pre_existing_raw
            else {"transaction_count": 0, "sum_of_amount_cents": 0}
        )
        original_count = len(all_txns)
        original_sum = sum(t.amount_cents for t in all_txns)  # 整数分，绝不 float。
        # 无损基线：原始主账本 + 既有归档（force-合并时既有归档也计入「原始」侧）。
        expected_count = original_count + pre_triple["transaction_count"]
        expected_sum = original_sum + pre_triple["sum_of_amount_cents"]
        archived_at = _now_iso()

        # dry_run（F4）：仅预览，零写入/零备份/零瘦身/零注册表创建。
        if dry_run:
            return {
                "status": "dry_run",
                "ledger": active,
                "year": year,
                "archived_count": triple["transaction_count"],
                "remaining_count": len(to_keep),
                "current_year": is_current_year,
                "merged_with_existing": bool(pre_existing_raw),
                "integrity": triple,
            }

        # 备份既有归档文件（F1，与主账本 .bak 对称）：force 覆盖不可变归档前先留副本，失败可复原。
        archive_backup_path = None
        existing_archive_path = archive_path(self.base_dir, active, year)
        if existing_archive and force:
            ts_a = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            archive_backup_path = f"{existing_archive_path}.bak-{ts_a}"
            try:
                shutil.copy2(existing_archive_path, archive_backup_path)
            except OSError as exc:
                raise LedgerMigrationError(f"归档中止：备份既有归档文件失败: {exc}") from exc

        # 备份原始主账本（时间戳，copy2 保元数据），复用 migrate 的备份/回滚保护。
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = f"{data_path}.bak-{ts}"
        try:
            shutil.copy2(data_path, backup_path)
        except OSError as exc:
            raise LedgerMigrationError(f"归档中止：备份主账本失败: {exc}") from exc

        # 真正写入前才创建/读取注册表（前面各守卫/ dry_run 保持零副作用）。
        _active, entries = self.ensure_initialized()

        archive_file = None
        try:
            # (1) 写不可变归档文件（写守卫已在上面判过；此处 force 透传做二次守卫）。载荷为**合并后**
            #     的交易集合（既有归档 ∪ 本次），保证 force 覆盖不丢先前已归档交易。
            payload = {
                "schema_version": STORE_SCHEMA_VERSION,
                "ledger": active,
                "year": year,
                "archived_at": archived_at,
                "integrity": triple,
                "transactions": merged_raw,
            }
            archive_file = write_archive(
                self.base_dir, active, year, payload, force=force
            )

            # (2) 回读校验（F3）：把刚写的归档文件读回来，断言其完整性三元组与预期一致，**再**瘦身
            #     主账本——归档是唯一必须「可查不可改」且持久正确的产物，写后必须回读证实。
            readback = read_archive(self.base_dir, active, year)
            if integrity_triple(readback.get("transactions", [])) != triple:
                raise LedgerMigrationError(
                    "归档回读校验失败：写盘归档的完整性三元组与预期不一致（已回滚）"
                )

            # (3) 主账本瘦身：显式传入 preserved_next_id（单调不回退），budget/recurring/
            #     categories 由 save_all 从盘上原样保留（next_template_id 亦随 recurring 保留）。
            store.save_all(to_keep, next_id=preserved_next_id)

            # (4) 无损校验：瘦身后主账本 + 合并归档 == 原始主账本 + 既有归档（交易数 + 整数分合计）。
            kept_after = Storage(data_path).load()
            combined_count = len(kept_after) + triple["transaction_count"]
            combined_sum = (
                sum(t.amount_cents for t in kept_after) + triple["sum_of_amount_cents"]
            )
            if combined_count != expected_count or combined_sum != expected_sum:
                raise LedgerMigrationError(
                    "归档完整性校验失败：归档+主账本 与 原始+既有归档 不一致（已回滚）"
                )

            # (5) 在注册表登记归档元数据（LedgerEntry.archived 只增不改；同年重登记则替换为合并后）。
            registration = {
                "year": year,
                "filename": archive_relpath(active, year),
                "transaction_count": triple["transaction_count"],
                "sum_of_amount_cents": triple["sum_of_amount_cents"],
                "sha256": triple["sha256"],
                "archived_at": archived_at,
            }
            new_entries: List[LedgerEntry] = []
            for e in entries:
                if e.name == active:
                    kept_archived = tuple(
                        a for a in e.archived if a.get("year") != year
                    )
                    new_entries.append(
                        replace(e, archived=kept_archived + (registration,))
                    )
                else:
                    new_entries.append(e)
            self._write_registry(active, new_entries)

            return {
                "status": "archived",
                "ledger": active,
                "year": year,
                "archived_count": triple["transaction_count"],
                "remaining_count": len(kept_after),
                "archive_file": archive_file,
                "backup_path": backup_path,
                "integrity": triple,
            }
        except BaseException:
            # 回滚：先从备份恢复主账本；再复原归档文件——force 覆盖前有备份则从备份复原
            # （既有不可变归档必须原样恢复），否则（首次归档）清除半成品归档文件。
            if os.path.exists(backup_path):
                try:
                    shutil.copy2(backup_path, data_path)
                except OSError:
                    pass
            if archive_backup_path and os.path.exists(archive_backup_path):
                try:
                    shutil.copy2(archive_backup_path, existing_archive_path)
                except OSError:
                    pass
            elif archive_file and os.path.exists(archive_file):
                try:
                    os.remove(archive_file)
                except OSError:
                    pass
            raise

    def list_archives(self) -> List[dict]:
        """列出**当前活动账本**已登记的归档记录（B3 查询侧）。

        注册表不存在 -> 返回空列表（尚无归档，纯只读、零副作用）。每项即 LedgerEntry.archived
        的一条登记 {year, filename, transaction_count, sum_of_amount_cents, sha256, archived_at}，
        按 year 升序返回。
        """
        current = self.read()
        if current is None:
            return []
        active, entries = current
        entry = next((e for e in entries if e.name == active), None)
        if entry is None:
            return []
        return sorted((dict(a) for a in entry.archived), key=lambda a: str(a.get("year")))
