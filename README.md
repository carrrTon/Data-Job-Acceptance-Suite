# YH 数据作业上线静态验收 Skill

用于在数据作业上线前，对比当前生产版本和待发布版本，输出一份可核对、可追踪的静态审查证据包。

核心目标是帮助产品经理回答：

- 待发布代码实际改了什么？
- 会影响哪些字段、行集合和输出？
- 审查中哪些是代码事实，哪些是推断，哪些无法确认？

本 Skill 不负责业务符合性、风险等级或最终上线决定。

## 运行依赖

- Python 3.10 或更高版本。
- 已安装一个独立的数据获取 Skill，并能在当前 workspace 只读取得生产版本和待发布版本数据。
- 数据获取 Skill 按 [review-input-schema.md](references/review-input-schema.md) 产出中性输入 `review-input.json`。

本仓库不包含具体平台的数据获取实现。默认使用 `$CODEX_HOME/skills` 或 `~/.codex/skills` 下的 Skill 路径，也可以通过 `ACCEPTANCE_SCRIPT` 和 `WORKSPACE` 覆盖。

## 产品经理怎么使用

向 Codex 提供 Job 名称即可，例如：

```text
用 $yh-data-job-acceptance 审查
job_example
```

不需要额外提供 workspace。Codex 自动使用当前会话所在的项目工作区；workspace 只用于确定证据包位置和执行上下文。

审查完成后重点看：

```text
<workspace>/yh-data-job-acceptance/<jobName>/<timestamp>/report.md
```

`report.md` 是产品经理阅读的报告，只能由 `render` 生成。模型填写 `changes.json.analysis` 和 `changes.json.change_items`，不得手工编辑 `report.md` 或脚本快照。

## 架构

```text
用户提供 Job 名称
                |
                v
          SKILL.md 工作流
  自动使用当前会话 workspace
                |
                v
      外部数据获取 Skill
 按该 Skill 当前说明只读获取数据
                |
                v
        review-input.json
      中性、版本化的数据契约
                |
                v
    scripts/data_job_review.py
 只处理本地输入、差异和证据
                |
                v
  生成 changes/evidence/run -> 模型分析并归纳改动项 -> render report -> validate
```

数据获取和验收核心已经解耦：

- `SKILL.md` 说明如何按外部数据获取 Skill 的当前文档取得数据。
- `data_job_review.py` 不包含外部命令、认证方式、endpoint 或平台原始字段。
- 外部数据获取 Skill 更新命令和接口时，只需要调整数据交接步骤。
- 验收核心只依赖稳定的 `review-input.json`。
- 不执行 SQL、测试、审批或发布。

## 如何获取生产和待发布脚本

具体能力和字段转换见 [data-acquisition.md](references/data-acquisition.md)。实际命令以当前环境安装的数据获取 Skill 文档为准。

如果无法取得完整脚本，应停止并说明能力缺口，不能猜测、拼接或使用过期离线副本。

## 文件职责

| 文件 | 职责 |
|---|---|
| `SKILL.md` | 定义触发方式、边界、工作流和输出要求 |
| `scripts/data_job_review.py` | 本地 Task 匹配、差异生成、报告渲染和结构校验 |
| `references/acceptance-report-template.md` | `render` 输出格式说明，不作为手工编辑模板 |
| `references/evidence-bundle-schema.md` | 四个证据文件和分析字段的结构说明 |
| `references/change-item-writing.md` | 改动项标题、代码改动和结果影响的通用写法 |
| `references/data-acquisition.md` | 外部数据获取 Skill 的接入边界和中性输入字段转换 |
| `references/review-input-schema.md` | 数据获取 Skill 与验收 Skill 之间的中性交接格式 |
| `agents/openai.yaml` | Skill 在 Codex 中的展示名称和默认提示词 |
| `tests/test_data_job_review.py` | 使用脱敏 fixture 验证正常和异常路径 |

## 执行阶段

### 1. prepare

读取已经准备好的中性输入，校验后生成 `changes.json`、`evidence.json` 和 `run.json`。`report.md` 只由后续 `render` 生成。

