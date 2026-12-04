# expense_tracker —— 离线命令行记账工具

`expense_tracker` 是一个面向个人 / 家庭的命令行记账工具，用 Python 3 标准库实现，
**完全离线、不联网**。它支持记录一笔支出或收入（金额、分类、日期、备注），并能
按月份和分类做查询与汇总统计，数据保存在本地 JSON 文件中。

- **artifact_type:** code
- **status:** draft（草稿：AI 生成、尚未经人工审阅）
- **risk_level:** low（离线、无联网、无个人数据外传、无自动决策）

> 本项目由 SoulBot AINP-creator 流水线自动生成（AI-generated）。这是机器可读的
> 生成披露；纯文本产物中未内嵌人眼可见的水印。

## 依赖与要求

- Python 3.8 及以上。
- 仅使用标准库（`argparse` / `json` / `os` / `tempfile` / `decimal` / `datetime`
  / `unittest`），**无需 pip 安装任何第三方包**。

## 目录结构

```
expense_tracker/            <- 内容根目录（content_dir）
├── expense_tracker/        <- Python 包（分层架构）
│   ├── __init__.py
│   ├── __main__.py         <- 支持 python -m expense_tracker
│   ├── model.py            <- 领域模型层（纯，无 I/O）
│   ├── budget.py           <- 预算/超支领域层（纯，只依赖 model；STRICT `>` 超支判定）
│   ├── recurring.py        <- 定期交易领域层（纯，只依赖 model；按月周期跨年翻转 + applied 幂等）
│   ├── category.py         <- 分类注册表领域层（纯，只依赖 model；内置停用/自定义增删/改名重写引用）
│   ├── storage.py          <- 存储层（本地 JSON + 崩溃安全原子写；schema v3 带 budget/recurring/categories）
│   ├── stats.py            <- 统计层（按月/按分类聚合 + 组合搜索过滤 + 月度报表环比/同比，纯函数）
│   ├── export.py           <- 导出层（CSV/JSON，复用 stats 过滤 + 同款原子写落盘）
│   └── cli.py              <- 命令行层（argparse 子命令 add/list/search/report/monthly/categories/delete/edit/budget/export/recurring，退出码 0/1/2）
├── tests/                  <- 每个源模块对应一个测试模块
│   ├── test_model.py
│   ├── test_budget.py      <- 超支边界矩阵（under/at-cap/over，STRICT `>`）
│   ├── test_recurring.py   <- 跨年翻转 + due_periods 幂等 + 多年 span + 整数分
│   ├── test_category.py    <- 内置不可删 + 停用拦截 + 改名键与碰撞 + 大小写-only
│   ├── test_storage.py     <- 用 tempfile 隔离真实磁盘；schema v3 + budget/定期/分类持久化 + 改名重写历史
│   ├── test_stats.py
│   ├── test_export.py      <- 过滤组合矩阵 + CSV(2 位小数)/JSON(整数分)
│   └── test_cli.py         <- 进程内驱动 main(argv)，覆盖退出码 0/1/2
└── README.md               <- 本文件
```

**分层依赖方向**（由外向内）：`cli → stats/export → storage → budget/recurring/category/model`。
`model`、`budget`、`recurring`、`category` 是无 I/O 的纯领域层（后三者都**只依赖 `model`**），
`stats` 也是纯函数，因此这些层可以无任何夹具地单元测试；`storage` / `export` 的测试用临时
目录隔离，绝不触碰你的真实账本。依赖图无环、方向单一：`export` 依赖 `model`+`stats`，
`storage` 依赖 `model`+`budget`+`recurring`+`category`；`recurring`/`category` 绝不反向依赖
`storage`/`cli`（RL-DEP 单向依赖红线）。

## 安装 / 运行方式

无需安装。在 `expense_tracker/`（内容根目录，即包含上面 `expense_tracker/` 包的那一层）
下直接以模块方式运行：

```
cd path/to/expense_tracker
python -m expense_tracker <子命令> ...
```

账本默认保存在 `~/.expense_tracker/expenses.json`。可用全局参数 `--data-file`
指定其他路径（下面所有示例都可加 `--data-file ./my.json`）。

