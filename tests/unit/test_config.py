from __future__ import annotations

from pathlib import Path

import pytest

from rbl_fetch.config import ConfigError, load_config
from rbl_fetch.config.loader import canonical_payload

CONFIG_DIR = Path(__file__).resolve().parents[2] / "examples" / "config"

VERSION = "version: 3\n"
RUN = """run:
  user_agent: "rbl-fetch/0.6 (+licensing@example.com)"
"""
STORAGE = """storage:
  kind: filesystem
  output_root: /data
"""
COMPANIES = """companies:
  - id: company-a
    name: 'ПАО «Тест»'
    inn: "2540000000"
    license_types: [fstec.tzki]
"""
COMPANY_B = """companies:
  - id: company-b
    name: 'ООО «Вторая»'
    inn: "2540000001"
    license_types: [fstec.tzki]
"""
LICENSE_TYPES = """license_types:
  fstec:
    title: "ФСТЭК России"
    authority_any: ["ФСТЭК"]
    types:
      tzki:
        title: "ТЗКИ"
        activity_all: ["техническая защита"]
"""
MINIMAL = VERSION + RUN + STORAGE + COMPANIES + LICENSE_TYPES


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_layouts_are_equivalent() -> None:
    single = load_config(CONFIG_DIR / "single.yaml")
    split = load_config(CONFIG_DIR / "split")

    assert single.sha256 == split.sha256
    assert canonical_payload(single) == canonical_payload(split)
    assert {item.path for item in single.files} != {item.path for item in split.files}


def test_split_provenance_is_relative_and_has_no_special_root() -> None:
    loaded = load_config(CONFIG_DIR / "split")

    assert loaded.layout == "directory"
    assert {item.path for item in loaded.files} == {
        "run.yaml",
        "egrul.yaml",
        "storage.yaml",
        "reconcile.yaml",
        "companies.yaml",
        "license_types.yaml",
    }


def test_directory_recursively_merges_arbitrary_names_and_companies(tmp_path: Path) -> None:
    _write(tmp_path / "nested/runtime.yml", VERSION + RUN)
    _write(tmp_path / "storage-settings.yaml", STORAGE)
    _write(tmp_path / "organizations/first.yaml", COMPANIES)
    _write(tmp_path / "organizations/second.yml", COMPANY_B)
    _write(tmp_path / "departments/fstec.yaml", LICENSE_TYPES)

    loaded = load_config(tmp_path)

    assert loaded.layout == "directory"
    assert [company.id for company in loaded.config.companies] == ["company-a", "company-b"]
    assert {item.path for item in loaded.files} == {
        "departments/fstec.yaml",
        "nested/runtime.yml",
        "organizations/first.yaml",
        "organizations/second.yml",
        "storage-settings.yaml",
    }


def test_deep_merge_combines_parts_of_one_department(tmp_path: Path) -> None:
    _write(tmp_path / "base.yaml", MINIMAL)
    _write(
        tmp_path / "more.yaml",
        """license_types:
  fstec:
    types:
      szki:
        title: "СЗКИ"
        activity_all: ["средств защиты"]
""",
    )

    loaded = load_config(tmp_path)

    assert set(loaded.config.license_types["fstec"].types) == {"tzki", "szki"}


def test_conflicting_values_identify_both_sources(tmp_path: Path) -> None:
    _write(tmp_path / "first.yaml", MINIMAL)
    _write(tmp_path / "nested/second.yaml", "run:\n  timezone: Europe/Moscow\n")
    _write(tmp_path / "third.yaml", "run:\n  timezone: UTC\n")

    with pytest.raises(ConfigError) as excinfo:
        load_config(tmp_path)

    message = str(excinfo.value)
    assert "config_conflicting_value" in message
    assert "run.timezone" in message
    assert "second.yaml" in message and "third.yaml" in message


def test_nested_conflict_preserves_original_source(tmp_path: Path) -> None:
    _write(tmp_path / "base.yaml", MINIMAL)
    _write(tmp_path / "override.yaml", 'run:\n  user_agent: "another-agent"\n')

    with pytest.raises(ConfigError) as excinfo:
        load_config(tmp_path)

    message = str(excinfo.value)
    assert "run.user_agent" in message
    assert "base.yaml" in message and "override.yaml" in message


