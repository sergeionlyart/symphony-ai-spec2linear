# Архитектура решения: Spec.md → LLM → Linear → Symphony

## 1. Назначение

Инструмент должен принимать текстовое ТЗ на микросервис в формате Markdown, декомпозировать его в структуру проекта, нормализовать результат и автоматически создавать полностью оформленный проект в Linear так, чтобы далее задачи могли исполняться в контуре Linear → Symphony.

## 2. Рекомендуемый формат реализации

Оптимальный вариант для первого рабочего этапа:

- ядро как Python-пакет с доменной логикой;
- CLI как основной способ запуска;
- тонкий HTTP-слой как второй этап, поверх того же ядра.

### Почему не отдельный скрипт

Одноразовый скрипт быстро станет хрупким: появятся повторные запуски, частичные ошибки, dry-run, повторная синхронизация, журналирование и необходимость воспроизводить import-run.

### Почему не начинать сразу с полноценного сервиса

Для первого рабочего этапа это даст лишнюю инфраструктурную нагрузку. Вход у задачи файловый, а не интерактивный. Основной сценарий удобно решается CLI-командой или запуском из CI.

### Итоговое решение на этапе MVP

`spec2linear` как Python CLI-инструмент с внутренними адаптерами:

- `openai_adapter`
- `linear_graphql_adapter`
- `run_store`
- `planner`
- `normalizer`
- `validator`
- `renderer`
- `importer`

## 3. Высокоуровневая схема

```text
spec.md
  -> Ingest
  -> Parse + extract front matter
  -> LLM Requirement Extraction
  -> LLM Project Planning
  -> Normalization to ProjectPlan
  -> Deterministic validation / lint
  -> Dry-run preview artifacts
  -> Linear provisioning
  -> Post-apply verification
  -> Symphony manifest output
```

## 4. Ключевая архитектурная идея

Нужно разделить систему на два контура:

1. **Контур планирования и импорта**
   - читает `spec.md`;
   - строит `ProjectPlan`;
   - проверяет его;
   - переносит сущности в Linear.

2. **Контур исполнения**
   - Symphony читает уже созданный проект из Linear;
   - берет только те issue, которые годятся для агентного исполнения;
   - запускает coding loop.

Symphony в этой схеме не планировщик. Планировщик находится до него.

## 5. Source of truth

### До записи в Linear

Source of truth — канонический JSON-документ `ProjectPlan`.

Он хранится в run-store и содержит:

- хэш исходного `spec.md`;
- извлеченные требования;
- milestones;
- parent issues / leaf issues;
- зависимости;
- атрибуты совместимости с Symphony;
- mapping временных идентификаторов.

### После записи в Linear

- **Linear** становится источником оперативного статуса исполнения;
- **run-store** остается источником правды для импорт-логики, повторного запуска и reconciliation.

## 6. Где хранить промежуточную структуру

Для MVP:

- `runs/<run_id>/spec.raw.md`
- `runs/<run_id>/requirements.json`
- `runs/<run_id>/project_plan.json`
- `runs/<run_id>/project_plan.validated.json`
- `runs/<run_id>/linear_mapping.json`
- `runs/<run_id>/preview.md`
- `runs/<run_id>/manifest.json`

Плюс lightweight metadata store:

- SQLite по умолчанию;
- затем можно вынести в PostgreSQL или MongoDB без изменения доменной схемы.

### Зачем это нужно

- idempotent rerun;
- audit trail;
- resume после частичной ошибки;
- diff между версиями плана;
- контроль того, что именно было отправлено в Linear.

## 7. Pipeline по шагам

## 7.1. Прием входа

Вход:

- `spec.md`
- runtime config (`config.yaml` + env)

Опционально во front matter Markdown:

```yaml
---
service_name: billing-service
team_key: DEMO
repo: git@github.com:org/billing-service.git
project_priority: high
project_status: planned
tags: [backend, fastapi, payments]
symphony_profile: default
---
```

Если front matter нет, обязательные организационные значения берутся из `config.yaml`.

## 7.2. Parse / preprocessing

Из Markdown извлекаются:

