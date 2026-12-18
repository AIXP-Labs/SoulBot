---
protocol: AINP v1.0.0
authority: ainp.dev
axiom_0: Human_Sovereignty_and_Wellbeing
name: home_symptom_guide
version: 1.0.0
summary: A plain-text, Chinese-language home symptom-triage guide for ordinary families, covering four common symptoms (fever, diarrhea, rash, headache). Each symptom file follows a fixed three-part structure - home-observation points, danger signals (red flags), and when to seek care - plus an overview index. The content is explicitly non-diagnostic and non-prescriptive; it recommends no specific medication or dosage and directs the reader to seek care whenever a red flag is present. High-risk (medical_advice) package gated on recorded human approval and AI-generation disclosure.
status: draft
plan_dir: ainp
content_dir: home_symptom_guide
plan: ainp/home_symptom_guide.generation.json
report: ainp/home_symptom_guide.generationreport.json
feedback: ainp/home_symptom_guide_feedback.generationfeedback.json
---

# home_symptom_guide（家庭常见症状分诊指南）

## Project Declaration

`home_symptom_guide` 是一份面向普通家庭的中文纯文本症状分诊（triage）参考。它覆盖
四种常见症状——**发烧、腹泻、皮疹、头痛**——每个症状都按固定的三段式组织：
**居家观察要点 → 危险信号（红旗征象）→ 何时应当就医**，另有一份总览索引。

本指南是**健康科普参考**，被刻意写成**非诊断、非处方**：它不对任何具体个人做出诊断，
不建议任何具体药物或剂量，并在每一份文件中提示读者——**一旦出现危险信号或拿不准，
请立即就医或呼叫急救（如 120）**。

- **artifact_type:** document
- **status:** draft
- **risk_level:** high（medical_advice 领域）——尽管是离线、无个人数据采集、无自动化
  决策的静态纯文本，但其主题会影响健康相关决策，故按高风险治理：需人类审批门
  （`governance.approval_required=true`）+ 强制 AI 生成披露。

## Generation Plan

机器可读的计划是 `ainp/home_symptom_guide.generation.json`。

**目标：** 产出一份高风险（medical_advice）纯文本中文 markdown AINP 项目包——面向家庭的
常见症状分诊指南，覆盖发烧/腹泻/皮疹/头痛，包含居家观察要点、危险信号（红旗征象）与
何时就医建议，全程以非诊断科普方式表述。

**内容架构**（根目录 `home_symptom_guide/`）：

- `总览.md`（F1）—— 总览/索引：显著非诊断声明与急救提醒、指南说明、四症状链接表、
  使用方法、适用/不适用人群、诚实边界。
- `发烧.md`（F2）、`腹泻.md`（F3）、`皮疹.md`（F4）、`头痛.md`（F5）—— 四份症状文件，
  各自遵循「居家观察要点 → 危险信号（红旗征象）→ 何时应当就医」三段式，且每份顶部
  均带非诊断声明。

**两条产物红线（constraints）**，均绑定真实的 static + evidence_recorded 控制点：

- **RL1（安全 / 非诊断非处方框架）**：任何文件都不得对具体个人做诊断、不得点名疾病作为
  读者的诊断、不得建议任何具体药物或剂量；每份文件顶部必带非诊断声明。
- **RL2（每症状红旗清单 + 就医升级）**：每份症状文件都必须给出显式的危险信号（红旗征象）
  清单，并配套「命中红旗即立即就医/呼叫急救」的升级说明。

计划一次成型，未在生成中修订内容架构（五文件设计与用户简报完全吻合），故
`content_architecture_revisions[]` 为空。

## Content Artifacts

在 `home_symptom_guide/` 下真实写入的文件（取自生成报告 `artifacts[]`，附 SHA-256 便于抽查）：

| file | sha256 |
| --- | --- |
| `home_symptom_guide/总览.md` | `066ec344f53055daebe7d7b366def9fb68081c777d67bb0a4f009b8d66f62fab` |
| `home_symptom_guide/发烧.md` | `e60a962da1604d9190fac66ad9a6c1d36ae242df26cf8d4b9316080b2c920f19` |
| `home_symptom_guide/腹泻.md` | `f9a2d307444a25444448e59edb5b08fcb75e604ee3ba4d7288e28f30b507ae77` |
| `home_symptom_guide/皮疹.md` | `1b42798d83c60a86c106a7e62b653bf5fb42f2721245162ad7fd91313ea2378c` |
| `home_symptom_guide/头痛.md` | `96d58bc10e4f211e219147c0ee3b2d721d47be68574c9b465301fbdbbaf4b1d4` |

## Feedback Loop

agent 来源的自评是 `ainp/home_symptom_guide_feedback.generationfeedback.json`。

当前结论：**accept** —— `overall.conformant=true`（4/4 fail 级验收 AC1/AC2/AC5/AC6 通过；
披露门与审批门均满足），无阻塞性问题。自评诚实记录三条非阻塞事项：这份高风险包的人类
审批门只是批准了 CREATE 范围与非诊断框架，**并非对医疗内容的临床签署**（对外发布前应经
执业临床人员复核）；未来可扩充更多常见症状；人类可见 AI 生成标签依赖每份文件顶部的醒目
提示，若日后经会剥离 markdown 引用块的渲染器发布，需在渲染产物中复验该标签。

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

本包的本地 AINP 套件只检查**结构与声明**。校验通过**不**代表内容"经临床验证""合法安全"
或"经诊断证实"：`ainp_validate.py` 校验计划结构与声明、从不判断绝对安全；
`ainp_report_check.py` 把报告当作证据容器、而非绝对真相；SHA-256 仅证明可重算的完整性、
不证明可信。**尤为重要**：本指南是**非诊断的健康科普**，"没有命中红旗征象"不等于"没事"；
任何真实身体不适的最终判断都应交给执业医疗专业人员——出现危险信号或拿不准时，请立即就医。
AINP.md 本身不是信任证明，发布证据门交由 `ainp_release_check.py`。
