#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3.12}"
VENV_DIR="${VENV_DIR:-${ROOT_DIR}/.venv}"
UV_BIN="${UV_BIN:-uv}"

if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "Missing ${PYTHON_BIN}. Set PYTHON_BIN to a Python 3.12+ binary." >&2
  exit 1
fi

"${PYTHON_BIN}" - <<'PY'
import sys
if sys.version_info < (3, 12):
    raise SystemExit("Python 3.12+ is required.")
PY

if ! command -v "${UV_BIN}" >/dev/null 2>&1; then
  "${PYTHON_BIN}" -m pip install --user uv
fi

UV_CMD=("${UV_BIN}")
if ! command -v "${UV_BIN}" >/dev/null 2>&1; then
  UV_CMD=("${PYTHON_BIN}" "-m" "uv")
fi

cd "${ROOT_DIR}"
UV_PROJECT_ENVIRONMENT="${VENV_DIR}" "${UV_CMD[@]}" sync --group dev

echo "Bootstrap complete. Activate with: source ${VENV_DIR}/bin/activate"
