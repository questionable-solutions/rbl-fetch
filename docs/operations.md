# Операции и результаты

## Fetch и reconcile

**Fetch** отвечает на вопрос «какой первичный документ и состояние сохранены сейчас?». Он получает
ЕГРЮЛ или ведомственную выписку, проверяет владельца, сравнивает содержимое с прошлым состоянием и
сохраняет результат. Это две разные атомарные операции, потому что у документов разные источники и
единицы работы.

**Reconcile** отвечает на вопрос «согласованы ли сохранённая выписка ЕГРЮЛ и ведомственный
реестр?». Он читает baseline из `_state`, получает записи из snapshot или сохранённой карточки,
вычисляет вердикт и формирует отчёт. Reconcile не скачивает новую ЕГРЮЛ, не получает новую карточку
и не меняет state. Snapshot-адаптер может скачать или обновить кэш реестра: это входные данные
сверки, а не документ компании.

Типичная последовательность:

```text
fetch_egrul                 создаёт/обновляет baseline ЕГРЮЛ
fetch_registry_extract      необязательно сохраняет доказательство lookup-реестра
reconcile_license           сравнивает baseline и реестр, не меняя их
```

Snapshot-реестр не требует `fetch_registry_extract`. Lookup-реестр Ространснадзора требует
сохранённую карточку, потому что сама сверка не выполняет lookup новых документов.

## Атомарные операции

| Метод `RblClient` | Единица работы | Внешние запросы | Записывает |
| --- | --- | --- | --- |
| `fetch_egrul(company_id)` | Один PDF компании и все настроенные типы внутри него | Только ЕГРЮЛ | PDF, лицензии и baseline, событие, манифест |
| `fetch_registry_extract(company_id, license_type, rd_id=...)` | Одна карточка/PDF для одной ссылки | Только выбранный lookup-адаптер либо локальный PDF | Карточку и связанный документ, часть registry state, событие, манифест |
| `reconcile_license(company_id, license_type, rd_id=...)` | Одна компания и один тип | Только snapshot выбранного ведомства; lookup не вызывается | Snapshot cache при необходимости, событие, JSON/CSV-отчёт |

ЕГРЮЛ нельзя получить для одного типа лицензии: сервис возвращает общий PDF компании. Ведомственную
выписку можно получить точечно. Её вызов не создаёт `EgrulClient` и не обходит другие типы.

`rd_id` идентифицирует карточку внутри типа. Если настроена одна ссылка, она выбирается
автоматически. Если их несколько, атомарный fetch требует явный `rd_id`. При сохранении нескольких
ссылок одного типа каждая получает отдельный каталог `refs/<rd_id>` и указатель `current.json`.
При сверке lookup-реестра с несколькими сохранёнными карточками `rd_id` также обязателен.

Одиночная выписка может быть получена до ЕГРЮЛ. В state тогда есть `registry_extracts`, но
`last_extract` равен `null`; последующая сверка возвращает `no_egrul_state`. Последующий
`fetch_egrul` дополняет тот же state, сохраняя карточки.

## Составные операции {: #compositions }

| Метод | Состав вызова |
| --- | --- |
| `fetch_company(company_id)` | `fetch_egrul` для компании плюс все включённые `registry.extract` |
| `fetch_all()` | `fetch_company` для каждой включённой компании с паузами между ЕГРЮЛ |
| `reconcile_company(company_id, license_type=None)` | Один тип либо все подписанные типы компании |
| `reconcile_type(license_type, companies=None)` | Один тип для всех либо выбранных компаний |
| `reconcile_department(department_id)` | Все типы ведомства для всех подписанных компаний |

Композиция использует общий `run_id`, событие и манифест. Snapshot готовится один раз на ведомство,
а не заново для каждой компании. Ошибка одной выписки не отменяет ЕГРЮЛ и другие типы. Капча ЕГРЮЛ
останавливает остаток общего прогона, потому что следующие запросы ожидаемо получат то же
ограничение.

`fetch_company(..., include_extracts=False)` получает только ЕГРЮЛ. Новому коду предпочтителен
`fetch_egrul`, где это поведение видно из имени.

## Клиент и переопределения {: #overrides }

```python
from rbl_fetch import RblClient

rbl = RblClient.from_config("config/local.yaml")
```

Конфигурация является источником defaults. Приоритет всегда одинаковый:

```text
явный аргумент операции > значение YAML > встроенный default
```

`None` означает отсутствие переопределения. Поэтому `offline=False` и `fail_on_mismatch=False`
явно выключают настройку, а `None` наследует её. Изменения существуют только внутри вызова.

### Общие параметры fetch {: #fetch-overrides }

