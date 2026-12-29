#!/usr/bin/env python3
"""Build and validate a static data-job release review bundle."""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
import re
import sys
import tokenize
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from difflib import unified_diff
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


SCHEMA_VERSION = 1
SHANGHAI = ZoneInfo("Asia/Shanghai")
SUPPORTED_TASK_TYPES = {"hive", "doris", "spark", "sparksql", "python"}
CHANGE_ID_RE = re.compile(r"\bD(\d{3,})\b")
RAW_DIFFERENCE_REF_RE = re.compile(r"^(D\d{3,})#([1-9]\d*)$")
PY_IMPORT_RE = re.compile(r"^\s*(?:from\s+([A-Za-z_][\w.]*)|import\s+([A-Za-z_][\w.]*))", re.MULTILINE)


class ReviewError(RuntimeError):
    """A deterministic review error that should be recorded in the bundle."""


@dataclass
class TaskRecord:
    side: str
    source_key: str
    name: str
    task_type: str
    task_id: Any
    script: str | None
    script_bytes: int | None
    script_sha256: str | None
    script_parameters: Any
    task_parameters: dict[str, Any]
    has_script_parameters: bool
    has_task_parameters: bool

    @property
    def key(self) -> tuple[str, str]:
        return self.name, self.task_type

    def evidence(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "source_key": self.source_key,
            "task_name": self.name,
            "task_type": self.task_type,
            "task_id": self.task_id,
            "script_sha256": self.script_sha256,
            "script_bytes": self.script_bytes,
            "script_collected": isinstance(self.script, str),
            "script_parameters": self.script_parameters,
            "task_parameters": self.task_parameters,
            "has_script_parameters": self.has_script_parameters,
            "has_task_parameters": self.has_task_parameters,
        }


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_text(path: Path, value: str) -> None:
    path.write_text(value.rstrip() + "\n", encoding="utf-8")


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def safe_component(value: str) -> str:
    cleaned = value.strip().replace("/", "_").replace("\\", "_")
    cleaned = cleaned.replace("\x00", "_")
    return cleaned if cleaned not in {"", ".", ".."} else "unknown-job"


def make_run_dir(workspace: Path, output_root: Path | None, job_name: str) -> Path:
    root = output_root or workspace / "yh-data-job-acceptance"
    stamp = now_shanghai().strftime("%Y%m%dT%H%M%S%z")
    base = root / safe_component(job_name) / stamp
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{suffix}")
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def load_review_input(path: Path, job_name: str) -> dict[str, Any]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ReviewError("review-input.json 必须是 JSON 对象")
    if value.get("schema_version") != 1:
        raise ReviewError("review-input.schema_version 必须为 1")
    job = value.get("job")
    if not isinstance(job, dict):
        raise ReviewError("review-input.job 必须是对象")
    input_job_name = str(job.get("name") or "")
    if input_job_name != job_name:
        raise ReviewError(
            f"review-input Job 名称不一致：参数为 {job_name}，输入为 {input_job_name}"
        )
    for side in ("production", "pending"):
        version = value.get(side)
        if not isinstance(version, dict):
            raise ReviewError(f"review-input.{side} 必须是对象")
        if not isinstance(version.get("tasks"), list):
            raise ReviewError(f"review-input.{side}.tasks 必须是数组")
        dependencies = version.get("dependencies")
        if not isinstance(dependencies, dict):
            raise ReviewError(f"review-input.{side}.dependencies 必须是对象")
        if not isinstance(dependencies.get("nodes"), list):
            raise ReviewError(f"review-input.{side}.dependencies.nodes 必须是数组")
        if not isinstance(dependencies.get("edges"), list):
            raise ReviewError(f"review-input.{side}.dependencies.edges 必须是数组")
    return value


def parse_tasks(version: dict[str, Any], side: str) -> tuple[list[TaskRecord], dict[str, Any]]:
    tasks: list[TaskRecord] = []
    for index, value in enumerate(version["tasks"]):
        if not isinstance(value, dict):
            raise ReviewError(f"review-input.{side}.tasks[{index}] 必须是对象")
        name = str(value.get("name") or "").strip()
        task_type = str(value.get("type") or "").strip().lower()
        if not name or not task_type:
            raise ReviewError(
                f"review-input.{side}.tasks[{index}] 缺少 name 或 type"
            )
        script = value.get("script") if isinstance(value.get("script"), str) else None
        tasks.append(
            TaskRecord(
                side=side,
                source_key=str(value.get("key") or name),
                name=name,
                task_type=task_type,
                task_id=value.get("id"),
                script=script,
                script_bytes=(
                    value.get("script_bytes")
                    if isinstance(value.get("script_bytes"), int)
                    else None
                ),
                script_sha256=(
                    str(value.get("script_sha256"))
                    if value.get("script_sha256")
                    else None
                ),
                script_parameters=value.get("script_parameters"),
                task_parameters=(
                    value.get("task_parameters")
                    if isinstance(value.get("task_parameters"), dict)
                    else {}
                ),
                has_script_parameters="script_parameters" in value,
                has_task_parameters="task_parameters" in value,
            )
        )
    dependencies = version["dependencies"]
    meta = {
        "version_id": version.get("version_id"),
        "label": version.get("label") or side,
        "nodes": dependencies.get("nodes", []),
        "edges": dependencies.get("edges", []),
        "warnings": version.get("warnings", []),
        "mapping_warnings": version.get("mapping_warnings", []),
    }
    return tasks, meta


def _normalize_python(source: str) -> str:
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        parts: list[str] = []
        for token in tokens:
            if token.type in {
                tokenize.COMMENT,
                tokenize.ENCODING,
                tokenize.NL,
                tokenize.ENDMARKER,
            }:
                continue
            if token.type == tokenize.INDENT:
                parts.append("<INDENT>")
            elif token.type == tokenize.DEDENT:
                parts.append("<DEDENT>")
            elif token.type == tokenize.NEWLINE:
                parts.append("<NEWLINE>")
            else:
                parts.append(token.string)
        return "\x00".join(parts)
    except (tokenize.TokenError, IndentationError):
        return "PYTHON_TOKENIZE_FAILED\x00" + source.strip()


