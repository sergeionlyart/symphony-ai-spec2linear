from __future__ import annotations

from typing import Literal

from pydantic import Field

from ._base import StrictModel


class ServiceFacts(StrictModel):
    name: str | None = None
    summary: str
    business_goal: str | None = None
    service_type: Literal[
        "api",
        "worker",
        "consumer",
        "producer",
        "scheduler",
        "hybrid",
        "unknown",
    ] = "unknown"


class ResponsibilityBoundaries(StrictModel):
    in_scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    explicit_non_responsibilities: list[str] = Field(default_factory=list)


class ApiContract(StrictModel):
    contract_id: str
    kind: Literal[
        "http",
        "grpc",
        "event-consume",
        "event-produce",
        "queue",
        "cron",
        "internal-call",
        "unknown",
    ] = "unknown"
    direction: Literal["inbound", "outbound"] = "inbound"
    name: str
    protocol: str | None = None
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = None
    path_or_topic: str | None = None
    request_description: str | None = None
    response_description: str | None = None
    auth_requirements: list[str] = Field(default_factory=list)
    error_modes: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class DataEntity(StrictModel):
    entity_id: str
    name: str
    purpose: str | None = None
    fields: list[str] = Field(default_factory=list)
    storage: str | None = None
    contains_sensitive_data: bool
    retention_notes: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class DataModel(StrictModel):
    entities: list[DataEntity] = Field(default_factory=list)
    state_transitions: list[str] = Field(default_factory=list)
    persistence_requirements: list[str] = Field(default_factory=list)
    migration_requirements: list[str] = Field(default_factory=list)


class ExternalIntegration(StrictModel):
    integration_id: str
    name: str
    direction: Literal["inbound", "outbound", "bidirectional", "unknown"] = "unknown"
    purpose: str
    reliability_notes: list[str] = Field(default_factory=list)
    security_notes: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class InfrastructureRequirements(StrictModel):
    runtime: list[str] = Field(default_factory=list)
    storage: list[str] = Field(default_factory=list)
    messaging: list[str] = Field(default_factory=list)
    cache: list[str] = Field(default_factory=list)
    environments: list[str] = Field(default_factory=list)
    configuration_and_secrets: list[str] = Field(default_factory=list)
    scaling_and_resilience: list[str] = Field(default_factory=list)
    networking: list[str] = Field(default_factory=list)
    platform_constraints: list[str] = Field(default_factory=list)


class TestingRequirements(StrictModel):
    __test__ = False

    unit: list[str] = Field(default_factory=list)
    integration: list[str] = Field(default_factory=list)
    contract: list[str] = Field(default_factory=list)
    end_to_end: list[str] = Field(default_factory=list)
    performance: list[str] = Field(default_factory=list)
    security: list[str] = Field(default_factory=list)
    other: list[str] = Field(default_factory=list)


class ObservabilityRequirements(StrictModel):
    logging: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    tracing: list[str] = Field(default_factory=list)
    alerting: list[str] = Field(default_factory=list)
    dashboards: list[str] = Field(default_factory=list)
    operability: list[str] = Field(default_factory=list)


class SecurityRequirements(StrictModel):
    authentication: list[str] = Field(default_factory=list)
    authorization: list[str] = Field(default_factory=list)
    data_protection: list[str] = Field(default_factory=list)
    secret_management: list[str] = Field(default_factory=list)
    network_security: list[str] = Field(default_factory=list)
    auditability: list[str] = Field(default_factory=list)
    abuse_protection: list[str] = Field(default_factory=list)
    compliance: list[str] = Field(default_factory=list)
    other: list[str] = Field(default_factory=list)


class NonFunctionalRequirements(StrictModel):
    availability: list[str] = Field(default_factory=list)
    latency: list[str] = Field(default_factory=list)
    throughput: list[str] = Field(default_factory=list)
    consistency: list[str] = Field(default_factory=list)
    durability: list[str] = Field(default_factory=list)
    cost: list[str] = Field(default_factory=list)
    operational_constraints: list[str] = Field(default_factory=list)


class OpenQuestion(StrictModel):
    question_id: str
    area: str
    question: str
    impact: Literal["low", "medium", "high"]


class Assumption(StrictModel):
    assumption_id: str
    text: str
    reason: str
    confidence: Literal["low", "medium", "high"]


class MissingInformation(StrictModel):
    area: str
    description: str
    impact: Literal["low", "medium", "high"]
    blocks_agent_execution: bool


class SpecFactsV1(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    service: ServiceFacts
    responsibility_boundaries: ResponsibilityBoundaries
    api_contracts: list[ApiContract] = Field(default_factory=list)
    data_model: DataModel
    external_integrations: list[ExternalIntegration] = Field(default_factory=list)
    infrastructure_requirements: InfrastructureRequirements
    testing_requirements: TestingRequirements
    observability_requirements: ObservabilityRequirements
    security_requirements: SecurityRequirements
    deployment_assumptions: list[str] = Field(default_factory=list)
    non_functional_requirements: NonFunctionalRequirements
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    assumptions: list[Assumption] = Field(default_factory=list)
    missing_information: list[MissingInformation] = Field(default_factory=list)
    extraction_confidence: Literal["low", "medium", "high"] = "medium"
