from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.shared.config_loader import load_yaml_file
from symphony_ai.shared.errors import ConfigError, Spec2LinearError, ValidationError
from symphony_ai.shared.ids import slugify
from symphony_ai.shared.json import write_json_file

from .analytics import write_analytics_summary
from .plan_service import PlanService
from .run_store import load_run_record


class BenchmarkService:
    def __init__(self, config: Spec2LinearConfig) -> None:
        self._config = config
        self._plan_service = PlanService(config)

    def execute(
        self,
        *,
        corpus_path: Path,
        repeat: int = 1,
        enforce_release_gate: bool = False,
    ) -> dict[str, Any]:
        if self._config.pipeline.backend not in {"openai", "fixtures"}:
            raise ConfigError(
                "benchmark-openai requires pipeline.backend=openai or pipeline.backend=fixtures."
            )
        specs = _load_corpus_manifest(corpus_path)
        benchmark_id = datetime.now(timezone.utc).strftime("benchmark-%Y%m%dT%H%M%SZ")
        output_dir = self._config.storage.runs_root / "_benchmarks" / benchmark_id
        output_dir.mkdir(parents=True, exist_ok=True)

        scenarios: list[dict[str, Any]] = []
        for iteration in range(1, repeat + 1):
            for index, spec_path in enumerate(specs, start=1):
                run_id = (
                    f"{benchmark_id}-{iteration:02d}-{index:02d}-"
                    f"{slugify(spec_path.stem)[:24]}"
                )
                try:
                    result = self._plan_service.execute(spec_path, run_id=run_id)
                    analytics = write_analytics_summary(run_id)
                    quality = _load_quality_snapshot(result.artifacts_dir)
                    scenarios.append(
                        {
                            "spec_path": str(spec_path),
                            "run_id": result.run_id,
                            "status": "ok",
                            "validation_is_valid": result.validation_report.is_valid,
                            "promotion_recommendation": _load_promotion_recommendation(
                                result.artifacts_dir
                            ),
                            "autonomy_confidence": _load_autonomy_confidence(
                                result.artifacts_dir
                            ),
                            "escalation_code": _load_escalation_code(
                                result.artifacts_dir
                            ),
                            "quality": quality,
                            "artifacts_dir": str(result.artifacts_dir),
                            "analytics_summary_path": str(
                                result.artifacts_dir / "analytics.summary.json"
                            ),
                            "llm": analytics["llm"],
                        }
                    )
                except Spec2LinearError as exc:
                    analytics_summary_path: str | None = None
                    artifacts_dir: str | None = None
                    try:
                        record = load_run_record(run_id)
                    except Spec2LinearError:
                        record = None
                    if record is not None:
                        artifacts_dir = record.artifacts_dir
                        analytics = write_analytics_summary(run_id)
                        analytics_summary_path = str(
                            Path(record.artifacts_dir) / "analytics.summary.json"
                        )
                        quality = _load_quality_snapshot(Path(record.artifacts_dir))
                    else:
                        analytics = {}
                        quality = None
                    scenarios.append(
                        {
                            "spec_path": str(spec_path),
                            "run_id": run_id,
                            "status": "error",
                            "promotion_recommendation": (
                                _load_promotion_recommendation(Path(artifacts_dir))
                                if artifacts_dir
                                else None
                            ),
                            "autonomy_confidence": (
                                _load_autonomy_confidence(Path(artifacts_dir))
                                if artifacts_dir
                                else None
                            ),
                            "escalation_code": (
                                _load_escalation_code(Path(artifacts_dir))
                                if artifacts_dir
                                else None
                            ),
                            "quality": quality,
                            "artifacts_dir": artifacts_dir,
                            "analytics_summary_path": analytics_summary_path,
                            "error": {
                                "code": exc.error_code,
                                "message": exc.message,
                            },
                            "llm": analytics.get("llm"),
                        }
                    )

        summary = _build_benchmark_summary(
            benchmark_id=benchmark_id,
            corpus_path=corpus_path,
            repeat=repeat,
            scenarios=scenarios,
        )
        report_path = output_dir / "benchmark.summary.json"
        report_md_path = output_dir / "benchmark.summary.md"
        write_json_file(report_path, summary)
        report_md_path.write_text(_render_markdown_summary(summary), encoding="utf-8")
        if enforce_release_gate and not bool(
            summary["release_gate"]["release_gate_passed"]
        ):
            raise ValidationError(
                "Semantic benchmark release gate failed.",
                details={
                    "benchmark_id": benchmark_id,
                    "report_path": str(report_path),
                    "report_markdown_path": str(report_md_path),
                    "release_gate": summary["release_gate"],
                    "quality_metrics": summary["quality_metrics"],
                },
            )
        return {
            "benchmark_id": benchmark_id,
            "corpus_path": str(corpus_path),
            "report_path": str(report_path),
            "report_markdown_path": str(report_md_path),
            "summary": summary,
        }


