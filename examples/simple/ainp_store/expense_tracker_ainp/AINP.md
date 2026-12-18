---
protocol: AINP v1.0.0
authority: ainp.dev
axiom_0: Human_Sovereignty_and_Wellbeing
name: expense_tracker
version: 1.7.0
summary: 面向个人/家庭的离线命令行记账工具（Python 3，仅标准库）。支持记录支出/收入（金额、分类、日期、备注）、按 id 删除（delete）与按 id 修改金额/分类/日期/备注（edit）、按月份与分类查询汇总统计、组合搜索过滤（search：备注/分类子串关键词、金额区间、日期区间与既有 list 过滤叠加）、月度报表（monthly：收支结余 + 环比 MoM/同比 YoY + 分类支出排行）、月度/分类预算与非阻断超支提醒（budget）、把交易导出为 CSV/JSON（export）、定期交易模板与幂等结算（recurring，按月周期跨年翻转，同月重跑零重复）、分类注册表管理（categories：自定义增删、改名重写历史、内置停用/启用、停用拦截新交易），数据保存在本地 JSON 文件。分层架构（model/budget/recurring/category/storage/stats/export/cli 各自独立模块），金额以整数分/Decimal 表示严禁二进制浮点（区间比较与环比/同比汇总全程整数分）、超支判定用 STRICT `>`，next_id 与 next_template_id 双单调计数器（删除后不复用 id，多账本下每个账本文件各自独立计数），崩溃安全原子写，v1.5.0 新增多账本（ledger：create/switch/list/delete，file-per-ledger，每账本独立数据文件，默认账本沿用 expenses.json 向后兼容）与迁移（migrate：单文件->多账本布局，完整性三元组校验 + 时间戳备份回滚，幂等），账本 schema v4 向后兼容 v3/v2/v1，v1.6.0 新增账单提醒（recurring reminders：纯只读离线 as-of 到期查询）、图表数据序列（chart monthly/category：整数分收支/分类序列，可经 export 落 JSON/CSV）、按年/账本归档（archive year/list：不可变归档文件 + WORM 可查不可改 + storage schema v4→v5 归档登记），v1.7.0 新增 `--version` 全局标志（版本号单源自 __init__::__version__、解析期即退出先于必需子命令校验）与 search 结果末尾合计行（收入合计/支出合计/收支净额，整数分口径，仅 search 不改 list），覆盖各模块的 unittest 测试与中文 README，完全离线不联网。
status: draft
plan_dir: ainp
content_dir: expense_tracker
plan: ainp/expense_tracker.generation.json
report: ainp/expense_tracker.generationreport.json
feedback: ainp/expense_tracker_feedback.generationfeedback.json
---

# expense_tracker

## Project Declaration

`expense_tracker` 是一个面向个人 / 家庭的离线命令行记账工具，用 Python 3
标准库实现，**完全离线、不联网**。它支持记录一笔支出或收入（金额、分类、日期、
备注），**按 id 删除（delete）与按 id 修改金额/分类/日期/备注（edit）**，并能按月份
和分类做查询与汇总统计，数据保存在本地 JSON 文件中。**v1.2.0 新增月度/分类预算与
非阻断超支提醒（budget set/status）、把交易导出为 CSV/JSON（export csv|json）；v1.3.0
新增定期交易模板与幂等结算（recurring add-template/list-templates/remove-template/apply）、
分类注册表管理（categories list/add/rename/disable/enable/remove）**。代码按数据模型 /
预算 / 定期 / 分类 / 存储 / 统计 / 导出 / CLI 八个独立模块分层组织。next_id 与
next_template_id 为两个独立持久化的单调递增计数器——删除后新增不复用已发放过的 id；
超支判定用 STRICT `>`（恰好花到上限不算超支）；定期 apply 幂等（同月重跑零重复，靠
applied 已应用期数集合而非时间戳）；分类改名会就地重写全部历史交易与定期模板的该分类
（自由文本模型下的显式数据变换）；账本 schema v3 向后兼容缺 recurring/categories 键的
v2/v1 旧账本。

- **artifact_type:** code
- **status:** draft（草稿：AI 生成、尚未经人工审阅）
- **risk_level:** low（离线、确定性、仅标准库；个人财务数据只留本地磁盘、不外传、
  无网络、无自动决策）

## Generation Plan

机器可读的计划是 `ainp/expense_tracker.generation.json`。

