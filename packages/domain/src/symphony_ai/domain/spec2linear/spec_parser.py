from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

import yaml

from symphony_ai.contracts.spec2linear.spec_preparse import (
    SpecPreparseSectionV1,
    SpecPreparseV1,
    SpecRequirementCategory,
    SpecRequirementV1,
)


@dataclass(frozen=True, slots=True)
class ParsedSpec:
    front_matter: dict[str, Any]
    normalized_markdown: str
    section_index: list[str]
    section_summaries: list[str]
    preparse: SpecPreparseV1


_CATEGORY_HINTS: tuple[tuple[SpecRequirementCategory, tuple[str, ...]], ...] = (
    ("purpose", ("purpose", "назнач", "цель", "overview", "goal")),
    ("scope", ("scope", "in scope", "область", "responsibility", "функц")),
    ("out_of_scope", ("out of scope", "не входит", "non-goal", "не делаем", "out-of-scope")),
    ("api", ("api", "endpoint", "interface", "контракт", "http", "cli")),
    ("data", ("data", "schema", "entity", "storage", "данн", "таблиц", "model")),
    ("integration", ("integration", "provider", "third-party", "внешн", "sdk", "api client")),
    ("nfr", ("nfr", "performance", "latency", "sla", "throughput", "non-functional")),
    ("security", ("security", "auth", "permission", "abuse", "безопас", "audit")),
    ("deployment", ("deploy", "runtime", "ops", "environment", "infra", "release", "delivery")),
    ("testing", ("test", "validation", "qa", "smoke", "fixture", "провер", "приемк")),
    ("constraint", ("constraint", "limitation", "must", "долж", "огранич", "нельзя")),
    ("assumption", ("assumption", "допущ", "предполаг", "assume")),
    ("open_question", ("open question", "unknown", "decision", "question", "нужно решить")),
)

_SMOKE_OPERATIONAL_MARKERS = (
    "front matter",
    "team key",
    "team_key",
    "config.live",
    "config live",
    "disposable linear team",
    "live smoke",
    "smoke-spec",
)


def _split_front_matter(markdown_text: str) -> tuple[dict[str, Any], str]:
    if not markdown_text.startswith("---\n"):
        return {}, markdown_text

    _, _, remainder = markdown_text.partition("---\n")
    front_matter_text, delimiter, body = remainder.partition("\n---\n")
    if not delimiter:
        return {}, markdown_text

    loaded = yaml.safe_load(front_matter_text) or {}
    if not isinstance(loaded, dict):
        raise TypeError("Front matter must be a mapping when provided")
    return loaded, body.lstrip("\n")


def _extract_headings(markdown_text: str) -> list[str]:
    return [
        match.group("title").strip()
        for match in re.finditer(
            r"(?m)^(?P<marks>#{1,6})\s+(?P<title>.+?)\s*$",
            markdown_text,
        )
    ]


def _category_for_heading(title: str) -> SpecRequirementCategory:
    return _category_for_section(title, "")


def _clean_text(value: str) -> str:
    compact = re.sub(r"[*_`>#]+", " ", value)
    compact = re.sub(r"\s+", " ", compact)
    return compact.strip()


def _normalize_heading_title(title: str) -> str:
    normalized = re.sub(r"^\s*\d+(?:[.)]\d+)*[.)]?\s+", "", title.strip())
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def _split_sections(markdown_text: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"(?m)^#{1,6}\s+(.+?)\s*$", markdown_text))
    sections: list[tuple[str, str]] = []
    if not matches:
        intro = _clean_text(markdown_text)
        if intro:
            sections.append(("Purpose", intro))
        return sections
    intro = _clean_text(markdown_text[: matches[0].start()])
    if intro:
        sections.append(("Purpose", intro))
    for index, match in enumerate(matches):
        title = _normalize_heading_title(_clean_text(match.group(1)))
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown_text)
        body = _clean_text(markdown_text[start:end])
        sections.append((title, body))
    return sections


def _extract_section_items(content: str) -> list[str]:
    raw_lines = [line.strip() for line in content.splitlines()]
    bullets = [
        _clean_text(re.sub(r"^(?:[-*+]|\d+\.)\s+", "", line))
        for line in raw_lines
        if re.match(r"^(?:[-*+]|\d+\.)\s+", line)
    ]
    if bullets:
        return [item for item in bullets if item]
    numbered_chunks = [
        _clean_text(re.sub(r"^\d+\.\s+", "", chunk))
        for chunk in re.split(r"\s+(?=\d+\.\s+)", content)
        if re.match(r"^\d+\.\s+", chunk.strip())
    ]
    if numbered_chunks:
        return [item for item in numbered_chunks if item][:6]
    return [
        _clean_text(chunk)
        for chunk in re.split(r"(?<=[.!?])\s+", content)
        if _clean_text(chunk)
    ][:6]


