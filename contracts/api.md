# Контракты API и событий команды `team1`

Документ фиксирует границы ответственности, HTTP-контракты и формат событий Kafka для сервиса генерации резюме (`web-ui → auth-service → profile-service → Kafka → generator-service`).

---

## 1. Топология сервисов и маршрутизация

| Компонент | Внутренний адрес в `team1-ns` | Префикс через Ingress / Gateway | Зона ответственности |
|---|---|---|---|
| `web-ui` | `http://team1-web-ui:80` | `/` | SPA: вход, регистрация, анкета резюме, запуск генерации, скачивание |
| `auth-service` | `http://team1-auth-service:8080` | `/api/v1/auth/*` | Регистрация, логин, выдача и сетевая проверка JWT (`HS256`) |
| `profile-service` | `http://team1-profile-service:8080` | `/api/v1/profile*`, `/api/v1/resumes*` | Анкета пользователя, продюсер задач в Kafka, Retry / Circuit Breaker / fallback |
| `generator-service` | `http://team1-generator-service:8080` | — (внутренний) | Консьюмер Kafka, рендеринг резюме, HPA / graceful shutdown |

### Разделение общей БД PostgreSQL (`team1`)
Чтобы сервисы не конфликтовали по таблицам в общей БД `team1`:
- `auth-service` использует схему **`auth`** (таблица `auth.users`).
- `profile-service` рекомендуется использовать схему **`profile`** (например, `profile.profiles`, `profile.resumes`).

### Единые инфраструктурные эндпоинты каждого сервиса
- `GET /health` и `GET /healthz` → `200 OK` (`{"status": "ok"}`) — liveness probe.
- `GET /ready` и `GET /readyz` → `200 OK` (или `503 Service Unavailable`, если нет связи с БД/брокером) — readiness probe.
- `GET /metrics` → метрики в формате Prometheus (опционально, реализовано в `auth-service`).

---

## 2. Контракт `auth-service` (реализован в `services/auth-service`)

Полная OpenAPI 3.1 спецификация: [openapi-auth.yaml](./openapi-auth.yaml).

### 2.1. Регистрация: `POST /api/v1/auth/register`

Request:
```json
{
  "email": "ivan@example.com",
  "password": "StrongPassword123",
  "full_name": "Иван Петров"
}
```

Response `201 Created`:
```json
{
  "access_token": "<jwt>",
  "token_type": "bearer",
  "expires_in": 3600,
  "user": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "email": "ivan@example.com",
    "full_name": "Иван Петров",
    "role": "user",
    "created_at": "2026-12-13T07:00:00Z"
  }
}
```

Ошибки:
- `409 Conflict`: `{"detail": "User with this email already exists"}`
- `422 Unprocessable Entity`: невалидный email, пароль короче 8 символов или длиннее 72 байт UTF-8, пустое имя.

### 2.2. Вход: `POST /api/v1/auth/login`

Request:
```json
{
  "email": "ivan@example.com",
  "password": "StrongPassword123"
}
```

Response `200 OK`: аналогичен `201 Created` (возвращает `access_token`, `token_type`, `expires_in`, `user`).

Ошибки:
- `401 Unauthorized`: `{"detail": "Invalid email or password"}`

### 2.3. Текущий пользователь: `GET /api/v1/auth/me`

Header: `Authorization: Bearer <jwt>`

