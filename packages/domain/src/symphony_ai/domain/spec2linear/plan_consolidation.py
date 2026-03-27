from __future__ import annotations

import re
from dataclasses import dataclass

from symphony_ai.contracts.spec2linear.plan_graph import PlanGraphV1, Task
from symphony_ai.contracts.spec2linear.planning_context import PlanningContextV1

from .service_profile import classify_service_archetype, target_leaf_issue_band


@dataclass(frozen=True, slots=True)
class _ClusterSpec:
    cluster_id: str
    kind: str
    keywords: tuple[str, ...]
    title_en: str
    title_ru: str
    summary_en: str
    summary_ru: str
    goal_en: str
    goal_ru: str
    deliverable_en: str
    deliverable_ru: str
    done_when_en: str
    done_when_ru: str


_CLUSTERS: tuple[_ClusterSpec, ...] = (
    _ClusterSpec(
        cluster_id="review_runtime_contracts",
        kind="review",
        keywords=(
            "mistral",
            "ocr",
            "contract",
            "cost",
            "pricing",
            "routing",
            "fallback",
            "стоим",
            "стоимости",
            "формул",
            "маршрут",
            "threshold",
            "порог",
        ),
        title_en="Finalize OCR/runtime contract, cost model, and routing decisions",
        title_ru="Утвердить OCR/runtime контракт, cost model и routing-решения",
        summary_en="Bundle provider contract, pricing, and routing decisions into one review package.",
        summary_ru="Собрать provider contract, pricing и routing decisions в один review package.",
        goal_en="Remove fragmented runtime decisions before implementation begins.",
        goal_ru="Снять фрагментированные runtime-решения до начала реализации.",
        deliverable_en="Approved OCR/provider contract, pricing, and routing decision package",
        deliverable_ru="Утверждённый пакет OCR/provider contract, pricing и routing решений",
        done_when_en="The team has approved the bundled OCR/runtime decision package.",
        done_when_ru="Команда утвердила объединённый пакет OCR/runtime решений.",
    ),
    _ClusterSpec(
        cluster_id="review_local_policy",
        kind="review",
        keywords=(
            "toolchain",
            "overwrite",
            "resume",
            "naming",
            "collision",
            "format",
            "конверт",
            "имя",
            "коллиз",
            "filesystem",
            "перезап",
        ),
        title_en="Finalize local output, toolchain, and filesystem policy",
        title_ru="Утвердить локальную output/toolchain и filesystem policy",
        summary_en="Bundle local conversion, naming, overwrite, and log policy into one review package.",
        summary_ru="Собрать локальные conversion, naming, overwrite и log policy в один review package.",
        goal_en="Lock down local execution policy before feature implementation fans out.",
        goal_ru="Зафиксировать локальную execution policy до разветвления feature-реализации.",
        deliverable_en="Approved local toolchain and output policy package",
        deliverable_ru="Утверждённый пакет локального toolchain и output policy",
        done_when_en="The team has approved the bundled local execution policy package.",
        done_when_ru="Команда утвердила объединённый пакет локальной execution policy.",
    ),
    _ClusterSpec(
        cluster_id="feature_io_planning",
        kind="task",
        keywords=(
            "discovery",
            "mirror",
            "output planning",
            "path planner",
            "planner выходных",
            "выходных путей",
            "директорий",
            "mirror-структур",
        ),
        title_en="Build discovery and output planning flow",
        title_ru="Собрать discovery и output planning flow",
        summary_en="Combine input discovery and output planning into one bounded work package.",
        summary_ru="Объединить input discovery и output planning в один bounded work package.",
        goal_en="Plan files and output layout in one consistent execution step.",
        goal_ru="Планировать входные файлы и output layout в одном согласованном execution step.",
        deliverable_en="Integrated discovery and output planning flow",
        deliverable_ru="Интегрированный discovery и output planning flow",
        done_when_en="The CLI can discover inputs and derive stable output paths in one flow.",
        done_when_ru="CLI умеет в одном flow обнаруживать входы и строить стабильные output paths.",
    ),
    _ClusterSpec(
        cluster_id="feature_format_adapters",
        kind="task",
        keywords=(
            ".docx",
            ".pdf",
            ".doc",
            "direct adapter",
            "conversion adapter",
            "ocr classification",
            "fallback",
            "direct normalization",
            "fallback signal",
        ),
        title_en="Build format adapters for local normalization",
        title_ru="Собрать format adapters для local normalization",
        summary_en="Combine document format adapters into one bounded local normalization package.",
        summary_ru="Объединить document format adapters в один bounded package для local normalization.",
        goal_en="Support the required document formats without splitting the work into ceremonial fragments.",
        goal_ru="Поддержать нужные document formats без церемониальной фрагментации работ.",
        deliverable_en="Integrated format adapter package for local normalization",
        deliverable_ru="Интегрированный пакет format adapters для local normalization",
        done_when_en="The required local format adapters work as one coherent package.",
        done_when_ru="Нужные локальные format adapters работают как один связный package.",
    ),
    _ClusterSpec(
        cluster_id="feature_execution_controls",
        kind="task",
        keywords=(
            "logger",
            "manifest",
            "report",
            "dry-run",
            "resume",
            "exit-code",
            "логир",
            "артефакт",
            "отчёт",
        ),
        title_en="Build execution controls, logging, and report artifacts",
        title_ru="Собрать execution controls, logging и report artifacts",
        summary_en="Combine run logging, report artifacts, dry-run, and resume semantics into one operational package.",
        summary_ru="Объединить run logging, report artifacts, dry-run и resume semantics в один operational package.",
        goal_en="Keep operator-facing run behavior coherent instead of splitting it into ceremonial tasks.",
        goal_ru="Сделать operator-facing run behavior целостным, а не разбитым на церемониальные задачи.",
        deliverable_en="Integrated execution control and reporting package",
        deliverable_ru="Интегрированный пакет execution control и reporting",
        done_when_en="The CLI exposes coherent run control, logging, and reporting behavior.",
        done_when_ru="CLI предоставляет цельное поведение для run control, logging и reporting.",
    ),
    _ClusterSpec(
        cluster_id="task_validation_package",
        kind="task",
        keywords=("fixture", "integration", "test", "corpus", "validation", "фикстур", "тест", "валидац"),
        title_en="Build fixture corpus and integration validation",
        title_ru="Собрать fixture corpus и integration validation",
        summary_en="Combine test corpus and integration validation into one bounded validation package.",
        summary_ru="Объединить test corpus и integration validation в один bounded validation package.",
        goal_en="Validate the local CLI with one coherent test package.",
        goal_ru="Провалидировать локальный CLI единым связным test package.",
        deliverable_en="Fixture corpus and integration validation package",
        deliverable_ru="Пакет fixture corpus и integration validation",
        done_when_en="The local CLI is covered by a coherent fixture and integration validation package.",
        done_when_ru="Локальный CLI покрыт единым пакетом fixture и integration validation.",
    ),
)


