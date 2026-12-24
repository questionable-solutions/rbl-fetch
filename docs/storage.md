# Хранение документов

## Два backend

```yaml
storage:
  kind: filesystem
  egrul_layout: "{company_id}"
  layout: "{company_id}/{department}/{license_type}/{year}"
  keep: current
  write_manifest: true
```

`filesystem` сохраняет документы по относительным путям от эффективного `output_dir`. Аргумент
операции `storage` может целиком заменить `StorageCfg`, а `layout`/`egrul_layout` — только шаблон
пути одного вызова.

Для S3 или S3-совместимого сервиса установите extra и настройте:

```yaml
storage:
  kind: s3
  egrul_layout: "{company_id}"
  layout: "{company_id}/{department}/{license_type}/{year}"
  s3:
    bucket: licenses
    prefix: rbl
    endpoint_url: "https://storage.example.local"
    region_name: "ru-central1"
```

Обязателен только `bucket`; `prefix`, `endpoint_url` и `region_name` необязательны. Документ получает URI `s3://bucket/key`.

Используется стандартная цепочка учётных данных AWS: переменные окружения, shared config или IAM role. Секреты не записываются в YAML.

## Что остаётся локальным

В FS/S3 отправляется только содержимое документов:

- PDF ЕГРЮЛ;
- PDF выписок реестров;
- нормализованный `card.json`;
- исходный `card.html`.

`current.json`, `_state`, `_events`, `_reconcile`, `_manifests` и `_registries` всегда остаются в локальной файловой системе. Локальный `output_dir` должен быть общим или постоянным для связанных workers.

## Раскладка

`egrul_layout` по умолчанию `{company_id}` и не может содержать ведомство или тип: PDF ЕГРЮЛ один на организацию.

`layout` описывает артефакты реестров и поддерживает:

- `{company_id}`;
- `{department}`;
- `{license_type}` — локальный id типа, требует `{department}`;
- `{year}`;
- `{extract_date}`;
- `{inn}`.

Абсолютные пути, `..` и пустые сегменты запрещены. Если для одного типа настроено несколько
`registry_refs`, после layout добавляется `refs/<rd_id>`, чтобы каждая карточка имела собственный
`current.json`. `rd_id` экранируется как безопасный сегмент URL-пути.

```text
<output_dir>/
  company-a/
    <inn>_EGRUL_<date>_<number>.pdf
    current.json
    archive/
    rostrans/prr_port/2026/
      <inn>_rostrans_prr_port_<date>.card.json
      <inn>_rostrans_prr_port_<date>.card.html
      current.json
      archive/
  _state/company-a.json
  _events/
  _reconcile/
  _manifests/
  _registries/
```

При S3 дерево документов образует ключи в bucket, а локальное дерево содержит указатели и служебные данные. `output_dir` при этом остаётся локальным корнем state/current/манифестов и базой относительных ключей; bucket и prefix задаются эффективным `StorageCfg`.

## Актуальные версии и архив

`keep: current` хранит один актуальный документ в каждом каталоге:

1. Новые данные записываются через временный файл для FS либо отдельный объект для S3.
2. Прежняя версия перемещается в `archive/`.
3. Новая версия становится доступной по постоянному пути/ключу.
4. Локальный `current.json` переключается атомарным переименованием.

`keep: all` сохраняет каждую новую версию и не ведёт archive. Побайтно совпадающий документ повторно не записывается.

`current.json` использует схему 2 и `kind: egrul` или `kind: registry`. Указатель содержит путь или S3 URI, хэш, размер, дату и связанные файлы. Если указатель повреждён, хранилище ищет самый свежий подходящий документ.

`run.retention_days` применяется к архивам; актуальный документ автоматически не удаляется.

## Идемпотентность

ЕГРЮЛ скачивается и разбирается для определения diff. При отсутствии изменений актуальный PDF не переписывается, а `extract.stored` равен `false`.

Карточки сравниваются по исходному содержимому, статусу и `registry_version`. Изменение только `fetched_at` не создаёт новую версию. Ошибка одного типа не удаляет предыдущий артефакт из состояния. Одиночная выписка обновляет только `(license_type, rd_id)` и сохраняет baseline ЕГРЮЛ и остальные карточки.
