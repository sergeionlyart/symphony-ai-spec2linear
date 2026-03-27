# Architecture

## Overview

The public repository currently exposes one implemented slice: `spec2linear`.

Its purpose is to transform a Markdown technical specification into a validated planning artifact bundle
and, optionally, into a provisioned Linear project that can be used downstream by human or agent workflows.

## Design principles

Core architectural choices:

- deterministic domain logic where possible;
- LLMs used for structured planning, not as an unbounded black box;
- versioned contracts between stages;
- dry-run-first workflow;
- explicit promotion from reviewed artifacts into live writes;
- persistent run artifacts for replay, audit, and recovery.

## High-level pipeline

```text
spec.md
  -> parse + front matter
  -> requirement extraction
  -> planning
  -> issue materialization
  -> critic / repair
  -> normalization
  -> deterministic validation
  -> preview artifacts
  -> optional Linear provisioning
  -> verification + manifest
```

## Layers

### `packages/contracts`
Versioned contracts and JSON Schemas for the planning pipeline.

### `packages/domain`
Deterministic parsing, normalization, preview rendering, traceability, quality audit,
and validation logic.

### `packages/application`
Orchestration of runs, lifecycle state, checkpoints, approvals, benchmark flow,
apply, verify, resume, and recovery.

### `packages/integrations-openai`
OpenAI adapter and prompt loading for structured planning passes.

### `packages/integrations-linear`
Linear transport, provisioning, resolver, pagination, and verification logic.

### `apps/linear-bootstrap`
CLI entrypoint exposed as `spec2linear`.

## Source of truth

Before live provisioning, the source of truth is the validated planning artifact bundle inside a run directory.

After live provisioning:

- Linear becomes the operational source of truth for execution state;
- the run artifacts remain the source of truth for what was planned, approved, and applied.

## Run artifacts

A typical run directory contains files such as:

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

Live flows add artifacts such as:

- `linear_mapping.json`
- `verification.json`
- `manifest.json`

## Why CLI first

The repository currently centers on a CLI because the main workflow is batch-oriented and artifact-heavy.
A thin service wrapper could be added later, but the core logic is deliberately kept independent from
transport and UI concerns.
