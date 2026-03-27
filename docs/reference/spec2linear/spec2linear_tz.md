# Техническое задание: инструмент автоматического импорта .md-ТЗ в Linear

## 1. Общие сведения

### 1.1. Наименование

Рабочее наименование: **spec2linear**.

### 1.2. Назначение

Инструмент предназначен для автоматического преобразования текстового технического задания на микросервис в формате Markdown в структурированный проект в Linear, пригодный для дальнейшего исполнения через контур Linear → Symphony.

### 1.3. Цель разработки

Снизить ручные затраты на старт проекта и обеспечить единый автоматизированный сценарий:

1. получить `spec.md`;
2. декомпозировать его через LLM;
3. нормализовать структуру проекта;
4. автоматически создать проект и задачи в Linear;
5. передать результат в виде структуры, пригодной для Symphony.

## 2. Область применения

Инструмент применяется для:

- запуска новых микросервисов;
- формализации проектного бэклога из текстового ТЗ;
- подготовки структурированных задач для агентного coding loop;
- стандартизации постановки задач в Linear.

## 3. Формат реализации

На первом этапе система реализуется как:

- Python-пакет;
- CLI-приложение;
- набор доменных модулей;
- адаптеры OpenAI API и Linear GraphQL API.

HTTP-обертка допускается как второй этап и не входит в обязательный объем MVP.

## 4. Входные данные

## 4.1. Обязательные входные данные

1. Файл `spec.md`.
2. Конфигурационный файл `config.yaml`.
3. Переменные окружения с секретами:
   - `OPENAI_API_KEY`
   - `LINEAR_API_KEY`

## 4.2. Допустимая структура `spec.md`

Markdown-файл может содержать:

- YAML front matter;
- произвольное тело Markdown;
- заголовки и подзаголовки;
- списки требований;
- блоки с API, данными, ограничениями, NFR.

## 4.3. Минимальный `config.yaml`

```yaml
openai:
  model: gpt-5.4
  reasoning_effort: high

linear:
  endpoint: https://api.linear.app/graphql
  team_key: DEMO
  project_status_name: Planned
  active_issue_states: [Todo, In Progress]
  handoff_state: Human Review
  create_missing_labels: true

storage:
  backend: sqlite
  dsn: ./.spec2linear/spec2linear.db

import:
  dry_run_default: true
  max_milestones: 8
  max_issues: 80
```

## 5. Выходные данные

## 5.1. Основной результат

В Linear должен быть создан проект, содержащий:

- project;
- project description;
- milestones;
- issues;
- labels/tags;
- priorities;
- states;
- dependencies;
- структуру, пригодную для Symphony.

## 5.2. Технические артефакты

После успешного запуска инструмент должен сформировать:

- `requirements.json`
- `project_plan.json`
- `project_plan.validated.json`
- `linear_mapping.json`
- `preview.md`
- `manifest.json`

## 5.3. Содержимое `manifest.json`

```json
{
  "run_id": "2026-03-19T12-00-00Z",
  "import_key": "demo-billing-public-example",
  "spec_sha256": "...",
  "linear": {
    "project_id": "...",
    "project_slug": "...",
    "team_key": "DEMO",
    "active_states": ["Todo", "In Progress"],
    "handoff_state": "Human Review"
  }
}
```

## 6. Общий пайплайн

Система должна реализовывать следующие этапы:

1. Прием входного `.md`-файла.
2. Парсинг front matter и Markdown-структуры.
3. Извлечение структурированных требований через LLM.
4. Построение плана проекта через LLM.
5. Генерация детализированных issue bodies.
6. Нормализация результата в `ProjectPlan`.
7. Валидация и lint.
8. Формирование preview.
9. Создание сущностей в Linear.
10. Проверка созданной структуры.
11. Формирование manifest для Symphony.

## 7. Состав модулей

## 7.1. `ingest`

Функции:

- загрузка `spec.md`;
- проверка существования файла;
- чтение текста;
- расчет SHA-256;
- создание `run_id`.

## 7.2. `spec_parser`

Функции:

- разбор YAML front matter;
- извлечение заголовков и секций;
- нормализация Markdown;
- подготовка `SpecFactsInput`.

