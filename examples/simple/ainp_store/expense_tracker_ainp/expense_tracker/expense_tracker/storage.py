"""存储层（storage）。

职责：把交易列表持久化到本地 JSON 文件，并提供崩溃安全的原子写。
依赖方向：storage -> model（只依赖领域层，不依赖 stats/cli）。

崩溃安全原子写（RF-4 / RF-5）：
    1. 在「与目标文件同一目录」内写一个临时文件（tempfile.mkstemp）；
    2. flush + os.fsync 确保数据真正落盘；
    3. os.replace(tmp, target) 做原子替换；
    4. 尽力对「目标所在目录」做一次 fsync，确保重命名（名字→inode 绑定）的目录
       元数据也落盘（RF-2 持久性补齐）。

    os.replace 的原子性只在「同一文件系统 / 同一目录」下成立（RF-5 注意事项），
    因此临时文件必须与目标同目录，绝不能写到系统 /tmp 再跨盘 move。

    持久性局限（RF-2 / RF-3，诚实说明）：
        - 步骤 4 的目录 fsync 只在支持 ``os.O_DIRECTORY`` 的平台（Linux/类 Unix）
          上生效；Windows 不支持打开目录做 fsync，此步会被安全跳过（文件本身的
          fsync 仍然生效）。
        - macOS 上 ``os.fsync`` 不强制刷新驱动器缓存，真正持久需 ``F_FULLFSYNC``；
          出于「跨平台 + 仅标准库 + 完全离线」的范围约束，本工具不做该平台特化。

    完全离线：只用标准库 json / os / tempfile，无任何网络访问。
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import List

from .budget import DEFAULT_BUDGET, BudgetConfig
from .category import CategoryRegistry
from .model import Transaction, ValidationError, normalize_category
from .recurring import RecurringState, RecurringTemplate

# 存盘文件的 schema 版本，便于未来演进时做迁移判断。
# v2（v1.2.0）：顶层新增可选的 budget 对象。向后兼容 v1 账本（缺失 budget -> DEFAULT）。
# v3（v1.3.0）：顶层再新增可选的 recurring（定期交易模板 + applied 幂等集合）与
#   categories（自定义/停用分类注册表）两个对象。向后兼容 v2/v1 账本——缺这两个键的
#   旧账本经 .get 默认读为空 RecurringState / 空 CategoryRegistry，绝不丢失既有交易。
# v4（v1.5.0）：引入「多账本」布局。交易数据文件的**顶层形态不变**（仍是 schema_version
#   + next_id + budget + recurring + categories + transactions）——账本作用域改由 store 根
#   目录下的独立注册表文件 ledgers.json（见 ledger.py）在存储层之上解析，绝不进入 model。
#   schema 从 3 升到 4 只是标记「此账本文件受多账本注册表管理」；v3/v2/v1 旧账本仍可被
#   直接读取（_read_raw 不强校验 schema_version），migrate 命令负责就地登记 + 升版 + 备份。
# v5（v1.6.0，A1）：引入「按年/账本归档」能力。交易数据文件顶层形态仍**不变**——v5 只是
#   标记「此账本受归档登记管理」（归档元数据登记在 ledgers.json 的 LedgerEntry.archived 上，
#   见 ledger.py；归档后的交易搬到 archive/<ledger>_<year>.json 不可变文件，主账本瘦身）。
#   向后兼容铁律：v4/v3/v2/v1 旧账本**照常直接读取**（_read_raw 仍不强校验 schema_version），
#   升版是**按需**的——save_all 写盘时才写当前 STORE_SCHEMA_VERSION，无归档动作的旧文件保持原样。
STORE_SCHEMA_VERSION = 5

# 「单文件 -> 多账本」迁移锚定的布局基线 schema（v1.5.0 引入的多账本布局标记）。migrate 命令
# 只把 pre-1.5.0 单文件账本标记为「受注册表管理」的多账本基线（4），并**不**顺带施加 v5 归档
# 升版——归档是随后按需（archive/save）才施加的增量。这样 pre-1.5.0 文件迁移后仍是最小、可回滚
# 的一步，且「v4 文件照常可读」红线（_read_raw 不强校验版本）在无归档前逐字节成立。
MULTI_LEDGER_BASELINE_SCHEMA = 4

# 归档数据文件的子目录（位于 store 根目录下，与各账本数据文件同级）。
ARCHIVE_SUBDIR = "archive"

# 默认数据文件路径（用户主目录下的隐藏文件）。CLI 层可用 --data-file 覆盖。
DEFAULT_DATA_FILENAME = "expenses.json"


def default_store_dir() -> str:
    """返回默认账本存储根目录 ~/.expense_tracker。

    多账本注册表 ledgers.json 与各账本数据文件（默认账本沿用 expenses.json，其余账本用
    ledger_<name>.json）均位于此目录下（v1.5.0）。
    """
    return os.path.join(os.path.expanduser("~"), ".expense_tracker")


def default_data_path() -> str:
    """返回默认数据文件的绝对路径：~/.expense_tracker/expenses.json。"""
    return os.path.join(default_store_dir(), DEFAULT_DATA_FILENAME)


def atomic_write_text(path: str, text: str) -> None:
    """崩溃安全的原子写（v1.5.0 抽为**模块级单一实现**，storage 与 ledger 共用）。

    步骤：同目录临时文件（tempfile.mkstemp）-> flush + os.fsync -> os.replace 原子替换
    -> 尽力 fsync 目录元数据。os.replace 的原子性只在「同一文件系统 / 同一目录」下成立，
    因此临时文件必须与目标同目录，绝不写系统 /tmp 再跨盘 move（RF-5）。写失败时清理
    临时文件，绝不留半截垃圾。ledger.py 复用本函数写 ledgers.json 与迁移升版，保证注册表
    与账本数据共享同一套崩溃安全语义（红线：reuse existing primitive）。
    """
    target = os.path.abspath(str(path))
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    # 临时文件必须与目标同目录，os.replace 的原子性才成立（RF-5）。
    fd, tmp_path = tempfile.mkstemp(prefix=".expenses-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())  # 确保内容真正落盘再替换。
        os.replace(tmp_path, target)  # 原子替换。
        _fsync_dir(directory)  # RF-2：让重命名的目录元数据也持久化。
    except BaseException:
        # 写失败时清理临时文件，绝不留下半截垃圾。
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _fsync_dir(directory: str) -> None:
    """尽力对目录做一次 fsync，持久化 os.replace 的重命名元数据（RF-2）。

    仅在支持 ``os.O_DIRECTORY`` 的平台（Linux/类 Unix）上生效；Windows 不支持打开目录
    做 fsync，直接安全跳过。任何异常都吞掉——这是「尽力而为」的持久性补齐步骤，绝不能
    因它而让一次成功的写入反而失败。
    """
    dir_flag = getattr(os, "O_DIRECTORY", None)
    if dir_flag is None:  # Windows 等不支持打开目录 fd 的平台。
        return
    try:
        dir_fd = os.open(directory, dir_flag)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            pass


# ---- 归档数据文件（v1.6.0，A2/B3：不可变归档，可查不可改）--------------------
#
# 归档文件按 年/账本 切分，路径为 <store 根>/archive/<ledger>_<year>.json，经**复用**的模块级
# atomic_write_text 崩溃安全落盘；写后**只读**——存储层的写守卫（write-guard）拒绝覆盖已存在的
# 归档文件（除非显式 force），实现「可查不可改」。本层只做低层文件 R/W + 写守卫，绝不计算
# 完整性三元组、不搬动主账本交易（那是 ledger 层的编排职责，保持 storage 只依赖 model 的单向
# 无环依赖：storage 绝不反向 import ledger）。


def archive_relpath(ledger_name: str, year: str) -> str:
    """归档文件相对 store 根目录的路径（登记进注册表用，统一用 '/' 分隔，跨平台稳定）。"""
    return f"{ARCHIVE_SUBDIR}/{ledger_name}_{year}.json"


def archive_path(base_dir: str, ledger_name: str, year: str) -> str:
    """归档文件在磁盘上的绝对路径 <base_dir>/archive/<ledger>_<year>.json。"""
    return os.path.join(
        os.path.abspath(str(base_dir)), ARCHIVE_SUBDIR, f"{ledger_name}_{year}.json"
    )


def archive_exists(base_dir: str, ledger_name: str, year: str) -> bool:
    """该 账本/年份 的归档文件是否已存在（写守卫据此判定「可查不可改」）。"""
    return os.path.exists(archive_path(base_dir, ledger_name, year))


def write_archive(
    base_dir: str,
    ledger_name: str,
    year: str,
    payload: dict,
    *,
    force: bool = False,
) -> str:
    """把归档载荷原子地写到 archive/<ledger>_<year>.json，返回其绝对路径。

    写守卫（可查不可改，A2/B3）：目标归档文件**已存在且未给 force** -> 拒绝覆盖
    （raise ValidationError）。这让归档一经写成即不可变；只有显式 force 才允许覆盖
    （类比 ledger delete / migrate 的确定性离线破坏性守卫）。落盘复用模块级
    :func:`atomic_write_text`（同目录临时文件 + fsync + os.replace + 目录 fsync），
    与账本数据文件共享同一套崩溃安全语义（红线：reuse existing atomic write primitive）。
    """
    path = archive_path(base_dir, ledger_name, year)
    if os.path.exists(path) and not force:
        raise ValidationError(
            f"归档文件已存在，可查不可改: {path}（如确需覆盖请用 --force）"
        )
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
    return path


def read_archive(base_dir: str, ledger_name: str, year: str) -> dict:
    """读取某 账本/年份 的归档文件顶层对象（可查）。

    Raises:
        ValidationError: 文件不存在、非合法 JSON、或结构缺少 transactions 字段时
            （宁可显式报错，也不静默吞掉损坏/缺失的归档数据）。
    """
    path = archive_path(base_dir, ledger_name, year)
    if not os.path.exists(path):
        raise ValidationError(f"归档文件不存在: {path}")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"归档文件读取/解析失败: {exc}") from exc
    if not isinstance(data, dict) or "transactions" not in data:
        raise ValidationError("归档文件结构非法：缺少 transactions 字段")
    if not isinstance(data.get("transactions"), list):
        raise ValidationError("归档文件结构非法：transactions 不是列表")
    return data


class Storage:
    """基于本地 JSON 文件的交易存储。

    文件结构（顶层对象，v4 / v1.5.0——顶层形态与 v3 一致，仅 schema_version 升为 4）::

        {
            "schema_version": 4,
            "next_id": 4,
            "budget": {"monthly_cap_cents": 300000, "category_caps_cents": {...}},
            "recurring": {"next_template_id": 2, "templates": [...], "applied": {...}},
            "categories": {"custom": [...], "disabled": [...]},
            "transactions": [ {...}, {...}, {...} ]
        }

    recurring / categories 是**可选**的顶层对象（v1.3.0 新增）：定期交易模板 + 幂等
    applied 集合、自定义/停用分类注册表。向后兼容 v2/v1 账本——缺这两个键时读为空状态
    （empty RecurringState / empty CategoryRegistry），绝不丢失既有交易/预算数据。
    next_template_id 是**第二个独立的单调递增计数器**（镜像 next_id 语义，advance-only、
    不复用、不与 next_id 共用）。save_all 会保留读到的 recurring/categories（除非显式
    覆盖），因此 add/delete/edit 等只改交易的操作绝不会静默抹掉定期模板或分类注册表。

    next_id 是**持久化的单调递增计数器**（v1.1.0）：每次 add() 消费当前 next_id 作为
    新交易 id，并把 next_id 前进到「已发放过的最大 id + 1」。删除（delete）不会把
    next_id 回退——即使删掉当前最大 id 的交易，再新增也不会复用那个已发放过的 id
    （沿用 v1.0.0 反馈预留的语义）。load() 向后兼容旧账本：优先读取存盘的 next_id，
    缺失或非法时回退到「现存交易最大 id + 1」重算。

    budget 是**可选**的顶层对象（v1.2.0 新增）：月度/分类预算上限。向后兼容 v1 账本
    ——缺失 budget 键时视为 DEFAULT_BUDGET（空预算），绝不丢失既有交易数据。save_all
    会保留读到的 budget（除非显式覆盖），save_budget 只改 budget 而保留交易与 next_id。
    """

    def __init__(self, path: str) -> None:
        if not path or not str(path).strip():
            raise ValidationError("数据文件路径不能为空")
        self.path = os.path.abspath(str(path))

    # ---- 读 ----------------------------------------------------------------

    def _read_raw(self) -> dict:
        """读取账本顶层对象。文件不存在 -> 返回空账本的等价结构。

        Raises:
            ValidationError: 当文件存在但内容不是合法 JSON、或结构不符合预期时
                （宁可显式报错，也不静默吞掉损坏的账本数据）。
        """
        if not os.path.exists(self.path):
            return {
                "schema_version": STORE_SCHEMA_VERSION,
                "transactions": [],
                "budget": DEFAULT_BUDGET.to_dict(),
            }
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError(f"账本文件读取/解析失败: {exc}") from exc
        if not isinstance(data, dict) or "transactions" not in data:
            raise ValidationError("账本文件结构非法：缺少 transactions 字段")
        raw_list = data.get("transactions", [])
        if not isinstance(raw_list, list):
            raise ValidationError("账本文件结构非法：transactions 不是列表")
        return data

    def load(self) -> List[Transaction]:
        """从磁盘读取全部交易。文件不存在 -> 视为空账本（返回空列表）。

        Raises:
            ValidationError: 当文件存在但内容不是合法 JSON、或结构不符合预期时
                （宁可显式报错，也不静默吞掉损坏的账本数据）。
        """
        data = self._read_raw()
        return [Transaction.from_dict(item) for item in data["transactions"]]

    def _load_next_id(self) -> int:
        """读取持久化的 next_id 计数器（v1.1.0 单调递增语义）。

        向后兼容：优先读取存盘的 ``next_id``；缺失或非法（非正整数、或小于「现存
        交易最大 id + 1」）时，回退到「现存交易最大 id + 1」重算，绝不发放会与现存
        记录冲突的 id。空账本从 1 开始。
        """
        data = self._read_raw()
        transactions = [Transaction.from_dict(item) for item in data["transactions"]]
        floor = self._id_floor(transactions)
        raw = data.get("next_id")
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < floor:
            # 旧账本无 next_id、被外部改坏、或落后于现存记录 -> 用安全下界重算。
            return floor
        return raw

    @staticmethod
    def _id_floor(transactions: List[Transaction]) -> int:
        """会与现存交易冲突的最小安全 id 下界（最大 id + 1，空账本为 1）。"""
        if not transactions:
            return 1
        return max(t.id for t in transactions) + 1

    # ---- 写 ----------------------------------------------------------------

    def save_all(
        self,
        transactions: List[Transaction],
        next_id: int | None = None,
        *,
        budget: BudgetConfig | None = None,
        recurring: RecurringState | None = None,
        categories: CategoryRegistry | None = None,
    ) -> None:
        """把整份交易列表原子地写盘。

        Args:
            transactions: 要落盘的交易列表。
            next_id: 要持久化的下一个可用 id。为 None 时回退到「现存记录最大 id + 1」
                （用于不涉及 id 发放的整表重写，如 edit）；调用方（add/delete）应显式
                传入已单调前进的 next_id，以保证删除后不复用 id（v1.1.0 单调语义）。
            budget: 要落盘的预算配置。为 None 时**保留磁盘上现有的 budget**（读盘取值，
                缺失/旧账本则为 DEFAULT_BUDGET）——因此 add/delete/edit 等只改交易的
                操作绝不会静默抹掉用户已设的预算（v1.2.0）。
            recurring: 要落盘的定期交易状态。为 None 时**保留磁盘上现有的 recurring**
                （缺失/旧账本则为空 RecurringState）——因此普通交易操作绝不会抹掉定期
                模板与 applied 幂等集合（v1.3.0）。
            categories: 要落盘的分类注册表。为 None 时**保留磁盘上现有的 categories**
                （缺失/旧账本则为空 CategoryRegistry）——同样避免被普通交易操作抹掉
                （v1.3.0）。

        单调保护：真正落盘的 next_id 取 max(传入值, 现存记录最大 id + 1)，确保它永远
        不会退到会与现存交易冲突的值。
        """
        floor = self._id_floor(transactions)
        persisted_next_id = floor if next_id is None else max(next_id, floor)
        # 各可选顶层对象未显式给出时，保留磁盘上已有值（向后兼容旧账本 -> 空/DEFAULT）。
        effective_budget = self.load_budget() if budget is None else budget
        effective_recurring = (
            self.load_recurring() if recurring is None else recurring
        )
        effective_categories = (
            self.load_categories() if categories is None else categories
        )
        payload = {
            "schema_version": STORE_SCHEMA_VERSION,
            "next_id": persisted_next_id,
            "budget": effective_budget.to_dict(),
            "recurring": effective_recurring.to_dict(),
            "categories": effective_categories.to_dict(),
            "transactions": [t.to_dict() for t in transactions],
        }
        self._atomic_write(json.dumps(payload, ensure_ascii=False, indent=2))

    # ---- 预算（v1.2.0）------------------------------------------------------

    def load_budget(self) -> BudgetConfig:
        """读取账本里的预算配置。

        向后兼容：v1 旧账本（无 budget 键）或文件不存在 -> DEFAULT_BUDGET（空预算），
        绝不因此报错或丢失交易数据。budget 结构非法（如上限非正整数分）时，
        BudgetConfig.from_dict 会抛 ValidationError（宁可显式报错，也不静默吞掉损坏的
        预算配置）。
        """
        data = self._read_raw()
        return BudgetConfig.from_dict(data.get("budget"))

    def save_budget(self, cfg: BudgetConfig) -> None:
        """把预算配置原子地写盘，同时**保留现有的交易与 next_id**。

        只改 budget 一项：先读出现存交易与 next_id，再连同新 budget 一起整表重写。
        因此设置/更新预算绝不会丢失任何交易记录（v1.2.0）。
        """
        existing = self.load()
        preserved_next_id = self._load_next_id()
        self.save_all(existing, next_id=preserved_next_id, budget=cfg)

    # ---- 定期交易（v1.3.0）--------------------------------------------------

    def load_recurring(self) -> RecurringState:
        """读取账本里的定期交易状态（模板 + applied 幂等集合 + next_template_id）。

        向后兼容：v2/v1 旧账本（无 recurring 键）或文件不存在 -> 空 RecurringState
        （next_template_id=1，无模板，无 applied），绝不因此报错或丢失交易数据。结构
        非法（如 templates 不是列表）时 RecurringState.from_dict 会显式抛 ValidationError。
        """
        data = self._read_raw()
        return RecurringState.from_dict(data.get("recurring"))

    def save_recurring(self, state: RecurringState) -> None:
        """把定期交易状态原子地写盘，同时**保留现有交易、next_id、预算、分类注册表**。"""
        existing = self.load()
        preserved_next_id = self._load_next_id()
        self.save_all(existing, next_id=preserved_next_id, recurring=state)

    def add_template(self, template: RecurringTemplate) -> RecurringTemplate:
        """新增一个定期模板并落盘，返回被赋予真实 id 后的模板对象。

        id 取自**第二个独立的单调计数器** next_template_id（镜像 next_id 语义，但完全
        独立、不与 next_id 共用）；落盘时 next_template_id 前进到「新 id + 1」，绝不复用
        已发放过的模板 id。传入模板的 id 会被重新分配（调用方通常传占位 id）。
        """
        from dataclasses import replace  # 局部导入，避免顶层耦合。

        state = self.load_recurring()
        assigned_id = state.next_template_id
        assigned = replace(template, id=assigned_id)
        new_templates = list(state.templates) + [assigned]
        new_state = RecurringState(
            next_template_id=assigned_id + 1,  # 单调前进，绝不回退/复用。
            templates=new_templates,
            applied=dict(state.applied),
        )
        self.save_recurring(new_state)
        return assigned

    def remove_template(self, template_id: int) -> RecurringTemplate:
        """按 id 删除一个定期模板并落盘，返回被删除的模板对象。

        卫生（G2）：一并丢弃 applied['<template_id>']（已应用期数集合），避免 applied
        映射随反复删/加无界增长。next_template_id **不**因删除而回退（与 next_id 同款
        单调语义，避免 id 复用）。

        Raises:
            ValidationError: 当不存在该模板 id 时（应用级拒绝 -> CLI 退出码 1）。
        """
        state = self.load_recurring()
        target = next((t for t in state.templates if t.id == template_id), None)
        if target is None:
            raise ValidationError(
                f"未找到 id={template_id} 的定期模板，无法删除"
            )
        remaining = [t for t in state.templates if t.id != template_id]
        new_applied = {
            tid: periods
            for tid, periods in state.applied.items()
            if tid != str(template_id)
        }
        new_state = RecurringState(
            next_template_id=state.next_template_id,  # 不回退。
            templates=remaining,
            applied=new_applied,
        )
        self.save_recurring(new_state)
        return target

    def mark_applied(self, template_id: int, period: str) -> None:
        """把某模板在某期数上标记为「已应用」并落盘（幂等的持久载体）。

        重复标记同一 (template_id, period) 是幂等的（集合去重，不产生重复项）。这条标记
        紧跟在该期的 store.add 之后写入，把「已入账」的事实持久化——下次 apply 时
        due_periods 会因此期数已在 applied 而排除它，实现同月零重复（B1）。
        """
        state = self.load_recurring()
        key = str(template_id)
        periods = list(state.applied.get(key, []))
        if period not in periods:
            periods.append(period)
        new_applied = dict(state.applied)
        new_applied[key] = periods
        new_state = RecurringState(
            next_template_id=state.next_template_id,
            templates=list(state.templates),
            applied=new_applied,
        )
        self.save_recurring(new_state)

    # ---- 分类注册表（v1.3.0）------------------------------------------------

    def load_categories(self) -> CategoryRegistry:
        """读取账本里的分类注册表（自定义 custom + 停用 disabled；内置基线派生）。

        向后兼容：v2/v1 旧账本（无 categories 键）或文件不存在 -> 空 CategoryRegistry
        （无 custom、无 disabled），绝不报错或丢失交易数据。
        """
        data = self._read_raw()
        return CategoryRegistry.from_dict(data.get("categories"))

    def save_categories(self, registry: CategoryRegistry) -> None:
        """把分类注册表原子地写盘，同时**保留现有交易、next_id、预算、定期状态**。"""
        existing = self.load()
        preserved_next_id = self._load_next_id()
        self.save_all(existing, next_id=preserved_next_id, categories=registry)

    def rename_category(self, old: str, new: str) -> int:
        """分类改名（B4）：注册表改名 + 就地原子重写所有匹配引用，返回被重写的交易数。

        单次原子写内完成三件事，保证历史一致性（自由文本模型下改名=重写全部引用，RF-5）：
            1. 调 category.rename 得到 (新注册表, old_key, new_display)；
            2. 把所有 normalize_category(txn.category)==old_key 的历史交易的 category
               换成 new_display；
            3. **G4**：把所有 normalize_category(tpl.category)==old_key 的定期模板的
               category 一并换成 new_display——否则下次 apply 会用旧名重新入账，把改名
               意图撤销掉（模板与交易同为自由文本引用，必须一起重写）。

        大小写-only 改名（old.casefold()==new.casefold()）：桶键不变，仅把历史交易/模板的
        展示串换成新写法（如 'food' -> 'Food'），不视为碰撞。

        Raises:
            ValidationError: 当 old 不存在、new 非法、或不同键改名与已有分类碰撞时。
        """
        from dataclasses import replace  # 局部导入，避免顶层耦合。
        from .category import rename as _rename

        registry = self.load_categories()
        new_registry, old_key, new_display = _rename(registry, old, new)

        # 就地重写历史交易的 category（归一化键匹配，RF-1）。
        transactions = self.load()
        rewritten = 0
        new_transactions: List[Transaction] = []
        for txn in transactions:
            if normalize_category(txn.category) == old_key:
                new_transactions.append(replace(txn, category=new_display))
                rewritten += 1
            else:
                new_transactions.append(txn)

        # G4：一并重写匹配的定期模板 category（避免下次 apply 复活旧名）。
        state = self.load_recurring()
        new_templates: List[RecurringTemplate] = []
        for tpl in state.templates:
            if normalize_category(tpl.category) == old_key:
                new_templates.append(replace(tpl, category=new_display))
            else:
                new_templates.append(tpl)
        new_state = RecurringState(
            next_template_id=state.next_template_id,
            templates=new_templates,
            applied=dict(state.applied),
        )

        preserved_next_id = self._load_next_id()
        # 单次原子写：交易 + 分类注册表 + 定期模板一起落盘（历史一致性）。
        self.save_all(
            new_transactions,
            next_id=preserved_next_id,
            categories=new_registry,
            recurring=new_state,
        )
        return rewritten

    def add(self, transaction: Transaction) -> Transaction:
        """追加一笔交易并落盘，返回被赋予真实 id 后的交易对象。

        传入的 transaction.id 会被存储层重新分配（调用方通常传占位 id）——分配值取自
        持久化的 next_id 计数器；落盘时 next_id 前进到「新 id + 1」，因此即便之前删除
        过更大的 id，也不会复用已发放过的 id（v1.1.0 单调递增语义）。
        """
        from .model import with_id  # 局部导入，避免与 model 形成顶层循环。

        existing = self.load()
        assigned_id = self._load_next_id()
        assigned = with_id(transaction, assigned_id)
        existing.append(assigned)
        # next_id 前进到「刚发放的 id + 1」，绝不回退（delete 不影响它）。
        self.save_all(existing, next_id=assigned_id + 1)
        return assigned

    def delete(self, transaction_id: int) -> Transaction:
        """按 id 删除一笔交易并落盘，返回被删除的交易对象。

        next_id **不**因删除而回退——删掉当前最大 id 后再新增也不会复用它
        （v1.1.0 单调语义，与 add 配对）。

        Raises:
            ValidationError: 当账本中不存在该 id 时（应用级拒绝 -> CLI 退出码 1）。
        """
        existing = self.load()
        preserved_next_id = self._load_next_id()  # 删除前的计数器，落盘时保持不回退。
        target = next((t for t in existing if t.id == transaction_id), None)
        if target is None:
            raise ValidationError(f"未找到 id={transaction_id} 的交易，无法删除")
        remaining = [t for t in existing if t.id != transaction_id]
        self.save_all(remaining, next_id=preserved_next_id)
        return target

    def edit(
        self,
        transaction_id: int,
        *,
        amount_cents: int | None = None,
        category: str | None = None,
        date: str | None = None,
        note: str | None = None,
    ) -> Transaction:
        """按 id 修改一笔交易的金额/分类/日期/备注，落盘后返回修改后的对象。

        只替换显式传入（非 None）的字段；未传入的字段保持原值。所有字段变更都经由
        model 层的 ``replace``/``__post_init__`` 领域校验重新走一遍——因此金额精度红线
        （正整数分）、日期日历合法性、分类非空/长度等既有规则在编辑路径上被**重新强制**，
        无法绕过。id 与 next_id 均不受编辑影响。

        Args:
            amount_cents: 新的金额（整数分，正数）。None 表示不改。CLI 层负责把用户
                输入的金额字符串经 model.parse_amount_to_cents 解析为整数分后传入。
            category / date / note: 对应字段的新值；None 表示不改。

        Raises:
            ValidationError: 当账本中不存在该 id、或修改后的字段未通过领域校验时
                （应用级拒绝 -> CLI 退出码 1）。
        """
        from dataclasses import replace  # 局部导入，避免顶层耦合 model 内部实现。

        existing = self.load()
        preserved_next_id = self._load_next_id()
        index = next(
            (i for i, t in enumerate(existing) if t.id == transaction_id), None
        )
        if index is None:
            raise ValidationError(f"未找到 id={transaction_id} 的交易，无法修改")
        changes = {}
        if amount_cents is not None:
            changes["amount_cents"] = amount_cents
        if category is not None:
            changes["category"] = category
        if date is not None:
            changes["date"] = date
        if note is not None:
            changes["note"] = note
        if not changes:
            raise ValidationError("edit 至少需要指定一个要修改的字段")
        # replace() 会触发 Transaction.__post_init__ 重跑全部领域校验（含金额精度红线）。
        updated = replace(existing[index], **changes)
        existing[index] = updated
        self.save_all(existing, next_id=preserved_next_id)
        return updated

    def _atomic_write(self, text: str) -> None:
        """崩溃安全的原子写。复用模块级 :func:`atomic_write_text` 单一实现（v1.5.0）。

        实现从 Storage 方法抽为模块级函数后，ledger.py 也复用同一套原子写语义（同目录
        临时文件 + fsync + os.replace + 目录 fsync），避免注册表与账本数据两份实现漂移
        （红线：reuse existing atomic write primitive）。
        """
        atomic_write_text(self.path, text)
