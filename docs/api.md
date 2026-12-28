# Python API

Основной вход — `RblClient` из корневого пакета. Все параметры после `*` являются keyword-only.
Типы путей — `pathlib.Path`; режимы вывода — `Literal["stdout", "file", "both"]`.

```python
from rbl_fetch import RblClient

rbl = RblClient.from_config("config/local.yaml")
```

## RblClient

### `RblClient.from_config(path)`

Читает и валидирует явно переданный YAML-файл или каталог и возвращает клиент. `path` принимает
`str | Path`; автоматического пути по умолчанию нет. Из каталога рекурсивно загружаются все
`.yaml`/`.yml` независимо от их имён. Ошибки чтения, схемы и ссылок вызывают `ConfigError`. Один
клиент можно переиспользовать; методы не меняют его исходную конфигурацию.

Прямой `RblClient(LoadedConfig)` предназначен для расширенной интеграции, которая уже загрузила
конфиг через `load_config`. Обычный код использует `from_config`.

### `fetch_egrul`

```python
rbl.fetch_egrul(
    company_id,
    *,
    output_root=None,
    storage=None,
    emit_mode=None,
    dry_run=None,
    retention_days=None,
    user_agent=None,
    retries=None,
    timeouts=None,
    base_url=None,
    poll_interval_s=None,
    poll_timeout_s=None,
    egrul_layout=None,
)
```

Получает один PDF ЕГРЮЛ компании, разбирает все её настроенные типы и обновляет baseline. Не
вызывает ведомственные адаптеры. Возвращает `OperationResult` с `operation="fetch_egrul"`.

- `company_id: str` — обязательный идентификатор из `companies[].id`.
- `retries: Retries | None`, `timeouts: Timeouts | None` — типизированные группы из
  `rbl_fetch.config.models`.
- `output_root: Path | None` — корень filesystem на один вызов; для S3 запрещён.
- `storage: StorageCfg | None` — полное переопределение filesystem/S3, включая bucket/prefix.
- Остальные параметры соответствуют одноимённым полям `run`, `egrul` и `storage`.

### `fetch_registry_extract`

```python
rbl.fetch_registry_extract(
    company_id,
    license_type,
    *,
    rd_id=None,
    output_root=None,
    storage=None,
    emit_mode=None,
    dry_run=None,
    retention_days=None,
    user_agent=None,
    read_timeout_s=None,
    layout=None,
    form=None,
    extract_path=None,
)
```

Получает одну ведомственную выписку и не обращается к ЕГРЮЛ. `license_type` должен быть полным
`department.type`; компания должна быть подписана на него.

- `rd_id: str | None` — конкретная ссылка. При одной настроенной ссылке выводится автоматически;
  при нескольких обязателен для `card`/`auto`. Явное значение имеет приоритет над YAML.
