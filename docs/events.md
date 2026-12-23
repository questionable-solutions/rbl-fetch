# События, состояние и отчёты

## Общий конверт

События `fetch` и `reconcile` имеют `schema_version: 3` и содержат:

- `run_id`;
- `tool{name,version}`;
- `mode`;
- `started_at`, `finished_at`;
- `config_sha256`;
- `config_files[]{path,sha256}`;
- `totals`;
- `companies[]`;
- `warnings[]`.

Событие печатается в stdout одной JSON-строкой и/или записывается в `_events/<mode>/<year>/<month>/<run_id>.json`. TaskFlow возвращает компактный `summary`, а не полное событие.

## Событие `fetch`

Для каждой компании:

- `company_id`, `inn`, `ogrn`;
- `status`: `new`, `no_changes`, `changed`, `not_found`, `missing_required`, `partial`, `captcha_required`, `fetch_failed`, `parse_failed`, `signature_invalid`, `skipped`;
- `extract` — единственный PDF ЕГРЮЛ с `path`, `sha256`, `bytes`, `pages`, `number`, `date`, `stored`, `previous`;
- `licenses[]` — изменения с полным `license_type`, текущей и прежней записью;
- `registry_extracts[]` — форма документа, `rd_id`, ЕРУЛ, статус, версия, изменение, путь, хэш, `stored`, `previous`, `stale`;
- `storage[]` — запись артефактов по типам;
- `missing_required[]`;
- `unmatched[]` — записи, не отобранные правилами, с причиной;
- `errors[]`.

`change` лицензии: `appeared`, `changed`, `disappeared`, `unchanged`. `unchanged` попадает в событие при `events.include_unchanged: true`.

`registry_extracts[].change`: `appeared`, `changed`, `unchanged`, `unavailable`. Ошибка получения не подменяет предыдущий документ.

[Пример события fetch](https://github.com/questionable-solutions/rbl-fetch/blob/main/examples/event.example.json).

## Состояние компании

`_state/<company_id>.json`, схема 3:

- реквизиты компании;
- `last_run_id` и `last_extract`;
- `licenses[]` с отпечатком записи, первым/последним наблюдением и `active`/`gone`;
- `registry_extracts[]` с реквизитами, статусом, версией и ссылкой на документ.

Отпечаток лицензии вычисляется из `number|issued_at|valid_to|activity|authority` после нормализации. Статус ведомства хранится отдельно от наличия записи в ЕГРЮЛ.

Состояние пишет только fetch. Сверка его читает. При filtered-запуске типы вне scope сохраняются.

[Пример состояния](https://github.com/questionable-solutions/rbl-fetch/blob/main/examples/state.example.json) и [указателя current.json](https://github.com/questionable-solutions/rbl-fetch/blob/main/examples/current.example.json).

## Событие `reconcile`

Дополнительно содержит:

- `registries[]` — адаптер, источник, `ok`/`stale`/`unavailable`/`schema_mismatch`, хэш и дата снапшота, число записей и ошибки;
- `by_verdict` — количество каждого вердикта;
- `companies[].status` — `ok`, `no_baseline`, `mismatch`, `partial`, `skipped`, `failed`;
- `licenses[]` — вердикт, `numbers_relation`, блоки `registry` и `egrul`, примечания и ошибки.

Вердикты:

| Вердикт | Смысл |
| --- | --- |
| `match` | Активная запись и номера согласованы, либо обе стороны подтверждают отсутствие действующей лицензии |
| `egrul_lagging` | Реестр уже содержит лицензию, но не истекло `lag_grace_days` |
| `registry_only` | Лицензия есть только в реестре после окна ожидания |
| `egrul_only` | Запись есть в ЕГРЮЛ, но отсутствует в реестре |
| `number_mismatch` | Обе записи есть, номера различаются |
| `terminated_in_registry` | В реестре прекращена/приостановлена, в ЕГРЮЛ ещё присутствует |
| `no_egrul_state` | Состояние компании ещё не создано |
| `not_checked` | Тип не покрыт адаптером |

`numbers_relation` принимает `equal`, `substring`, `different`. Подстрока помогает распознать старый и новый формат номера, но не меняет вердикт автоматически.

[Пример события reconcile](https://github.com/questionable-solutions/rbl-fetch/blob/main/examples/reconcile-event.example.json).

## Отчёт и манифест

Сверка создаёт `_reconcile/<year>/<month>/<run_id>.json` и CSV с UTF-8 BOM и разделителем `;`: `company_id`, `inn`, `license_type`, `verdict`, номера, статус реестра и примечания.

Fetch создаёт `_manifests/<run_id>.json` с картой компаний, выписки ЕГРЮЛ и артефактов реестров.

В события и логи попадают реквизиты и хэши, но не адреса и ФИО из карточек. Полные карточки остаются в контуре хранения.
