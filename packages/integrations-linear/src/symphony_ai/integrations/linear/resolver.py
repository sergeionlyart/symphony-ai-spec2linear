from __future__ import annotations

import json
import re
from hashlib import sha256
from typing import Any

from symphony_ai.shared.errors import LinearLookupError

METADATA_PATTERN = re.compile(r"<!--\s*spec2linear:(?P<payload>\{.*?\})\s*-->", re.DOTALL)
COLOR_PALETTE = [
    "#4F46E5",
    "#0F766E",
    "#B45309",
    "#BE185D",
    "#1D4ED8",
    "#047857",
    "#9333EA",
    "#EA580C",
]


def resolve_team(workspace_data: dict[str, Any], team_key: str) -> dict[str, Any]:
    for team in workspace_data.get("teams", {}).get("nodes", []):
        if str(team["key"]) == team_key:
            return team
    raise LinearLookupError(f"Linear team not found for key `{team_key}`.")


def resolve_project_status_id(
    workspace_data: dict[str, Any],
    status_name: str,
) -> str:
    if not status_name:
        raise LinearLookupError("Linear project status name must not be empty.")
    for status in workspace_data.get("projectStatuses", {}).get("nodes", []):
        if str(status["name"]) == status_name:
            return str(status["id"])
    raise LinearLookupError(f"Linear project status not found for name `{status_name}`.")


def infer_state_type(name: str) -> str:
    normalized = name.strip().lower()
    if normalized in {"done", "completed"}:
        return "completed"
    if normalized in {"canceled", "cancelled"}:
        return "canceled"
    if normalized in {"backlog", "spec required"}:
        return "backlog"
    if normalized in {"todo", "planned"}:
        return "unstarted"
    return "started"


def stable_color(name: str) -> str:
    total = sum(ord(char) for char in name)
    return COLOR_PALETTE[total % len(COLOR_PALETTE)]


def attach_metadata(markdown: str, metadata: dict[str, Any]) -> str:
    body = METADATA_PATTERN.sub("", markdown).rstrip()
    comment = f"<!-- spec2linear:{json.dumps(metadata, sort_keys=True)} -->"
    if not body:
        return comment
    return f"{body}\n\n{comment}"


def parse_metadata(markdown: str) -> dict[str, Any]:
    match = METADATA_PATTERN.search(markdown or "")
    if match is None:
        return {}
    payload = json.loads(match.group("payload"))
    if not isinstance(payload, dict):
        return {}
    return payload


def payload_sha256(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(encoded).hexdigest()


def project_slug_from_url(url: str) -> str | None:
    if not url:
        return None
    parts = [segment for segment in url.rstrip("/").split("/") if segment]
    if not parts:
        return None
    return parts[-1]
