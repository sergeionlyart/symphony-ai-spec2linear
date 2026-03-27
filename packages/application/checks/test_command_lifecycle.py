from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from symphony_ai.application.spec2linear import (
    apply_service,
    resume_service,
    verify_service,
)
from symphony_ai.application.spec2linear.run_store import load_run_record, update_run_record
from symphony_ai.contracts.spec2linear.manifest import LinearMappingEntity, LinearMappingV1
from symphony_ai.spec2linear.cli import main
from symphony_ai.shared.errors import PartialApplyError


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CONTROL_SPEC_PATH = (
    REPOSITORY_ROOT
    / "docs"
    / "reference/spec2linear"
    / "short-link-service.benchmark.md"
)


def test_apply_command_writes_mapping_manifest_and_verification(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 0
    assert payload["command"] == "apply"
    assert payload["status"] == "ok"
    assert payload["details"]["mapping_mode"] == "linear"
    assert payload["details"]["verification"]["verification"]["is_valid"] is True
    assert (artifacts_dir / "linear_mapping.json").exists()
    assert (artifacts_dir / "manifest.json").exists()
    assert (artifacts_dir / "verification.json").exists()
    assert (artifacts_dir / "apply.disposable_approval.json").exists()
    assert (artifacts_dir / "apply.run_approval.json").exists()


def test_resume_command_completes_plan_run(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    exit_code = main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])

    assert exit_code == 0

    run_approval_path = _write_run_approval(
        Path(plan_payload["details"]["artifacts_dir"]),
        run_id=run_id,
    )
    main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    _read_payload(capsys)

    resume_exit_code = main(["resume", run_id])
    resume_payload = _read_payload(capsys)
    artifacts_dir = Path(resume_payload["details"]["run"]["artifacts_dir"])

    assert resume_exit_code == 0
    assert resume_payload["command"] == "resume"
    assert resume_payload["status"] == "ok"
    assert resume_payload["details"]["run"]["status"] == "verified"
    assert len(resume_payload["details"]["steps"]) >= 2
    assert (artifacts_dir / "linear_mapping.json").exists()
    assert (artifacts_dir / "manifest.json").exists()
    assert (artifacts_dir / "verification.json").exists()
    assert (artifacts_dir / "resume.phase.json").exists()


def test_validate_and_verify_commands_use_run_store(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])

    validate_exit_code = main(["validate", run_id])
    validate_payload = _read_payload(capsys)

    assert validate_exit_code == 0
    assert validate_payload["command"] == "validate"
    assert validate_payload["details"]["validation_report"]["is_valid"] is True

    run_approval_path = _write_run_approval(
        Path(plan_payload["details"]["artifacts_dir"]),
        run_id=run_id,
    )
    main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
            "--skip-verify",
        ]
    )
    _read_payload(capsys)

    verify_exit_code = main(["verify", run_id])
    verify_payload = _read_payload(capsys)

    assert verify_exit_code == 0
    assert verify_payload["command"] == "verify"
    assert verify_payload["status"] == "ok"
    assert verify_payload["details"]["verification"]["is_valid"] is True


def test_verify_blocks_when_linear_mapping_checksum_is_tampered(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
            "--skip-verify",
        ]
    )
    _read_payload(capsys)

    mapping_path = artifacts_dir / "linear_mapping.json"
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    mapping["entities"][0]["linear_id"] = "tampered-project"
    mapping_path.write_text(json.dumps(mapping), encoding="utf-8")

    verify_exit_code = main(["verify", run_id])
    verify_payload = _read_payload(capsys)

    assert verify_exit_code == 65
    assert verify_payload["error"]["category"] == "validation"
    assert "linear_mapping checksum mismatch" in verify_payload["error"]["message"]


def test_resume_stops_when_validation_is_invalid(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])

    project_plan = json.loads(
        (artifacts_dir / "project_plan.validated.json").read_text(encoding="utf-8")
    )
    project_plan["project"]["description_md"] = "broken"
    (artifacts_dir / "project_plan.validated.json").write_text(
        json.dumps(project_plan),
        encoding="utf-8",
    )

    validate_exit_code = main(["validate", run_id])
    validate_payload = _read_payload(capsys)

    assert validate_exit_code == 0
    assert validate_payload["details"]["validation_report"]["is_valid"] is False

    resume_exit_code = main(["resume", run_id])
    resume_payload = _read_payload(capsys)

    assert resume_exit_code == 0
    assert resume_payload["details"]["run"]["status"] == "invalid"
    assert "stopped because validation is invalid" in resume_payload["details"]["message"]
    assert not (artifacts_dir / "linear_mapping.json").exists()