def content_sha256(value: str | None) -> str | None:
    if value is None:
        return None
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_quoted_source(source: str, python: bool = False) -> str:
    output: list[str] = []
    index = 0
    length = len(source)
    quote: str | None = None
    line_comment = False
    block_comment = False
    preserve_comment = False
    while index < length:
        char = source[index]
        pair = source[index : index + 2]
        if line_comment:
            if char == "\n":
                line_comment = False
                output.append(" ")
            index += 1
            continue
        if block_comment:
            if pair == "*/":
                if preserve_comment:
                    output.append("*/")
                block_comment = False
                preserve_comment = False
                index += 2
            else:
                if preserve_comment:
                    output.append(char)
                index += 1
            continue
        if quote:
            output.append(char)
            if char == "\\" and index + 1 < length:
                output.append(source[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in {"'", '"', "`"}:
            quote = char
            output.append(char)
            index += 1
            continue
        if not python and pair == "--":
            line_comment = True
            index += 2
            continue
        if python and char == "#":
            line_comment = True
            index += 1
            continue
        if not python and pair == "/*":
            preserve_comment = source[index : index + 3] == "/*+"
            block_comment = True
            if preserve_comment:
                output.append("/*+")
                index += 3
            else:
                output.append(" ")
                index += 2
            continue
        if char.isspace():
            output.append(" ")
            index += 1
            continue
        output.append(char)
        index += 1
    return re.sub(r"\s+", " ", "".join(output)).strip()


def normalize_source(source: str, task_type: str) -> str:
    if task_type == "python":
        return _normalize_python(source)
    return _normalize_quoted_source(source)


def unified_hunks(old: str, new: str, context: int = 3) -> list[dict[str, Any]]:
    if old == new:
        return []
    lines = list(
        unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile="production",
            tofile="pending",
            lineterm="",
            n=context,
        )
    )
    hunks: list[dict[str, Any]] = []
    current_header = ""
    current_lines: list[str] = []
    for line in lines:
        if line.startswith("@@"):
            if current_header:
                hunks.append({"header": current_header, "lines": current_lines})
            current_header = line
            current_lines = []
        elif current_header:
            current_lines.append(line)
    if current_header:
        hunks.append({"header": current_header, "lines": current_lines})
    return hunks


def flatten_json(value: Any, prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    if isinstance(value, dict):
        for key in sorted(value):
            child = f"{prefix}.{key}" if prefix else str(key)
            result.update(flatten_json(value[key], child))
    elif isinstance(value, list):
        result[prefix or "$"] = json_text(value)
    else:
        result[prefix or "$"] = json_text(value)
    return result


def config_differences(old: Any, new: Any, prefix: str = "") -> list[dict[str, Any]]:
    old_flat = flatten_json(old, prefix)
    new_flat = flatten_json(new, prefix)
    differences: list[dict[str, Any]] = []
    for key in sorted(set(old_flat) | set(new_flat)):
        if old_flat.get(key) != new_flat.get(key):
            differences.append(
                {
                    "path": key,
                    "old": old_flat.get(key),
                    "new": new_flat.get(key),
                }
            )
    return differences


def canonical_script_parameters(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    normalized = []
    for item in value:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        normalized.append({key: item[key] for key in sorted(item)})
    return sorted(normalized, key=json_text)


def canonical_task_parameters(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    normalized = {
        key: item
        for key, item in value.items()
        if key not in {"id", "scriptParameters"}
    }
    dynamic = normalized.get("dynamicParamDto")
    if isinstance(dynamic, dict):
        dynamic = dict(dynamic)
        if dynamic.get("dynamicSimpleParamDtos") == []:
            dynamic.pop("dynamicSimpleParamDtos", None)
        if dynamic:
            normalized["dynamicParamDto"] = dynamic
        else:
            normalized.pop("dynamicParamDto", None)
    return normalized


def canonical_dependencies(nodes: Any, edges: Any) -> dict[str, Any]:
    node_list = nodes if isinstance(nodes, list) else []
    edge_list = edges if isinstance(edges, list) else []
    id_to_name: dict[str, str] = {}
    canonical_nodes = []
    for node in node_list:
        if not isinstance(node, dict):
            canonical_nodes.append(node)
            continue
        name = str(node.get("taskName") or node.get("name") or "")
        task_type = str(node.get("taskType") or node.get("type") or "")
        for id_key in ("taskId", "node", "id"):
            if node.get(id_key) is not None:
                id_to_name[str(node[id_key])] = name
        canonical_nodes.append({"name": name, "type": task_type})

    def replace_references(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: replace_references(item)
                for key, item in sorted(value.items())
                if key not in {"id", "taskId", "node"}
            }
        if isinstance(value, list):
            return [replace_references(item) for item in value]
        if isinstance(value, (str, int)):
            text = str(value)
            return id_to_name.get(text, value)
        return value

    canonical_edges = [replace_references(edge) for edge in edge_list]
    canonical_nodes.sort(key=json_text)
    canonical_edges.sort(key=json_text)
    return {"nodes": canonical_nodes, "edges": canonical_edges}


def compare_task_configurations(
    production: TaskRecord,
    pending: TaskRecord,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    ignored: list[dict[str, Any]] = []
    old_script_parameters = canonical_script_parameters(production.script_parameters)
    new_script_parameters = canonical_script_parameters(pending.script_parameters)
    script_differences = config_differences(
        old_script_parameters,
        new_script_parameters,
    )
    raw_script_differences = config_differences(
        production.script_parameters,
        pending.script_parameters,
    )
    if raw_script_differences and not script_differences:
        ignored.append(
            {
                "task": pending.name,
                "source": "script_parameters",
                "reason": "仅脚本参数顺序变化，参数内容未变",
                "raw_differences": raw_script_differences,
            }
        )

    old_task_parameters = canonical_task_parameters(production.task_parameters)
    new_task_parameters = canonical_task_parameters(pending.task_parameters)
    raw_task_differences = config_differences(
        production.task_parameters,
        pending.task_parameters,
    )
    task_differences = config_differences(
        old_task_parameters,
        new_task_parameters,
    )
    if raw_task_differences and not task_differences:
        ignored.append(
            {
                "task": pending.name,
                "source": "task_parameters",
                "reason": "仅 Task ID、重复脚本参数或空结构变化",
                "raw_differences": raw_task_differences,
            }
        )
    return script_differences, task_differences, ignored


def imported_modules(script: str, task_type: str) -> list[str]:
    if task_type != "python":
        return []
    modules: set[str] = set()
    try:
        tree = ast.parse(script)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.split(".")[0])
    except SyntaxError:
        for match in PY_IMPORT_RE.finditer(script):
            name = match.group(1) or match.group(2)
            modules.add(name.split(".")[0])
    return sorted(modules)


def parse_task_map(mapping: Any) -> dict[str, Any]:
    if mapping is None:
        return {
            "confirm_mapping_warnings": False,
            "renamed": {},
            "replaced": {},
        }
    if not isinstance(mapping, dict):
        raise ReviewError("mapping 必须是 JSON 对象")
    output = {
        "confirm_mapping_warnings": mapping.get("confirm_mapping_warnings") is True,
        "renamed": {},
        "replaced": {},
    }
    for section in ("renamed", "replaced"):
        items = mapping.get(section, [])
        if not isinstance(items, list):
            raise ReviewError(f"mapping.{section} 必须是数组")
        for item in items:
            if not isinstance(item, dict):
                raise ReviewError(f"mapping.{section} 的条目必须是对象")
            production = item.get("production")
            pending = item.get("pending")
            if not isinstance(production, dict) or not isinstance(pending, dict):
                raise ReviewError(f"mapping.{section} 条目缺少 production 或 pending")
            prod_key = (str(production.get("name") or ""), str(production.get("type") or "").lower())
            dev_key = (str(pending.get("name") or ""), str(pending.get("type") or "").lower())
            if not all(prod_key) or not all(dev_key):
                raise ReviewError(f"mapping.{section} 条目的名称和类型不能为空")
            output[section][prod_key] = dev_key
    return output


def find_rename_candidates(
    production_only: list[TaskRecord],
    pending_only: list[TaskRecord],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for production in production_only:
        if production.script is None:
            continue
        prod_norm = normalize_source(production.script, production.task_type)
        for pending in pending_only:
            if pending.script is None:
                continue
            if prod_norm == normalize_source(pending.script, pending.task_type):
                candidates.append(
                    {
                        "production": {
                            "name": production.name,
                            "type": production.task_type,
                        },
                        "pending": {
                            "name": pending.name,
                            "type": pending.task_type,
                        },
                        "reason": "normalized_script_equal",
                    }
                )
    return candidates


def task_summary(
    status: str,
    production: TaskRecord | None,
    pending: TaskRecord | None,
) -> dict[str, Any]:
    representative = pending or production
    assert representative is not None
    return {
        "task_name": pending.name if pending else production.name,  # type: ignore[union-attr]
        "task_type": pending.task_type if pending else production.task_type,  # type: ignore[union-attr]
        "production_task_id": production.task_id if production else None,
        "pending_task_id": pending.task_id if pending else None,
        "production_sha256": production.script_sha256 if production else None,
        "pending_sha256": pending.script_sha256 if pending else None,
        "status": status,
    }


def add_script_change(
    blocks: list[dict[str, Any]],
    production: TaskRecord | None,
    pending: TaskRecord | None,
) -> dict[str, Any] | None:
    old = production.script if production else ""
    new = pending.script if pending else ""
    if old is None or new is None:
        return None
    raw_hunks = unified_hunks(old, new)
    if not raw_hunks:
        return None
    task_type = pending.task_type if pending else production.task_type  # type: ignore[union-attr]
    old_norm = normalize_source(old, task_type)
    new_norm = normalize_source(new, task_type)
    production_content_sha256 = content_sha256(
        production.script if production else None
    )
    pending_content_sha256 = content_sha256(
        pending.script if pending else None
    )
    block = {
        "id": f"D{len(blocks) + 1:03d}",
        "task": pending.name if pending else production.name,  # type: ignore[union-attr]
        "task_type": task_type,
        "kind": "script",
        "raw_changed": True,
        "normalized_equal": old_norm == new_norm,
        "old_sha256": production.script_sha256 if production else None,
        "new_sha256": pending.script_sha256 if pending else None,
        "production_content_sha256": production_content_sha256,
        "pending_content_sha256": pending_content_sha256,
        "raw_hunks": raw_hunks,
        "normalized_hunks": unified_hunks(old_norm, new_norm),
        "analysis": None,
    }
    blocks.append(block)
    return {
        "change_id": block["id"],
        "task": block["task"],
        "task_type": block["task_type"],
        "production_script": production.script if production else None,
        "pending_script": pending.script if pending else None,
        "production_content_sha256": production_content_sha256,
        "pending_content_sha256": pending_content_sha256,
    }


def add_config_change(
    blocks: list[dict[str, Any]],
    task_name: str,
    task_type: str,
    kind: str,
    differences: list[dict[str, Any]],
) -> None:
    if not differences:
        return
    blocks.append(
        {
            "id": f"D{len(blocks) + 1:03d}",
            "task": task_name,
            "task_type": task_type,
            "kind": kind,
            "raw_changed": True,
            "normalized_equal": False,
            "differences": differences,
            "analysis": None,
        }
    )


def build_bundle(
    job_info: dict[str, Any],
    workspace: Path,
    run_dir: Path,
    production_tasks: list[TaskRecord],
    pending_tasks: list[TaskRecord],
    production_meta: dict[str, Any],
    pending_meta: dict[str, Any],
    blockers: list[str],
    warnings: list[str],
    scope_notes: list[str],
    mapping_result: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    job_name = str(job_info["name"])
    organization = job_info.get("organization")
    production_by_key: dict[tuple[str, str], list[TaskRecord]] = defaultdict(list)
    pending_by_key: dict[tuple[str, str], list[TaskRecord]] = defaultdict(list)
    for task in production_tasks:
        production_by_key[task.key].append(task)
    for task in pending_tasks:
        pending_by_key[task.key].append(task)

    for key, values in production_by_key.items():
        if len(values) > 1:
            blockers.append(f"生产版本 Task 键不唯一：{key[0]}/{key[1]}")
    for key, values in pending_by_key.items():
        if len(values) > 1:
            blockers.append(f"待发布版本 Task 键不唯一：{key[0]}/{key[1]}")

    exact_keys = {
        key
        for key in set(production_by_key) & set(pending_by_key)
        if len(production_by_key[key]) == 1 and len(pending_by_key[key]) == 1
    }
    matched_pairs = {
        key: (production_by_key[key][0], pending_by_key[key][0])
        for key in exact_keys
    }
    unmatched_production = [
        task for key, values in production_by_key.items() if key not in exact_keys for task in values
    ]
    unmatched_pending = [
        task for key, values in pending_by_key.items() if key not in exact_keys for task in values
    ]

    confirmed_production_names: set[str] = set()
    confirmed_pending_names: set[str] = set()
    for section in ("renamed", "replaced"):
        for prod_key, dev_key in mapping_result[section].items():
            prod_values = production_by_key.get(prod_key, [])
            dev_values = pending_by_key.get(dev_key, [])
            if len(prod_values) != 1 or len(dev_values) != 1:
                blockers.append(
                    f"人工映射引用不存在或不唯一的 Task：{prod_key[0]} -> {dev_key[0]}"
                )
                continue
            production = prod_values[0]
            pending = dev_values[0]
            if production.name in confirmed_production_names or pending.name in confirmed_pending_names:
                blockers.append(f"人工映射重复引用 Task：{production.name} / {pending.name}")
                continue
            mapping_kind = "renamed" if section == "renamed" else "type_replaced"
            matched_pairs[("mapped", production.name + "->" + pending.name)] = (production, pending)
            confirmed_production_names.add(production.name)
            confirmed_pending_names.add(pending.name)
            unmatched_production = [task for task in unmatched_production if task is not production]
            unmatched_pending = [task for task in unmatched_pending if task is not pending]
            pending._mapping_kind = mapping_kind  # type: ignore[attr-defined]

    same_name_type_changes: list[dict[str, Any]] = []
    names_prod = {task.name for task in unmatched_production}
    names_dev = {task.name for task in unmatched_pending}
    for name in sorted(names_prod & names_dev):
        prod_group = [task for task in unmatched_production if task.name == name]
        dev_group = [task for task in unmatched_pending if task.name == name]
        for production in prod_group:
            for pending in dev_group:
                if production.task_type != pending.task_type:
                    same_name_type_changes.append(
                        {
                            "production": {"name": name, "type": production.task_type},
                            "pending": {"name": name, "type": pending.task_type},
                        }
                    )
    if same_name_type_changes:
        blockers.append("存在同名但类型变化的 Task，需在 mapping.replaced 中确认")

    rename_candidates = find_rename_candidates(unmatched_production, unmatched_pending)
    if rename_candidates:
        blockers.append("存在规范化脚本相同但名称不同的 Task，需在 mapping.renamed 中确认")

    warnings_in_meta: list[str] = []
    for side, meta in (("production", production_meta), ("pending", pending_meta)):
        values = meta.get("warnings", [])
        if isinstance(values, list):
            for value in values:
                text = json_text(value)
                warnings_in_meta.append(f"{side}: {text}")
        mapping_warnings = meta.get("mapping_warnings", [])
        if mapping_warnings and not mapping_result["confirm_mapping_warnings"]:
            blockers.append(f"{side} 版本存在待确认的 Task 映射提示")
            warnings_in_meta.extend(
                f"{side} mapping warning: {json_text(value)}"
                for value in mapping_warnings
            )

    tasks: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    script_snapshots: list[dict[str, Any]] = []
    ignored_changes: list[dict[str, Any]] = []
    for (prod_key, dev_key), (production, pending) in matched_pairs.items():
        supported = (
            production.task_type in SUPPORTED_TASK_TYPES
            and pending.task_type in SUPPORTED_TASK_TYPES
        )
        if supported:
            script_parameter_diffs, task_parameter_diffs, ignored = (
                compare_task_configurations(production, pending)
            )
        else:
            script_parameter_diffs, task_parameter_diffs, ignored = [], [], []
        ignored_changes.extend(ignored)
        if prod_key == "mapped":
            task_status = getattr(pending, "_mapping_kind", "renamed")
        else:
            same_sha = production.script_sha256 and production.script_sha256 == pending.script_sha256
            if supported and same_sha and production.script and pending.script:
                same_norm = normalize_source(
                    production.script, production.task_type
                ) == normalize_source(pending.script, pending.task_type)
                if not same_norm:
                    blockers.append(f"{production.name} 平台指纹相同但脚本文本不一致")
            config_changed = bool(script_parameter_diffs or task_parameter_diffs)
            task_status = "modified" if not same_sha or config_changed else "unchanged"
        tasks.append(task_summary(task_status, production, pending))
        if supported:
            snapshot = add_script_change(blocks, production, pending)
            if snapshot:
                script_snapshots.append(snapshot)
            add_config_change(
                blocks,
                pending.name,
                pending.task_type,
                "script_parameters",
                script_parameter_diffs,
            )
            add_config_change(
                blocks,
                pending.name,
                pending.task_type,
                "task_parameters",
                task_parameter_diffs,
            )

    for task in unmatched_production:
        tasks.append(task_summary("deleted", task, None))
        if task.task_type in SUPPORTED_TASK_TYPES:
            snapshot = add_script_change(blocks, task, None)
            if snapshot:
                script_snapshots.append(snapshot)
    for task in unmatched_pending:
        tasks.append(task_summary("added", None, task))
        if task.task_type in SUPPORTED_TASK_TYPES:
            snapshot = add_script_change(blocks, None, task)
            if snapshot:
                script_snapshots.append(snapshot)

    if mapping_result["renamed"]:
        for production, pending in matched_pairs.values():
            if getattr(pending, "_mapping_kind", "") != "renamed":
                continue
            if (
                production.task_type not in SUPPORTED_TASK_TYPES
                or pending.task_type not in SUPPORTED_TASK_TYPES
            ):
                continue
            blocks.append(
                {
                    "id": f"D{len(blocks) + 1:03d}",
                    "task": pending.name,
                    "task_type": pending.task_type,
                    "kind": "task_mapping",
                    "raw_changed": True,
                    "normalized_equal": True,
                    "differences": [
                        {
                            "path": "task_name",
                            "old": production.name,
                            "new": pending.name,
                        }
                    ],
                    "analysis": None,
                }
            )

    production_dependencies = canonical_dependencies(
        production_meta.get("nodes"),
        production_meta.get("edges"),
    )
    pending_dependencies = canonical_dependencies(
        pending_meta.get("nodes"),
        pending_meta.get("edges"),
    )
    raw_dependency_diffs = config_differences(
        {
            "nodes": production_meta.get("nodes"),
            "edges": production_meta.get("edges"),
        },
        {
            "nodes": pending_meta.get("nodes"),
            "edges": pending_meta.get("edges"),
        },
    )
    dependency_diffs = config_differences(
        production_dependencies,
        pending_dependencies,
    )
    if raw_dependency_diffs and not dependency_diffs:
        ignored_changes.append(
            {
                "task": "__job__",
                "source": "dependencies",
                "reason": "仅版本内 Task ID 变化，Task 名称、类型和依赖拓扑未变",
                "raw_differences": raw_dependency_diffs,
            }
        )
    add_config_change(blocks, "__job__", "", "dependencies", dependency_diffs)

    for task in production_tasks + pending_tasks:
        if task.task_type not in SUPPORTED_TASK_TYPES:
            scope_notes.append(
                f"{task.side}/{task.name} 类型 {task.task_type or 'unknown'} 未进行逻辑和影响分析"
            )

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "organization": organization,
        "ignored_changes": ignored_changes,
        "production_meta": production_meta,
        "pending_meta": pending_meta,
        "dependencies": {
            "production": {
                "nodes": production_meta.get("nodes"),
                "edges": production_meta.get("edges"),
            },
            "pending": {
                "nodes": pending_meta.get("nodes"),
                "edges": pending_meta.get("edges"),
            },
        },
        "tasks": tasks,
        "task_records": [task.evidence() for task in production_tasks + pending_tasks],
        "code_imports": {
            f"{task.side}:{task.name}": imported_modules(task.script or "", task.task_type)
            for task in production_tasks + pending_tasks
            if task.task_type == "python"
        },
        "mapping": {
            "confirmed": serializable_mapping(mapping_result),
            "same_name_type_changes": same_name_type_changes,
            "rename_candidates": rename_candidates,
        },
        "script_snapshots": script_snapshots,
    }
    changes = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "change_blocks": blocks,
        "change_items": [],
        "analysis_contract": {
            "behavior_change": ["yes", "no", "unknown"],
            "row_set_change": ["none", "possible", "confirmed", "unknown"],
            "required_string_fields": [
                "summary",
                "impact_summary",
                "behavior_change",
                "row_set_change",
            ],
            "script_required_string_fields": [
                "production_code",
                "pending_code",
            ],
            "required_list_fields": [
                "trigger_conditions",
                "table_impacts",
                "partition_impacts",
                "column_impacts",
                "certain_impacts",
                "possible_impacts",
                "unknowns",
                "external_dependencies",
            ],
        },
        "change_item_contract": {
            "result_effect": ["yes", "no", "unknown"],
            "required_string_fields": [
                "title",
                "code_change",
                "result_impact",
            ],
            "optional_string_fields": [
                "production_code",
                "pending_code",
                "code_meaning",
            ],
            "optional_list_fields": [
                "trigger_conditions",
                "prelaunch_checks",
            ],
            "required_list_fields": ["diff_refs"],
            "reference_format": "Dxxx#n",
        },
    }
    run = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "job_id": job_info.get("id"),
        "workspace": str(workspace),
        "organization": organization,
        "read_at": job_info.get("read_at") or now_shanghai().isoformat(),
        "run_dir": str(run_dir),
        "source": {
            "input": "review-input.json",
            "integration": "neutral-schema-v1",
        },
        "counts": {
            "production_tasks": len(production_tasks),
            "pending_tasks": len(pending_tasks),
            "change_blocks": len(blocks),
            "ignored_changes": len(ignored_changes),
        },
        "blockers": blockers,
        "warnings": warnings + warnings_in_meta,
        "scope_notes": scope_notes,
        "unknowns": [],
        "not_executed": [
            "SQL",
            "job tests",
            "script save or overwrite",
            "approval or publish",
            "production writes",
        ],
    }
    return evidence, changes, run


def completeness_checks(
    production_tasks: list[TaskRecord],
    pending_tasks: list[TaskRecord],
    production_meta: dict[str, Any],
    pending_meta: dict[str, Any],
) -> list[str]:
    blockers: list[str] = []
    if not production_tasks:
        blockers.append("生产版本 Task 清单为空，无法确认数据读取完整")
    if not pending_tasks:
        blockers.append("待发布版本 Task 清单为空，无法确认数据读取完整")
    for task in production_tasks:
        if task.script is None:
            blockers.append(f"生产 Task {task.name} 缺少脚本")
        if not task.script_sha256:
            blockers.append(f"生产 Task {task.name} 缺少平台脚本指纹")
        if not task.has_script_parameters:
            blockers.append(f"生产 Task {task.name} 缺少 script_parameters")
        if not task.has_task_parameters:
            blockers.append(f"生产 Task {task.name} 缺少 task_parameters")
    for task in pending_tasks:
        if task.script is None:
            blockers.append(f"待发布 Task {task.name} 缺少脚本")
        if not task.script_sha256:
            blockers.append(f"待发布 Task {task.name} 缺少平台脚本指纹")
        if not task.has_script_parameters:
            blockers.append(f"待发布 Task {task.name} 缺少 script_parameters")
        if not task.has_task_parameters:
            blockers.append(f"待发布 Task {task.name} 缺少 task_parameters")
    for label, meta in (("生产版本", production_meta), ("待发布版本", pending_meta)):
        if "nodes" not in meta:
            blockers.append(f"{label} meta 缺少 nodes")
        if "edges" not in meta:
            blockers.append(f"{label} meta 缺少 edges")
    return blockers


def render_blocked_report(run: dict[str, Any], evidence: dict[str, Any], run_dir: Path) -> str:
    blockers = run.get("blockers") or ["未知错误"]
    lines = [
        "# 数据作业上线静态验收报告",
        "",
        "## 审查信息",
        "",
        f"- 作业名：{run.get('job_name', '')}",
        f"- Job ID：{run.get('job_id') or ''}",
        f"- Workspace：{run.get('workspace', '')}",
        f"- 版本读取时间：{run.get('read_at', '')}",
        f"- 证据包目录：{run_dir}",
        "- 审查方式：仅静态只读",
        "",
        "## 阻塞原因",
        "",
    ]
    lines.extend(f"- {blocker}" for blocker in blockers)
    lines.extend(
        [
            "",
            "## 已取得范围",
            "",
            f"- 生产 Task 数：{run.get('counts', {}).get('production_tasks', 0)}",
            f"- 待发布 Task 数：{run.get('counts', {}).get('pending_tasks', 0)}",
            f"- 已生成差异块：{run.get('counts', {}).get('change_blocks', 0)}",
            "",
            "### 未分析范围",
            "",
            *(
                [f"- {item}" for item in run.get("scope_notes", [])]
                or ["- 无"]
            ),
            "",
            "## 结论限制",
            "",
            "存在阻塞项，不得输出最终影响结论或据此判断是否可以上线。",
            "",
            "## 未执行操作",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in run.get("not_executed", []))
    return "\n".join(lines)


def serializable_mapping(mapping_result: dict[str, Any]) -> dict[str, Any]:
    output: dict[str, Any] = {
        "confirm_mapping_warnings": (
            mapping_result.get("confirm_mapping_warnings") is True
        ),
        "renamed": [],
        "replaced": [],
    }
    for section in ("renamed", "replaced"):
        for production, pending in mapping_result.get(section, {}).items():
            output[section].append(
                {
                    "production": {"name": production[0], "type": production[1]},
                    "pending": {"name": pending[0], "type": pending[1]},
                }
            )
    return output


def analysis_is_valid(analysis: Any, kind: str = "") -> tuple[bool, str]:
    if not isinstance(analysis, dict):
        return False, "缺少 analysis 对象"
    required_strings = [
        "summary",
        "impact_summary",
        "behavior_change",
        "row_set_change",
    ]
    if kind == "script":
        required_strings.extend(["production_code", "pending_code"])
    for key in required_strings:
        if not isinstance(analysis.get(key), str) or not analysis[key].strip():
            return False, f"analysis.{key} 必须是非空字符串"
    for key in (
        "trigger_conditions",
        "table_impacts",
        "partition_impacts",
        "column_impacts",
        "certain_impacts",
        "possible_impacts",
        "unknowns",
        "external_dependencies",
    ):
        if not isinstance(analysis.get(key), list):
            return False, f"analysis.{key} 必须是数组"
    if analysis["behavior_change"] not in {"yes", "no", "unknown"}:
        return False, "analysis.behavior_change 必须是 yes/no/unknown"
    if analysis["row_set_change"] not in {"none", "possible", "confirmed", "unknown"}:
        return False, "analysis.row_set_change 必须是 none/possible/confirmed/unknown"
    return True, ""


def raw_difference_targets(
    blocks: list[Any],
) -> dict[str, tuple[dict[str, Any], int]]:
    targets: dict[str, tuple[dict[str, Any], int]] = {}
    for block in blocks:
        if not isinstance(block, dict):
            continue
        field = "raw_hunks" if block.get("kind") == "script" else "differences"
        entries = block.get(field)
        if not isinstance(entries, list):
            continue
        block_id = str(block.get("id") or "")
        for index in range(1, len(entries) + 1):
            targets[f"{block_id}#{index}"] = (block, index)
    return targets


def raw_difference_refs(blocks: list[Any]) -> list[str]:
    return list(raw_difference_targets(blocks))


def parse_raw_difference_ref(ref: Any) -> tuple[str, int] | None:
    if not isinstance(ref, str):
        return None
    match = RAW_DIFFERENCE_REF_RE.fullmatch(ref)
    if not match:
        return None
    return match.group(1), int(match.group(2))


def nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def valid_string_list(value: Any, *, allow_empty: bool = True) -> bool:
    if not isinstance(value, list):
        return False
    if not allow_empty and not value:
        return False
    return all(nonempty_string(item) for item in value)


def change_item_errors(blocks: list[Any], changes: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    items = changes.get("change_items")
    if not isinstance(items, list):
        return ["changes.change_items 必须是数组"]

    targets = raw_difference_targets(blocks)
    covered: set[str] = set()
    for item_index, item in enumerate(items, start=1):
        prefix = f"改动项 {item_index}"
        if not isinstance(item, dict):
            errors.append(f"{prefix} 必须是对象")
            continue

        for field in ("title", "code_change", "result_impact"):
            if not nonempty_string(item.get(field)):
                errors.append(f"{prefix} 缺少字段：{field}")

        if item.get("result_effect") not in {"yes", "no", "unknown"}:
            errors.append(
                f"{prefix} 的 result_effect 必须是 yes/no/unknown"
            )

        for field in ("production_code", "pending_code", "code_meaning"):
            if field in item and not nonempty_string(item[field]):
                errors.append(f"{prefix} 的 {field} 必须是非空字符串")

        for field in ("trigger_conditions", "prelaunch_checks"):
            if field in item and not valid_string_list(item[field]):
                errors.append(f"{prefix} 的 {field} 必须是字符串数组")

        refs = item.get("diff_refs")
        has_script_ref = False
        if not valid_string_list(refs, allow_empty=False):
            errors.append(f"{prefix} 缺少字段：diff_refs")
        else:
            for ref in refs:
                if parse_raw_difference_ref(ref) is None:
                    errors.append(f"{prefix} 的引用格式无效：{ref}")
                    continue
                target = targets.get(ref)
                if target is None:
                    errors.append(f"{prefix} 引用了不存在的原始差异：{ref}")
                    continue
                covered.add(ref)
                if target[0].get("kind") == "script":
                    has_script_ref = True

        has_code = any(
            nonempty_string(item.get(field))
            for field in ("production_code", "pending_code")
        )
        if has_script_ref and not has_code:
            errors.append(f"{prefix} 缺少字段：production_code 或 pending_code")
        if (has_script_ref or has_code) and not nonempty_string(
            item.get("code_meaning")
        ):
            errors.append(f"{prefix} 缺少字段：code_meaning")

    missing_refs = sorted(set(targets) - covered)
    if missing_refs:
        errors.append(
            f"原始差异未被改动项引用：{', '.join(missing_refs)}"
        )
    return errors


def script_snapshot_errors(
    blocks: list[Any],
    evidence: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    snapshots = evidence.get("script_snapshots")
    if not isinstance(snapshots, list):
        return ["evidence.script_snapshots 必须是数组"]

    script_blocks = {
        str(block.get("id") or ""): block
        for block in blocks
        if isinstance(block, dict) and block.get("kind") == "script"
    }
    seen: set[str] = set()
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            errors.append("evidence.script_snapshots 中存在非对象条目")
            continue
        change_id = str(snapshot.get("change_id") or "")
        if not re.fullmatch(r"D\d{3,}", change_id):
            errors.append(
                f"脚本快照的 change_id 格式无效：{change_id or '<empty>'}"
            )
            continue
        if change_id in seen:
            errors.append(f"脚本快照重复：{change_id}")
            continue
        seen.add(change_id)
        block = script_blocks.get(change_id)
        if block is None:
            errors.append(f"脚本快照没有对应脚本差异：{change_id}")
            continue
        if snapshot.get("task") != block.get("task"):
            errors.append(f"脚本快照 {change_id} 的 task 与差异块不一致")
        if snapshot.get("task_type") != block.get("task_type"):
            errors.append(f"脚本快照 {change_id} 的 task_type 与差异块不一致")

        expects_production = block.get("old_sha256") is not None
        expects_pending = block.get("new_sha256") is not None
        production_script = snapshot.get("production_script")
        pending_script = snapshot.get("pending_script")
        if expects_production and not isinstance(production_script, str):
            errors.append(f"脚本快照 {change_id} 缺少生产版本完整脚本")
        if expects_pending and not isinstance(pending_script, str):
            errors.append(f"脚本快照 {change_id} 缺少待发布版本完整脚本")
        if not expects_production and production_script is not None:
            errors.append(f"脚本快照 {change_id} 不应包含生产版本脚本")
        if not expects_pending and pending_script is not None:
            errors.append(f"脚本快照 {change_id} 不应包含待发布版本脚本")
        for side, label, script_value, expects in (
            ("production", "生产版本", production_script, expects_production),
            ("pending", "待发布版本", pending_script, expects_pending),
        ):
            digest_key = f"{side}_content_sha256"
            block_digest = block.get(digest_key)
            snapshot_digest = snapshot.get(digest_key)
            if not expects:
                if block_digest is not None:
                    errors.append(
                        f"差异块 {change_id} 不应包含{label}内容摘要"
                    )
                if snapshot_digest is not None:
                    errors.append(
                        f"脚本快照 {change_id} 不应包含{label}内容摘要"
                    )
                continue
            if (
                not isinstance(snapshot_digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", snapshot_digest)
            ):
                errors.append(f"脚本快照 {change_id} 缺少{label}内容摘要")
                continue
            if block_digest != snapshot_digest:
                errors.append(
                    f"脚本快照 {change_id} 的{label}内容摘要与差异块不一致"
                )
            if isinstance(script_value, str):
                if content_sha256(script_value) != snapshot_digest:
                    errors.append(
                        f"脚本快照 {change_id} 的{label}脚本内容与摘要不一致"
                    )

    for change_id in script_blocks:
        if change_id not in seen:
            errors.append(f"脚本差异缺少快照：{change_id}")
    return errors


def final_content_errors(
    blocks: list[Any],
    evidence: dict[str, Any],
    changes: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            errors.append("changes.change_blocks 中存在非对象条目")
            continue
        valid, message = analysis_is_valid(
            block.get("analysis"),
            str(block.get("kind") or ""),
        )
        if not valid:
            errors.append(f"{block.get('id', 'unknown')} {message}")
    errors.extend(change_item_errors(blocks, changes))
    errors.extend(script_snapshot_errors(blocks, evidence))
    return errors


def render_impact_rows(rows: list[Any], level: str) -> list[str]:
    output = []
    if not rows:
        output.append(f"| {level} | 未发现 | 未发现 | 无变化 | 事实 |")
        return output
    for row in rows:
        if isinstance(row, str):
            output.append(f"| {level} | {row} | {row} | 未分类 | 未知 |")
            continue
        if not isinstance(row, dict):
            output.append(f"| {level} | {row} | {row} | 未分类 | 未知 |")
            continue
        before = str(row.get("before") or "")
        after = str(row.get("after") or "")
        change = str(row.get("change") or row.get("impact") or "未分类")
        evidence = str(row.get("evidence") or row.get("confidence") or "未知")
        output.append(
            f"| {level} | {before} | {after} | {change} | {evidence} |"
        )
    return output


def change_kind_label(kind: str) -> str:
    return {
        "script": "脚本内容",
        "script_parameters": "脚本参数",
        "task_parameters": "Task 参数",
        "dependencies": "依赖关系",
        "task_mapping": "Task 映射",
    }.get(kind, kind)


def behavior_label(value: str) -> str:
    return {
        "yes": "有变化",
        "no": "无变化",
        "unknown": "未知",
    }.get(value, value)


def script_fence_language(block: dict[str, Any]) -> str:
    if block.get("kind") != "script":
        return "text"
    task_type = str(block.get("task_type") or "").lower()
    if task_type in {"hive", "doris"}:
        return "sql"
    if task_type == "python":
        return "python"
    if task_type in {"spark", "sparksql"}:
        sample = "\n".join(
            line
            for hunk in block.get("raw_hunks", [])
            for line in hunk.get("lines", [])
        )
        python_markers = (
            "import ",
            "SparkSession",
            "def ",
            "print(",
            "withColumn",
        )
        if any(marker in sample for marker in python_markers):
            return "python"
        return "sql"
    return "text"


def result_effect_label(value: str) -> str:
    return {
        "yes": "会改变业务结果",
        "no": "不改变业务结果",
        "unknown": "是否改变业务结果未知",
    }.get(value, value)


def row_set_label(value: str) -> str:
    return {
        "none": "无变化",
        "possible": "可能变化",
        "confirmed": "已确认变化",
        "unknown": "未知",
    }.get(value, value)


def markdown_cell(value: Any) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json_text(value)
    return text.replace("|", "\\|").replace("\n", "<br>")


def render_differences_table(block: dict[str, Any]) -> list[str]:
    lines = [
        "| 原始差异编号 | 路径 | 生产版本 | 待发布版本 |",
        "|---|---|---|---|",
    ]
    differences = block.get("differences", [])
    for index, difference in enumerate(differences, start=1):
        if not isinstance(difference, dict):
            lines.append(
                f"| `{block['id']}#{index}` | {markdown_cell(difference)} |  |  |"
            )
            continue
        lines.append(
            "| `{ref}` | {path} | {old} | {new} |".format(
                ref=f"{block['id']}#{index}",
                path=markdown_cell(difference.get("path")),
                old=markdown_cell(difference.get("old")),
                new=markdown_cell(difference.get("new")),
            )
        )
    if not differences:
        lines.append("| 无 | 无 | 无 | 无 |")
    return lines


def render_raw_hunks(block: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    hunks = block.get("raw_hunks", [])
    for index, hunk in enumerate(hunks, start=1):
        lines.extend([f"**{block['id']}#{index}**", ""])
        if isinstance(hunk, dict):
            header = str(hunk.get("header") or "")
            hunk_lines = hunk.get("lines", [])
            if not isinstance(hunk_lines, list):
                hunk_lines = []
            body = "\n".join([header, *(str(line) for line in hunk_lines)])
        else:
            body = str(hunk)
        lines.extend(["```text", body, "```", ""])
    if not hunks:
        lines.extend(["无原始 hunk。", ""])
    return lines


def render_impact_sections(analysis: dict[str, Any]) -> list[str]:
    known_impacts = analysis.get("certain_impacts", [])
    possible_impacts = analysis.get("possible_impacts", [])
    unknowns = analysis.get("unknowns", [])
    external_dependencies = analysis.get("external_dependencies", [])
    lines = [
        "**确定影响**",
        "",
        *([f"- {item}" for item in known_impacts] or ["- 无"]),
        "",
        "**条件可能影响**",
        "",
        *([f"- {item}" for item in possible_impacts] or ["- 无"]),
        "",
        "**输出影响**",
        "",
        "| 影响级别 | 生产输出 | 待发布输出 | 影响类型 | 证据强度 |",
        "|---|---|---|---|---|",
    ]
    lines.extend(render_impact_rows(analysis.get("table_impacts", []), "表"))
    lines.extend(render_impact_rows(analysis.get("partition_impacts", []), "分区"))
    lines.extend(render_impact_rows(analysis.get("column_impacts", []), "列"))
    lines.extend(
        [
            "",
            "**未知项**",
            "",
            *([f"- {item}" for item in unknowns] or ["- 无"]),
            "",
            "**范围外依赖**",
            "",
            *([f"- {item}" for item in external_dependencies] or ["- 无"]),
            "",
        ]
    )
    return lines


def item_fence_language(
    item: dict[str, Any],
    targets: dict[str, tuple[dict[str, Any], int]],
) -> str:
    for ref in item.get("diff_refs", []):
        target = targets.get(ref)
        if target and target[0].get("kind") == "script":
            return script_fence_language(target[0])
    return "text"


def render_change_item(
    item_index: int | None,
    item: dict[str, Any],
    targets: dict[str, tuple[dict[str, Any], int]],
) -> list[str]:
    heading = (
        f"### {item_index}. {item['title']}"
        if item_index is not None
        else f"### {item['title']}"
    )
    lines = [
        heading,
        "",
        f"**代码改动**：{item['code_change']}",
        "",
        f"**结果影响**：{item['result_impact']}",
        "",
        f"**是否改变业务结果**：{result_effect_label(item['result_effect'])}",
        "",
    ]
    has_code = bool(
        item.get("production_code") or item.get("pending_code")
    )
    if has_code:
        fence_language = item_fence_language(item, targets)
        lines.extend(["**关键代码**", ""])
        if item.get("production_code"):
            lines.extend(
                [
                    "生产版本：",
                    "",
                    f"```{fence_language}",
                    str(item["production_code"]),
                    "```",
                    "",
                ]
            )
        if item.get("pending_code"):
            lines.extend(
                [
                    "待发布版本：",
                    "",
                    f"```{fence_language}",
                    str(item["pending_code"]),
                    "```",
                    "",
                ]
            )
        lines.extend(
            [
                f"**业务含义**：{item['code_meaning']}",
                "",
            ]
        )
    checks = item.get("prelaunch_checks", [])
    if checks:
        lines.extend(
            [
                "**上线前核对事项**",
                "",
                *[f"- {value}" for value in checks],
                "",
            ]
        )
    conditions = item.get("trigger_conditions", [])
    if conditions:
        lines.extend(
            [
                "**生效条件**",
                "",
                *[f"- {value}" for value in conditions],
                "",
            ]
        )
    refs = ", ".join(f"`{ref}`" for ref in item["diff_refs"])
    lines.extend([f"**对应原始差异**：{refs}", ""])
    return lines


def render_non_script_block(block: dict[str, Any]) -> list[str]:
    analysis = block["analysis"]
    lines = [
        f"### {block['id']}：{block['task']} {change_kind_label(block['kind'])}",
        "",
        f"**说明**：{analysis['summary']}",
        "",
        f"**结果影响**：{analysis['impact_summary']}",
        "",
        f"**行为变化**：{behavior_label(analysis['behavior_change'])}",
        "",
        f"**行集合变化**：{row_set_label(analysis['row_set_change'])}",
        "",
        "**变化明细**",
        "",
        *render_differences_table(block),
        "",
    ]
    lines.extend(render_impact_sections(analysis))
    return lines


def render_audit_block(block: dict[str, Any]) -> list[str]:
    analysis = block["analysis"]
    lines = [
        f"#### {block['id']}：{block['task']} {change_kind_label(block['kind'])}",
        "",
        f"**一句话说明**：{analysis['summary']}",
        "",
        f"**影响概览**：{analysis['impact_summary']}",
        "",
        "**证据**",
        "",
        f"- Task：`{block.get('task', '')}`",
        f"- 变化类型：`{change_kind_label(block.get('kind', ''))}`",
        f"- 生产指纹：`{block.get('old_sha256') or '不适用'}`",
        f"- 待发布指纹：`{block.get('new_sha256') or '不适用'}`",
        f"- 原始文本变化：{'是' if block.get('raw_changed') else '否'}",
        f"- 规范化后脚本相同：{'是' if block.get('normalized_equal') else '否'}",
        "",
        "**原始差异**",
        "",
    ]
    if block.get("kind") == "script":
        lines.extend(render_raw_hunks(block))
    else:
        lines.extend(render_differences_table(block))
        lines.append("")
    lines.extend(
        [
            "**执行逻辑**",
            "",
            f"- 实际改变的分支：{', '.join(map(str, analysis.get('trigger_conditions', []))) or '无'}",
            f"- 行为变化：{behavior_label(analysis['behavior_change'])}",
            f"- 行集合变化：{row_set_label(analysis['row_set_change'])}",
            "",
        ]
    )
    lines.extend(render_impact_sections(analysis))
    return lines


def render_final_report(
    run: dict[str, Any],
    evidence: dict[str, Any],
    changes: dict[str, Any],
    run_dir: Path,
) -> str:
    blocks = changes["change_blocks"]
    items = changes["change_items"]
    business_items = [
        item for item in items if item.get("result_effect") != "no"
    ]
    technical_items = [
        item for item in items if item.get("result_effect") == "no"
    ]
    targets = raw_difference_targets(blocks)
    non_script_blocks = [
        block for block in blocks if block.get("kind") != "script"
    ]
    analyzed_blocks = sum(
        1 for block in blocks if isinstance(block.get("analysis"), dict)
    )
    unknown_all: list[str] = list(run.get("unknowns", []))
    possible_all: list[str] = []
    external_all: list[str] = []
    for block in blocks:
        analysis = block["analysis"]
        unknown_all.extend(str(item) for item in analysis.get("unknowns", []))
        possible_all.extend(str(item) for item in analysis.get("possible_impacts", []))
        external_all.extend(str(item) for item in analysis.get("external_dependencies", []))

    lines = [
        "# 数据作业上线静态验收报告",
        "",
        "## 审查信息",
        "",
        f"- 作业名：{run.get('job_name', '')}",
        f"- Job ID：{run.get('job_id') or ''}",
        f"- 生产版本标识：{evidence.get('production_meta', {}).get('version_id') or run.get('read_at', '')}",
        f"- 待发布版本标识：{evidence.get('pending_meta', {}).get('version_id') or ''}",
        f"- 组织：{json_text(run.get('organization', {}))}",
        f"- Workspace：{run.get('workspace', '')}",
        f"- 版本读取时间：{run.get('read_at', '')}",
        f"- 证据包目录：{run_dir}",
        "- 审查方式：仅静态只读",
        "- 审查范围：Job 内全部 Task",
        "- 未执行的操作：SQL、作业测试、脚本保存或覆盖、审批、发布、生产写入",
        "",
        "### 事实汇总",
        "",
        f"- 阻塞项：{len(run.get('blockers', []))}",
        f"- 已分析差异：{analyzed_blocks} / {len(blocks)}",
        f"- 未分析范围：{len(run.get('scope_notes', []))} 项",
        f"- 未知项：{len(unknown_all)} 项",
        f"- 条件可能影响：{len(possible_all)} 项",
        f"- 范围外依赖：{len(external_all)} 项",
        "",
        "## 改动概览",
        "",
    ]
    if not blocks:
        if run.get("scope_notes"):
            lines.extend(["未发现支持类型 Task 的差异。", ""])
        else:
            lines.extend(["未发现差异。", ""])
    else:
        if business_items:
            lines.extend(
                [f"本次发现 {len(business_items)} 项需要产品确认的改动。", ""]
            )
            for index, item in enumerate(business_items, start=1):
                lines.append(f"- {index}. {item['title']}")
            lines.append("")
        else:
            lines.extend(["未发现需要产品确认的业务改动。", ""])
        if technical_items:
            lines.extend(
                [
                    f"另有 {len(technical_items)} 项技术改动，不改变业务结果，见“其他技术改动”。",
                    "",
                ]
            )
        priority_checks: list[str] = []
        for item in business_items:
            for value in item.get("prelaunch_checks", []):
                if value not in priority_checks:
                    priority_checks.append(value)
        if priority_checks:
            lines.extend(
                [
                    "### 上线前需要优先确认",
                    "",
                    *[f"- {value}" for value in priority_checks],
                    "",
                ]
            )

        if business_items:
            lines.extend(["## 改动项", ""])
            for index, item in enumerate(business_items, start=1):
                lines.extend(render_change_item(index, item, targets))

    if technical_items:
        lines.extend(["## 其他技术改动", ""])
        for item in technical_items:
            lines.extend(render_change_item(None, item, targets))

    if non_script_blocks:
        lines.extend(["## 非脚本差异", ""])
        for block in non_script_blocks:
            lines.extend(render_non_script_block(block))

    lines.extend(
        [
            "## 审计明细",
            "",
            "### Task 清单",
            "",
            "| Task 名称 | 类型 | 生产 Task ID | 待发布 Task ID | 生产指纹 | 待发布指纹 | 匹配结果 |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for task in evidence.get("tasks", []):
        lines.append(
            "| {name} | {type} | {prod} | {dev} | {prod_sha} | {dev_sha} | {status} |".format(
                name=markdown_cell(task.get("task_name", "")),
                type=markdown_cell(task.get("task_type", "")),
                prod=markdown_cell(task.get("production_task_id") or ""),
                dev=markdown_cell(task.get("pending_task_id") or ""),
                prod_sha=markdown_cell(task.get("production_sha256") or ""),
                dev_sha=markdown_cell(task.get("pending_sha256") or ""),
                status=markdown_cell(task.get("status", "")),
            )
        )

    lines.extend(["", "### 原始差异块", ""])
    for block in blocks:
        lines.extend(render_audit_block(block))

    lines.extend(["### 完整代码快照", ""])
    snapshots = evidence.get("script_snapshots", [])
    if not snapshots:
        lines.extend(["无脚本差异，无完整脚本快照。", ""])
    else:
        script_blocks = {
            str(block.get("id") or ""): block
            for block in blocks
            if block.get("kind") == "script"
        }
        for snapshot in snapshots:
            change_id = snapshot["change_id"]
            block = script_blocks[change_id]
            fence_language = script_fence_language(block)
            lines.extend(
                [
                    f"#### {change_id}：{snapshot['task']}",
                    "",
                ]
            )
            production_script = snapshot.get("production_script")
            pending_script = snapshot.get("pending_script")
            if isinstance(production_script, str):
                lines.extend(
                    [
                        "**生产版本**",
                        "",
                        f"```{fence_language}",
                        production_script,
                        "```",
                        "",
                    ]
                )
            else:
                lines.extend(["**生产版本**：无", ""])
            if isinstance(pending_script, str):
                lines.extend(
                    [
                        "**待发布版本**",
                        "",
                        f"```{fence_language}",
                        pending_script,
                        "```",
                        "",
                    ]
                )
            else:
                lines.extend(["**待发布版本**：无", ""])

    dependencies = evidence.get("dependencies", {})
    lines.extend(
        [
            "### 依赖链路",
            "",
            "```text",
            f"生产 nodes: {json_text(dependencies.get('production', {}).get('nodes'))}",
            f"生产 edges: {json_text(dependencies.get('production', {}).get('edges'))}",
            f"待发布 nodes: {json_text(dependencies.get('pending', {}).get('nodes'))}",
            f"待发布 edges: {json_text(dependencies.get('pending', {}).get('edges'))}",
            "```",
            "",
            "### 条件可能影响汇总",
            "",
            *(
                [f"- 条件可能影响：{value}" for value in possible_all]
                or ["- 未发现额外的条件可能影响。"]
            ),
            "",
            "### 局限与未执行操作",
            "",
            "- 版本只在读取时点记录，未做前后一致性复核，不构成稳定快照。",
            "- 平台脱敏参数按返回内容处理，不推断被隐藏值。",
            "- 未执行 SQL、测试、保存、覆盖、审批或发布。",
        ]
    )
    if run.get("scope_notes"):
        lines.extend(f"- {value}" for value in run["scope_notes"])
    return "\n".join(lines)


def write_bundle(
    run_dir: Path,
    evidence: dict[str, Any],
    changes: dict[str, Any],
    run: dict[str, Any],
) -> None:
    write_json(run_dir / "evidence.json", evidence)
    write_json(run_dir / "changes.json", changes)
    write_json(run_dir / "run.json", run)


def empty_bundle(job_name: str, workspace: Path, run_dir: Path, blockers: list[str]) -> None:
    run = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "job_id": None,
        "workspace": str(workspace),
        "organization": {},
        "read_at": now_shanghai().isoformat(),
        "run_dir": str(run_dir),
        "source": {"input": "review-input.json", "integration": "neutral-schema-v1"},
        "counts": {
            "production_tasks": 0,
            "pending_tasks": 0,
            "change_blocks": 0,
        },
        "blockers": blockers,
        "warnings": [],
        "scope_notes": [],
        "unknowns": [],
        "not_executed": [
            "SQL",
            "job tests",
            "script save or overwrite",
            "approval or publish",
            "production writes",
        ],
    }
    evidence = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "tasks": [],
        "task_records": [],
        "script_snapshots": [],
        "dependencies": {"production": {}, "pending": {}},
    }
    changes = {
        "schema_version": SCHEMA_VERSION,
        "job_name": job_name,
        "change_blocks": [],
        "change_items": [],
    }
    write_bundle(run_dir, evidence, changes, run)


def command_prepare(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise ReviewError(f"workspace 不存在：{workspace}")
    output_root = Path(args.output_root).expanduser().resolve() if args.output_root else None
    run_dir = make_run_dir(workspace, output_root, args.job_name)
    blockers: list[str] = []
    warnings: list[str] = []
    scope_notes: list[str] = []
    try:
        mapping_raw = read_json(Path(args.mapping).expanduser()) if args.mapping else None
        mapping_result = parse_task_map(mapping_raw)
        review_input = load_review_input(Path(args.input).expanduser(), args.job_name)
        job_info = review_input["job"]
        production_version = review_input["production"]
        pending_version = review_input["pending"]
        production_tasks, production_meta = parse_tasks(production_version, "production")
        pending_tasks, pending_meta = parse_tasks(pending_version, "pending")
        blockers.extend(
            completeness_checks(
                production_tasks,
                pending_tasks,
                production_meta,
                pending_meta,
            )
        )
        pending_meta_warnings = pending_meta.get("warnings")
        if pending_meta_warnings:
            warnings.append(f"待发布 meta warnings: {json_text(pending_meta_warnings)}")
        evidence, changes, run = build_bundle(
            job_info,
            workspace,
            run_dir,
            production_tasks,
            pending_tasks,
            production_meta,
            pending_meta,
            blockers,
            warnings,
            scope_notes,
            mapping_result,
        )
        write_bundle(run_dir, evidence, changes, run)
    except (ReviewError, OSError, json.JSONDecodeError) as exc:
        blockers.append(str(exc))
        empty_bundle(args.job_name, workspace, run_dir, blockers)
    print(str(run_dir))
    return 0


def load_bundle(
    run_dir: Path,
    *,
    require_report: bool = True,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    paths = {
        "run": run_dir / "run.json",
        "evidence": run_dir / "evidence.json",
        "changes": run_dir / "changes.json",
    }
    if require_report:
        paths["report"] = run_dir / "report.md"
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise ReviewError(f"证据包缺少文件：{', '.join(missing)}")
    run = read_json(paths["run"])
    evidence = read_json(paths["evidence"])
    changes = read_json(paths["changes"])
    report = (
        paths["report"].read_text(encoding="utf-8")
        if require_report
        else ""
    )
    return run, evidence, changes, report


def command_render(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve()
    run, evidence, changes, _ = load_bundle(run_dir, require_report=False)
    run.pop("status", None)
    if run.get("blockers"):
        write_text(run_dir / "report.md", render_blocked_report(run, evidence, run_dir))
        print(f"BLOCKED: {run_dir}")
        return 0
    blocks = changes.get("change_blocks")
    if not isinstance(blocks, list):
        raise ReviewError("changes.change_blocks 必须是数组")
    errors = final_content_errors(blocks, evidence, changes)
    if errors:
        raise ReviewError(
            "最终报告内容不完整：\n- " + "\n- ".join(errors)
        )
    report = render_final_report(run, evidence, changes, run_dir)
    write_text(run_dir / "report.md", report)
    write_json(run_dir / "run.json", run)
    print(str(run_dir))
    return 0


def report_change_ids(report: str) -> set[str]:
    return {f"D{match.group(1)}" for match in CHANGE_ID_RE.finditer(report)}


def command_validate(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).expanduser().resolve()
    run, evidence, changes, report = load_bundle(run_dir)
    errors: list[str] = []
    if "status" in run:
        errors.append("run.json 不得包含已删除的全局 status 字段")
    if run.get("job_name") != evidence.get("job_name"):
        errors.append("run.json 与 evidence.json 的 job_name 不一致")
    if run.get("job_name") != changes.get("job_name"):
        errors.append("run.json 与 changes.json 的 job_name 不一致")

    blockers = run.get("blockers")
    if not isinstance(blockers, list):
        errors.append("run.blockers 必须是数组")
    scope_notes = run.get("scope_notes")
    if not isinstance(scope_notes, list):
        errors.append("run.scope_notes 必须是数组")

    blocks = changes.get("change_blocks")
    if not isinstance(blocks, list):
        errors.append("changes.change_blocks 必须是数组")
        blocks = []

    change_ids = []
    for block in blocks:
        if not isinstance(block, dict):
            errors.append("changes.change_blocks 中存在非对象条目")
            continue
        block_id = str(block.get("id") or "")
        if not re.fullmatch(r"D\d{3,}", block_id):
            errors.append(f"差异编号格式无效：{block_id or '<empty>'}")
        change_ids.append(block_id)
    duplicate_ids = sorted(
        block_id for block_id, count in Counter(change_ids).items() if count > 1
    )
    if duplicate_ids:
        errors.append(f"差异编号重复：{', '.join(duplicate_ids)}")
    expected_ids = set(change_ids)

    counts = run.get("counts", {})
    expected_count = counts.get("change_blocks") if isinstance(counts, dict) else None
    if expected_count != len(blocks):
        errors.append(
            f"run.counts.change_blocks={expected_count}，实际差异块为 {len(blocks)}"
        )

    referenced_ids = report_change_ids(report)
    unknown_ids = referenced_ids - expected_ids
    if unknown_ids:
        errors.append(f"report.md 引用了不存在的差异块：{', '.join(sorted(unknown_ids))}")

    legacy_status = re.search(r"状态：`(?:COMPLETE|PARTIAL|INCOMPLETE)`", report)
    if legacy_status:
        errors.append("report.md 仍包含已删除的全局状态字段")

    if isinstance(blockers, list):
        for blocker in blockers:
            if str(blocker) not in report:
                errors.append(f"report.md 未展示阻塞项：{blocker}")
    if isinstance(scope_notes, list):
        for note in scope_notes:
            if str(note) not in report:
                errors.append(f"report.md 未展示未分析范围：{note}")

    if blockers:
        if "不得输出最终影响结论" not in report:
            errors.append("存在 blockers 时，报告必须明确不得输出最终影响结论")
        for forbidden in (
            "## 改动概览",
            "## 改动项",
            "## 非脚本差异",
            "## 审计明细",
            "## 三、逐项代码逻辑",
            "**确定影响**",
            "## 四、跨 Task 综合影响",
        ):
            if forbidden in report:
                errors.append(f"存在 blockers 时，报告不得包含最终影响章节：{forbidden}")
    else:
        missing_refs = expected_ids - referenced_ids
        if missing_refs:
            errors.append(
                f"report.md 未引用全部差异块：{', '.join(sorted(missing_refs))}"
            )
        errors.extend(final_content_errors(blocks, evidence, changes))
        expected_summary = f"已分析差异：{len(blocks)} / {len(blocks)}"
        if expected_summary not in report:
            errors.append(f"report.md 缺少事实汇总：{expected_summary}")

    if not errors:
        expected_report = (
            render_blocked_report(run, evidence, run_dir)
            if blockers
            else render_final_report(run, evidence, changes, run_dir)
        )
        if report.strip() != expected_report.strip():
            errors.append("report.md 与 render 的实际输出不一致，必须重新执行 render")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"OK: {run_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="生成并校验数据作业生产版与待发布版的静态审查证据包"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare", help="读取中性输入并创建证据包")
    prepare.add_argument("--job-name", required=True)
    prepare.add_argument("--workspace", default=os.getcwd())
    prepare.add_argument("--output-root")
    prepare.add_argument(
        "--input",
        required=True,
        help="符合 review-input schema v1 的 JSON 文件",
    )
    prepare.add_argument("--mapping", help="已确认的 Task 映射 JSON")
    prepare.set_defaults(func=command_prepare)

    render = subparsers.add_parser("render", help="根据已完成的 changes.json 生成报告")
    render.add_argument("--run-dir", required=True)
    render.set_defaults(func=command_render)

    validate = subparsers.add_parser("validate", help="校验证据包结构、差异分析和交叉引用")
    validate.add_argument("--run-dir", required=True)
    validate.set_defaults(func=command_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ReviewError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