- front matter;
- заголовки и секции;
- списки требований;
- нефункциональные требования;
- внешние интеграции;
- явные ограничения;
- артефакты поставки.

Результат: `SpecFacts`.

## 7.3. LLM-декомпозиция

LLM работает не в один проход, а в несколько.

### Pass A — Requirement extraction

Извлекает структурированные факты:

- назначение микросервиса;
- границы ответственности;
- API / контракты;
- data model;
- инфраструктурные требования;
- тестовые требования;
- observability;
- security;
- deployment assumptions;
- out-of-scope.

### Pass B — Project planning

Строит иерархию:

- project summary;
- milestones;
- epics/workstreams;
- leaf tasks;
- зависимости;
- приоритеты;
- критерии готовности;
- agent suitability.

### Pass C — Issue materialization

Для каждой leaf-task генерирует готовое описание issue в формате Markdown.

### Pass D — Critic / repair

Отдельный проход проверяет:

- нет ли пропусков;
- нет ли слишком крупных задач;
- есть ли тесты / observability / CI / migrations / docs, если они нужны;
- каждая ли задача исполнима;
- хватает ли информации для Symphony.

## 7.4. Нормализация

Все LLM-результаты приводятся к внутренней схеме `ProjectPlan v1`.

### Структура `ProjectPlan`

```json
{
  "schema_version": "1.0",
  "import_key": "demo-billing-public-example",
  "spec_sha256": "...",
  "project": {
    "title": "Billing Service",
    "description_md": "...",
    "team_key": "DEMO",
    "priority": 2,
    "status_name": "Planned",
    "tags": ["backend", "payments"]
  },
  "milestones": [
    {
      "temp_id": "MS1",
      "name": "Foundation",
      "description_md": "...",
      "target_date": null,
      "order": 10
    }
  ],
  "issues": [
    {
      "temp_id": "EPIC-1",
      "kind": "epic",
      "parent_temp_id": null,
      "title": "Bootstrap service skeleton",
      "description_md": "...",
      "state_name": "Backlog",
      "priority": 2,
      "labels": ["type/epic"],
      "milestone_ref": "MS1",
      "dependencies": [],
      "agent_executable": false,
      "acceptance_criteria": ["..."],
      "validation_steps": []
    },
    {
      "temp_id": "TASK-1",
      "kind": "task",
      "parent_temp_id": "EPIC-1",
      "title": "Create FastAPI app skeleton",
      "description_md": "...",
      "state_name": "Todo",
      "priority": 2,
      "labels": ["type/task", "exec/agent", "area/api"],
      "milestone_ref": "MS1",
      "dependencies": [],
      "agent_executable": true,
      "acceptance_criteria": ["..."],
      "validation_steps": ["pytest", "ruff check"]
    }
  ]
}
```

## 7.5. Валидация и lint

После нормализации включается deterministic-check слой.

### Минимальные проверки

- все `temp_id` уникальны;
- зависимости ссылаются только на существующие issue;
- dependency graph — DAG;
- milestone references валидны;
- у leaf-task есть deliverable;
- у leaf-task есть acceptance criteria;
- у `agent_executable=true` есть validation steps;
- у human-only задач статус не активен для Symphony;
- parent issues не должны быть dispatch-целью для Symphony;
- количество задач не превышает заданный лимит;
- названия и label names приведены к нормализованному формату.

### Дополнительные проверки качества

- leaf task затрагивает ограниченное число областей кода;
- в задаче один основной результат;
- критерии готовности проверяемы;
- нет дубликатов и почти-дубликатов;
- задачи можно упорядочить топологически.

Если lint не пройден — Linear не вызывается.

## 7.6. Dry-run preview

Перед записью в Linear инструмент формирует артефакты preview:

- Markdown-резюме проекта;
- список milestones;
- список issue по milestone;
- таблицу зависимостей;
- список задач, которые попадут под Symphony.

Режимы запуска:

- `plan` — только план и preview;
- `apply` — запись в Linear;
- `resume` — продолжение после сбоя.

## 7.7. Provisioning в Linear

Последовательность создания сущностей:

