"""Configuration assembly: layouts, includes and the canonical hash (spec.md §4.2, §4.7)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from rbl_fetch.config.models import Company, Config, company_type_refs
from rbl_fetch.config.models import Department as DepartmentCfg

SECTION_NAMES = (
    "run",
    "egrul",
    "storage",
    "events",
    "reconcile",
    "companies",
    "license_types",
)
ROOT_NAMES = ("rbl.yaml", "config.yaml")
REQUIRED_SECTIONS = ("run", "events", "companies", "license_types")
PATH_FIELDS: tuple[tuple[str, str], ...] = (
    ("run", "output_dir"),
    ("events", "path"),
    ("reconcile", "cache_dir"),
    ("reconcile", "report_dir"),
)


class ConfigError(Exception):
    """Configuration is unusable; the CLI maps it to exit code 2."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ConfigFile:
    path: str
    sha256: str


@dataclass(frozen=True)
class LoadedConfig:
    config: Config
    files: tuple[ConfigFile, ...]
    sha256: str
    root: Path
    layout: str


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of silently keeping the last."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> Any:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            line = key_node.start_mark.line + 1
            raise ConfigError([f"config_duplicate_key: {key!r} at line {line}"])
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigError([f"config_not_found: {path}"]) from exc
    except OSError as exc:
        raise ConfigError([f"config_unreadable: {path}: {exc}"]) from exc
    try:
        data = yaml.load(raw, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass
    except ConfigError:
        raise
    except yaml.YAMLError as exc:
        raise ConfigError([f"config_invalid_yaml: {path}: {exc}"]) from exc
    if not isinstance(data, dict):
        raise ConfigError([f"config_invalid_yaml: {path}: top level must be a mapping"])
    return data


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_section_file(path: Path, section: str) -> Any:
    payload = _read_yaml(path)
    if list(payload) != [section]:
        raise ConfigError(
            [
                f"config_section_mismatch: {path.name} must contain exactly the "
                f"{section!r} key, got {list(payload)}"
            ]
        )
    if "include" in payload:
        raise ConfigError([f"config_nested_include: {path.name}"])
    return payload[section]


def _collect_includes(root_path: Path, data: dict[str, Any], *, scan_dir: bool) -> dict[str, Path]:
    """Explicit includes; in a split directory also the conventionally named section files."""
    raw = data.pop("include", {}) or {}
    if not isinstance(raw, dict):
        raise ConfigError(["config_invalid_include: include must be a mapping"])
    includes: dict[str, Path] = {}
    for key, value in raw.items():
        if key not in SECTION_NAMES:
            raise ConfigError([f"config_unknown_section: include has unknown section {key!r}"])
        if key in data:
            raise ConfigError([f"config_duplicate_section: {key!r} is both inline and included"])
        includes[key] = (root_path.parent / str(value)).resolve()
    if not scan_dir or not root_path.parent.is_dir():
        return includes
    unknown: list[str] = []
    for child in sorted(root_path.parent.glob("*.yaml")):
        if child.name == root_path.name or child.resolve() in includes.values():
            continue
        if child.stem in SECTION_NAMES and child.stem not in includes:
            if child.stem in data:
                raise ConfigError(
                    [
                        f"config_duplicate_section: {child.stem!r} is inline "
                        f"and also present as {child.name}"
                    ]
                )
            includes[child.stem] = child
        elif child.stem not in SECTION_NAMES:
            unknown.append(child.name)
    if unknown:
        raise ConfigError(
            [
                f"config_unknown_section_file: {name} (known: {', '.join(SECTION_NAMES)})"
                for name in unknown
            ]
        )
    return includes


def _assemble(path: Path) -> tuple[dict[str, Any], list[Path], str]:
    """Return merged sections, every file that was read, and the layout name."""
    if path.is_dir():
        roots = [path / name for name in ROOT_NAMES if (path / name).is_file()]
        if len(roots) > 1:
            raise ConfigError(["config_ambiguous_root: both rbl.yaml and config.yaml are present"])
        if roots:
            root_path = roots[0]
            data = _read_yaml(root_path)
            files = [root_path]
            layout = "split"
        else:
            data = {}
            files = []
            layout = "convention"
            section_files = {
                child.stem: child
                for child in sorted(path.glob("*.yaml"))
                if child.stem in SECTION_NAMES
            }
            unknown = [
                child.name for child in path.glob("*.yaml") if child.stem not in SECTION_NAMES
            ]
            if unknown:
                raise ConfigError(
                    [
                        f"config_unknown_section_file: {name} (known: {', '.join(SECTION_NAMES)})"
                        for name in unknown
                    ]
                )
            for section, section_path in section_files.items():
                data[section] = _read_section_file(section_path, section)
                files.append(section_path)
            return data, files, layout
    else:
        data = _read_yaml(path)
        files = [path]
        layout = "single"

    includes = _collect_includes(files[0], data, scan_dir=path.is_dir())
    for section, section_path in includes.items():
        data[section] = _read_section_file(section_path, section)
        files.append(section_path)
    if path.is_dir():
        layout = "split"
    return data, files, layout


def _resolve_paths(data: dict[str, Any], base: Path) -> None:
    for section, field in PATH_FIELDS:
        block = data.get(section)
        if not isinstance(block, dict) or block.get(field) is None:
            continue
        value = Path(str(block[field])).expanduser()
        block[field] = value if value.is_absolute() else (base / value)
    license_types = data.get("license_types")
    if isinstance(license_types, dict):
        for department in license_types.values():
            registry = department.get("registry") if isinstance(department, dict) else None
            if not isinstance(registry, dict):
                continue
            for holder in (registry, registry.get("extract")):
                if isinstance(holder, dict) and holder.get("path") is not None:
                    value = Path(str(holder["path"])).expanduser()
                    if not value.is_absolute():
                        holder["path"] = base / value


def _canonical(config: Config) -> dict[str, Any]:
    payload = config.model_dump(mode="json")
    companies: list[dict[str, Any]] = []
    for company in config.companies:
        item = company.model_dump(mode="json")
        item["departments"] = []
        item["license_types"] = sorted(set(company_type_refs(company, config.license_types)))
        item["registry_refs"] = sorted(
            item["registry_refs"], key=lambda ref: (ref["license_type"], ref["rd_id"])
        )
        companies.append(item)
    payload["companies"] = sorted(companies, key=lambda item: item["id"])
    for department in payload["license_types"].values():
        for licence in department["types"].values():
            for field in ("activity_all", "activity_any", "activity_none"):
                licence[field] = sorted(licence[field])
        department["authority_any"] = sorted(department["authority_any"])
    payload["run"]["user_agent"] = payload["run"]["user_agent"].strip()
    return payload


def _hash(config: Config) -> str:
    payload = {"config": _canonical(config), "tool": "rbl-fetch", "schema": 2}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def load_config(path: str | Path) -> LoadedConfig:
    """Load, merge and validate a configuration in either layout."""
    target = Path(path).expanduser()
    if not target.exists():
        raise ConfigError([f"config_not_found: {target}"])
    data, files, layout = _assemble(target)
    if layout == "convention":
        data.setdefault("version", 2)
    version = data.get("version")
    if version != 2:
        raise ConfigError([f"config_version_unsupported: version {version!r}, supported: 2"])
    missing = [name for name in REQUIRED_SECTIONS if name not in data]
    if missing:
        raise ConfigError([f"config_missing_section: {', '.join(missing)}"])
    root = (files[0].parent if files else target).resolve()
    _resolve_paths(data, root)
    try:
        config = Config.model_validate(data)
    except Exception as exc:  # pydantic.ValidationError carries a readable tree
        raise ConfigError([f"config_invalid: {exc}"]) from exc
    provenance: dict[str, ConfigFile] = {}
    for file in files:
        try:
            relative = file.resolve().relative_to(root).as_posix()
        except ValueError:
            relative = file.as_posix()
        provenance[relative] = ConfigFile(path=relative, sha256=_sha256(file.read_bytes()))
    ordered = tuple(provenance[key] for key in sorted(provenance))
    return LoadedConfig(
        config=config, files=ordered, sha256=_hash(config), root=root, layout=layout
    )


def canonical_payload(loaded: LoadedConfig) -> dict[str, Any]:
    """Canonical form of the resolved configuration (spec.md §4.7)."""
    return _canonical(loaded.config)


def apply_filters(
    config: Config,
    *,
    companies: list[str] | None = None,
    departments: list[str] | None = None,
    license_types: list[str] | None = None,
) -> Config:
    """Narrow the configuration by CLI filters (spec.md §6.1)."""
    problems: list[str] = []
    known_companies = {company.id for company in config.companies}
    for company_id in companies or []:
        if company_id not in known_companies:
            problems.append(f"unknown company: {company_id!r}")
    known_departments = set(config.license_types)
    for department_id in departments or []:
        if department_id not in known_departments:
            problems.append(f"unknown department: {department_id!r}")
    selected_types: set[str] | None = None
    if license_types:
        selected_types = set()
        for ref in license_types:
            if "." in ref:
                if ref not in _all_refs(config):
                    problems.append(f"unknown licence type: {ref!r}")
                selected_types.add(ref)
            else:
                matches = sorted(item for item in _all_refs(config) if item.split(".", 1)[1] == ref)
                if not matches:
                    problems.append(f"unknown licence type: {ref!r}")
                elif len(matches) > 1:
                    problems.append(f"ambiguous_license_type: {ref!r} -> {', '.join(matches)}")
                else:
                    selected_types.add(matches[0])
    if problems:
        raise ConfigError(problems)

    allowed_types: set[str] = set()
    types_payload: dict[str, DepartmentCfg] = {}
    for department_id, department in config.license_types.items():
        if departments and department_id not in departments:
            continue
        kept = {
            type_id: licence
            for type_id, licence in department.types.items()
            if selected_types is None or f"{department_id}.{type_id}" in selected_types
        }
        if not kept:
            continue
        types_payload[department_id] = department.model_copy(update={"types": kept})
        allowed_types.update(f"{department_id}.{type_id}" for type_id in kept)

    filtered_companies: list[Company] = []
    for company in config.companies:
        if companies and company.id not in companies:
            continue
        refs = [
            ref for ref in company_type_refs(company, config.license_types) if ref in allowed_types
        ]
        if not refs:
            continue
        filtered_companies.append(
            company.model_copy(
                update={
                    "departments": [],
                    "license_types": refs,
                    "registry_refs": [
                        ref for ref in company.registry_refs if ref.license_type in allowed_types
                    ],
                }
            )
        )
    return config.model_copy(
        update={"companies": filtered_companies, "license_types": types_payload}
    )


def _all_refs(config: Config) -> set[str]:
    return {
        f"{department_id}.{type_id}"
        for department_id, department in config.license_types.items()
        for type_id in department.types
    }