**目标（brief.goal）：** 生成一个低风险、纯文本的 AINP 项目包——一个面向个人 /
家庭的 Python 3 命令行记账工具，支持添加支出 / 收入、按月份和分类查询与汇总统计、
本地 JSON 文件持久化；代码按数据模型 / 存储 / 统计 / CLI 四个独立模块分层组织，
提供覆盖各模块的自动化测试和中文 README，完全离线不联网。

**内容架构**（根目录 `expense_tracker/`）：

- `expense_tracker/model.py`（F1）—— 纯领域模型层：Transaction 值对象、金额精度
  红线（整数分 / Decimal，禁 float，ROUND_HALF_UP 量化 2 位）、日期 / 分类 / 类型
  校验。无任何 I/O。**v1.2.0 字节未改（纯域层不动）。**
- `expense_tracker/budget.py`（F10，v1.2.0 新增）—— 纯预算领域层：BudgetConfig
  （月度 / 分类预算上限，正整数分，禁 float）、`check_overspend` 用 **STRICT `>`**
  判定超支（恰好等于上限不算超支）、收入不计入支出预算。**只依赖 model、无 I/O。**
- `expense_tracker/recurring.py`（F14，v1.3.0 新增）—— 纯定期交易领域层：
  RecurringTemplate 值对象（正整数分，禁 float）、`next_period` 按月推进含**跨年翻转**
  （2026-12→2027-01）、`due_periods` 返回 anchor..current_month 减去 **applied 已应用
  期数集合**的升序期数（**幂等**：同月重跑零重复）、`materialize` 当月 1 号入账。
  **只依赖 model、无 I/O。**
- `expense_tracker/category.py`（F15，v1.3.0 新增）—— 纯分类注册表领域层：
  CategoryRegistry 在内置基线上叠加 custom/disabled；内置**不可删除只可停用**（B5）、
  停用分类**拦截新交易**判定（B6）、自定义增删（B7）、`rename` 返回 (old_key,new_display)
  供存储层**重写全部引用**（B4，大小写-only 改名同桶）。**只依赖 model、无 I/O。**
- `expense_tracker/storage.py`（F2）—— 存储层：本地 JSON 持久化 + 崩溃安全原子写
  （同目录临时文件 + fsync + os.replace）。v1.1.0 新增 `delete(id)` / `edit(id, ...)`
  与**持久化单调 `next_id` 计数器**（删除不回退、向后兼容旧账本）。v1.2.0：schema
  1→2，`load_budget` / `save_budget`。**v1.3.0：schema 2→3，顶层新增可选 recurring
  （`next_template_id` 第二单调计数器 / templates / applied）与 categories（custom /
  disabled）；`load_recurring` / `save_recurring` / `add_template` / `remove_template`
  （清 applied，G2）/ `mark_applied` / `load_categories` / `save_categories` /
  `rename_category`（单次原子写就地重写全部匹配交易与定期模板 category）；save_all 未
  显式给出时保留磁盘已有 budget/recurring/categories、向后兼容缺键的 v2/v1 账本；依赖
  model + budget + recurring + category。**
- `expense_tracker/stats.py`（F3）—— 统计层（纯函数）：按月份 / 按分类聚合、收支
  净额、`--month` + `--category` 组合过滤（B3）。**v1.4.0：`filter_transactions`
  扩展关键词（备注 / 分类子串）+ 金额区间 + 日期区间过滤（B1，均 keyword-only 默认
  None 向后兼容、与既有过滤 AND 叠加）；新增 `monthly_report`（B2，收支结余 + 环比
  MoM / 同比 YoY + 分类支出排行，区间比较与汇总全程整数分、除零守卫）。**
- `expense_tracker/export.py`（F11，v1.2.0 新增）—— 导出层：`export_csv` / `export_json`
  复用 `stats.filter_transactions` 过滤（CSV amount 为 2 位小数字符串、JSON amount 为
  整数分无损）、`write_export` 同款原子写落盘。**依赖 model + stats、不 import cli。**
- `expense_tracker/cli.py`（F4）—— 命令行层：argparse 子命令 add/list/report/
  categories/delete/edit，v1.2.0 新增 budget(set/status) / export(csv|json)，v1.3.0
  新增 recurring(add-template/list-templates/remove-template/apply) 并把 categories 重构
  为 list/add/rename/disable/enable/remove（裸 categories=list 别名，向后兼容），**v1.4.0
  给 list 新增组合搜索标志（`--note`/`--category-contains`/`--amount-min`/`--amount-max`/
  `--from`/`--to`）并新增等价的 `search` 子命令（B1，边界经 model 校验器强制、非法退出 1
  不静默空集）、新增 `monthly` 月度报表子命令（B2）**，
  `main(argv)` 返回退出码 0/1/2（另含 `__init__.py` / `__main__.py`）。add 后非阻断
  超支告警（仍退出 0）**且停用分类拦截新交易（B6，退出 1）**；report 带出预算状态；
  **recurring apply 幂等（同月零重复），经 build_transaction + store.add 唯一记账路径入账，
  不受停用分类拦截（G2）。**