| Аргумент | Что переопределяет |
| --- | --- |
| `output_root` | `storage.output_root`: общий filesystem root документов, state, событий и остальных артефактов |
| `emit_mode` | `stdout`, `file` или `both` |
| `dry_run` | План без сети, backend и записи |
| `storage` | Готовый `StorageCfg`, включая filesystem/S3 |
| `retention_days` | Срок хранения архива |
| `user_agent` | User-Agent внешних запросов |

Для ЕГРЮЛ и составных fetch доступны `retries`, `timeouts`, `base_url`, `poll_interval_s`,
`poll_timeout_s`, `egrul_layout`; для составных также `layout`. Типы `Retries` и `Timeouts` —
строгие модели из `rbl_fetch.config.models`.

Для `fetch_registry_extract` дополнительно доступны `layout`, `form`, `extract_path` и
`read_timeout_s`. `form` принимает `auto`, `card`, `pdf`; `extract_path` задаёт каталог входных PDF.
Точное имя файла формирует storage, поскольку результат карточки включает связанные JSON/HTML и
`current.json`.

### Параметры reconcile {: #reconcile-overrides }

| Аргумент | Назначение |
| --- | --- |
| `output_root` | Filesystem root, из которого читается baseline и в который пишутся все артефакты |
| `storage` | Полный `StorageCfg`; способ переопределить S3 bucket/prefix |
| `emit_mode` | Управляет одновременно событием и записью отчёта |
| `offline` | Запрещает сеть и разрешает только snapshot из storage/сохранённые карточки |
| `refresh` | Игнорирует TTL и заново получает snapshot |
| `fail_on_mismatch` | Превращает расхождения в `FAILED` |
| `lag_grace_days` | Окно ожидания передачи сведений в ЕГРЮЛ |
| `download_timeout_s` | Таймаут скачивания snapshot |
| `snapshot_max_bytes` | Лимит размера snapshot |

Отдельных переопределений для state, snapshot, событий и отчётов нет: все они используют один
эффективный storage. `output_root` допустим только для filesystem; при S3 его передача вызывает
`ConfigError`.

## Результат

Все операции возвращают `OperationResult`:

```python
result = rbl.fetch_registry_extract("company-a", "rostrans.prr_port")
result.raise_for_failure()
print(result.status)
print(result.summary)
print(result.event)
print(result.artifacts)
```

`summary` содержит `run_id`, `operation`, строковый `status`, `totals` и `artifacts`. Полное событие
находится в `event`; `artifacts` перечисляет локальные пути либо S3 URI событий, отчётов и
манифестов. Ссылки на документы находятся внутри `event.companies[]`.

| `RunStatus` | Смысл |
| --- | --- |
| `SUCCESS` | Операция выполнена, включая отсутствие изменений |
| `PARTIAL` | Часть работы или источник недоступны; подробности в событии |
| `MISMATCHES` | Сверка выполнена и нашла расхождения/неполноту |
| `FAILED` | Работа не выполнена либо включён жёсткий запрет расхождений |
| `RETRY_LATER` | ЕГРЮЛ запросил капчу; нужен повтор |

`MISMATCHES` — данные результата, а не исключение Python. `raise_for_failure()` вызывает
`RunFailedError` для `FAILED` и `RetryLaterError` для `RETRY_LATER`. Ошибка конфигурации или
неоднозначный `rd_id` вызывает `ConfigError` до начала работы.

## Границы записи и повторы

- В filesystem state и указатели записываются через `.part` и атомарное переименование; в S3 все
  постоянные JSON и документы записываются через `put_object`.
- `keep: current` архивирует прежнюю версию перед переключением указателя.
- Побайтно совпадающий документ повторно не записывается.
- Обновление `(license_type, rd_id)` сохраняет baseline ЕГРЮЛ и другие ссылки.
- Reconcile не меняет state и документы; отчёт и событие являются новыми артефактами.
- Весь `fetch_all` и DAG не образуют единую транзакцию.

## CLI {: #cli }

```bash
rbl-fetch fetch --config config/local.yaml
rbl-fetch fetch --config config/local.yaml --company company-a --no-extracts
rbl-fetch fetch --config config/local.yaml --extract-only \
  --company company-a --license-type rostrans.prr_port --rd-id 1100000000
rbl-fetch reconcile --config config/local.yaml --department fstec
rbl-fetch reconcile --config config/local.yaml --company company-a \
  --license-type fstec.tzki --output-root /srv/rbl/state
```

`--extract-only` требует ровно один `--company` и один `--license-type` и несовместим с
`--no-extracts` и `--department`. Числовые коды нужны только shell: `0` — успех, `2` — конфигурация
или аргументы, `4` — частичный результат, `5` — ошибка/жёсткий gate, `6` — расхождения, `75` —
повтор после капчи.
