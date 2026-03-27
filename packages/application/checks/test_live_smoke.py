from __future__ import annotations

import json
import os
from pathlib import Path
from hashlib import sha256

import pytest

from symphony_ai.spec2linear.cli import main


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CONTROL_SPEC_PATH = (
    REPOSITORY_ROOT
    / "docs"
    / "plan+Linear"
    / "test_spec_internal_short_link_service_smoke.md"
)


pytestmark = pytest.mark.skipif(
    os.environ.get("SPEC2LINEAR_LIVE_SMOKE") != "1",
    reason="set SPEC2LINEAR_LIVE_SMOKE=1 to run live Linear smoke tests",
)


def test_live_smoke_pipeline(capsys) -> None:
    config_path = os.environ["SPEC2LINEAR_LIVE_CONFIG"]

    dry_run_exit = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            config_path,
            "--dry-run",
        ]
    )
    dry_run_payload = json.loads(capsys.readouterr().out)
    run_id = str(dry_run_payload["details"]["run_id"])
    artifacts_dir = Path(dry_run_payload["details"]["artifacts_dir"])
    run_summary = json.loads((artifacts_dir / "run_summary.json").read_text(encoding="utf-8"))
    run_approval_path = artifacts_dir / "run-approval.yaml"
    run_approval_path.write_text(
        "\n".join(
            [
                f"run_id: {run_id}",
                f"spec_sha256: {run_summary['run']['spec_sha256']}",
                (
                    "validated_plan_sha256: "
                    + sha256(
                        (artifacts_dir / "project_plan.validated.json").read_bytes()
                    ).hexdigest()
                ),
                "approver: smoke-operator",
                "approved_at: 2026-03-25T00:00:00Z",
                "approval_source: live-smoke-test",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert dry_run_exit == 0
    assert dry_run_payload["details"]["validation_report"]["is_valid"] is True

    preflight_exit = main(
        [
            "preflight-live",
            run_id,
            "--run-approval",
            str(run_approval_path),
        ]
    )
    preflight_payload = json.loads(capsys.readouterr().out)

    assert preflight_exit == 0
    assert preflight_payload["details"]["preflight"]["missing_states"] == []

    apply_exit = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            config_path,
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    apply_payload = json.loads(capsys.readouterr().out)
    mapping_path = Path(apply_payload["details"]["mapping_path"])
    first_mapping = json.loads(mapping_path.read_text(encoding="utf-8"))

    assert apply_exit == 0
    assert apply_payload["details"]["verification"]["verification"]["is_valid"] is True

    verify_exit = main(["verify", run_id])
    verify_payload = json.loads(capsys.readouterr().out)

    assert verify_exit == 0
    assert verify_payload["details"]["verification"]["is_valid"] is True

    reapply_exit = main(["reapply", run_id])
    reapply_payload = json.loads(capsys.readouterr().out)

    assert reapply_exit == 0
    assert reapply_payload["details"]["mode"] == "reapply"

    final_verify_exit = main(["verify", run_id])
    final_verify_payload = json.loads(capsys.readouterr().out)
    second_mapping = json.loads(mapping_path.read_text(encoding="utf-8"))

    assert final_verify_exit == 0
    assert final_verify_payload["details"]["verification"]["is_valid"] is True
    assert first_mapping["entities"] == second_mapping["entities"]

    repeat_apply_exit = main(
        [
            "apply",
            str(CONTROL_SPEC_PATH),
            "--config",
            config_path,
            "--run-id",
            run_id,
            "--run-approval",
            str(run_approval_path),
            "--live",
        ]
    )
    repeat_apply_payload = json.loads(capsys.readouterr().out)
    repeated_mapping = json.loads(mapping_path.read_text(encoding="utf-8"))

    assert repeat_apply_exit == 0
    assert repeat_apply_payload["details"]["verification"]["verification"]["is_valid"] is True
    assert second_mapping["entities"] == repeated_mapping["entities"]
