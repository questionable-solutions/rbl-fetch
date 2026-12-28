from __future__ import annotations

from pathlib import Path

import pytest

from rbl_fetch import __version__
from rbl_fetch.cli import EXIT_MISMATCH, EXIT_OK, build_parser, main

CONFIG_DIR = Path(__file__).resolve().parents[2] / "examples" / "config"


def test_version_is_semver_like() -> None:
    parts = __version__.split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)


def test_parser_requires_command() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])


def test_mismatch_exit_code_is_reserved() -> None:
    assert EXIT_MISMATCH == 6


def test_validate_config_accepts_both_layouts(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate-config", "--config", str(CONFIG_DIR / "single.yaml")]) == EXIT_OK
    assert main(["validate-config", "--config", str(CONFIG_DIR / "split")]) == EXIT_OK
    output = capsys.readouterr().out
    hashes = [line for line in output.splitlines() if line.startswith("config_sha256:")]
    assert len(hashes) == 2
    assert hashes[0] == hashes[1]


def test_validate_config_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["validate-config", "--config", str(CONFIG_DIR / "split"), "--format", "json"]) == 0
    payload = capsys.readouterr().out
    assert '"ok": true' in payload
    assert '"license_types"' in payload


def test_fetch_dry_run_plans_without_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "fetch",
            "--config",
            str(CONFIG_DIR / "single.yaml"),
            "--dry-run",
            "--output-root",
            str(tmp_path),
        ]
    )
    assert code == EXIT_OK
    output = capsys.readouterr().out
    assert "company-a" in output and "fstec.tzki" in output
    assert not any(tmp_path.iterdir())


def test_unknown_filter_is_a_config_error() -> None:
    assert main(["fetch", "--config", str(CONFIG_DIR / "split"), "--company", "nope"]) == 2


def test_reconcile_flags_are_accepted() -> None:
    args = build_parser().parse_args(
        [
            "reconcile",
            "--config",
            "examples/config/split/",
            "--department",
            "fstec",
            "--license-type",
            "fstec.tzki",
            "--refresh",
            "--offline",
            "--fail-on-mismatch",
            "--output-root",
            "/tmp/state",
        ]
    )
    assert args.command == "reconcile"
    assert args.department == ["fstec"]
    assert args.license_type == ["fstec.tzki"]
    assert args.refresh is True
    assert args.offline is True
    assert args.fail_on_mismatch is True
    assert args.output_root == "/tmp/state"


@pytest.mark.parametrize("flag", ["--output", "--cache", "--report", "--events"])
def test_removed_path_flags_are_rejected(flag: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["reconcile", "--config", "cfg", flag, "/tmp/old"])


def test_extract_only_validates_scope_and_rd_id() -> None:
    with pytest.raises(SystemExit):
        main(["fetch", "--config", "examples/config/single.yaml", "--extract-only"])
    with pytest.raises(SystemExit):
        main(["fetch", "--config", "examples/config/single.yaml", "--rd-id", "1100000000"])


def test_fetch_accepts_department_filter() -> None:
    args = build_parser().parse_args(
        ["fetch", "--config", "examples/config/single.yaml", "--department", "rkn"]
    )
    assert args.department == ["rkn"]
