from __future__ import annotations

BACKLOG_STATE = "Backlog"
DEFAULT_DISPATCH_STATES = ("Todo", "In Progress")


def dispatchable_active_states(active_states: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for state in active_states:
        value = state.strip()
        if not value or value == BACKLOG_STATE or value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def effective_dispatch_states(active_states: list[str]) -> list[str]:
    states = dispatchable_active_states(active_states)
    if states:
        return states
    return list(DEFAULT_DISPATCH_STATES)


def required_workflow_states(
    *,
    active_states: list[str],
    handoff_state: str,
) -> list[str]:
    required: list[str] = [BACKLOG_STATE, *dispatchable_active_states(active_states)]
    normalized_handoff = handoff_state.strip()
    if normalized_handoff and normalized_handoff not in required:
        required.append(normalized_handoff)
    return required