- `tests/test_model.py`（F5）、`tests/test_budget.py`（F12，v1.2.0，超支边界矩阵）、
  `tests/test_recurring.py`（F16，v1.3.0 新增，跨年翻转 + due_periods 幂等 + 多年 span）、
  `tests/test_category.py`（F17，v1.3.0 新增，内置不可删 + 停用拦截 + 改名键与碰撞）、
  `tests/test_storage.py`（F6，用 tempfile 隔离磁盘，v1.1.0 追加 next_id/删改回归、
  v1.2.0 追加预算持久化、v1.3.0 追加 schema v3 向后兼容 + 定期/分类持久化 + 改名重写
  历史与模板）、`tests/test_stats.py`（F7）、`tests/test_export.py`（F13，v1.2.0，过滤
  组合矩阵）、`tests/test_cli.py`（F8，进程内覆盖退出码 0/1/2，v1.1.0 追加 delete/edit、
  v1.2.0 追加 budget/export、v1.3.0 追加 recurring/categories 三退出路径 + B6/G2）——
  每个源模块对应一个 unittest 测试模块。
- `README.md`（F9）—— 中文使用指南（v1.2.0 预算管理 / 数据导出章节；**v1.3.0 新增定期
  交易 / 分类管理章节、schema v3 向后兼容说明**）。

**v1.1.0 演进（MINOR，纯追加）：** 落地 v1.0.0 反馈预留的 delete/edit backlog。
storage 的 `next_id` 从「每次 `max(id)+1` 重算」改为**持久化的单调递增计数器**
（add 消费并前进、delete 不回退、`load` 向后兼容缺失字段的旧账本）；delete/edit
经领域层校验器重跑校验，金额精度红线在编辑路径被重新强制。测试从 57 增至 82（纯追加，
现存 v1.0.0 用例字节不变）。

**v1.2.0 演进（MINOR）：** 落地 v1.1.0 反馈预留的 预算/超支提醒、CSV/JSON 导出 backlog。
新增两个独立模块 `budget.py`（F10，纯域层，只依赖 model）与 `export.py`（F11，依赖
model+stats）及各自测试 F12/F13；storage 账本 schema 1→2 顶层新增可选 `budget` 对象、
新增 `load_budget`/`save_budget`（向后兼容缺 budget 键的 v1 旧账本、绝不丢交易）；cli
新增 budget/export 两个子命令，add 后非阻断超支告警、report 带出预算状态。**两条红线
逐字保留**：金额精度（整数分/Decimal，budget 上限与导出金额一律整数分，CSV 展示经
`cents_to_display` 非 float、JSON 为整数分）与超支的 **STRICT `>`**（恰好等于上限不算
超支）；依赖图保持无环单向 `cli → stats/export → storage → budget/model`，`model.py`
字节未改（纯域层不动）。测试从 82 增至 147（纯追加：新增 test_budget 23 + test_export
20 + test_storage 追加 8 + test_cli 追加 14；现存 v1.1.0 用例字节不变；`python -m pytest -q`
实测 147 passed，逐模块 test_model 24 / test_budget 23 / test_storage 29 / test_stats 14 /
test_export 20 / test_cli 37）。