查看当前包版本用全局标志 `--version`（v1.7.0 新增，A1-opt1）：

```
python -m expense_tracker --version
# 输出： expense_tracker 1.7.0
```

`--version` 无需子命令即可工作（`argparse` 在解析期即打印并退出 0，先于必需子命令校验），
版本号**单源自** `expense_tracker.__version__`（不在 CLI 里硬编码副本，杜绝版本漂移）。

## Usage 使用示例

### 新增一笔交易（add）

```
# 记一笔支出：金额 12.34，分类 food，日期默认今天
python -m expense_tracker add expense 12.34 food

# 记一笔收入：金额 5000，分类 salary，指定日期与备注
python -m expense_tracker add income 5000 salary --date 2026-07-01 --note 七月工资
```

参数：`add {expense|income} <金额> <分类> [--date YYYY-MM-DD] [--note 备注]`。
成功后打印 `已记录 #<id> ...`，退出码 0。

### 列出交易明细（list）

```
# 列出全部
python -m expense_tracker list

# 只看 2026-07、只看 food 分类、只看支出（三个过滤条件可任意组合）
python -m expense_tracker list --month 2026-07 --category food --type expense
```

支出以 `-` 前缀、收入以 `+` 前缀显示；按日期升序排列。

> **v1.4.0 组合搜索过滤**：`list` 现在还接受一组新的过滤标志——`--note <关键词>`（备注
> 子串）、`--category-contains <关键词>`（分类名子串，区别于精确的 `--category`）、
> `--amount-min` / `--amount-max`（金额区间，含端点）、`--from` / `--to`（日期区间，含
> 端点）。这些条件与 `--month` / `--category` / `--type` 是**与（AND）叠加**关系。语义与
> 下面的 `search` 子命令完全一致（`list` 上保留这组标志是为了向后兼容与顺手）。

### 组合搜索过滤（search，v1.4.0）

按**关键词（备注 / 分类子串）+ 金额区间 + 日期区间**组合检索交易，可与既有的
`--month` / `--category` / `--type` 任意叠加（AND）。

```
# 备注含 "rent"（大小写不敏感）
python -m expense_tracker search --note rent

# 分类名含 "food" 子串（命中 food、fast food……，区别于精确 --category food）
python -m expense_tracker search --category-contains food

# 金额在 30.00 ~ 90.00 之间（含端点）
python -m expense_tracker search --amount-min 30 --amount-max 90

# 日期在 2026-07-01 ~ 2026-07-31 之间（含端点）
python -m expense_tracker search --from 2026-07-01 --to 2026-07-31

# 组合叠加：2026-06 月 + 支出 + 分类含 food + 金额上界 50
python -m expense_tracker search --month 2026-06 --type expense --category-contains food --amount-max 50
```

参数：`search [--month YYYY-MM] [--category 分类] [--type expense|income]
[--note 关键词] [--category-contains 关键词] [--amount-min 金额] [--amount-max 金额]
[--from YYYY-MM-DD] [--to YYYY-MM-DD]`。

> **v1.7.0 合计行（FB-USER-001）**：`search` 在逐条明细之后，会在**非空**结果末尾追加一行
> `收入合计 / 支出合计 / 收支净额`（整数分口径，与 `list`/`monthly`/`report` 一致，只在展示
> 时转 2 位小数），便于筛选后直接看总额。合计**只加在 `search`**——`list` 输出保持不变（仍
> 只列逐条明细、不打印合计）；空结果不打印合计（由「无匹配的交易记录」占位提示表达）。

> **边界经校验、非法不静默**：`--amount-min` / `--amount-max` 的金额经 `Decimal` 解析为
> **整数分**（金额精度红线在检索路径重新强制），非正 / 非数值 -> 应用级拒绝退出 **1**；
> `--from` / `--to` 经 ISO 日历日校验（拒 `2026-02-30`）；下界 > 上界（金额或日期）同样
> 退出 **1**——绝不因非法输入而静默返回空集误导你以为没有匹配。关键词匹配对**大小写 /
> 内部空白不敏感**（RF-1 归一化后做子串匹配）。金额区间与日期区间比较**全程整数分 /
> 字符串字典序**，无浮点。

