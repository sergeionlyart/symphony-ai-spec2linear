from __future__ import annotations

from collections.abc import Iterable

from symphony_ai.contracts.spec2linear.planning_context import (
    PlanningContextAPIItem,
    PlanningContextBlockingGap,
    PlanningContextConstraints,
    PlanningContextDataSummary,
    PlanningContextOrganizationDefaults,
    PlanningContextQualitySummary,
    PlanningContextScope,
    PlanningContextService,
    PlanningContextV1,
)
from symphony_ai.contracts.spec2linear.spec_facts import ApiContract, SpecFactsV1


def build_planning_context(
    requirements: SpecFactsV1,
    *,
    planning_constraints: dict[str, object],
    organization_defaults: dict[str, object],
) -> PlanningContextV1:
    blocking_gaps = [
        PlanningContextBlockingGap(
            area=item.area,
            description=_compact_text(item.description, max_length=160),
            blocks_agent_execution=item.blocks_agent_execution,
        )
        for item in sorted(
            requirements.missing_information,
            key=lambda gap: (
                {"high": 0, "medium": 1, "low": 2}[gap.impact],
                gap.area.lower(),
                gap.description.lower(),
            ),
        )
    ]
    global_blockers = [
        gap for gap in blocking_gaps if _is_global_gap(gap.area, gap.description)
    ]
    return PlanningContextV1(
        service=PlanningContextService(
            name=requirements.service.name,
            summary=_compact_text(requirements.service.summary, max_length=240),
            business_goal=_compact_optional_text(
                requirements.service.business_goal,
                max_length=200,
            ),
            service_type=requirements.service.service_type,
            extraction_confidence=requirements.extraction_confidence,
        ),
        scope=PlanningContextScope(
            in_scope=_sorted_compacted(requirements.responsibility_boundaries.in_scope),
            out_of_scope=_sorted_compacted(
                requirements.responsibility_boundaries.out_of_scope
            ),
            explicit_non_responsibilities=_sorted_compacted(
                requirements.responsibility_boundaries.explicit_non_responsibilities
            ),
        ),
        api_summary=[
            _build_api_item(contract)
            for contract in sorted(
                requirements.api_contracts,
                key=lambda item: (
                    item.direction,
                    _map_api_kind(item.kind),
                    item.name.lower(),
                    _build_interface_reference(item).lower(),
                ),
            )
        ],
        data_summary=PlanningContextDataSummary(
            entities=_sorted_compacted(
                _render_entity_summary(entity)
                for entity in requirements.data_model.entities
            ),
            persistence_requirements=_sorted_compacted(
                requirements.data_model.persistence_requirements
            ),
            migration_requirements=_sorted_compacted(
                requirements.data_model.migration_requirements
            ),
        ),
        integration_summary=_sorted_compacted(
            _render_integration_summary(item)
            for item in requirements.external_integrations
        ),
        quality_summary=PlanningContextQualitySummary(
            testing=_sorted_compacted(
                _flatten_quality_sources(
                    requirements.testing_requirements.unit,
                    requirements.testing_requirements.integration,
                    requirements.testing_requirements.contract,
                    requirements.testing_requirements.end_to_end,
                    requirements.testing_requirements.performance,
                    requirements.testing_requirements.security,
                    requirements.testing_requirements.other,
                )
            ),
            observability=_sorted_compacted(
                _flatten_quality_sources(
                    requirements.observability_requirements.logging,
                    requirements.observability_requirements.metrics,
                    requirements.observability_requirements.tracing,
                    requirements.observability_requirements.alerting,
                    requirements.observability_requirements.dashboards,
                    requirements.observability_requirements.operability,
                )
            ),
            security=_sorted_compacted(
                _flatten_quality_sources(
                    requirements.security_requirements.authentication,
                    requirements.security_requirements.authorization,
                    requirements.security_requirements.data_protection,
                    requirements.security_requirements.secret_management,
                    requirements.security_requirements.network_security,
                    requirements.security_requirements.auditability,
                    requirements.security_requirements.abuse_protection,
                    requirements.security_requirements.compliance,
                    requirements.security_requirements.other,
                )
            ),
            deployment=_sorted_compacted(
                _flatten_quality_sources(
                    requirements.deployment_assumptions,
                    requirements.infrastructure_requirements.runtime,
                    requirements.infrastructure_requirements.storage,
                    requirements.infrastructure_requirements.messaging,
                    requirements.infrastructure_requirements.cache,
                    requirements.infrastructure_requirements.environments,
                    requirements.infrastructure_requirements.configuration_and_secrets,
                    requirements.infrastructure_requirements.scaling_and_resilience,
                    requirements.infrastructure_requirements.networking,
                    requirements.infrastructure_requirements.platform_constraints,
                )
            ),
            ci_cd=_sorted_compacted(
                requirements.non_functional_requirements.operational_constraints
            ),
        ),
        blocking_gaps=blocking_gaps,
        global_blockers=global_blockers,
        decision_signals=_build_decision_signals(requirements),
        operational_guardrails=_sorted_compacted(
            _flatten_quality_sources(
                requirements.non_functional_requirements.operational_constraints,
                requirements.infrastructure_requirements.platform_constraints,
                requirements.infrastructure_requirements.configuration_and_secrets,
                requirements.security_requirements.abuse_protection,
                requirements.security_requirements.compliance,
            )
        ),
        planning_constraints=PlanningContextConstraints.model_validate(
            planning_constraints
        ),
        organization_defaults=PlanningContextOrganizationDefaults.model_validate(
            {
                "team_key": organization_defaults.get("team_key"),
                "label_groups": organization_defaults.get("label_groups", []),
            }
        ),
        assumptions=_sorted_compacted(item.text for item in requirements.assumptions),
        open_questions=_sorted_compacted(
            f"{item.area}: {item.question}" for item in requirements.open_questions
        ),
    )


