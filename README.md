# rbl-fetch

Библиотека и CLI для выписок ЕГРЮЛ с УКЭП, карточек ведомственных реестров и сверки лицензий.
Документы сохраняются локально или в S3. Airflow подключается отдельно через TaskFlow.

## Быстрый пример

```python
from rbl_fetch import fetch_company

result = fetch_company("config/local.yaml", "company-a")
result.raise_for_failure()

print(result.status)
print(result.summary)
```

Один вызов получает одну компанию: PDF ЕГРЮЛ, изменения лицензий и настроенные выписки реестров.
Результат содержит понятный статус, полное событие и ссылки на артефакты. Для работы с ним не нужно
знать числовые коды CLI.

Другие явные операции: `fetch_all`, `reconcile_company`, `reconcile_type`, `reconcile_department`.

## Установка и проверка

```bash
pip install .          # файловое хранение
pip install '.[s3]'    # дополнительно S3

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

- [Быстрый старт и минимальный конфиг](docs/quickstart.md)
- [Операции, границы работы и статусы](docs/operations.md)
- [Airflow и фабрика ведомственных DAG](docs/airflow.md)
- [Конфигурация](docs/configuration.md)
- [Файловое и S3-хранение](docs/storage.md)
- [События, состояние и вердикты](docs/events.md)
- [Источники данных](docs/sources.md)
- [Архитектура](docs/architecture.md)
- [Разработка и зависимости](docs/development.md)

Эталонные конфиги: [single](config/example.yaml) и [split](config/split/). Реальные реквизиты,
выписки и выгрузки реестров в репозиторий не попадают.