```bash
python3 scripts/data_job_review.py prepare \
  --job-name "<jobName>" \
  --workspace "$PWD" \
  --input "<review-input.json>"
```

主要工作：

- 校验中性输入版本和 Job 名称。
- 建立生产和待发布 Task 清单。
- 按“Task 名称 + Task 类型”匹配。
- 识别新增、删除、疑似重命名和类型替换。
- 校验完整脚本和平台指纹是否已由数据获取步骤提供。
- 生成原始文本差异和规范化差异。
- 为差异分配 `D001`、`D002` 等稳定编号。
- 按差异块编号和数组位置动态推导 `D001#1` 等原始差异引用。
- 初始化空的 `change_items`。
- 为脚本差异块生成 `evidence.json.script_snapshots`，保存完整生产和待发布脚本。

### 2. 静态分析与改动项归纳

模型读取 `changes.json`，逐项填写每个差异块的 `analysis`：

- 生产代码原式。
- 待发布代码原式。
- 一句话影响概览。
- 触发条件。
- 行集合变化。
- 表、分区和列级影响。
- 确定影响、条件可能影响和未知项。

完成分析后，模型在 `changes.json.change_items` 中按业务含义归纳改动项：

- 填写标题、代码改动、结果影响和 `result_effect`。
- 引用脚本差异时填写关键代码片段及业务含义。
- 使用 `diff_refs` 引用动态推导的 `Dxxx#n`，覆盖每处有效原始差异。
- 按需填写生效条件和上线前核对事项。
- 填写前阅读 [change-item-writing.md](references/change-item-writing.md)。只说明代码中实际存在且影响理解的关系，不套固定模板，不为覆盖固定栏目补写内容。

不得删除脚本生成的差异块来制造完整结果，不得修改脚本快照，也不得手工编辑 `report.md`。

### 3. render

`render` 是生成 `report.md` 的唯一入口，根据 `blockers` 选择阻塞报告或最终报告。最终报告依次展示改动概览、需要产品确认的改动项、其他技术改动、非脚本差异和审计明细；审计明细包含完整脚本快照。`result_effect=no` 的技术改动放在主改动项之后，不进入顶部优先确认清单。

```bash
python3 scripts/data_job_review.py render \
  --run-dir "<证据包目录>"
```

### 4. validate

校验报告和证据包是否一致。

```bash
python3 scripts/data_job_review.py validate \
  --run-dir "<证据包目录>"
```

校验内容包括：

- 四个文件均存在且可解析。
- 每个差异块都有有效分析。
- 改动项字段完整，引用真实存在，并覆盖全部有效 `Dxxx#n`。
- 每个脚本差异块都有唯一、完整的 `script_snapshots`。
- 每个差异编号都被报告引用。
- 报告没有引用不存在的差异编号。
- 阻塞项存在时，报告不得输出最终影响结论。
- 报告与当前 `render` 的实际输出完全一致。

## 结论表达

不提供 `COMPLETE / PARTIAL / INCOMPLETE` 全局状态。报告直接展示具体事实：

- `blockers`：缺少关键证据或映射未确认，不能输出最终影响结论。
- `scope_notes`：哪些范围没有纳入静态分析。
- 差异块中的 `unknowns`、`possible_impacts` 和 `external_dependencies`：具体改动中的未知项和条件影响。

报告开头提供事实汇总：阻塞项、已分析差异、未分析范围、未知项、条件可能影响和范围外依赖数量。

报告只列出有效差异。仅影响平台展示的脚本参数元数据、版本内 Task ID、重复参数和空结构变化不会生成差异块，而是记录在 `evidence.json.ignored_changes` 中供审计。

`validate` 通过只表示证据包结构和交叉引用完整，不表示业务验收通过或允许上线。

## 输出证据包

```text
yh-data-job-acceptance/
  <jobName>/
    <YYYYMMDDTHHMMSS+0800>/
      report.md
      changes.json
      evidence.json
      run.json
```

每次执行都会创建新目录，不覆盖历史结果。

