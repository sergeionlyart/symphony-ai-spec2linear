# Demo notes

This example is the public, sanitized demo scenario for the repository.

## Safe path

Use fixture mode first:

```bash
spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.fixtures.yaml \
  --dry-run
```

## Why this example exists

It demonstrates:

- structured extraction from a realistic Markdown spec;
- multi-pass planning;
- deterministic validation;
- preview artifact generation;
- the shape of a review-before-live workflow.

## Expected artifacts

After a successful dry-run you should see a run directory under:

`.spec2linear/examples/short-link-service/runs/<RUN_ID>/`

Look for:

- `project_plan.validated.json`
- `validation_report.json`
- `preview.md`
- `analytics.summary.json`

## Live demo warning

The OpenAI config template and approval templates exist to show the intended live workflow.
Do not treat the template approval files as real approvals.