### 汇总统计（report）

```
# 全部汇总（收入合计 / 支出合计 / 收支净额 + 分类明细）
python -m expense_tracker report

# 按月份与分类组合过滤（--month 与 --category 可同时生效）
python -m expense_tracker report --month 2026-07 --category food
```

`report` 输出收入合计、支出合计、收支净额（可为负），以及支出 / 收入各自的分类明细
（按金额降序）。

> **分类一致性说明（RF-1）**：查询与汇总时，分类匹配对**大小写与内部空白不敏感**——
> `Food`、`food`、`food ` 会被视为同一个分类并合并统计，避免同一分类的合计被静默
> 拆成多个桶。你在 `add` 时输入的原始大小写仍会被原样保存与展示（分类明细里取该
> 分类首次出现的写法作为标签）。

### 月度报表（monthly，v1.4.0）

按月汇总收支与结余，并给出**环比（MoM，与上月比）**、**同比（YoY，与去年同月比）**变化，
以及该月的**分类支出排行**。

```
# 生成 2026-07 的月度报表（不给 --month 默认当前月）
python -m expense_tracker monthly --month 2026-07
```

输出示例（金额均为 2 位小数展示，内部整数分运算）：

```
月度报表（2026-07）
  收入合计: 100.00
  支出合计: 105.00
  收支结余: -5.00
  环比 MoM（对照 2026-06）:
    收入: -4900.00 （-98.00%，基期 5000.00）
    支出: -1130.00 （-91.50%，基期 1235.00）
    净额: -3770.00 （-100.13%，基期 3765.00）
  同比 YoY（对照 2025-07）:
    收入: +100.00 （n/a（新基线），基期 0.00）
    支出: +45.00 （75.00%，基期 60.00）
    净额: +55.00 （-91.67%，基期 -60.00）
  分类支出排行:
    1. transport: 80.00
    2. food: 25.00
```

（上例账本：2025-07 支出 60.00；2026-06 收入 5000.00、支出 1200.00+35.00；2026-07 收入
100.00、支出 25.00+80.00。收入 `n/a（新基线）` 出现在**同比**——去年同月无收入、基期为 0；
若某指标两个月都无数据则展示为 `n/a（无数据）`，与「全新出现的正值」区分。）

参数：`monthly [--month YYYY-MM]`（默认当前月；非法月份 -> 退出码 1）。

> **环比 / 同比与除零守卫**：环比对照**上一个月**（正确处理跨年回卷，如 `2026-01` 的上月
> 为 `2025-12`），同比对照**去年同月**（`2026-03` vs `2025-03`）。每项给「差额（整数分）
> + 变化率（2 位小数百分比）」。当**基期为 0**（没有对照月数据）时，百分比展示为
> **`n/a（新基线）`**——这是刻意的除零守卫，不会伪造一个百分比。
>
> **金额精度红线全程整数分**：月度汇总、环比 / 同比的差额、分类支出排行的金额一律以
> **整数分**表示；变化率百分比也经 `decimal.Decimal` 计算（分子分母都是整数分、比值无量纲）
> 并按 `ROUND_HALF_UP` 量化到 2 位小数，**绝不用二进制浮点 `float`**。

### 分类管理（categories，v1.3.0 重构）

`categories` 于 v1.3.0 从「只打印内置基线」重构为完整的**分类注册表管理**，同时**保留
裸 `categories` 作为 `list` 别名**（向后兼容——旧的 `python -m expense_tracker categories`
仍然可用，现在打印内置基线 + 你的自定义分类）。

```
# 列出全部分类（内置基线 + 自定义，标注 [内置]/[自定义] 与是否 [已停用]）
python -m expense_tracker categories            # 裸形式=list 别名
python -m expense_tracker categories list

# 新增一个自定义分类
python -m expense_tracker categories add 订阅服务

# 改名（就地重写所有历史交易与定期模板里的该分类——见下方说明）
python -m expense_tracker categories rename food 餐饮

# 停用 / 启用一个分类（内置只能停用不能删除）
python -m expense_tracker categories disable food
python -m expense_tracker categories enable food

# 删除一个自定义分类（内置不可删，只能 disable）
python -m expense_tracker categories remove 订阅服务
```

