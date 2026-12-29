# Конфигурация

## Явный путь обязателен {: #explicit-path }

Библиотека не ищет конфигурацию по текущему каталогу и не подставляет `config/` автоматически. Путь
передаётся явно в каждом интерфейсе:

```bash
rbl-fetch validate-config --config /srv/rbl/config
rbl-fetch fetch --config /srv/rbl/config
```

```python
from rbl_fetch import RblClient

rbl = RblClient.from_config("/srv/rbl/config")
```

`--config` и `from_config` принимают либо один YAML-файл, либо каталог. Для Airflow путь передаётся
в `build_department_dag`, а готовый общий DAG получает его из обязательной переменной
`RBL_FETCH_CONFIG`.

## Файл или каталог {: #formats }

### Один файл

Файл содержит все обязательные разделы:

```yaml
version: 3

run:
  user_agent: "rbl-fetch/0.6 (+licensing@example.com)"

storage:
  kind: filesystem
  output_root: ./data

companies:
  - id: company-a
    name: 'ООО «Пример»'
    inn: "0000000000"
    license_types: [fstec.tzki]

license_types:
  fstec:
    title: "ФСТЭК России"
    authority_any: ["ФСТЭК"]
    types:
      tzki:
        title: "ТЗКИ"
        activity_all: ["техническая защита конфиденциальной информации"]
```

### Каталог с произвольной раскладкой

Из явно указанного каталога рекурсивно загружаются **все** файлы `.yaml` и `.yml`. Имя файла,
имя каталога и глубина вложенности значения не имеют. Специального `rbl.yaml` и директивы `include`
нет.

```text
/srv/rbl/config/
├── version.yml
├── runtime/
│   ├── network.yaml
│   └── storage.yml
├── organizations/
│   ├── first.yaml
│   └── second.yaml
└── departments/
    ├── fstec.yaml
    └── rostrans.yaml
```

Каждый файл содержит обычные корневые ключи конфигурации. Например, `version.yml` может состоять
только из `version: 3`, а `runtime/storage.yml` — только из раздела `storage`. Один файл также может
содержать несколько разделов.

Любой YAML внутри выбранного каталога считается частью рабочей конфигурации. Синтаксическая ошибка,
пустой файл или верхний уровень, отличный от mapping, отклоняют всю загрузку. Поэтому нельзя
передавать общий `examples/config`: в нём одновременно находятся альтернативные `single.yaml` и
`split/`. Передавайте конкретный `examples/config/single.yaml` или `examples/config/split`.

## Объединение и проверки {: #merge }

Файлы читаются в отсортированном порядке относительных путей, но порядок не используется для
молчаливого переопределения значений:

- вложенные mapping объединяются рекурсивно;
- списки верхнего `companies` из разных файлов объединяются;
- повторный скаляр или любой другой список — ошибка `config_conflicting_value` с путями обоих файлов;
- дубликат ключа внутри одного YAML — ошибка `config_duplicate_key`;
- повторный `companies[].id` после объединения — ошибка схемы;
- неизвестные ключи, неверные ссылки и нарушения ограничений отклоняются.

`version: 3` указывается ровно один раз во всём файле или каталоге. Обязательные разделы: `run`,
`storage`, `companies`, `license_types`. Необязательные: `egrul`, `reconcile`.

`config_files[]` события содержит относительные пути и SHA-256 каждого прочитанного файла.
`config_sha256` вычисляется по каноническому содержимому после применения defaults и нормализации,
поэтому эквивалентные однофайловая и каталожная конфигурации имеют одинаковый hash.

Относительные `storage.output_root`, `registry.path` и `registry.extract.path` разрешаются от корня
явно переданного каталога. Для одного файла — от его родительского каталога. Перенос YAML в другой
подкаталог не меняет базу путей.

## `run`

