"""Strict configuration schema (spec.md §4.3)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SLUG = r"^[a-z0-9][a-z0-9_-]{1,31}$"
DEPT_ID = r"^[a-z][a-z0-9_]{1,23}$"
INN_RE = re.compile(r"^\d{10}(\d{2})?$")
OGRN_RE = re.compile(r"^(\d{13}|\d{15})$")
PLACEHOLDERS = re.compile(r"\{([a-z_]+)\}")
KNOWN_PLACEHOLDERS = {"company_id", "department", "license_type", "year", "extract_date", "inn"}

AdapterName = Literal[
    "none",
    "file_csv",
    "fstec_snapshot",
    "rkn_snapshot",
    "rosgvardia_snapshot",
    "mchs_lookup",
    "obrnadzor_lookup",
    "fsb_doc_files",
    "roszdrav_xml",
    "rostrans_file",
    "rostrans_lookup",
]

# Adapters that implement ``extract()`` (spec.md §4.3.5, Приложение C): only these may be
# combined with ``registry.extract.form: card``; everything else has to fall back to a file.
EXTRACT_ADAPTERS = frozenset({"rostrans_lookup"})



class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _check_layout(text: str, *, field: str, forbid: tuple[str, ...] = ()) -> None:
    """A storage layout is a relative path with known placeholders (spec.md §4.5)."""
    if text.startswith("/") or ".." in text.split("/"):
        raise ValueError(f"{field} must be relative and free of '..'")
    names = set(PLACEHOLDERS.findall(text))
    unknown = names - KNOWN_PLACEHOLDERS
    if unknown:
        raise ValueError(f"unknown {field} placeholders: {sorted(unknown)}")
    forbidden = names & set(forbid)
    if forbidden:
        raise ValueError(f"{field} must not contain {sorted(forbidden)}")
    if "company_id" not in names:
        raise ValueError(f"{field} must contain {{company_id}}")


class RateLimit(Section):
    min_interval_s: float = Field(default=3.0, ge=2.0)
    jitter_s: float = Field(default=2.0, ge=0.0)
    max_companies_per_run: int = Field(default=200, ge=1, le=1000)


class Retries(Section):
    attempts: int = Field(default=3, ge=1, le=5)
    backoff_s: float = Field(default=2.0, ge=0.5)
    max_backoff_s: float = Field(default=30.0, ge=0.5)


class Timeouts(Section):
    connect_s: float = Field(default=10.0, ge=1.0, le=60.0)
    read_s: float = Field(default=60.0, ge=5.0, le=300.0)


class Signature(Section):
    verify: bool = False
    verifier: Literal["cryptopro", "pdfsig", "command"] | None = None
    command: str | None = None
    require_valid: bool = False


class RunCfg(Section):
    output_dir: Path
    emit: Literal["stdout", "file", "both"] = "both"
    dry_run: bool = False
    timezone: str = "UTC"
    user_agent: str = Field(min_length=8)
    rate_limit: RateLimit = RateLimit()
    retries: Retries = Retries()
    timeouts: Timeouts = Timeouts()
    captcha_policy: Literal["pause_and_exit"] = "pause_and_exit"
    signature: Signature = Signature()
    retention_days: int = Field(default=730, ge=30)


class EgrulCfg(Section):
    base_url: str = "https://egrul.nalog.ru"
    index_path: str = "/index.html"
    poll_interval_s: float = Field(default=1.5, ge=0.5, le=5.0)
    poll_timeout_s: float = Field(default=60.0, ge=5.0, le=180.0)


class StorageCfg(Section):
    """Where artefacts live: one EGRUL extract per company, registry extracts per type (§7.1)."""

    kind: Literal["filesystem"] = "filesystem"
    egrul_layout: str = "{company_id}"
    layout: str = "{company_id}/{department}/{license_type}/{year}"
    keep: Literal["current", "all"] = "current"
    write_manifest: bool = True

    @model_validator(mode="after")
    def _check_layout(self) -> StorageCfg:
        _check_layout(
            self.egrul_layout, field="egrul_layout", forbid=("department", "license_type")
        )
        _check_layout(self.layout, field="layout")
        names = set(PLACEHOLDERS.findall(self.layout))
        if "license_type" in names and "department" not in names:
            raise ValueError("layout with {license_type} requires {department}")
        return self



class EventsCfg(Section):
    path: Path
    format: Literal["json"] = "json"
    schema_version: Literal[3] = 3
    emit_to_stdout: bool = True
    include_unchanged: bool = False


class ReconcileCfg(Section):
    cache_dir: Path | None = None
    report_dir: Path | None = None
    lag_grace_days: int = Field(default=10, ge=1, le=365)
    snapshot_max_age_h: int = Field(default=36, ge=6, le=168)
    snapshot_max_bytes: int = Field(default=314_572_800, ge=1_000_000)
    download_timeout_s: float = Field(default=600.0, ge=30.0, le=1800.0)
    offline: bool = False
    fail_on_mismatch: bool = False
    include_unchanged: bool = True
    emit: Literal["stdout", "file", "both"] = "both"


class ExtractCfg(Section):
    """Registry extract settings of a department (spec.md §4.3.5, §7.6)."""

    enabled: bool = False
    form: Literal["auto", "card", "pdf"] = "auto"
    path: Path | None = None
    refresh_h: int = Field(default=24, ge=1, le=168)
    max_age_h: int = Field(default=72, ge=1, le=8760)

    @model_validator(mode="after")
    def _check_form(self) -> ExtractCfg:
        if self.enabled and self.form == "pdf" and self.path is None:
            raise ValueError("registry.extract.path is required for form: pdf")
        return self


class RegistryCfg(Section):
    adapter: AdapterName = "none"
    dataset_id: str | None = None
    url: str | None = None
    path: Path | None = None
    format: Literal["csv", "xml", "json", "doc", "xls"] | None = None
    encoding: str = "utf-8"
    delimiter: str = ","
    activity_separator: str = ";"
    mapping: dict[str, str] = Field(default_factory=dict)
    status_map: dict[str, list[str]] | None = None
    refresh_h: int = Field(default=24, ge=1, le=168)
    max_age_h: int = Field(default=48, ge=1, le=8760)
    max_bytes: int | None = Field(default=None, ge=1_000_000)
    extract: ExtractCfg = ExtractCfg()

    @model_validator(mode="after")
    def _check_required_inputs(self) -> RegistryCfg:
        if self.adapter == "file_csv":
            if self.path is None:
                raise ValueError("registry.path is required for file_csv")
            missing = {"inn", "number"} - set(self.mapping)
            if missing or not ({"activity", "works"} & set(self.mapping)):
                raise ValueError("registry.mapping needs inn, number and activity/works")
        if (
            self.adapter.endswith("_snapshot")
            and self.url is None
            and self.adapter != "fstec_snapshot"
        ):
            raise ValueError(f"registry.url is required for {self.adapter}")
        if (
            self.extract.enabled
            and self.adapter not in EXTRACT_ADAPTERS
            and self.extract.form != "pdf"
        ):
            raise ValueError(
                f"config_extract_unsupported: adapter {self.adapter!r} has no extract(); "
                "registry.extract.form must be 'pdf' (a file dropped by a human) — "
                f"card-capable adapters: {sorted(EXTRACT_ADAPTERS)}"
            )
        return self


class ActivityRules(Section):
    activity_all: list[str] = Field(default_factory=list)
    activity_any: list[str] = Field(default_factory=list)
    activity_none: list[str] = Field(default_factory=list)


class LicenseType(ActivityRules):
    title: str
    authority_any: list[str] | None = None
    required: bool = False
    notes: str | None = None

    @model_validator(mode="after")
    def _check_patterns(self) -> LicenseType:
        if not (self.activity_all or self.activity_any or self.activity_none):
            raise ValueError("a licence type needs at least one activity pattern")
        return self


class Department(Section):
    title: str
    authority_any: list[str] = Field(min_length=1)
    url: str | None = None
    lag_grace_days: int | None = Field(default=None, ge=1, le=365)
    registry: RegistryCfg = RegistryCfg()
    types: dict[str, LicenseType] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_type_ids(self) -> Department:
        for type_id in self.types:
            if not re.match(SLUG, type_id):
                raise ValueError(f"invalid licence type id: {type_id!r}")
        return self


class RegistryRef(Section):
    """A pointer from a licence type to a registry record (spec.md §4.3.3, §5.6)."""

    license_type: str
    rd_id: str

    @field_validator("rd_id", mode="before")
    @classmethod
    def _stringify(cls, value: object) -> str:
        text = str(value).strip()
        if not text:
            raise ValueError("registry_refs[].rd_id must not be empty")
        return text


class Company(Section):
    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=2)
    inn: str
    ogrn: str | None = None
    departments: list[str] = Field(default_factory=list)
    license_types: list[str] = Field(default_factory=list)
    registry_refs: list[RegistryRef] = Field(default_factory=list)
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_inn(self) -> Company:
        if not INN_RE.match(self.inn):
            raise ValueError(f"invalid INN: {self.inn!r}")
        if self.ogrn is not None and not OGRN_RE.match(self.ogrn):
            raise ValueError(f"invalid OGRN: {self.ogrn!r}")
        if not self.departments and not self.license_types:
            raise ValueError("company needs departments or license_types")
        return self

    def rd_ids(self, license_type: str) -> list[str]:
        return [ref.rd_id for ref in self.registry_refs if ref.license_type == license_type]


def _all_refs(departments: Mapping[str, Department]) -> set[str]:
    return {
        f"{department_id}.{type_id}"
        for department_id, department in departments.items()
        for type_id in department.types
    }


class Config(Section):
    version: Literal[2]
    run: RunCfg
    egrul: EgrulCfg = EgrulCfg()
    storage: StorageCfg = StorageCfg()
    events: EventsCfg
    reconcile: ReconcileCfg = ReconcileCfg()
    companies: Annotated[list[Company], Field(min_length=1)]
    license_types: Annotated[dict[str, Department], Field(min_length=1)]

    @model_validator(mode="after")
    def _check_references(self) -> Config:
        seen: set[str] = set()
        for department_id in self.license_types:
            if not re.match(DEPT_ID, department_id):
                raise ValueError(f"invalid department id: {department_id!r}")
        for company in self.companies:
            if company.id in seen:
                raise ValueError(f"duplicate company id: {company.id!r}")
            seen.add(company.id)
            for department_id in company.departments:
                if department_id not in self.license_types:
                    raise ValueError(
                        f"{company.id}: unknown department {department_id!r}; "
                        f"known: {sorted(self.license_types)}"
                    )
            for ref in company.license_types:
                if "." not in ref:
                    raise ValueError(
                        f"{company.id}: licence type must be 'department.type', got {ref!r}"
                    )
                department_id, type_id = ref.split(".", 1)
                department = self.license_types.get(department_id)
                if department is None or type_id not in department.types:
                    raise ValueError(f"{company.id}: unknown licence type {ref!r}")
            refs = company_type_refs(company, self.license_types)
            if len(refs) != len(set(refs)):
                raise ValueError(f"{company.id}: duplicate licence types after expansion")
            seen_rd: set[str] = set()
            for registry_ref in company.registry_refs:
                if "." not in registry_ref.license_type:
                    raise ValueError(
                        f"config_unknown_reference: {company.id}: registry_refs.license_type "
                        f"must be 'department.type', got {registry_ref.license_type!r}"
                    )
                department_id, type_id = registry_ref.license_type.split(".", 1)
                department = self.license_types.get(department_id)
                if department is None or type_id not in department.types:
                    raise ValueError(
                        f"config_unknown_reference: {company.id}: unknown licence type "
                        f"{registry_ref.license_type!r} in registry_refs; "
                        f"known: {sorted(_all_refs(self.license_types))}"
                    )
                if registry_ref.rd_id in seen_rd:
                    raise ValueError(
                        f"config_duplicate_registry_ref: {company.id}: rd_id "
                        f"{registry_ref.rd_id!r} is used more than once"
                    )
                seen_rd.add(registry_ref.rd_id)
        return self


class QualifiedType(Section):
    """A licence type with its department resolved and patterns flattened (spec.md §4.5)."""

    department: str
    type_id: str
    license_type: str
    title: str
    department_title: str
    required: bool
    authority_any: tuple[str, ...]
    activity_all: tuple[str, ...]
    activity_any: tuple[str, ...]
    activity_none: tuple[str, ...]
    lag_grace_days: int
    registry_adapter: AdapterName = "none"
    extract_enabled: bool = False
    extract_form: Literal["auto", "card", "pdf"] = "auto"
    extract_path: Path | None = None
    extract_refresh_h: int = 24
    extract_max_age_h: int = 72


def company_type_refs(company: Company, departments: Mapping[str, Department]) -> list[str]:
    """Expand ``departments`` into full type refs and merge with explicit ``license_types``."""
    refs = list(company.license_types)
    for department_id in company.departments:
        refs.extend(f"{department_id}.{type_id}" for type_id in departments[department_id].types)
    return refs


def resolve_types(config: Config, company: Company) -> list[QualifiedType]:
    resolved: list[QualifiedType] = []
    for ref in company_type_refs(company, config.license_types):
        department_id, type_id = ref.split(".", 1)
        department = config.license_types[department_id]
        licence = department.types[type_id]
        authority = (
            licence.authority_any if licence.authority_any is not None else department.authority_any
        )
        registry = department.registry
        resolved.append(
            QualifiedType(
                department=department_id,
                type_id=type_id,
                license_type=ref,
                title=licence.title,
                department_title=department.title,
                required=licence.required,
                authority_any=tuple(authority),
                activity_all=tuple(licence.activity_all),
                activity_any=tuple(licence.activity_any),
                activity_none=tuple(licence.activity_none),
                lag_grace_days=department.lag_grace_days or config.reconcile.lag_grace_days,
                registry_adapter=registry.adapter,
                extract_enabled=registry.extract.enabled,
                extract_form=registry.extract.form,
                extract_path=registry.extract.path,
                extract_refresh_h=registry.extract.refresh_h,
                extract_max_age_h=registry.extract.max_age_h,
            )
        )
    return sorted(resolved, key=lambda item: item.license_type)
