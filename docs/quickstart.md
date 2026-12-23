# Быстрый старт

## Установка

```bash
pip install .
```

Для документов в S3:

```bash
pip install '.[s3]'
```

Airflow устанавливается отдельно. Для разработки используйте `make setup`.

## Минимальная конфигурация

Создайте `config/local.yaml` с реальными реквизитами компании:

```yaml
version: 2

run:
  output_dir: ./data
  user_agent: "rbl-fetch/0.5 (+licensing@example.com)"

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

Относительные пути разрешаются от каталога конфигурации. Заглушечный ИНН нельзя использовать для
реального запроса.

```bash
rbl-fetch validate-config --config config/local.yaml
rbl-fetch fetch --config config/local.yaml --dry-run
```

## Создать клиент

```python
from rbl_fetch import RblClient

rbl = RblClient.from_config("config/local.yaml")
```

`from_config` читает и проверяет YAML. Дальше методы принимают только идентификаторы работы и
необязательные переопределения. Один клиент можно использовать для серии операций: исходный конфиг
не меняется между вызовами.

## Получить PDF ЕГРЮЛ

```python
result = rbl.fetch_egrul("company-a")
result.raise_for_failure()
```

Метод скачивает один PDF компании, разбирает все настроенные для неё типы лицензий, обновляет diff
и состояние ЕГРЮЛ. Он не получает ведомственные карточки. Нельзя запросить отдельный ЕГРЮЛ для
`fstec.tzki`: у компании один общий PDF, содержащий раздел со всеми лицензиями.

## Получить одну выписку реестра

Для примера ниже нужен адаптер `rostrans_lookup`, включённый `registry.extract` и `registry_refs`
с известным `rd_id`.

```python
result = rbl.fetch_registry_extract(
    company_id="company-a",
    license_type="rostrans.prr_port",
    rd_id="1100000000",
)
result.raise_for_failure()
print(result.event["companies"][0]["registry_extracts"][0]["path"])
```

Получаются только нормализованная карточка и связанный HTML либо PDF. ЕГРЮЛ и другие типы не
запрашиваются. При единственной настроенной ссылке `rd_id` можно опустить; при нескольких он
обязателен. Явный `rd_id` переопределяет ссылку из конфигурации только на один вызов.

## Сверить один тип

```python
from rbl_fetch import RunStatus

result = rbl.reconcile_license("company-a", "fstec.tzki")

if result.status is RunStatus.MISMATCHES:
    print(result.event["by_verdict"])
else:
    result.raise_for_failure()
```

Сверка читает ранее сохранённое состояние. Snapshot-адаптер готовит кэш реестра; lookup-адаптер
использует сохранённую карточку. Без PDF ЕГРЮЛ возвращается `no_egrul_state`: наличие одной
карточки само по себе не создаёт базу для сравнения.

## Изменить пути для одного вызова

```python
from pathlib import Path

result = rbl.reconcile_license(
    "company-a",
    "fstec.tzki",
    output_dir=Path("/srv/rbl/state"),
    cache_dir=Path("/srv/rbl/registry-cache"),
    report_dir=Path("/srv/rbl/reports"),
    events_dir=Path("/srv/rbl/events"),
)
```

Явный аргумент имеет приоритет над YAML. Переопределение не сохраняется в клиенте и не влияет на
следующий вызов. Полный список параметров находится на страницах [Операции](operations.md) и
[Python API](api.md).

## Составные операции

```python
rbl.fetch_company("company-a")
rbl.fetch_all()
rbl.reconcile_company("company-a")
rbl.reconcile_type("fstec.tzki")
rbl.reconcile_department("fstec")
```

`fetch_company` получает ЕГРЮЛ и все настроенные выписки компании. Для получения только ЕГРЮЛ
используйте `fetch_egrul` или `fetch_company(..., include_extracts=False)`. Составные сверки
обходят выбранные компании и типы, а ведомственный snapshot готовят один раз на прогон.

## Эталонные конфиги

В репозитории есть одинаковые по смыслу раскладки [single](configuration.md#formats) и
[split](configuration.md#formats). Они содержат только обезличенные заглушки. Реальные
`config/local.yaml` и `config/local/` исключены из Git.