| Ключ | Тип и default | Описание |
| --- | --- | --- |
| `emit` | `both` | Вывод fetch-событий: `stdout`, `file`, `both` |
| `dry_run` | `false` | Показать план без сети, backend и записи файлов |
| `timezone` | `UTC` | Часовой пояс времени операций и имён документов |
| `user_agent` | обязательный | User-Agent с контактом для внешних сервисов, минимум 8 символов |
| `rate_limit.min_interval_s` | `3.0` | Минимальная пауза между компаниями, не меньше 2 секунд |
| `rate_limit.jitter_s` | `2.0` | Случайная добавка к паузе, неотрицательная |
| `retries.attempts` | `3` | Число попыток, 1–5 |
| `retries.backoff_s` | `2.0` | Начальная пауза retry, не меньше 0.5 секунды |
| `retries.max_backoff_s` | `30.0` | Верхний предел паузы, не меньше 0.5 секунды |
| `timeouts.connect_s` | `10.0` | Connect timeout, 1–60 секунд |
| `timeouts.read_s` | `60.0` | Read timeout, 5–300 секунд |
| `retention_days` | `730` | Срок хранения `archive/`, минимум 30 дней |

Капча останавливает прогон и не обходится. ГОСТ-подпись Python-пакетом не проверяется; SHA-256
вычисляется для каждого документа.

## `storage`

Раздел обязателен. Через него проходят документы, `current.json`, состояние, события, отчёты,
манифесты и снапшоты реестров.

| Ключ | Тип и default | Описание |
| --- | --- | --- |
| `kind` | `filesystem` | Backend: `filesystem` или `s3` |
| `output_root` | обязателен для filesystem | Локальный корень всех постоянных артефактов; для S3 запрещён |
| `egrul_layout` | `{company_id}` | Относительный шаблон каталога PDF ЕГРЮЛ |
| `layout` | `{company_id}/{department}/{license_type}/{year}` | Шаблон каталога документов реестра |
| `keep` | `current` | `current` архивирует прежнюю версию; `all` сохраняет все версии |
| `write_manifest` | `true` | Записывать `_manifests/<run_id>.json` после fetch |
| `s3` | обязателен для S3 | Параметры bucket; для filesystem запрещён |

Параметры `storage.s3`:

| Ключ | Обязательность | Описание |
| --- | --- | --- |
| `bucket` | обязателен, минимум 3 символа | Имя bucket |
| `prefix` | `""` | Общий префикс ключей |
| `endpoint_url` | `null` | Endpoint S3-совместимого сервиса |
| `region_name` | `null` | Регион клиента |

Filesystem-пример:

```yaml
storage:
  kind: filesystem
  output_root: /data/rbl
  egrul_layout: "{company_name}"
  layout: "{company_name}/{department}/{license_type}/{year}"
  keep: current
  write_manifest: true
```

S3-пример:

```yaml
storage:
  kind: s3
  s3:
    bucket: licenses
    prefix: rbl
    endpoint_url: "https://storage.example.local"
    region_name: "ru-central1"
```

Учётные данные S3 берутся из стандартной цепочки AWS и не записываются в YAML. Их также можно передать
из кода через `S3Cfg`. Подробнее о ключах, архиве и работе между подами — в [Хранении](storage.md).

### Placeholders

`layout` и `egrul_layout` поддерживают `{company_id}`, `{company_name}`, `{year}`, `{extract_date}`,
`{inn}`. В `layout` дополнительно доступны `{department}` и `{license_type}`; локальный id типа
требует `{department}`. В `egrul_layout` ведомство и тип запрещены, поскольку PDF ЕГРЮЛ общий для
компании.

Каждый шаблон должен содержать `{company_id}` или `{company_name}`. `{company_name}` подставляет
`companies[].name` без транслитерации и slugification: ООО, кавычки и пробелы сохраняются. Если имя
используется без `company_id`, имена всех компаний должны быть уникальны. Абсолютные пути, `..`,
пустые сегменты и разделители внутри имени запрещены.

