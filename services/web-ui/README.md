# web-ui

Веб-интерфейс (SPA) сервиса генерации резюме на базе `nginxinc/nginx-unprivileged:1.27-alpine`.

## Возможности
- Вход и регистрация через `auth-service` (`/api/v1/auth/login`, `/api/v1/auth/register`, `/api/v1/auth/me`, `/api/v1/auth/verify`).
- Редактирование анкеты пользователя (`GET` / `PUT /api/v1/profile`).
- Запуск асинхронной генерации резюме (`POST /api/v1/resumes/generate`), отслеживание статуса (`GET /api/v1/resumes`), безопасный предпросмотр (`sandbox`-iframe) и скачивание (`GET /api/v1/resumes/{id}/download` или печать в PDF).
- Встроенный **мок-режим** для `profile-service` / `generator-service` (переключается в «Настройки API / Мок»), позволяющий демонстрировать весь путь пользователя автономно.
- Эндпоинты для Kubernetes: `/health`, `/healthz`, `/ready`, `/readyz` на порту `8080`.

## Локальный запуск и тесты

```bash
python3 -m unittest discover -s services/web-ui/tests -v
```

Запуск в Docker (в read-only режиме, как в Kubernetes):

```bash
docker build -t resume-generator-web-ui:local services/web-ui
docker run --rm --read-only --tmpfs /tmp -p 18081:8080 resume-generator-web-ui:local
```
