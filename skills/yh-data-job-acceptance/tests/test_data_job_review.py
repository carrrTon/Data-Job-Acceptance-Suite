from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "data_job_review.py"


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def make_task(
    name: str,
    task_type: str,
    script: str | None,
    *,
    task_id: int = 1,
    fingerprint: str | None = None,
    script_parameters: list[Any] | None = None,
    task_parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "key": name,
        "name": name,
        "type": task_type,
        "id": task_id,
        "script_parameters": script_parameters or [],
        "task_parameters": (
            task_parameters
            if task_parameters is not None
            else {"outTable": f"target.{name}"}
        ),
        "script_sha256": sha256(script) if fingerprint is None and script is not None else fingerprint,
    }
    if script is not None:
        value["script"] = script
    return value


def make_version(
    tasks: list[dict[str, Any]],
    *,
    version_id: str,
    warnings: list[Any] | None = None,
    mapping_warnings: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "version_id": version_id,
        "tasks": tasks,
        "dependencies": {
            "nodes": [{"name": task["name"], "id": task["id"]} for task in tasks],
            "edges": [],
        },
        "warnings": warnings or [],
        "mapping_warnings": mapping_warnings or [],
    }


def make_fixture(
    production_tasks: list[dict[str, Any]],
    pending_tasks: list[dict[str, Any]],
    *,
    production_warnings: list[Any] | None = None,
    production_mapping_warnings: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "job": {
            "name": "job_fixture",
            "id": 9001,
            "organization": {"code": "test_org", "name": "测试组织"},
            "workspace": "/test/workspace",
            "read_at": "2026-11-20T10:00:00+08:00",
        },
        "production": make_version(
            production_tasks,
            version_id="production-snapshot",
            warnings=production_warnings,
            mapping_warnings=production_mapping_warnings,
        ),
        "pending": make_version(
            pending_tasks,
            version_id="pending-001",
        ),
    }


def run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=False,
    )


