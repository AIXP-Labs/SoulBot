"""分类注册表领域层（category）。

职责：纯领域层的「分类分类法（taxonomy）管理」——在 model.DEFAULT_CATEGORIES 内置
基线之上叠加用户自定义分类（custom）与停用集合（disabled），提供增删改查、启用/停用、
改名等不可变更新操作。**只依赖 model**（category -> model ONLY），不做任何 I/O、不
联网、不读写磁盘，因此可被独立单元测试而无需任何隔离夹具（与 budget.py 同款分层）。

设计要点（对应验收）：
    - B5 内置基线**不可删除、只可停用**（disable/enable）：内置分类是「建议基线」，删除
      会破坏历史一致性，因此对内置调用 remove_custom 会被拒绝（ValidationError），只能
      通过 disable 停用（active=False）。referential-integrity 实践（软删除优于硬删除）。
    - B6 停用的分类**拦截新交易**：is_blocked_for_new_txn / is_active 供 cli 在记账前
      查询；停用分类的新增交易被 cli 拒绝（退出码 1），但历史交易保留（本层只做判定，
      不触碰任何已存交易）。
    - B7 自定义分类的增（add_custom）与删（remove_custom，仅限自定义）。
    - B4 改名（rename）：返回 (old_key, new_display) 供存储层就地重写所有匹配交易的
      category 字段（自由文本模型下，改名=重写全部引用，referential-integrity 佐证）。
      大小写-only 改名（old.casefold()==new.casefold()）被显式支持：桶不变、仅换展示。

依赖方向：category -> model ONLY（不 import storage/cli/recurring，避免上行依赖与环）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

from .model import (
    DEFAULT_CATEGORIES,
    ValidationError,
    normalize_category,
    validate_category,
)

# 内置基线的归一化键集合（RF-1：按 normalize_category 折叠大小写/空白）。
BUILTIN_KEYS: Tuple[str, ...] = tuple(
    normalize_category(c) for c in DEFAULT_CATEGORIES
)
# 内置键 -> 内置展示名（首次出现胜；DEFAULT_CATEGORIES 无重复键，故一一对应）。
_BUILTIN_DISPLAY: Dict[str, str] = {}
for _c in DEFAULT_CATEGORIES:
    _BUILTIN_DISPLAY.setdefault(normalize_category(_c), _c)


@dataclass(frozen=True)
class CategoryEntry:
    """注册表中的一个分类项（不可变值对象）。

    Attributes:
        key: 归一化匹配键（normalize_category 的结果，RF-1 唯一）。
        display: 展示名（validate_category 保留的原始大小写/内部空白）。
        builtin: 是否内置基线（True 则不可删除、只可停用）。
        active: 是否启用（False = 已停用，拦截新交易）。
    """

    key: str
    display: str
    builtin: bool
    active: bool = True


@dataclass
class CategoryRegistry:
    """分类注册表：内置基线 + 自定义（custom）+ 停用集合（disabled）。

    存盘只持久化 custom 展示名列表与 disabled 键集合（内置基线由 DEFAULT_CATEGORIES
    派生、不落盘），因此缺 'categories' 键的旧账本读为空 custom/空 disabled（向后兼容）。

    Attributes:
        custom: 自定义分类展示名列表（键去重，内置键不得混入）。
        disabled: 已停用分类的归一化键集合（可含被停用的内置键）。
    """

    custom: List[str] = field(default_factory=list)
    disabled: Set[str] = field(default_factory=set)

    # ---- 内部：键 -> 展示名的合并视图 --------------------------------------

    def _custom_display_map(self) -> "Dict[str, str]":
        """自定义分类的「键 -> 展示名」（后写覆盖，但 add_custom 已去重）。"""
        result: Dict[str, str] = {}
        for display in self.custom:
            result[normalize_category(display)] = display
        return result

    def _all_display_map(self) -> "Dict[str, str]":
        """全部分类（内置 + 自定义）的「键 -> 展示名」合并视图。"""
        merged: Dict[str, str] = dict(_BUILTIN_DISPLAY)
        merged.update(self._custom_display_map())
        return merged

    # ---- 查询 --------------------------------------------------------------

    def has_key(self, key: str) -> bool:
        """归一化键是否存在于注册表（内置或自定义）。"""
        return key in self._all_display_map()

    def is_builtin(self, key: str) -> bool:
        """归一化键是否为内置基线键。"""
        return key in _BUILTIN_DISPLAY

    def is_active(self, name_or_key: str) -> bool:
        """给定分类展示名或键，判断其是否「已知且启用」。

        未知分类（既不在内置也不在自定义）视为**未知 -> 非启用**（False），供 cli 决定
        是否拦截；停用（键在 disabled）也返回 False。
        """
        key = normalize_category(name_or_key)
        if not self.has_key(key):
            return False
        return key not in self.disabled

    def is_blocked_for_new_txn(self, name_or_key: str) -> bool:
        """新交易是否应因该分类而被拦截（B6）。

        拦截条件：分类已知**但被停用**（键在 disabled）。未知分类**不**在此拦截——保持
        既有「add 可用任意自定义分类字符串」的自由文本语义（B2），仅停用是硬拦截。
        """
        key = normalize_category(name_or_key)
        return self.has_key(key) and key in self.disabled

    def list_entries(self, *, active_only: bool = False) -> List[CategoryEntry]:
        """列出全部分类项（内置在前、按键排序；自定义在后、按键排序）。

        Args:
            active_only: True 时只返回启用（active）的项。
        """
        all_map = self._all_display_map()
        builtin_keys = sorted(k for k in all_map if self.is_builtin(k))
        custom_keys = sorted(k for k in all_map if not self.is_builtin(k))
        entries: List[CategoryEntry] = []
        for key in builtin_keys + custom_keys:
            active = key not in self.disabled
            if active_only and not active:
                continue
            entries.append(
                CategoryEntry(
                    key=key,
                    display=all_map[key],
                    builtin=self.is_builtin(key),
                    active=active,
                )
            )
        return entries

    # ---- 序列化 ------------------------------------------------------------

    def to_dict(self) -> dict:
        """序列化为可 JSON 化的 dict（只落 custom 展示名与 disabled 键；内置派生不落）。"""
        return {
            "custom": list(self.custom),
            "disabled": sorted(self.disabled),
        }

    @classmethod
    def from_dict(cls, data: "dict | None") -> "CategoryRegistry":
        """从存盘 dict 反序列化。

        ``None`` 或缺键 -> 空注册表（无 custom、无 disabled）——这是向后兼容缺
        'categories' 键的旧账本（schema<3）的机制，绝不因此丢失或报错。

        Raises:
            ValidationError: 当结构非法（custom/disabled 不是列表）时。
        """
        if not data:
            return cls()
        if not isinstance(data, dict):
            raise ValidationError("categories 结构非法：不是对象")
        raw_custom = data.get("custom", [])
        if not isinstance(raw_custom, list):
            raise ValidationError("categories.custom 结构非法：不是列表")
        raw_disabled = data.get("disabled", [])
        if not isinstance(raw_disabled, list):
            raise ValidationError("categories.disabled 结构非法：不是列表")
        # custom 展示名去重（按归一化键，首次出现胜），并排除混入的内置键。
        custom: List[str] = []
        seen: Set[str] = set()
        for display in raw_custom:
            key = normalize_category(str(display))
            if key in _BUILTIN_DISPLAY or key in seen:
                continue
            seen.add(key)
            custom.append(str(display))
        disabled = {normalize_category(str(k)) for k in raw_disabled if str(k).strip()}
        return cls(custom=custom, disabled=disabled)


# ---- 不可变更新操作（返回新 CategoryRegistry，纯函数、无 I/O）--------------


def add_custom(reg: CategoryRegistry, display: str) -> CategoryRegistry:
    """新增一个自定义分类（B7）。

    展示名经 validate_category 校验（非空、<=64）。归一化键若已存在（无论内置还是已有
    自定义）-> ValidationError（拒绝重复，避免同键两展示）。返回新的注册表。
    """
    clean = validate_category(display)
    key = normalize_category(clean)
    if key == "":
        raise ValidationError("分类不能为空")
    if reg.has_key(key):
        raise ValidationError(f"分类已存在（键={key!r}），无法重复添加")
    new_custom = list(reg.custom) + [clean]
    return CategoryRegistry(custom=new_custom, disabled=set(reg.disabled))


def remove_custom(reg: CategoryRegistry, name_or_key: str) -> CategoryRegistry:
    """删除一个自定义分类（B7）。内置基线不可删除、只可停用（B5）。

    Raises:
        ValidationError: 当目标是内置分类（提示改用 disable）、或目标不存在时。
    """
    key = normalize_category(name_or_key)
    if reg.is_builtin(key):
        raise ValidationError(
            f"内置分类[{key}]不可删除，只能用 disable 停用"
        )
    custom_map = reg._custom_display_map()
    if key not in custom_map:
        raise ValidationError(f"未找到自定义分类[{key}]，无法删除")
    new_custom = [d for d in reg.custom if normalize_category(d) != key]
    # 删除时一并清掉该键在 disabled 中的残留（避免孤儿停用标记）。
    new_disabled = {k for k in reg.disabled if k != key}
    return CategoryRegistry(custom=new_custom, disabled=new_disabled)


def disable(reg: CategoryRegistry, name_or_key: str) -> CategoryRegistry:
    """停用一个分类（B5/B6）。内置**可停用**（非删除）；自定义亦可停用。

    停用后 is_active 返回 False、is_blocked_for_new_txn 返回 True（拦截新交易）。历史
    交易不受影响（本层不触碰任何交易数据）。

    Raises:
        ValidationError: 当分类不存在时。
    """
    key = normalize_category(name_or_key)
    if not reg.has_key(key):
        raise ValidationError(f"未找到分类[{key}]，无法停用")
    new_disabled = set(reg.disabled)
    new_disabled.add(key)
    return CategoryRegistry(custom=list(reg.custom), disabled=new_disabled)


def enable(reg: CategoryRegistry, name_or_key: str) -> CategoryRegistry:
    """启用（恢复）一个先前被停用的分类（B5）。

    Raises:
        ValidationError: 当分类不存在时。
    """
    key = normalize_category(name_or_key)
    if not reg.has_key(key):
        raise ValidationError(f"未找到分类[{key}]，无法启用")
    new_disabled = {k for k in reg.disabled if k != key}
    return CategoryRegistry(custom=list(reg.custom), disabled=new_disabled)


def rename(
    reg: CategoryRegistry, old: str, new: str
) -> "Tuple[CategoryRegistry, str, str]":
    """改名一个分类（B4）：返回 (新注册表, old_key, new_display)。

    存储层拿到 (old_key, new_display) 后就地重写**所有** category 归一化后等于 old_key 的
    历史交易与定期模板（G4：模板同为自由文本引用，一并重写以免下次 apply 复活旧名）。

    行为约定：
        - old 必须已存在（内置或自定义），否则 ValidationError。
        - new 经 validate_category 校验（非空、<=64）。
        - **大小写-only 改名**（new_key == old_key，如 'food' -> 'Food'）：显式支持，桶
          不变（键相同），仅更新展示名——存储层据此把历史交易的 category 换成新展示串。
        - 不同键的改名若 new_key 已存在（内置或其他自定义）-> ValidationError（拒绝合并，
          --merge 语义留待未来，诚实说明），避免静默把两个分类的历史合到一起。
        - 内置分类改名：保留其内置键不变（键不可变），仅登记一个 custom 展示覆盖 + 重写
          历史交易展示串；因此内置键仍在、仍受 disable/enable 管辖，不会「变成」自定义键。
        - 自定义分类改名（同键，仅换展示）：更新 custom 列表里的展示串。
        - 自定义分类改到一个全新键：把 custom 列表里的旧项替换为新展示串。

    Returns:
        (new_registry, old_key, new_display)
    """
    new_display = validate_category(new)
    old_key = normalize_category(old)
    new_key = normalize_category(new_display)
    if old_key == "" or new_key == "":
        raise ValidationError("分类不能为空")
    if not reg.has_key(old_key):
        raise ValidationError(f"未找到分类[{old_key}]，无法改名")

    # 大小写-only 改名（键不变，仅换展示）。
    if new_key == old_key:
        if reg.is_builtin(old_key):
            # 内置键：用一个同键的 custom 覆盖展示（去掉旧的同键 custom 覆盖再加新的）。
            new_custom = [
                d for d in reg.custom if normalize_category(d) != old_key
            ] + [new_display]
        else:
            new_custom = [
                (new_display if normalize_category(d) == old_key else d)
                for d in reg.custom
            ]
        return (
            CategoryRegistry(custom=new_custom, disabled=set(reg.disabled)),
            old_key,
            new_display,
        )

    # 不同键：拒绝与已有键碰撞（不做静默合并）。
    if reg.has_key(new_key):
        raise ValidationError(
            f"目标分类[{new_key}]已存在，拒绝改名合并（本版本不支持 merge）"
        )

    if reg.is_builtin(old_key):
        # 内置分类改到新键：内置键保留（仍可 disable），额外登记新展示为一个 custom 覆盖，
        # 供存储层把历史交易的展示串换成 new_display；内置键本身不删除、不改。
        new_custom = [
            d for d in reg.custom if normalize_category(d) != new_key
        ] + [new_display]
        new_disabled = set(reg.disabled)
    else:
        # 自定义分类改到新键：替换 custom 列表里的旧项；迁移 disabled 标记（若旧键被停用）。
        new_custom = [
            (new_display if normalize_category(d) == old_key else d)
            for d in reg.custom
        ]
        new_disabled = set(reg.disabled)
        if old_key in new_disabled:
            new_disabled.discard(old_key)
            new_disabled.add(new_key)
    return (
        CategoryRegistry(custom=new_custom, disabled=new_disabled),
        old_key,
        new_display,
    )
