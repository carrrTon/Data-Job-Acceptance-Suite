# 中性审查输入

`review-input.json` 是数据获取 Skill 与上线验收 Skill 之间的交接格式。

验收脚本只认识这个格式，不认识平台命令、认证方式、endpoint 或平台原始响应。

## 完整结构

```json
{
  "schema_version": 1,
  "job": {
    "name": "job_example",
    "id": 27596,
    "organization": {
      "code": "org_code",
      "name": "组织名称"
    },
    "workspace": "/path/to/workspace",
    "read_at": "2026-11-20T10:00:00+08:00"
  },
  "production": {
    "version_id": "production-version-label",
    "tasks": [
      {
        "key": "task_a",
        "name": "task_a",
        "type": "hive",
        "id": "10001",
        "script": "select 1",
        "script_sha256": "platform-fingerprint",
        "script_bytes": 8,
        "script_parameters": [],
        "task_parameters": {}
      }
    ],
    "dependencies": {
      "nodes": [],
      "edges": []
    },
    "warnings": [],
    "mapping_warnings": []
  },
  "pending": {
    "version_id": "pending-version-label",
    "tasks": [
      {
        "key": "task_a",
        "name": "task_a",
        "type": "hive",
        "id": "20001",
        "script": "select 1",
        "script_sha256": "platform-fingerprint",
        "script_bytes": 8,
        "script_parameters": [],
        "task_parameters": {}
      }
    ],
    "dependencies": {
      "nodes": [],
      "edges": []
    },
    "warnings": [],
    "mapping_warnings": []
  }
}
```

## 顶层字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `schema_version` | 是 | 固定为 `1` |
| `job` | 是 | 当前审查 Job |
| `production` | 是 | 当前生产版本 |
| `pending` | 是 | 当前待发布版本 |

## job

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` | 是 | Job 名称，必须与命令参数一致 |
| `id` | 否 | Job ID |
| `organization` | 否 | 当前组织信息，只用于报告记录 |
| `workspace` | 否 | 数据读取所在 workspace |
| `read_at` | 否 | 数据读取时间；缺失时使用本地生成时间 |

## version

`production` 和 `pending` 使用相同结构。

| 字段 | 必填 | 说明 |
|---|---|---|
| `version_id` | 否 | 版本标识，优先使用平台版本 ID |
| `tasks` | 是 | 完整 Task 数组 |
| `dependencies` | 是 | 包含 `nodes` 和 `edges` 数组 |
| `warnings` | 否 | 普通说明，不影响状态 |
| `mapping_warnings` | 否 | Task 映射待确认提示；未确认时写入 `blockers` |

## task

| 字段 | 必填 | 说明 |
|---|---|---|
| `key` | 否 | 输入内的唯一标识；缺失时使用 `name` |
| `name` | 是 | Task 名称 |
| `type` | 是 | Task 类型 |
| `id` | 否 | 当前版本内的 Task ID，不作为跨版本匹配键 |
| `script` | 是 | 完整脚本文本 |
| `script_sha256` | 是 | 平台提供的脚本指纹，作为不透明相等性标识 |
| `script_bytes` | 否 | 脚本字节数 |
| `script_parameters` | 是 | 脚本参数；没有参数时传空数组，保留完整字段 |
| `task_parameters` | 是 | Task 参数；没有参数时传空对象，保留完整字段 |

## Task 映射提示

当外部数据无法确定生产 Task 和待发布 Task 的映射时，在 `mapping_warnings` 中写入说明。

用户确认后，可以在 mapping 文件中写入：

```json
{
  "confirm_mapping_warnings": true
}
```

或提供明确的 `renamed`、`replaced` 映射。

## 数据责任

数据获取 Skill 负责保证：

- Job 精确匹配。
- 生产和待发布 Task 清单完整。
- 脚本没有被省略、截断或改写。
- 脚本指纹、参数和依赖来自平台返回值。

上线验收 Skill 负责保证：

- 全部 Task 和差异被覆盖。
- 每个差异有稳定编号。
- 分析、报告和状态一致。
- 缺少关键输入时停止。