def _build_api_item(contract: ApiContract) -> PlanningContextAPIItem:
    purpose_parts = [
        _compact_optional_text(contract.request_description, max_length=96),
        _compact_optional_text(contract.response_description, max_length=96),
    ]
    purpose = " / ".join(part for part in purpose_parts if part)
    if not purpose:
        purpose = _compact_text(" ".join(contract.notes), max_length=120) if contract.notes else "unspecified"
    return PlanningContextAPIItem(
        kind=_map_api_kind(contract.kind),
        direction=contract.direction,
        name=contract.name,
        interface=_build_interface_reference(contract),
        purpose=purpose,
    )


def _map_api_kind(kind: str) -> str:
    return {
        "http": "http_endpoint",
        "grpc": "grpc",
        "event-consume": "event_consume",
        "event-produce": "event_produce",
        "queue": "queue",
        "cron": "cron",
        "internal-call": "internal_call",
    }.get(kind, "unknown")


def _build_interface_reference(contract: ApiContract) -> str:
    if contract.method and contract.path_or_topic:
        return f"{contract.method} {contract.path_or_topic}"
    if contract.path_or_topic and contract.protocol:
        return f"{contract.protocol} {contract.path_or_topic}"
    if contract.path_or_topic:
        return contract.path_or_topic
    if contract.protocol:
        return contract.protocol
    return contract.name


def _render_entity_summary(entity) -> str:
    parts = [entity.name]
    if entity.purpose:
        parts.append(_compact_text(entity.purpose, max_length=96))
    if entity.storage:
        parts.append(f"storage={entity.storage}")
    if entity.fields:
        parts.append(
            "fields="
            + ", ".join(
                sorted(
                    {
                        _compact_text(field, max_length=32)
                        for field in entity.fields
                        if field.strip()
                    }
                )
            )
        )
    parts.append(f"sensitive={'yes' if entity.contains_sensitive_data else 'no'}")
    return " | ".join(part for part in parts if part)


def _render_integration_summary(integration) -> str:
    parts = [integration.name, integration.direction, integration.purpose]
    notes = [*integration.reliability_notes, *integration.security_notes]
    if notes:
        parts.append("notes=" + "; ".join(_sorted_compacted(notes, max_length=80)))
    return " | ".join(_compact_text(part, max_length=120) for part in parts if part)


