"""Strict configuration models."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SLUG = r"^[a-z0-9][a-z0-9_-]{1,31}$"
DEPT_ID = r"^[a-z][a-z0-9_]{1,23}$"
INN_RE = re.compile(r"^\d{10}(\d{2})?$")
OGRN_RE = re.compile(r"^(\d{13}|\d{15})$")
PLACEHOLDERS = re.compile(r"\{([a-z_]+)\}")
KNOWN_PLACEHOLDERS = {
    "company_id",
    "company_name",
    "department",
    "license_type",
    "year",
    "extract_date",
    "inn",
}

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


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RateLimit(Section):
    min_interval_s: float = Field(default=3.0, ge=2.0)
    jitter_s: float = Field(default=2.0, ge=0.0)


class Retries(Section):
    attempts: int = Field(default=3, ge=1, le=5)
    backoff_s: float = Field(default=2.0, ge=0.5)
    max_backoff_s: float = Field(default=30.0, ge=0.5)


class Timeouts(Section):
    connect_s: float = Field(default=10.0, ge=1.0, le=60.0)
    read_s: float = Field(default=60.0, ge=5.0, le=300.0)


class RunCfg(Section):
    emit: Literal["stdout", "file", "both"] = "both"
    dry_run: bool = False
    timezone: str = "UTC"
    user_agent: str = Field(min_length=8)
    rate_limit: RateLimit = RateLimit()
    retries: Retries = Retries()
    timeouts: Timeouts = Timeouts()
    retention_days: int = Field(default=730, ge=30)


class EgrulCfg(Section):
    base_url: str = "https://egrul.nalog.ru"
    index_path: str = "/index.html"
    poll_interval_s: float = Field(default=1.5, ge=0.5, le=5.0)
    poll_timeout_s: float = Field(default=60.0, ge=5.0, le=180.0)


class S3Cfg(Section):
    bucket: str = Field(min_length=3)
    prefix: str = ""
    endpoint_url: str | None = None
    region_name: str | None = None
    access_key_id: str | None = Field(default=None, min_length=1)
    secret_access_key: str | None = Field(default=None, min_length=1, repr=False)

    @model_validator(mode="after")
    def _check_credentials(self) -> S3Cfg:
        if (self.access_key_id is None) != (self.secret_access_key is None):
            raise ValueError("access_key_id and secret_access_key must be set together")
        return self


class StorageCfg(Section):
    kind: Literal["filesystem", "s3"] = "filesystem"
    output_root: Path | None = None
    s3: S3Cfg | None = None
    egrul_layout: str = "{company_id}"
    layout: str = "{company_id}/{department}/{license_type}/{year}"
    keep: Literal["current", "all"] = "current"
    write_manifest: bool = True

    @model_validator(mode="after")
    def _check_layout(self) -> StorageCfg:
        for field_name, layout in (("layout", self.layout), ("egrul_layout", self.egrul_layout)):
            if layout.startswith("/") or ".." in layout.split("/"):
                raise ValueError(f"{field_name} must be relative and free of '..'")
            names = set(PLACEHOLDERS.findall(layout))
            unknown = names - KNOWN_PLACEHOLDERS
            if unknown:
                raise ValueError(f"unknown {field_name} placeholders: {sorted(unknown)}")
            if not names & {"company_id", "company_name"}:
                raise ValueError(f"{field_name} must contain {{company_id}} or {{company_name}}")
        names = set(PLACEHOLDERS.findall(self.layout))
        if "license_type" in names and "department" not in names:
            raise ValueError("layout with {license_type} requires {department}")
        egrul_names = set(PLACEHOLDERS.findall(self.egrul_layout))
        if egrul_names & {"department", "license_type"}:
            raise ValueError("egrul_layout cannot contain department or license_type")
        if self.kind == "filesystem" and self.output_root is None:
            raise ValueError("storage.output_root is required for kind: filesystem")
        if self.kind == "s3" and self.output_root is not None:
            raise ValueError("storage.output_root is only valid for kind: filesystem")
        if self.kind == "s3" and self.s3 is None:
            raise ValueError("storage.s3 is required for kind: s3")
        if self.kind == "filesystem" and self.s3 is not None:
            raise ValueError("storage.s3 is only valid for kind: s3")
        return self


class ReconcileCfg(Section):
    lag_grace_days: int = Field(default=10, ge=1, le=365)
    snapshot_max_bytes: int = Field(default=314_572_800, ge=1_000_000)
    download_timeout_s: float = Field(default=600.0, ge=30.0, le=1800.0)
    offline: bool = False
    fail_on_mismatch: bool = False
    emit: Literal["stdout", "file", "both"] = "both"


class RegistryExtractCfg(Section):
    enabled: bool = False
    form: Literal["auto", "card", "pdf"] = "auto"
    path: Path | None = None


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
    extract: RegistryExtractCfg = RegistryExtractCfg()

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
        if self.extract.enabled and self.extract.form == "pdf" and self.extract.path is None:
            raise ValueError("registry.extract.path is required for form: pdf")
        if (
            self.extract.enabled
            and self.extract.form == "card"
            and self.adapter not in ("rostrans_lookup", "mchs_lookup")
        ):
            raise ValueError("config_extract_unsupported: this adapter cannot return cards")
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
    license_type: str
    rd_id: str = Field(min_length=1)


class Company(Section):
    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=2)
    inn: str
    ogrn: str | None = None
    departments: list[str] = Field(default_factory=list)
    license_types: list[str] = Field(default_factory=list)
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    registry_refs: list[RegistryRef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_inn(self) -> Company:
        if not INN_RE.match(self.inn):
            raise ValueError(f"invalid INN: {self.inn!r}")
        if self.ogrn is not None and not OGRN_RE.match(self.ogrn):
            raise ValueError(f"invalid OGRN: {self.ogrn!r}")
        if not self.departments and not self.license_types:
            raise ValueError("company needs departments or license_types")
        return self


class Config(Section):
    version: Literal[3]
    run: RunCfg
    egrul: EgrulCfg = EgrulCfg()
    storage: StorageCfg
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
            seen_rd_ids: set[tuple[str, str]] = set()
            for registry_ref in company.registry_refs:
                if registry_ref.license_type not in refs:
                    raise ValueError(
                        f"{company.id}: registry ref for unselected type "
                        f"{registry_ref.license_type!r}"
                    )
                key = (registry_ref.license_type, registry_ref.rd_id)
                if key in seen_rd_ids:
                    raise ValueError(
                        f"config_duplicate_registry_ref: {registry_ref.license_type}/"
                        f"{registry_ref.rd_id}"
                    )
                seen_rd_ids.add(key)
        layouts = (self.storage.layout, self.storage.egrul_layout)
        if any("{company_name}" in layout and "{company_id}" not in layout for layout in layouts):
            names = [company.name for company in self.companies]
            duplicates = sorted({name for name in names if names.count(name) > 1})
            if duplicates:
                raise ValueError(
                    "company names must be unique when company_name is used without "
                    f"company_id in storage layout: {duplicates}"
                )
        return self


class QualifiedType(Section):
    """A licence type with resolved department rules."""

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
            )
        )
    return sorted(resolved, key=lambda item: item.license_type)
