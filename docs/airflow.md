# Airflow

## Установка на workers

Установите пакет в среду workers или разместите исходники в `include/` и добавьте `include/rbl-fetch/src` в `PYTHONPATH`. Airflow не входит в зависимости `rbl-fetch`.

Локальный `output_dir` должен быть общим или постоянным для fetch- и reconcile-workers: состояние, события, указатели, отчёты и кэш остаются на файловой системе даже при хранении документов в S3.

На workers также нужны Russian Trusted Root CA и актуальные промежуточные сертификаты Минцифры. TLS-проверка не отключается.

## Готовый TaskFlow-модуль

`dags/rbl_taskflow.py` содержит:

- общий DAG `rbl_fetch` с последовательным получением всех компаний;
- `build_department_dag()` для ведомственной сверки;
- задачи, возвращающие `OperationResult.summary` в XCom.

Скопируйте файл в DAG-каталог. Путь к конфигу общего DAG задаётся переменной `RBL_FETCH_CONFIG`.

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

Фабрика читает конфиг при построении DAG. Группа создаётся для каждого типа ведомства, задача — для каждой подписанной включённой компании. Можно переопределить `dag_id`, расписание, дату начала, retries, задержку, timeout и теги.

`max_active_tasks=1` предотвращает конкуренцию за кэш и залп запросов к ведомствам. Общий fetch использует две попытки с паузой 45 минут, сверка — одну повторную попытку через 20 минут. `RETRY_LATER` и `FAILED` превращаются в исключения Airflow; `PARTIAL` и `MISMATCHES` остаются завершёнными задачами.

## Ручная TaskFlow-задача

```python
from airflow.decorators import task
import rbl_fetch


@task
def reconcile_company_a() -> dict:
    result = rbl_fetch.reconcile_company(
        "/srv/rbl/config",
        "company-a",
        license_type="fstec.tzki",
    )
    result.raise_for_failure()
    return result.summary
```

Расписания fetch и reconcile независимы. Если сверка должна использовать только что полученное состояние, установите её позже или добавьте собственную явную cross-DAG зависимость.

Алерт строится по `totals.mismatch`, `by_verdict` и `registries[].status`. Доставка уведомлений принадлежит потребителю события.