def _flatten_quality_sources(*groups: Iterable[str]) -> list[str]:
    items: list[str] = []
    for group in groups:
        items.extend(group)
    return items


def _sorted_compacted(
    items: Iterable[str],
    *,
    max_length: int = 140,
) -> list[str]:
    normalized = {
        _compact_text(item, max_length=max_length)
        for item in items
        if item and item.strip()
    }
    return sorted(normalized, key=str.lower)


def _compact_optional_text(value: str | None, *, max_length: int) -> str | None:
    if not value or not value.strip():
        return None
    return _compact_text(value, max_length=max_length)


def _compact_text(value: str, *, max_length: int) -> str:
    collapsed = " ".join(value.split())
    if len(collapsed) <= max_length:
        return collapsed
    return collapsed[: max_length - 1].rstrip() + "…"


def _build_decision_signals(requirements: SpecFactsV1) -> list[str]:
    decision_candidates = [
        f"{item.area}: {item.question}"
        for item in requirements.open_questions
        if _is_decision_item(item.area, item.question)
    ]
    decision_candidates.extend(
        f"{item.area}: {item.description}"
        for item in requirements.missing_information
        if _is_decision_item(item.area, item.description)
    )
    if not decision_candidates:
        return []
    grouped = _group_decision_candidates(decision_candidates)
    return _sorted_compacted(grouped, max_length=180)


def _is_decision_item(area: str, text: str) -> bool:
    combined = f"{area} {text}".lower()
    return any(
        token in combined
        for token in (
            "decision",
            "default",
            "routing",
            "policy",
            "runtime",
            "format",
            "pricing",
            "ocr",
            "provider",
            "fallback",
            "guard",
        )
    )


def _is_global_gap(area: str, description: str) -> bool:
    combined = f"{area} {description}".lower()
    return any(
        token in combined
        for token in (
            "runtime",
            "policy",
            "routing",
            "deployment",
            "configuration",
            "secret",
            "provider",
            "ocr",
            "pricing",
            "format",
            "guard",
            "preflight",
            "fallback",
        )
    )


def _group_decision_candidates(candidates: list[str]) -> list[str]:
    buckets: dict[str, list[str]] = {
        "ocr_contracts": [],
        "local_conversion": [],
        "output_policy": [],
        "other": [],
    }
    for candidate in candidates:
        lowered = candidate.lower()
        if any(token in lowered for token in ("mistral", "ocr", "pricing", "cost", "api", "batch", "auth", "стоим", "тариф")):
            buckets["ocr_contracts"].append(candidate)
            continue
        if any(token in lowered for token in (".docx", ".pdf", ".doc", "toolchain", "conversion", "fallback", "routing", "конверт", "fallback", "маршрут")):
            buckets["local_conversion"].append(candidate)
            continue
        if any(token in lowered for token in ("overwrite", "resume", "naming", "collision", "log", "output", "перезап", "коллиз", "лог", "формат")):
            buckets["output_policy"].append(candidate)
            continue
        buckets["other"].append(candidate)

    grouped: list[str] = []
    if buckets["ocr_contracts"]:
        grouped.append(_summarize_bucket("OCR/provider contract and cost policy", buckets["ocr_contracts"]))
    if buckets["local_conversion"]:
        grouped.append(_summarize_bucket("Local conversion and routing policy", buckets["local_conversion"]))
    if buckets["output_policy"]:
        grouped.append(_summarize_bucket("Output, overwrite, and logging policy", buckets["output_policy"]))
    grouped.extend(buckets["other"])
    return grouped


def _summarize_bucket(title: str, items: list[str]) -> str:
    unique_items = _sorted_compacted(items, max_length=120)
    if len(unique_items) == 1:
        return unique_items[0]
    preview = "; ".join(unique_items[:2])
    if len(unique_items) > 2:
        preview = preview + "; ..."
    return f"{title}: {preview}"
