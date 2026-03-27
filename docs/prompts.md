# Prompt and pass model

The planning pipeline is intentionally split into several stages instead of using one giant prompt.

## Passes

### Pass A — requirement extraction

Goal: extract structured facts from the raw specification.

Typical output areas:

- service purpose;
- scope boundaries;
- API contracts;
- data model;
- security requirements;
- testing requirements;
- observability requirements;
- open questions and missing information.

### Pass B — project planning

Goal: turn extracted requirements into a structured project graph.

Typical output areas:

- milestones;
- epics / workstreams;
- leaf tasks;
- dependencies;
- priorities;
- agent suitability.

### Pass C — issue materialization

Goal: turn leaf tasks into richer issue descriptions suitable for downstream execution systems.

### Pass D — critic / repair

Goal: audit the draft plan for gaps, oversize tasks, weak testability, weak observability,
or other quality problems, then recommend repairs.

## Why the split exists

The split improves:

- traceability between input and plan;
- failure diagnosis;
- targeted retries;
- deterministic validation after generation;
- operational visibility into where the pipeline failed.

## Where prompts live

Prompt files currently live under `docs/reference/spec2linear/` and are referenced by the OpenAI integration.

## Important note

Prompts are implementation details, not a stable public compatibility guarantee.
Treat them as part of an evolving reference implementation.
