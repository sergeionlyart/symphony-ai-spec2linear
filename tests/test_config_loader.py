from __future__ import annotations

from pathlib import Path

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.shared.config_loader import load_dotenv_file, load_yaml_file, merge_mappings


def test_load_yaml_and_env_into_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    dotenv_path = tmp_path / ".env"

    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "  enable_issue_polish: true",
                "  pass_profiles:",
                "    pass_a:",
                "      timeout_seconds: 300",
                "      max_retries: 0",
                "      timeout_fallback:",
                "        reasoning_effort: medium",
                "        timeout_seconds: 600",
                "        max_retries: 0",
                "        max_output_tokens: 60000",
                "    pass_b:",
                "      timeout_seconds: 240",
                "      max_retries: 1",
                "      max_output_tokens: 2048",
                "      budget:",
                "        fail_payload_bytes: 12000",
                "      timeout_fallback:",
                "        reasoning_effort: medium",
                "        timeout_seconds: 600",
                "        max_retries: 0",
                "        max_output_tokens: 1024",
                "linear:",
                "  team_key: CORE",
                "  disposable_team_keys: [CORE]",
                "  disposable_team_approval_path: ./ops/disposable-team-approval.yaml",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "  min_request_interval_seconds: 0.5",
                "  usage_limit_cooldown_seconds: 30",
                "  usage_limit_retries: 1",
                "storage:",
                "  dsn: ./.spec2linear/spec2linear.db",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
            ]
        ),
        encoding="utf-8",
    )
    dotenv_path.write_text(
        "\n".join(
            [
                "OPENAI_API_KEY=test-openai",
                "LINEAR_API_KEY=test-linear",
                "SOURCE_REPO_URL=https://example.invalid/repo.git",
            ]
        ),
        encoding="utf-8",
    )

    config_data = load_yaml_file(config_path)
    env_data = load_dotenv_file(dotenv_path)
    merged_data = merge_mappings(config_data)
    config = Spec2LinearConfig.from_sources(config_data=merged_data, env_data=env_data)

    assert config.linear.team_key == "CORE"
    assert config.linear.disposable_team_keys == ["CORE"]
    assert config.linear.disposable_team_approval_path == Path(
        "./ops/disposable-team-approval.yaml"
    )
    assert config.linear.min_request_interval_seconds == 0.5
    assert config.linear.usage_limit_cooldown_seconds == 30
    assert config.linear.usage_limit_retries == 1
    assert config.openai.reasoning_effort == "high"
    assert config.openai.enable_issue_polish is True
    pass_a_profile = config.openai.resolve_profile("pass_a")
    assert pass_a_profile.timeout_seconds == 900
    assert pass_a_profile.max_retries == 0
    assert pass_a_profile.max_output_tokens == 120000
    assert pass_a_profile.budget.warn_estimated_input_tokens == 150000
    assert pass_a_profile.budget.fail_estimated_input_tokens == 180000
    assert pass_a_profile.budget.fail_payload_bytes is None
    assert pass_a_profile.model_caps.input_tokens == 1_050_000
    assert pass_a_profile.model_caps.output_tokens == 128_000
    assert pass_a_profile.working_limits.input_tokens == 180_000
    assert pass_a_profile.working_limits.output_tokens == 120_000
    assert pass_a_profile.budget_source == "token_first"
    assert pass_a_profile.timeout_fallback is not None
    assert pass_a_profile.timeout_fallback.reasoning_effort == "medium"
    assert pass_a_profile.timeout_fallback.timeout_seconds == 900
    assert pass_a_profile.timeout_fallback.max_retries == 0
    assert pass_a_profile.timeout_fallback.max_output_tokens == 60000
    pass_b_profile = config.openai.resolve_profile("pass_b")
    assert pass_b_profile.timeout_seconds == 900
    assert pass_b_profile.max_retries == 1
    assert pass_b_profile.max_output_tokens == 2048
    assert pass_b_profile.budget.warn_estimated_input_tokens == 150000
    assert pass_b_profile.budget.fail_estimated_input_tokens == 180000
    assert pass_b_profile.budget.fail_payload_bytes is None
    assert pass_b_profile.model_caps.input_tokens == 1_050_000
    assert pass_b_profile.model_caps.output_tokens == 128_000
    assert pass_b_profile.working_limits.input_tokens == 180_000
    assert pass_b_profile.working_limits.output_tokens == 120_000
    assert pass_b_profile.budget_source == "token_first"
    assert pass_b_profile.timeout_fallback is not None
    assert pass_b_profile.timeout_fallback.reasoning_effort == "medium"
    assert pass_b_profile.timeout_fallback.timeout_seconds == 900
    assert pass_b_profile.timeout_fallback.max_retries == 0
    assert pass_b_profile.timeout_fallback.max_output_tokens == 1024
    assert config.secrets.openai_api_key.get_secret_value() == "test-openai"
    assert config.redacted_dump()["secrets"]["linear_api_key"] == "***"


def test_front_matter_and_cli_overrides_take_precedence() -> None:
    config = Spec2LinearConfig.from_sources(
        config_data={
            "openai": {"model": "gpt-5.4", "reasoning_effort": "high"},
            "linear": {
                "team_key": "CORE",
                "disposable_team_keys": ["CORE"],
                "disposable_team_approval_path": "./ops/disposable-team-approval.yaml",
                "project_status_name": "Planned",
                "active_issue_states": ["Todo", "In Progress"],
                "handoff_state": "Human Review",
            },
        },
        env_data={
            "OPENAI_API_KEY": "test-openai",
            "LINEAR_API_KEY": "test-linear",
        },
        front_matter_data={"team_key": "OPS", "project_status": "Backlog"},
        overrides={"storage": {"runs_root": "custom-runs"}},
    )

    assert config.linear.team_key == "OPS"
    assert config.linear.disposable_team_keys == ["CORE"]
    assert config.linear.disposable_team_approval_path == Path(
        "./ops/disposable-team-approval.yaml"
    )
    assert config.linear.project_status_name == "Backlog"
    assert config.linear.min_request_interval_seconds == 1.0
    assert config.linear.usage_limit_cooldown_seconds == 60
    assert config.linear.usage_limit_retries == 2
    assert config.openai.enable_issue_polish is False
    assert config.storage.runs_root == Path("custom-runs")