1. Resolve team, workflow states, labels, project statuses.
2. Создать проект.
3. Создать milestones.
4. Создать parent issues.
5. Создать leaf issues.
6. Создать issue relations типа `blocks`.
7. Проставить labels, priorities, states.
8. Выполнить read-after-write verification.
9. Сохранить `project_slug` и mapping.

## 8. Как маппить сущности в Linear

### Project

На основе `ProjectPlan.project` создается:

- project name;
- project description;
- project priority;
- project status;
- team association.

### Milestones

Каждый этап проекта становится `Project Milestone`.

### Epics / workstreams

Реализуются как parent issues.

### Исполняемые задачи

Реализуются как leaf issues.

### Dependencies

Реализуются через issue relations типа `blocks`.

### Tags

Для MVP теги реализуются как **issue labels**.

Project labels — optional feature flag. Их стоит включать только если в workspace уже есть устоявшаяся таксономия project labels.

## 9. Правила совместимости с Symphony

Это ключевая часть.

### 9.1. Какие задачи Symphony должен подхватывать

Только leaf issues, у которых:

- `agent_executable=true`;
- state входит в `active_states`;
- описание содержит исполнимый контекст;
- нет запрещающих label;
- parent issue не требуется для выполнения.

### 9.2. Рекомендуемая политика статусов

Для dedicated team:

- `Backlog`
- `Todo`
- `In Progress`
- `Human Review`
- `Done`
- `Canceled`

#### Назначение

- parent issues → `Backlog`
- human-only leaf issues → `Backlog`
- agent-executable leaf issues → `Todo`
- агент в работе → `In Progress`
- handoff от агента → `Human Review`
- завершено → `Done`

### 9.3. Почему blocked tasks можно оставлять в `Todo`

Symphony умеет учитывать blockers. Поэтому все агентные leaf-issues можно импортировать в `Todo`, а запуск будет происходить только для тех, чьи blockers уже терминальны.

Это избавляет от дополнительной автоматики по переводу `Blocked -> Todo`.

### 9.4. Что должно быть внутри issue description

В описание issue нужно помещать не свободный текст, а шаблон исполнения:

```md
## Context
...

## Goal
...

## Scope
...

## Deliverable
...

## Acceptance Criteria
- [ ] ...
- [ ] ...

## Validation
```bash
pytest
ruff check
```

## Dependencies
- blocked by: TASK-01

## Done When
...
```

Именно issue description должен быть carrier-поверхностью для Symphony.

## 10. Контроль качества декомпозиции

Надежная схема для MVP:

1. Structured output от LLM
2. LLM-critic
3. deterministic lint
4. dry-run preview
5. post-apply verification

### Практическое правило

Инструмент не должен писать в Linear “красивые, но пустые” задачи.

Нельзя считать валидной задачу, если у нее нет:

- конкретного артефакта на выходе;
- проверяемого acceptance criteria;
- понятного validation step;
- ясного состояния для Symphony.

## 11. Повторный запуск и idempotency

Инструмент должен быть повторно запускаемым.

### Основа idempotency

- `import_key`
- `spec_sha256`
- `linear_mapping.json`
- phase-based execution

### Правила

- повторный `apply` с тем же `import_key` не создает дубликаты;
- уже созданные milestone/issue переиспользуются по mapping;
- при частичном падении запуск продолжается с последней незавершенной фазы;
- удаление сущностей из Linear в MVP не выполняется автоматически;
- destructive reconciliation — только второй этап.

## 12. Почему эта схема практична

- минимально достаточна для запуска;
- не требует сразу поднимать отдельный control plane;
- дает audit trail;
- не путает роли планировщика и оркестратора исполнения;
- делает Linear рабочим execution-board;
- готовит проект в формате, который Symphony реально может читать.

## 13. Что делать сразу, а что позже

### Сразу

- Python package + CLI
- OpenAI Structured Outputs
- canonical `ProjectPlan`
- deterministic linter
- GraphQL import в Linear
- read-after-write verification
- Symphony manifest output

### Позже

- HTTP service поверх ядра
- webhooks для drift detection
- project labels как полноценный механизм
- шаблоны project/import profiles
- partial reconcile/update existing project
- интеграция с repository `WORKFLOW.md`
- quality evals на наборе реальных ТЗ
