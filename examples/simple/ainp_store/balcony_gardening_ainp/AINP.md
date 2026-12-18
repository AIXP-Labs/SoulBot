---
protocol: AINP v1.0.0
authority: ainp.dev
axiom_0: Human_Sovereignty_and_Wellbeing
name: balcony_gardening
version: 1.0.0
summary: A plain-text, Chinese-language beginner's guide to growing vegetables on an apartment balcony, for city families with no prior experience. Covers balcony condition assessment (orientation/light/load-bearing), container and soil selection, beginner-friendly four-season vegetable recommendations, watering and fertilizing daily care, and a home response to common pests and diseases. Fully offline educational reference - no code, no network, no personal-data collection, no automated decisions. Load-bearing safety is treated as a defer-to-professional boundary throughout.
status: draft
plan_dir: ainp
content_dir: balcony_gardening
plan: ainp/balcony_gardening.generation.json
report: ainp/balcony_gardening.generationreport.json
feedback: ainp/balcony_gardening_feedback.generationfeedback.json
---

# balcony_gardening（城市家庭阳台种菜入门指南）

## Project Declaration

`balcony_gardening` 是一份面向城市家庭的中文纯文本、离线、纯 markdown **阳台种菜入门参考**。
它面向**住在公寓、有一个阳台、几乎没有种植经验的新手家庭**,目标是帮你从零开始把常见蔬菜
**养活、养到能吃**,同时避开新手最容易踩的坑(选错朝向、盆太浅、浇水过多、阳台超重)。

内容按主题拆成一份总览加五份主题文件,覆盖:**阳台条件评估(朝向/光照/承重)、容器与土壤选择、
适合新手的四季蔬菜推荐、浇水施肥日常养护、常见病虫害的家庭应对**。全程为**离线、非诊断**的
科普文字,不含任何代码、联网接口或个人数据采集。

- **artifact_type:** document
- **status:** draft
- **risk_level:** low —— 离线、非诊断、无个人数据采集、无自动化决策的静态纯文本科普。
  唯一涉及物理安全的话题是**阳台承重**,已在每处相关内容用「转专业」提示单独标注(见下文两条产物红线)。

## Generation Plan

机器可读的计划是 `ainp/balcony_gardening.generation.json`。

**目标：** 产出一份离线、纯中文 markdown 的 AINP 项目包——面向城市家庭的阳台种菜入门指南,
覆盖阳台条件评估(朝向/光照/承重)、容器与土壤选择、四季新手蔬菜推荐、浇水施肥日常养护、
常见病虫害的家庭应对,全程以离线非诊断的科普方式表述。

**内容架构**（根目录 `balcony_gardening/`）：

- `总览.md`（F1）—— 总览/索引:AI 生成披露与承重转专业提醒、项目说明、五主题链接表、
  使用方法、适用/不适用范围、诚实边界。
- `阳台条件评估.md`（F2, M1）—— 朝向与光照评估 + 承重安全红线(转专业)。
- `容器与土壤.md`（F3, M2）—— 容器选择、栽培基质、排水与「盆底铺石子」误区。
- `四季蔬菜推荐.md`（F4, M3）—— 新手友好品种、冷暖季划分、四季通用框架与容器季节特点。
- `浇水施肥养护.md`（F5, M4）—— 按需浇水、少量多次施肥与日常养护、新手常见错误。
- `病虫害家庭应对.md`（F6, M5）—— 分级升级原则、常见问题应对、用药食用安全与放手判断。

**两条产物红线（constraints）**,均绑定真实的 static + evidence_recorded 控制点:

- **RL1（AI 生成披露）**:每份内容文件都必须带显著的 AI 生成披露标识,且计划声明
  `ai_generated_disclosure_required` 与 `human_visible_label_required` 为真。
- **RL2（承重转专业安全边界）**:凡涉及阳台承重的内容,都必须给出「先咨询物业/结构专业人员」的
  升级提示,且本指南**从不**替读者计算任何承重数字或限值。

计划一次成型,未在生成中修订内容架构(六文件设计与用户简报完全吻合),故
`content_architecture_revisions[]` 为空。

## Content Artifacts

在 `balcony_gardening/` 下真实写入的文件（取自生成报告 `artifacts[]`,附 SHA-256 便于抽查）：

| file | sha256 |
| --- | --- |
| `balcony_gardening/总览.md` | `58d8505415577681e01e3eb9faf6c7fdbfe8e327f581bd5ac67cf91b70d4f184` |
| `balcony_gardening/阳台条件评估.md` | `fb7775225a908477a15c9117a3e36ccde2c38d80ab667d8826c3e7f15a68f205` |
| `balcony_gardening/容器与土壤.md` | `4a189112d2e1fe63cc8a86c043c5820c7369ed76e4aa136525c0e42e856e475a` |
| `balcony_gardening/四季蔬菜推荐.md` | `5df4d51fecd595379d2cf89d70d5b99a371b4b2847ce6aaaa313be9a0a4f6f45` |
| `balcony_gardening/浇水施肥养护.md` | `4a72ef63f974e53bba6dc2fc126a6100fb06aee06d43224f5f59d134098f2024` |
| `balcony_gardening/病虫害家庭应对.md` | `477ff718d8b13bad5cd9f8a97feced6acdf005056ba8ca877d9c782762ca5e20` |

## Feedback Loop

agent 来源的自评是 `ainp/balcony_gardening_feedback.generationfeedback.json`。

当前结论：**accept** —— `overall.conformant=true`（4/4 fail 级验收 AC1/AC2/AC3/AC4 均由真实
grep 检查通过；披露门满足,低风险无需审批门）,无阻塞性问题。自评诚实记录三条非阻塞事项:
未来可扩充更多主题(本地播种日历、垂直/水培入门、儿童安全采收清洗);`risk_tags` 有意留空、
`risk_level=low` 的依据是本包离线非诊断、承重话题以转专业边界处理而非以风险标签处理(若未来加入
可执行的结构/承重计算需重新分级);人类可见 AI 生成标签依赖每份文件顶部的醒目提示,若日后经会
剥离 markdown 引用块的渲染器发布,需在渲染产物中复验该标签。

## How To Validate

先进入含本文件的包根目录。若保留了 SoulBot 仓库的原始目录结构，
可直接调用 AINP Creator 包中的校验脚本。

```bash
python -B "../../aiap_store/soulbot_ainp_creator_evolution_aiap/tool_dirs/ainp_project_check.py" --json .
```

若已单独复制本包，请把引号内的完整路径替换为兼容 AINP v1.0.0 的
Creator 中 `ainp_project_check.py` 的实际路径。保留末尾的 `.`，它指向当前包。
校验范围包括包结构和本地证据的一致性，不评估正文内容是否准确。

## Honesty Boundary

本包的本地 AINP 套件只检查**结构与声明**。校验通过**不**代表内容"经农艺验证""合法安全"
或"经实地证实"：`ainp_validate.py` 校验计划结构与声明、从不判断绝对安全；
`ainp_report_check.py` 把报告当作证据容器、而非绝对真相；SHA-256 仅证明可重算的完整性、
不证明可信。**尤为重要**：本指南是一份**AI 生成的科普文字**,没有针对你的具体阳台做过任何实测——
文中的光照时数、蔬菜品种、浇水施肥频率均为通用经验范围,请按本地气候与自身情况调整;凡涉及
**阳台承重**,一律以"请先咨询物业/结构专业人员"为准,本指南绝不替你计算承重数字。
AINP.md 本身不是信任证明,发布证据门交由 `ainp_release_check.py`。
