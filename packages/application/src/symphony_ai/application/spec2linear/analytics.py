from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from symphony_ai.shared.json import write_json_file

from .run_store import (
    load_llm_calls,
    load_phase_events,
    load_run_record,
    record_artifact,
)


def write_analytics_summary(run_id: str) -> dict[str, Any]:
    record = load_run_record(run_id)
    artifacts_dir = Path(record.artifacts_dir)
    llm_calls = [_decode_row_payloads(item) for item in load_llm_calls(run_id)]
    phase_events = [_decode_row_payloads(item) for item in load_phase_events(run_id)]
    validation_report = (
        _load_optional_json(Path(record.validation_report_path))
        if record.validation_report_path
        else None
    )
    verification = (
        _load_optional_json(Path(record.verification_path))
        if record.verification_path
        else None
    )
    quality_scorecard = _load_optional_json(artifacts_dir / "quality_scorecard.json")
    post_repair_audit = _load_optional_json(artifacts_dir / "post_repair_audit.json")
    repair_report = _load_optional_json(artifacts_dir / "repair.report.json")
    pass_b_response = _load_optional_json(artifacts_dir / "pass_b.response.json")

    llm_by_pass: dict[str, dict[str, Any]] = {}
    total_input_tokens = 0
    total_output_tokens = 0
    for row in llm_calls:
        pass_name = str(row["pass_name"])
        usage = row.get("usage_json") or {}
        input_tokens = int(usage.get("input_tokens", 0) or 0)
        output_tokens = int(usage.get("output_tokens", 0) or 0)
        total_input_tokens += input_tokens
        total_output_tokens += output_tokens
        bucket = llm_by_pass.setdefault(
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
                "error_codes": [],
            },
        )
        bucket["attempts"] += 1
        bucket["duration_ms"] += int(row.get("duration_ms") or 0)
        bucket["payload_bytes"] += int(row.get("payload_bytes") or 0)
        bucket["estimated_input_tokens"] += int(
            row.get("estimated_input_tokens") or 0
        )
        bucket["schema_bytes"] += int(row.get("schema_bytes") or 0)
        bucket["retry_count"] += 1 if int(row.get("attempt") or 1) > 1 else 0
        status = str(row.get("status") or "")
        if status == "success":
            bucket["successes"] += 1
        elif status == "reused":
            bucket["reused"] += 1
        elif status == "failed":
            bucket["failures"] += 1
        error_code = row.get("error_code")
        if error_code:
            bucket["error_codes"].append(str(error_code))

    summary = {
        "run": record.to_payload(),
        "llm": {
            "calls_total": len(llm_calls),
            "successes": sum(1 for item in llm_calls if item.get("status") == "success"),
            "reused": sum(1 for item in llm_calls if item.get("status") == "reused"),
            "failures": sum(1 for item in llm_calls if item.get("status") == "failed"),
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "cost_estimate": {
                "estimated_total_usd": None,
                "pricing_source": None,
                "reason": "pricing_not_configured",
            },
            "per_pass": llm_by_pass,
            "pass_b_subpasses": {
                pass_name: llm_by_pass[pass_name]
                for pass_name in ("pass_b1", "pass_b2", "pass_b3", "pass_b4")
                if pass_name in llm_by_pass
            },
        },
        "validation": validation_report,
        "verification": verification,
        "quality": {
            "scorecard": quality_scorecard,
            "post_repair_audit": post_repair_audit,
            "repair_report": repair_report,
            "promotion_recommendation": (
                None
                if quality_scorecard is None
                else quality_scorecard.get("promotion_recommendation")
            ),
            "autonomy_confidence": (
                None
                if quality_scorecard is None
                else quality_scorecard.get("autonomy_confidence")
            ),
            "escalation_code": (
                None
                if post_repair_audit is None
                else post_repair_audit.get("escalation_code")
            ),
        },
        "phase_events": {
            "count": len(phase_events),
            "failed": [
                {
                    "phase": item.get("phase"),
                    "subphase": item.get("subphase"),
                    "code": item.get("code"),
                    "status": item.get("status"),
                    "error_category": item.get("error_category"),
                }
                for item in phase_events
                if item.get("status") in {"failed", "invalid", "verification-failed"}
            ],
        },
        "artifacts": {
            "manifest_path": record.manifest_path,
            "mapping_path": record.mapping_path,
            "validation_report_path": record.validation_report_path,
            "verification_path": record.verification_path,
        },
        "planning": {
            "pass_b": pass_b_response,
        },
        "failure_reason": _resolve_failure_reason(phase_events, summary_status=record.status),
    }

    summary_json_path = artifacts_dir / "analytics.summary.json"
    summary_md_path = artifacts_dir / "analytics.summary.md"
    write_json_file(summary_json_path, summary)
    summary_md_path.write_text(_render_summary_markdown(summary), encoding="utf-8")
    record_artifact(run_id, "analytics.summary", summary_json_path)
    record_artifact(run_id, "analytics.summary.md", summary_md_path)
    return summary


def _decode_row_payloads(row: dict[str, Any]) -> dict[str, Any]:
    decoded = dict(row)
    for key in ("usage_json", "profile_json", "payload_json"):
        value = decoded.get(key)
        if isinstance(value, str) and value:
            try:
                decoded[key] = json.loads(value)
            except json.JSONDecodeError:
                decoded[key] = {}
    return decoded


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_failure_reason(
    phase_events: list[dict[str, Any]],
    *,
    summary_status: str,
) -> dict[str, Any] | None:
    for event in reversed(phase_events):
        if event.get("status") not in {"failed", "invalid", "verification-failed"}:
            continue
        return {
            "status": summary_status,
            "phase": event.get("phase"),
            "subphase": event.get("subphase"),
            "code": event.get("code"),
            "error_category": event.get("error_category"),
            "message": event.get("message"),
        }
    return None


def _render_summary_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Run Analytics Summary",
        "",
        f"- run_id: `{summary['run']['run_id']}`",
        f"- status: `{summary['run']['status']}`",
        f"- last_phase: `{summary['run']['last_phase']}`",
        f"- llm calls: `{summary['llm']['calls_total']}`",
        f"- reused calls: `{summary['llm']['reused']}`",
        f"- failed calls: `{summary['llm']['failures']}`",
        f"- input tokens: `{summary['llm']['total_input_tokens']}`",
        f"- output tokens: `{summary['llm']['total_output_tokens']}`",
        f"- promotion_recommendation: `{summary['quality']['promotion_recommendation']}`",
        f"- autonomy_confidence: `{summary['quality']['autonomy_confidence']}`",
        f"- escalation_code: `{summary['quality']['escalation_code']}`",
        "",
        "## Per Pass",
        "",
    ]
    for pass_name, bucket in sorted(summary["llm"]["per_pass"].items()):
        lines.append(
            "- "
            + f"`{pass_name}` attempts={bucket['attempts']} successes={bucket['successes']} "
            + f"reused={bucket['reused']} failures={bucket['failures']} "
            + f"duration_ms={bucket['duration_ms']} payload_bytes={bucket['payload_bytes']}"
        )
    failure_reason = summary.get("failure_reason")
    if failure_reason is not None:
        lines.extend(
            [
                "",
                "## Failure",
                "",
                f"- phase: `{failure_reason.get('phase')}`",
                f"- subphase: `{failure_reason.get('subphase')}`",
                f"- code: `{failure_reason.get('code')}`",
                f"- error_category: `{failure_reason.get('error_category')}`",
            ]
        )
    return "\n".join(lines) + "\n"