def _category_for_section(
    title: str,
    content: str,
) -> SpecRequirementCategory:
    lowered_title = _normalize_heading_title(title).lower()
    lowered_body = _clean_text(content).lower()[:400]
    combined = " ".join(part for part in (lowered_title, lowered_body) if part)
    if _is_operational_smoke_instruction(combined):
        return "constraint"
    if any(token in combined for token in ("не входит", "out of scope", "non-goal")):
        return "out_of_scope"
    if any(token in combined for token in ("допущ", "предполаг", "assumption", "assume")):
        return "assumption"
    if any(token in combined for token in ("огранич", "constraint", "limitation", "must", "нельзя")):
        return "constraint"
    for category, hints in _CATEGORY_HINTS:
        if any(hint in combined for hint in hints):
            return category
    return "other"


def _is_operational_smoke_instruction(combined: str) -> bool:
    return any(marker in combined for marker in _SMOKE_OPERATIONAL_MARKERS)


def _classification_basis(
    title: str,
    content: str,
) -> list[str]:
    lowered = " ".join((_normalize_heading_title(title).lower(), _clean_text(content).lower()[:400]))
    matches: list[str] = []
    for category, hints in _CATEGORY_HINTS:
        for hint in hints:
            if hint in lowered:
                matches.append(f"{category}:{hint}")
    return matches[:6]


def _build_preparse(markdown_text: str) -> SpecPreparseV1:
    sections: list[SpecPreparseSectionV1] = []
    requirements: list[SpecRequirementV1] = []
    category_counts: dict[str, int] = {}
    for index, (title, content) in enumerate(_split_sections(markdown_text), start=1):
        category = _category_for_section(title, content)
        section_id = f"SEC-{index:02d}"
        items = _extract_section_items(content)
        sections.append(
            SpecPreparseSectionV1(
                section_id=section_id,
                title=title,
                normalized_title=_normalize_heading_title(title),
                category=category,
                content=content,
                bullets=items,
                classification_basis=_classification_basis(title, content),
            )
        )
        for item in items or ([content] if content else []):
            text = _clean_text(item)
            if not text:
                continue
            requirement_category = _category_for_section(title, text)
            count = category_counts.get(requirement_category, 0) + 1
            category_counts[requirement_category] = count
            requirements.append(
                SpecRequirementV1(
                    requirement_id=f"{requirement_category.upper()}-{count:03d}",
                    category=requirement_category,
                    source_section_id=section_id,
                    text=text,
                    keywords=sorted(
                        {
                            token
                            for token in re.findall(r"[a-zа-я0-9._-]+", text.lower())
                            if len(token) > 2
                        }
                    )[:12],
                )
            )
    category_distribution = {
        category: count for category, count in sorted(category_counts.items())
    }
    return SpecPreparseV1(
        sections=sections,
        requirements=requirements,
        category_distribution=category_distribution,
    )


def compact_preparse_for_pass_b(preparse: SpecPreparseV1) -> dict[str, object]:
    sections = [
        {
            "section_id": section.section_id,
            "title": section.title,
            "normalized_title": section.normalized_title,
            "category": section.category,
            "bullets": section.bullets[:4],
            "classification_basis": section.classification_basis[:4],
        }
        for section in preparse.sections[:20]
    ]
    requirements = [
        {
            "requirement_id": requirement.requirement_id,
            "category": requirement.category,
            "source_section_id": requirement.source_section_id,
            "text": requirement.text,
            "keywords": requirement.keywords[:8],
        }
        for requirement in preparse.requirements[:80]
    ]
    return {
        "schema_version": preparse.schema_version,
        "category_distribution": preparse.category_distribution,
        "sections": sections,
        "requirements": requirements,
    }


def parse_spec(markdown_text: str) -> ParsedSpec:
    front_matter, body = _split_front_matter(markdown_text)
    headings = _extract_headings(body)
    preparse = _build_preparse(body)
    return ParsedSpec(
        front_matter=front_matter,
        normalized_markdown=body,
        section_index=headings,
        section_summaries=[
            f"{section.category}:{section.title}" for section in preparse.sections[:6]
        ],
        preparse=preparse,
    )