| 文件 | 内容 |
|---|---|
| `report.md` | 产品经理阅读的最终报告 |
| `changes.json` | 差异块、逐项影响分析、改动项和交叉引用 |
| `evidence.json` | Task 清单、平台指纹、参数、依赖、映射候选和脚本快照 |
| `run.json` | 读取上下文、阻塞原因、警告和范围限制 |

## 本地脚本保存说明

本 Skill 不把脚本保存为独立的 `.sql` 或 `.py` 文件，也不写入原来的离线开发目录。

`review-input.json` 由数据获取步骤提供。验收脚本只读取它，不负责创建、覆盖或删除；如果调用方把该文件保存在本地，其中可能包含完整生产脚本和待发布脚本。

证据包会在 `changes.json` 中保存差异内容，并在 `evidence.json.script_snapshots` 中为发生脚本差异的 Task 保存完整生产和待发布脚本：

- 同一个 Task 少量修改：`changes.json` 保存改动片段和上下文，快照保存该 Task 两侧完整脚本。
- 新增或删除 Task：缺失版本对应快照一侧为 `null`，存在的一侧保存完整脚本。
- 未修改脚本或只有参数、依赖、映射变化：不保存完整脚本快照。

证据包可能包含生产代码，应按内部代码材料管理，不要随意外发。

## Task 匹配

Task 跨版本匹配键为“Task 名称 + Task 类型”。新增、删除、疑似重命名和类型替换的完整处理规则见 [SKILL.md](SKILL.md)。

确认映射后通过 `--mapping` 重新执行 `prepare`。输入格式见 [review-input-schema.md](references/review-input-schema.md)，映射格式见 [evidence-bundle-schema.md](references/evidence-bundle-schema.md)。

## 支持的 Task

首版进行逻辑分析的 Task 类型：

- `hive`
- `doris`
- `spark`
- `python`

其他类型只保留脚本、参数和依赖信息，标为未进行逻辑分析，不生成该 Task 的影响结论。

## jobParameters 的处理

`jobParameters` 属于 Job 级开发和平台配置，不进入产品经理的迭代逻辑验收。

本 Skill：

- 不比较 `jobParameters`。
- 不生成 `job_parameters` 差异块。
- 不因生产版本未返回 `jobParameters` 而阻断。
- 不在产品报告中展示 `jobParameters`。

Job 级技术配置由开发负责。产品验收关注 Task 代码、输入输出、目标表、分区、字段计算、行集合和依赖关系。

## 版本和一致性

- 使用当前组织和当前 workspace。
- 不自动切换组织或 VS Code 窗口。
- 只在读取时点记录版本。
- 不在审查结束后重新校验版本 ID。
- 报告不构成稳定快照。

如果审查期间待发布版本被修改，应重新执行 Skill。

## 静态分析边界

本 Skill 不做动态验证：

- 不执行 SQL。
- 不运行 Spark 或 PySpark。
- 不查询表数据验证代码效果。
- 不测试 Job。
- 不验证外部 Git 模块、第三方包或未知 UDF 的内部实现。

动态 SQL、运行时拼接表名、未知 UDF、外部模块和无法解释的配置必须标为未知。

## 开发验证

运行测试：

```bash
python3 -m unittest discover -s tests -v
```

校验 Skill 结构：

```bash
python3 ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py .
```

测试使用脱敏 fixture，不连接生产平台：

- 无差异和仅注释变化。
- 代码逻辑与行集合变化。
- 新增、删除和疑似重命名。
- 同名 Task 类型替换。
- 脚本指纹缺失。
- 中性输入缺少脚本时产生阻塞项。
- 混合 Job 中的未支持 Task。
- 未知逻辑、差异完整性、编号唯一性和交叉引用失败。

## 设计原则

1. 产品经理看业务可读的逻辑影响，开发可以回查代码证据。
2. 代码事实、代码推断和未知项必须分开。
3. 缺少真正影响结论的关键证据时停止，不猜测。
4. 缺少开发侧技术配置时不阻断产品验收。
5. 每个差异必须进入结构化差异索引，不能靠口头遗漏。
6. 历史结论不能替代本次版本审查。