## 7.3. `llm_requirements`

Функции:

- вызов LLM для извлечения требований;
- получение объекта `SpecFacts` по JSON Schema.

Ожидаемые поля `SpecFacts`:

- `service_name`
- `business_goal`
- `responsibilities`
- `api_contracts`
- `data_entities`
- `external_integrations`
- `non_functional_requirements`
- `security_requirements`
- `deployment_requirements`
- `testing_requirements`
- `out_of_scope`
- `assumptions`

## 7.4. `llm_planner`

Функции:

- построение milestones;
- построение epics/workstreams;
- построение leaf tasks;
- генерация зависимостей;
- генерация приоритетов;
- классификация задач на `agent_executable` / `human_only`.

## 7.5. `llm_issue_writer`

Функции:

- генерация финального Markdown-описания задач;
- приведение описания к стандартному шаблону исполнения.

## 7.6. `normalizer`

Функции:

- приведение всех LLM-выходов к схеме `ProjectPlan`;
- нормализация имен, меток и состояний;
- dedupe похожих задач;
- построение топологического порядка.

## 7.7. `validator`

Функции:

- schema validation;
- dependency graph validation;
- completeness checks;
- Symphony compatibility checks;
- quality score.

## 7.8. `renderer`

Функции:

- построение `preview.md`;
- вывод summary в CLI;
- генерация сухого плана до записи в Linear.

## 7.9. `linear_client`

Функции:

- GraphQL queries/mutations;
- resolve team/state/label/project status;
- create/update project;
- create milestones;
- create issues;
- create issue relations;
- post-apply verification.

## 7.10. `run_store`

Функции:

- хранение run metadata;
- хранение JSON-артефактов;
- хранение mapping temp_id -> linear_id;
- поддержка resume/retry.

## 7.11. `cli`

Обязательные команды:

- `spec2linear plan path/to/spec.md --config config.yaml`
- `spec2linear apply path/to/spec.md --config config.yaml`
- `spec2linear resume <run_id>`
- `spec2linear validate <run_id>`
- `spec2linear verify <run_id>`

## 8. Формат LLM-обработки

## 8.1. Общие требования

- использовать Structured Outputs;
- ответы модели должны строго соответствовать JSON Schema;
- свободный текст без схемы не допускается как промежуточный контракт;
- все LLM-вызовы должны логироваться с `run_id`, `model`, `stage`.

## 8.2. Этапы LLM-обработки

### Этап A — `SpecFacts`

LLM должен построить структуру требований.

### Этап B — `PlanGraph`

LLM должен вернуть:

- summary проекта;
- milestones;
- epics;
- tasks;
- dependencies;
- priorities;
- acceptance criteria;
- validation steps;
- done when;
- labels;
- suitability for Symphony.

### Этап C — `IssueDescriptionDraft`

LLM должен сформировать issue body по шаблону:

```md
## Context
## Goal
## Scope
## Deliverable
## Acceptance Criteria
## Validation
## Dependencies
## Done When
```

### Этап D — `Critic`

LLM должен проверить:

- нет ли пропущенных обязательных треков;
- достаточно ли задач для поставки работающего микросервиса;
- нет ли крупных или расплывчатых задач;
- пригодны ли leaf-task для агентного исполнения.

## 9. Формат нормализации задач

## 9.1. Каноническая схема issue

Каждая нормализованная задача должна содержать:

- `temp_id`
- `kind` (`epic` | `task` | `review`)
- `parent_temp_id`
- `title`
- `description_md`
- `state_name`
- `priority`
- `labels[]`
- `milestone_ref`
- `dependencies[]`
- `agent_executable`
- `acceptance_criteria[]`
- `validation_steps[]`
- `done_when`
- `repo_paths[]` (опционально)
- `risk_flags[]` (опционально)

## 9.2. Правила нормализации

1. Названия задач — краткие, императивные, без воды.
2. Labels переводятся в lowercase kebab-case либо `group/value`.
3. Приоритеты маппятся в Linear scale.
4. Зависимости должны образовывать DAG.
5. Parent issues не должны быть dispatch-единицами для Symphony.
6. Human-only задачи не должны попадать в `active_states`.
7. У каждой leaf-task должен быть один явный deliverable.
8. Acceptance criteria должны быть проверяемыми.
9. Validation steps должны быть выполнимы в repo/harness-контуре.