## `egrul`

Необязательный раздел сетевого клиента ЕГРЮЛ:

| Ключ | Default | Ограничение и назначение |
| --- | --- | --- |
| `base_url` | `https://egrul.nalog.ru` | Базовый URL сервиса |
| `index_path` | `/index.html` | Путь стартовой страницы |
| `poll_interval_s` | `1.5` | Интервал опроса готовности, 0.5–5 секунд |
| `poll_timeout_s` | `60.0` | Общий timeout ожидания, 5–180 секунд |

## `reconcile`

| Ключ | Тип и default | Описание |
| --- | --- | --- |
| `lag_grace_days` | `10` | Окно ожидания передачи сведений в ЕГРЮЛ, 1–365 дней |
| `snapshot_max_bytes` | `314572800` | Общий лимит скачивания snapshot, минимум 1000000 |
| `download_timeout_s` | `600.0` | Timeout snapshot, 30–1800 секунд |
| `offline` | `false` | Не обращаться к сети; использовать snapshot из storage |
| `fail_on_mismatch` | `false` | Превратить расхождения в `FAILED` |
| `emit` | `both` | Вывод reconcile-события и отчётов: `stdout`, `file`, `both` |

Отдельных `cache_dir` и `report_dir` нет. Снапшоты находятся в `_registries`, отчёты — в `_reconcile`
выбранного backend.

## `companies`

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
      - license_type: rostrans.prr_port
        rd_id: "1100000000"
```

| Ключ | Обязательность и default | Описание |
| --- | --- | --- |
| `id` | обязателен | Стабильный slug для state, фильтров и Airflow; 2–32 символа: строчные латинские буквы, цифры, `_`, `-` |
| `name` | обязателен | Полное имя; используется `{company_name}` и lookup-запросами |
| `inn` | обязателен | 10 или 12 цифр; YAML-строка, чтобы не потерять ведущие нули |
| `ogrn` | `null` | 13 или 15 цифр |
| `departments` | `[]` | Ведомства, раскрываемые во все их типы |
| `license_types` | `[]` | Точечные полные id `<department>.<type>` |
| `enabled` | `true` | Включение в операции и DAG-план |
| `tags` | `[]` | Пользовательские метки, на матчинг не влияют |
| `registry_refs` | `[]` | Ссылки `license_type` + непустой `rd_id` для lookup-выписок |

Нужен хотя бы один элемент в `departments` или `license_types`. Все ссылки должны существовать;
дубликаты типов после раскрытия и дубликаты `(license_type, rd_id)` запрещены. При нескольких ссылках
одного типа атомарные fetch/reconcile требуют явный `rd_id`, а документы разделяются через
`refs/<rd_id>`.

Переименование `id` меняет идентичность state и DAG-задач. Изменение `name` при `{company_name}`
меняет каталог документов, но не state.

## `license_types`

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

Поля ведомства:

| Ключ | Обязательность и default | Описание |
| --- | --- | --- |
| `title` | обязателен | Человекочитаемое название |
| `authority_any` | обязателен, минимум 1 | Подстроки органа лицензирования |
| `url` | `null` | Информационный URL ведомства |
| `lag_grace_days` | `null` | Переопределение `reconcile.lag_grace_days`, 1–365 |
| `registry` | см. defaults ниже | Источник реестра и выписки |
| `types` | обязателен, минимум 1 | Mapping локальных id типов |

id ведомства — 2–24 символа, начинается со строчной латинской буквы и содержит только такие буквы,
цифры и `_`. id типа соответствует правилу slug компании.

Поля типа:

- `title` — обязательное название;
- `authority_any` — `null` наследует ведомственный список, явный список полностью заменяет его;
- `activity_all` — все подстроки обязательны;
- `activity_any` — достаточно одной подстроки;
- `activity_none` — исключающие подстроки;
- `required` — `false`; отсутствие обязательного типа отмечается в fetch-результате;
- `notes` — `null`; пояснение, не участвующее в матчинге.

Хотя бы одно из трёх правил активности обязательно. Нормализация приводит регистр, `ё`, кавычки и
пробелы к единой форме. Сначала проверяется орган, затем вид деятельности.

## `registry`

| Ключ | Default | Описание |
| --- | --- | --- |
| `adapter` | `none` | Тип источника |
| `dataset_id` | `null` | Идентификатор набора данных |
| `url` | `null` | URL snapshot/lookup |
| `path` | `null` | Локальный входной файл `file_csv` |
| `format` | `null` | `csv`, `xml`, `json`, `doc`, `xls` |
| `encoding` | `utf-8` | Кодировка файла |
| `delimiter` | `,` | Разделитель колонок |
| `activity_separator` | `;` | Разделитель видов деятельности в ячейке |
| `mapping` | `{}` | Соответствие колонок нормализованным полям |
| `status_map` | `null` | Списки формулировок для `active`, `suspended`, `terminated` |
| `refresh_h` | `24` | TTL до обновления snapshot, 1–168 часов |
| `max_age_h` | `48` | Возраст, после которого snapshot считается stale, 1–8760 часов |
| `max_bytes` | `null` | Лимит источника; иначе `reconcile.snapshot_max_bytes`, минимум 1000000 |
| `extract` | `enabled: false` | Получение документа по конкретной записи |

Доступные адаптеры: `none`, `file_csv`, `fstec_snapshot`, `rkn_snapshot`, `rosgvardia_snapshot`,
`mchs_lookup`, `obrnadzor_lookup`, `fsb_doc_files`, `roszdrav_xml`, `rostrans_file`,
`rostrans_lookup`. Зарезервированные, но ещё не реализованные адаптеры возвращают
`adapter_not_implemented` при обращении.

Для `file_csv` обязательны `path`, `mapping.inn`, `mapping.number` и один из `mapping.activity` или
`mapping.works`. Дополнительные mapping-поля: `ogrn`, `issued_at`, `valid_to`, `status`, `authority`,
`registry_number`. Для большинства `*_snapshot`, кроме имеющего источник по умолчанию
`fstec_snapshot`, обязателен `url`.

## `registry.extract`

```yaml
registry:
  adapter: rostrans_lookup
  extract:
    enabled: true
    form: auto
    path: ./incoming