def _load_corpus_manifest(path: Path) -> list[Path]:
    payload = load_yaml_file(path)
    raw_specs: Sequence[Any]
    if isinstance(payload, dict):
        raw_specs = payload.get("specs", [])
    elif isinstance(payload, list):
        raw_specs = payload
    else:
        raise ConfigError("Benchmark corpus manifest must be a list or a mapping with `specs`.")
    specs: list[Path] = []
    for item in raw_specs:
        if isinstance(item, str):
            specs.append(Path(item))
            continue
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            specs.append(Path(item["path"]))
            continue
        raise ConfigError("Benchmark corpus entries must be strings or mappings with `path`.")
    if not specs:
        raise ConfigError("Benchmark corpus manifest must contain at least one spec path.")
    return specs


def _build_benchmark_summary(
    *,
    benchmark_id: str,
    corpus_path: Path,
    repeat: int,
    scenarios: list[dict[str, Any]],
) -> dict[str, Any]:
    successes = [item for item in scenarios if item["status"] == "ok"]
    failures = [item for item in scenarios if item["status"] == "error"]
    pass_totals: dict[str, dict[str, Any]] = {}
    for item in successes:
        llm = item.get("llm") or {}
        per_pass = llm.get("per_pass") or {}
        for pass_name, bucket in per_pass.items():
            aggregate = pass_totals.setdefault(
                pass_name,
                {
                    "attempts": 0,
                    "successes": 0,
                    "reused": 0,
                    "failures": 0,
                    "duration_ms": 0,
                    "payload_bytes": 0,
                    "estimated_input_tokens": 0,
                    "schema_bytes": 0,
                    "retry_count": 0,
                },
            )
            for key in aggregate:
                aggregate[key] += int(bucket.get(key, 0) or 0)
    promotion_summary = {
        "ready_for_live": 0,
        "needs_review": 0,
        "blocked": 0,
        "unknown": 0,
    }
    for item in scenarios:
        recommendation = str(item.get("promotion_recommendation") or "unknown")
        promotion_summary[recommendation] = (
            promotion_summary.get(recommendation, 0) + 1
        )
    quality_metrics = _build_quality_metrics(scenarios)
    autonomy_confidence_summary = {
        "high": 0,
        "medium": 0,
        "low": 0,
        "unknown": 0,
    }
    for item in scenarios:
        confidence = str(item.get("autonomy_confidence") or "unknown")
        autonomy_confidence_summary[confidence] = (
            autonomy_confidence_summary.get(confidence, 0) + 1
        )
    return {
        "benchmark_id": benchmark_id,
        "corpus_path": str(corpus_path),
        "repeat": repeat,
        "scenario_count": len(scenarios),
        "success_rate": (len(successes) / len(scenarios)) if scenarios else 0.0,
        "successful_runs": len(successes),
        "failed_runs": len(failures),
        "per_pass": pass_totals,
        "promotion_summary": promotion_summary,
        "autonomy_confidence_summary": autonomy_confidence_summary,
        "quality_metrics": quality_metrics,
        "release_gate": _build_release_gate_summary(
            scenario_count=len(scenarios),
            successful_runs=len(successes),
            quality_metrics=quality_metrics,
            promotion_summary=promotion_summary,
        ),
        "runs": scenarios,
    }


