# profile-service

Сервис анкеты и заявок на резюме для распределённой системы генерации резюме (`team1`). Один образ запускается в двух ролях:

- **API** — `uvicorn app.main:app`: анкета пользователя, заявки на генерацию, скачивание готового резюме;
- **воркер** — `python -m app.worker`: отправляет события из outbox в Kafka и применяет результаты от `generator-service`.

## Возможности
- Анкета: `GET|PUT /api/v1/profile`. Резюме: `POST /api/v1/resumes/generate`, `GET /api/v1/resumes`, `GET /api/v1/resumes/{resume_id}`, `GET /api/v1/resumes/{resume_id}/download` — по контракту [contracts/api.md](../../contracts/api.md).
- Проверка JWT через `auth-service` (`POST /api/v1/auth/verify`): таймаут 1 с, до 2 попыток, Circuit Breaker — после 5 неудач подряд 15 с все запросы получают `503`, затем проходит один пробный.
- Событие `resume.generate` записывается в таблицу `outbox` одной транзакцией с заявкой; воркер отправляет его в Kafka и помечает отправленным только после подтверждения брокера (transactional outbox).
- Результат `resume.generated` применяется идемпотентно: повторное или позднее событие не меняет готовое резюме.
- Хранение в PostgreSQL в отдельной схеме `profile`: `profile.profiles`, `profile.resumes`, `profile.outbox`.
- Пробы `/health`, `/healthz`, `/ready`, `/readyz` и метрики Prometheus `/metrics` у обоих процессов. `/ready` API проверяет базу данных, `/ready` воркера — базу данных и Kafka.

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `PORT` | `8080` | HTTP-порт (у обоих процессов) |
| `STORAGE_BACKEND` | `postgres` | `postgres` или `memory` (для тестов и локальной отладки) |
| `DB_HOST` | `localhost` | Хост PostgreSQL |
| `DB_PORT` | `5432` | Порт PostgreSQL |
| `DB_NAME` | `team1` | Имя базы данных |
| `DB_USER` | `team1` | Пользователь БД |
| `DB_PASSWORD` | — | Пароль БД (через Secret / OpenBao) |
| `DB_SSLMODE` | `prefer` | Режим SSL-соединения с БД |
| `DB_CONNECT_TIMEOUT` | `3` | Таймаут подключения к БД, секунды |
| `DB_SCHEMA` | `profile` | Схема PostgreSQL |
| `DATABASE_URL` | — | Полная строка подключения; если задана, переменные `DB_*` не используются |
| `CORS_ORIGINS` | `*` | Разрешённые origin через запятую |
| `AUTH_BASE_URL` | `http://team1-auth-service:8080` | Адрес `auth-service` для проверки токена |
| `AUTH_VERIFY_TIMEOUT_SECONDS` | `1.0` | Таймаут одного запроса к `auth-service` |
| `AUTH_VERIFY_ATTEMPTS` | `2` | Число попыток; повтор только при таймауте, ошибке соединения или ответе 5xx |
| `AUTH_RETRY_BACKOFF_SECONDS` | `0.1` | Пауза между попытками |
| `AUTH_BREAKER_FAILURE_THRESHOLD` | `5` | Сколько неудач подряд открывают Circuit Breaker |
| `AUTH_BREAKER_RESET_TIMEOUT_SECONDS` | `15.0` | Через сколько секунд Circuit Breaker пропускает пробный запрос |
| `KAFKA_BOOTSTRAP_SERVERS` | `team1-kafka.team1-ns.svc.cluster.local:9092` | Адреса брокеров через запятую |
| `KAFKA_DELIVERY_TIMEOUT_SECONDS` | `10.0` | Срок доставки события; не подтверждённое брокером событие остаётся в outbox |
| `OUTBOX_POLL_INTERVAL_SECONDS` | `1.0` | Период опроса outbox (воркер) |
| `WORKER_ERROR_BACKOFF_SECONDS` | `5.0` | Пауза воркера после ошибки |

## Локальный запуск и тесты

```bash
cd services/profile-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Без `TEST_DATABASE_URL` и `TEST_KAFKA_BOOTSTRAP_SERVERS` тесты с PostgreSQL и Kafka пропускаются. Полный прогон — против настоящих PostgreSQL и Kafka в Docker; их параметры заданы в job `test` файла [.github/workflows/profile-service.yml](../../.github/workflows/profile-service.yml).

```bash
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:5432/team1 \
TEST_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 pytest -v
```

Запуск в режиме `memory` (без БД; адрес `auth-service` задаётся через `AUTH_BASE_URL`):

```bash
STORAGE_BACKEND=memory uvicorn app.main:app --port 8080      # API
STORAGE_BACKEND=memory python -m app.worker                  # воркер; /ready отвечает 503, пока Kafka недоступна
```
