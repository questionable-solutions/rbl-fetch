# Быстрый старт

## Установка

```bash
pip install .
```

Для хранения в S3:

```bash
pip install '.[s3]'
```

Airflow устанавливается отдельно. Для разработки используйте `make setup`.

## Минимальная конфигурация

Создайте `config/local.yaml` с реальными реквизитами компании:

```yaml
version: 3

run:
  user_agent: "rbl-fetch/0.6 (+licensing@example.com)"

storage:
  kind: filesystem
  output_root: ./data
  egrul_layout: "{company_name}"
  layout: "{company_name}/{department}/{license_type}/{year}"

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

Все постоянные данные попадут в `./data`, а каталог компании будет называться `ООО «Пример»` с
сохранением пробелов и кавычек. Относительные пути разрешаются от каталога конфигурации. Заглушечный
ИНН нельзя использовать для реального запроса.

Путь к конфигурации всегда указывается явно:

```bash
rbl-fetch validate-config --config config/local.yaml
rbl-fetch fetch --config config/local.yaml --dry-run
```

Можно передать каталог вместо файла. Тогда рекурсивно загрузятся все его `.yaml` и `.yml`, а имена
файлов и подкаталогов не будут иметь значения. См. [Конфигурацию](configuration.md#formats).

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

Сверка читает ранее сохранённое состояние из того же storage. Snapshot-адаптер готовит сохранённую
выгрузку реестра; lookup-адаптер использует сохранённую карточку. Без PDF ЕГРЮЛ возвращается
`no_egrul_state`: наличие одной карточки само по себе не создаёт базу для сравнения.

## Изменить filesystem root для одного вызова

```python
from pathlib import Path

result = rbl.reconcile_license(
    "company-a",
    "fstec.tzki",
    output_root=Path("/srv/rbl/one-off"),
)
```

Вызов читает state и пишет событие с отчётами в `/srv/rbl/one-off`. Явный аргумент имеет приоритет
над YAML и не влияет на следующий вызов. Для S3 вместо `output_root` передайте полный `StorageCfg` в
`storage`. Полный список параметров находится на страницах [Операции](operations.md) и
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
используйте `fetch_egrul` или `fetch_company(..., include_extracts=False)`. Составные сверки обходят
выбранные компании и типы, а ведомственный snapshot готовят один раз на прогон.

## Эталонные конфиги

В репозитории есть одинаковые по смыслу примеры:

```bash
rbl-fetch validate-config --config examples/config/single.yaml
rbl-fetch validate-config --config examples/config/split
```

Они содержат обезличенные заглушки. Не передавайте общий `examples/config`: он содержит две
альтернативные конфигурации сразу. Реальные `config/local.yaml` и `config/local/` исключены из Git.
