"""Configuration loader: layouts, equivalence, strictness (spec.md §4.2, §4.7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rbl_fetch.config import ConfigError, load_config
from rbl_fetch.config.loader import canonical_payload

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

RUN = """run:
  output_dir: /data
  user_agent: "rbl-fetch/0.2 (+licensing@example.com)"
"""
EVENTS = "events:\n  path: /data/_events\n"
COMPANIES = """companies:
  - id: company-a
    name: 'ПАО «Тест»'
    inn: "2540000000"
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
MINIMAL = "version: 2\n" + RUN + EVENTS + COMPANIES + LICENSE_TYPES


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_layouts_are_equivalent() -> None:
    single = load_config(CONFIG_DIR / "example.yaml")
    split = load_config(CONFIG_DIR / "split")

    assert single.sha256 == split.sha256
    assert canonical_payload(single) == canonical_payload(split)
    assert {item.path for item in single.files} != {item.path for item in split.files}


def test_split_provenance_is_relative() -> None:
    split = load_config(CONFIG_DIR / "split")
    names = {item.path for item in split.files}

    assert names == {
        "rbl.yaml",
        "run.yaml",
        "egrul.yaml",
        "storage.yaml",
        "events.yaml",
        "reconcile.yaml",
        "companies.yaml",
        "license_types.yaml",
    }


def test_convention_layout_without_root(tmp_path: Path) -> None:
    for name, body in (
        ("run", RUN),
        ("events", EVENTS),
        ("companies", COMPANIES),
        ("license_types", LICENSE_TYPES),
    ):
        _write(tmp_path / f"{name}.yaml", body)
    loaded = load_config(tmp_path)
    single_dir = tmp_path / "single"
    single_dir.mkdir()
    single = load_config(_write(single_dir / "single.yaml", MINIMAL))

    assert loaded.layout == "convention"
    assert loaded.sha256 == single.sha256


def test_duplicate_key_is_rejected(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", "version: 2\nversion: 2\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "config_duplicate_key" in str(excinfo.value)


def test_duplicate_section_is_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "rbl.yaml", MINIMAL)
    _write(tmp_path / "companies.yaml", COMPANIES)
    with pytest.raises(ConfigError) as excinfo:
        load_config(tmp_path)
    assert "config_duplicate_section" in str(excinfo.value)


def test_unknown_section_file_is_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "rbl.yaml", MINIMAL)
    _write(tmp_path / "comapnies.yaml", "companies: []\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(tmp_path)
    assert "config_unknown_section_file" in str(excinfo.value)


def test_missing_section_is_rejected(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", "version: 2\n" + RUN)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "config_missing_section" in str(excinfo.value)


def test_unknown_licence_type_reference(tmp_path: Path) -> None:
    config = _write(tmp_path / "bad.yaml", MINIMAL.replace("[fstec.tzki]", "[fstec.nope]"))
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "unknown licence type" in str(excinfo.value)


def test_layout_without_department_is_rejected(tmp_path: Path) -> None:
    broken = MINIMAL.replace(
        "events:", 'storage:\n  layout: "{company_id}/{license_type}"\nevents:'
    )
    config = _write(tmp_path / "bad.yaml", broken)
    with pytest.raises(ConfigError) as excinfo:
        load_config(config)
    assert "layout" in str(excinfo.value)


def test_s3_document_storage_config(tmp_path: Path) -> None:
    content = MINIMAL.replace(
        "events:",
        "storage:\n  kind: s3\n  s3:\n    bucket: licenses\n    prefix: rbl\nevents:",
    )
    config = _write(tmp_path / "s3.yaml", content)

    loaded = load_config(config)

    assert loaded.config.storage.kind == "s3"
    assert loaded.config.storage.s3 is not None
    assert loaded.config.storage.s3.bucket == "licenses"


def test_s3_bucket_is_required(tmp_path: Path) -> None:
    content = MINIMAL.replace("events:", "storage:\n  kind: s3\nevents:")
    config = _write(tmp_path / "bad-s3.yaml", content)

    with pytest.raises(ConfigError, match="storage.s3"):
        load_config(config)
