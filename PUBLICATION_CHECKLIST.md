# Public repository publication checklist

Use this checklist before creating the public snapshot.

## 1. Freeze the base revision

- Decide which commit becomes the public snapshot.
- For the uploaded archive used in this review, the snapshot base is:
  `1e2b4bca88b782f480272d34b07fdacfe3a186f7`

## 2. Export a clean snapshot

Recommended method: `git archive` into a brand-new directory.
See `SNAPSHOT_EXPORT_INSTRUCTIONS.md`.

## 3. Remove or quarantine internal-only material

Review these paths carefully before public release:

- `.agent/`
- `AGENTS.md`
- `docs/task/`
- `docs/codex_review.md`
- any internal-only corpus, reports, or customer/project references
- any files whose names still include `internal`

## 4. Sanitize documentation

Search for and remove:

- absolute local paths such as `/Users/...`
- workspace-internal names
- private ticket IDs or review notes
- real approval artifacts
- any screenshots or reports that should not be public

Suggested checks:

```bash
git grep -n "/Users/" .
git grep -n "Library/Mobile Documents" .
git grep -n "internal_" .
git grep -n "approval_source" .
```

Optional but recommended if available:

```bash
gitleaks detect
```

## 5. Replace internal examples with curated public examples

Prefer public-facing paths such as:

- `examples/short-link-service/spec.md`
- `examples/short-link-service/config.fixtures.yaml`
- `examples/short-link-service/demo-notes.md`

## 6. Add public-facing repository files

Ensure the public snapshot includes at least:

- `README.md`
- `LICENSE`
- `.env.example`
- `CONTRIBUTING.md`
- `SECURITY.md`
- `CODE_OF_CONDUCT.md`
- `ROADMAP.md`
- `DISCLAIMER.md`
- issue templates
- pull request template

## 7. Review GitHub repository settings

After pushing the public snapshot:

- set description and topics;
- enable security policy / private vulnerability reporting if desired;
- add social preview image if available;
- keep Actions scoped to safe workflows only;
- review secrets and environments.

## 8. Verify the public snapshot locally

Before pushing:

```bash
cp .env.example .env
bash tools/dev/bootstrap.sh
source .venv/bin/activate
bash tools/ci/local-checks.sh

spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.fixtures.yaml \
  --dry-run
```
