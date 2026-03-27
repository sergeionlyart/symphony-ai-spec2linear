# Snapshot export instructions

This file explains how to keep the current repository private and publish only a clean snapshot
of the current state into a brand-new public repository.

## Recommended base commit

The uploaded archive used for this review is based on:

`1e2b4bca88b782f480272d34b07fdacfe3a186f7`

This is the safest exact base to use if you want the public snapshot to match the reviewed code.
If the private repository has moved forward since that archive was created, run `git rev-parse HEAD`
in the private repository and decide whether to publish the reviewed snapshot or a newer one.

## Recommended publication strategy

**Recommended:** create a brand-new public repository from a one-commit snapshot exported with `git archive`.

Why this is the cleanest and safest option:

- it publishes only tracked files from one chosen commit;
- it drops all internal branches, tags, commit history, and deleted files;
- it avoids leaking internal commit messages and abandoned experiments;
- it makes the public repository easier to position as a curated showcase.

## Suggested public repository name

Because the current private repository already uses the umbrella name `Symphony_AI`,
a cleaner public name would be one of these:

- `symphony-ai-spec2linear`
- `symphony-ai-showcase`

`symphony-ai-spec2linear` is the clearest option because it matches the currently implemented public slice.

## Step-by-step

From the private repository:

```bash
git rev-parse HEAD
git show --stat --oneline 1e2b4bca88b782f480272d34b07fdacfe3a186f7
```

Create a new export directory:

```bash
export BASE_COMMIT=1e2b4bca88b782f480272d34b07fdacfe3a186f7
export PUBLIC_DIR=../symphony-ai-spec2linear-public

rm -rf "${PUBLIC_DIR}"
mkdir -p "${PUBLIC_DIR}"

git archive --format=tar "${BASE_COMMIT}" | tar -x -C "${PUBLIC_DIR}"
```

Copy the curated publication files into that export directory:

```bash
rsync -av /path/to/Symphony_AI_publication_pack/ "${PUBLIC_DIR}/"
```

Remove or quarantine internal-only material before the first public commit:

```bash
rm -rf "${PUBLIC_DIR}/.agent"
rm -f "${PUBLIC_DIR}/AGENTS.md"
rm -rf "${PUBLIC_DIR}/docs/task"
rm -f "${PUBLIC_DIR}/docs/codex_review.md"
```

Review the exported tree manually. Then initialize a brand-new Git repository:

```bash
cd "${PUBLIC_DIR}"
git init -b main
git add .
git commit -m "Initial public snapshot of Symphony AI spec2linear"
```

Create the new public repository and push:

```bash
git remote add origin git@github.com:<your-user-or-org>/symphony-ai-spec2linear.git
git push -u origin main
```

If you use GitHub CLI:

```bash
gh repo create <your-user-or-org>/symphony-ai-spec2linear --public --source=. --remote=origin --push
```

## Alternative options

### Option A: `git clone --depth 1`
Possible, but not ideal.
It still produces a repository derived from internal history and is less explicit than a curated one-commit export.

### Option B: `git checkout --orphan`
Also possible, but easier to do incorrectly inside the private repository.
It is simpler and safer to export into a separate directory instead.

## Final recommendation

Use `git archive` from the chosen commit into a separate directory, add the curated public files,
scrub internal-only content, create one new initial commit, and push that as a brand-new public repository.
