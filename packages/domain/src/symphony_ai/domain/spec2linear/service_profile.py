from __future__ import annotations

import re
from typing import Literal

from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1

ServiceArchetype = Literal[
    "api",
    "worker",
    "integration_heavy",
    "data_heavy",
    "cli_internal_utility",
    "orchestrator_cli",
    "unknown",
]

_CLI_HINT_TOKENS = {
    "cli",
    "command",
    "local",
    "utility",
    "tool",
    "normalize",
    "normalizer",
    "markdown",
    "консоль",
    "локаль",
    "локальн",
    "утилит",
    "cli-утилит",
    "нормализ",
}

_CI_CD_HINT_PHRASES = (
    "ci/cd",
    "continuous integration",
    "continuous delivery",
    "continuous deployment",
    "github actions",
    "gitlab ci",
    "build pipeline",
    "release pipeline",
    "release workflow",
    "deployment pipeline",
    "pipeline",
    "пайплайн",
    "конвейер",
    "релизный workflow",
)


def is_simple_local_cli(
    *,
    title: str,
    summary: str,
    planning_context: PlanningContextV1,
) -> bool:
    return classify_service_archetype(
        title=title,
        summary=summary,
        planning_context=planning_context,
    ) == "cli_internal_utility"


def classify_service_archetype(
    *,
    title: str,
    summary: str,
    planning_context: PlanningContextV1,
) -> ServiceArchetype:
    text = " ".join(
        part
        for part in (
            title,
            summary,
            planning_context.service.name,
            planning_context.service.summary,
            planning_context.service.business_goal or "",
        )
        if part
    ).lower()
    tokens = set(re.findall(r"[a-zа-я0-9]+", text))
    has_cli_hint = any(
        token in text or token in tokens
        for token in _CLI_HINT_TOKENS
    )
    has_inbound_api = any(
        item.direction == "inbound" and item.kind in {"http_endpoint", "grpc"}
        for item in planning_context.api_summary
    )
    has_heavy_integrations = len(planning_context.integration_summary) >= 3
    has_data_heaviness = bool(planning_context.data_summary.entities) and bool(
        planning_context.data_summary.persistence_requirements
        or planning_context.data_summary.migration_requirements
    )
    has_worker_shapes = any(
        item.kind in {"queue", "cron", "event_consume", "event_produce"}
        for item in planning_context.api_summary
    )
    complexity_signals = explain_service_complexity(planning_context)
    scores: dict[ServiceArchetype, int] = {
        "api": 0,
        "worker": 0,
        "integration_heavy": 0,
        "data_heavy": 0,
        "cli_internal_utility": 0,
        "orchestrator_cli": 0,
        "unknown": 0,
    }
    if has_cli_hint:
        scores["cli_internal_utility"] += 3
        scores["orchestrator_cli"] += 3
    if has_inbound_api:
        scores["api"] += 5
    if has_worker_shapes:
        scores["worker"] += 3
        if has_cli_hint:
            scores["orchestrator_cli"] += 2
    if has_heavy_integrations:
        scores["integration_heavy"] += 4
        if has_cli_hint:
            scores["orchestrator_cli"] += 2
    if has_data_heaviness:
        scores["data_heavy"] += 4
        if has_cli_hint:
            scores["orchestrator_cli"] += 1
    if has_cli_hint and any(
        signal in set(complexity_signals)
        for signal in (
            "many_integrations",
            "live_sync_controls",
            "multiple_global_blockers",
            "many_open_questions",
        )
    ):
        scores["orchestrator_cli"] += 3
    if has_cli_hint and not has_inbound_api and not has_worker_shapes and not has_heavy_integrations:
        scores["cli_internal_utility"] += 2
    winner = max(scores.items(), key=lambda item: (item[1], item[0] == "orchestrator_cli"))
    if winner[1] <= 0:
        return "unknown"
    return winner[0]


def target_leaf_issue_band(
    *,
    archetype: ServiceArchetype,
) -> tuple[int, int]:
    return {
        "cli_internal_utility": (4, 20),
        "orchestrator_cli": (10, 32),
        "api": (8, 32),
        "worker": (6, 24),
        "integration_heavy": (10, 36),
        "data_heavy": (8, 28),
        "unknown": (6, 28),
    }[archetype]


def explain_service_complexity(planning_context: PlanningContextV1) -> list[str]:
    signals: list[str] = []
    if len(planning_context.integration_summary) >= 3:
        signals.append("many_integrations")
    if len(planning_context.data_summary.entities) >= 2:
        signals.append("multiple_data_entities")
    if (
        planning_context.data_summary.entities
        and planning_context.data_summary.persistence_requirements
    ):
        signals.append("persistent_storage")
    operational_text = " ".join(
        [
            *planning_context.decision_signals,
            *planning_context.operational_guardrails,
            *planning_context.open_questions,
        ]
    ).lower()
    if any(token in operational_text for token in ("verify", "reapply", "recovery")):
        signals.append("recovery_controls")
    if any(token in operational_text for token in ("drift", "verify", "reapply", "live apply")):
        signals.append("live_sync_controls")
    if len(planning_context.global_blockers) >= 2:
        signals.append("multiple_global_blockers")
    if len(planning_context.open_questions) >= 3:
        signals.append("many_open_questions")
    return signals


def has_explicit_migration_requirement(planning_context: PlanningContextV1) -> bool:
    if planning_context.data_summary.migration_requirements:
        return True
    text = " ".join(planning_context.data_summary.persistence_requirements).lower()
    return any(token in text for token in ("migration", "schema change", "миграц"))


def has_explicit_ci_cd_requirement(planning_context: PlanningContextV1) -> bool:
    combined = " ".join(
        [
            *planning_context.quality_summary.ci_cd,
            *planning_context.quality_summary.deployment,
            *planning_context.operational_guardrails,
        ]
    ).lower()
    return any(phrase in combined for phrase in _CI_CD_HINT_PHRASES)
