# rbl-fetch

Библиотека и CLI для выписок ЕГРЮЛ с УКЭП, карточек ведомственных реестров и сверки лицензий.
Документы, состояние и события сохраняются в едином filesystem- или S3-backend. Airflow
подключается отдельно через TaskFlow.

## Одна выписка реестра

```python
from pathlib import Path
from rbl_fetch import RblClient

rbl = RblClient.from_config("config/local.yaml")

result = rbl.fetch_registry_extract(
    company_id="company-a",
    license_type="rostrans.prr_port",
    rd_id="1100000000",
    output_root=Path("/srv/rbl/one-off"),
)
result.raise_for_failure()
print(result.summary)
```

Вызов получает одну карточку реестра для одной компании и типа лицензии. Он не скачивает ЕГРЮЛ и
не обходит остальные лицензии. `output_root` и другие аргументы переопределяют настройки только для
этого вызова; конфигурация клиента остаётся источником значений по умолчанию. Путь к YAML-файлу или
каталогу конфигурации всегда передаётся явно.

## Две независимые концепции

- **fetch** получает первичные документы и обновляет состояние. `fetch_egrul(company_id)` работает
  с одним PDF ЕГРЮЛ компании, а `fetch_registry_extract(company_id, license_type)` — с одной
  ведомственной выпиской. PDF ЕГРЮЛ всегда относится ко всей компании и содержит все её лицензии.
- **reconcile** сравнивает уже сохранённое состояние ЕГРЮЛ с реестром.
  `reconcile_license(company_id, license_type)` возвращает один вердикт, событие и отчёт. Сверка
  может обновить кэш снапшота, но не меняет документы и состояние.

`fetch_company`, `fetch_all`, `reconcile_company`, `reconcile_type` и `reconcile_department` —
составные операции для нескольких документов или компаний. Их состав и побочные эффекты описаны в
документации.

## Установка и проверка

```bash
pip install .
pip install '.[s3]'

rbl-fetch validate-config --config config/local.yaml
```

Для разработки:

```bash
make setup
make check
make build
make docs-serve
```

## Документация

- [Быстрый старт](docs/quickstart.md) — установка, минимальный конфиг и первые вызовы.
- [Концепции и глоссарий](docs/concepts.md) — предметная область, состояние, источники и хранение.
- [Операции](docs/operations.md) — атомарность, составные вызовы, переопределения и CLI.
- [Python API](docs/api.md) — клиент, функции совместимости, результаты, ошибки и DAG-планирование.
- [Конфигурация](docs/configuration.md) — все разделы YAML и правила ссылок.
- [Источники данных](docs/sources.md) — ЕГРЮЛ, snapshot/lookup и адаптеры ведомств.
- [Хранение](docs/storage.md) — файловая система, S3, layout, current и архив.
- [События и состояние](docs/events.md) — поля событий, вердикты, отчёты и state.
- [Airflow](docs/airflow.md) — готовый DAG и фабрика ведомственных DAG.
- [Архитектура](docs/architecture.md) — модули и направление зависимостей.
- [Разработка](docs/development.md) — зависимости, тесты и сборка.

Эталонные конфиги: [single](examples/config/single.yaml) и [split](examples/config/split/). Их
нужно передавать по конкретному пути, а не через общий `examples/config`. Реальные реквизиты, выписки
и выгрузки реестров в репозиторий не попадают.
