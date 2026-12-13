# Сервис генерации резюме (команда `team1`, МИТ-201)

Учебный распределённый проект по курсу «Проектирование и разработка распределённых программных систем».  
Пользователь заходит на сайт, регистрируется, заполняет анкету с опытом и навыками, запускает генерацию резюме и скачивает готовый файл.

## Как устроена система

```text
web-ui (браузер)
  ├── /api/v1/auth/*      ──▶ auth-service      ──▶ PostgreSQL (схема auth)
  └── /api/v1/profile*,   ──▶ profile-service   ──▶ PostgreSQL + Kafka ──▶ generator-service
      /api/v1/resumes*             │
                                   └── проверяет JWT по сети через auth-service
```

- Общие контракты API и событий лежат в [contracts/api.md](contracts/api.md).
- Helm-чарт, настройки окружений и манифесты Argo CD лежат в соседнем репозитории [resume-generator-helm](https://github.com/CSU-2026-2/resume-generator-helm).

---

## 1. CI/CD + GitOps

> *Раздел участника №1 — заполняется автором модуля.*

---

## 2. Auth + безопасность + Web UI (Виктор Евграфов)

### Что сделано

1. **Сервис авторизации (`services/auth-service`)**
   - Написан на Python (FastAPI). Отвечает за регистрацию (`/api/v1/auth/register`), вход (`/api/v1/auth/login`), получение текущего пользователя (`/api/v1/auth/me`) и проверку токена (`/api/v1/auth/verify`).
   - Пароли не хранятся в открытом виде — перед сохранением в базу они хешируются через `bcrypt`. После входа пользователь получает JWT-токен (срок жизни по умолчанию 60 минут).
   - Есть обязательные для Kubernetes пробы `/health` (жив ли сервис) и `/ready` (есть ли связь с базой данных), а также `/metrics` со счётчиками для Prometheus.
   - Написано 7 автотестов на `pytest` (`services/auth-service/tests/test_auth_api.py`).

2. **Веб-интерфейс (`services/web-ui`)**
   - Лёгкая одностраничная веб-морда на чистом HTML/CSS/JS, раздаётся через `nginx-unprivileged` (порт `8080`), есть пробы `/health` и `/ready`.
   - Покрывает весь путь пользователя: вход/регистрация → анкета (личные данные, опыт работы, образование, навыки, ссылки + кнопка «Заполнить примером») → выбор шаблона и запуск генерации → безопасный предпросмотр (в `sandbox`-фрейме) и скачивание в HTML/Markdown или печать в PDF.
   - Встроены «Настройки API / Мок»: можно включить локальный демо-режим для `profile`/`generator`, чтобы проверять интерфейс и авторизацию даже пока сервисы соседей ещё не задеплоены.
   - Написаны автотесты проверки конфига, заголовков безопасности и контрактов (`services/web-ui/tests/test_web_ui.py`).

3. **Контракты и отдельный CI для своих сервисов**
   - Описаны единые контракты для всей команды: [contracts/api.md](contracts/api.md) и [contracts/openapi-auth.yaml](contracts/openapi-auth.yaml).
   - Добавлены два отдельных GitHub Actions пайплайна ([auth-service.yml](.github/workflows/auth-service.yml) и [web-ui.yml](.github/workflows/web-ui.yml)): при PR прогоняются тесты и проверяется сборка, а после мержа в `main` образы пушатся в GHCR и автоматически создаются PR на обновление тегов в `resume-generator-helm`.

4. **Безопасность и деплой в Kubernetes (в `resume-generator-helm`)**
   - **Секреты без паролей в Git:** пароль от PostgreSQL и секретный ключ `JWT_SECRET` лежат в **OpenBao** (`team1-ns/secret/auth-service`). В кластере их автоматически забирает External Secrets Operator через `ExternalSecret` (`external-secrets.io/v1`) и кладёт в Kubernetes Secret `team1-auth-secret`. Обычные настройки (хост, порт и схема БД) передаются через `ConfigMap`.
   - **Права и защита контейнеров:**
     - для `team1-auth-service` и `team1-web-ui` созданы отдельные `ServiceAccount` с отключённым токеном Kubernetes API (`automountServiceAccountToken: false`);
     - оба контейнера работают **не от root** (`65532` и `101`), с запретом повышения прав (`allowPrivilegeEscalation: false`), сброшенными Linux capabilities (`drop: ALL`) и файловой системой **только для чтения** (`readOnlyRootFilesystem: true`, для nginx подключён маленький `emptyDir` под `/tmp`);
     - на `web-ui` включены заголовки безопасности (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`) и экранирование пользовательского ввода (`escapeHtml`) от XSS.
   - **GitOps и публикация:** созданы `values-auth.yaml`, `values-web-ui.yaml` и два Argo CD приложения `team1-auth` и `team1-web-ui` (проект `team1`, namespace `team1-ns`, `auto-sync`), а в шаблонах чарта добавлены опциональные `HTTPRoute` и `Ingress`.

---

### Почему сделали именно так

- **Лёгкие технологии (FastAPI и статический nginx):** на весь наш namespace `team1-ns` выделена общая квота **2 CPU и 4 GiB RAM**. `auth-service` просит всего `50m CPU / 64Mi RAM`, а `web-ui` — `25m CPU / 32Mi RAM`. Это экономит больше 80% квоты для Kafka, `profile-service`, `generator-service` и масштабирования (HPA).
- **Отдельная схема `auth` в общей БД `team1`:** у команды одна общая база PostgreSQL на всех. Чтобы таблицы пользователей не пересекались с таблицами анкет и резюме, `auth-service` при старте сам создаёт схему `auth` и работает только в таблице `auth.users`.
- **Отдельный эндпоинт `/api/v1/auth/verify`:** формально `profile-service` мог бы проверять JWT локально, но нам нужен именно сетевой запрос `profile-service → auth-service`, чтобы потом честно провести Chaos-эксперимент с сетевой задержкой и проверить срабатывание Circuit Breaker.
- **Секреты через OpenBao (`ExternalSecret`), а не через `Sealed Secrets`:** в нашем кластере преподаватель уже поднял OpenBao и External Secrets Operator, а контроллера `Sealed Secrets` нет. OpenBao решает ту же задачу — пароли не попадают в Git и их можно обновить без пересборки кода.
- **Почему в Helm нет `Role`, `RoleBinding` и `NetworkPolicy`:** в общем кластере несколько команд, и администратор запретил командным аккаунтам создавать `Role`/`RoleBinding` и `NetworkPolicy` (при попытке применить их Argo CD упадёт с ошибкой `Forbidden`). Поэтому разграничение прав сделано там, где это разрешено: отдельные `ServiceAccount` без доступа к API кластера, строгий `securityContext` на уровне подов и проверка JWT-прав на уровне сервисов.
- **Два отдельных приложения в Argo CD (`team1-auth` и `team1-web-ui`):** общий Helm-чарт описывает один сервис. Разделение позволяет обновлять и откатывать `auth-service` и `web-ui` независимо друг от друга, не перезапуская соседние компоненты.

---

### Как запустить и проверить

#### 1. Запустить автотесты локально

```bash
# Тесты auth-service (работают в памяти, без внешней БД)
cd services/auth-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v

# Тесты web-ui (из корня репозитория)
cd ../..
python3 -m unittest discover -s services/web-ui/tests -v
```

#### 2. Быстро поднять локально в Docker (как в Kubernetes, с read-only ФС)

```bash
# Auth-service (в режиме памяти, без внешней БД)
docker build -t resume-generator-auth:local services/auth-service
docker run --rm --read-only -p 18080:8080 \
  -e STORAGE_BACKEND=memory \
  -e JWT_SECRET=local-dev-secret-key-at-least-32-chars \
  resume-generator-auth:local

# Web UI (в соседнем терминале)
docker build -t resume-generator-web-ui:local services/web-ui
docker run --rm --read-only --tmpfs /tmp -p 18081:8080 resume-generator-web-ui:local
```

После этого открой `http://127.0.0.1:18081`, нажми **«Настройки API / Мок»**, впиши `Auth API URL`: `http://127.0.0.1:18080` и включи **«Мок profile/generator»**.

#### 3. Посмотреть работу в кластере Kubernetes (`team1-ns`)

```bash
export KUBECONFIG="/путь/к/team1.kubeconfig"

# Проверить поды, секреты OpenBao и квоту
kubectl get pods,svc,externalsecret,sa,resourcequota -n team1-ns

# Открыть Swagger живого auth-service (http://127.0.0.1:18080/docs)
kubectl port-forward svc/team1-auth-service 18080:8080 -n team1-ns

# Открыть Web UI из кластера (http://127.0.0.1:18081)
kubectl port-forward svc/team1-web-ui 18081:80 -n team1-ns
```

---

## 3. Profile + Kafka + Canary

> *Раздел участника №3 — заполняется автором модуля.*

---

## 4. Generator + масштабирование + Chaos

> *Раздел участника №4 — заполняется автором модуля.*
