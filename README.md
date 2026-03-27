# Symphony AI

Experimental `spec.md -> validated plan -> Linear` automation showcase.

Symphony AI is a public engineering showcase for one concrete automation slice: `spec2linear`.
The current implementation turns a Markdown technical specification into structured requirements,
a validated execution plan, a dry-run preview, and optionally a provisioned Linear project plus
verification artifacts.

## What this repository is

This repository is intended to be:

- an open-source engineering reference implementation;
- a demonstration of safe LLM-assisted project planning;
- a showcase of how a modern development workflow can be automated without pretending that the result is fully productized.

This repository is **not** positioned as a general-purpose production automation platform.
Human review is part of the intended workflow.

## Current status

**Status:** experimental showcase / reference implementation.

The repository contains real code, automated tests, versioned contracts, CI checks, and controlled smoke flows.
It is suitable for study, internal demos, and controlled experiments.
It is not yet packaged as a broad community product with strong backward-compatibility guarantees.

## What is implemented now

The currently implemented slice is `spec2linear`.

High-level flow:

```text
spec.md
  -> parse + front matter extraction
  -> requirement extraction
  -> multi-pass planning
  -> issue materialization
  -> critic / repair
  -> deterministic validation
  -> preview artifacts
  -> optional Linear apply
  -> verification + manifest
```

Main capabilities:

- multi-pass planning pipeline with deterministic post-processing;
- versioned contracts and JSON Schemas under `packages/contracts`;
- dry-run-first workflow;
- run store, resume, reapply, and verification flows;
- fixture backend for deterministic demo runs;
- OpenAI backend for real planning runs;
- Linear integration for live provisioning;
- CI checks and curated benchmark/reference materials.

## Requirements

- Python 3.12+
- `uv`
- OpenAI and Linear API keys for real runs
- dummy environment values are enough for fixture-backed demo runs

The root workspace uses a `uv` monorepo layout.

## Safe local demo

The safest way to try the repository is a fixture-backed dry-run. It produces real planning
artifacts without calling OpenAI or writing to Linear.

```bash
cp .env.example .env
bash tools/dev/bootstrap.sh
source .venv/bin/activate

spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.fixtures.yaml \
  --dry-run
```

Notes:

- the provided `.env.example` already documents the required variables;
- in fixture mode, placeholder values are acceptable;
- artifacts are written under `.spec2linear/examples/short-link-service/runs/<RUN_ID>/`.

Key dry-run artifacts include:

- `requirements.json`
- `spec_preparse.json`
- `planning_context.json`
- `plan_graph.json`
- `traceability_matrix.json`
- `issue_drafts.json`
- `project_plan.validated.json`
- `validation_report.json`
- `preview.md`
- `quality_scorecard.json`
- `post_repair_audit.json`
- `artifact_checksums.json`
- `analytics.summary.json`

## Real planning and live apply

Real planning and live provisioning are intentionally more restrictive.

```bash
spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.openai.template.yaml \
  --dry-run
```

Live Linear writes are meant to happen only after a reviewed dry-run and explicit approval artifacts.

Recommended promotion sequence:

1. run a reviewed dry-run;
2. create disposable-team approval;
3. create run approval;
4. run `preflight-live`;
5. run `apply --live`;
6. run `verify`;
7. use `resume` / `reapply` only when needed.

See:

- `docs/safety.md`
- `docs/operator-runbook.md`
- `examples/short-link-service/approvals/`

## Repository layout

```text
apps/linear-bootstrap/             CLI entrypoint (`spec2linear`)
packages/application/              orchestration and run lifecycle
packages/contracts/                versioned contracts and JSON Schemas
packages/domain/                   deterministic domain logic
packages/integrations-openai/      OpenAI adapter
packages/integrations-linear/      Linear adapter
packages/shared-kernel/            shared utilities
examples/                          public demo specs and configs
docs/                              curated public documentation
tools/                             bootstrap, CI, and ops scripts
```

## Safety model

The repository is intentionally opinionated about safety:

- dry-run before live writes;
- live apply only from an existing reviewed run;
- approval artifacts required for live promotion;
- post-apply verification is part of the workflow;
- disposable target workspaces are strongly recommended;
- sensitive specifications should not be sent to third-party LLM providers without policy approval.

## Limitations and non-goals

- current scope is centered on the `spec.md -> Linear` workflow;
- live mode writes to an external system and should be treated as operationally sensitive;
- prompts and planning heuristics are opinionated and may need tuning;
- the repository is not yet optimized for arbitrary PM tools or generic agent orchestration;
- backward compatibility may change while the project is still experimental.

## Development

```bash
bash tools/dev/bootstrap.sh
source .venv/bin/activate
bash tools/ci/local-checks.sh
```

Benchmark gate example:

```bash
spec2linear benchmark-openai \
  --config docs/reference/spec2linear/spec2linear_benchmark_config.template.yaml \
  --corpus docs/reference/spec2linear/spec2linear_pr_gate_corpus.yaml \
  --enforce-release-gate
```

## Documentation

- `docs/architecture.md`
- `docs/safety.md`
- `docs/operator-runbook.md`
- `docs/prompts.md`
- `ROADMAP.md`
- `CONTRIBUTING.md`
- `DISCLAIMER.md`

## Contributing

Contributions are welcome, but this repository is still opinionated and scope-controlled.
Please read `CONTRIBUTING.md` before opening large changes.

## License

Apache License 2.0. See `LICENSE`.