def prepare(
    temp_dir: Path,
    fixture: dict[str, Any],
    *,
    mapping: dict[str, Any] | None = None,
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    fixture_path = temp_dir / f"fixture-{len(list(temp_dir.glob('fixture-*.json')))}.json"
    fixture_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
    args = [
        "prepare",
        "--job-name",
        "job_fixture",
        "--workspace",
        str(temp_dir),
        "--output-root",
        str(temp_dir / "out"),
        "--input",
        str(fixture_path),
    ]
    if mapping is not None:
        mapping_path = temp_dir / f"mapping-{len(list(temp_dir.glob('mapping-*.json')))}.json"
        mapping_path.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
        args.extend(["--mapping", str(mapping_path)])
    result = run_cli(*args, cwd=temp_dir)
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    return Path(result.stdout.strip()), result


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def raw_refs(block: dict[str, Any]) -> list[str]:
    field = "raw_hunks" if block.get("kind") == "script" else "differences"
    return [
        f"{block['id']}#{index}"
        for index in range(1, len(block.get(field, [])) + 1)
    ]


def make_change_item(
    *,
    title: str = "改动项",
    result_effect: str = "no",
    refs: list[str] | None = None,
    with_code: bool = True,
    **overrides: Any,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "title": title,
        "code_change": f"{title}的代码说明",
        "result_impact": f"{title}的影响",
        "result_effect": result_effect,
        "diff_refs": refs or [],
    }
    if with_code:
        item.update(
            {
                "production_code": "select\n    1 as value",
                "pending_code": "select\n    2 as value",
                "code_meaning": "这段代码用于说明改动。",
            }
        )
    item.update(overrides)
    return item


def fill_analyses(
    run_dir: Path,
    *,
    behavior_change: str = "yes",
    row_set_change: str = "none",
    unknowns: list[str] | None = None,
    possible_impacts: list[str] | None = None,
    external_dependencies: list[str] | None = None,
    fill_change_items: bool = True,
    result_effect: str | None = None,
) -> None:
    changes = load_json(run_dir / "changes.json")
    for block in changes["change_blocks"]:
        block["analysis"] = {
            "summary": f"{block['task']} 发生变化",
            "impact_summary": f"{block['task']} 的影响概览",
            "production_code": "select\n    1 as value",
            "pending_code": "select\n    2 as value",
            "behavior_change": behavior_change,
            "row_set_change": row_set_change,
            "trigger_conditions": ["满足条件时进入新分支"],
            "table_impacts": [],
            "partition_impacts": [],
            "column_impacts": [],
            "certain_impacts": [],
            "possible_impacts": possible_impacts or [],
            "unknowns": unknowns or [],
            "external_dependencies": external_dependencies or [],
        }
    if fill_change_items:
        refs = [
            ref
            for block in changes["change_blocks"]
            for ref in raw_refs(block)
        ]
        if refs:
            effect = result_effect or {
                "yes": "yes",
                "no": "no",
                "unknown": "unknown",
            }.get(behavior_change, "unknown")
            changes["change_items"] = [
                make_change_item(
                    title="task_a 改动",
                    result_effect=effect,
                    refs=refs,
                    result_impact="task_a 的影响概览",
                )
            ]
        else:
            changes["change_items"] = []
    write_json(run_dir / "changes.json", changes)


class ReviewScriptTests(unittest.TestCase):
    def test_review_script_has_no_network_or_subprocess_coupling(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        for forbidden in (
            "subprocess",
            "requests",
            "urllib",
            "http.client",
            "socket",
            "sqlite3",
            "pymysql",
            "psycopg",
        ):
            self.assertNotIn(forbidden, source)

    def test_prepare_does_not_generate_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            self.assertFalse((run_dir / "report.md").exists())
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertTrue((run_dir / "report.md").is_file())

    def test_default_output_directory_is_visible_in_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            fixture = make_fixture([production], [pending])
            fixture_path = temp_dir / "review-input.json"
            fixture_path.write_text(
                json.dumps(fixture, ensure_ascii=False),
                encoding="utf-8",
            )
            result = run_cli(
                "prepare",
                "--job-name",
                "job_fixture",
                "--workspace",
                str(temp_dir),
                "--input",
                str(fixture_path),
                cwd=temp_dir,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            run_dir = Path(result.stdout.strip())
            expected_root = (temp_dir / "yh-data-job-acceptance").resolve()
            self.assertEqual(run_dir.parent.parent.resolve(), expected_root)
            self.assertFalse((temp_dir / "data-job-release-acceptance").exists())

    def test_no_difference_has_no_blockers_or_global_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 1")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            run = load_json(run_dir / "run.json")
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertFalse(run["blockers"])
            self.assertNotIn("status", run)
            self.assertEqual(changes["change_blocks"], [])
            self.assertEqual(evidence["tasks"][0]["status"], "unchanged")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("未发现差异", report)

    def test_empty_task_list_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            run_dir, _ = prepare(temp_dir, make_fixture([], []))
            run = load_json(run_dir / "run.json")
            self.assertTrue(
                any("Task 清单为空" in item for item in run["blockers"])
            )
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("阻塞原因", report)
            self.assertNotIn("未发现差异", report)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_comment_only_change_produces_final_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select a from t -- old comment",
            )
            pending = make_task(
                "task_a",
                "hive",
                "select   a from t /* new comment */",
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            self.assertEqual(len(changes["change_blocks"]), 1)
            self.assertTrue(changes["change_blocks"][0]["normalized_equal"])
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertNotIn("status", load_json(run_dir / "run.json"))
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertNotIn("COMPLETE", report)
            self.assertNotIn("PARTIAL", report)
            self.assertNotIn("INCOMPLETE", report)
            self.assertIn("脚本内容", report)
            self.assertNotIn("| script |", report)
            self.assertIn("```sql", report)
            self.assertIn("select\n    1 as value", report)
            overview = report.split("## 审计明细", 1)[0]
            self.assertIn("task_a 的影响概览", overview)
            self.assertIn("不改变业务结果", overview)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_prepare_keeps_raw_differences_unchanged_and_snapshots_only_changed_scripts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            script_before = "select a\nfrom source_table\nwhere dt = '${date}'"
            script_after = "select a + 1 as a\nfrom source_table\nwhere dt = '${date}'"
            production_a = make_task("task_a", "hive", script_before)
            pending_a = make_task("task_a", "hive", script_after)
            production_b = make_task(
                "task_b",
                "hive",
                "select b from task_b",
                script_parameters=[{"name": "date", "value": "${date}"}],
            )
            pending_b = make_task(
                "task_b",
                "hive",
                "select b from task_b",
                script_parameters=[{"name": "date", "value": "${next_date}"}],
            )
            run_dir, _ = prepare(
                temp_dir,
                make_fixture(
                    [production_a, production_b],
                    [pending_a, pending_b],
                ),
            )

            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertEqual(changes["change_items"], [])
            self.assertIn("change_item_contract", changes)
            script_block = next(
                block
                for block in changes["change_blocks"]
                if block["kind"] == "script"
            )
            config_block = next(
                block
                for block in changes["change_blocks"]
                if block["kind"] == "script_parameters"
            )
            self.assertTrue(script_block["raw_hunks"])
            self.assertTrue(config_block["differences"])
            self.assertTrue(
                all("ref" not in hunk for hunk in script_block["raw_hunks"])
            )
            self.assertTrue(
                all("ref" not in item for item in config_block["differences"])
            )

            snapshots = evidence["script_snapshots"]
            self.assertEqual(len(snapshots), 1)
            self.assertEqual(snapshots[0]["change_id"], script_block["id"])
            self.assertEqual(snapshots[0]["production_script"], script_before)
            self.assertEqual(snapshots[0]["pending_script"], script_after)
            self.assertEqual(
                snapshots[0]["production_content_sha256"],
                sha256(script_before),
            )
            self.assertEqual(
                snapshots[0]["pending_content_sha256"],
                sha256(script_after),
            )

    def test_added_and_deleted_script_snapshots_use_null_for_missing_side(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("old_task", "hive", "select old_value")
            pending = make_task("new_task", "hive", "select new_value")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))

            evidence = load_json(run_dir / "evidence.json")
            snapshots = {
                snapshot["task"]: snapshot
                for snapshot in evidence["script_snapshots"]
            }
            self.assertEqual(snapshots["old_task"]["production_script"], "select old_value")
            self.assertIsNone(snapshots["old_task"]["pending_script"])
            self.assertIsNone(snapshots["new_task"]["production_script"])
            self.assertEqual(snapshots["new_task"]["pending_script"], "select new_value")

    def test_final_report_uses_key_code_and_full_script_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production_script = (
                "select product_id,\n"
                "       amount\n"
                "from db.orders\n"
                "where dt = '${date}'"
            )
            pending_script = (
                "select product_id,\n"
                "       amount + 1 as amount\n"
                "from db.orders\n"
                "where dt = '${date}'"
            )
            production = make_task("task_a", "hive", production_script)
            pending = make_task("task_a", "hive", pending_script)
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="yes", row_set_change="none")

            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            product_report = report.split("## 改动项", 1)[1].split(
                "## 审计明细", 1
            )[0]
            audit_report = report.split("## 审计明细", 1)[1]
            self.assertIn("select\n    1 as value", product_report)
            self.assertIn("select\n    2 as value", product_report)
            self.assertIn("D001#1", product_report)
            self.assertIn(production_script, audit_report)
            self.assertIn(pending_script, audit_report)
            self.assertLess(report.index("## 改动概览"), report.index("## 改动项"))
            self.assertLess(report.index("## 改动项"), report.index("## 审计明细"))

    def test_config_only_diff_is_covered_and_displayed_separately_without_code(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[{"name": "date", "value": "${date}"}],
            )
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[{"name": "date", "value": "${next_date}"}],
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            changes_path = run_dir / "changes.json"
            changes = load_json(changes_path)
            item = changes["change_items"][0]
            item.pop("production_code")
            item.pop("pending_code")
            item.pop("code_meaning")
            item["trigger_conditions"] = []
            item["prelaunch_checks"] = []
            write_json(changes_path, changes)

            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("## 非脚本差异", report)
            self.assertNotIn("**关键代码**", report)
            self.assertNotIn("**业务含义**", report)
            self.assertIn("无脚本差异，无完整脚本快照", report)
            self.assertLess(
                report.index("## 其他技术改动"),
                report.index("## 非脚本差异"),
            )
            self.assertLess(report.index("## 非脚本差异"), report.index("## 审计明细"))

    def test_change_item_errors_fail_both_render_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)

            changes_path = run_dir / "changes.json"
            original = load_json(changes_path)

            missing_item = json.loads(json.dumps(original))
            missing_item["change_items"] = []
            write_json(changes_path, missing_item)
            render_missing = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            validate_missing = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(render_missing.returncode, 0)
            self.assertIn("D001#1", render_missing.stderr)
            self.assertNotEqual(validate_missing.returncode, 0)
            self.assertIn("D001#1", validate_missing.stderr)

            unknown_ref = json.loads(json.dumps(original))
            unknown_ref["change_items"][0]["diff_refs"] = ["D999#1"]
            write_json(changes_path, unknown_ref)
            render_unknown = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            validate_unknown = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(render_unknown.returncode, 0)
            self.assertIn("D999#1", render_unknown.stderr)
            self.assertNotEqual(validate_unknown.returncode, 0)
            self.assertIn("D999#1", validate_unknown.stderr)

            missing_code = json.loads(json.dumps(original))
            missing_code["change_items"][0].pop("production_code")
            missing_code["change_items"][0].pop("pending_code")
            write_json(changes_path, missing_code)
            render_no_code = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(render_no_code.returncode, 0)
            self.assertIn("production_code 或 pending_code", render_no_code.stderr)

            missing_title = json.loads(json.dumps(original))
            missing_title["change_items"][0].pop("title")
            write_json(changes_path, missing_title)
            render_no_title = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(render_no_title.returncode, 0)
            self.assertIn("缺少字段：title", render_no_title.stderr)

    def test_script_snapshot_errors_fail_validation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)

            evidence_path = run_dir / "evidence.json"
            original = load_json(evidence_path)

            missing = json.loads(json.dumps(original))
            missing["script_snapshots"] = []
            write_json(evidence_path, missing)
            missing_result = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(missing_result.returncode, 0)
            self.assertIn("脚本差异缺少快照：D001", missing_result.stderr)

            duplicate = json.loads(json.dumps(original))
            duplicate["script_snapshots"].append(
                json.loads(json.dumps(duplicate["script_snapshots"][0]))
            )
            write_json(evidence_path, duplicate)
            duplicate_result = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(duplicate_result.returncode, 0)
            self.assertIn("脚本快照重复：D001", duplicate_result.stderr)

            missing_side = json.loads(json.dumps(original))
            missing_side["script_snapshots"][0]["production_script"] = None
            write_json(evidence_path, missing_side)
            side_result = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(side_result.returncode, 0)
            self.assertIn("缺少生产版本完整脚本", side_result.stderr)

            orphan = json.loads(json.dumps(original))
            orphan["script_snapshots"][0]["change_id"] = "D999"
            write_json(evidence_path, orphan)
            orphan_result = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(orphan_result.returncode, 0)
            self.assertIn("没有对应脚本差异：D999", orphan_result.stderr)

            tampered = json.loads(json.dumps(original))
            tampered["script_snapshots"][0]["production_script"] = "select 999"
            write_json(evidence_path, tampered)
            tampered_result = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(tampered_result.returncode, 0)
            self.assertIn("脚本内容与摘要不一致", tampered_result.stderr)
            tampered_render = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(tampered_render.returncode, 0)

            tampered_both = json.loads(json.dumps(original))
            tampered_both["script_snapshots"][0]["production_script"] = "select 999"
            tampered_both["script_snapshots"][0]["production_content_sha256"] = sha256(
                "select 999"
            )
            write_json(evidence_path, tampered_both)
            tampered_both_result = run_cli(
                "validate", "--run-dir", str(run_dir), cwd=temp_dir
            )
            self.assertNotEqual(tampered_both_result.returncode, 0)
            self.assertIn(
                "生产版本内容摘要与差异块不一致",
                tampered_both_result.stderr,
            )

    def test_overview_deduplicates_checks_and_reports_no_business_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = [
                make_task("task_a", "hive", "select 1"),
                make_task("task_b", "hive", "select 2"),
            ]
            pending = [
                make_task("task_a", "hive", "select 11"),
                make_task("task_b", "hive", "select 22"),
            ]
            run_dir, _ = prepare(temp_dir, make_fixture(production, pending))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            changes_path = run_dir / "changes.json"
            changes = load_json(changes_path)
            changes["change_items"] = [
                make_change_item(
                    title=f"改动 {index}",
                    result_effect="yes",
                    refs=raw_refs(block),
                    prelaunch_checks=["共用上线前核对"],
                )
                for index, block in enumerate(changes["change_blocks"], start=1)
            ]
            write_json(changes_path, changes)

            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            overview = report.split("## 改动项", 1)[0]
            self.assertIn("本次发现 2 项需要产品确认的改动", overview)
            self.assertEqual(overview.count("- 共用上线前核对"), 1)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_no_effect_items_render_after_business_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = [
                make_task("task_config", "hive", "set tez.am.resource.memory.mb=8192"),
                make_task("task_business", "hive", "select 1"),
            ]
            pending = [
                make_task("task_config", "hive", "set tez.am.resource.memory.mb=4096"),
                make_task("task_business", "hive", "select 2"),
            ]
            run_dir, _ = prepare(temp_dir, make_fixture(production, pending))
            fill_analyses(run_dir, behavior_change="yes", row_set_change="none")
            changes_path = run_dir / "changes.json"
            changes = load_json(changes_path)
            config_block = next(
                block for block in changes["change_blocks"] if block["task"] == "task_config"
            )
            business_block = next(
                block for block in changes["change_blocks"] if block["task"] == "task_business"
            )
            changes["change_items"] = [
                make_change_item(
                    title="调整作业资源配置",
                    result_effect="no",
                    refs=raw_refs(config_block),
                    prelaunch_checks=["确认队列允许新资源配置"],
                ),
                make_change_item(
                    title="调整业务计算结果",
                    result_effect="yes",
                    refs=raw_refs(business_block),
                    prelaunch_checks=["确认业务结果口径"],
                ),
            ]
            write_json(changes_path, changes)

            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            overview = report.split("## 改动项", 1)[0]
            main_section = report.split("## 改动项", 1)[1].split(
                "## 其他技术改动", 1
            )[0]
            technical_section = report.split("## 其他技术改动", 1)[1].split(
                "## 审计明细", 1
            )[0]
            self.assertIn("本次发现 1 项需要产品确认的改动", overview)
            self.assertIn("另有 1 项技术改动", overview)
            self.assertIn("确认业务结果口径", overview)
            self.assertNotIn("确认队列允许新资源配置", overview)
            self.assertIn("调整业务计算结果", main_section)
            self.assertNotIn("调整作业资源配置", main_section)
            self.assertIn("调整作业资源配置", technical_section)
            self.assertIn("确认队列允许新资源配置", technical_section)
            self.assertLess(
                report.index("## 改动项"),
                report.index("## 其他技术改动"),
            )
            self.assertLess(
                report.index("## 其他技术改动"),
                report.index("## 审计明细"),
            )
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_sql_sparksql_and_python_reports_render_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            cases = [
                ("hive", "select 1", "select 2", "```sql"),
                ("sparksql", "select 1", "select 2", "```sql"),
                ("python", "value = 1", "value = 2", "```python"),
            ]
            for task_type, old_script, new_script, expected_fence in cases:
                production = make_task("task_a", task_type, old_script)
                pending = make_task("task_a", task_type, new_script)
                run_dir, _ = prepare(
                    temp_dir,
                    make_fixture([production], [pending]),
                )
                fill_analyses(
                    run_dir,
                    behavior_change="yes",
                    row_set_change="none",
                )
                changes_path = run_dir / "changes.json"
                changes = load_json(changes_path)
                changes["change_items"][0]["production_code"] = old_script
                changes["change_items"][0]["pending_code"] = new_script
                write_json(changes_path, changes)
                rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
                self.assertEqual(validated.returncode, 0, validated.stderr)
                report = (run_dir / "report.md").read_text(encoding="utf-8")
                self.assertIn(expected_fence, report)

    def test_unknown_and_possible_impacts_still_generate_final_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select a from t where status = 1",
            )
            pending = make_task(
                "task_a",
                "hive",
                "select a from t where status = 2",
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(
                run_dir,
                behavior_change="yes",
                row_set_change="possible",
                unknowns=["该分支依赖未知 UDF 实现"],
                possible_impacts=["输出行集合可能变化"],
            )
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            run = load_json(run_dir / "run.json")
            self.assertFalse(run["blockers"])
            self.assertNotIn("status", run)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("未知 UDF", report)
            self.assertIn("输出行集合可能变化", report)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_added_and_deleted_tasks_need_only_one_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            deleted = make_task("old_task", "hive", "select 1")
            added = make_task("new_task", "spark", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([deleted], [added]))
            run = load_json(run_dir / "run.json")
            self.assertFalse(run["blockers"])
            statuses = {task["status"] for task in load_json(run_dir / "evidence.json")["tasks"]}
            self.assertEqual(statuses, {"deleted", "added"})

    def test_rename_candidate_blocks_until_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("old_name", "hive", "select a from t")
            pending = make_task("new_name", "hive", "select a from t")
            fixture = make_fixture([production], [pending])
            blocked_dir, _ = prepare(temp_dir, fixture)
            blocked = load_json(blocked_dir / "run.json")
            self.assertTrue(blocked["blockers"])
            self.assertNotIn("status", blocked)
            self.assertTrue(any("mapping.renamed" in item for item in blocked["blockers"]))
            blocked_render = run_cli(
                "render",
                "--run-dir",
                str(blocked_dir),
                cwd=temp_dir,
            )
            self.assertEqual(blocked_render.returncode, 0, blocked_render.stderr)
            blocked_report = (blocked_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("不得输出最终影响结论", blocked_report)
            self.assertNotIn("INCOMPLETE", blocked_report)
            blocked_validation = run_cli(
                "validate",
                "--run-dir",
                str(blocked_dir),
                cwd=temp_dir,
            )
            self.assertEqual(
                blocked_validation.returncode,
                0,
                blocked_validation.stderr,
            )
            report_path = blocked_dir / "report.md"
            original_report = report_path.read_text(encoding="utf-8")
            report_path.write_text(
                original_report.replace(blocked["blockers"][0], ""),
                encoding="utf-8",
            )
            missing_blocker = run_cli(
                "validate",
                "--run-dir",
                str(blocked_dir),
                cwd=temp_dir,
            )
            self.assertNotEqual(missing_blocker.returncode, 0)
            report_path.write_text(
                original_report + "\n## 三、逐项代码逻辑\n",
                encoding="utf-8",
            )
            forbidden_impact = run_cli(
                "validate",
                "--run-dir",
                str(blocked_dir),
                cwd=temp_dir,
            )
            self.assertNotEqual(forbidden_impact.returncode, 0)

            mapping = {
                "renamed": [
                    {
                        "production": {"name": "old_name", "type": "hive"},
                        "pending": {"name": "new_name", "type": "hive"},
                    }
                ]
            }
            resolved_dir, _ = prepare(temp_dir, fixture, mapping=mapping)
            resolved = load_json(resolved_dir / "run.json")
            self.assertFalse(resolved["blockers"])
            fill_analyses(resolved_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(resolved_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertNotIn("status", load_json(resolved_dir / "run.json"))

    def test_confirmed_rename_with_changed_script_keeps_one_script_block_and_snapshot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("old_name", "hive", "select 1")
            pending = make_task("new_name", "hive", "select 2")
            mapping = {
                "renamed": [
                    {
                        "production": {"name": "old_name", "type": "hive"},
                        "pending": {"name": "new_name", "type": "hive"},
                    }
                ]
            }
            run_dir, _ = prepare(
                temp_dir,
                make_fixture([production], [pending]),
                mapping=mapping,
            )
            run = load_json(run_dir / "run.json")
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertFalse(run["blockers"])

            script_blocks = [
                block
                for block in changes["change_blocks"]
                if block["kind"] == "script"
            ]
            mapping_blocks = [
                block
                for block in changes["change_blocks"]
                if block["kind"] == "task_mapping"
            ]
            self.assertEqual(len(script_blocks), 1)
            self.assertEqual(script_blocks[0]["task"], "new_name")
            self.assertEqual(len(mapping_blocks), 1)
            self.assertEqual(
                mapping_blocks[0]["differences"][0]["old"],
                "old_name",
            )
            self.assertEqual(
                mapping_blocks[0]["differences"][0]["new"],
                "new_name",
            )

            snapshots = evidence["script_snapshots"]
            self.assertEqual(len(snapshots), 1)
            self.assertEqual(snapshots[0]["change_id"], script_blocks[0]["id"])
            self.assertEqual(snapshots[0]["production_script"], "select 1")
            self.assertEqual(snapshots[0]["pending_script"], "select 2")

            fill_analyses(run_dir, behavior_change="yes", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_same_name_type_change_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "spark", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            run = load_json(run_dir / "run.json")
            self.assertTrue(run["blockers"])
            self.assertNotIn("status", run)
            self.assertTrue(any("类型变化" in item for item in run["blockers"]))

    def test_missing_fingerprint_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 1", fingerprint="")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            run = load_json(run_dir / "run.json")
            self.assertTrue(run["blockers"])
            self.assertNotIn("status", run)
            self.assertTrue(any("平台脚本指纹" in item for item in run["blockers"]))

    def test_job_parameters_are_not_assessed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            fixture = make_fixture([production], [pending])
            run_dir, _ = prepare(temp_dir, fixture)
            run = load_json(run_dir / "run.json")
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertFalse(run["blockers"])
            self.assertNotIn("status", run)
            self.assertFalse(
                any("jobParameters" in item for item in run["blockers"])
            )
            self.assertFalse(
                any("jobParameters" in item for item in run["scope_notes"])
            )
            self.assertNotIn("job_parameters", evidence)
            self.assertFalse(
                any(
                    block["kind"] == "job_parameters"
                    for block in changes["change_blocks"]
                )
            )
            fill_analyses(run_dir, behavior_change="yes", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_script_parameter_metadata_change_creates_block(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[{"name": "today", "value": "${today}"}],
            )
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[
                    {
                        "name": "today",
                        "value": "${today}",
                        "type": "time",
                        "dateFormat": "yyyyMMdd",
                        "dateFunction": "addDay",
                        "interval": "0",
                    }
                ],
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertEqual(len(changes["change_blocks"]), 1)
            self.assertEqual(
                changes["change_blocks"][0]["kind"],
                "script_parameters",
            )
            self.assertEqual(evidence["ignored_changes"], [])

    def test_script_parameter_order_only_change_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[
                    {"name": "a", "value": "1"},
                    {"name": "b", "value": "2"},
                ],
            )
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[
                    {"name": "b", "value": "2"},
                    {"name": "a", "value": "1"},
                ],
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertEqual(changes["change_blocks"], [])
            self.assertEqual(evidence["ignored_changes"][0]["source"], "script_parameters")

    def test_platform_only_task_parameters_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1", task_parameters={})
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                task_parameters={
                    "id": 2,
                    "scriptParameters": [{"name": "today", "value": "${today}"}],
                    "dynamicParamDto": {"dynamicSimpleParamDtos": []},
                },
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertEqual(changes["change_blocks"], [])
            self.assertEqual(evidence["ignored_changes"][0]["source"], "task_parameters")

    def test_one_sided_task_parameter_addition_creates_block(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select 1",
                task_parameters={},
            )
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                task_parameters={"maxRetries": 10},
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            self.assertEqual(len(changes["change_blocks"]), 1)
            self.assertEqual(
                changes["change_blocks"][0]["kind"],
                "task_parameters",
            )

    def test_dependency_task_id_only_change_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1", task_id=100)
            pending = make_task("task_a", "hive", "select 1", task_id=200)
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            evidence = load_json(run_dir / "evidence.json")
            self.assertEqual(changes["change_blocks"], [])
            self.assertEqual(evidence["ignored_changes"][0]["source"], "dependencies")

    def test_effective_parameter_value_change_still_creates_block(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[{"name": "today", "value": "${today}"}],
            )
            pending = make_task(
                "task_a",
                "hive",
                "select 1",
                script_parameters=[{"name": "today", "value": "${next_day}"}],
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            changes = load_json(run_dir / "changes.json")
            self.assertEqual(len(changes["change_blocks"]), 1)
            self.assertEqual(changes["change_blocks"][0]["kind"], "script_parameters")

    def test_missing_script_in_input_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task(
                "task_a",
                "hive",
                None,
                fingerprint=sha256("select 2"),
            )
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            run = load_json(run_dir / "run.json")
            self.assertTrue(run["blockers"])
            self.assertNotIn("status", run)
            self.assertTrue(
                any("缺少脚本" in item for item in run["blockers"])
            )

    def test_unsupported_task_is_scope_note_not_global_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("shell_task", "shell", "echo old")
            pending = make_task("shell_task", "shell", "echo new")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            prepared = load_json(run_dir / "run.json")
            changes = load_json(run_dir / "changes.json")
            self.assertFalse(prepared["blockers"])
            self.assertNotIn("status", prepared)
            self.assertTrue(prepared["scope_notes"])
            self.assertEqual(changes["change_blocks"], [])
            fill_analyses(run_dir, behavior_change="unknown", row_set_change="unknown")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            report = (run_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("未发现支持类型 Task 的差异", report)
            self.assertNotIn("未发现差异", report)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_sparksql_task_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "sparksql", "select 1")
            pending = make_task("task_a", "sparksql", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            prepared = load_json(run_dir / "run.json")
            self.assertFalse(prepared["blockers"])
            self.assertFalse(prepared["scope_notes"])

    def test_mapping_warnings_require_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 1")
            fixture = make_fixture(
                [production],
                [pending],
                production_mapping_warnings=["task_names_need_confirmation"],
            )
            blocked_dir, _ = prepare(temp_dir, fixture)
            blocked = load_json(blocked_dir / "run.json")
            self.assertTrue(blocked["blockers"])
            self.assertNotIn("status", blocked)
            confirmed_dir, _ = prepare(
                temp_dir,
                fixture,
                mapping={"confirm_mapping_warnings": True},
            )
            confirmed = load_json(confirmed_dir / "run.json")
            self.assertFalse(confirmed["blockers"])
            self.assertNotIn("status", confirmed)

    def test_validate_rejects_missing_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(rendered.returncode, 0)

    def test_validate_rejects_missing_or_unknown_change_reference(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)

            report_path = run_dir / "report.md"
            original = report_path.read_text(encoding="utf-8")
            report_path.write_text(original.replace("D001", "D999"), encoding="utf-8")
            unknown_reference = run_cli(
                "validate",
                "--run-dir",
                str(run_dir),
                cwd=temp_dir,
            )
            self.assertNotEqual(unknown_reference.returncode, 0)

            report_path.write_text(original.replace("D001", "D002"), encoding="utf-8")
            missing_reference = run_cli(
                "validate",
                "--run-dir",
                str(run_dir),
                cwd=temp_dir,
            )
            self.assertNotEqual(missing_reference.returncode, 0)

    def test_validate_rejects_deleted_blocks_and_duplicate_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)

            changes_path = run_dir / "changes.json"
            changes = load_json(changes_path)
            original_blocks = changes["change_blocks"]
            changes["change_blocks"] = []
            write_json(changes_path, changes)
            deleted = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(deleted.returncode, 0)

            changes["change_blocks"] = original_blocks + [dict(original_blocks[0])]
            write_json(changes_path, changes)
            duplicate = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(duplicate.returncode, 0)

    def test_render_removes_legacy_global_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")

            run_path = run_dir / "run.json"
            run = load_json(run_path)
            run["status"] = "COMPLETE"
            write_json(run_path, run)
            legacy = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(legacy.returncode, 0)

            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)
            self.assertNotIn("status", load_json(run_path))
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_validate_rejects_manually_edited_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_dir = Path(temporary)
            production = make_task("task_a", "hive", "select 1")
            pending = make_task("task_a", "hive", "select 2")
            run_dir, _ = prepare(temp_dir, make_fixture([production], [pending]))
            fill_analyses(run_dir, behavior_change="no", row_set_change="none")
            rendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rendered.returncode, 0, rendered.stderr)

            report_path = run_dir / "report.md"
            report_path.write_text(
                report_path.read_text(encoding="utf-8") + "\n手工补充结论\n",
                encoding="utf-8",
            )
            edited = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertNotEqual(edited.returncode, 0)
            self.assertIn("render", edited.stderr)

            rerendered = run_cli("render", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(rerendered.returncode, 0, rerendered.stderr)
            validated = run_cli("validate", "--run-dir", str(run_dir), cwd=temp_dir)
            self.assertEqual(validated.returncode, 0, validated.stderr)

    def test_sql_hint_is_not_removed_by_normalization(self) -> None:
        spec = importlib.util.spec_from_file_location("data_job_review", SCRIPT)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        assert spec and spec.loader
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        left = module.normalize_source("/*+ BROADCAST(t) */ select a from t", "hive")
        right = module.normalize_source("/*+ MERGE(t) */ select a from t", "hive")
        self.assertNotEqual(left, right)

    def test_python_normalization_keeps_token_boundaries(self) -> None:
        spec = importlib.util.spec_from_file_location("data_job_review", SCRIPT)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        assert spec and spec.loader
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        left = module.normalize_source("result = x is not None", "python")
        right = module.normalize_source("result = x isnot None", "python")
        self.assertNotEqual(left, right)

    def test_python_normalization_preserves_control_flow_indentation(self) -> None:
        spec = importlib.util.spec_from_file_location("data_job_review", SCRIPT)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        assert spec and spec.loader
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        moved_into_if = module.normalize_source(
            "if enabled:\n    x = 1\ny = 2\n",
            "python",
        )
        inside_if = module.normalize_source(
            "if enabled:\n    x = 1\n    y = 2\n",
            "python",
        )
        self.assertNotEqual(moved_into_if, inside_if)
        two_spaces = module.normalize_source("if enabled:\n  x = 1\n", "python")
        four_spaces = module.normalize_source("if enabled:\n    x = 1\n", "python")
        self.assertEqual(two_spaces, four_spaces)
        with_comment = module.normalize_source(
            "# note\nif enabled:\n    x = 1\n",
            "python",
        )
        without_comment = module.normalize_source(
            "if enabled:\n    x = 1\n",
            "python",
        )
        self.assertEqual(with_comment, without_comment)

    def test_change_kind_labels_are_chinese(self) -> None:
        spec = importlib.util.spec_from_file_location("data_job_review", SCRIPT)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        assert spec and spec.loader
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.assertEqual(module.change_kind_label("script"), "脚本内容")
        self.assertEqual(module.change_kind_label("script_parameters"), "脚本参数")
        self.assertEqual(module.change_kind_label("task_parameters"), "Task 参数")
        self.assertEqual(module.change_kind_label("dependencies"), "依赖关系")
        self.assertEqual(module.change_kind_label("task_mapping"), "Task 映射")
        self.assertEqual(
            module.script_fence_language({"kind": "script", "task_type": "hive"}),
            "sql",
        )
        self.assertEqual(
            module.script_fence_language({"kind": "script", "task_type": "python"}),
            "python",
        )
        self.assertEqual(
            module.script_fence_language(
                {
                    "kind": "script",
                    "task_type": "spark",
                    "raw_hunks": [{"lines": ["+from pyspark.sql import SparkSession"]}],
                }
            ),
            "python",
        )
        self.assertEqual(
            module.script_fence_language(
                {
                    "kind": "script",
                    "task_type": "spark",
                    "raw_hunks": [{"lines": ["+select a from t"]}],
                }
            ),
            "sql",
        )

    def test_raw_difference_refs_are_derived_from_block_and_array_positions(self) -> None:
        spec = importlib.util.spec_from_file_location("data_job_review", SCRIPT)
        self.assertIsNotNone(spec)
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        assert spec and spec.loader
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        blocks = [
            {
                "id": "D001",
                "kind": "script",
                "raw_hunks": [{"header": "@@ -1 +1 @@", "lines": []}] * 3,
            },
            {
                "id": "D003",
                "kind": "script_parameters",
                "differences": [{"path": "$", "old": "a", "new": "b"}] * 2,
            },
        ]
        self.assertEqual(
            module.raw_difference_refs(blocks),
            ["D001#1", "D001#2", "D001#3", "D003#1", "D003#2"],
        )
        self.assertEqual(module.parse_raw_difference_ref("D003#2"), ("D003", 2))
        self.assertIsNone(module.parse_raw_difference_ref("D003#0"))
        self.assertIsNone(module.parse_raw_difference_ref("D003"))


if __name__ == "__main__":
    unittest.main()