内置基线仍是 10 个建议分类（房租 / 水电 / 保险 / 餐饮 / 交通 / 购物 / 医疗 / 娱乐 /
工资 / 其他收入）；`add` 记账时你仍可用**任意**自定义分类字符串（自由文本，未显式登记
的分类不会被拦截）。

> **内置不可删除、只可停用（B5）**：内置分类是「建议基线」，删除会破坏历史一致性，因此
> 对内置调用 `remove` 会被拒绝（退出码 1）——请改用 `disable` 停用（软删除，可 `enable`
> 恢复）。
>
> **停用拦截新交易（B6）**：一个分类被 `disable` 后，用它 `add` 一笔**新**交易会被应用级
> 拒绝（退出码 1）；但**历史交易保留**（仍可 `list` / `report` / `export`），且**定期 `apply`
> 不受此拦截**（模板是预授权的记账意图，见下方 G2 说明）。
>
> **改名重写历史（B4，显式数据变换）**：`rename` 会在**单次崩溃安全原子写**内，把所有
> 归一化后等于旧分类的**历史交易**与**定期模板**的 `category` 字段一并换成新名字（自由
> 文本模型下改名=重写全部引用，保证按分类聚合的历史一致性）。大小写-only 改名（如
> `food` → `Food`）视为同一个桶、仅更新展示写法。若新名字与另一个已存在分类同名，改名
> 会被拒绝（退出码 1，本版本不支持合并 merge）。改名对大小写 / 内部空白不敏感（RF-1）。

### 按 id 删除一笔交易（delete）

```
# 删除 id 为 3 的交易（id 见 list 输出的 #<id>）
python -m expense_tracker delete 3
```

参数：`delete <id>`（正整数）。成功后打印 `已删除 #<id> ...`，退出码 0。

> **单调 id 语义（重要）**：删除**不会**让 id 回退。`next_id` 是持久化的单调递增
> 计数器——即使你删掉当前最大 id 的交易，之后新增也会拿到一个更大的**全新** id，
> 绝不复用已发放过的 id（避免历史引用被静默指向不同的交易）。

### 按 id 修改一笔交易（edit）

```
# 修改 id=1 的金额与分类（其余字段保持不变）
python -m expense_tracker edit 1 --amount 50.00 --category transport

# 修改日期与备注；传空串可清空备注
python -m expense_tracker edit 1 --date 2026-08-15 --note "报销已到账"
```

参数：`edit <id> [--amount 金额] [--category 分类] [--date YYYY-MM-DD] [--note 备注]`。
至少要给一个 `--amount` / `--category` / `--date` / `--note`，否则视为应用级拒绝
（退出码 1）。只替换你显式给出的字段，未给的字段保持原值；id 与 `next_id` 均不受
编辑影响。成功后打印 `已修改 #<id> ...`，退出码 0。

> **金额精度红线在编辑路径同样强制**：`edit --amount` 的新金额会重新经
> `decimal.Decimal`（以字符串构造）+ `ROUND_HALF_UP` 解析为整数分并校验为正数，
> 与 `add` 走同一套规则——非正 / 非数值金额、非法日历日期都会被拒绝（退出码 1），
> 无法绕过校验直接改坏账本。

### 预算管理（budget，v1.2.0）

支持设置**月度总预算**上限与**按分类**的预算上限，并在记账 / 报表时给出超支状态。

```
# 设置月度总预算上限 3000（可与分类预算分多次设置，互不覆盖已设项）
python -m expense_tracker budget set --monthly 3000

# 设置 food 分类的预算上限 500（--category 与 --amount 必须同时给出）
python -m expense_tracker budget set --category food --amount 500

# 查看某月各预算上限对比「已花 / 剩余 / 超支」状态（不给 --month 默认当前月）
python -m expense_tracker budget status --month 2026-07
```

