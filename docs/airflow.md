# Airflow

## Установка на workers

Установите пакет в среду workers или разместите исходники в `include/` и добавьте `include/rbl-fetch/src` в `PYTHONPATH`. Airflow не входит в зависимости `rbl-fetch`.

Все постоянные данные используют общий `storage`. Для filesystem `output_root` должен находиться на
общем постоянном томе fetch- и reconcile-workers. Для S3 документы, state, указатели, события,
отчёты и snapshot находятся в bucket, поэтому локальный диск пода между задачами не требуется.

При `KubernetesExecutor` каждая задача может получить новый под. После fetch следующий reconcile
читает baseline из общего backend, а `offline` использует сохранённый там snapshot. Временные файлы
парсера не участвуют в передаче состояния.

На workers также нужны Russian Trusted Root CA и актуальные промежуточные сертификаты Минцифры. TLS-проверка не отключается.

## Готовый TaskFlow-модуль

`dags/rbl_taskflow.py` содержит:

- общий DAG `rbl_fetch` с последовательным получением всех компаний;
- `build_department_dag()` для ведомственной сверки;
- TaskFlow-задачу `fetch_registry_extract` для одной карточки без ЕГРЮЛ;
- задачи, возвращающие `OperationResult.summary` с `run_id`, `operation`, статусом и artifacts в XCom.

Скопируйте файл в DAG-каталог. Явный путь к конфигу общего DAG обязательно задаётся переменной
`RBL_FETCH_CONFIG`; неявного `config/local.yaml` нет:

```bash
export RBL_FETCH_CONFIG=/srv/rbl/config
```

```python
from rbl_taskflow import build_department_dag

fstec_dag = build_department_dag("/srv/rbl/config", "fstec")
rostrans_dag = build_department_dag(
    "/srv/rbl/config",
    "rostrans",
    schedule="30 4 * * *",
)
```

Для конфига с типами `tzki` и `szki` топология выглядит так:

```text
rbl_fetch
└── fetch_all

rbl_reconcile_fstec
├── tzki
│   ├── company-a
│   └── company-b
└── szki
    └── company-a
```

Фабрика читает конфиг при построении DAG. Группа создаётся для каждого типа ведомства, задача — для каждой подписанной включённой компании. Во время выполнения задача создаёт `RblClient` и вызывает атомарный `reconcile_license`. Можно переопределить `dag_id`, расписание, дату начала, retries, задержку, timeout и теги.

`max_active_tasks=1` предотвращает конкуренцию за кэш и залп запросов к ведомствам. Общий fetch использует две попытки с паузой 45 минут, сверка — одну повторную попытку через 20 минут. `RETRY_LATER` и `FAILED` превращаются в исключения Airflow; `PARTIAL` и `MISMATCHES` остаются завершёнными задачами.

## Ручная TaskFlow-задача

```python
from airflow.decorators import task
from rbl_fetch import RblClient


@task
def reconcile_company_a() -> dict:
    rbl = RblClient.from_config("/srv/rbl/config")
    result = rbl.reconcile_license("company-a", "fstec.tzki")
    result.raise_for_failure()
    return result.summary
```

Готовая задача одиночной выписки принимает `config_path`, `company`, `license_type` и необязательный `rd_id`. Она не создаёт EGRUL-запросов. Для собственной передачи `output_root` или полного `storage` используйте ручную задачу и соответствующий метод клиента.

Расписания fetch и reconcile независимы. Если сверка должна использовать только что полученное состояние, установите её позже или добавьте собственную явную cross-DAG зависимость.

Алерт строится по `totals.mismatch`, `by_verdict` и `registries[].status`. Доставка уведомлений принадлежит потребителю события.