Response `200 OK`:
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "email": "ivan@example.com",
  "full_name": "Иван Петров",
  "role": "user",
  "created_at": "2026-12-13T07:00:00Z"
}
```

Ошибки:
- `401 Unauthorized`: отсутствует заголовок, токен невалиден или истёк.

### 2.4. Сетевая проверка токена: `GET /api/v1/auth/verify` и `POST /api/v1/auth/verify`

> [!IMPORTANT]
> Этот эндпоинт предназначен для межсервисного вызова из `profile-service` по сети (с коротким HTTP timeout, Retry и Circuit Breaker), в том числе для Chaos Mesh эксперимента **`network delay profile → auth`**.

Вариант `GET /api/v1/auth/verify`:
- Header: `Authorization: Bearer <jwt>`

Вариант `POST /api/v1/auth/verify`:
- Передаётся JSON `{"token": "<jwt>"}` **или** заголовок `Authorization: Bearer <jwt>`.

Response `200 OK`:
```json
{
  "valid": true,
  "user_id": "550e8400-e29b-41d4-a716-446655440000",
  "email": "ivan@example.com",
  "full_name": "Иван Петров",
  "role": "user",
  "exp": 1797152400
}
```

Ошибки:
- `401 Unauthorized`: токен отсутствует, повреждён, подпись неверна или срок действия истёк.

### 2.5. Формат JWT claims
Алгоритм: `HS256` (общий `JWT_SECRET` берётся из Secret / OpenBao).
```json
{
  "sub": "550e8400-e29b-41d4-a716-446655440000",
  "email": "ivan@example.com",
  "full_name": "Иван Петров",
  "role": "user",
  "iss": "auth-service",
  "jti": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "iat": 1797148800,
  "exp": 1797152400
}
```

---

## 3. Ожидаемый контракт `profile-service` (для участника №3 и `web-ui`)

Все эндпоинты ниже требуют заголовок `Authorization: Bearer <jwt>`. `profile-service` проверяет токен через `auth-service` (`POST /api/v1/auth/verify` или `GET /api/v1/auth/verify`) с таймаутом и Circuit Breaker (при открытом Circuit Breaker допускается fallback — например, локальная верификация JWT с тем же секретом или кэш/деградация `503`).

### 3.1. Прочитать анкету: `GET /api/v1/profile`

Response `200 OK` (если анкета ещё не заполнена — возвращать пустые значения или `404`):
```json
{
  "user_id": "550e8400-e29b-41d4-a716-446655440000",
  "full_name": "Иван Петров",
  "title": "Backend Engineer (Python / Kubernetes)",
  "email": "ivan@example.com",
  "phone": "+7 900 123-45-67",
  "location": "Челябинск",
  "summary": "Опыт разработки распределённых сервисов, CI/CD и Kubernetes.",
  "experience": [
    {
      "company": "Acme Corp",
      "role": "Python Developer",
      "period": "2024 — настоящее время",
      "description": "Разработка микросервисов на FastAPI, Kafka и PostgreSQL."
    }
  ],
  "education": [
    {
      "institution": "ЧелГУ",
      "degree": "Магистратура, Прикладная информатика",
      "period": "2025 — 2027"
    }
  ],
  "skills": ["Python", "FastAPI", "PostgreSQL", "Kafka", "Kubernetes", "Helm"],
  "links": [
    {
      "label": "GitHub",
      "url": "https://github.com/example"
    }
  ],
  "updated_at": "2026-12-13T07:10:00Z"
}
```

### 3.2. Сохранить анкету: `PUT /api/v1/profile`

Request: объект с теми же полями (`full_name`, `title`, `email`, `phone`, `location`, `summary`, `experience`, `education`, `skills`, `links`).
Response `200 OK`: сохранённый объект анкеты.

### 3.3. Запустить генерацию резюме: `POST /api/v1/resumes/generate`

Request:
```json
{
  "template": "modern",
  "format": "html"
}
```
*(Поддерживаемые форматы на выбор: `html`, `markdown`.)*

Response `202 Accepted` (или `201 Created`):
```json
{
  "resume_id": "c7a9f2d4-1234-4abc-8def-112233445566",
  "status": "queued",
  "template": "modern",
  "format": "html",
  "created_at": "2026-12-13T07:12:00Z"
}
```

### 3.4. Список резюме пользователя: `GET /api/v1/resumes`

Response `200 OK`:
```json
{
  "items": [
    {
      "resume_id": "c7a9f2d4-1234-4abc-8def-112233445566",
      "status": "ready",
      "template": "modern",
      "format": "html",
      "created_at": "2026-12-13T07:12:00Z",
      "updated_at": "2026-12-13T07:12:03Z"
    }
  ]
}
```

### 3.5. Статус и предпросмотр резюме: `GET /api/v1/resumes/{resume_id}`

Response `200 OK`:
```json
{
  "resume_id": "c7a9f2d4-1234-4abc-8def-112233445566",
  "status": "ready",
  "template": "modern",
  "format": "html",
  "content": "<!doctype html>...",
  "created_at": "2026-12-13T07:12:00Z",
  "updated_at": "2026-12-13T07:12:03Z",
  "error": null
}
```
Статусы жизненного цикла: `queued` → `processing` → `ready` | `failed`.

### 3.6. Скачивание резюме: `GET /api/v1/resumes/{resume_id}/download`

Response `200 OK`:
- `Content-Type: text/html; charset=utf-8` (или `text/markdown; charset=utf-8`, `application/pdf`)
- `Content-Disposition: attachment; filename="resume-<resume_id>.html"`

---

## 4. Рекомендуемые события Kafka (для участников №3 и №4)

### Топик `resume.generate` (`profile-service` → `generator-service`)
Key: `user_id`
```json
{
  "event_id": "uuid",
  "resume_id": "c7a9f2d4-1234-4abc-8def-112233445566",
  "user_id": "550e8400-e29b-41d4-a716-446655440000",
  "template": "modern",
  "format": "html",
  "profile": {
    "full_name": "Иван Петров",
    "title": "Backend Engineer",
    "email": "ivan@example.com",
    "phone": "+7 900 123-45-67",
    "location": "Челябинск",
    "summary": "...",
    "experience": [],
    "education": [],
    "skills": [],
    "links": []
  },
  "requested_at": "2026-12-13T07:12:00Z"
}
```

### Топик `resume.generated` (`generator-service` → `profile-service`)
Key: `resume_id`
```json
{
  "event_id": "uuid",
  "resume_id": "c7a9f2d4-1234-4abc-8def-112233445566",
  "user_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "ready",
  "format": "html",
  "content": "<!doctype html>...",
  "error": null,
  "generated_at": "2026-12-13T07:12:03Z"
}
```
