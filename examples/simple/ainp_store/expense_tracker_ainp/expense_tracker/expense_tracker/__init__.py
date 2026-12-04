"""expense_tracker —— 离线命令行记账工具。

分层架构（依赖方向由外向内 cli -> stats/export -> ledger -> storage -> budget/recurring/category/model）：
    model    纯领域模型（Transaction、金额精度红线：整数分/Decimal，禁用 float）
    budget   纯领域预算/超支规则（月度+分类上限，STRICT `>` 超支判定；只依赖 model）
    recurring 纯领域定期交易（模板/按月周期跨年翻转/applied 幂等；只依赖 model）
    category  纯领域分类注册表（内置基线+自定义+停用；改名重写引用；只依赖 model）
    storage  本地 JSON 持久化 + 崩溃安全原子写（同目录临时文件 + fsync + os.replace）
    ledger   多账本注册表层（v1.5.0）：ledgers.json 登记账本 + 解析活动账本数据文件 +
             迁移/完整性校验/备份回滚；复用 storage 原子写，单向依赖不成环（不进入 model）
    stats    按月份/分类聚合与收支净额、组合搜索过滤、月度报表环比/同比（纯函数）
    export   交易导出为 CSV/JSON（复用 stats 过滤，同款原子写落盘）
    cli      argparse 子命令 add/list/search/report/monthly/categories/delete/edit/budget/
             export/recurring(含 reminders)/ledger/migrate/chart/archive，退出码 0/1/2

v1.6.0 新增（A1/A2 + B1/B2/B3）：账单提醒（recurring reminders，纯只读）、图表数据序列
（chart monthly/category，整数分）、按年/账本归档（archive year/list，不可变归档文件 +
存储 schema v4->v5 归档登记）。全部追加、向后兼容、完全离线。

v1.7.0 新增（A1-opt1 + FB-1）：`expense_tracker --version` 全局标志（版本号单源自本模块
__version__，经 argparse action=version 在解析期即退出、先于必需子命令校验触发）、search
结果末尾追加 收入合计/支出合计/收支净额 合计行（整数分口径，仅 search 不改 list）。全部
追加、向后兼容、完全离线。

完全离线：仅依赖 Python 标准库，无任何网络访问。
"""

from .ledger import LedgerRegistry
from .model import Transaction, ValidationError, build_transaction
from .storage import Storage, default_data_path

__all__ = [
    "Transaction",
    "ValidationError",
    "build_transaction",
    "Storage",
    "default_data_path",
    "LedgerRegistry",
    "__version__",
]

__version__ = "1.7.0"
