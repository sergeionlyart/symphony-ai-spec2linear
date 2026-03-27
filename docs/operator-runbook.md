# Operator runbook

This runbook is the public, curated starting point for using the repository safely.

## 1. Bootstrap

```bash
cp .env.example .env
bash tools/dev/bootstrap.sh
source .venv/bin/activate
bash tools/ci/local-checks.sh
```

## 2. Safe local dry-run

Fixture-backed demo run:

```bash
spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.fixtures.yaml \
  --dry-run
```

Expected outcome:

- a new run directory under `.spec2linear/examples/short-link-service/runs/`;
- `project_plan.validated.json`;
- `validation_report.json`;
- `preview.md`;
- `analytics.summary.json`.

## 3. Re-validate an existing run

```bash
spec2linear validate <RUN_ID>
```

## 4. Real planning dry-run

```bash
spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.openai.template.yaml \
  --dry-run
```

Review the generated artifacts before going any further.

## 5. Read-only live preflight

```bash
spec2linear preflight-live <RUN_ID> \
  --run-approval examples/short-link-service/approvals/run-approval.template.yaml
```

Use a real reviewed approval artifact for actual promotion.

## 6. Live apply

```bash
spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.openai.template.yaml \
  --run-id <RUN_ID> \
  --run-approval examples/short-link-service/approvals/run-approval.template.yaml \
  --live
```

## 7. Verify

```bash
spec2linear verify <RUN_ID>
```

## 8. Recovery helpers

```bash
spec2linear resume <RUN_ID> --reapply-missing
spec2linear reapply <RUN_ID>
```

## 9. Benchmark

```bash
spec2linear benchmark-openai \
  --config docs/reference/spec2linear/spec2linear_benchmark_config.template.yaml \
  --corpus docs/reference/spec2linear/spec2linear_pr_gate_corpus.yaml \
  --enforce-release-gate
```

## Troubleshooting pointers

- planning issue: inspect `analytics.summary.json`, `quality_scorecard.json`, and pass artifacts;
- validation issue: inspect `project_plan.validated.json` and `validation_report.json`;
- preflight issue: inspect approval artifacts and target workspace configuration;
- verification issue: inspect `verification.json`, `manifest.json`, and `linear_mapping.json`.

## Rules of thumb

- do not treat `validated` as equivalent to `safe for live`;
- do not use live mode as a shortcut around review;
- do not demo live mode against a non-disposable target.