参数：`budget set [--monthly 金额] [--category 分类 --amount 金额]`（至少给出 `--monthly`
或 `--category`+`--amount` 之一，否则应用级拒绝退出 1；金额非正 / 非数值同样退出 1）；
`budget status [--month YYYY-MM]`（退出 0）。`budget status` 会逐项标注 `[未超]` / `[超支]`
并给出「已花 / 上限」与剩余或超出金额。

**非阻断超支提醒**：`add` 记录一笔支出后，若该月的月度总预算或所属分类预算超支，会向
**stderr** 打印一条 `warning: ... 超支 ...` 提醒——但记账动作**已成功落盘、退出码仍为 0**
（提醒而非拒绝）。`report` 的输出末尾也会带出「预算状态」段落（月度 + 各分类 实际 vs 上限）。

> **超支判定红线（A2，STRICT `>`）**：`is_over := 已花分 > 上限分`——严格大于才算超支，
> **恰好花到上限不算超支**。预算上限与已花金额一律以**整数分**表示（经 `Decimal`，禁 `float`），
> 与全局金额精度红线一致；分类预算的键对大小写 / 内部空白不敏感（RF-1，`Food`/`food ` 视为
> 同一分类）。

### 数据导出（export，v1.2.0）

把（过滤后的）交易导出为 **CSV** 或 **JSON**，过滤条件与 `list` / `report` 语义一致
（复用同一套 `--month` / `--category` / `--type` 组合过滤，RF-1 分类大小写不敏感）。

```
# 导出全部交易为 CSV 到标准输出
python -m expense_tracker export csv

# 只导出 2026-07 的 food 支出为 JSON，写入文件（原子写）
python -m expense_tracker export json --month 2026-07 --category food --type expense --out ./july_food.json
```

参数：`export {csv|json} [--out 路径] [--month YYYY-MM] [--category 分类] [--type expense|income]`。
给出 `--out` 则用**崩溃安全原子写**（同目录临时文件 + fsync + os.replace）落盘、否则打印到
标准输出，均退出 0；`--month` 格式非法（非 `YYYY-MM`）为应用级拒绝退出 1；未知格式（非
`csv`/`json`）由 argparse 报用法错误退出 2。

> **两种格式的金额精度**：CSV 的 `amount` 列为**2 位小数字符串**（经 `Decimal`，便于表格 /
> 电子表格阅读）；JSON 的 `amount` 字段为**整数分**（int，无损保留精度，可精确重建交易）。
> 两者的行顺序都按 `(date, id)` 确定性排序，输出可重算。列：`id,date,type,amount,category,note`。

### 定期交易（recurring，v1.3.0）

把每月固定发生的收支（房租 / 工资 / 订阅 / 保险等）登记为**定期模板**，用一条 `apply`
命令把从起始月到目标月的所有到期月份**幂等地**结算入账。

```
# 新增一个按月定期模板：房租，每月支出 3000，从 2026-01 起
python -m expense_tracker recurring add-template --name 房租 --type expense \
    --amount 3000 --category housing --anchor 2026-01

# 列出全部定期模板与各自最后应用的月份
python -m expense_tracker recurring list-templates

# 按 id 删除一个模板（同时清理它的已应用记录）
python -m expense_tracker recurring remove-template 1

# 结算到某月（不给 --month 默认当前月）——把 anchor..目标月 所有未应用的月份补记入账
python -m expense_tracker recurring apply --month 2026-03
```

参数：`recurring add-template --name <名> --type {expense|income} --amount <正数金额>
--category <分类> --anchor <YYYY-MM> [--period monthly]`；`recurring apply [--month YYYY-MM]`。
`apply` 会为每个到期月份用当月 1 号（`YYYY-MM-01`）自动记一笔，备注标记为 `[定期] <名>`。

