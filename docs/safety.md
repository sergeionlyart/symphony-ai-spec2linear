# Safety model

This repository is designed for controlled automation, not blind autonomy.

## Core rules

1. **Dry-run first.**
   Generate and review planning artifacts before any live write.

2. **Live apply from an existing reviewed run only.**
   The intended promotion path is:
   dry-run -> review -> approval artifacts -> preflight-live -> apply --live -> verify

3. **Use disposable targets for live demos and smoke runs.**
   Live provisioning should target an explicitly approved disposable workspace or team.

4. **Verify after apply.**
   A live write is not considered complete until verification passes.

5. **Treat run artifacts as immutable evidence.**
   Do not patch validated artifacts manually. Re-run the pipeline if corrections are needed.

## Approval artifacts

Live promotion is intentionally gated by human-created approval artifacts.

The public example templates are located in:

- `examples/short-link-service/approvals/disposable-team-approval.template.yaml`
- `examples/short-link-service/approvals/run-approval.template.yaml`

## Why the workflow is strict

This project can interact with external systems and can generate structured work items from LLM output.
The safety model exists to reduce the risk of:

- promoting low-quality plans;
- writing into the wrong workspace;
- losing auditability between planning and apply;
- treating generated output as inherently trustworthy.

## Sensitive data warning

When using the OpenAI backend, specification content may be sent to a third-party LLM provider.
Do not use sensitive, regulated, or confidential material without policy approval.

## Operational recommendations

- keep `.env` files untracked;
- keep approval artifacts out of commits unless they are synthetic examples;
- review `quality_scorecard.json` and `post_repair_audit.json` before promotion;
- prefer fixture mode for demos unless a real OpenAI run is specifically needed.
