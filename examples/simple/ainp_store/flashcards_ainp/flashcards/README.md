# flashcards —— 离线命令行间隔重复记忆卡片工具

`flashcards` 是一个基于**间隔重复（spaced repetition）**的命令行记忆卡片工具，
用 Python 3 标准库实现，**完全离线、不联网**。你可以创建卡组与卡片（正面问题 /
背面答案），按 **SM-2 类间隔重复算法**安排复习——每次复习后按你的记忆质量（0–5 分）
自动调整下次复习间隔，复习到期卡片，并查看学习统计（今日到期数 / 连续学习天数 /
掌握度分布）。数据保存在本地 JSON 文件中。

> 披露：本项目包由 AI（SoulBot AINP-creator 流水线）生成，处于 `draft`（草稿）状态。

## 依赖与要求

- Python 3.8+（仅依赖标准库：`argparse` / `json` / `os` / `tempfile` / `datetime` /
  `decimal` / `dataclasses`）。
- 无任何第三方依赖，无任何网络访问。

## 目录结构与分层依赖

代码按**五个独立模块**分层组织，依赖方向由外向内：

```
cli  ──►  statistics  ──►  card_model
  │
  ├──►  scheduler  ─────►  card_model
  └──►  storage    ─────►  card_model
```

| 模块 | 职责 | 依赖 |
| --- | --- | --- |
| `flashcards/card_model.py` | 纯领域层：`Card` / `Deck` 值对象、取值域校验（质量 0..5、日期、ease 下限） | 无 I/O |
| `flashcards/scheduler.py` | **SM-2 间隔重复算法核心**（ease / interval / repetitions 演进） | `card_model` |
| `flashcards/storage.py` | 本地 JSON 持久化 + 崩溃安全原子写；每卡组持久化单调 `next_card_id` | `card_model` |
| `flashcards/statistics.py` | 学习统计：今日到期数 / 连续学习天数 / 掌握度分布 | `card_model` |
| `flashcards/cli.py` | argparse 命令行层，聚合以上所有层，退出码 0/1/2 | 全部 |

## 安装 / 运行方式

无需安装，直接在包根目录（`flashcards/` 下含 `flashcards/` 与 `tests/` 的那一层）运行：

```
python -m flashcards --help
```

`--data-file PATH` 可覆盖数据文件路径（默认 `~/.flashcards/flashcards.json`）；
`--today YYYY-MM-DD` 可把「今天」固定为某个日期（默认取系统当天，便于测试 / 脱机）。

## Usage 使用示例

### 新建卡组、添加卡片

```
python -m flashcards new-deck 日语
python -m flashcards add 日语 --front "こんにちは" --back "你好"
python -m flashcards add 日语 --front "ありがとう" --back "谢谢"
python -m flashcards decks
```

### 复习到期卡片（交互）

`review` 逐张展示到期卡片的问题，你输入 0–5 的质量评分（空行跳过、EOF 停止）后
显示答案并按 SM-2 更新下次复习时间：

```
python -m flashcards review 日语
python -m flashcards review 日语 --limit 20          # 最多复习 20 张
```

SM-2 质量评分含义：

| 评分 | 含义 |
| --- | --- |
| 0 | 完全不记得 |
| 1 | 记错，看到答案有印象 |
| 2 | 记错，但答案很熟 |
| 3 | 勉强记对（吃力）——**通过线** |
| 4 | 记对（略有迟疑） |
| 5 | 完全记对（脱口而出） |

### 对单张卡片打分（非交互）

`grade` 便于脚本 / 测试直接对某张卡片评分，不进入交互流程：

```
python -m flashcards grade 日语 1 5
```

### 按 id 删除一张卡片

```
python -m flashcards delete 日语 2
```

删除**不复用** id：删掉当前最大 id 的卡片后再新增，仍会得到全新 id（单调 `next_card_id`）。

### 查看学习统计

```
python -m flashcards stats            # 全局：卡组数 / 总卡数 / 今日到期 / 连续学习天数 / 掌握度分布
python -m flashcards stats 日语        # 单个卡组统计
```

- **今日到期数**：`due <= 今天` 的卡片张数。
- **连续学习天数**：从今天往回连续每天都有复习记录的天数（今天还没学不打断已有连胜）。
  学习日期取自**追加式复习日志**（`review_log`，每次复习追加一条学习日期）——因此
  「单卡每天复习」也会被忠实计入连胜；旧版曾以每卡 `last_reviewed` 快照推导，少卡/
  每日全量复习时会系统性低估（极端例单卡连续三天恒为 1），现已修复。schema_version 1
  的旧账本没有日志，会自动回退到旧的 `last_reviewed` 推导（向后兼容、零数据丢失）。
