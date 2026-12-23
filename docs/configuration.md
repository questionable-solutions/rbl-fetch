# Конфигурация

## Формат и раскладки {: #formats }

YAML в UTF-8 с корневым `version: 2`. Схема строгая: неизвестные ключи, дубликаты и несуществующие ссылки являются ошибками.

`--config`, `RblClient.from_config` и функции совместимости принимают:

- **single** — один YAML со всеми разделами;
- **split** — каталог с `rbl.yaml` и `run.yaml`, `companies.yaml`, `license_types.yaml` и другими файлами разделов;
- **convention** — каталог без корня, где разделы распознаются по именам файлов.

Методы уже созданного `RblClient` конфиг не принимают: они получают идентификаторы работы и
необязательные переопределения. Аргумент вызова имеет приоритет над YAML, `None` наследует
значение. См. [Операции](operations.md#overrides).

В single разделы можно вынести через `include`:

```yaml
version: 2
include:
  companies: companies.yaml
  license_types: departments/license_types.yaml
run: {}
```

Один раздел нельзя одновременно держать в корне и включать из файла. Вложенные `include` запрещены. Имя файла раздела должно совпадать с единственным корневым ключом внутри него.

После загрузки применяются defaults, раскрываются ведомства компаний и нормализуется порядок. `config_sha256` вычисляется по каноническому смыслу конфига, поэтому комментарии и выбор single/split его не меняют. `config_files[]` отдельно сохраняет пути и хэши прочитанных файлов.

## Обязательные разделы

| Раздел | Назначение |
| --- | --- |
| `run` | Каталог локальных данных, темп, таймауты, retries, User-Agent |
| `events` | Каталог событий и параметры эмиссии |
| `companies` | Компании и их подписки на типы |
| `license_types` | Ведомства, правила матчинга и типы лицензий |

Необязательные: `egrul`, `storage`, `reconcile`.

## `run`

| Ключ | Default | Правило |
| --- | --- | --- |
| `output_dir` | — | Локальный корень состояния, событий и других служебных данных |
| `emit` | `both` | `stdout`, `file`, `both` |
| `dry_run` | `false` | Только план, без сети и файлов |
| `timezone` | `UTC` | Имена и логи |
| `user_agent` | — | Строка с контактом для внешних сервисов |
| `rate_limit.min_interval_s` | 3.0 | Минимум 2 секунды между компаниями |
| `rate_limit.jitter_s` | 2.0 | Случайная добавка |
| `retries.attempts` | 3 | 1–5 |
| `retries.backoff_s` | 2.0 | Начальная пауза |
| `retries.max_backoff_s` | 30.0 | Верхний предел паузы |
| `timeouts.connect_s` | 10 | 1–60 |
| `timeouts.read_s` | 60 | 5–300 |
| `retention_days` | 730 | Срок архива, минимум 30 дней |

Капча останавливает прогон и не обходится. ГОСТ-подпись самим Python-пакетом не проверяется; `sha256` вычисляется всегда.

## `egrul`, `events`, `reconcile`

`egrul` позволяет переопределить `base_url`, `index_path`, `poll_interval_s` и `poll_timeout_s`. По умолчанию используется `https://egrul.nalog.ru`.

`events`:

- `path` — локальный каталог;
- `format: json`;
- `schema_version: 3`.

Выводом управляют `run.emit` и `reconcile.emit` либо аргумент `emit_mode` конкретной операции.

`reconcile`:

| Ключ | Default | Назначение |
| --- | --- | --- |
| `cache_dir` | `<output_dir>/_registries` | Локальный кэш снапшотов |
| `report_dir` | `<output_dir>/_reconcile` | JSON/CSV для людей |
| `lag_grace_days` | 10 | Окно ожидания передачи в ЕГРЮЛ |
| `snapshot_max_bytes` | 314572800 | Лимит скачивания |
| `download_timeout_s` | 600 | Таймаут снапшота |
| `offline` | `false` | Только кэш |
| `fail_on_mismatch` | `false` | Превратить расхождения в `FAILED` |
| `emit` | `both` | `stdout`, `file`, `both` |

Все пути могут быть абсолютными или относительными к каталогу конфига.

## Компании

```yaml
companies:
  - id: company-a
    name: 'ООО «Пример»'
    inn: "0000000000"
    ogrn: "0000000000000"
    departments: [fstec]
    license_types: [rostrans.prr_port]
    enabled: true
    tags: [group]
    registry_refs:
      - {license_type: rostrans.prr_port, rd_id: "1100000000"}
```

- `id` — стабильный slug, используемый в путях, состоянии и Airflow.
- ИНН содержит 10 или 12 цифр, ОГРН — 13 или 15.
- `departments` раскрывается во все типы ведомства.
- `license_types` принимает полные id `<department>.<type>`.
- Дубликаты после раскрытия запрещены.
- `registry_refs` связывает выбранный тип с `rdId`; дубликаты ссылки запрещены.
- Одна ссылка выбирается атомарной операцией автоматически. При нескольких ссылках одного типа
  `fetch_registry_extract` и точечная lookup-сверка требуют явный `rd_id`; документы разделяются
  по каталогам `refs/<rd_id>`.

Переименование id ведомства, типа или компании меняет идентичность путей и состояния и требует осознанной миграции.

## Ведомства и типы

```yaml
license_types:
  fstec:
    title: "ФСТЭК России"
    authority_any: ["ФСТЭК", "техническому и экспортному контролю"]
    url: "https://reestr.fstec.ru/"
    lag_grace_days: 14
    registry:
      adapter: fstec_snapshot
      dataset_id: "fstec-reg1"
    types:
      tzki:
        title: "ТЗКИ"
        activity_all: ["техническая защита конфиденциальной информации"]
        activity_none: ["государственной тайны"]
        required: true
```

Для ведомства обязательны `title`, хотя бы один `authority_any` и непустой `types`. Для типа:

- `title`;
- необязательный `authority_any`, полностью переопределяющий ведомственный;
- `activity_all` — все подстроки;
- `activity_any` — хотя бы одна;
- `activity_none` — исключения;
- `required` — отсутствие обязательного типа отмечается в результате;
- `notes` — пояснение, не участвующее в матчинге.

Хотя бы одно правило активности обязательно. Нормализация приводит регистр, `ё`, кавычки и пробелы к единой форме. Сначала проверяется орган, затем вид деятельности. Одна запись может подходить нескольким типам.

## `registry`

| Ключ | Назначение |
| --- | --- |
| `adapter` | `none`, `file_csv`, `fstec_snapshot`, `rostrans_lookup` или зарезервированный адаптер |
| `dataset_id` | Идентификатор набора данных |
| `url` | Источник snapshot/lookup |
| `path` | Локальный файл для `file_csv` |
| `format` | `csv`, `xml`, `json`, `doc`, `xls` |
| `encoding`, `delimiter`, `activity_separator` | Параметры файла |
| `mapping` | Соответствие колонок полям записи |
| `status_map` | Перевод формулировок в `active`, `suspended`, `terminated` |
| `refresh_h`, `max_age_h`, `max_bytes` | Обновление, свежесть и лимит источника |
| `extract` | Получение документа по типу |

Для `file_csv` обязательны `path`, `mapping.inn`, `mapping.number` и один из `mapping.activity`/`mapping.works`. Дополнительно поддерживаются `ogrn`, `issued_at`, `valid_to`, `status`, `authority`, `registry_number`.

`registry.extract`:

```yaml
registry:
  adapter: rostrans_lookup
  extract:
    enabled: true
    form: auto
    path: ./incoming
```

- `card` — только карточка через поддерживающий lookup-адаптер;
- `pdf` — только локальный PDF, `path` обязателен;
- `auto` — карточка, затем PDF fallback.

`enabled` управляет включением выписки в составной `fetch_company`/`fetch_all`. Явный
`fetch_registry_extract` запрашивает выбранную выписку даже при `enabled: false`; `form` и
`extract_path` можно переопределить аргументами вызова.

PDF ищется как `<path>/<inn>_<department>_<license_type>*.pdf`. При нескольких совпадениях выбирается самый свежий и добавляется предупреждение. Существование входных файлов проверяется при прогоне, а не при чтении YAML.
