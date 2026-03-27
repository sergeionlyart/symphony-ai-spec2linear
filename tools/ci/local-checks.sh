#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

cd "${ROOT_DIR}"

ruff check --isolated \
  conftest.py \
  apps/linear-bootstrap/src \
  apps/linear-bootstrap/tests \
  packages/application/src \
  packages/application/checks \
  packages/domain/src \
  packages/contracts/src \
  packages/integrations-linear/src \
  packages/integrations-linear/checks \
  packages/integrations-openai/src \
  packages/shared-kernel/src \
  tests

OPENAI_API_KEY="${OPENAI_API_KEY:-test-openai}" \
LINEAR_API_KEY="${LINEAR_API_KEY:-test-linear}" \
SOURCE_REPO_URL="${SOURCE_REPO_URL:-https://example.invalid/repo.git}" \
python -m pytest -q \
  apps/linear-bootstrap/tests \
  packages/application/checks \
  packages/integrations-linear/checks \
  tests
