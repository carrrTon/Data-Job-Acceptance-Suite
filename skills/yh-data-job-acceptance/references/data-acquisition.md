# 平台数据获取与交接

平台数据由独立的数据获取 Skill 负责。执行前先阅读当前环境或用户指定的外部 Skill 的 `SKILL.md`；外部文档与本文冲突时，以外部文档为准。

本仓库不包含具体平台的数据获取实现。外部 Skill 可以按自己的方式组织命令和配置，只要按 [review-input-schema.md](review-input-schema.md) 生成 `review-input.json`，就不需要修改 `data_job_review.py`。

## 推荐获取顺序

1. 确认当前组织、workspace 和登录态。
2. 优先一次批量读取指定 Job 的生产版本和待发布版本。
3. 取得 Job ID、Task 清单、脚本文本、脚本指纹、Task 参数和脚本参数。
4. 取得两个版本的 Task 依赖节点和边。
5. 如果批量结果中的脚本被省略、截断或只返回读取地址，使用外部 Skill 当前提供的单 Task 读取能力补全。
6. 确认两个版本都完整后，转换为 `review-input.json`。

只使用外部 Skill 的只读能力。禁止使用保存、覆盖、测试、覆盖生产脚本、审批或发布能力。

## 适配器需要提供的能力

外部数据获取 Skill 应提供以下只读能力：

- 确认当前组织、workspace 和登录态。
- 一次读取指定 Job 的生产版本和待发布版本。
- 批量结果省略、截断或只返回读取地址时，补读单个 Task 的完整脚本。
- 取得版本 ID、Task 清单、脚本文本、脚本指纹、脚本参数、Task 参数和依赖关系。

具体命令、认证和平台字段由外部 Skill 自己说明。公开仓库不记录组织专属命令；内部部署可以在私有 Skill 或私有文档中提供对应说明。

## 数据完整性要求

- Job 名称在当前组织内唯一。
- 生产版本和待发布版本的 Task 清单完整。
- 每个 Task 包含完整脚本、类型、版本内 ID 和平台脚本指纹。
- Task 参数和脚本参数完整读取。
- Task 依赖关系完整读取。
- 不把本地历史离线副本当作当前生产版本，除非外部 Skill 明确确认该副本与当前平台版本一致。
- 不把外部 Skill 的临时返回结构直接交给验收脚本。
- 无法确认哪个工具能取得完整脚本时停止，不猜测或手工拼接脚本。

## 转换为中性输入

按以下映射生成 `review-input.json`：

| 外部结果 | 中性输入 |
|---|---|
| Job 名称、Job ID、组织、读取时间 | `job.name`、`job.id`、`job.organization`、`job.read_at` |
| 生产版本 | `production` |
| 待发布版本 | `pending` |
| 版本 ID | `version_id` |
| Task 名称 | `tasks[].name` |
| Task 类型 | `tasks[].type` |
| 版本内 Task ID | `tasks[].id` |
| 完整脚本文本 | `tasks[].script` |
| 平台脚本指纹 | `tasks[].script_sha256` |
| 脚本参数 | `tasks[].script_parameters` |
| Task 参数 | `tasks[].task_parameters` |
| 版本依赖节点和边 | `dependencies.nodes`、`dependencies.edges` |
| Task 映射待确认提示 | `mapping_warnings` |

脚本参数和 Task 参数按平台返回值完整传入。只有在外部 Skill 能确认某字段只影响展示且不参与执行时，才可在转换时剔除，并在 `warnings` 中说明。

映射完成后按 [review-input-schema.md](review-input-schema.md) 校验。

## 失败处理

- 连接、认证、权限、Job 不存在、Job 名称不唯一或外部命令失败：停止在验收脚本启动之前，说明阻塞原因。
- 外部 Skill 无法返回完整脚本：停止，不生成伪造的 `review-input.json`。
- 外部 Skill 返回空 Task 清单：不能视为无差异，按读取不完整处理并停止。
- 数据已成功交给验收脚本，但中性输入缺少关键字段：由 `prepare` 记录具体 `blockers`，再由 `render` 生成阻塞报告。
