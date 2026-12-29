---
name: yh-data-job-acceptance
description: "静态对比准备上线的数据作业：按 Task 对比生产与待发布版本，逐分支反推代码改动，输出可审计的代码事实、执行逻辑和输出影响。适用于 SQL、Spark SQL、PySpark 等数据作业的只读审查；不判断业务预期、风险等级或最终上线决定，默认不执行测试、写表、保存或发布。"
metadata:
  short-description: "数据作业生产与待发布代码静态对比"
---

# 数据作业上线静态验收

用于回答“待上线Job代码改了什么，通过对比待发布版本与生产版本的代码，回答改动逻辑是什么”。核心产物是可审计、可交叉核对的静态审查证据包。

本 Skill 只输出代码事实、由代码条件确定的推断、未知项和输出影响。
业务符合性、风险等级和最终上线决定由用户负责。

## 固定边界

- 一次只审查一个 Job，必须由用户提供 Job 名称。Task 名称不能替代 Job 名称。
- 候选版本是当前待发布版本，基线版本是当前生产版本。
- 只使用当前组织、当前 workspace 和当前登录态，不自动切换组织、VS Code 窗口或离线开发根目录。
- 数据获取交给外部平台 Skill；本 Skill 不直接调用平台接口，也不负责平台认证和连接。
- 不保存或覆盖平台脚本，不写入原离线开发目录，不提交测试、写表、提交审批或发布。
- 只审查平台返回的 Task 脚本文本。脚本引用的同 Job 文件、外部 Git 模块、第三方包、未知 UDF 和运行时配置列入范围外依赖；相关逻辑标为未知，不得假装已审查。
- 历史报告不能替代本次结果。

## 数据获取与交接

脚本数据获取和上线验收是两个独立阶段：

```text
外部数据获取 Skill
  提供平台数据读取能力

review-input.json
  外部Skill和本Skill之间的稳定交接格式

data_job_review.py
  只做本地 Task 匹配、差异生成、报告和校验
  不包含外部 Skill、平台命令、认证、endpoint
```

这里的“交接”是指：外部 Skill 读取平台数据并产出符合中性 schema 的 `review-input.json`；验收 Skill 只消费这个输入，不直接依赖外部 Skill 的命令和原始返回结构。

待上线作业的数据由独立的数据获取 Skill 负责。执行前阅读当前环境或用户指定的外部 Skill 说明；外部文档与本文冲突时，以外部文档为准。本 Skill 不绑定具体平台。所需能力、补读方式和字段转换见 [references/data-acquisition.md](references/data-acquisition.md)。

本验收 Skill 不负责平台认证、连接和原始响应解析；验收核心脚本不依赖外部 Skill 的命令或返回字段。

必须取得：

- Job 名称在当前组织内唯一。
- 生产版本和待发布版本的 Task 清单完整。
- 每个 Task 包含完整脚本、类型、版本内 ID 和平台脚本指纹。
- Task 参数和脚本参数完整读取。
- Task 依赖关系完整读取。
- 外部 Skill 指示脚本被省略时，先按该 Skill 的当前说明补读完整脚本文本。

将数据整理为 [references/review-input-schema.md](references/review-input-schema.md) 定义的中性输入 `review-input.json`。

- 平台返回的生产参数可能已脱敏。脱敏值按返回内容使用，不自行猜测。
- Task 重名、同名 Task 类型变化、Task 映射不唯一、疑似重命名或外部 Skill 给出映射待确认提示时，必须进入待确认流程。确认前不能输出最终影响。
- 不重新读取版本做前后一致性校验。报告只表示各数据在读取时点的内容，不构成稳定快照。

Task 匹配和映射规则见 [references/task-matching.md](references/task-matching.md)。

## 执行流程

### 1. 创建证据包

执行 Skill 自带脚本：

```bash
ACCEPTANCE_SCRIPT="${ACCEPTANCE_SCRIPT:-${CODEX_HOME:-$HOME/.codex}/skills/yh-data-job-acceptance/scripts/data_job_review.py}"
WORKSPACE="${WORKSPACE:-$(pwd)}"

python3 "$ACCEPTANCE_SCRIPT" prepare \
  --job-name "<jobName>" \
  --workspace "$WORKSPACE" \
  --input "<review-input.json>"
```