> **幂等（B1，同月重跑零重复）**：`apply` 的幂等性建立在**已应用期数集合**（`applied`，键
> 为 `YYYY-MM`）之上，而非时间戳——每次 `apply` 只结算「从 `anchor` 到目标月、尚未在
> `applied` 中的月份」，入账后立即把该月份记入 `applied`。因此对同一个月**重复 `apply`
> 不会产生任何重复交易**（第二次会显示「新入账 0 笔」）。这也是刻意的**补账（catch-up）**
> 语义：若你几个月没跑 `apply`，一次 `apply` 会把这几个月一次性补齐（有界：受 `anchor`
> 与目标月夹逼，不会失控）。
>
> **按月周期与跨年翻转（B2）**：周期目前为 `monthly`；月份推进正确处理跨年（如
> `2026-12` 的下一期为 `2027-01`）。用当月 1 号入账天然规避「当月无 29/30/31 号」的
> 日期越界陷阱。
>
> **金额同精度红线**：模板金额同样以**整数分**（经 `Decimal`，禁 `float`）表示；`apply`
> 的每一笔都经 `add` 的**唯一记账金额路径**（`build_transaction` + `store.add`）落盘——
> 因此金额精度、`next_id` 单调、崩溃安全原子写在定期入账上被自动继承、无从绕过。
>
> **停用分类不拦截定期 apply（G2）**：即便某分类被 `categories disable`，引用它的定期模板
> 在 `apply` 时**仍会正常入账**——模板是你**预先授权**的记账意图，若因分类被停用而静默丢弃
> 计划入账反而是数据完整性隐患。停用只拦截交互式的 `add`（新交易），不拦截定期结算。
> 相应地，`remove-template` 会同时清理该模板的 `applied` 记录（避免映射无界增长）；模板 id
> 由**独立于交易 `next_id` 的第二个单调计数器** `next_template_id` 分配，删除后不复用。

### 多账本管理（ledger，v1.5.0）

把互不相干的账（比如「个人」「家庭」「小店」）分到**各自独立的数据文件**里，用一个 store
根目录下的注册表 `ledgers.json` 记录所有账本与「当前活动账本」指针。所有其它子命令
（`add`/`list`/`report`/`budget`/`recurring`/…）都作用于**当前活动账本**。

```bash
# 列出全部账本（* 标注当前活动账本，并显示各自交易数）
python -m expense_tracker ledger list

# 创建一个新账本（独立数据文件 ledger_<name>.json；不会自动切换）
python -m expense_tracker ledger create work

# 切换当前活动账本（此后 add/list 等都作用于 work）
python -m expense_tracker ledger switch work

# 删除一个账本（默认带守卫，见下）；--force 覆盖「活动/非空」守卫
python -m expense_tracker ledger delete work --force
```

参数：`ledger {list|create <name>|switch <name>|delete <name> [--force]}`。账本名只允许
字母/数字/下划线/连字符、以字母或数字开头、≤40 字符（会拼进文件名，故禁止路径分隔符与
`..` 越界）。

> **默认账本向后兼容**：名为 `default` 的账本**沿用既有的 `expenses.json` 文件名**——历史
> 用户无需搬动任何数据即可继续使用；只有当你从不触碰 `ledger`/`migrate` 命令时，程序**绝不**
> 生成 `ledgers.json`，行为与旧版逐字节一致。其它账本用 `ledger_<name>.json`。
>
> **每账本独立单调计数器**：每个账本文件各自维护独立的 `next_id` / `next_template_id`
> （都从 1 起、删除后不复用），互不串号。
>
> **删除守卫（确定性离线，非交互）**：`ledger delete` 默认拒绝删除 (1) **当前活动账本**、
> (2) **非空账本**（有交易），需显式 `--force` 才放行；(3) **最后一个账本**则**始终**拒绝
> （即便 `--force`——删光会破坏账本解析）。用 `--force` 删掉当前活动账本时，活动指针会
> 确定性地改到剩余列表里的第一个账本。守卫用的是确定性的 `--force` 标志，**不**是交互式
> 确认弹窗，可安全用于脚本。

### 从旧版单文件迁移到多账本（migrate，v1.5.0）

如果你在 v1.5.0 之前就有一份 `expenses.json`，用 `migrate` 一键把它登记为多账本布局的
默认账本（**就地采纳，不搬动数据**），并把账本 `schema_version` 从 3 升到 4：

```bash
python -m expense_tracker migrate
```

