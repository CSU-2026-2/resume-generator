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

## 1. CI/CD + GitOps (Маслов Матвей)

### Что сделано

1. **Начальная структура и заглушка сервиса**
   - Подготовлена начальная структура репозитория `resume-generator`: заглушка сервиса на Python, `Dockerfile` и автотесты.
   - Для заглушки добавлены проверки состояния `/healthz` и `/readyz`, которые используются Kubernetes.
   - Подготовлены предварительные API-эндпоинты для проверки работы сервиса. Окончательные контракты команда согласовывала при разработке компонентов.

2. **GitHub Actions**
   - В репозитории сервиса настроен начальный CI/CD workflow: тесты → сборка Docker-образа → публикация в GitHub Container Registry (GHCR) → создание PR с новым тегом в `resume-generator-helm`.
   - Для версии образа используется тег с SHA коммита, чтобы можно было определить, из какого изменения собран образ.
   - При pull request запускаются тесты и проверочная сборка. После изменения `main` образ публикуется в GHCR, а в Helm-репозиторий создаётся PR с обновлением тега.
   - Для доступа к Helm-репозиторию настроен секрет `CONFIG_REPO_PAT`.

3. **Общий Helm-чарт (`resume-generator-helm`)**
   - Подготовлена основа чарта: `Chart.yaml`, `values.yaml` и каталог `templates/`.
   - Добавлены шаблоны `Deployment` и `Service`, настройки через `ConfigMap`, поддержка `Secret`, probes и ограничения ресурсов CPU и памяти.
   - Чарт проверен локально через `helm lint` и `helm template`.
   - В дальнейшем участники команды расширяли чарт под свои сервисы и инфраструктурные компоненты.

4. **GitOps и Argo CD**
   - Начальный чарт подключён в Argo CD: кластер создал Pod заглушки.
   - Предусмотрен откат через возврат нужной версии конфигурации в Git. После изменения репозитория Argo CD синхронизирует состояние кластера с ним.

---

### Почему сделали именно так

- **Отдельный Helm-репозиторий:** настройки развёртывания хранятся отдельно от исходного кода сервисов. Git используется как источник конфигурации для Argo CD и позволяет отслеживать изменения.
- **Тег образа с SHA коммита:** образ связан с конкретной версией кода, поэтому проще определить, что развёрнуто, и при необходимости вернуться к предыдущей версии.
- **Обновление тега через pull request:** изменение версии образа можно увидеть и проверить перед слиянием в основную ветку Helm-репозитория.
- **Общий Helm-чарт:** на первом этапе одна основа описывала типовые настройки сервиса — образ, конфигурацию, секреты, probes и ресурсы. Впоследствии её можно было расширять под компоненты команды.
- **Argo CD с GitOps:** после слияния изменений в Helm-репозиторий Argo CD синхронизирует конфигурацию с кластером. Откат также фиксируется в Git.
- **Начальная заглушка:** позволила проверить работу CI/CD, сборку контейнера и подключение чарта до завершения разработки сервисов.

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

## 3. Profile + Kafka + Canary (Михаил Егоров)

### Что сделано

1. **Сервис профиля (`services/profile-service`)**
   - Написан на Python (FastAPI). Хранит анкету и заявки на резюме в PostgreSQL в отдельной схеме `profile` и работает строго по [contracts/api.md](contracts/api.md): анкета (`GET|PUT /api/v1/profile`), заявка на генерацию (`POST /api/v1/resumes/generate`), список и статус резюме (`GET /api/v1/resumes`, `GET /api/v1/resumes/{resume_id}`), скачивание в HTML или Markdown (`GET /api/v1/resumes/{resume_id}/download`).
   - Есть обязательные пробы `/health` и `/ready` и метрики Prometheus `/metrics`.

2. **Retry и Circuit Breaker для вызова `auth-service`**
   - Токен каждого запроса проверяется через сеть: `POST /api/v1/auth/verify`. На один вызов даётся 1 секунда и до 2 попыток; повтор только если `auth-service` не ответил, соединение не установилось или вернул 5xx.
   - Circuit Breaker: после 5 неудач подряд на 15 секунд все запросы сразу получают `503`, не ожидая `auth-service`; затем проходит один пробный запрос и при успехе сервис снова работает как обычно. Состояние видно в метриках `profile_circuit_breaker_state` и `profile_circuit_breaker_opens_total`.