def test_apply_fails_when_validated_artifact_is_invalid(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])

    project_plan = json.loads(
        (artifacts_dir / "project_plan.validated.json").read_text(encoding="utf-8")
    )
    project_plan["project"]["description_md"] = "broken"
    (artifacts_dir / "project_plan.validated.json").write_text(
        json.dumps(project_plan),
        encoding="utf-8",
    )

    apply_exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(_write_run_approval(artifacts_dir, run_id=run_id)),
            "--live",
        ]
    )
    apply_payload = _read_payload(capsys)

    assert apply_exit_code == 65
    assert apply_payload["status"] == "error"
    assert apply_payload["error"]["category"] == "validation"
    assert not (artifacts_dir / "linear_mapping.json").exists()


def test_resume_recovers_after_partial_apply_without_duplicate_project(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    fake_provisioner = _CrashOnceProvisioner()
    _configure_env(monkeypatch, tmp_path, provisioner=fake_provisioner)

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
            "--skip-verify",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 71
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "linear"

    runtime_home = Path(tmp_path / ".runtime")
    locator_path = runtime_home / "locator.sqlite"
    assert locator_path.exists()

    resume_exit_code = main(["resume", run_id, "--reapply-missing"])
    resume_payload = _read_payload(capsys)

    assert resume_exit_code == 0
    assert resume_payload["details"]["run"]["status"] == "verified"
    assert fake_provisioner.project_create_calls == 1
    checkpoint = json.loads((artifacts_dir / "apply.checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["phase_name"] in {"apply.relations", "apply.issues", "apply.milestones", "apply.project"}
    mapping = json.loads((artifacts_dir / "linear_mapping.json").read_text(encoding="utf-8"))
    project_entities = [
        entity for entity in mapping["entities"] if entity["entity_type"] == "project"
    ]
    assert len(project_entities) == 1


def test_apply_writes_structured_events_jsonl(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    _read_payload(capsys)
    events = [
        json.loads(line)
        for line in (artifacts_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert exit_code == 0
    assert events
    required_keys = {
        "timestamp",
        "run_id",
        "import_key",
        "phase",
        "event",
        "level",
        "duration_ms",
        "entity_type",
        "entity_temp_id",
        "linear_id",
        "error_code",
        "message",
    }
    assert required_keys.issubset(events[0])
    assert any(event["phase"] == "apply" for event in events)
    assert any(event["phase"] == "verify" for event in events)


def test_resume_builds_reapply_scope_from_missing_and_mismatched_entities(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])

    project_plan = json.loads(
        (artifacts_dir / "project_plan.validated.json").read_text(encoding="utf-8")
    )
    issue_ids = [issue["temp_id"] for issue in project_plan["issues"]]
    relation_ids = sorted(
        f"{dependency}->{issue['temp_id']}"
        for issue in project_plan["issues"]
        if issue["kind"] in {"task", "review"}
        for dependency in issue.get("dependencies", [])
    )
    mapping_path = artifacts_dir / "linear_mapping.json"
    mapping_payload = {
        "run_id": run_id,
        "import_key": str(plan_payload["details"]["import_key"]),
        "project_slug": str(project_plan["symphony"]["project_slug"]),
        "entities": [
            {
                "entity_type": "project",
                "temp_id": str(project_plan["symphony"]["project_slug"]),
                "linear_id": "project-1",
                "payload_sha256": "sha-project",
                "phase_name": "apply.project",
            },
            *[
                {
                    "entity_type": "issue",
                    "temp_id": temp_id,
                    "linear_id": f"issue-{index}",
                    "payload_sha256": f"sha-issue-{index}",
                    "phase_name": "apply.issues",
                }
                for index, temp_id in enumerate(issue_ids[:-1], start=1)
            ],
        ],
    }
    mapping_path.write_text(json.dumps(mapping_payload), encoding="utf-8")
    verification_path = artifacts_dir / "verification.json"
    verification_path.write_text(
        json.dumps(
            {
                "is_valid": False,
                "diffs": [
                    {
                        "target": f"issue:{issue_ids[0]}",
                        "field": "payload",
                        "severity": "error",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    update_run_record(
        run_id,
        status="verification-failed",
        last_phase="verify",
        mapping_path=str(mapping_path),
        verification_path=str(verification_path),
    )

    scope = resume_service._build_reapply_scope(load_run_record(run_id))  # noqa: SLF001

    assert scope is not None
    assert issue_ids[0] in scope["issue_temp_ids"]
    assert issue_ids[-1] in scope["issue_temp_ids"]
    assert scope["relation_temp_ids"] == set(relation_ids)
    assert scope["skip_unchanged_project"] is True
    assert scope["missing_milestone_ids"]
    assert scope["skip_unchanged_milestones"] is False


def test_live_apply_requires_disposable_team_allowlist(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path, include_disposable_team_keys=False)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 78
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "config"


def test_live_apply_requires_disposable_team_approval(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path, include_disposable_team_approval=False)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 78
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "config"


def test_live_apply_requires_run_approval(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 64
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "input"


def test_live_apply_requires_existing_run_id(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 64
    assert payload["error"]["code"] == "input_error"


def test_preflight_live_writes_evidence_without_linear_mapping(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 0
    assert payload["details"]["preflight"]["team_key"] == "CORE"
    assert (artifacts_dir / "preflight.live.json").exists()
    assert (artifacts_dir / "preflight.run_approval.json").exists()
    assert not (artifacts_dir / "linear_mapping.json").exists()


def test_preflight_live_still_requires_backlog_state(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        apply_service,
        "_build_linear_client",
        lambda config: _FakeLinearClient(include_backlog=False),
    )
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 64
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "input"
    assert "Backlog" in payload["error"]["message"]


def test_validate_allows_missing_repo_paths_but_preflight_blocks_live_promotion(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    _remove_agent_repo_paths(artifacts_dir)

    validate_exit_code = main(["validate", run_id])
    validate_payload = _read_payload(capsys)

    assert validate_exit_code == 0
    assert validate_payload["details"]["validation_report"]["is_valid"] is True
    warning_codes = {
        item["code"] for item in validate_payload["details"]["validation_report"]["warnings"]
    }
    assert "missing_repo_paths" in warning_codes

    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)
    preflight_exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    preflight_payload = _read_payload(capsys)

    assert preflight_exit_code == 65
    assert preflight_payload["status"] == "error"
    assert preflight_payload["error"]["category"] == "validation"
    assert "Missing repo_paths" in preflight_payload["error"]["message"]
    assert not (artifacts_dir / "preflight.live.json").exists()


def test_preflight_live_blocks_when_post_repair_audit_is_blocked(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    _write_post_repair_audit(artifacts_dir, promotion_recommendation="blocked")
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 65
    assert payload["error"]["category"] == "validation"
    assert "post-repair audit" in payload["error"]["message"]
    phase_decision = json.loads(
        (artifacts_dir / "phase_decision.json").read_text(encoding="utf-8")
    )
    assert phase_decision["reason_code"] == "coverage_blocker"
    assert phase_decision["decision"] == "escalate"


def test_preflight_live_blocks_on_planning_context_checksum_mismatch(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    planning_context_path = artifacts_dir / "planning_context.json"
    planning_context = json.loads(planning_context_path.read_text(encoding="utf-8"))
    planning_context["service"]["summary"] = "tampered planning context"
    planning_context_path.write_text(
        json.dumps(planning_context),
        encoding="utf-8",
    )
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 65
    assert payload["error"]["category"] == "validation"
    assert "planning_context checksum mismatch" in payload["error"]["message"]


def test_preflight_live_requires_override_for_needs_review(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    _write_post_repair_audit(artifacts_dir, promotion_recommendation="needs_review")
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 65
    assert payload["error"]["category"] == "validation"
    assert "allow_needs_review_live=true" in payload["error"]["message"]
    phase_decision = json.loads(
        (artifacts_dir / "phase_decision.json").read_text(encoding="utf-8")
    )
    assert phase_decision["reason_code"] == "needs_review_override_required"
    assert phase_decision["decision"] == "escalate"

    run_approval_with_override = _write_run_approval(
        artifacts_dir,
        run_id=run_id,
        allow_needs_review_live=True,
    )
    success_exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_with_override),
        ]
    )
    success_payload = _read_payload(capsys)

    assert success_exit_code == 0
    assert (
        success_payload["details"]["preflight"]["run_approval"][
            "allow_needs_review_live"
        ]
        is True
    )


def test_preflight_live_allows_system_approval_in_autonomous_mode(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(
        tmp_path,
        autonomy_mode="autonomous",
        autonomous_team_keys=["CORE"],
    )
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])

    exit_code = main(["preflight-live", run_id])
    payload = _read_payload(capsys)

    assert exit_code == 0
    assert payload["details"]["preflight"]["approval_kind"] == "system"
    assert payload["details"]["preflight"]["run_approval"] is None
    assert payload["details"]["preflight"]["system_approval"]["team_key"] == "CORE"
    assert (artifacts_dir / "system_approval.json").exists()
    assert not (artifacts_dir / "preflight.run_approval.json").exists()


def test_preflight_live_blocks_autonomous_team_outside_allowlist(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(
        tmp_path,
        autonomy_mode="autonomous",
        autonomous_team_keys=["TES"],
    )
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])

    exit_code = main(["preflight-live", run_id])
    payload = _read_payload(capsys)

    assert exit_code == 65
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "validation"
    assert "autonomy.autonomous_team_keys" in payload["error"]["message"]


def test_preflight_live_can_remediate_missing_states_in_assisted_disposable_mode(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(
        tmp_path,
        autonomy_mode="assisted",
        allow_safe_preflight_remediation=True,
    )
    state = _MutableWorkspaceState()
    provisioner = _RemediatingProvisioner(state)
    _configure_env(monkeypatch, tmp_path)
    monkeypatch.setattr(
        apply_service,
        "_build_linear_client",
        lambda config: _RemediatingLinearClient(state),
    )
    monkeypatch.setattr(
        apply_service,
        "_build_linear_provisioner",
        lambda config, allow_state_create=True: provisioner,
    )

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 0
    assert provisioner.setup_calls
    assert payload["details"]["preflight"]["missing_states"] == []
    assert payload["details"]["preflight"]["safe_preflight_remediation"] is not None
    assert "Backlog" in payload["details"]["preflight"]["safe_preflight_remediation"]["state_names"]


def test_verify_auto_reapply_recovers_recoverable_diffs_in_assisted_mode(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(
        tmp_path,
        autonomy_mode="assisted",
        verify_reapply_max_cycles=1,
    )
    provisioner = _TrackingProvisioner()
    verifier = _RecoveringLinearVerifier()
    _configure_env(monkeypatch, tmp_path, provisioner=provisioner)
    monkeypatch.setattr(
        verify_service,
        "_build_linear_verifier",
        lambda config: verifier,
    )
    monkeypatch.setattr(
        apply_service,
        "_build_linear_verifier",
        lambda config: verifier,
    )

    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    apply_exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
            "--skip-verify",
        ]
    )
    _read_payload(capsys)

    verify_exit_code = main(["verify", run_id])
    verify_payload = _read_payload(capsys)

    assert apply_exit_code == 0
    assert verify_exit_code == 0
    assert verify_payload["details"]["verification"]["is_valid"] is True
    assert verifier.calls == 2
    assert len(provisioner.calls) == 2
    assert provisioner.calls[1]["issue_temp_ids"]
    assert (artifacts_dir / "recovery.report.json").exists()


def test_live_apply_blocks_missing_repo_paths_before_linear_write(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = _write_config(tmp_path)
    _configure_env(monkeypatch, tmp_path)
    main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    plan_payload = _read_payload(capsys)
    run_id = str(plan_payload["details"]["run_id"])
    artifacts_dir = Path(plan_payload["details"]["artifacts_dir"])
    _remove_agent_repo_paths(artifacts_dir)
    run_approval_path = _write_run_approval(artifacts_dir, run_id=run_id)

    exit_code = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            str(config_path),
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    payload = _read_payload(capsys)

    assert exit_code == 65
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "validation"
    assert "Missing repo_paths" in payload["error"]["message"]
    assert not (artifacts_dir / "linear_mapping.json").exists()


def _write_config(
    tmp_path: Path,
    *,
    include_disposable_team_keys: bool = True,
    include_disposable_team_approval: bool = True,
    autonomy_mode: str | None = None,
    autonomous_team_keys: list[str] | None = None,
    allow_safe_preflight_remediation: bool = False,
    verify_reapply_max_cycles: int | None = None,
) -> Path:
    config_path = tmp_path / "config.yaml"
    approval_path = tmp_path / "disposable-team-approval.yaml"
    if include_disposable_team_approval:
        approval_path.write_text(
            "\n".join(
                [
                    "team_key: CORE",
                    "workspace_name: Disposable Workspace",
                    "approved_at: 2026-03-20T15:00:00Z",
                    "approval_source: qa-operator",
                    "safe_disposable_confirmed: true",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
    linear_lines = [
        "linear:",
        "  team_key: CORE",
        "  active_issue_states: [Todo, In Progress]",
        "  handoff_state: Human Review",
    ]
    if include_disposable_team_keys:
        linear_lines.append("  disposable_team_keys: [CORE]")
    if include_disposable_team_approval:
        linear_lines.append(f"  disposable_team_approval_path: {approval_path}")
    lines = [
        "openai:",
        "  model: gpt-5.4",
        "  reasoning_effort: high",
        *linear_lines,
        "storage:",
        f"  runs_root: {tmp_path / 'runs'}",
        f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
        "import:",
        "  dry_run_default: false",
        "  max_milestones: 8",
        "  max_issues: 80",
        "pipeline:",
        "  backend: fixtures",
        "  fixtures_root: packages/application/fixtures/llm",
    ]
    if (
        autonomy_mode is not None
        or autonomous_team_keys is not None
        or allow_safe_preflight_remediation
        or verify_reapply_max_cycles is not None
    ):
        lines.extend(
            [
                "autonomy:",
                f"  mode: {autonomy_mode or 'manual'}",
                "  autonomous_team_keys: "
                + str(autonomous_team_keys or []).replace("'", ""),
                "  allow_safe_preflight_remediation: "
                + ("true" if allow_safe_preflight_remediation else "false"),
            ]
        )
        if verify_reapply_max_cycles is not None:
            lines.append(
                f"  verify_reapply_max_cycles: {int(verify_reapply_max_cycles)}"
            )
    config_path.write_text("\n".join(lines), encoding="utf-8")
    return config_path


def _write_run_approval(
    artifacts_dir: Path,
    *,
    run_id: str,
    allow_needs_review_live: bool = False,
) -> Path:
    validated_plan_path = artifacts_dir / "project_plan.validated.json"
    approval_path = artifacts_dir / "run-approval.yaml"
    run_summary = json.loads((artifacts_dir / "run_summary.json").read_text(encoding="utf-8"))
    lines = [
        f"run_id: {run_id}",
        f"spec_sha256: {run_summary['run']['spec_sha256']}",
        "approver: qa-operator",
        "approved_at: 2026-03-20T16:00:00Z",
        "approval_source: smoke-review",
        (
            "validated_plan_sha256: "
            + sha256(validated_plan_path.read_bytes()).hexdigest()
        ),
    ]
    if allow_needs_review_live:
        lines.append("allow_needs_review_live: true")
    approval_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return approval_path


def _write_post_repair_audit(
    artifacts_dir: Path,
    *,
    promotion_recommendation: str,
    escalation_code: str | None = "coverage_blocker",
) -> None:
    audit_path = artifacts_dir / "post_repair_audit.json"
    payload = json.loads(audit_path.read_text(encoding="utf-8"))
    payload["promotion_recommendation"] = promotion_recommendation
    payload["escalation_code"] = escalation_code
    payload["quality_scorecard"]["promotion_recommendation"] = promotion_recommendation
    payload["quality_scorecard"]["escalation_code"] = escalation_code
    audit_path.write_text(json.dumps(payload), encoding="utf-8")
    checksum_path = artifacts_dir / "artifact_checksums.json"
    checksums = json.loads(checksum_path.read_text(encoding="utf-8"))
    for item in checksums["checksums"]:
        if item["artifact_name"] == "post_repair_audit":
            item["sha256"] = sha256(audit_path.read_bytes()).hexdigest()
            break
    checksum_path.write_text(json.dumps(checksums), encoding="utf-8")


def _remove_agent_repo_paths(artifacts_dir: Path) -> None:
    validated_plan_path = artifacts_dir / "project_plan.validated.json"
    project_plan = json.loads(validated_plan_path.read_text(encoding="utf-8"))
    for issue in project_plan["issues"]:
        if issue["kind"] in {"task", "review"} and issue["agent_executable"]:
            issue["repo_paths"] = []
            break
    validated_plan_path.write_text(
        json.dumps(project_plan),
        encoding="utf-8",
    )
    checksum_path = artifacts_dir / "artifact_checksums.json"
    checksums = json.loads(checksum_path.read_text(encoding="utf-8"))
    for item in checksums["checksums"]:
        if item["artifact_name"] == "project_plan_validated":
            item["sha256"] = sha256(validated_plan_path.read_bytes()).hexdigest()
            break
    checksum_path.write_text(json.dumps(checksums), encoding="utf-8")


def _configure_env(monkeypatch, tmp_path: Path, *, provisioner=None) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")
    monkeypatch.setenv("SPEC2LINEAR_RUNTIME_HOME", str(tmp_path / ".runtime"))
    monkeypatch.setattr(
        apply_service,
        "_build_linear_provisioner",
        lambda config, allow_state_create=True: provisioner or _FakeLinearProvisioner(),
    )
    monkeypatch.setattr(
        apply_service,
        "_build_linear_client",
        lambda config: _FakeLinearClient(),
    )
    monkeypatch.setattr(
        verify_service,
        "_build_linear_verifier",
        lambda config: _FakeLinearVerifier(),
    )
    monkeypatch.setattr(
        apply_service,
        "_build_linear_verifier",
        lambda config: _FakeLinearVerifier(),
    )


def _read_payload(capsys) -> dict[str, object]:
    return json.loads(capsys.readouterr().out)


class _FakeLinearProvisioner:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def apply(
        self,
        project_plan,
        existing_mapping=None,
        *,
        on_progress=None,
        issue_temp_ids=None,
        relation_temp_ids=None,
        skip_unchanged_project=False,
        skip_unchanged_milestones=False,
    ) -> LinearMappingV1:
        self.calls.append(
            {
                "issue_temp_ids": None if issue_temp_ids is None else set(issue_temp_ids),
                "relation_temp_ids": (
                    None if relation_temp_ids is None else set(relation_temp_ids)
                ),
                "skip_unchanged_project": skip_unchanged_project,
                "skip_unchanged_milestones": skip_unchanged_milestones,
            }
        )
        _ = existing_mapping
        _ = (
            issue_temp_ids,
            relation_temp_ids,
            skip_unchanged_project,
            skip_unchanged_milestones,
        )
        relation_entities = [
            LinearMappingEntity(
                entity_type="relation",
                temp_id=f"{dependency}->{issue.temp_id}",
                linear_id=f"relation-{dependency.lower()}-{issue.temp_id.lower()}",
                payload_sha256=f"sha-{dependency.lower()}-{issue.temp_id.lower()}",
                phase_name="apply.relations",
            )
            for issue in project_plan.issues
            if issue.kind in {"task", "review"}
            for dependency in issue.dependencies
        ]
        mapping = LinearMappingV1(
            run_id=project_plan.run_id,
            import_key=project_plan.import_key,
            project_slug=project_plan.symphony.project_slug,
            entities=[
                LinearMappingEntity(
                    entity_type="project",
                    temp_id=project_plan.symphony.project_slug or "short-link-service",
                    linear_id="linear-project-1",
                    payload_sha256="sha-project",
                    phase_name="apply.project",
                ),
                *[
                    LinearMappingEntity(
                        entity_type="milestone",
                        temp_id=milestone.temp_id,
                        linear_id=f"linear-milestone-{index}",
                        payload_sha256=f"sha-milestone-{index}",
                        phase_name="apply.milestones",
                    )
                    for index, milestone in enumerate(project_plan.milestones, start=1)
                ],
                *[
                    LinearMappingEntity(
                        entity_type="issue",
                        temp_id=issue.temp_id,
                        linear_id=f"linear-issue-{index}",
                        payload_sha256=f"sha-issue-{index}",
                        phase_name="apply.issues",
                    )
                    for index, issue in enumerate(project_plan.issues, start=1)
                ],
                *relation_entities,
            ],
        )
        if on_progress is not None:
            for entity in mapping.entities:
                on_progress(
                    _Progress(
                        event="created",
                        phase_name=entity.phase_name,
                        entity=entity,
                        project_linear_id="linear-project-1",
                        project_slug=mapping.project_slug,
                    ),
                    mapping,
                )
        return mapping

    def get_client_stats(self) -> dict[str, object]:
        return {"execute_calls": 0, "transport_attempts": 0}


class _FakeLinearClient:
    def __init__(self, *, include_backlog: bool = True) -> None:
        self._include_backlog = include_backlog

    def execute(self, query: str, variables=None) -> dict[str, object]:
        _ = variables
        assert "WorkspaceSnapshot" in query
        states = [
            {
                "id": "state-todo",
                "name": "Todo",
                "type": "unstarted",
                "color": "#222222",
            },
            {
                "id": "state-progress",
                "name": "In Progress",
                "type": "started",
                "color": "#333333",
            },
            {
                "id": "state-review",
                "name": "Human Review",
                "type": "started",
                "color": "#444444",
            },
            {
                "id": "state-done",
                "name": "Done",
                "type": "completed",
                "color": "#555555",
            },
            {
                "id": "state-canceled",
                "name": "Canceled",
                "type": "canceled",
                "color": "#666666",
            },
            {
                "id": "state-spec-required",
                "name": "Spec Required",
                "type": "backlog",
                "color": "#777777",
            },
        ]
        if self._include_backlog:
            states.insert(
                0,
                {
                    "id": "state-backlog",
                    "name": "Backlog",
                    "type": "backlog",
                    "color": "#111111",
                },
            )
        return {
            "teams": {
                "nodes": [
                    {
                        "id": "team-core",
                        "key": "CORE",
                        "name": "Core",
                        "states": {
                            "nodes": states
                        },
                    }
                ]
            },
            "projectStatuses": {
                "nodes": [
                    {
                        "id": "status-planned",
                        "name": "Planned",
                        "type": "planned",
                    }
                ]
            },
        }


class _FakeLinearVerifier:
    def __init__(self) -> None:
        self.calls = 0

    def verify_plan(self, project_plan, mapping) -> dict[str, object]:
        self.calls += 1
        return {
            "is_valid": True,
            "checks": [
                {"code": "project", "passed": True},
                {"code": "issues", "passed": True},
            ],
            "findings": [],
            "project": {
                "linear_id": next(
                    entity.linear_id
                    for entity in mapping.entities
                    if entity.entity_type == "project"
                ),
                "url": "https://linear.app/example/project/spec2linear",
                "name": project_plan.project.title,
            },
        }

    def audit_managed_drift(self, project_plan, mapping) -> dict[str, object]:
        _ = (project_plan, mapping)
        return {
            "is_valid": True,
            "checks": [],
            "findings": [],
            "ownership_policy": {},
        }

    def get_client_stats(self) -> dict[str, object]:
        return {"execute_calls": 0, "transport_attempts": 0}


class _Progress:
    def __init__(
        self,
        *,
        event: str,
        phase_name: str,
        entity: LinearMappingEntity,
        project_linear_id: str | None,
        project_slug: str | None,
    ) -> None:
        self.event = event
        self.phase_name = phase_name
        self.entity = entity
        self.project_linear_id = project_linear_id
        self.project_slug = project_slug


class _CrashOnceProvisioner:
    def __init__(self) -> None:
        self._crashed = False
        self.project_create_calls = 0

    def apply(
        self,
        project_plan,
        existing_mapping=None,
        *,
        on_progress=None,
        issue_temp_ids=None,
        relation_temp_ids=None,
        skip_unchanged_project=False,
        skip_unchanged_milestones=False,
    ) -> LinearMappingV1:
        _ = (
            issue_temp_ids,
            relation_temp_ids,
            skip_unchanged_project,
            skip_unchanged_milestones,
        )
        entities = list(existing_mapping.entities) if existing_mapping is not None else []
        if not any(entity.entity_type == "project" for entity in entities):
            self.project_create_calls += 1
            project_entity = LinearMappingEntity(
                entity_type="project",
                temp_id=project_plan.symphony.project_slug or "short-link-service",
                linear_id="linear-project-1",
                payload_sha256="sha-project",
                phase_name="apply.project",
            )
            entities.append(project_entity)
            if on_progress is not None:
                on_progress(
                    _Progress(
                        event="created",
                        phase_name="apply.project",
                        entity=project_entity,
                        project_linear_id="linear-project-1",
                        project_slug=project_plan.symphony.project_slug,
                    ),
                    LinearMappingV1(
                        run_id=project_plan.run_id,
                        import_key=project_plan.import_key,
                        project_slug=project_plan.symphony.project_slug,
                        entities=list(entities),
                    ),
                )
        if not any(entity.entity_type == "milestone" for entity in entities):
            for index, milestone in enumerate(project_plan.milestones, start=1):
                milestone_entity = LinearMappingEntity(
                    entity_type="milestone",
                    temp_id=milestone.temp_id,
                    linear_id=f"linear-milestone-{index}",
                    payload_sha256=f"sha-milestone-{index}",
                    phase_name="apply.milestones",
                )
                entities.append(milestone_entity)
                if on_progress is not None:
                    on_progress(
                        _Progress(
                            event="created",
                            phase_name="apply.milestones",
                            entity=milestone_entity,
                            project_linear_id="linear-project-1",
                            project_slug=project_plan.symphony.project_slug,
                        ),
                        LinearMappingV1(
                            run_id=project_plan.run_id,
                            import_key=project_plan.import_key,
                            project_slug=project_plan.symphony.project_slug,
                            entities=list(entities),
                        ),
                    )
        if not self._crashed:
            self._crashed = True
            raise PartialApplyError("simulated apply crash")
        issue_entities = [
            entity for entity in entities if entity.entity_type == "issue"
        ]
        if not issue_entities:
            for index, issue in enumerate(project_plan.issues, start=1):
                issue_entity = LinearMappingEntity(
                    entity_type="issue",
                    temp_id=issue.temp_id,
                    linear_id=f"linear-issue-{index}",
                    payload_sha256=f"sha-issue-{index}",
                    phase_name="apply.issues",
                )
                entities.append(issue_entity)
                if on_progress is not None:
                    on_progress(
                        _Progress(
                            event="adopted",
                            phase_name="apply.issues",
                            entity=issue_entity,
                            project_linear_id="linear-project-1",
                            project_slug=project_plan.symphony.project_slug,
                        ),
                        LinearMappingV1(
                            run_id=project_plan.run_id,
                            import_key=project_plan.import_key,
                            project_slug=project_plan.symphony.project_slug,
                            entities=list(entities),
                        ),
                    )
        for issue in project_plan.issues:
            if issue.kind not in {"task", "review"}:
                continue
            for dependency in issue.dependencies:
                temp_id = f"{dependency}->{issue.temp_id}"
                if any(
                    entity.entity_type == "relation" and entity.temp_id == temp_id
                    for entity in entities
                ):
                    continue
                relation_entity = LinearMappingEntity(
                    entity_type="relation",
                    temp_id=temp_id,
                    linear_id=f"relation-{dependency.lower()}-{issue.temp_id.lower()}",
                    payload_sha256=f"sha-{dependency.lower()}-{issue.temp_id.lower()}",
                    phase_name="apply.relations",
                )
                entities.append(relation_entity)
                if on_progress is not None:
                    on_progress(
                        _Progress(
                            event="created",
                            phase_name="apply.relations",
                            entity=relation_entity,
                            project_linear_id="linear-project-1",
                            project_slug=project_plan.symphony.project_slug,
                        ),
                        LinearMappingV1(
                            run_id=project_plan.run_id,
                            import_key=project_plan.import_key,
                            project_slug=project_plan.symphony.project_slug,
                            entities=list(entities),
                        ),
                    )
        return LinearMappingV1(
            run_id=project_plan.run_id,
            import_key=project_plan.import_key,
            project_slug=project_plan.symphony.project_slug,
            entities=list(entities),
        )

    def get_client_stats(self) -> dict[str, object]:
        return {"execute_calls": 0, "transport_attempts": 0}


class _MutableWorkspaceState:
    def __init__(self) -> None:
        self.remediated = False


class _RemediatingLinearClient(_FakeLinearClient):
    def __init__(self, state: _MutableWorkspaceState) -> None:
        super().__init__(include_backlog=state.remediated)
        self._state = state

    def execute(self, query: str, variables=None) -> dict[str, object]:
        self._include_backlog = self._state.remediated
        return super().execute(query, variables=variables)


class _RemediatingProvisioner(_FakeLinearProvisioner):
    def __init__(self, state: _MutableWorkspaceState) -> None:
        super().__init__()
        self._state = state
        self.setup_calls: list[dict[str, object]] = []

    def ensure_workspace_setup(
        self,
        *,
        team: dict[str, object],
        state_names: set[str],
        label_names: set[str],
    ) -> dict[str, object]:
        self.setup_calls.append(
            {
                "team": team,
                "state_names": set(state_names),
                "label_names": set(label_names),
            }
        )
        self._state.remediated = True
        return {
            "state_names": sorted(state_names),
            "label_names": sorted(label_names),
        }


class _TrackingProvisioner(_FakeLinearProvisioner):
    pass


class _RecoveringLinearVerifier(_FakeLinearVerifier):
    def verify_plan(self, project_plan, mapping) -> dict[str, object]:
        self.calls += 1
        if self.calls == 1:
            issue_id = next(
                entity.temp_id for entity in mapping.entities if entity.entity_type == "issue"
            )
            return {
                "is_valid": False,
                "checks": [{"code": "issues", "passed": False}],
                "diffs": [
                    {
                        "target": f"issue:{issue_id}",
                        "field": "payload",
                        "severity": "error",
                    }
                ],
                "findings": [],
            }
        return {
            "is_valid": True,
            "checks": [
                {"code": "project", "passed": True},
                {"code": "issues", "passed": True},
            ],
            "findings": [],
            "project": {
                "linear_id": next(
                    entity.linear_id
                    for entity in mapping.entities
                    if entity.entity_type == "project"
                ),
                "url": "https://linear.app/example/project/spec2linear",
                "name": project_plan.project.title,
            },
        }