def consolidate_plan_graph(
    plan_graph: PlanGraphV1,
    *,
    planning_context: PlanningContextV1,
) -> PlanGraphV1:
    archetype = classify_service_archetype(
        title=plan_graph.project.title,
        summary=plan_graph.project.summary,
        planning_context=planning_context,
    )
    _, max_leaf_tasks = target_leaf_issue_band(archetype=archetype)
    if archetype not in {"cli_internal_utility", "orchestrator_cli"}:
        return plan_graph
    if len(plan_graph.tasks) <= max_leaf_tasks:
        return plan_graph

    groups: dict[tuple[str, str, str], list[Task]] = {}
    for task in plan_graph.tasks:
        cluster = _match_cluster(task)
        if cluster is None:
            continue
        group_key = (cluster.cluster_id, task.milestone_ref, task.parent_temp_id)
        groups.setdefault(group_key, []).append(task)

    merge_groups = [
        sorted(items, key=lambda item: (item.order, item.temp_id))
        for items in groups.values()
        if len(items) > 1
    ]
    if not merge_groups:
        return plan_graph

    merge_groups.sort(key=lambda items: (items[0].order, items[0].temp_id))
    tasks = list(plan_graph.tasks)
    merged_any = False

    for group in merge_groups:
        current_by_id = {task.temp_id: task for task in tasks}
        ordered_group = [
            current_by_id[item.temp_id]
            for item in group
            if item.temp_id in current_by_id
        ]
        if len(ordered_group) <= 1:
            continue
        anchor = ordered_group[0]
        cluster = _match_cluster(anchor)
        if cluster is None:
            continue
        merged = _merge_group(ordered_group, cluster=cluster)
        replacements = {
            item.temp_id: anchor.temp_id
            for item in ordered_group
        }
        removed_ids = {
            item.temp_id
            for item in ordered_group
            if item.temp_id != anchor.temp_id
        }

        candidate_tasks: list[Task] = []
        for task in tasks:
            if task.temp_id in removed_ids:
                continue
            candidate = merged if task.temp_id == anchor.temp_id else task
            candidate_tasks.append(
                candidate.model_copy(
                    update={
                        "dependencies": _rewrite_dependencies(
                            candidate.dependencies,
                            replacements,
                            self_id=candidate.temp_id,
                        )
                    }
                )
            )

        if _has_dependency_cycle(candidate_tasks):
            continue
        tasks = candidate_tasks
        merged_any = True

    if not merged_any:
        return plan_graph

    planning_assumptions = list(plan_graph.planning_assumptions)
    note = (
        "Deterministic consolidation merged related simple-local-CLI work packages "
        "to avoid ceremonial over-decomposition."
    )
    if note not in planning_assumptions:
        planning_assumptions.append(note)

    return plan_graph.model_copy(
        update={
            "tasks": tasks,
            "planning_assumptions": planning_assumptions,
        }
    )