**v1.3.0 演进（MINOR）：** 新增两个仅依赖 model 的纯域层 `recurring.py`（F14，定期交易
模板 + 按月周期跨年翻转 + due_periods 幂等 applied 集合 + materialize）与 `category.py`
（F15，分类注册表：内置基线不可删除只可停用、自定义增删、改名重写引用）及各自测试
F16/F17；storage 账本 schema 2→3 顶层新增可选 recurring 与 categories 两对象、新增
load/save_recurring、add_template（第二单调计数器 next_template_id）、remove_template（清
applied，G2）、mark_applied、load/save_categories、rename_category（就地原子重写全部匹配
交易与定期模板 category，G4），向后兼容缺键的 v2/v1 旧账本、绝不丢交易；cli 新增 recurring
子命令（apply 幂等，经 build_transaction + store.add 唯一记账路径入账）并把 categories
重构为 CRUD（裸 categories=list 别名向后兼容），add 增加 B6 停用分类拦截新交易（退出 1）。
**两个 Research2 FLAG-FOR-MODIFYSTEP 澄清已定策落地**：G2 = 定期 apply **不**受 B6 停用
分类拦截（模板预授权，若因分类停用而静默丢弃计划入账反是数据完整性隐患）+ remove-template
清 applied；G4 = 改名**同时**重写匹配的定期模板 category（否则下次 apply 用旧名复活）。
**两条红线逐字保留**：金额精度（recurring 金额经 parse_amount_to_cents 为正整数分、apply
经唯一记账路径、materialize 携带整数分，全程无 float）与单向依赖（recurring/category 仅
从 .model 导入，storage→model+budget+recurring+category，cli→domain+storage，AST 复验无环）；
`model.py` 字节未改（纯域层不动）。测试从 147 增至 245（纯追加：新增 test_recurring 33 +
test_category 26 + test_storage 追加 14 + test_cli 追加 25；现存用例字节不变，仅 schema 版本
哨兵断言 2→3 随迁移更新；`python -X utf8 -m pytest -q` 实测 245 passed，逐模块 test_model 24 /
test_budget 23 / test_recurring 33 / test_category 26 / test_storage 43 / test_stats 14 /
test_export 20 / test_cli 62）。

**v1.4.0 演进（MINOR，纯追加、向后兼容）：** 新增两项纯域 + CLI 能力，`model.py` 字节
未改（纯域层不动）、既有测试字节不变（仅追加）。**（B1）组合搜索过滤**：`stats.
filter_transactions` 扩展 6 个 keyword-only 且默认 None 的新参数——`note_contains`（备注
子串关键词）、`category_contains`（分类子串，区别于既有精确 `category`）、`amount_cents_min`
/`amount_cents_max`（**整数分**区间，含端点）、`date_from`/`date_to`（ISO 日期区间，含端点，
按定长零填充字符串字典序即时间序比较），全部与既有 month/category/type 过滤 AND 叠加；cli
给 `list` 挂上同名标志（`--note`/`--category-contains`/`--amount-min`/`--amount-max`/
`--from`/`--to`）并新增语义等价的 `search` 子命令。金额边界经 `parse_amount_to_cents`、日期
边界经 `validate_date` 强制（金额精度红线在检索路径重新强制），区间下界>上界同样应用级拒绝
（退出码 1，不静默返回空集误导）。**（B2）月度报表**：新增 `stats.monthly_report(txns,
month)` 复用 `by_month`（收支结余，整数分）+ `by_category(TYPE_EXPENSE)`（分类支出排行），
计算**环比 MoM**（与上月比，含跨年回卷 2026-01↔2025-12）与**同比 YoY**（与去年同月比），
每项给「差额（整数分）+ 变化率（`Decimal` 计算的 2 位小数百分比字符串，**基期为 0 时为
None=新基线**，除零守卫）」；cli 新增 `monthly` 子命令打印月度报表。**两条红线逐字保留**：
金额精度（B1 区间比较与 B2 环比/同比差额、分类排行汇总全程整数分，百分比经 `Decimal` 非
`float`）与单向依赖（新逻辑落在纯 `stats` 叶层仅依赖 model，cli 只挂标志/子命令，依赖图仍
无环单向 `cli → stats/export → storage → …/model`）。测试从 245 增至 280（纯追加：test_stats
追加 17 [B1 组合过滤 8 + B2 月度报表 9] + test_cli 追加 18 [search/list 标志 11 + monthly 7]；
现存用例字节不变；`python -X utf8 -m pytest -q` 实测 280 passed，逐模块 test_model 24 /
test_budget 23 / test_recurring 33 / test_category 26 / test_storage 43 / test_stats 31 /
test_export 20 / test_cli 80）。