默认生成：

```text
<workspace>/yh-data-job-acceptance/<jobName>/<YYYYMMDDTHHMMSS+0800>/
  changes.json
  evidence.json
  run.json
```

`report.md` 不在 `prepare` 阶段生成。完成 `changes.json.analysis` 和 `change_items` 后，必须执行 `render`。

每次创建新目录，不覆盖旧结果。

如已有确认后的 Task 映射，增加 `--mapping`：

```bash
--mapping /path/to/task-mapping.json
```

映射格式见 [references/evidence-bundle-schema.md](references/evidence-bundle-schema.md)。

### 2. 静态分析全部差异

读取 `changes.json`、`evidence.json` 和 `run.json`。逐项分析每个差异块，回写 `changes.json.analysis`：

- 说明生产逻辑、待发布逻辑和触发条件。
- 填写一句面向产品经理的 `impact_summary`，概述该项改动对结果的影响。
- 保留代码原式、字段名、函数调用和必要上下文。
- `production_code` 和 `pending_code` 只放代码片段，保留原始换行和缩进；说明文字不得写进代码字段。
- 区分原始文本变化与规范化后的行为变化。只有原始差异、规范化视图相同的变化，按“文本变化、未发现行为变化”处理。
- Python 规范化保留缩进层级和语句边界，不能把控制流变化当作格式变化。
- SQL hints 和模板变量始终保留，不得当作普通注释删除。
- 追踪 Job 内完整 Task 依赖链，直到最终输出。
- 行集合变化必须独立说明。`join`、`where`、`having`、`group by`、窗口函数、去重和 `limit` 可能影响所有输出列，不能只列字段表达式变化。
- 输出影响精确到表、分区和列。无法从代码确定时，相关级别标为未知，不得降级后仍宣称字段级完整。
- 动态 SQL、运行时表名、未知 UDF、外部模块和无法解释的执行配置标为未知。
- 不读取或引用业务预期，不把业务判断写成代码事实。

`changes.json` 中每个差异块必须填写 `analysis`，字段定义见 [references/evidence-bundle-schema.md](references/evidence-bundle-schema.md)。不得删除未分析的差异块来制造完整结果。

模型不得手工编辑 `report.md`。`report.md` 只能由 `render` 根据证据包生成。

### 3. 归纳改动项

完成全部差异块的 `analysis` 后，通读原始差异和分析，填写 `changes.json.change_items` 中平铺的改动项：

- 一个改动项对应一件产品经理可以单独判断的改动；同一改动的多处代码合并，可能分别被认可的变化拆开。
- 每项填写 `title`、`code_change`、`result_impact`、`result_effect` 和至少一个 `diff_refs`。
- `result_effect` 的可选值、简化判断和报告分组见 [references/change-item-writing.md](references/change-item-writing.md)。
- 引用脚本差异时，至少填写 `production_code` 或 `pending_code`，并填写 `code_meaning`。没有对应代码的纯配置项可以省略这些字段。
- 有触发条件或上线前核对事项时填写 `trigger_conditions`、`prelaunch_checks`；没有内容时省略或使用空数组。

填写改动项前必须阅读 [references/change-item-writing.md](references/change-item-writing.md)，并按其中的准确、自足、克制原则和 `result_effect` 简化判断编写。不要把每项套入固定模板：代码中存在什么关系就说明什么关系，不存在的关系直接省略，不为凑齐栏目补写内容。

原始差异编号使用 `Dxxx#n`，由差异块编号和数组位置动态推导：

- 第 `n` 个 `raw_hunks` 条目为 `Dxxx#n`。
- 第 `n` 个 `differences` 条目为 `Dxxx#n`。
- `n` 从 1 开始。不得给 `raw_hunks` 或 `differences` 手工增加编号字段。
- 一个改动项可以引用多处原始差异，多个改动项也可以引用同一处原始差异。
- 每处有效原始差异至少要出现在一个 `diff_refs` 中；`normalized_hunks` 和 `evidence.json.ignored_changes` 不参与改动项引用。

模型不得修改 `evidence.json.script_snapshots`。快照只为脚本差异块保存完整脚本。

### 4. 生成报告

`render` 是生成 `report.md` 的唯一入口：

