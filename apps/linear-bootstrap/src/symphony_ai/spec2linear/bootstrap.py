from __future__ import annotations

from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from symphony_ai.application.spec2linear.apply_service import ApplyService
from symphony_ai.application.spec2linear.benchmark_service import BenchmarkService
from symphony_ai.application.spec2linear.plan_service import PlanService
from symphony_ai.application.spec2linear.resume_service import ResumeService
from symphony_ai.application.spec2linear.runtime_paths import REPOSITORY_ROOT
from symphony_ai.application.spec2linear.run_store import load_run_record
from symphony_ai.application.spec2linear.validate_service import ValidateService
from symphony_ai.application.spec2linear.verify_service import VerifyService
from symphony_ai.contracts.spec2linear.config import Spec2LinearConfig
from symphony_ai.domain.spec2linear.spec_parser import parse_spec
from symphony_ai.shared.config_loader import (
    current_environment,
    load_dotenv_file,
    load_yaml_file,
)
from symphony_ai.shared.errors import (
    ConfigError,
    InputError,
    LinearGraphQLError,
    LinearLookupError,
    LinearTransportError,
    PartialApplyError,
    Spec2LinearError,
    ValidationError,
    VerificationError,
)


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    command: str
    message: str
    config: Spec2LinearConfig | None = None
    details: dict[str, Any] | None = None


def load_config(
    config_path: Path,
    *,
    spec_path: Path | None = None,
    runs_root: str | None = None,
) -> Spec2LinearConfig:
    config_data = load_yaml_file(config_path)
    env_data = current_environment()
    env_layers: list[dict[str, str]] = []
    front_matter_data: dict[str, Any] = {}

    project_env_path = REPOSITORY_ROOT / ".env"
    if project_env_path.exists():
        env_layers.append(_safe_load_env_file(project_env_path))

    local_env_path = config_path.parent / ".env"
    if local_env_path.exists():
        env_layers.append(_safe_load_env_file(local_env_path))

    for layer in env_layers:
        env_data = {**layer, **env_data}

    if spec_path is not None and spec_path.exists():
        parsed_spec = parse_spec(spec_path.read_text(encoding="utf-8"))
        front_matter_data = parsed_spec.front_matter

    overrides: dict[str, Any] = {}
    if runs_root:
        overrides["storage"] = {"runs_root": runs_root}

    config = Spec2LinearConfig.from_sources(
        config_data=config_data,
        env_data=env_data,
        front_matter_data=front_matter_data,
        overrides=overrides,
    )
    return _resolve_config_paths(config)


def _format_config_summary(config: Spec2LinearConfig) -> str:
    return (
        f"team={config.linear.team_key} "
        f"model={config.openai.model} "
        f"storage={config.storage.dsn}"
    )


def run_command(args: Namespace) -> BootstrapResult:
    command = str(args.command)
    if command == "plan":
        config = load_config(
            Path(str(args.config)),
            spec_path=Path(str(args.spec_path)),
            runs_root=getattr(args, "runs_root", None),
        )
        result = PlanService(config).execute(
            Path(str(args.spec_path)),
            run_id=getattr(args, "run_id", None),
            import_key=getattr(args, "import_key", None),
        )
        return BootstrapResult(
            command=command,
            message=(
                f"planned `{command}` for spec `{args.spec_path}` with "
                f"{_format_config_summary(config)}"
            ),
            config=config,
            details={
                "run_id": result.run_id,
                "import_key": result.import_key,
                "artifacts_dir": str(result.artifacts_dir),
                "requirements_path": str(result.requirements_path),
                "project_plan_path": str(result.project_plan_path),
                "project_plan_validated_path": str(result.project_plan_validated_path),
                "validation_report_path": str(result.validation_report_path),
                "preview_path": str(result.preview_path),
                "validation_report": result.validation_report.to_payload(),
            },
        )

    if command == "apply":
        config = load_config(
            Path(str(args.config)),
            spec_path=Path(str(args.spec_path)),
            runs_root=getattr(args, "runs_root", None),
        )
        apply_mode = _resolve_apply_mode(args, config)
        if apply_mode == "dry-run":
            if getattr(args, "run_id", None):
                validate_result = ValidateService().execute(str(args.run_id))
                return BootstrapResult(
                    command=command,
                    message=(
                        f"dry-run `{command}` for run `{args.run_id}` with "
                        f"{_format_config_summary(config)}"
                    ),
                    config=config,
                    details={
                        "dry_run": True,
                        "steps": ["validate"],
                        **validate_result,
                    },
                )
            plan_result = PlanService(config).execute(
                Path(str(args.spec_path)),
                run_id=getattr(args, "run_id", None),
                import_key=getattr(args, "import_key", None),
            )
            return BootstrapResult(
                command=command,
                message=(
                    f"dry-run `{command}` for spec `{args.spec_path}` with "
                    f"{_format_config_summary(config)}"
                ),
                config=config,
                details={
                    "dry_run": True,
                    "steps": ["plan", "validate"],
                    "run_id": plan_result.run_id,
                    "import_key": plan_result.import_key,
                    "artifacts_dir": str(plan_result.artifacts_dir),
                    "preview_path": str(plan_result.preview_path),
                    "validation_report_path": str(plan_result.validation_report_path),
                    "validation_report": plan_result.validation_report.to_payload(),
                },
            )
        run_approval = getattr(args, "run_approval", None)
        if not getattr(args, "run_id", None):
            raise InputError(
                "apply --live requires an existing --run-id from a reviewed dry-run."
            )
        run_id = getattr(args, "run_id", None)
        load_run_record(str(run_id))
        apply_result = ApplyService().execute(
            str(run_id),
            skip_verify=bool(getattr(args, "skip_verify", False)),
            run_approval_path=Path(str(run_approval)) if run_approval else None,
        )
        return BootstrapResult(
            command=command,
            message=(
                f"applied `{command}` for spec `{args.spec_path}` with "
                f"{_format_config_summary(config)}"
            ),
            config=config,
            details=apply_result,
        )

    if command in {"resume", "reapply"}:
        resume_result = ResumeService().execute(
            str(args.run_id),
            from_phase=getattr(args, "from_phase", None) if command == "resume" else None,
            reapply_missing=(
                True if command == "reapply" else bool(getattr(args, "reapply_missing", False))
            ),
        )
        return BootstrapResult(
            command=command,
            message=f"resumed `{command}` for run `{args.run_id}`",
            config=None,
            details=resume_result,
        )

    if command == "validate":
        validate_result = ValidateService().execute(str(args.run_id))
        return BootstrapResult(
            command=command,
            message=f"validated run `{args.run_id}`",
            config=None,
            details=validate_result,
        )

    if command == "verify":
        verify_result = VerifyService().execute(str(args.run_id))
        return BootstrapResult(
            command=command,
            message=f"verified run `{args.run_id}`",
            config=None,
            details=verify_result,
        )

    if command == "preflight-live":
        run_approval = getattr(args, "run_approval", None)
        preflight_result = ApplyService().preflight(
            str(args.run_id),
            run_approval_path=Path(str(run_approval)) if run_approval else None,
        )
        return BootstrapResult(
            command=command,
            message=f"preflighted live target for run `{args.run_id}`",
            config=None,
            details=preflight_result,
        )

    if command == "benchmark-openai":
        config = load_config(
            Path(str(args.config)),
            runs_root=getattr(args, "runs_root", None),
        )
        benchmark_result = BenchmarkService(config).execute(
            corpus_path=Path(str(args.corpus)),
            repeat=int(getattr(args, "repeat", 1) or 1),
            enforce_release_gate=bool(
                getattr(args, "enforce_release_gate", False)
            ),
        )
        return BootstrapResult(
            command=command,
            message=f"benchmarked openai planning corpus `{args.corpus}`",
            config=config,
            details=benchmark_result,
        )

    return BootstrapResult(
        command=command,
        message=f"unsupported command `{command}`",
        config=None,
    )


