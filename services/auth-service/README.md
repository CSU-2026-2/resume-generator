# auth-service

Сервис аутентификации и верификации JWT для распределённой системы генерации резюме (`team1`).

## Возможности
- Регистрация (`POST /api/v1/auth/register`) и вход (`POST /api/v1/auth/login`) с хешированием паролей через `bcrypt`.
- Выдача и валидация `HS256` JWT-токенов (`GET /api/v1/auth/me`, `GET|POST /api/v1/auth/verify`).
- Изолированное хранение пользователей в PostgreSQL в отдельной схеме `auth` (`auth.users`).
- Kubernetes-пробы `/health`, `/healthz`, `/ready`, `/readyz` и Prometheus-метрики `/metrics`.

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `PORT` | `8080` | HTTP-порт |
| `STORAGE_BACKEND` | `postgres` | `postgres` или `memory` (для тестов/локальной отладки) |
| `DB_HOST` | `localhost` | Хост PostgreSQL |
| `DB_PORT` | `5432` | Порт PostgreSQL |
| `DB_NAME` | `team1` | Имя базы данных |
| `DB_USER` | `team1` | Пользователь БД |
| `DB_PASSWORD` | — | Пароль БД (через Secret / OpenBao) |
| `DB_SCHEMA` | `auth` | Схема PostgreSQL |
| `JWT_SECRET` | — | Секрет подписи JWT (обязателен при `APP_ENV != test`, через Secret / OpenBao) |
| `JWT_EXPIRE_MINUTES` | `60` | Время жизни токена в минутах |
| `CORS_ORIGINS` | `*` | Разрешённые origin через запятую |

## Локальный запуск и тесты

```bash
cd services/auth-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Запуск в режиме `memory` (без БД):

```bash
STORAGE_BACKEND=memory JWT_SECRET=dev-secret uvicorn app.main:app --port 8080
```
