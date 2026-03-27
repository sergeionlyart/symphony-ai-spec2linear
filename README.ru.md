# Symphony AI

Экспериментальный showcase-проект для сценария `spec.md -> validated plan -> Linear`.

Symphony AI публикуется как инженерная витрина одного конкретного среза автоматизации: `spec2linear`.
Текущая реализация превращает Markdown-спецификацию в структурированные требования,
валидированный план проекта, dry-run preview и, при необходимости, в подготовленный набор сущностей в Linear
с последующей проверкой результата.

## Что это за репозиторий

Репозиторий задуман как:

- open-source reference implementation;
- демонстрация безопасной LLM-assisted декомпозиции и планирования;
- showcase того, как можно автоматизировать ранний этап разработки без заявления о полной product-ready зрелости.

Это **не** универсальная production-платформа и не обещание полной автономности без человека.
Human review остаётся частью предусмотренного workflow.

## Текущий статус

**Статус:** experimental showcase / reference implementation.

В репозитории есть реальный код, тесты, versioned contracts, CI и контролируемые smoke-flow.
Его удобно использовать для изучения, демонстраций и контролируемых экспериментов.
Он пока не упакован как полностью зрелый community product.

## Что реализовано сейчас

Текущий реализованный slice — `spec2linear`.

Поток работы на высоком уровне:

```text
spec.md
  -> parse + front matter extraction
  -> requirement extraction
  -> multi-pass planning
  -> issue materialization
  -> critic / repair
  -> deterministic validation
  -> preview artifacts
  -> optional Linear apply
  -> verification + manifest
```

## Безопасный локальный demo-сценарий

Самый безопасный способ попробовать проект — fixture-backed dry-run.
Он создаёт реальные артефакты планирования, но не обращается к OpenAI и не пишет в Linear.

```bash
cp .env.example .env
bash tools/dev/bootstrap.sh
source .venv/bin/activate

spec2linear apply \
  examples/short-link-service/spec.md \
  --config examples/short-link-service/config.fixtures.yaml \
  --dry-run
```

Артефакты будут сохранены в `.spec2linear/examples/short-link-service/runs/<RUN_ID>/`.

## Live-режим

Реальное планирование через OpenAI и запись в Linear намеренно сделаны более строгими.

Рекомендуемая последовательность:

1. выполнить dry-run;
2. просмотреть артефакты;
3. создать approval artifacts;
4. выполнить `preflight-live`;
5. только потом запускать `apply --live`;
6. после этого выполнять `verify`.

Подробности:

- `docs/safety.md`
- `docs/operator-runbook.md`
- `examples/short-link-service/approvals/`

## Структура репозитория

```text
apps/linear-bootstrap/             CLI entrypoint (`spec2linear`)
packages/application/              orchestration и run lifecycle
packages/contracts/                versioned contracts и JSON Schemas
packages/domain/                   deterministic domain logic
packages/integrations-openai/      адаптер OpenAI
packages/integrations-linear/      адаптер Linear
packages/shared-kernel/            общие утилиты
examples/                          публичные demo-spec и config-файлы
docs/                              curated public documentation
tools/                             bootstrap, CI и ops scripts
```

## Ограничения

- текущий scope сосредоточен на workflow `spec.md -> Linear`;
- live mode пишет во внешнюю систему;
- prompts и эвристики ещё не заморожены как стабильный продуктовый контракт;
- backward compatibility может меняться, пока проект остаётся экспериментальным.

## Лицензия

Apache License 2.0. См. `LICENSE`.
