from __future__ import annotations

from pathlib import Path

from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.shared.errors import InputError

REPOSITORY_ROOT = Path(__file__).resolve().parents[6]
PROMPT_FILE_NAMES = {
    "pass_a": "pass_a_requirement_extraction.system.txt",
    "pass_b": "pass_b_project_planning.system.txt",
    "pass_b1": "pass_b1_workstream_planning.system.txt",
    "pass_b2": "pass_b2_task_planning.system.txt",
    "pass_b3": "pass_b3_dependency_stitching.system.txt",
    "pass_b4": "pass_b4_workstream_repair.system.txt",
    "pass_c": "pass_c_issue_materialization.system.txt",
    "pass_d": "pass_d_critic_repair.system.txt",
}


def load_prompt_set(config: Spec2LinearConfig) -> dict[str, str]:
    prompt_root = Path(config.openai.prompt_dir)
    if not prompt_root.is_absolute():
        prompt_root = REPOSITORY_ROOT / prompt_root

    prompt_set: dict[str, str] = {}
    for pass_name, file_name in PROMPT_FILE_NAMES.items():
        path = prompt_root / file_name
        if not path.exists():
            raise InputError(f"Prompt file not found for {pass_name}: {path}")
        prompt_set[pass_name] = path.read_text(encoding="utf-8")
    return prompt_set