def test_duplicate_key_is_rejected(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", "version: 3\nversion: 3\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "config_duplicate_key" in str(excinfo.value)


def test_every_yaml_must_be_valid_regardless_of_name(tmp_path: Path) -> None:
    _write(tmp_path / "valid.yaml", MINIMAL)
    _write(tmp_path / "nested/anything.yml", "run: [\n")

    with pytest.raises(ConfigError, match="config_invalid_yaml"):
        load_config(tmp_path)


def test_directory_without_yaml_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="config_no_yaml"):
        load_config(tmp_path)


def test_explicit_path_is_required() -> None:
    with pytest.raises(ConfigError, match="config_path_required"):
        load_config("")


def test_missing_storage_is_rejected(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", VERSION + RUN + COMPANIES + LICENSE_TYPES)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "config_missing_section: storage" in str(excinfo.value)


def test_unknown_licence_type_reference(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", MINIMAL.replace("[fstec.tzki]", "[fstec.nope]"))
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "unknown licence type" in str(excinfo.value)


def test_layout_without_department_is_rejected(tmp_path: Path) -> None:
    broken = MINIMAL.replace(
        "  output_root: /data\n",
        '  output_root: /data\n  layout: "{company_id}/{license_type}"\n',
    )
    config = _write(tmp_path / "bad.yaml", broken)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "layout" in str(excinfo.value)


def test_s3_storage_uses_bucket_and_prefix_without_output_root(tmp_path: Path) -> None:
    content = MINIMAL.replace(
        STORAGE,
        "storage:\n  kind: s3\n  s3:\n    bucket: licenses\n    prefix: rbl\n",
    )
    config = _write(tmp_path / "s3.yaml", content)

    loaded = load_config(config)

    assert loaded.config.storage.kind == "s3"
    assert loaded.config.storage.output_root is None
    assert loaded.config.storage.s3 is not None
    assert loaded.config.storage.s3.bucket == "licenses"


def test_s3_bucket_is_required(tmp_path: Path) -> None:
    content = MINIMAL.replace(STORAGE, "storage:\n  kind: s3\n")
    config = _write(tmp_path / "bad-s3.yaml", content)

    with pytest.raises(ConfigError, match="storage.s3"):
        load_config(config)


def test_filesystem_output_root_is_required(tmp_path: Path) -> None:
    content = MINIMAL.replace("  output_root: /data\n", "")
    config = _write(tmp_path / "bad-fs.yaml", content)

    with pytest.raises(ConfigError, match="storage.output_root"):
        load_config(config)


def test_s3_rejects_output_root(tmp_path: Path) -> None:
    content = MINIMAL.replace("  kind: filesystem", "  kind: s3")
    config = _write(tmp_path / "bad-s3-root.yaml", content)

    with pytest.raises(ConfigError, match="only valid for kind: filesystem"):
        load_config(config)


@pytest.mark.parametrize(
    ("legacy", "message"),
    [
        ("run:\n  output_dir: /data\n", "run.output_dir"),
        ("events:\n  path: /data/_events\n", "events was removed"),
        ("reconcile:\n  cache_dir: /data/cache\n", "reconcile.cache_dir"),
        ("reconcile:\n  report_dir: /data/reports\n", "reconcile.report_dir"),
    ],
)
def test_legacy_keys_have_targeted_errors(tmp_path: Path, legacy: str, message: str) -> None:
    if legacy.startswith("run:"):
        content = MINIMAL.replace("run:\n", legacy, 1)
    else:
        content = MINIMAL + legacy
    config = _write(tmp_path / "legacy.yaml", content)

    with pytest.raises(ConfigError, match=message):
        load_config(config)


def test_company_name_layout_rejects_collisions(tmp_path: Path) -> None:
    companies = COMPANIES.replace(
        "    license_types: [fstec.tzki]\n",
        "    license_types: [fstec.tzki]\n"
        "  - id: company-b\n"
        "    name: 'ПАО «Тест»'\n"
        '    inn: "2540000001"\n'
        "    license_types: [fstec.tzki]\n",
    )
    content = MINIMAL.replace(COMPANIES, companies).replace(
        STORAGE,
        'storage:\n  output_root: /data\n  egrul_layout: "{company_name}"\n',
    )
    config = _write(tmp_path / "collision.yaml", content)

    with pytest.raises(ConfigError, match="company names must be unique"):
        load_config(config)
