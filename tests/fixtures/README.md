# Fixtures

Golden inputs for parser and change-detection tests. CI never calls egrul.nalog.ru.

Что положить сюда (этап 1 разработки):

- `egrul_search.json` — ответ `POST /` и `GET /search-result/<t>` для тестовой компании,
  с вырезанными токенами (не настоящими).
- `egrul_extract_*.pdf` — 2–3 реальные выписки разных размеров (малая, средняя, крупная),
  полученные вручную с egrul.nalog.ru. Данные публичные, но PDF содержит ФИО и адреса:
  использовать только компании, по которым есть согласие владельца проекта.
- `extract_section_*.txt` — эталонный текст раздела «Сведения о лицензиях» (`pdftotext -layout`)
  для проверки парсера без PDF-зависимости.
- `state_before.json` / `state_after.json` — пара состояний для теста diff.
- `config_minimal.yaml` и `config_full.yaml` — валидные конфиги; `config_invalid_*.yaml` —
  по одному на класс ошибки.
- `config_split/**` — каталог-раскладка, семантически равная `config_full.yaml`
  (тест эквивалентности раскладок, docs/configuration.md).
- `fstec_reg1_slice.csv` — вырезка реальной выгрузки ФСТЭК (ТЗКИ) на 20–30 строк с двумя ИНН
  из тестового списка; варианты `_terminated.csv` (статус «прекращена»),
  `_no_column.csv` (нет колонки ИНН → `registry_schema_mismatch`),
  `_old_number.csv` (номер старого формата → `number_mismatch`).
- `reconcile_state_before.json` — состояние ЕГРЮЛ для сверки, согласованное с вырезкой ФСТЭК:
  по одному кейсу на каждый вердикт (`match`, `egrul_lagging`, `registry_only`, `egrul_only`,
  `number_mismatch`, `terminated_in_registry`).
- `snapshot_latest.json` — манифест кэша снапшота для теста `--offline`.

Снапшоты реестров могут содержать адреса и ФИО: в фикстуры кладём только вырезку с тестовыми
ИНН, реальные компании — по согласованию, как и с PDF.

Правила:

- fixtures — только чтение; тесты не пишут в этот каталог;
- ничего не скачивать в тестах: сеть заменяется на `respx`/`monkeypatch`;
- если PDF нельзя коммитить, хранить его хэш и текстовый слой, а PDF подкладывать через
  переменную окружения (тест помечается `skip` при отсутствии файла).