def result_to_payload(result: BootstrapResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "command": result.command,
        "status": "ok",
        "message": result.message,
    }
    if result.config is not None:
        payload["config"] = result.config.redacted_dump()
    if result.details is not None:
        payload["details"] = result.details
    return payload


def error_to_payload(exc: Spec2LinearError, *, command: str) -> dict[str, Any]:
    payload = {
        "command": command,
        "status": "error",
        "error": {
            "category": _error_category(exc),
            "code": exc.error_code,
            "message": exc.message,
        },
    }
    if getattr(exc, "details", None):
        payload["error"]["details"] = exc.details
    return payload


def _safe_load_env_file(path: Path) -> dict[str, str]:
    try:
        return load_dotenv_file(path)
    except PermissionError:
        return {}


def _resolve_config_paths(config: Spec2LinearConfig) -> Spec2LinearConfig:
    runs_root = config.storage.runs_root
    if not runs_root.is_absolute():
        runs_root = REPOSITORY_ROOT / runs_root
    prompt_dir = config.openai.prompt_dir
    if not prompt_dir.is_absolute():
        prompt_dir = REPOSITORY_ROOT / prompt_dir
    fixtures_root = config.pipeline.fixtures_root
    if not fixtures_root.is_absolute():
        fixtures_root = REPOSITORY_ROOT / fixtures_root
    approval_path = config.linear.disposable_team_approval_path
    if approval_path is not None and not approval_path.is_absolute():
        approval_path = REPOSITORY_ROOT / approval_path
    return config.model_copy(
        update={
            "storage": config.storage.model_copy(update={"runs_root": runs_root}),
            "openai": config.openai.model_copy(update={"prompt_dir": prompt_dir}),
            "linear": config.linear.model_copy(
                update={"disposable_team_approval_path": approval_path}
            ),
            "pipeline": config.pipeline.model_copy(
                update={"fixtures_root": fixtures_root}
            ),
        }
    )


def _resolve_apply_mode(args: Namespace, config: Spec2LinearConfig) -> str:
    if bool(getattr(args, "dry_run", False)):
        return "dry-run"
    if bool(getattr(args, "live", False)):
        return "live"
    return "dry-run" if config.import_settings.dry_run_default else "live"


def _error_category(exc: Spec2LinearError) -> str:
    if isinstance(exc, InputError):
        return "input"
    if isinstance(exc, ConfigError):
        return "config"
    if isinstance(exc, ValidationError):
        return "validation"
    if exc.error_code.startswith("llm_"):
        return "openai"
    if isinstance(exc, VerificationError):
        return "verification"
    if isinstance(exc, LinearTransportError):
        return "network"
    if isinstance(exc, (LinearLookupError, LinearGraphQLError, PartialApplyError)):
        return "linear"
    return "internal"