```bash
python3 "$ACCEPTANCE_SCRIPT" render \
  --run-dir "<证据包目录>"
```

[references/acceptance-report-template.md](references/acceptance-report-template.md) 只描述 `render` 的输出格式，不作为手工编写模板。

验收不提供全局状态。结论由 `blockers`、`scope_notes`、差异分析和改动项表达：

- `blockers` 非空：生成阻塞说明，不输出最终影响结论。
- `blockers` 为空：完成全部差异分析、改动项归并和覆盖检查后生成最终报告。
- 未知项、可能影响和外部依赖保留在对应差异中，不改变整个 Job 的结论。

报告开头提供事实汇总：阻塞项、已分析差异、未分析范围、未知项、条件可能影响和范围外依赖数量。事实汇总不是全局状态。

最终报告依次展示改动概览、需要产品确认的改动项、其他技术改动、非脚本差异和审计明细。没有差异且未分析范围为空时说明“未发现差异”；存在未分析范围时说明“未发现支持类型 Task 的差异”。所有改动项均不改变业务结果时说明“未发现需要产品确认的业务改动”，技术改动和原始证据继续保留。

对于支持类型之外的 Task，只记录脚本、参数和依赖，标为“未进行逻辑和影响分析”，不生成该 Task 的差异块和影响结论。

### 5. 校验证据包

```bash
python3 "$ACCEPTANCE_SCRIPT" validate \
  --run-dir "<证据包目录>"
```

校验必须通过：

- 四个文件均存在且可解析。
- 每个差异块都有有效 `analysis`，且被 `report.md` 至少引用一次。
- `change_items` 字段完整，`diff_refs` 引用真实存在，并覆盖全部有效 `Dxxx#n`。
- 每个脚本差异块都有且只有一份完整 `script_snapshots`，差异块和快照保存的脚本内容摘要一致，快照脚本原文与摘要一致；新增或删除 Task 缺失的一侧为 `null`。
- `run.counts.change_blocks` 必须与实际差异块数量一致。
- 差异编号必须唯一且格式有效。
- 存在 `blockers` 时，报告不得输出最终影响结论。
- 报告必须展示全部 `blockers` 和 `scope_notes`。
- 报告不得引用不存在的差异块编号。
- `report.md` 必须与当前 `render` 的实际输出完全一致。

校验失败时修正证据包并重新校验，不得口头宣称已经完成。

## 表达要求

- 改动项归纳遵循 [references/change-item-writing.md](references/change-item-writing.md) 的通用规则，不套固定模板，不补写代码中不存在的关系。
- 代码事实、代码推断、未知项和业务判断必须分开。
- 公式和条件计算保留代码原式，不得用代数简化式替代代码事实。
- 必要时可补充固定值或输入示例，但必须明确它是解释，不能替代代码原式。
- 不逐行解释与结果无关的技术细节。

## 失败处理

- 外部数据获取阶段发生连接、认证、权限、Job 不存在或命令失败：停止在验收脚本启动之前，说明阻塞原因，不伪造 `review-input.json`，也不声称已经生成证据包。
- 验收脚本启动后输入不完整、关键脚本未进入中性输入或输入结构无效：`prepare` 记录具体 `blockers`，再由 `render` 生成阻塞报告。
- Task 映射歧义：写入 `blockers`，列出待确认项，不输出最终影响结论。
- 分析中出现未知逻辑：继续分析可见部分，在对应差异中列出未知点和影响范围。
- 改动项缺失、字段不完整、引用不存在或漏掉原始差异：修正 `changes.json.change_items` 后重新 `render` 和 `validate`。
- 脚本快照缺失或不完整：修复证据包生成逻辑，不能手工编辑 `report.md` 绕过校验。
- 任一证据包校验失败：不得交付最终报告。

## 参考文件

- 填写 `change_items` 前必读：[改动项归纳写作规则](references/change-item-writing.md)
- 准备中性输入：[review-input-schema.md](references/review-input-schema.md)
- 获取生产和待发布数据：[data-acquisition.md](references/data-acquisition.md)
- 匹配跨版本 Task：[task-matching.md](references/task-matching.md)
- 填写证据包字段：[evidence-bundle-schema.md](references/evidence-bundle-schema.md)
- 核对报告格式：[acceptance-report-template.md](references/acceptance-report-template.md)