**v1.5.0 演进（MINOR，纯追加、向后兼容）：** 新增「多账本（file-per-ledger）」与「迁移」两大
能力，`model.py` **字节未改**（红线：账本作用域绝不进入领域层，Transaction 不含任何
`ledger_id` 字段）、既有测试仅追加（storage 的 schema 哨兵断言 3→4 随迁移更新）。
**（A1）新模块 `ledger.py`**：store 根目录下的注册表 `ledgers.json` 记
`{schema_version, active_ledger, ledgers:[{name, filename, created_at}]}`；每个账本的交易存于
各自数据文件——默认账本沿用既有 `expenses.json`（向后兼容），其它账本用
`ledger_<name>.json`。**（A2）storage schema 3→4**：账本数据文件顶层形态不变，仅版本号升 4；
原子写从 `Storage` 方法抽为**模块级 `atomic_write_text` 单一实现**，`ledger.py` 复用之（红线：
reuse existing atomic write primitive，单向依赖 `cli → ledger → storage`，storage 不反向依赖
ledger，无环）。**（B1-B4）`ledger` 子命令**：`create`（不自动切换）/`switch`（活动指针）/
`list`（标注活动 + 各账本交易数）/`delete`（确定性离线守卫：拒删活动/非空账本除非 `--force`、
最后一个账本恒拒；非交互，**不用** `sys.io.confirm`）。**（B5）所有既有子命令作用于当前活动
账本**（经注册表解析活动数据文件）；只有默认账本且从不触碰 `ledger`/`migrate` 时**绝不**生成
`ledgers.json`，与旧版逐字节一致。**（B6-B8）`migrate` 子命令**：探测 pre-1.5.0 单文件布局，
就地登记默认账本 + schema 升 4；迁移前后计算**完整性三元组**（交易数 / 金额分**整数**合计 /
交易列表 sha256）并断言相等（B7），原始文件**时间戳备份**、失败自动从备份**回滚**并清除半成品
注册表后中止（B8，原子崩溃安全），`ledgers.json` 已存在时**幂等** no-op。**两条红线逐字保留**：
金额精度（完整性三元组求和全程整数分、禁 `float`）与单向依赖无环。每账本独立的单调
`next_id`/`next_template_id`（各从 1 起、删除不复用）。**（B9，ModifyStep 定向加固）账本名
大小写不敏感碰撞守卫**：NTFS/APFS 默认大小写不敏感，`Work` 与 `work` 推导出的
`ledger_Work.json`/`ledger_work.json` 是同一物理文件——`create()` 用 `casefold()` 比对账本名
与推导文件名，拒绝大小写碰撞，杜绝静默串味/覆盖=财务数据丢失。**（B10）迁移健壮性**：
`integrity_triple` 对缺失/非法 `amount_cents` 的损坏交易映射为 `ValidationError`（CLI 层
干净退出 1），不再逃逸成裸 `KeyError`/traceback。测试从 280 增至 **325**（纯追加：新增
`test_ledger`（多账本 create/switch/list/delete + 守卫 + 大小写碰撞守卫 B9）+ `test_migration`
（迁移完整性/回滚/幂等 + 损坏交易缺 `amount_cents` 映射 ValidationError B10），storage schema
哨兵 3→4，`model.py` 字节冻结校验 `1ba87dcc…` 通过；逐模块 test_model 24 / test_budget 23 /
test_recurring 33 / test_category 26 / test_storage 43 / test_stats 34 / test_export 20 /
test_cli 80 / test_ledger 29 / test_migration 13）。

**v1.6.0 演进（MINOR，纯追加、向后兼容）：** 新增三项能力，`model.py` **字节冻结**（红线：
sha256 `1ba87dcc…` 现读校验通过、账本作用域绝不进入领域层）、既有测试仅追加。**（B1）账单
提醒**：`recurring.py` 新增纯只读离线 as-of 查询 `upcoming`（某日期起将到期未结算的模板期数）
与 `next_unapplied_period`（复用 `due_periods` 减 `applied` 幂等集合），`cli` 新增
`recurring reminders` 子命令——**零存储改动、无后台进程、无网络**。**（B2）图表数据序列**：
`stats.py` 新增 `monthly_series`（按月升序收入/支出/净额）/`category_series`（按分类降序金额），
复用 `by_month`/`by_category`，全程**整数分**；`export.py` 把序列序列化为 JSON（整数分无损）/
CSV（2 位小数字符串）经 `write_export` 崩溃安全原子写落盘；`cli` 新增 `chart` 子命令
（`--format json|csv`）。**（B3/A1/A2）按年归档**：`storage.py` 新增 `archive_path`/
`write_archive`/`read_archive` 归档读写 + **WORM 写守卫（可查不可改）** + STORE_SCHEMA_VERSION
**4→5**（顶层可选 `archive` 登记块，向后兼容缺键旧账本）；`ledger.py` 新增
`archive_year(ledger, year)` 把某账本某年交易搬入**不可变归档文件**并瘦身主账本，前后
`integrity_triple`（交易数 / 金额分**整数**合计 / sha256）断言**无损**、时间戳备份 +
`BaseException` 回滚 + 幂等重跑守卫，主账本 `next_id`/`next_template_id` 单调不回退保持；`cli`
新增 `archive year|list` 子命令。**F1 WORM 高危修复（ModifyStep，数据丢失红线）**：
`archive_year --force` 重归档改为 **WORM 无损**——覆盖前先给既有归档时间戳备份、再按交易 id
**并集合并**（既有归档为权威只增不改），无损校验把既有归档折入基线，回归测试
`test_force_rearchive_after_readd_preserves_prior_archive` 实证先前已归档 id 不丢。**两条红线
逐字保留**：金额精度（归档 / 序列 / 提醒全程整数分、禁 `float`）与单向依赖无环
（`cli → stats/export/ledger → storage → …/model`，`model.py` 叶层字节冻结）。测试从 **325**
增至 **371**（纯追加：新增 `test_archive` / `test_reminders` / `test_chart_series` 三个测试
模块；现存用例字节不变；`python -X utf8 -m unittest discover` 实测 **371 tests OK**，
0 失败 0 错误）。

