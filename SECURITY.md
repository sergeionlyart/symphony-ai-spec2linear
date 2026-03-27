# Security Policy

## Supported scope

This repository is an experimental showcase. Security fixes, if any, are handled on a best-effort basis.

The project should be treated as sensitive in the following areas:

- configuration and secret handling;
- live writes to external systems;
- storage of run artifacts;
- transmission of specification content to third-party LLM providers.

## Reporting a vulnerability

Please do **not** open a public GitHub issue for a suspected security problem.

Instead:

1. use GitHub private vulnerability reporting if it is enabled for the repository; or
2. contact the maintainer privately using the contact information published on the repository profile or organization page.

When reporting, please include:

- a short summary;
- affected files or commands;
- impact assessment;
- reproduction steps, if safe to share;
- whether the issue affects dry-run only, live apply only, or both.

## Disclosure expectations

Please allow reasonable time for triage and remediation before public disclosure.

## Operational security notes

- never commit real API keys, approval artifacts, or environment files;
- use disposable targets for live smoke or live demo runs;
- avoid sending sensitive specifications to the OpenAI backend without policy approval;
- review generated artifacts before promotion to live apply.