3. **Продюсер Kafka через transactional outbox**
   - Заявка на резюме и событие `resume.generate` записываются в базу одной транзакцией. Если Kafka недоступна, заявка всё равно принимается, а событие ждёт в таблице `outbox`.

4. **Воркер (`python -m app.worker`, тот же образ, что у API)**
   - Пересылает события из `outbox` в Kafka с `acks=all` и помечает событие отправленным только после подтверждения брокера.
   - Читает `resume.generated` и доводит резюме до `processing`, `ready` или `failed`. Offset-ы коммитятся после обработки, поэтому доставка at-least-once, а повторное событие ничего не ломает.

5. **Тесты и CI**
   - Написано 158 автотестов на `pytest` (`services/profile-service/tests`): схема данных, хранилище (в памяти и на настоящем PostgreSQL), Circuit Breaker, клиент `auth-service`, API, воркер. 18 из них — интеграционные с PostgreSQL и Kafka.
   - Добавлен отдельный пайплайн [.github/workflows/profile-service.yml](.github/workflows/profile-service.yml): тесты → сборка → GHCR → PR с тегом в `resume-generator-helm`. В тестах поднимаются `postgres:16` и `apache/kafka:4.3.2`.

6. **Kafka в namespace** (в `resume-generator-helm`)
   - Свой чарт `kafka/` с одним брокером KRaft и приложением Argo CD `team1-kafka`. Топики `resume.generate` и `resume.generated` по 3 партиции создаёт Job-хук после готовности брокера; автосоздание топиков выключено.

7. **Релиз API через canary** (Argo Rollouts)
   - API развёрнут как `Rollout` на два пода: `setWeight: 50`, анализ, `setWeight: 100`. Анализ — Job из образа сервиса: минуту опрашивает `/ready` и `/api/v1/profile`, ожидая `200` и `401`. При расхождении раскатка прерывается, canary удаляется, stable продолжает работать.

8. **Деплой** (в `resume-generator-helm`)
   - `values-profile.yaml` для API, `values-profile-worker.yaml` поверх него для воркера (тот же образ и настройки), три приложения Argo CD: `team1-kafka`, `team1-profile`, `team1-profile-worker`.
   - Пароль БД лежит в OpenBao (`secret/profile-service`) и попадает в кластер через `ExternalSecret`; в Git его нет. Контейнеры работают не от root, с read-only ФС и без capabilities.

### Почему сделали именно так

- **Outbox вместо отправки в Kafka прямо из запроса.** Запись в PostgreSQL и отправка в Kafka — две разные системы, общей транзакции у них нет. Без outbox сервис, упавший между записью и отправкой, теряет событие. С outbox событие появляется только вместе с заявкой и отправляется снова, пока брокер не подтвердит доставку.
- **Идемпотентный консьюмер вместо inbox-таблицы.** Для результата достаточно правила «готовое резюме не меняется»: статус хранится в строке резюме (`queued → processing → ready | failed`), и повторное или позднее событие отбрасывается. Отдельная таблица принятых событий не нужна.
- **Retry только на временные сбои.** Повтор помогает, когда `auth-service` ответил медленно, соединение оборвалось или вернулся 5xx. Запрос с неверным токеном (401) останется неверным, поэтому не повторяется и не влияет на Circuit Breaker. Лимит 1 секунда и 2 попытки сглаживают единичный сбой, но не дают запросу зависнуть.
- **Открытый Circuit Breaker отвечает `503`.** Это fallback из контракта (деградация `503`): пока `auth-service` недоступен, `profile-service` не проверяет токен сам и не пускает запрос без проверки. Через 15 секунд пробный запрос показывает, восстановился ли `auth-service`.
- **Отдельный воркер.** Отправка в Kafka и чтение результатов не связаны с запросами пользователя: API не ждёт брокер, а воркер перезапускается и масштабируется отдельно. Образ тот же, отличается только команда запуска.
- **Один брокер Kafka в собственном чарте.** Кластерного Kafka у команды нет, квота 2 CPU не вмещает кластер. Один брокер (`500m / 768Mi` limits) держит оба топика.
- **Canary без деления трафика и без Prometheus.** Gateway API plugin требует права менять `HTTPRoute`, `ServiceMonitor` команде запрещён. Доля canary равна доле подов за общим Service, анализ делает Job с дымовыми запросами. `ConfigMap` у stable и canary общий, поэтому изменение конфигурации canary не изолирует.
- **Отдельная схема `profile`:** по той же причине, что `auth`: база `team1` общая на команду, и таблицы анкет не пересекаются с таблицами пользователей.