**v1.7.0 演进（MINOR，纯追加、向后兼容）：** 一次「小项单件 + 一条在范围内的反馈项」演进，
不新增源码模块、`model.py` **字节冻结**（sha256 `1ba87dcc…`）、既有测试仅追加。**（A1-opt1）
`--version` 全局标志**：`cli.py` 的 `_build_parser()` 顶层 parser 挂
`add_argument('--version', action='version', version=f'%(prog)s {__version__}')`，版本号经
`from . import __version__` **单源自** `__init__.py::__version__`（**绝不**在 CLI 硬编码版本字面量）；
`argparse` 的 `_VersionAction` 在**解析期即写 stdout 并 exit 0**，先于 `required=True` 子命令
校验触发，故 `expense_tracker --version` 无需子命令即输出 `expense_tracker 1.7.0` 退出 0
（人裁在 EvolveStep 门选 A1-opt1 标志形态，拒 A1-opt2 子命令形态）。**（FB-1，FB-USER-001）
search 结果合计行**：`_cmd_search` 在逐条明细后经新助手 `_print_search_totals` 对**非空**结果
追加 `收入合计/支出合计/收支净额`——复用 `stats.summary` 在**整数分**上聚合、仅展示时经
`cents_to_display` 转 2 位小数（与 `report`/`monthly` 同口径）；**只 `_cmd_search` 调用、刻意不改
共享的 `_print_transactions`**，故 `list` 输出**逐字节不变**；空集不打印合计。**（B1）单源漂移
守卫测试**：`test_cli.py` 断言 CLI `--version` 输出 == `expense_tracker.__version__`（**动态读取**、
非硬编码副本），把「不得硬编码版本副本」红线变为可执行执法。**两条产物红线逐字保留**：金额精度
（合计经整数分聚合、禁 `float`）与单向依赖无环（`--version` 只读 `__init__` 元数据、`_print_search_totals`
落 `cli` 层复用 `stats` 叶层，无新跨模块边界）。测试从 **371** 增至 **377**（纯追加：`test_cli`
+6 —— `VersionFlagCliTests` 2 例 + `SearchCliTests` 合计行 4 例；现存用例字节不变；
`python -X utf8 -m unittest discover -s tests` 实测 **377 tests OK**，0 失败 0 错误）。

> 注：本节 pytest 计数、下方 Content Artifacts 的 SHA-256 清单（含**新增** `ledger.py` /
> `test_ledger.py` / `test_migration.py` 与**改动**的 `storage.py` / `cli.py` / `__init__.py` /
> `README.md`）由 ReviewFinalize 以 `compute_sha256` 权威工具在定稿源码上真实重算并对账——
> Generate1 草稿阶段不伪造哈希（保持 SOLE-AUTHORITY 语义）。

## Content Artifacts

在 `expense_tracker/` 下真实写入的文件（来自生成报告 `artifacts[]`，附 SHA-256
以便抽查）：

