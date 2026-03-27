# Roadmap

This roadmap is intentionally pragmatic. The repository is currently an experimental showcase,
not a promise of a product roadmap.

## Current snapshot

Already implemented in the current public slice:

- multi-pass `spec2linear` planning flow;
- deterministic normalization and validation;
- versioned contracts and JSON Schemas;
- fixture backend for reproducible demos;
- OpenAI backend for real planning runs;
- Linear provisioning, verification, resume, and reapply flows;
- CI checks and smoke automation.

## Next

Short-term priorities:

- keep the public documentation curated and free of internal-only material;
- expand public examples and expected artifact bundles;
- improve packaging polish and public onboarding;
- strengthen diagnostics around planning failures and retries;
- expand deterministic tests around promotion and verification.

## Later

Medium-term directions that would make sense if the project continues:

- richer example corpus;
- more configurable policy layers;
- cleaner separation between reusable core and operational wrappers;
- optional HTTP service wrapper on top of the CLI core;
- broader support for additional planning or issue-tracking backends.

## Explicit non-goals for now

Not current priorities:

- pretending the repository is a fully autonomous development platform;
- removing human review from live promotion;
- broad productization before the current slice is stable enough.
