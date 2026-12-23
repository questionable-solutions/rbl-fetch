# rbl-fetch

**Russian Business Licence Fetch** — библиотека и CLI для официальных выписок ЕГРЮЛ с УКЭП,
карточек ведомственных реестров и сверки лицензий по списку компаний.

Основной путь использования — вызвать `fetch()` или `reconcile()` из Python. Те же операции
доступны через CLI и готовый TaskFlow-адаптер. Airflow не является зависимостью библиотеки.

## Быстрый старт

Требуется Python 3.12+ и `uv` для разработки.

```bash
uv sync --frozen
uv run rbl-fetch validate-config --config config/example.yaml
uv run rbl-fetch validate-config --config config/split/
```

Конфигурация принимает один YAML-файл или каталог с файлом на раздел. Обе раскладки дают
одинаковый канонический конфиг и `config_sha256`.

### Вызов из Python

```python
from rbl_fetch import fetch, reconcile

fetched = fetch("config/local.yaml")
print(fetched.event["totals"], fetched.exit_code)

# Только один ведомственный тип у одной компании:
checked = reconcile(
    "config/local.yaml",
    companies=["company-a"],
    departments=["fstec"],
    license_types=["fstec.tzki"],
)
print(checked.event["by_verdict"], checked.exit_code)
```

Результат содержит полное событие `event`, код `exit_code` и список локальных артефактов
`artifacts`. Ошибки конфигурации вызывают `ConfigError`.

### TaskFlow

[`dags/rbl_taskflow.py`](dags/rbl_taskflow.py) содержит общий DAG `rbl_fetch` и фабрику
ведомственных DAG. Файл можно скопировать в DAG-каталог Airflow. Путь к конфигу общего DAG
задаётся переменной `RBL_FETCH_CONFIG`.

Фабрика вызывается явно только для нужных ведомств:

```python
from rbl_taskflow import build_department_dag

fstec_dag = build_department_dag("/srv/rbl/config", "fstec")
rostrans_dag = build_department_dag(
    "/srv/rbl/config",
    "rostrans",
    schedule="30 4 * * *",
)
```

Получается топология:

```text
rbl_fetch                         # все компании, последовательные запросы ЕГРЮЛ
└── fetch_all                     # также получает настроенные выписки реестров

rbl_reconcile_fstec
├── tzki                          # TaskGroup типа
│   ├── company-a
│   └── company-b
└── szki
    └── company-a
```

Для ручной сборки DAG достаточно публичного API:

```python
from airflow.decorators import task
from rbl_fetch import reconcile

@task
def reconcile_company_a() -> dict:
    result = reconcile(
        "/srv/rbl/config",
        companies=["company-a"],
        license_types=["fstec.tzki"],
    )
    if result.exit_code == 5:
        raise RuntimeError("reconcile failed")
    return {"run_id": result.event["run_id"], "totals": result.event["totals"]}
```

Коды 4 и 6 являются обработанным результатом, поэтому TaskFlow-адаптер не считает их сбоем.
Код 75 требует повтора после паузы. Ведомственные DAG используют `max_active_tasks=1`; общего
жёсткого cross-DAG триггера нет, расписания задаёт эксплуатация.

Пакет можно установить в среду workers (`pip install .`) либо разместить исходники в `include/`
и добавить `include/rbl-fetch/src` в `PYTHONPATH`. Служебный `output_dir` должен быть общим или
постоянным для fetch- и reconcile-workers, поскольку состояние и события хранятся локально.

## Конфигурация

Полная схема — [`spec.md`](spec.md) §4. Эталоны:

- [`config/example.yaml`](config/example.yaml) — single, все разделы в одном файле;
- [`config/split/`](config/split/) — split, `rbl.yaml` и отдельные файлы разделов.

Справочник двухуровневый: **ведомство → типы**. Полный id `fstec.tzki` используется в состоянии,
событиях, путях и фильтрах. Компания может перечислить типы точечно или раскрыть ведомство
через `departments: [fstec]`.

```yaml
license_types:
  fstec:
    title: "ФСТЭК России"
    authority_any: ["ФСТЭК", "техническому и экспортному контролю"]
    registry:
      adapter: fstec_snapshot
      dataset_id: "fstec-reg1"
    types:
      tzki:
        title: "Техническая защита конфиденциальной информации"
        activity_all: ["техническая защита конфиденциальной информации"]
        required: true
```

Для карточек реестра используются `registry.extract` и `companies[].registry_refs`:

```yaml
registry:
  adapter: rostrans_lookup
  extract: {enabled: true, form: auto}  # card | pdf | auto
```

```yaml
registry_refs:
  - {license_type: rostrans.prr_port, rd_id: "1100000000"}
```

`rdId` берётся из QR существующей выписки или из конфига. При `form: pdf` документ ищется
в `registry.extract.path` по маске `<ИНН>_<ведомство>_<тип>*.pdf`. `fetch --no-extracts`
пропускает получение карточек и сохраняет их прежнее состояние.

### Документы: файловая система или S3

По умолчанию документы сохраняются локально:

