# Хранение

## Единый backend

`storage` — обязательный раздел конфигурации. Через один `DocumentStore` сохраняются все постоянные
результаты:

- PDF ЕГРЮЛ и документы ведомственных реестров;
- нормализованные карточки и исходный HTML;
- указатели `current.json` и архив;
- состояние компаний;
- события, JSON/CSV-отчёты и манифесты;
- снапшоты реестров и их `latest.json`.

Filesystem хранит это дерево под `storage.output_root`. S3 использует те же относительные ключи под
`s3://<bucket>/<prefix>/`. Отдельных путей для событий, state, отчётов и snapshot cache нет.

## Filesystem

```yaml
storage:
  kind: filesystem
  output_root: /data/rbl
  egrul_layout: "{company_name}"
  layout: "{company_name}/{department}/{license_type}/{year}"
  keep: current
  write_manifest: true
```

`output_root` обязателен. Относительный путь разрешается от корня явно переданной конфигурации.
Аргумент операции `output_root=Path(...)` меняет этот корень только на один вызов. Аргумент `storage`
может целиком заменить `StorageCfg`, а `layout`/`egrul_layout` — только соответствующий шаблон.

## S3

```yaml
storage:
  kind: s3
  s3:
    bucket: licenses
    prefix: rbl
    endpoint_url: "https://storage.example.local"
    region_name: "ru-central1"
```

Обязателен `bucket`; `prefix`, `endpoint_url` и `region_name` необязательны. `output_root` для S3
запрещён: корнем служат bucket и prefix. Для смены bucket/prefix на один вызов передайте полный
`StorageCfg` в аргументе `storage`.

Установите зависимость `pip install '.[s3]'`. По умолчанию используется стандартная цепочка учётных
данных AWS: переменные окружения, shared config или IAM role.

Ключи можно передать явно из кода через `S3Cfg`, например после их получения из внешнего хранилища
секретов:

```python
from rbl_fetch.config.models import S3Cfg, StorageCfg

storage = StorageCfg(
    kind="s3",
    s3=S3Cfg(
        bucket="licenses",
        prefix="rbl",
        endpoint_url="https://storage.example.local",
        region_name="ru-central1",
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
    ),
)
result = rbl.fetch_all(storage=storage)
```

`access_key_id` и `secret_access_key` задаются только вместе. Сами ключи не нужно записывать в YAML.

`OperationResult.artifacts` и ссылки в событиях содержат `s3://bucket/key`. Локальные пути подов не
попадают в persistent-метаданные.

## Каталоги и служебные префиксы

`egrul_layout` по умолчанию `{company_id}` и не может содержать ведомство или тип: PDF ЕГРЮЛ один на
организацию. `layout` описывает документы реестров.

Доступны placeholders:

- `{company_id}` — стабильный slug;
- `{company_name}` — точное `companies[].name`, включая ООО, кавычки и пробелы;
- `{department}`;
- `{license_type}` — локальный id типа, требует `{department}`;
- `{year}`;
- `{extract_date}`;
- `{inn}`.

`{company_name}` не транслитерируется и не превращается в slug. Например, компания с именем
`ООО «Пример»` получает каталог с тем же именем. Разделители пути внутри имени, абсолютные пути,
пустые сегменты и `..` запрещены. Если шаблон использует имя без `company_id`, одинаковые имена
компаний отклоняются при валидации конфигурации.

Если для одного типа настроено несколько `registry_refs`, после layout добавляется `refs/<rd_id>`,
чтобы каждая карточка имела собственный `current.json`. `rd_id` экранируется как безопасный сегмент
URL-пути.

Пример filesystem-дерева:

```text
/data/rbl/
├── ООО «Пример»/
│   ├── <inn>_EGRUL_<date>_<number>.pdf
│   ├── current.json
│   ├── archive/
│   └── rostrans/prr_port/2026/
│       ├── <inn>_rostrans_prr_port_<date>.card.json
│       ├── <inn>_rostrans_prr_port_<date>.card.html
│       ├── current.json
│       └── archive/
├── _state/company-a.json
├── _events/<mode>/<year>/<month>/<run_id>.json
├── _reconcile/<year>/<month>/<run_id>.json
├── _reconcile/<year>/<month>/<run_id>.csv
├── _manifests/<run_id>.json
└── _registries/fstec/<dataset_id>/
    ├── latest.json
    └── <date>/<dataset_id>.csv
```

Для S3 дерево образует ключи с теми же сегментами после `prefix`. Имя state остаётся привязанным к
`company_id`, поэтому смена layout или имени каталога не переносит и не дублирует baseline.

## Актуальные версии и архив

`keep: current` хранит один актуальный набор документов в каждом каталоге:

1. Новые данные записываются в backend.
2. Прежняя версия перемещается в `archive/`.
3. Новый `current.json` сохраняет ссылки на актуальные файлы.

Filesystem применяет временный файл и атомарное переименование при записи отдельного объекта. S3
использует `put_object` для документов и JSON, а архивирование выполняет через copy + delete.

`keep: all` сохраняет каждую новую версию и не ведёт archive. Побайтно совпадающий документ повторно
не записывается. `current.json` использует схему 2 и `kind: egrul` или `kind: registry`. Указатель
содержит путь или S3 URI, хэш, размер, дату и связанные файлы. Если указатель повреждён, хранилище
ищет самый свежий подходящий документ в том же backend.

`run.retention_days` применяется к архивам; актуальный документ автоматически не удаляется.

## Снапшоты и KubernetesExecutor

Snapshot — это полная выгрузка ведомственного реестра. Она переиспользуется между компаниями и
задачами, чтобы не скачивать большой файл для каждой сверки. `latest.json` содержит метаданные TTL и
ссылку на сохранённую выгрузку.

В S3-режиме снапшоты тоже находятся в bucket. `offline` читает последний снапшот из выбранного
backend, поэтому новая задача в новом поде может продолжить работу без локального диска предыдущего.
Парсер использует полученные байты; временная материализация файла, если нужна конкретному адаптеру,
не является хранилищем.

Для filesystem в KubernetesExecutor нужен общий постоянный том с `output_root`. Для S3 общий том не
требуется. Явные локальные входные файлы `file_csv` и `registry.extract.path` должны быть доступны
поду отдельно.

## Идемпотентность

ЕГРЮЛ скачивается и разбирается для определения diff. При отсутствии изменений актуальный PDF не
переписывается, а `extract.stored` равен `false`.

Карточки сравниваются по исходному содержимому, статусу и `registry_version`. Изменение только
`fetched_at` не создаёт новую версию. Ошибка одного типа не удаляет предыдущий артефакт из состояния.
Одиночная выписка обновляет только `(license_type, rd_id)` и сохраняет baseline ЕГРЮЛ и остальные
карточки.