```

| Ключ | Default | Описание |
| --- | --- | --- |
| `enabled` | `false` | Включать выписку в составные `fetch_company`/`fetch_all` |
| `form` | `auto` | `card`, `pdf` или `auto`: карточка с PDF fallback |
| `path` | `null` | Локальный каталог входных PDF; обязателен для `form: pdf` |

`card` поддерживается lookup-адаптерами `rostrans_lookup` и `mchs_lookup`. Для МЧС `registry_refs`
не обязателен при однозначном результате поиска по ИНН. Явный `fetch_registry_extract` работает и при `enabled: false`; `form` и
`extract_path` можно переопределить аргументами вызова.

PDF ищется как `<path>/<inn>_<department>_<license_type>*.pdf`. При нескольких совпадениях выбирается
самый свежий и добавляется предупреждение. Входные файлы проверяются при выполнении, а не при чтении
YAML.

## Переход со схемы 2 {: #migration }

- Заменить `version: 2` на `version: 3`.
- Перенести `run.output_dir` в обязательный `storage.output_root` для filesystem.
- Удалить раздел `events`: события записываются в `_events` выбранного storage.
- Удалить `reconcile.cache_dir` и `reconcile.report_dir`: используются `_registries` и `_reconcile`.
- Убрать `rbl.yaml`, `include` и зависимость от имён файлов; передать каталог со всеми YAML явно.
- В Python заменить `output_dir` на `output_root`, удалить `events_dir`, `cache_dir`, `report_dir`.
- В CLI использовать `--output-root`; старые path-флаги удалены.
