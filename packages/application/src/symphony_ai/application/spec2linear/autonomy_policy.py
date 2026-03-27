from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.contracts.spec2linear.phase_decision import PhaseDecisionV1
from symphony_ai.contracts.spec2linear.quality_scorecard import PostRepairAuditV1
from symphony_ai.contracts.spec2linear.system_approval import SystemApprovalV1
from symphony_ai.shared.errors import ValidationError

from .decision_engine import build_phase_decision, utc_now_iso


ApprovalKind = Literal["human", "system"]


@dataclass(frozen=True, slots=True)
class LiveApprovalResolution:
    approval_kind: ApprovalKind
    approval_payload: dict[str, Any]
    phase_decision: PhaseDecisionV1
    human_run_approval: dict[str, Any] | None = None
    system_approval: SystemApprovalV1 | None = None


def resolve_live_approval(
    *,
    config: Spec2LinearConfig,
    record,
    artifacts_dir: Path,
    project_plan,
    audit: PostRepairAuditV1,
    run_approval: dict[str, Any] | None,
) -> LiveApprovalResolution:
    if run_approval is not None:
        return LiveApprovalResolution(
            approval_kind="human",
            approval_payload=run_approval,
            human_run_approval=run_approval,
            phase_decision=build_phase_decision(
                phase_name="preflight-live",
                decision="continue",
                reason_code="human_run_approval_present",
                reason_class="policy",
                message="Live promotion is authorized by an explicit human run approval.",
                safe_to_continue=True,
            ),
        )

    if config.autonomy.mode != "autonomous":
        raise ValidationError(
            "Live promotion requires --run-approval unless autonomy.mode=autonomous.",
            details={"autonomy_mode": config.autonomy.mode},
        )
    if project_plan.project.team_key not in set(config.autonomy.autonomous_team_keys):
        raise ValidationError(
            "Autonomous live promotion is allowed only for teams in autonomy.autonomous_team_keys.",
            details={"team_key": project_plan.project.team_key},
        )
    if project_plan.project.team_key not in set(config.linear.disposable_team_keys):
        raise ValidationError(
            "Autonomous live promotion is allowed only on disposable Linear targets.",
            details={"team_key": project_plan.project.team_key},
        )
    if audit.promotion_recommendation != "ready_for_live":
        raise ValidationError(
            "Autonomous live promotion requires promotion_recommendation=ready_for_live.",
            details={
                "promotion_recommendation": audit.promotion_recommendation,
                "autonomy_mode": config.autonomy.mode,
            },
        )

    validated_plan_path = artifacts_dir / "project_plan.validated.json"
    system_approval = SystemApprovalV1(
        run_id=record.run_id,
        spec_sha256=record.spec_sha256,
        validated_plan_sha256=sha256(validated_plan_path.read_bytes()).hexdigest(),
        team_key=project_plan.project.team_key,
        approved_at=utc_now_iso(),
        checks_passed=[
            "promotion_recommendation_ready_for_live",
            "artifact_checksums_valid",
            "drift_audit_clean",
            "autonomous_team_allowlisted",
            "disposable_team_allowlisted",
        ],
        notes=[
            "System-issued approval generated under autonomy.mode=autonomous.",
        ],
    )
    return LiveApprovalResolution(
        approval_kind="system",
        approval_payload=system_approval.model_dump(by_alias=True),
        system_approval=system_approval,
        phase_decision=build_phase_decision(
            phase_name="preflight-live",
            decision="continue",
            reason_code="system_approval_issued",
            reason_class="policy",
            message="Live promotion is authorized by the autonomous policy engine.",
            safe_to_continue=True,
            details={"team_key": project_plan.project.team_key},
        ),
    )

