# 证据包结构

## 文件职责

- `report.md`：由 `render` 生成的产品经理报告。存在差异时必须引用全部差异块；模型不得手工编辑。
- `changes.json`：结构化差异索引、逐项分析和改动项。不得删除脚本生成的差异块。
- `evidence.json`：Task 清单、平台指纹、参数、依赖、映射候选和脚本差异快照。
- `run.json`：读取上下文、阻塞原因、警告和范围说明。

## 结论模型

证据包不提供全局状态：

- `blockers` 非空时，报告只列阻塞原因和影响范围，不输出最终影响结论。
- `blockers` 为空时，完成全部差异分析并生成最终报告。
- `scope_notes` 记录未纳入静态分析的范围，不改变整个 Job 的结论。
- 未知项、可能影响和外部依赖记录在对应差异块中。

## 有效差异

报告只列出会影响产品判断的有效差异：

- 脚本参数比较全部字段，仅忽略参数顺序；脚本参数内容或展示元数据变化都会生成差异块。
- Task 参数忽略版本内 `id`、重复的 `scriptParameters` 和空动态参数，其余字段变化生成差异块。
- Task 参数从空变为有值或从有值变为空，都会生成差异块；无法确认是否生效的平台补充字段，应由数据获取阶段在转换中性输入时剔除。
- 依赖关系忽略版本内 Task ID，只比较 Task 名称、类型和依赖拓扑。

被忽略的原始差异保存在 `evidence.json.ignored_changes`，不进入 `changes.json` 和报告的有效差异。

## 原始差异编号

每个有效原始条目使用 `Dxxx#n` 定位，编号由差异块编号和数组位置动态推导：

- 脚本差异块的第 `n` 个 `raw_hunks` 条目记作 `Dxxx#n`。
- 配置差异块的第 `n` 个 `differences` 条目记作 `Dxxx#n`。
- `n` 从 1 开始，例如 `D001#3`。
- `raw_hunks` 和 `differences` 不保存派生编号字段。
- `normalized_hunks` 和 `ignored_changes` 不参与改动项引用。

## changes.json

每个差异块包含：

```json
{
  "id": "D001",
  "task": "task_name",
  "task_type": "hive",
  "kind": "script",
  "raw_changed": true,
  "normalized_equal": false,
  "old_sha256": "platform production fingerprint",
  "new_sha256": "platform pending fingerprint",
  "production_content_sha256": "local production script sha256",
  "pending_content_sha256": "local pending script sha256",
  "raw_hunks": [],
  "normalized_hunks": [],
  "analysis": null
}
```

`kind` 在 JSON 中使用稳定英文枚举；报告展示时转换为中文：

| JSON 枚举 | 报告显示 |
|---|---|
| `script` | 脚本内容 |
| `script_parameters` | 脚本参数 |
| `task_parameters` | Task 参数 |
| `dependencies` | 依赖关系 |
| `task_mapping` | Task 映射 |

`changes.json` 还包含 `change_items`、`analysis_contract` 和 `change_item_contract`。`prepare` 把 `change_items` 初始化为空数组。

## change_items

模型完成全部差异块的 `analysis` 后，填写平铺的改动项：

```json
{
  "change_items": [
    {
      "title": "示例指标按分组键和类型分别汇总",
      "code_change": "作业在明细记录中保留分组键和类型。示例指标按主键、分组键和类型汇总；结果关联明细时要求双方分组键和类型一致。生产版本会合并同一主键的全部类型。",
      "result_impact": "同一主键存在多个类型时，示例指标、状态和展示字段可能变化。",
      "result_effect": "yes",
      "production_code": "生产版本关键代码片段",
      "pending_code": "待发布版本关键代码片段",
      "code_meaning": "这段关联条件决定结果读取哪个分组键和类型的示例指标。",
      "trigger_conditions": ["进入类型汇总分支时生效"],
      "prelaunch_checks": ["上线前确认类型过滤条件"],
      "diff_refs": ["D001#2", "D001#5"]
    }
  ]
}
```

字段规则：

- `title`、`code_change`、`result_impact` 必须是非空字符串。
- `result_effect` 只能是 `yes`、`no`、`unknown`；简化判断见 [change-item-writing.md](change-item-writing.md)。`yes` 和 `unknown` 进入主要改动项及顶部优先确认清单；`no` 进入主改动项之后的“其他技术改动”。
- `diff_refs` 必须是非空数组，使用 `D\d{3,}#\d+` 格式；至少覆盖每个有效原始条目一次。
- 一个改动项可以引用多个 `Dxxx#n`，多个改动项也可以引用同一个 `Dxxx#n`。
- 引用脚本差异的改动项必须至少填写一段 `production_code` 或 `pending_code`，并填写 `code_meaning`。新增或删除脚本可以只填写存在的一侧。
- 纯配置改动项没有对应代码时，可以省略三个代码字段。
- `trigger_conditions`、`prelaunch_checks` 可以省略或使用字符串数组；报告不展示空列表。
- 数组顺序就是报告中的改动项编号，不增加独立改动项 ID。