| file | sha256 |
| --- | --- |
| `expense_tracker/expense_tracker/model.py` | `1ba87dcc40406e910700bf7693f72e5f9e4accf6d4a80aeae30e7f9ba2b0a302` |
| `expense_tracker/expense_tracker/budget.py` | `2e1728f496aa4784a14b5ba889b3492c02b80929eb65076c3adb6e6a4045732f` |
| `expense_tracker/expense_tracker/recurring.py` （v1.6.0 改动·B1 提醒） | `6075019449b998332a5e1d37cc891b40a791e34bbf8ad65f898a250bbb38391b` |
| `expense_tracker/expense_tracker/category.py` | `9ceb90e61d0455577f0f02eeb5e5ba9e1706de196ade88fdda1e8c4ec464f41e` |
| `expense_tracker/expense_tracker/storage.py` （v1.6.0 改动·B3 归档+schema5） | `833d60ed56cfe8e2ac2fd1a5ce42f8e426ca0bdacb4475b44e66b96088dd9a68` |
| `expense_tracker/expense_tracker/stats.py` （v1.6.0 改动·B2 序列） | `9fbec570dc58a8b867f50f68b963d074ec8b817558e055db136631dd3d55a6a9` |
| `expense_tracker/expense_tracker/export.py` （v1.6.0 改动·B2 序列化） | `bd7eb8903dea97400f63263913b05b99ede8de1e3c5b55be6581022d727e8541` |
| `expense_tracker/expense_tracker/cli.py` （v1.7.0 改动·--version 标志 + search 合计行） | `ed3ed526ee64dec400eba92a1186a08bd134bfbe30fdee9ac4e90024106ae99c` |
| `expense_tracker/expense_tracker/ledger.py` （v1.5.0 新增·v1.6.0 改动·B3 archive_year） | `983d3d60f8890f53c28bc4b7653af7b0758432e84bc0208ccc80e68b8ce98fec` |
| `expense_tracker/tests/test_model.py` | `93a722aa49de2e29b2340a32eb7024d927e05eb2a79c41d93d8574e217f68e77` |
| `expense_tracker/tests/test_budget.py` | `c34d5460879637e532c3390c187507f8dfeea99aedda24b64ee87cdc4e467260` |
| `expense_tracker/tests/test_recurring.py` | `c3bd41440f78b35552ffdd260c1d9e5b654d1f4084059e18d7f98f1b2acb6cb1` |
| `expense_tracker/tests/test_category.py` | `2e3b22989328287f74a4cad5c5aff0923a1ca4c9ace0c2fe0096d26fa88ffe7a` |
| `expense_tracker/tests/test_storage.py` （v1.6.0 改动·归档测试） | `1bbd0b45459cc6bc4b071d51d557b60814dad09f8acd7cd7374e5a0593e74f82` |
| `expense_tracker/tests/test_stats.py` | `6af9f86bcfe1f4b8e1313cd86aa7530068641418dfdd791a106451dcaa28f771` |
| `expense_tracker/tests/test_export.py` | `904551848ec5a8c59abf5d9a0583842f5c5b2ca5c8d330b14305cd20c0f4c980` |
| `expense_tracker/tests/test_cli.py` （v1.7.0 改动·--version/合计行测试 +6） | `059dc0b8f8c4f5c7a28d18b96929d7338918f18cec354e25a6419a4fca687070` |
| `expense_tracker/tests/test_ledger.py` （v1.5.0 新增） | `7121e806de3765a4ef15346e26a58a4853a0acf87194eca41b0c07ca4de7ff1d` |
| `expense_tracker/tests/test_migration.py` （v1.5.0 新增） | `ff71b2f3c648ccfb4fe7af0e391324e64f4e7f4815a5e207d1a11f920db6b679` |
| `expense_tracker/tests/test_archive.py` （v1.6.0 新增·B3 归档） | `6a719c6222dc448015032190ec2144fa6bf8c0070874f261275d269302ea042c` |
| `expense_tracker/tests/test_reminders.py` （v1.6.0 新增·B1 提醒） | `df95dcb0d6f3b5c63a41a27cf6b971b70b7a147955a81435116efc48fb31a513` |
| `expense_tracker/tests/test_chart_series.py` （v1.6.0 新增·B2 序列） | `9228a0a836bcb0c77a27216885cbe7309af45d3a9e70e59ad61bd84771725211` |
| `expense_tracker/README.md` （v1.7.0 改动·--version/合计行用法） | `4a1acad6a12b8ab5d964f1347cbca33e65025a2a9021f933a69389715700abb5` |