def _merge_group(tasks: list[Task], *, cluster: _ClusterSpec) -> Task:
    anchor = tasks[0]
    merged_title = _pick_language(cluster.title_en, cluster.title_ru, anchor.title)
    merged_summary = _pick_language(cluster.summary_en, cluster.summary_ru, anchor.title)
    merged_goal = _pick_language(cluster.goal_en, cluster.goal_ru, anchor.title)
    merged_deliverable = _pick_language(
        cluster.deliverable_en,
        cluster.deliverable_ru,
        anchor.title,
    )
    merged_done_when = _pick_language(
        cluster.done_when_en,
        cluster.done_when_ru,
        anchor.title,
    )
    return anchor.model_copy(
        update={
            "title": merged_title,
            "summary": merged_summary,
            "goal": merged_goal,
            "deliverable": merged_deliverable,
            "scope_in": _unique(
                item for task in tasks for item in task.scope_in
            ),
            "scope_out": _unique(
                item for task in tasks for item in task.scope_out
            ),
            "acceptance_criteria": _unique(
                item for task in tasks for item in task.acceptance_criteria
            ),
            "validation_steps": _unique(
                item for task in tasks for item in task.validation_steps
            ),
            "done_when": merged_done_when,
            "dependencies": _unique(
                dependency
                for task in tasks
                for dependency in task.dependencies
                if dependency not in {item.temp_id for item in tasks}
            ),
            "priority": min(task.priority for task in tasks),
            "labels": _unique(
                item for task in tasks for item in task.labels
            ),
            "agent_executable": any(task.agent_executable for task in tasks),
            "human_reason": next(
                (
                    task.human_reason
                    for task in tasks
                    if task.human_reason
                ),
                anchor.human_reason,
            ),
            "repo_paths_hint": _unique(
                item for task in tasks for item in task.repo_paths_hint
            ),
            "risk_flags": _unique(
                item for task in tasks for item in task.risk_flags
            ),
            "order": min(task.order for task in tasks),
        }
    )


def _rewrite_dependencies(
    dependencies: list[str],
    replacements: dict[str, str],
    *,
    self_id: str,
) -> list[str]:
    rewritten = [
        replacements.get(item, item)
        for item in dependencies
    ]
    return _unique(item for item in rewritten if item != self_id)


def _has_dependency_cycle(tasks: list[Task]) -> bool:
    graph = {
        task.temp_id: list(task.dependencies)
        for task in tasks
        if task.kind in {"task", "review"}
    }
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visited:
            return False
        if node in visiting:
            return True
        visiting.add(node)
        for dependency in graph.get(node, []):
            if visit(dependency):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)


def _match_cluster(task: Task) -> _ClusterSpec | None:
    title = " ".join([task.title, task.summary]).lower()
    tokens = set(re.findall(r"[a-zа-я0-9._-]+", title))
    for cluster in _candidate_clusters(task):
        if task.kind != cluster.kind:
            continue
        if any(_matches_keyword(keyword, text=title, tokens=tokens) for keyword in cluster.keywords):
            return cluster
    return None


def _candidate_clusters(task: Task) -> tuple[_ClusterSpec, ...]:
    labels = {label.lower() for label in task.labels}
    if "type/test" in labels or "area/testing" in labels:
        return tuple(item for item in _CLUSTERS if item.cluster_id == "task_validation_package")
    if task.kind == "review" or "type/review" in labels:
        return tuple(item for item in _CLUSTERS if item.kind == "review")
    if "type/docs" in labels or "area/docs" in labels:
        return ()
    return tuple(
        item
        for item in _CLUSTERS
        if item.kind == task.kind and item.cluster_id != "task_validation_package"
    )


def _matches_keyword(keyword: str, *, text: str, tokens: set[str]) -> bool:
    normalized = keyword.lower().strip()
    if not normalized:
        return False
    if any(char in normalized for char in (" ", "/", ".")):
        return normalized in text
    if normalized in tokens:
        return True
    if len(normalized) >= 4:
        return any(token.startswith(normalized) for token in tokens)
    return False


def _pick_language(english: str, russian: str, reference_text: str) -> str:
    if re.search(r"[А-Яа-яЁё]", reference_text):
        return russian
    return english


def _unique(items) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        ordered.append(item)
    return ordered
