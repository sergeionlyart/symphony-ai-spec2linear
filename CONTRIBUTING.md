# Contributing

Thank you for your interest in improving Symphony AI.

This repository is currently maintained as an experimental showcase and reference implementation.
Contributions are welcome, but changes should respect the current scope: safe planning, validation,
preview, provisioning, and verification for the `spec2linear` workflow.

## Before you start

Please read:

- `README.md`
- `DISCLAIMER.md`
- `docs/safety.md`
- `docs/operator-runbook.md`

For anything larger than a small bug fix or documentation cleanup, open an issue first so that
the change can be aligned with the current direction of the project.

## Development setup

```bash
cp .env.example .env
bash tools/dev/bootstrap.sh
source .venv/bin/activate
bash tools/ci/local-checks.sh
```

The workspace uses Python 3.12+ and `uv`.

## Contribution guidelines

Please keep changes focused and reviewable.

Prefer:

- one change per pull request;
- tests for behavior changes;
- documentation updates for user-visible changes;
- explicit handling of failure cases;
- preserving dry-run-first safety semantics.

Avoid:

- unrelated refactors bundled with behavioral changes;
- changing live-write behavior without updating `docs/safety.md`;
- adding internal-only examples, paths, or operational data;
- committing secrets, tokens, or approval artifacts generated from real environments.

## Code style

Expected conventions:

- Python 3.12+
- typed code where practical
- small functions with clear responsibilities
- deterministic domain logic where possible
- `ruff`-clean code
- `pytest` coverage for changes that affect behavior

## Testing

Run the local checks before opening a pull request:

```bash
bash tools/ci/local-checks.sh
```

If your change affects live promotion logic, update or add the relevant docs as well.

## Pull requests

A good pull request usually includes:

- a clear summary of the change;
- motivation and scope;
- test evidence;
- documentation updates when relevant;
- notes about backward-compatibility or operational impact.

Maintainers may decline changes that expand the scope too aggressively or reduce the project's
safety posture.
