from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path

from symphony_ai.contracts.spec2linear.critic_repair import CriticRepairResultV1
from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1
from symphony_ai.contracts.spec2linear.spec_facts import SpecFactsV1
from symphony_ai.shared.errors import InputError

from .runtime_paths import REPOSITORY_ROOT


@dataclass(frozen=True, slots=True)
class PlanningFixtureBundle:
    requirements: SpecFactsV1
    plan_graph: PlanGraphV1
    critic_result: CriticRepairResultV1
    planning_artifacts: dict[str, object] = field(default_factory=dict)


class FixtureProvider:
    def __init__(self, fixtures_root: Path) -> None:
        self.fixtures_root = (
            fixtures_root
            if fixtures_root.is_absolute()
            else REPOSITORY_ROOT / fixtures_root
        )

    def load(
        self,
        *,
        service_name: str,
    ) -> PlanningFixtureBundle:
        fixture_dir = self.fixtures_root / service_name
        if not fixture_dir.exists():
            raise InputError(f"Fixture directory not found: {fixture_dir}")

        requirements = SpecFactsV1.model_validate(
            _read_json_file(fixture_dir / "requirements.json")
        )
        planning_artifacts = _load_planning_artifacts(fixture_dir)
        plan_graph_payload = planning_artifacts.get("pass_b3.stitch.json")
        if not isinstance(plan_graph_payload, dict):
            plan_graph_payload = _read_json_file(fixture_dir / "plan_graph.json")
        plan_graph = PlanGraphV1.model_validate(plan_graph_payload)
        critic_result = CriticRepairResultV1.model_validate(
            _read_json_file(fixture_dir / "critic_result.json")
        )
        return PlanningFixtureBundle(
            requirements=requirements,
            plan_graph=plan_graph,
            critic_result=critic_result,
            planning_artifacts=planning_artifacts,
        )


def _read_json_file(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_planning_artifacts(fixture_dir: Path) -> dict[str, object]:
    artifacts: dict[str, object] = {}
    for path in sorted(fixture_dir.glob("pass_b1.workstreams.json")):
        artifacts[path.name] = _read_json_file(path)
    for path in sorted(fixture_dir.glob("pass_b2.tasks.*.json")):
        artifacts[path.name] = _read_json_file(path)
    for path in sorted(fixture_dir.glob("pass_b3.stitch.json")):
        artifacts[path.name] = _read_json_file(path)
    for path in sorted(fixture_dir.glob("pass_b4.repair.*.json")):
        artifacts[path.name] = _read_json_file(path)
    if (
        ("pass_b1.workstreams.json" in artifacts or any(name.startswith("pass_b2.tasks.") for name in artifacts))
        and "pass_b3.stitch.json" not in artifacts
    ):
        plan_graph_path = fixture_dir / "plan_graph.json"
        if plan_graph_path.exists():
            artifacts["pass_b3.stitch.json"] = _read_json_file(plan_graph_path)
    return artifacts