def _render_markdown_summary(summary: dict[str, Any]) -> str:
    lines = [
        "# OpenAI Benchmark Summary",
        "",
        f"- benchmark_id: `{summary['benchmark_id']}`",
        f"- corpus_path: `{summary['corpus_path']}`",
        f"- repeat: `{summary['repeat']}`",
        f"- scenario_count: `{summary['scenario_count']}`",
        f"- success_rate: `{summary['success_rate']:.2%}`",
        "- promotion_summary: "
        + ", ".join(
            f"{name}={count}"
            for name, count in sorted(summary["promotion_summary"].items())
        ),
        "- autonomy_confidence_summary: "
        + ", ".join(
            f"{name}={count}"
            for name, count in sorted(summary["autonomy_confidence_summary"].items())
        ),
        "- release_gate: "
        + ", ".join(
            f"{name}={value}"
            for name, value in sorted(summary["release_gate"].items())
        ),
        "",
        "## Per Pass",
        "",
    ]
    for pass_name, bucket in sorted(summary["per_pass"].items()):
        lines.append(
            "- "
            + f"`{pass_name}` attempts={bucket['attempts']} successes={bucket['successes']} "
            + f"reused={bucket['reused']} failures={bucket['failures']} "
            + f"duration_ms={bucket['duration_ms']} retries={bucket['retry_count']}"
        )
    lines.extend(["", "## Runs", ""])
    for item in summary["runs"]:
        lines.append(
            "- "
            + f"`{item['run_id']}` status={item['status']} "
            + f"promotion={item.get('promotion_recommendation')} "
            + f"spec=`{item['spec_path']}` analytics=`{item.get('analytics_summary_path')}`"
        )
    return "\n".join(lines) + "\n"


def _load_promotion_recommendation(artifacts_dir: Path) -> str | None:
    audit_path = artifacts_dir / "post_repair_audit.json"
    if not audit_path.exists():
        return None
    payload = json.loads(audit_path.read_text(encoding="utf-8"))
    value = payload.get("promotion_recommendation")
    return None if value is None else str(value)


def _load_autonomy_confidence(artifacts_dir: Path) -> str | None:
    scorecard_path = artifacts_dir / "quality_scorecard.json"
    if not scorecard_path.exists():
        return None
    payload = json.loads(scorecard_path.read_text(encoding="utf-8"))
    value = payload.get("autonomy_confidence")
    return None if value is None else str(value)


def _load_escalation_code(artifacts_dir: Path) -> str | None:
    audit_path = artifacts_dir / "post_repair_audit.json"
    if not audit_path.exists():
        return None
    payload = json.loads(audit_path.read_text(encoding="utf-8"))
    value = payload.get("escalation_code")
    return None if value is None else str(value)