### Как запустить и проверить

#### 1. Запустить автотесты локально

```bash
# Тесты profile-service (без внешней БД и Kafka; интеграционные тесты пропускаются)
cd services/profile-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Полный прогон — против настоящих PostgreSQL и Kafka в Docker (параметры обоих контейнеров — в job `test` файла `profile-service.yml`):

```bash
TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:5432/team1 \
TEST_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 pytest -v
```

#### 2. Быстро поднять локально в Docker (режим памяти, read-only ФС)

```bash
docker build -t resume-generator-profile:local services/profile-service

# API (http://127.0.0.1:18082)
docker run --rm --read-only -p 18082:8080 -e STORAGE_BACKEND=memory resume-generator-profile:local

# Воркер в соседнем терминале: /ready отвечает 503, пока Kafka недоступна
docker run --rm --read-only -p 18083:8080 -e STORAGE_BACKEND=memory resume-generator-profile:local python -m app.worker
```

#### 3. Посмотреть работу в кластере Kubernetes (`team1-ns`)

Сайт: https://team1.kubepractice.ru.

```bash
export KUBECONFIG="/путь/к/team1.kubeconfig"

# Rollout API, воркер, брокер и результаты анализов canary
kubectl get rollout,deployment,statefulset -n team1-ns
kubectl get analysisruns -n team1-ns

