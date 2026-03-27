from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import AnyHttpUrl, Field, SecretStr

from ._base import StrictModel


PassName = Literal["pass_a", "pass_b", "pass_c", "pass_d"]
AutonomyMode = Literal["manual", "assisted", "autonomous"]


GPT_5_4_MODEL_PREFIX = "gpt-5.4"
GPT_5_4_INPUT_TOKEN_CAP = 1_050_000
GPT_5_4_OUTPUT_TOKEN_CAP = 128_000
GPT_5_4_WORKING_INPUT_WARN = 150_000
GPT_5_4_WORKING_INPUT_FAIL = 180_000
GPT_5_4_WORKING_OUTPUT_LIMIT = 120_000
GPT_5_4_HEAVY_PASS_TIMEOUT_SECONDS = 900
GPT_5_4_HEAVY_PASSES = frozenset({"pass_a", "pass_b", "pass_d"})


class OpenAIBudgetGuardrails(StrictModel):
    warn_payload_bytes: int | None = None
    fail_payload_bytes: int | None = None
    warn_estimated_input_tokens: int | None = None
    fail_estimated_input_tokens: int | None = None
    warn_schema_bytes: int | None = None
    fail_schema_bytes: int | None = None


class OpenAITimeoutFallbackProfile(StrictModel):
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    max_output_tokens: int | None = None
    budget: OpenAIBudgetGuardrails = Field(default_factory=OpenAIBudgetGuardrails)


class OpenAIPassProfile(StrictModel):
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    timeout_seconds: int | None = None
    max_retries: int | None = None
    max_output_tokens: int | None = None
    budget: OpenAIBudgetGuardrails = Field(default_factory=OpenAIBudgetGuardrails)
    timeout_fallback: OpenAITimeoutFallbackProfile | None = None


class OpenAIPassProfiles(StrictModel):
    pass_a: OpenAIPassProfile = Field(default_factory=OpenAIPassProfile)
    pass_b: OpenAIPassProfile = Field(default_factory=OpenAIPassProfile)
    pass_c: OpenAIPassProfile = Field(default_factory=OpenAIPassProfile)
    pass_d: OpenAIPassProfile = Field(default_factory=OpenAIPassProfile)


class OpenAITokenCaps(StrictModel):
    input_tokens: int | None = None
    output_tokens: int | None = None


class ResolvedOpenAIPassProfile(StrictModel):
    pass_name: PassName
    model: str
    reasoning_effort: Literal["low", "medium", "high"]
    timeout_seconds: int
    max_retries: int
    max_output_tokens: int | None = None
    store: bool = False
    budget: OpenAIBudgetGuardrails = Field(default_factory=OpenAIBudgetGuardrails)
    model_caps: OpenAITokenCaps = Field(default_factory=OpenAITokenCaps)
    working_limits: OpenAITokenCaps = Field(default_factory=OpenAITokenCaps)
    budget_source: Literal["standard", "token_first"] = "standard"
    timeout_fallback: OpenAITimeoutFallbackProfile | None = None


class OpenAISettings(StrictModel):
    model: str
    reasoning_effort: Literal["low", "medium", "high"]
    timeout_seconds: int = 180
    max_retries: int = 3
    max_pass_c_workers: int = 4
    enable_issue_polish: bool = False
    max_output_tokens: int | None = None
    prompt_dir: Path = Path("docs/reference/spec2linear")
    store: bool = False
    pass_profiles: OpenAIPassProfiles = Field(default_factory=OpenAIPassProfiles)

    def resolve_profile(self, pass_name: PassName) -> ResolvedOpenAIPassProfile:
        override = getattr(self.pass_profiles, pass_name)
        reasoning_effort = override.reasoning_effort or self.reasoning_effort
        timeout_seconds = override.timeout_seconds or self.timeout_seconds
        max_retries = (
            override.max_retries
            if override.max_retries is not None
            else self.max_retries
        )
        max_output_tokens = (
            override.max_output_tokens
            if override.max_output_tokens is not None
            else self.max_output_tokens
        )
        budget = override.budget.model_copy()
        model_caps = OpenAITokenCaps()
        working_limits = OpenAITokenCaps()
        budget_source: Literal["standard", "token_first"] = "standard"

        if _uses_gpt_5_4_limits(self.model) and pass_name in {"pass_a", "pass_b"}:
            model_caps = OpenAITokenCaps(
                input_tokens=GPT_5_4_INPUT_TOKEN_CAP,
                output_tokens=GPT_5_4_OUTPUT_TOKEN_CAP,
            )
            working_limits = OpenAITokenCaps(
                input_tokens=GPT_5_4_WORKING_INPUT_FAIL,
                output_tokens=GPT_5_4_WORKING_OUTPUT_LIMIT,
            )
            budget_source = "token_first"
            if max_output_tokens is None:
                max_output_tokens = GPT_5_4_WORKING_OUTPUT_LIMIT
            budget.warn_estimated_input_tokens = GPT_5_4_WORKING_INPUT_WARN
            budget.fail_estimated_input_tokens = GPT_5_4_WORKING_INPUT_FAIL
            budget.fail_payload_bytes = None
            budget.fail_schema_bytes = None

        if _uses_gpt_5_4_heavy_timeout(self.model, pass_name):
            timeout_seconds = max(timeout_seconds, GPT_5_4_HEAVY_PASS_TIMEOUT_SECONDS)

        timeout_fallback = None
        if override.timeout_fallback is not None:
            fallback_timeout_seconds = (
                override.timeout_fallback.timeout_seconds or timeout_seconds
            )
            if _uses_gpt_5_4_heavy_timeout(self.model, pass_name):
                fallback_timeout_seconds = max(
                    fallback_timeout_seconds,
                    GPT_5_4_HEAVY_PASS_TIMEOUT_SECONDS,
                )
            timeout_fallback = OpenAITimeoutFallbackProfile(
                reasoning_effort=(
                    override.timeout_fallback.reasoning_effort or reasoning_effort
                ),
                timeout_seconds=fallback_timeout_seconds,
                max_retries=(
                    override.timeout_fallback.max_retries
                    if override.timeout_fallback.max_retries is not None
                    else 0
                ),
                max_output_tokens=(
                    override.timeout_fallback.max_output_tokens
                    if override.timeout_fallback.max_output_tokens is not None
                    else max_output_tokens
                ),
                budget=override.timeout_fallback.budget.model_copy(),
            )
        return ResolvedOpenAIPassProfile(
            pass_name=pass_name,
            model=self.model,
            reasoning_effort=reasoning_effort,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            max_output_tokens=max_output_tokens,
            store=self.store,
            budget=budget,
            model_caps=model_caps,
            working_limits=working_limits,
            budget_source=budget_source,
            timeout_fallback=timeout_fallback,
        )