> **完整性校验（B7）**：迁移前后各计算一次**完整性三元组** `{交易数, 金额分整数合计,
> 交易列表 sha256}` 并断言相等——从而证明升版/登记**没有动过任何一笔交易数据**。
>
> **备份 + 回滚（B8）**：迁移会先把原始数据文件做一次**时间戳备份**（`expenses.json.bak-…`）；
> 一旦任一步失败或完整性不一致，自动从备份**恢复**并清除半成品注册表后中止报错（原子、
> 崩溃安全）。
>
> **幂等**：`ledgers.json` 已存在时，`migrate` 是安全的 no-op（提示「无需迁移」）。

## 金额精度说明（重要）

金额在内部一律以**整数分**（int，如 12.34 元存为 `1234`）表示，解析与展示时经由
`decimal.Decimal`（以字符串构造）并按 `ROUND_HALF_UP` 量化到 2 位小数。**绝不使用
二进制浮点 `float` 作为金额**——这样可以避免经典的 `0.1 + 0.2 != 0.3` 浮点误差在
记账中累积。存盘的 JSON 里 `amount_cents` 字段永远是整数。

## 数据与持久化

数据保存在本地 JSON 文件（默认 `~/.expense_tracker/expenses.json`），账本 `schema_version`
为 **4**（v1.2.0：顶层新增可选的 `budget` 对象；v1.3.0：再新增可选的 `recurring`（定期
模板 + `applied` 幂等集合 + `next_template_id`）与 `categories`（自定义 `custom` + 停用
`disabled`）两个对象；**v1.5.0：schema 3→4 引入多账本布局——账本数据文件的顶层形态不变，
账本作用域改由 store 根目录下的独立注册表 `ledgers.json` 在存储层之上解析**）。**向后兼容
v3/v2/v1 旧账本**——缺失 `budget` / `recurring` / `categories` 键的旧账本会被分别视为
「空预算 / 无定期状态 / 空分类注册表」正常读取（经 `.get` 默认），schema 3 旧账本可被
直接读取、并可用 `migrate` 就地升到 4；绝不丢失既有交易与 `next_id`；任何只改交易的操作
（add/delete/edit）都会保留磁盘上已有的 budget/recurring/categories，不会静默抹掉。

> **多账本布局（v1.5.0）**：store 根目录（默认 `~/.expense_tracker/`）下，`ledgers.json`
> 登记 `{schema_version, active_ledger, ledgers:[{name, filename, created_at}]}`；默认账本
> 沿用 `expenses.json`，其它账本用 `ledger_<name>.json`。注册表写盘**复用同一套崩溃安全
> 原子写**。见上文「多账本管理 / migrate」。**只有默认账本、且从不触碰 `ledger`/`migrate`
> 命令时，程序绝不生成 `ledgers.json`，行为与旧版逐字节一致。**

写盘采用
**崩溃安全的原子写**：先在目标文件的同一目录内写临时文件，`flush + os.fsync` 确保
落盘，再用 `os.replace` 做原子替换，最后再对**目标所在目录**做一次尽力而为的
`fsync`，让重命名（名字→inode 绑定）的目录元数据也落盘——因此进程即使在写入中途
崩溃，旧账本也不会被写坏。（`os.replace` 的原子性只在同一文件系统 / 同一目录下成立，
所以临时文件始终与账本同目录。）

> **持久性局限（诚实说明，RF-2 / RF-3）**：上面对目录的 `fsync` 只在支持
> `os.O_DIRECTORY` 的平台（Linux / 类 Unix）上生效；**Windows** 不支持打开目录做
> `fsync`，该步骤会被安全跳过（文件本身的 `fsync` 仍然生效）。此外，**macOS** 上
> `os.fsync` 并不强制刷新驱动器缓存，真正的落盘持久需要 `F_FULLFSYNC`；出于「跨平台
> + 仅标准库 + 完全离线」的范围约束，本工具不做该平台特化。

## Errors 错误行为与退出码

命令行遵循三档进程退出码：

