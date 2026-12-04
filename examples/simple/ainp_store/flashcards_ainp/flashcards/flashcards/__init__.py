"""flashcards —— 离线命令行间隔重复（SM-2）记忆卡片工具。

分层架构（依赖方向由外向内）::

    cli -> statistics -> scheduler -> card_model
        \\-> storage --------------> card_model

- card_model : 纯领域层（Card / Deck 值对象、取值域校验）。无 I/O。
- scheduler  : SM-2 类间隔重复算法核心。只依赖 card_model。
- storage    : 本地 JSON 持久化 + 崩溃安全原子写。只依赖 card_model。
- statistics : 学习统计（今日到期 / 连续天数 / 掌握度分布）。只依赖 card_model。
- cli        : argparse 命令行层，聚合以上所有层，退出码 0/1/2。

完全离线：仅依赖 Python 标准库，无任何网络访问。
"""

from __future__ import annotations

from .card_model import (
    Card,
    Deck,
    ValidationError,
    build_card,
    validate_date,
    validate_quality,
)
from .scheduler import due_cards, next_ease, next_interval, review_card
from .statistics import (
    mastery_distribution,
    overall_stats,
    study_streak,
    today_due_count,
)
from .storage import Storage, default_data_path

__version__ = "1.1.0"

__all__ = [
    "Card",
    "Deck",
    "ValidationError",
    "build_card",
    "validate_date",
    "validate_quality",
    "review_card",
    "next_ease",
    "next_interval",
    "due_cards",
    "Storage",
    "default_data_path",
    "today_due_count",
    "study_streak",
    "mastery_distribution",
    "overall_stats",
    "__version__",
]