## 10. Правила создания сущностей в Linear

## 10.1. Общие принципы

Интеграция с Linear должна выполняться через GraphQL API.

MCP не является обязательной частью данного инструмента и в MVP не используется как основной write-path.

## 10.2. Правила создания проекта

Инструмент должен:

1. Resolve `team_id` по `team_key`.
2. Resolve `project_status_id` по имени статуса.
3. Создать project со следующими полями:
   - `name`
   - `description`
   - `teamIds`
   - `priority`
   - `statusId`
   - `labelIds` только если разрешено конфигом
4. Сохранить `project_id` и `project_slug`.

## 10.3. Правила создания milestones

Для каждого milestone должны быть заданы:

- `name`
- `description`
- `projectId`
- `targetDate` при наличии

Milestones создаются до issues.

## 10.4. Правила создания issues

Для каждого issue должны быть определены:

- `teamId`
- `projectId`
- `projectMilestoneId` при наличии
- `parentId` при наличии
- `title`
- `description`
- `stateId`
- `priority`
- `labelIds`

## 10.5. Правила создания зависимостей

После создания всех issue должны быть созданы relations:

- relation type: `blocks`
- направление: `A blocks B`

Зависимости создаются отдельной фазой после того, как доступны все `linear_issue_id`.

## 10.6. Правила статусов

Для MVP вводятся следующие правила:

- `epic` / parent issue → `Backlog`
- `task` + `agent_executable=true` → `Todo`
- `task` + `agent_executable=false` → `Backlog`
- terminal status → `Done` / `Canceled`

## 10.7. Правила тегов

В MVP теги реализуются как issue labels.

Обязательные label-группы:

- `type/*`
- `exec/*`
- `area/*`

Примеры:

- `type/epic`
- `type/task`
- `exec/agent`
- `exec/human`
- `area/api`
- `area/db`
- `area/infra`
- `area/testing`
- `area/observability`

Project labels отдельным feature flag больше не управляются: текущий адаптер пишет issue labels и не поддерживает отдельный режим записи project labels.

## 11. Обязательные поля и атрибуты результата

### 11.1. Обязательно для проекта

- название;
- описание;
- team association;
- project priority;
- project status;
- slug, сохраненный в manifest.

### 11.2. Обязательно для milestone

- название;
- описание;
- принадлежность project.

### 11.3. Обязательно для issue

- title;
- description;
- team;
- state;
- priority;
- project link;
- milestone link либо явное отсутствие;
- labels;
- dependency metadata;
- `agent_executable` в нормализованной модели.

## 12. Требования к совместимости с Symphony

Система должна создавать задачи так, чтобы Symphony мог:

- читать их из одного `project_slug`;
- фильтровать по `active_states`;
- видеть priority;
- видеть `blocked_by` через issue relations;
- использовать issue description как контекст выполнения;
- переводить issue в handoff state после работы.

### 12.1. Обязательные требования к issue body

Каждый agent-executable issue обязан содержать:

- контекст;
- цель;
- границы работ;
- ожидаемый deliverable;
- acceptance criteria;
- validation commands;
- done when.

### 12.2. Ограничения

- Symphony-friendly должны быть только leaf issues;
- human-only issues не должны импортироваться в active states;
- parent issues не должны использоваться как единицы агентного исполнения.

## 13. Логирование

## 13.1. Общие требования

Логи должны быть структурированными и содержать:

- `timestamp`
- `run_id`
- `stage`
- `event`
- `level`
- `duration_ms`
- `entity_type`
- `entity_temp_id`
- `linear_id` при наличии
- `error_code` при наличии

## 13.2. Обязательные события

- загрузка файла;
- начало и завершение LLM-stage;
- ошибка schema parsing;
- ошибка validation;
- создание project;
- создание milestone;
- создание issue;
- создание relation;
- verify completed;
- resume started;
- run completed.

## 14. Обработка ошибок

## 14.1. Классы ошибок

