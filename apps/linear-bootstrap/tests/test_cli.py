from __future__ import annotations

import json
from pathlib import Path

import pytest

from symphony_ai.shared.errors import (
    LLMAuthError,
    LLMRateLimitError,
    LLMSchemaError,
    LLMServiceError,
    LLMTimeoutError,
    LLMTransportError,
    LinearGraphQLError,
    LinearLookupError,
    LinearTransportError,
    VerificationError,
)
from symphony_ai.spec2linear.bootstrap import BootstrapResult
from symphony_ai.spec2linear import cli
from symphony_ai.spec2linear.cli import build_parser, main


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CONTROL_SPEC_PATH = (
    REPOSITORY_ROOT
    / "docs"
    / "reference/spec2linear"
    / "short-link-service.benchmark.md"
)


def test_build_parser_supports_plan_command() -> None:
    parser = build_parser()
    args = parser.parse_args(
        ["plan", "docs/spec.md", "--config", "config.yaml", "--run-id", "run-1"]
    )

    assert args.command == "plan"
    assert args.spec_path == "docs/spec.md"
    assert args.config == "config.yaml"
    assert args.run_id == "run-1"


def test_build_parser_supports_preflight_and_benchmark_commands() -> None:
    parser = build_parser()
    preflight_args = parser.parse_args(
        ["preflight-live", "run-1", "--run-approval", "approval.yaml"]
    )
    benchmark_args = parser.parse_args(
        [
            "benchmark-openai",
            "--config",
            "config.yaml",
            "--corpus",
            "corpus.yaml",
            "--repeat",
            "2",
            "--enforce-release-gate",
        ]
    )

    assert preflight_args.command == "preflight-live"
    assert preflight_args.run_id == "run-1"
    assert preflight_args.run_approval == "approval.yaml"
    assert benchmark_args.command == "benchmark-openai"
    assert benchmark_args.repeat == 2
    assert benchmark_args.enforce_release_gate is True


def test_main_prints_plan_summary(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: fixtures",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")

    exit_code = main(["plan", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["command"] == "plan"
    assert payload["status"] == "ok"
    assert "planned `plan`" in payload["message"]
    assert payload["details"]["validation_report"]["is_valid"] is True


def test_apply_uses_dry_run_default(tmp_path: Path, monkeypatch, capsys) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                "openai:",
                "  model: gpt-5.4",
                "  reasoning_effort: high",
                "linear:",
                "  team_key: CORE",
                "  active_issue_states: [Todo, In Progress]",
                "  handoff_state: Human Review",
                "storage:",
                f"  runs_root: {tmp_path / 'runs'}",
                f"  dsn: {tmp_path / '.spec2linear' / 'spec2linear.db'}",
                "import:",
                "  dry_run_default: true",
                "  max_milestones: 8",
                "  max_issues: 80",
                "pipeline:",
                "  backend: fixtures",
                "  fixtures_root: packages/application/fixtures/llm",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    monkeypatch.setenv("LINEAR_API_KEY", "test-linear")
    monkeypatch.setenv("SOURCE_REPO_URL", "https://example.invalid/repo.git")

    exit_code = main(["apply", str(CONTROL_SPEC_PATH), "--config", str(config_path)])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["status"] == "ok"
    assert payload["details"]["dry_run"] is True
    assert payload["details"]["validation_report"]["is_valid"] is True


def test_main_prints_benchmark_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "run_command",
        lambda args: BootstrapResult(
            command="benchmark-openai",
            message="benchmarked",
            config=None,
            details={"benchmark_id": "benchmark-1"},
        ),
    )

    exit_code = cli.main(
        [
            "benchmark-openai",
            "--config",
            "config.yaml",
            "--corpus",
            "corpus.yaml",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["details"]["benchmark_id"] == "benchmark-1"


def test_main_returns_stable_exit_code_for_input_error(capsys) -> None:
    exit_code = main(["validate", "missing-run"])
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 64
    assert payload["status"] == "error"
    assert payload["error"]["category"] == "input"


@pytest.mark.parametrize(
    ("error", "argv", "expected_category", "expected_exit_code"),
    [
        (
            LLMSchemaError("bad schema"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LLMTimeoutError("timeout"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LLMTransportError("network"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LLMRateLimitError("rate limit"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LLMAuthError("auth"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LLMServiceError("service"),
            ["validate", "run-1"],
            "openai",
            69,
        ),
        (
            LinearLookupError("missing team"),
            ["validate", "run-1"],
            "linear",
            71,
        ),
        (
            LinearTransportError("network"),
            ["validate", "run-1"],
            "network",
            72,
        ),
        (
            LinearGraphQLError("graphql"),
            ["validate", "run-1"],
            "linear",
            71,
        ),
        (
            VerificationError("verification"),
            ["verify", "run-1"],
            "verification",
            73,
        ),
    ],
)
def test_main_maps_spec2linear_errors_to_stable_categories(
    monkeypatch,
    capsys,
    error,
    argv,
    expected_category: str,
    expected_exit_code: int,
) -> None:
    monkeypatch.setattr(cli, "run_command", lambda args: (_ for _ in ()).throw(error))

    exit_code = cli.main(argv)
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == expected_exit_code
    assert payload["error"]["category"] == expected_category
    assert payload["error"]["code"] == error.error_code
