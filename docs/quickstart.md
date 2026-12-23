# Быстрый старт

## Установка

Для использования как библиотеки:

```bash
pip install .
```

Для документов в S3:

```bash
pip install '.[s3]'
```

Для разработки требуется `uv`:

```bash
uv sync --frozen --all-groups
```

Airflow устанавливается и настраивается отдельно. Библиотека от него не зависит.

## Минимальная конфигурация

Создайте `config/local.yaml` с реальными реквизитами компании:

```yaml
version: 2

run:
  output_dir: ./data
  user_agent: "rbl-fetch/0.4 (+licensing@example.com)"

events:
  path: ./data/_events

companies:
  - id: company-a
    name: 'ООО «Пример»'
    inn: "0000000000"
    license_types: [fstec.tzki]

license_types:
  fstec:
    title: "ФСТЭК России"
    authority_any: ["ФСТЭК"]
    registry:
      adapter: none
    types:
      tzki:
        title: "ТЗКИ"
        activity_all: ["техническая защита конфиденциальной информации"]
```

Пути относительно конфига разрешаются от его каталога. Не используйте пример с заглушечным ИНН для реального прогона.

Проверка конфигурации без сети и записи файлов:

```bash
rbl-fetch validate-config --config config/local.yaml
rbl-fetch fetch --config config/local.yaml --dry-run
```

## Получить компанию

```python
from rbl_fetch import fetch_company

result = fetch_company("config/local.yaml", "company-a")
result.raise_for_failure()
```

Операция скачивает PDF ЕГРЮЛ, разбирает лицензии, обновляет состояние и записывает событие. Если у ведомства включены выписки реестров, они получаются в той же операции.

## Сверить один тип

```python
from rbl_fetch import RunStatus, reconcile_type

result = reconcile_type("config/local.yaml", "fstec.tzki")

if result.status is RunStatus.MISMATCHES:
    print("Есть расхождения", result.event["by_verdict"])
else:
    result.raise_for_failure()
```

Сверка читает ранее сохранённое состояние и не меняет документы или состояние. При первом запуске без базы вердикт `no_egrul_state` показывает отсутствие исходной точки.

## Эталонные конфиги

В репозитории есть одинаковые по смыслу раскладки:

- [single](https://github.com/questionable-solutions/rbl-fetch/blob/main/config/example.yaml);
- [split](https://github.com/questionable-solutions/rbl-fetch/tree/main/config/split).

Они содержат только обезличенные заглушки. Реальные `config/local.yaml` и `config/local/` исключены из Git.