- **0** —— 成功。
- **1** —— 应用级拒绝（`ValidationError`）：金额非正数或非数值、日期非法（如
  `2026-02-30`）、分类为空、账本文件损坏、`delete`/`edit`/`recurring remove-template`
  指定的 id 不存在、`edit` 未指定任何要改的字段、**用已停用分类 `add` 新交易（B6）、
  `categories remove` 内置分类、`categories rename` 与已有分类碰撞、`recurring
  add-template` 金额非正 / `--anchor` 非法、`recurring apply --month` 格式非法**等。
  错误信息以 `error: ...` 写入 **stderr**。
- **2** —— 命令行用法错误：缺少子命令 / 缺少必填参数（如 `recurring add-template` 缺
  `--anchor`）/ 非法的 `type` 取值 / `delete`/`edit`/`recurring remove-template` 的 id
  非整数 / `recurring` 缺子命令等，由 `argparse` 报 `usage: ...` 到 **stderr**。

## Tests 运行测试

测试使用 Python 标准库 `unittest`，无需第三方依赖。在内容根目录
（`expense_tracker/`）下运行：

```
cd path/to/expense_tracker
python -m unittest discover -s tests
```

测试套件共 **280** 个用例，分八个模块：`test_model`（24，含金额精度红线 + 分类归一化
RF-1）、`test_budget`（23，超支边界矩阵 under/at-cap/over 的 STRICT `>` 判定 + 月度/分类
上限独立 + RF-1 归一化键 + to_dict/from_dict 往返拒 float/非正 + 收入不计入支出预算）、
`test_recurring`（33，`next_period` 跨年翻转 + `due_periods` 当期/早于 anchor/多月跨多年
span/`applied` 幂等排除 + 金额为整数分非 float + 类型/anchor 校验 + `materialize` 当月 1 号
+ `RecurringState` 往返）、`test_category`（26，自定义增删往返 + 内置不可删除只可停用 +
`disable`/`enable` 与 `is_blocked_for_new_txn` + 改名键与碰撞与大小写-only 同桶 + 重复添加
拒绝 + 序列化往返）、`test_storage`（43，用 tempfile 隔离磁盘 + 原子写失败回滚 + v1.1.0 的
`next_id` 单调持久 / delete 不复用 id / edit 重跑校验回归 + v1.2.0 的预算持久化 + v1.3.0 的
schema v3 向后兼容缺键 v2 账本 / `add_template` 独立单调 `next_template_id` / `remove_template`
不复用且清 `applied` / `mark_applied` 幂等 / `rename_category` 就地原子重写历史交易与定期
模板）、`test_stats`（31，聚合与组合过滤 + 分类大小写/空白一致性 RF-1 + **v1.4.0 的 B1 组合
搜索过滤 [关键词/金额区间/日期区间叠加、精确 vs 子串、含端点] 8 例 + B2 月度报表 [环比 MoM
跨年回卷 / 同比 YoY / prev==0 除零守卫 / 分类支出排行 / 空月] 9 例**）、`test_export`（20，
过滤组合矩阵 + CSV 2 位小数 / JSON 整数分 + RF-1 + JSON 往返）、`test_cli`（80，进程内覆盖
add/list/search/report/monthly/categories/delete/edit/budget/export/recurring 的 0/1/2 三条
退出路径，含超支非阻断告警仍退出 0、`recurring apply` 幂等同月零重复、`categories` CRUD、
B6 停用拦截新交易、G2 定期 apply 不受停用拦截 + **v1.4.0 的 search/list 组合搜索标志 11 例
[含金额/日期区间非法退出 1 不静默空集]、monthly 月度报表 7 例**）。（上面的分模块计数是
v1.4.0 快照。）

> **v1.7.0（A1-opt1 + FB-1，纯追加）**：`test_cli` 追加 6 例——`--version` 全局标志退出 0/
> 无子命令即工作（2 例）与**单源漂移守卫**（CLI 打印版本 == `expense_tracker.__version__` 动态相等，
> 非硬编码副本）、`search` 结果末尾合计行（收入/支出/净额，整数分口径；空集不打印、`list` 不受影响）。
> 现全套 `python -X utf8 -m unittest discover -s tests` 实测 **377 tests OK**（v1.6.0 的 371 + 本轮 6），
> 0 失败 0 错误。
