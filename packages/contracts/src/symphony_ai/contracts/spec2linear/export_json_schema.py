from __future__ import annotations

import json
from pathlib import Path

from .artifact_checksums import ArtifactChecksumsV1
from .config import Spec2LinearConfig
from .critic_repair import CriticRepairResultV1
from .eligibility import EligibilityAssessmentV1
from .issue_draft import IssueDescriptionDraftV1
from .issue_polish import IssueDescriptionPolishV1
from .issue_review_summary import IssueReviewSummaryV1
from .manifest import LinearMappingV1, ManifestV1
from .plan_graph import PlanGraphV1
from .phase_decision import PhaseDecisionV1
from .planning_context import PlanningContextV1
from .project_plan import ProjectPlanV1
from .quality_scorecard import PostRepairAuditV1, QualityScorecardV1
from .repair_report import RepairReportV1
from .spec_facts import SpecFactsV1
from .spec_preparse import SpecPreparseV1
from .system_approval import SystemApprovalV1
from .traceability import TraceabilityMatrixV1
from .workstream_plan import WorkstreamPlanV1
from .workstream_tasks import WorkstreamTaskBundleV1


SCHEMA_MODELS = {
    "artifact_checksums_v1": ArtifactChecksumsV1,
    "config": Spec2LinearConfig,
    "critic_repair_v1": CriticRepairResultV1,
    "eligibility_v1": EligibilityAssessmentV1,
    "issue_description_draft_v1": IssueDescriptionDraftV1,
    "issue_description_polish_v1": IssueDescriptionPolishV1,
    "issue_review_summary_v1": IssueReviewSummaryV1,
    "linear_mapping_v1": LinearMappingV1,
    "manifest_v1": ManifestV1,
    "plan_graph_v1": PlanGraphV1,
    "phase_decision_v1": PhaseDecisionV1,
    "planning_context_v1": PlanningContextV1,
    "project_plan_v1": ProjectPlanV1,
    "quality_scorecard_v1": QualityScorecardV1,
    "repair_report_v1": RepairReportV1,
    "post_repair_audit_v1": PostRepairAuditV1,
    "spec_facts_v1": SpecFactsV1,
    "spec_preparse_v1": SpecPreparseV1,
    "system_approval_v1": SystemApprovalV1,
    "traceability_matrix_v1": TraceabilityMatrixV1,
    "workstream_plan_v1": WorkstreamPlanV1,
    "workstream_task_bundle_v1": WorkstreamTaskBundleV1,
}


def export_json_schemas(output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    written_paths: list[Path] = []
    for schema_name, model in SCHEMA_MODELS.items():
        output_path = output_dir / f"{schema_name}.json"
        output_path.write_text(
            json.dumps(model.model_json_schema(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        written_paths.append(output_path)
    return written_paths


def main() -> int:
    repository_root = Path(__file__).resolve().parents[6]
    output_dir = repository_root / "packages" / "contracts" / "schemas" / "spec2linear"
    written_paths = export_json_schemas(output_dir)
    print(f"Exported {len(written_paths)} schema files to {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
