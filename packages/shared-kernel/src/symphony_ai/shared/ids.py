from __future__ import annotations

from datetime import datetime, timezone
import re


def build_run_id(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H-%M-%SZ")


def slugify(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.lower())
    return normalized.strip("-") or "spec2linear"


def build_import_key(service_name: str, spec_sha256: str) -> str:
    return f"{slugify(service_name)}-{spec_sha256[:8]}"