def _load_quality_snapshot(artifacts_dir: Path) -> dict[str, Any] | None:
    scorecard_path = artifacts_dir / "quality_scorecard.json"
    validation_path = artifacts_dir / "validation_report.json"
    traceability_path = artifacts_dir / "traceability_matrix.json"
    audit_path = artifacts_dir / "post_repair_audit.json"
    validated_plan_path = artifacts_dir / "project_plan.validated.json"
    if not scorecard_path.exists():
        return None
    scorecard = json.loads(scorecard_path.read_text(encoding="utf-8"))
    validation = (
        json.loads(validation_path.read_text(encoding="utf-8"))
        if validation_path.exists()
        else {}
    )
    traceability = (
        json.loads(traceability_path.read_text(encoding="utf-8"))
        if traceability_path.exists()
        else {}
    )
    audit = (
        json.loads(audit_path.read_text(encoding="utf-8"))
        if audit_path.exists()
        else {}
    )
    leaf_issue_count = None
    if validated_plan_path.exists():
        plan = json.loads(validated_plan_path.read_text(encoding="utf-8"))
        leaf_issue_count = sum(
            1
            for issue in plan.get("issues", [])
            if issue.get("kind") in {"task", "review"}
        )
    coverage_findings = audit.get("coverage_findings", [])
    relevant_uncovered_requirement_count = sum(
        1
        for item in coverage_findings
        if item.get("code") == "uncovered_requirements"
    )
    relevant_orphan_issue_count = sum(
        1
        for item in coverage_findings
        if item.get("code") == "orphan_tasks_present"
    )
    return {
        "overall_score": scorecard.get("overall_score"),
        "coverage_ok": bool(scorecard.get("coverage_ok")),
        "granularity_ok": bool(scorecard.get("granularity_ok")),
        "missing_repo_paths_count": int(scorecard.get("missing_repo_paths_count", 0)),
        "blocking_gaps_count": int(scorecard.get("blocking_gaps_count", 0)),
        "duplicate_task_count": int(scorecard.get("duplicate_task_count", 0)),
        "validation_error_count": len(validation.get("errors", [])),
        "validation_warning_count": len(validation.get("warnings", [])),
        "uncovered_requirement_count": (
            relevant_uncovered_requirement_count
            if audit
            else len(traceability.get("uncovered_requirement_ids", []))
        ),
        "orphan_issue_count": (
            relevant_orphan_issue_count
            if audit
            else len(traceability.get("orphan_issue_ids", []))
        ),
        "leaf_issue_count": leaf_issue_count,
    }


def _build_quality_metrics(scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    quality_snapshots = [
        item["quality"]
        for item in scenarios
        if isinstance(item.get("quality"), dict)
    ]
    if not quality_snapshots:
        return {
            "avg_overall_score": None,
            "coverage_ok_rate": 0.0,
            "granularity_ok_rate": 0.0,
            "zero_missing_repo_paths_rate": 0.0,
            "traceability_clear_rate": 0.0,
            "avg_leaf_issue_count": None,
        }

    total = len(quality_snapshots)
    avg_overall_score = sum(
        int(item.get("overall_score") or 0) for item in quality_snapshots
    ) / total
    avg_leaf_issue_count_values = [
        int(item["leaf_issue_count"])
        for item in quality_snapshots
        if item.get("leaf_issue_count") is not None
    ]
    avg_leaf_issue_count = (
        sum(avg_leaf_issue_count_values) / len(avg_leaf_issue_count_values)
        if avg_leaf_issue_count_values
        else None
    )
    return {
        "avg_overall_score": avg_overall_score,
        "coverage_ok_rate": sum(
            1 for item in quality_snapshots if item.get("coverage_ok")
        )
        / total,
        "granularity_ok_rate": sum(
            1 for item in quality_snapshots if item.get("granularity_ok")
        )
        / total,
        "zero_missing_repo_paths_rate": sum(
            1 for item in quality_snapshots if item.get("missing_repo_paths_count", 0) == 0
        )
        / total,
        "traceability_clear_rate": sum(
            1
            for item in quality_snapshots
            if item.get("uncovered_requirement_count", 0) == 0
            and item.get("orphan_issue_count", 0) == 0
        )
        / total,
        "avg_leaf_issue_count": avg_leaf_issue_count,
    }


def _build_release_gate_summary(
    *,
    scenario_count: int,
    successful_runs: int,
    quality_metrics: dict[str, Any],
    promotion_summary: dict[str, int],
) -> dict[str, Any]:
    ready_for_live = int(promotion_summary.get("ready_for_live", 0))
    release_gate_passed = (
        scenario_count > 0
        and successful_runs == scenario_count
        and ready_for_live == scenario_count
        and float(quality_metrics.get("coverage_ok_rate") or 0.0) == 1.0
        and float(quality_metrics.get("granularity_ok_rate") or 0.0) == 1.0
        and float(quality_metrics.get("zero_missing_repo_paths_rate") or 0.0) == 1.0
        and float(quality_metrics.get("traceability_clear_rate") or 0.0) == 1.0
    )
    return {
        "ready_for_live_runs": ready_for_live,
        "release_gate_passed": release_gate_passed,
    }