def _uses_gpt_5_4_limits(model: str) -> bool:
    return model.startswith(GPT_5_4_MODEL_PREFIX)


def _uses_gpt_5_4_heavy_timeout(model: str, pass_name: PassName) -> bool:
    return _uses_gpt_5_4_limits(model) and pass_name in GPT_5_4_HEAVY_PASSES


class LinearSettings(StrictModel):
    endpoint: AnyHttpUrl = "https://api.linear.app/graphql"
    team_key: str
    disposable_team_keys: list[str] = Field(default_factory=list)
    disposable_team_approval_path: Path | None = None
    project_status_name: str = "Planned"
    active_issue_states: list[str] = Field(default_factory=list)
    handoff_state: str
    create_missing_labels: bool = True
    request_timeout_seconds: int = 60
    max_retries: int = 5
    min_request_interval_seconds: float = 1.0
    usage_limit_cooldown_seconds: int = 60
    usage_limit_retries: int = 2


class AutonomySettings(StrictModel):
    mode: AutonomyMode = "manual"
    autonomous_team_keys: list[str] = Field(default_factory=list)
    quality_repair_max_attempts: int = 2
    verify_reapply_max_cycles: int = 2
    allow_safe_preflight_remediation: bool = False


class StorageSettings(StrictModel):
    backend: Literal["sqlite"] = "sqlite"
    dsn: str = "./.spec2linear/spec2linear.db"
    runs_root: Path = Path("runs")


class ImportSettings(StrictModel):
    dry_run_default: bool = True
    max_milestones: int = 8
    max_issues: int = 80
    verify_after_apply: bool = True


class PipelineSettings(StrictModel):
    backend: Literal["fixtures", "openai"] = "fixtures"
    fixtures_root: Path = Path("packages/application/fixtures/llm")


class RuntimeSecrets(StrictModel):
    openai_api_key: SecretStr
    linear_api_key: SecretStr
    source_repo_url: str | None = None


class Spec2LinearConfig(StrictModel):
    openai: OpenAISettings
    linear: LinearSettings
    autonomy: AutonomySettings = Field(default_factory=AutonomySettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    import_settings: ImportSettings = Field(
        default_factory=ImportSettings,
        alias="import",
    )
    pipeline: PipelineSettings = Field(default_factory=PipelineSettings)
    secrets: RuntimeSecrets

    @classmethod
    def from_sources(
        cls,
        *,
        config_data: Mapping[str, Any],
        env_data: Mapping[str, str] | None = None,
        front_matter_data: Mapping[str, Any] | None = None,
        overrides: Mapping[str, Any] | None = None,
    ) -> "Spec2LinearConfig":
        env = env_data or {}
        merged_data = _merge_mappings(
            config_data,
            _front_matter_to_config_data(front_matter_data or {}),
            overrides or {},
        )
        merged_data["secrets"] = {
            "openai_api_key": env.get("OPENAI_API_KEY", ""),
            "linear_api_key": env.get("LINEAR_API_KEY", ""),
            "source_repo_url": env.get("SOURCE_REPO_URL"),
        }
        return cls.model_validate(merged_data)

    def redacted_dump(self) -> dict[str, Any]:
        payload = self.model_dump(by_alias=True)
        payload["secrets"]["openai_api_key"] = "***"
        payload["secrets"]["linear_api_key"] = "***"
        return payload


def _front_matter_to_config_data(front_matter: Mapping[str, Any]) -> dict[str, Any]:
    linear_overrides: dict[str, Any] = {}

    raw_linear = front_matter.get("linear")
    if isinstance(raw_linear, Mapping):
        linear_overrides = _merge_mappings(raw_linear)

    field_map = {
        "team_key": "team_key",
        "project_status": "project_status_name",
        "project_status_name": "project_status_name",
        "active_issue_states": "active_issue_states",
        "handoff_state": "handoff_state",
    }
    for source_name, target_name in field_map.items():
        value = front_matter.get(source_name)
        if value is not None:
            linear_overrides[target_name] = value

    if not linear_overrides:
        return {}
    return {"linear": linear_overrides}


def _merge_mappings(*mappings: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for mapping in mappings:
        for key, value in mapping.items():
            if (
                key in merged
                and isinstance(merged[key], dict)
                and isinstance(value, Mapping)
            ):
                merged[key] = _merge_mappings(merged[key], value)
            else:
                merged[key] = value
    return merged
