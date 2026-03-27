from __future__ import annotations

import argparse
from collections.abc import Sequence

from symphony_ai.shared.json import dumps_pretty_json
from symphony_ai.shared.errors import Spec2LinearError

from .bootstrap import error_to_payload, result_to_payload, run_command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spec2linear")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for command in ("plan", "apply"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("spec_path")
        subparser.add_argument("--config", required=True)
        subparser.add_argument("--run-id")
        subparser.add_argument("--import-key")
        subparser.add_argument("--runs-root")
        if command == "apply":
            subparser.add_argument("--skip-verify", action="store_true")
            subparser.add_argument("--run-approval")
            mode_group = subparser.add_mutually_exclusive_group()
            mode_group.add_argument("--dry-run", action="store_true")
            mode_group.add_argument("--live", action="store_true")

    for command in ("resume", "reapply"):
        resume_parser = subparsers.add_parser(command)
        resume_parser.add_argument("run_id")
        if command == "resume":
            resume_parser.add_argument("--from-phase")
            resume_parser.add_argument("--reapply-missing", action="store_true")

    for command in ("validate", "verify"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("run_id")

    preflight_parser = subparsers.add_parser("preflight-live")
    preflight_parser.add_argument("run_id")
    preflight_parser.add_argument("--run-approval")

    benchmark_parser = subparsers.add_parser("benchmark-openai")
    benchmark_parser.add_argument("--config", required=True)
    benchmark_parser.add_argument("--corpus", required=True)
    benchmark_parser.add_argument("--repeat", type=int, default=1)
    benchmark_parser.add_argument("--runs-root")
    benchmark_parser.add_argument("--enforce-release-gate", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = run_command(args)
    except Spec2LinearError as exc:
        print(dumps_pretty_json(error_to_payload(exc, command=str(args.command))))
        return _exit_code_for_error(exc)
    except Exception as exc:  # pragma: no cover - defensive fallback
        print(
            dumps_pretty_json(
                {
                    "command": str(args.command),
                    "status": "error",
                    "error": {
                        "category": "internal",
                        "code": "internal_error",
                        "message": str(exc),
                    },
                }
            )
        )
        return 70
    print(dumps_pretty_json(result_to_payload(result)))
    return 0


def _exit_code_for_error(exc: Spec2LinearError) -> int:
    category = error_to_payload(exc, command="spec2linear")["error"]["category"]
    return {
        "input": 64,
        "config": 78,
        "validation": 65,
        "openai": 69,
        "linear": 71,
        "network": 72,
        "verification": 73,
        "internal": 70,
    }.get(category, 70)


if __name__ == "__main__":
    raise SystemExit(main())
