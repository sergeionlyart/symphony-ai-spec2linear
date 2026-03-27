---
service_name: short-link-service
repo: https://github.com/example/short-link-service
project_priority: high
project_status: Planned
tags:
  - backend
  - fastapi
  - postgresql
  - demo
symphony_profile: default
---

# Public smoke spec: Short Link Service

Этот smoke spec повторяет контрольный публичный сценарий для `spec2linear`, но намеренно не фиксирует `team_key` во front matter. Команда для live smoke должна задаваться только через внешний config, чтобы прогон шел в отдельно согласованный disposable target.

## Назначение

Нужно разработать демонстрационный сервис коротких ссылок для документации, runbooks и сервисных страниц.

Сервис должен:
- создавать короткую ссылку по длинному URL;
- выполнять редирект по короткому коду;
- возвращать карточку ссылки и статистику;
- деактивировать ссылку;
- оставаться небольшим и воспроизводимым в локальном запуске.

## Технологический контур

Для первой версии зафиксировать:
- Python 3.12;
- FastAPI;
- PostgreSQL 15;
- SQLAlchemy 2.x;
- Alembic;
- pytest;
- ruff;
- Docker и Docker Compose.

## API и поведение

Нужно реализовать:
- `POST /api/v1/links` для создания ссылки;
- `GET /api/v1/links/{id}` для чтения карточки;
- `GET /api/v1/links/{id}/stats` для чтения статистики;
- `POST /api/v1/links/{id}/deactivate` для деактивации;
- `GET /s/{code}` для публичного редиректа;
- `GET /healthz`, `GET /readyz`, `GET /metrics`.

Контракт создания ссылки:
- обязательный `target_url`;
- допускаются только `http` и `https`;
- `title` опционален;
- короткий код генерируется сервисом;
- длина кода фиксирована: 7 символов;
- код должен быть уникальным.

Контракт редиректа:
- активная ссылка возвращает `307 Temporary Redirect`;
- успешный редирект увеличивает `click_count`;
- успешный редирект обновляет `last_accessed_at`;
- отсутствующая или деактивированная ссылка возвращает `404`.

## Безопасность

- Все административные endpoint'ы `/api/v1/*` защищены одним API key в заголовке `X-API-Key`.
- Публичным остается только `GET /s/{code}`.
- Логи не должны содержать секреты и значение API key.
- `target_url` нужно валидировать и отклонять схемы, отличные от `http` и `https`.

## Модель данных

Нужна таблица `short_links` со следующими полями:
- `id` — UUID, primary key;
- `code` — строка длиной 7, unique, not null;
- `target_url` — text, not null;
- `title` — text, nullable;
- `is_active` — boolean, not null, default true;
- `click_count` — bigint, not null, default 0;
- `last_accessed_at` — timestamptz, nullable;
- `created_at` — timestamptz, not null;
- `updated_at` — timestamptz, not null.

Отдельная таблица событий переходов для первой версии не требуется.

## Бизнес-правила

- Пользователь не может передавать собственный short code.
- При коллизии генерация повторяется до 5 попыток.
- После 5 неудачных попыток сервис может вернуть `500`.
- Деактивированная ссылка не редиректит.
- `updated_at` обновляется при деактивации и успешном редиректе.

## Нефункциональные требования

- Архитектура должна оставаться небольшой и понятной.
- Приоритет — корректность, воспроизводимость и прозрачные тесты.
- Все конфигурационные параметры задаются через переменные окружения.
- Ошибки административного API возвращаются в JSON.
- Локальный запуск должен работать через Docker Compose.

## Observability и тесты

Нужно предусмотреть:
- структурированные JSON-логи;
- `request_id` в логах;
- метрики Prometheus на `/metrics`;
- счётчики HTTP-запросов, длительности запросов, созданных ссылок, успешных и неуспешных редиректов.

Обязательные тесты:
- unit tests для валидации URL, генерации short code и деактивации;
- integration tests для create/read/redirect/deactivate;
- integration tests для `/healthz` и `/readyz`;
- CI минимум: `ruff check .` и `pytest`.

## Deployment и документация

Для первой версии достаточно:
- `Dockerfile`;
- `docker-compose.yml`;
- `.env.example`;
- `README.md` с инструкцией локального запуска и переменными окружения.

## Критерии готовности

Результат считается готовым, если:
1. сервис запускается локально через Docker Compose;
2. миграции создают таблицу `short_links`;
3. создание ссылки работает;
4. редирект обновляет `click_count` и `last_accessed_at`;
5. чтение карточки и статистики работает;
6. деактивация работает;
7. деактивированная ссылка перестает редиректить;
8. `ruff check .` и `pytest` проходят;
9. сервис покрыт README и `.env.example`.