# Метрики API и Circuit Breaker (http://127.0.0.1:18080/metrics)
kubectl port-forward svc/team1-profile-service 18080:8080 -n team1-ns
curl -s localhost:18080/metrics | grep -E '^profile_(circuit_breaker|auth_verifications)'
```

Canary запускает новый тег образа из CI или поле `rollout.revision` в `values-profile.yaml`. Подробнее: [docs/profile-kafka-canary.md](https://github.com/CSU-2026-2/resume-generator-helm/blob/main/docs/profile-kafka-canary.md) в репозитории `resume-generator-helm`.

---

## 4. Generator + масштабирование + Chaos

### Что сделано

1. **Сервис генерации (`services/generator-service`)**
   - Python (FastAPI). Читает `resume.generate`, рендерит резюме и публикует `resume.generated` с готовым `content` — по [contracts/api.md](contracts/api.md). Базы данных нет: результат целиком лежит в событии.
   - Шаблоны `modern`, `classic`, `minimal`; форматы `html` (самодостаточный документ со встроенным CSS) и `markdown`. Текст анкеты экранируется, ссылки пропускаются только `http(s)`.
   - В резюме встраивается аватар с инициалами (Pillow). Это основная CPU-работа сообщения: около 20 мс при размере 512 px.
   - Пробы `/health`, `/ready` и метрики Prometheus `/metrics` (`generator_events_total`, `generator_render_seconds_*`).

2. **Доставка at-least-once**
   - Результат публикуется с `acks=all`, offset коммитится только после подтверждения брокера. Повторная обработка безопасна: `profile-service` игнорирует результат для резюме, которое уже `ready` или `failed`.
   - Неизвестный шаблон, формат или ошибка рендера дают событие `failed` с причиной; нечитаемое событие пропускается.

3. **Graceful shutdown**
   - По SIGTERM консьюмер дообрабатывает текущее сообщение, коммитит offset и выходит из группы, не дожидаясь таймаута сессии. `terminationGracePeriodSeconds: 30` больше срока публикации (10 с) и ожидания консьюмера (20 с).

4. **Автомасштабирование по CPU** (в `resume-generator-helm`)
   - HPA `autoscaling/v2`: от 1 до 3 реплик, цель 60 % от request 80 mCPU. Requests `80m / 128Mi`, limits `100m / 256Mi`; с тремя подами и переходным подом canary API с Job анализа итог по limits `1900m` из `2000m`.

5. **Симуляция нагрузки (`loadtest/load.py`)**
   - Скрипт на `asyncio` + `httpx`: регистрирует временных пользователей (`--users`, по умолчанию 10), заполняет анкеты и шлёт `POST /api/v1/resumes/generate` с заданной скоростью, распределяя заявки по пользователям: топик ключуется по `user_id`, поэтому один пользователь нагружает одну партицию и один под. Печатает rps, p50/p95/p99, ошибки и сколько резюме стало `ready`.

6. **Тесты и CI**
   - 52 автотеста на `pytest` (`services/generator-service/tests`): рендер, аватар, события, генератор, цикл консьюмера, пробы; 3 интеграционных с настоящей Kafka — результат `ready` и остановка без потери заявок.
   - Пайплайн [.github/workflows/generator-service.yml](.github/workflows/generator-service.yml): тесты с `apache/kafka:4.3.2` → сборка → GHCR → PR с тегом в `resume-generator-helm`.

7. **Деплой** (в `resume-generator-helm`)
   - `values-generator.yaml` и приложение Argo CD `team1-generator`; Deployment и Service `team1-generator-service`, HPA — в том же чарте.

### Почему сделали именно так

- **HPA по CPU и аватар.** KEDA команде недоступен, поэтому масштабировать по лагу Kafka нельзя, остаются CPU и память. Рендер текста стоит микросекунды и CPU не нагружает; растровый аватар — настоящая работа на каждое резюме, её стоимость задаётся `AVATAR_SIZE`. Нагрузка на сервис растёт с числом заявок, и HPA её видит.
- **Сервис без состояния.** Контракт передаёт результат в событии, а `profile-service` применяет его идемпотентно. Генератору нечего хранить, поэтому под можно убить и пересоздать в любой момент между сообщениями.
- **Offset после публикации, а не после рендера.** Иначе под, упавший между рендером и отправкой, терял бы результат: offset закоммичен, события `resume.generated` нет.
- **Не больше 3 реплик.** В `resume.generate` 3 партиции, четвёртый консьюмер группы простаивает.
- **Нагрузка скриптом на Python.** Отдельный инструмент не нужен: хватает `asyncio` и `httpx`, запуск одной командой с ноутбука.

### Как запустить и проверить

#### 1. Запустить автотесты локально

```bash
cd services/generator-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Полный прогон — против Kafka в Docker (параметры контейнера — в job `test` файла `generator-service.yml`):

```bash
TEST_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 pytest -v
```

#### 2. Посмотреть масштабирование в кластере (`team1-ns`)

Три терминала:

```bash
export KUBECONFIG="/путь/к/team1.kubeconfig"

# 1. Нагрузка: 5 заявок в секунду в течение двух минут
pip install -r loadtest/requirements.txt
python loadtest/load.py --rate 5 --duration 120

# 2. Реплики генератора растут с загрузкой CPU и возвращаются к 1
kubectl get hpa -n team1-ns -w

# 3. CPU подов
watch kubectl top pods -n team1-ns
```

В конце скрипт печатает `resumes: ready N`; пока идёт нагрузка, на сайте в списке резюме видно `queued → ready`.

#### 3. Проверить graceful shutdown

Во время нагрузки удалить под генератора — текущая заявка дообрабатывается, остальные уходят другим подам:

```bash
kubectl delete pod -n team1-ns -l app.kubernetes.io/name=team1-generator-service
```

Все резюме становятся `ready`, ни одно не остаётся в `queued`. Метрики генератора:

```bash
kubectl port-forward svc/team1-generator-service 18084:8080 -n team1-ns
curl -s localhost:18084/metrics | grep -E '^generator_'
```