`title`、`code_change` 和 `result_impact` 的写法遵循 [change-item-writing.md](change-item-writing.md)。规则不要求固定结构；只写代码和证据支持、且读者理解改动所必需的关系。

## analysis

每个差异块的 `analysis` 必须是对象：

```json
{
  "summary": "一句话说明改了什么和可能影响什么",
  "impact_summary": "一句话说明对产品结果的影响",
  "production_code": "保留换行和缩进的生产代码原式",
  "pending_code": "保留换行和缩进的待发布代码原式",
  "behavior_change": "yes",
  "row_set_change": "none",
  "trigger_conditions": ["进入差异分支的条件"],
  "table_impacts": [
    {
      "before": "db.table_a",
      "after": "db.table_b",
      "change": "replace",
      "evidence": "fact"
    }
  ],
  "partition_impacts": [],
  "column_impacts": [
    {
      "before": "col_a",
      "after": "col_a",
      "change": "calculation_change",
      "evidence": "inference"
    }
  ],
  "certain_impacts": ["有代码条件直接支持的确定影响"],
  "possible_impacts": ["依赖未知逻辑才能成立的条件影响"],
  "unknowns": ["无法静态确定的逻辑"],
  "external_dependencies": ["未纳入代码审查的 import、UDF 或资源"]
}
```

枚举值：

- `behavior_change`：`yes`、`no`、`unknown`
- `row_set_change`：`none`、`possible`、`confirmed`、`unknown`
- `evidence` 建议使用：`fact`、`inference`、`unknown`

`unknown`、`possible_impacts` 和 `external_dependencies` 是逐项分析事实，不会引入全局状态。

`production_code` 和 `pending_code` 只对 `kind=script` 的差异块必填。字段必须是代码片段，保留原始换行和缩进，不得混入“生产版通过……计算……”这类说明文字。说明文字写入 `summary`、`trigger_conditions`、`certain_impacts` 和 `possible_impacts`。

## script_snapshots

`evidence.json.script_snapshots` 只为 `kind=script` 的差异块保存完整脚本：

```json
{
  "script_snapshots": [
    {
      "change_id": "D001",
      "task": "task_name",
      "task_type": "hive",
      "production_script": "完整生产脚本",
      "pending_script": "完整待发布脚本",
      "production_content_sha256": "本地生产脚本 SHA-256",
      "pending_content_sha256": "本地待发布脚本 SHA-256"
    }
  ]
}
```

规则：

- 每个脚本差异块必须有且只有一份快照，`change_id` 对应差异块编号。
- 普通修改块同时保存生产和待发布完整脚本。
- 新增 Task 的 `production_script` 为 `null`；删除 Task 的 `pending_script` 为 `null`。
- 脚本差异块和快照都保存脚本原文的本地 SHA-256（`production_content_sha256` / `pending_content_sha256`）；缺失的一侧为 `null`。
- 纯配置差异和未修改脚本不生成快照。
- 快照和摘要由 `prepare` 生成；模型不得手工修改。`render` 和 `validate` 会重新计算脚本摘要，并与差异块和快照中的摘要核对。

## Task 映射

疑似重命名：

```json
{
  "renamed": [
    {
      "production": {"name": "old_name", "type": "hive"},
      "pending": {"name": "new_name", "type": "hive"}
    }
  ]
}
```

同名类型替换：

```json
{
  "replaced": [
    {
      "production": {"name": "task_a", "type": "hive"},
      "pending": {"name": "task_a", "type": "spark"}
    }
  ]
}
```

确认外部数据中的 Task 映射提示：

```json
{
  "confirm_mapping_warnings": true
}
```

## 校验

完成 `changes.json` 后：

```bash
python3 scripts/data_job_review.py render --run-dir "<证据包目录>"
python3 scripts/data_job_review.py validate --run-dir "<证据包目录>"
```

`render` 根据 `blockers` 选择阻塞报告或最终报告，并且是生成 `report.md` 的唯一入口。`validate` 会校验阻塞项、差异块数量、编号唯一性、分析完整性、改动项结构、`Dxxx#n` 引用与全覆盖、脚本快照完整性及内容摘要、报告引用，以及报告是否与 `render` 的实际输出完全一致。
