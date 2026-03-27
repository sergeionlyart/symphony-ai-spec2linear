# linear-bootstrap

CLI entrypoint for the `spec2linear` planning and Linear provisioning flow. The package provides:

- argument parsing for `plan`, `apply`, `resume`, `validate`, `verify`;
- config/front matter/env loading with CLI overrides;
- execution handoff into the application-layer planning, apply, resume, validate, and verify services.

## Bootstrap

Use Python 3.12 or newer. The repository root now pins `3.12` in `.python-version`.

From the repository root:

```bash
bash tools/dev/bootstrap.sh
source .venv/bin/activate
bash tools/ci/local-checks.sh
```

The root repository now uses a `uv` workspace and lockfile. Local bootstrap and CI share the same install path via `uv sync --group dev`.

For optional live dry-runs against a disposable target, use the dedicated smoke spec `docs/plan+Linear/test_spec_internal_short_link_service_smoke.md` together with a config that sets:

- `linear.team_key` to the dedicated disposable smoke team;
- `linear.disposable_team_keys` to an explicit allowlist containing that same team;
- `linear.disposable_team_approval_path` to a YAML/JSON artifact with `team_key`, `workspace_name`, `approved_at`, `approval_source`, and `safe_disposable_confirmed: true`;
- `apply --live` only from an existing `--run-id` plus a `--run-approval` artifact containing `run_id`, `spec_sha256`, `validated_plan_sha256`, `approver`, `approved_at`, and `approval_source`;
- `linear.project_status_name`, `linear.active_issue_states`, and `linear.handoff_state` to states that already exist in the target workspace.

`linear.active_issue_states` means dispatchable Symphony states only. Keep `Backlog` available in the workspace workflow, but do not include it in `active_issue_states`. `repo_paths` warnings no longer block dry-run validation, but `preflight-live` and `apply --live` still require explicit repo paths for every agent-executable task.

For acceptance smoke, keep the canonical OpenAI model/config. A lower-latency config may be useful for diagnosis, but it is not a substitute for the canonical dry-run evidence bundle and reviewed live promotion.

Operator commands:

- `spec2linear preflight-live <run_id> --run-approval <path>` for read-only live target validation;
- `spec2linear benchmark-openai --config <path> --corpus <manifest> [--repeat N] [--enforce-release-gate]` for semantic benchmark and PR gate enforcement.

Suggested release gate:

- PR / merge: semantic benchmark should pass.
- live promotion: use disposable targets plus reviewed approvals.