- `input_error`
- `config_error`
- `llm_schema_error`
- `llm_quality_error`
- `normalization_error`
- `linear_lookup_error`
- `linear_transport_error`
- `linear_graphql_error`
- `partial_apply_error`
- `verification_error`

## 14.2. Поведение при ошибках

- при ошибке до Linear-write — run завершается без побочных эффектов;
- при ошибке на фазе Linear-write — сохраняется checkpoint;
- повторный запуск через `resume` продолжает с последней незавершенной фазы;
- при GraphQL partial success инструмент обязан анализировать `errors` и не считать HTTP 200 эквивалентом успеха;
- при rate limit/5xx используется retry с backoff.

## 15. Требования к повторному запуску

## 15.1. Idempotency

Инструмент обязан поддерживать повторный запуск без создания дубликатов.

Основа идентификации:

- `import_key`
- `spec_sha256`
- сохраненный `linear_mapping.json`

## 15.2. Режимы повторного запуска

1. `resume`
   - продолжение прерванного запуска.

2. `reapply`
   - повторная попытка создать отсутствующие сущности.

3. `plan-only`
   - генерация нового плана без записи в Linear.

## 15.3. Ограничения MVP

В MVP не требуется:

- автоматическое удаление старых issue;
- destructive sync;
- merge существующих проектов без явного `--adopt-existing`.

## 16. Нефункциональные требования

## 16.1. Технологические требования

- Python 3.12+
- type hints обязательно
- Pydantic v2 для внутренних схем
- pytest для тестов
- JSON logs
- конфигурация через YAML + env

## 16.2. Надежность

- каждый этап должен быть изолирован;
- все промежуточные артефакты должны сохраняться;
- частично успешный run должен быть возобновляем;
- операции записи должны быть фазовыми.

## 16.3. Безопасность

- API keys только через env;
- Linear key должен быть ограничен по команде/правам, если workspace это позволяет;
- не логировать секреты;
- не передавать в LLM секреты из config/env.

## 17. Требования к тестированию

## 17.1. Unit tests

Обязательны тесты на:

- parser;
- normalizer;
- DAG validation;
- status mapping;
- priority mapping;
- label normalization;
- manifest generation.

## 17.2. Fixture tests

Нужно подготовить набор входных `spec.md` фикстур:

- простой CRUD-сервис;
- интеграционный микросервис с внешними API;
- сервис с миграциями БД;
- сервис с сильными NFR.

## 17.3. Integration tests

Обязательны:

- smoke test against test Linear workspace/team;
- dry-run validation;
- create -> verify -> resume сценарий.

## 18. Критерии готовности

Система считается готовой, если выполняются все условия ниже.

### 18.1. Функциональная готовность

- инструмент принимает `.md` файл;
- строит `SpecFacts`;
- строит `ProjectPlan`;
- проходит deterministic validation;
- создает в Linear project + milestones + issues + dependencies;
- формирует manifest для Symphony.

### 18.2. Качество результата

- не менее 95% сущностей из validated plan успешно созданы в Linear;
- все зависимости созданы корректно;
- все agent-executable задачи имеют state, compatible with Symphony;
- все leaf tasks имеют deliverable + acceptance criteria + validation.

### 18.3. Операционная готовность

- есть dry-run режим;
- есть resume режим;
- есть структурированные логи;
- есть post-apply verification;
- повторный запуск не плодит дубликаты.

## 19. Что входит в MVP

### Входит

- CLI
- OpenAI decomposition
- structured outputs
- ProjectPlan normalization
- validator/linter
- GraphQL import в Linear
- manifest для Symphony
- dry-run / apply / resume

### Не входит

- веб-интерфейс;
- полноценный HTTP-сервис;
- destructive sync;
- auto-webhooks orchestration;
- глубокое обновление уже существующего проекта;
- автогенерация repository `WORKFLOW.md`.

## 20. Желаемый результат внедрения

После выполнения инструмента пользователь должен получить:

1. готовый Linear project;
2. milestones и структурированные задачи внутри него;
3. корректные зависимости, приоритеты и labels;
4. `project_slug` и import manifest;
5. проект, который можно подключать к Symphony без ручной переработки структуры задач.
