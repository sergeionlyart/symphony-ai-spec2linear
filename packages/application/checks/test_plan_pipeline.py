from __future__ import annotations

import json
from pathlib import Path

from symphony_ai.spec2linear.cli import main


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
CONTROL_SPEC_PATH = (
    REPOSITORY_ROOT
    / "docs"
    / "reference/spec2linear"
    / "short-link-service.benchmark.md"
)


def test_plan_command_writes_validated_plan_and_preview(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    config_path = tmp_path / "config.yaml"
    runs_root = tmp_path / "runs"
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
                f"  runs_root: {runs_root}",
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
    stdout = capsys.readouterr().out
    payload = json.loads(stdout)
    artifacts_dir = Path(payload["details"]["artifacts_dir"])

    assert exit_code == 0
    assert payload["command"] == "plan"
    assert payload["details"]["validation_report"]["is_valid"] is True
    assert (artifacts_dir / "requirements.json").exists()
    assert (artifacts_dir / "project_plan.json").exists()
    assert (artifacts_dir / "project_plan.validated.json").exists()
    assert (artifacts_dir / "preview.md").exists()
    assert "Short Link Service" in (artifacts_dir / "preview.md").read_text(
        encoding="utf-8"
    )