> 说明：内容架构还额外声明了包内的 `__init__.py`（v1.6.0 版本号 1.5.0→1.6.0，公共 API
> 暴露 `LedgerRegistry`）与 `__main__.py` 两个入口文件（P7），二者非哈希抽查登记条目；上表
> 列出的是受哈希抽查登记的主体文件（九层源码 + 十三层测试 + README，共 **23** 个，与
> `generationreport.json` 的 `artifacts[A1..A23]` 一一对应）。**本轮 v1.6.0 改动 `storage.py` /
> `stats.py` / `export.py` / `cli.py` / `recurring.py` / `ledger.py` / `test_storage.py` 七个
> 文件，新增 `test_archive.py` / `test_reminders.py` / `test_chart_series.py` 三个测试文件
> （A21-A23）；其余文件字节未改故沿用原哈希，`model.py` 字节冻结 `1ba87dcc…` 现读校验通过。**
> **ReviewFinalize 已以 `compute_sha256`（SOLE-AUTHORITY）在定稿源码上真实重算全部 23 条
> `artifacts[].sha256` 与 `plan_ref.sha256` 并对账，`python -X utf8 tool_dirs/ainp_project_check.py
> --json <product_dir>` 返回 **退出码 0**（fail:0 / warn:0 / info:2，R3/R8/R10 全清）；版本
> 1.5.0→1.6.0 已在 AINP.md frontmatter、`generation.json`、`generationreport.json` 的
> `content_id` 与 `__init__.py` 间同步一致。**
>
> **v1.7.0 本轮改动 `cli.py`（A4）/ `test_cli.py`（A8）/ `README.md`（A9）三个文件（`__init__.py`
> 版本 1.6.0→1.7.0，非哈希抽查登记条目故不入上表）；Generate1 已以 `compute_sha256`
> （SOLE-AUTHORITY）在落盘源码上真实重算该三条 `artifacts[].sha256` 与 `plan_ref.sha256`、
> `ainp_rehash --check` 返回退出码 0（零陈旧哈希）；其余文件字节未改故沿用原哈希，`model.py`
> 字节冻结 `1ba87dcc…` 现读校验通过。版本 1.6.0→1.7.0 已在 AINP.md frontmatter、`generation.json`、
> `generationreport.json` 的 `content_id` 与 `__init__.py` 间同步一致（ReviewFinalize 定稿再复证一遍）。**

## Feedback Loop

代理自评（agent-source self-review）是
`ainp/expense_tracker_feedback.generationfeedback.json`。

当前结论：**accept**——`overall.conformant=true`（3/3 个 fail 级验收标准
AC1/AC2/AC3 通过，并有一次绿灯的 325 个 pytest 运行为证；披露门由已记录的披露证据
满足），无阻塞性未决问题。v1.1.0 已落地 delete/edit backlog、v1.2.0 已落地预算/导出
backlog、v1.3.0 已落地定期交易 / 分类注册表两大能力、v1.4.0 已落地组合搜索过滤（search）
与月度报表 环比/同比 + 分类支出排行（monthly）两大能力；**本轮 v1.5.0 进一步新增「多账本
（ledger：create/switch/list/delete，file-per-ledger，每账本独立数据文件）」与「迁移
（migrate：单文件→多账本布局，完整性三元组 + 时间戳备份回滚，幂等）」两大能力**（新增
`ledger.py`，storage schema 3→4、原子写抽为模块级 `atomic_write_text` 单一实现供 ledger 复用，
cli 新增 `ledger`/`migrate` 子命令、既有子命令作用于当前活动账本；ModifyStep 定向加固：账本名
大小写不敏感碰撞守卫防 NTFS/APFS 静默覆盖 B9、损坏交易缺 `amount_cents` 干净映射
`ValidationError` 退出 1 B10）。剩余未来可选演进（`apply` 崩溃窗口收敛为单原子事务、
`catch-up` 可选 skip 模式、rename `--merge` 语义、注册表写与 schema 升版之间的窄非原子窗口
收敛为单事务等）登记为非阻塞待办（SUGGEST），不在本次 v1.5.0 范围内。

## How To Validate

先进入含本文件的包根目录。若保留了 SoulBot 仓库的原始目录结构，
可直接调用 AINP Creator 包中的校验脚本。

```bash
python -B "../../aiap_store/soulbot_ainp_creator_evolution_aiap/tool_dirs/ainp_project_check.py" --json .
```

若已单独复制本包，请把引号内的完整路径替换为兼容 AINP v1.0.0 的
Creator 中 `ainp_project_check.py` 的实际路径。保留末尾的 `.`，它指向当前包。
校验范围包括包结构和本地证据的一致性，不运行项目程序或测试。

## Honesty Boundary

本包的本地 AINP 套件只检查结构与声明。通过检查并不代表内容「legally-safe」、
「rights-verified」或「content-trusted」：`ainp_validate.py` 只校验计划结构与声明，
从不断言绝对安全；`ainp_report_check.py` 把报告视为证据容器而非绝对真理，只证明
报告结构与「计划↔报告」一致性；SHA-256 哈希只证明可重算的完整性，不证明可信。
AINP.md 本身不是信任凭证——发布证据的门禁委托给 `ainp_release_check.py`。此外，本
流水线只验证结构 / 内容存在性 / 哈希完整性 / 测试真实通过，**不**验证记账逻辑对所有
输入的穷尽数值正确性；status 保持 `draft`，投入非内部草稿用途前需人工审阅。