- `form: Literal["auto", "card", "pdf"] | None` — форма на один вызов.
- `extract_path: Path | None` — каталог входных PDF; для `form="pdf"` обязателен, если его нет в YAML.
- `read_timeout_s: float | None` — таймаут чтения lookup-запроса.
- `layout: str | None` — шаблон каталога документа.
- Общие параметры соответствуют таблице в [Операциях](operations.md#fetch-overrides).

Возвращает событие с одной компанией и не более чем одним элементом `registry_extracts`.
Операционные ошибки источника возвращаются как `PARTIAL`; невалидный scope — как `ConfigError`.

### `reconcile_license`

```python
rbl.reconcile_license(
    company_id,
    license_type,
    *,
    rd_id=None,
    output_root=None,
    storage=None,
    emit_mode=None,
    offline=None,
    refresh=None,
    fail_on_mismatch=None,
    lag_grace_days=None,
    download_timeout_s=None,
    snapshot_max_bytes=None,
)
```

Вычисляет один вердикт по сохранённой baseline. Не получает ЕГРЮЛ или новую карточку. Для
lookup-реестра `rd_id` выбирает одну из нескольких сохранённых карточек; при одной его можно
опустить. Для snapshot-реестра `rd_id` не требуется.

Все необязательные параметры описаны в [таблице reconcile](operations.md#reconcile-overrides).
`refresh=False` запрещает принудительное обновление на вызов, а `refresh=None` означает обычный TTL.
`offline` и `fail_on_mismatch` принимают `bool | None`.

### Составные методы

```python
rbl.fetch_company(company_id, *, include_extracts=True, ...)
rbl.fetch_all(*, include_extracts=True, ...)
rbl.reconcile_company(company_id, *, license_type=None, ...)
rbl.reconcile_type(license_type, *, companies=None, ...)
rbl.reconcile_department(department_id, ...)
```

`fetch_company` и `fetch_all` принимают тот же набор путей, storage, run и EGRUL-параметров, что
`fetch_egrul`, плюс `include_extracts` и `layout`. `include_extracts=True` добавляет все включённые
ведомственные выписки; `False` ограничивает вызов ЕГРЮЛ.

`reconcile_company` принимает необязательный полный `license_type`. `reconcile_type` дополнительно
принимает `companies: list[str] | None`. Все составные сверки принимают полный набор параметров
`reconcile_license`, кроме `rd_id`: агрегированный отчёт сохраняет существующее представление по
типам. Для выбора конкретной карточки используйте `reconcile_license`.

Каждая композиция возвращает общий `OperationResult` и `run_id`. Подробности объёма и изоляции
ошибок — в [Операциях](operations.md#compositions).

## Функции совместимости

Корневой пакет сохраняет свободные функции для существующих интеграций:

```python
fetch_all(config_path, *, output_root=None, storage=None, emit_mode=None,
          dry_run=None, include_extracts=True)
fetch_company(config_path, company_id, *, output_root=None, storage=None,
              emit_mode=None, dry_run=None, include_extracts=True)

reconcile_company(config_path, company_id, *, license_type=None, output_root=None,
                  storage=None, emit_mode=None, offline=None, refresh=None,
                  fail_on_mismatch=None)
reconcile_type(config_path, license_type, *, companies=None, output_root=None,
               storage=None, emit_mode=None, offline=None, refresh=None,
               fail_on_mismatch=None)
reconcile_department(config_path, department_id, *, output_root=None, storage=None,
                     emit_mode=None, offline=None, refresh=None, fail_on_mismatch=None)
```

Каждая функция создаёт `RblClient.from_config(config_path)` и делегирует одноимённому методу. Для
серии вызовов и новых атомарных операций создайте клиент явно. Числовых кодов выхода эти функции
не возвращают.

## OperationResult

```python
@dataclass(frozen=True)
class OperationResult:
    status: RunStatus
    event: dict[str, Any]
    artifacts: list[str]
```

- `status` — `RunStatus` операции.
- `event` — полное событие; для dry-run содержит план вместо обычного run envelope.
- `artifacts` — локальные пути или S3 URI записанных событий, отчётов и манифестов.
- `summary` — свойство со словарём `run_id`, `operation`, `status`, `totals`, `artifacts`.
- `raise_for_failure()` — вызывает `RunFailedError` для `FAILED` и `RetryLaterError` для
  `RETRY_LATER`; для остальных статусов завершается без исключения.

### RunStatus

| Член | Строка | Условие |
| --- | --- | --- |
| `SUCCESS` | `success` | Успех или отсутствие изменений |
| `PARTIAL` | `partial` | Частичный результат/недоступный источник |
| `MISMATCHES` | `mismatches` | Вердикты требуют разбора |
| `FAILED` | `failed` | Ошибка выполнения или жёсткий mismatch gate |
| `RETRY_LATER` | `retry_later` | Капча ЕГРЮЛ |

### Исключения результата

`OperationError` хранит результат в атрибуте `result`. `RunFailedError` и `RetryLaterError`
наследуют его. `ConfigError` не наследует `OperationError`, потому что возникает до операции и не
имеет события. Его атрибут `problems` содержит список конкретных ошибок.

## Планирование Airflow

### `department_plan(config_path, department_id)`

Загружает конфиг и возвращает `DepartmentPlan` без импорта Airflow. Неизвестное ведомство вызывает
`ConfigError`.

```python
@dataclass(frozen=True)
class DepartmentPlan:
    department: str
    title: str
    license_types: tuple[LicenseTypePlan, ...]

@dataclass(frozen=True)
class LicenseTypePlan:
    department: str
    type_id: str
    license_type: str
    title: str
    companies: tuple[str, ...]
```

`LicenseTypePlan.companies` содержит только включённые компании, подписанные на тип. План описывает
работу, но не создаёт DAG и не выполняет сеть.

## Расширенная конфигурация

Модуль `rbl_fetch.config` экспортирует:

| Имя | Назначение |
| --- | --- |
| `load_config(path)` | Прочитать один YAML или рекурсивно объединить каталог и вернуть `LoadedConfig` |
| `Config` | Строгая модель всей конфигурации |
| `LoadedConfig` | Конфиг, provenance файлов, хэш, корень и layout |
| `ConfigFile` | Относительный путь и SHA-256 одного YAML |
| `ConfigError` | Список ошибок конфигурации в `problems` |
| `QualifiedType` | Тип с разрешёнными правилами ведомства и grace period |
| `apply_filters(config, ...)` | Ограничить конфиг списками companies/departments/license_types |
| `resolve_types(config, company)` | Получить упорядоченные `QualifiedType` компании |

`StorageCfg`, `Retries` и `Timeouts` находятся в `rbl_fetch.config.models`. Эти низкоуровневые
абстракции нужны для расширений и интеграций; атомарные операции клиента разрешают их самостоятельно.

`rbl_fetch.__version__` содержит версию пакета. Числовые коды принадлежат только CLI и перечислены в
[Операциях](operations.md#cli).