```yaml
storage:
  kind: filesystem
  egrul_layout: "{company_id}"
  layout: "{company_id}/{department}/{license_type}/{year}"
  keep: current
```

S3 и S3-совместимые сервисы:

```yaml
storage:
  kind: s3
  s3:
    bucket: licenses
    prefix: rbl
    endpoint_url: "https://storage.example.local"  # необязательно
    region_name: "ru-central1"                     # необязательно
```

Через выбранный backend проходят только документы: PDF ЕГРЮЛ, PDF выписок, `card.json` и
`card.html`. В событиях и указателях S3-документ обозначается как `s3://bucket/key`.
`current.json`, `_state`, `_events`, `_reconcile`, `_manifests` и `_registries` остаются локальными.

Доступ использует стандартную цепочку учётных данных AWS: переменные окружения, shared config
или IAM role. Секреты в YAML не записываются.

## Выходные данные

```text
<output_dir>/
  company-a/
    2540000000_EGRUL_2026-12-23_ЮЭ9965-26-274449277.pdf
    current.json                         # kind: egrul, схема 2
    archive/
    rostrans/prr_port/2026/
      2540000000_rostrans_prr_port_2026-12-23.card.json
      2540000000_rostrans_prr_port_2026-12-23.card.html
      current.json                       # kind: registry, схема 2
      archive/
  _state/company-a.json                  # схема 3
  _events/fetch/<year>/<month>/<run_id>.json
  _events/reconcile/<year>/<month>/<run_id>.json
  _registries/                           # локальный кэш снапшотов
  _reconcile/<year>/<month>/<run_id>.{json,csv}
  _manifests/<run_id>.json
```

Выписка ЕГРЮЛ одна на компанию. Артефакт типа — карточка или PDF реестра. `keep: current`
сохраняет актуальный документ и вытесняет прежний в `archive/`; `keep: all` ведёт полный ряд.
Побайтно совпадающие документы повторно не записываются. Для карточек изменения определяются
по содержимому, статусу и `registry_version`, а не по времени запроса.

События `fetch` и `reconcile` используют схему 3. Состояние содержит отдельно записи ЕГРЮЛ и
`registry_extracts[]`; статус ведомства не перезаписывает признак наличия лицензии в ЕГРЮЛ.
`reconcile` только читает состояние и может использовать статус уже сохранённой карточки.

Примеры находятся в [`examples/`](examples/).

## CLI

```bash
uv run rbl-fetch fetch --config config/local.yaml --output ./out
uv run rbl-fetch reconcile --config config/local.yaml --offline
uv run rbl-fetch fetch --config config/local.yaml --department fstec --license-type fstec.tzki
uv run rbl-fetch fetch --config config/local.yaml --no-extracts
```

| Код | Значение |
| --- | --- |
| 0 | Успех, включая отсутствие изменений |
| 2 | Ошибка конфигурации или аргументов |
| 4 | Частичный успех, включая недоступную выписку реестра |
| 5 | Все компании с ошибками или жёсткий `--fail-on-mismatch` |
| 6 | Сверка завершена, есть расхождения или неполнота |
| 75 | Капча/временная блокировка ЕГРЮЛ, повторить позже |

## Эксплуатационные ограничения

- Запросы ЕГРЮЛ последовательные, с паузой и честным `User-Agent`; капча автоматически не решается.
- Данные ЕГРЮЛ могут отставать от ведомства; окно настраивается `lag_grace_days`.
- Для источников с авторизацией или капчей используется внешняя нормализованная выгрузка `file_csv`.
- В выписках и карточках могут быть персональные данные; хранить их следует в контуре. В события
  и логи адреса и ФИО из карточек не попадают.
- На workers должны быть установлены Russian Trusted Root CA и актуальные промежуточные
  сертификаты Минцифры. TLS-проверка не отключается.
- Карточка реестра не выдаётся за выписку с УКЭП: `document_form` явно различает `card` и `pdf`.

## Разработка и карта кода

```bash
make setup
make check    # ruff + mypy + pytest
make build    # wheel и sdist через uv build
```

```text
src/rbl_fetch/
  api.py                 публичные fetch/reconcile и фильтры
  planning.py            состав ведомства без зависимости от Airflow
  pipeline.py            ЕГРЮЛ → diff → документы → состояние → событие
  registry_extracts.py   получение и сохранение артефактов типов
  reconcile.py           сверка, вердикты и отчёты
  documents.py           интерфейс документов + FileSystemStore/S3Store
  storage.py             layout, current.json, архив и ретенция
  registries/            адаптеры источников; формат ведомства живёт здесь
  config/                строгая схема и сборка single/split
  cli.py                 argparse и коды возврата

dags/rbl_taskflow.py     общий DAG и build_department_dag()
tests/unit/              тесты без сети; tests/fixtures/ — обезличенные данные
```

Направление зависимостей: CLI и Airflow вызывают `api.py`; операции используют конфигурацию,
источники, состояние и хранение. Airflow не импортируется библиотекой.

В репозитории нет реальных ИНН, выписок и выгрузок. Локальные конфиги `config/local.yaml` и
`config/local/` исключены через `.gitignore`.