- **掌握度分布**：按当前间隔把卡片分为 新卡（new）/ 学习中（learning，间隔 <7 天）/
  年轻（young，7–20 天）/ 成熟（mature，>=21 天）。

## SM-2 间隔重复算法说明

每次复习按质量 `q ∈ {0..5}` 更新记忆状态 `(repetitions n, ease EF, interval I)`：

1. **ease factor**：`EF' = EF + (0.1 - (5-q)*(0.08 + (5-q)*0.02))`，然后夹到下限
   `EF' = max(EF', 1.3)`。q=5 变容易（+0.1）、q=4 不变、q=3 变难（-0.14）；EF 有下限
   1.3、无上限。
2. **间隔与进度**：
   - `q < 3`（没答对）：重置 `n=0`、`I=1` 天（明天再来），但**保留**更新后的 EF（只
     重置进度、不惩罚容易度回初值）。失败卡间隔是 1 天而非 0 天（避免同日死循环）。
   - `q >= 3`（答对）：`n += 1`；`n=1 → I=1 天`、`n=2 → I=6 天`（固定学习步，与 EF
     无关）、`n>2 → I = ceil(I_prev * EF')`（向上取整）。
3. 下次到期日 `due = 今天 + I 天`。

## Errors 错误行为与退出码

`main(argv)` 返回进程退出码：

| 退出码 | 含义 | 示例 |
| --- | --- | --- |
| 0 | 成功 | 正常执行任一子命令 |
| 1 | 应用级拒绝（`ValidationError`） | 卡组/卡片不存在、质量评分越界（如 9）、日期非法（如 2026-02-30）、问题/答案为空、卡组重名 |
| 2 | argparse 用法错误 | 缺子命令、缺必填参数（如 `add` 缺 `--back`）、非法子命令、卡片 id 非整数 |

应用级拒绝把错误信息写到 stderr（`error: ...`）；用法错误把 usage 写到 stderr。

## 数据与持久化

- 默认数据文件：`~/.flashcards/flashcards.json`（用 `--data-file` 覆盖）。
- **崩溃安全原子写**：先在目标同目录写临时文件，`flush + os.fsync` 后 `os.replace`
  原子替换，尽力对目录做一次 `fsync`（Linux/类 Unix 生效，Windows 安全跳过）。写失败
  会清理临时文件、绝不破坏旧数据。
- 每个卡组各自持有持久化的单调 `next_card_id` 计数器；`load` 向后兼容旧账本（缺失/
  落后的 `next_card_id` 会回退到 `max(id)+1`）。
- **追加式复习日志**：存盘顶层新增 `review_log`（append-only，每次复习追加一条
  `{deck, card_id, date}`），作为「连续学习天数」的无损日期真源。`schema_version`
  由此从 1 升到 2；旧账本（无 `review_log`）读入时回退空日志并沿用旧的 `last_reviewed`
  推导，向后兼容、无需迁移脚本、零数据丢失。
- **无 `.bak` 备份 / 回退（诚实说明）**：本工具的唯一持久性保障就是上面的崩溃安全
  原子写——**不**维护任何 `.bak` 侧文件，也**没有** `.bak` 恢复能力。写入失败只清理
  临时文件、旧数据原封不动，因此原子写本身即是防丢保护，不额外提供独立的备份/回退机制。

## Tests 运行测试

覆盖各模块的自动化测试（尤其调度算法的边界情形）用标准库 `unittest`，共 93 个用例：

```
python -m unittest discover -s tests
```

分模块：`test_card_model`（取值域/序列化）、`test_scheduler`（**SM-2 边界承重**：EF
公式各 q 值、EF 下限 1.3 / ease-hell、q<3 重置 n 保留 EF、失败间隔=1 非 0、n=1/n=2
固定 1/6、n>2 向上取整、q=2/q=3 通过线边界）、`test_storage`（tempfile 隔离磁盘、
next_id 单调 / delete-no-reuse 回归 / 原子写 / 损坏文件 / 旧账本兼容 / **review_log
追加持久化 + v1 旧账本向后兼容 + v1 账本非复习写静默升级 v2 零数据丢失**）、
`test_statistics`（今日到期 / 连续天数含宽限 / 掌握度分布 / **单卡连续复习基于
review_log 的 streak 回归 + 跨卡组去重延展 + 跨月边界 + 重复日志幂等**）、`test_cli`
（进程内驱动 `main(argv)` 覆盖退出码 0/1/2）。
