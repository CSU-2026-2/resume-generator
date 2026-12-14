# generator-service

Сервис генерации резюме: читает `resume.generate` из Kafka, рендерит документ и публикует `resume.generated`. Внутренний, внешних маршрутов нет.

## Возможности
- Один образ `uvicorn app.main:app`: консьюмер в фоновом потоке, пробы `/health`, `/healthz`, `/ready`, `/readyz`, метрики Prometheus `/metrics`.
- Шаблоны `modern`, `classic`, `minimal`; форматы `html` (самодостаточный документ со встроенным CSS) и `markdown`. Текст анкеты экранируется, ссылки — только `http(s)`.
- Аватар с инициалами (Pillow) встраивается в резюме как data URI. Это основная CPU-работа сообщения (около 20 мс при 512 px), поэтому нагрузка на сервис растёт с числом заявок и видна HPA по CPU.
- Offset коммитится только после подтверждения брокером результата (`acks=all`, идемпотентный продюсер). Повторная обработка безопасна: profile-service игнорирует результат для резюме, которое уже `ready` или `failed`.
- Неизвестный шаблон, формат или ошибка рендера дают событие `failed` с причиной; нечитаемое событие пропускается.
- Graceful shutdown: по SIGTERM цикл дообрабатывает текущее сообщение, коммитит offset и выходит из группы. `terminationGracePeriodSeconds` пода должен быть больше `SHUTDOWN_TIMEOUT_SECONDS`.
- Состояния не хранит, база данных не нужна. Число полезных реплик равно числу партиций `resume.generate` (3).

## Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `PORT` | `8080` | HTTP-порт |
| `KAFKA_BOOTSTRAP_SERVERS` | `team1-kafka.team1-ns.svc.cluster.local:9092` | Адреса брокеров через запятую |
| `KAFKA_DELIVERY_TIMEOUT_SECONDS` | `10.0` | Срок публикации результата; не подтверждённое брокером сообщение будет отправлено снова |
| `AVATAR_SIZE` | `512` | Размер аватара в пикселях; задаёт CPU-стоимость одной генерации |
| `AVATAR_FONT` | `/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf` | TTF-шрифт для инициалов; если файла нет, используется встроенный шрифт Pillow |
| `WORKER_ERROR_BACKOFF_SECONDS` | `5.0` | Пауза после ошибки Kafka |
| `SHUTDOWN_TIMEOUT_SECONDS` | `20.0` | Сколько ждать завершения консьюмера при остановке |

## Метрики
- `generator_events_total{outcome}` — `ready`, `failed`, `skipped`, `error` (ошибка Kafka);
- `generator_render_seconds_sum`, `generator_render_seconds_count{template,format}` — время рендера.

## Локальный запуск и тесты

```bash
cd services/generator-service
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -v
```

Без `TEST_KAFKA_BOOTSTRAP_SERVERS` тесты с Kafka пропускаются. Полный прогон — против Kafka в Docker; её параметры заданы в job `test` файла [.github/workflows/generator-service.yml](../../.github/workflows/generator-service.yml).

```bash
TEST_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 pytest -v
```

Запуск против локального брокера:

```bash
KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:9092 uvicorn app.main:app --port 8080
```
