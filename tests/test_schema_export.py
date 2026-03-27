from __future__ import annotations

from pathlib import Path

from symphony_ai.contracts.spec2linear.export_json_schema import export_json_schemas


def test_export_json_schemas(tmp_path: Path) -> None:
    written_paths = export_json_schemas(tmp_path)

    assert written_paths
    assert (tmp_path / "spec_facts_v1.json").exists()
    assert (tmp_path / "project_plan_v1.json").exists()
