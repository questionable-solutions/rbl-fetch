"""Command-line interface and shell exit codes."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import structlog

from rbl_fetch import __version__
from rbl_fetch.client import RblClient
from rbl_fetch.config import ConfigError, load_config
from rbl_fetch.config.loader import canonical_payload
from rbl_fetch.results import OperationResult, RunStatus

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_NOT_IMPLEMENTED = 3
EXIT_PARTIAL = 4
EXIT_FAILED = 5
EXIT_MISMATCH = 6
EXIT_CAPTCHA = 75

EXIT_BY_STATUS = {
    RunStatus.SUCCESS: EXIT_OK,
    RunStatus.PARTIAL: EXIT_PARTIAL,
    RunStatus.MISMATCHES: EXIT_MISMATCH,
    RunStatus.FAILED: EXIT_FAILED,
    RunStatus.RETRY_LATER: EXIT_CAPTCHA,
}


def _exit_code(result: OperationResult) -> int:
    return EXIT_BY_STATUS[result.status]


CONFIG_HELP = (
    "path to the YAML configuration: a single file with all sections, "
    "or a directory (rbl.yaml + one file per section)"
)
EMIT_HELP = "where to emit the run event (default: both)"
LOG_LEVEL_HELP = "stderr log level (default: info)"


def _add_common_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--company", action="append", default=None, metavar="ID", help="limit to company id(s)"
    )
    parser.add_argument(
        "--department",
        action="append",
        default=None,
        metavar="ID",
        help="limit to department id(s), e.g. fstec",
    )
    parser.add_argument(
        "--license-type",
        action="append",
        default=None,
        metavar="ID",
        dest="license_type",
        help="limit to licence types: 'fstec.tzki' (or a short id when unambiguous)",
    )
    parser.add_argument(
        "--emit",
        choices=("stdout", "file", "both"),
        default=None,
        help=EMIT_HELP,
    )
    parser.add_argument(
        "--log-level",
        choices=("debug", "info", "warning", "error"),
        default="info",
        help=LOG_LEVEL_HELP,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rbl-fetch",
        description=(
            "Fetch official EGRUL extracts (UKEP-signed PDF), reconcile them with "
            "departmental licence registries and emit change events."
        ),
    )
    parser.add_argument("--version", action="version", version=f"rbl-fetch {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="fetch extracts for the configured companies")
    fetch.add_argument("--config", required=True, help=CONFIG_HELP)
    fetch.add_argument("--output", help="override run.output_dir from the config")
    fetch.add_argument("--events", help="override events.path from the config")
    _add_common_filters(fetch)
    fetch.add_argument(
        "--dry-run", action="store_true", default=None, help="resolve and report, write nothing"
    )
    fetch_mode = fetch.add_mutually_exclusive_group()
    fetch_mode.add_argument(
        "--no-extracts", action="store_true", help="fetch only EGRUL, skip registry extracts"
    )
    fetch_mode.add_argument(
        "--extract-only",
        action="store_true",
        help="fetch one registry extract without EGRUL; requires one company and licence type",
    )
    fetch.add_argument("--rd-id", help="registry reference id for --extract-only")

    reconcile = sub.add_parser(
        "reconcile",
        help="cross-check expected licences against departmental registries",
    )
    reconcile.add_argument("--config", required=True, help=CONFIG_HELP)
    reconcile.add_argument("--output", help="override run.output_dir and the state root")
    reconcile.add_argument("--cache", help="override reconcile.cache_dir")
    reconcile.add_argument("--report", help="override reconcile.report_dir")
    reconcile.add_argument("--events", help="override events.path")
    _add_common_filters(reconcile)
    reconcile.add_argument(
        "--refresh",
        action="store_true",
        help="re-download registry snapshots, ignoring the cache TTL",
    )
    reconcile.add_argument(
        "--offline",
        action="store_true",
        default=None,
        help="use cached snapshots only, never touch the network",
    )
    reconcile.add_argument(
        "--fail-on-mismatch",
        action="store_true",
        default=None,
        dest="fail_on_mismatch",
        help="exit with code 5 when mismatches are found (hard DAG gate)",
    )

    validate = sub.add_parser("validate-config", help="validate the YAML configuration and exit")
    validate.add_argument("--config", required=True, help=CONFIG_HELP)
    validate.add_argument(
        "--format",
        choices=("summary", "json"),
        default="summary",
        help="output form of the canonical config (default: summary)",
    )

    return parser


def _configure_logging(level: str) -> None:
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=False),
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(getattr(logging, level.upper())),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )


def _validate(args: argparse.Namespace) -> int:
    loaded = load_config(args.config)
    if args.format == "json":
        payload = {
            "ok": True,
            "layout": loaded.layout,
            "config_sha256": loaded.sha256,
            "config_files": [{"path": item.path, "sha256": item.sha256} for item in loaded.files],
            "config": canonical_payload(loaded),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"ok: {args.config} ({loaded.layout})")
    print(f"config_sha256: {loaded.sha256}")
    print("config_files:")
    for item in loaded.files:
        print(f"  {item.path}  {item.sha256[:16]}…")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(getattr(args, "log_level", "info"))
    if args.command == "fetch" and args.rd_id and not args.extract_only:
        parser.error("--rd-id requires --extract-only")
    if (
        args.command == "fetch"
        and args.extract_only
        and (len(args.company or []) != 1 or len(args.license_type or []) != 1 or args.department)
    ):
        parser.error(
            "--extract-only requires exactly one --company and --license-type, without --department"
        )

    try:
        if args.command == "validate-config":
            return _validate(args)
        if args.command == "fetch":
            client = RblClient.from_config(args.config)
            output_dir = Path(args.output) if args.output else None
            events_dir = Path(args.events) if args.events else None
            if args.extract_only:
                fetch_result = client.fetch_registry_extract(
                    args.company[0],
                    args.license_type[0],
                    rd_id=args.rd_id,
                    output_dir=output_dir,
                    events_dir=events_dir,
                    emit_mode=args.emit,
                    dry_run=args.dry_run,
                )
            else:
                scoped = client._scoped(
                    companies=args.company,
                    departments=args.department,
                    license_types=args.license_type,
                )
                operation = "fetch_all"
                if len(scoped.config.companies) == 1 and not args.department:
                    operation = "fetch_egrul" if args.no_extracts else "fetch_company"
                fetch_result = client._fetch(
                    scoped,
                    operation=operation,
                    output_dir=output_dir,
                    events_dir=events_dir,
                    emit_mode=args.emit,
                    dry_run=args.dry_run,
                    include_extracts=not args.no_extracts,
                )
            return _exit_code(fetch_result)
        if args.command == "reconcile":
            client = RblClient.from_config(args.config)
            output_dir = Path(args.output) if args.output else None
            cache_dir = Path(args.cache) if args.cache else None
            report_dir = Path(args.report) if args.report else None
            events_dir = Path(args.events) if args.events else None
            if (
                len(args.company or []) == 1
                and len(args.license_type or []) == 1
                and not args.department
            ):
                reconcile_result = client.reconcile_license(
                    args.company[0],
                    args.license_type[0],
                    output_dir=output_dir,
                    cache_dir=cache_dir,
                    report_dir=report_dir,
                    events_dir=events_dir,
                    emit_mode=args.emit,
                    offline=args.offline,
                    refresh=args.refresh,
                    fail_on_mismatch=args.fail_on_mismatch,
                )
            else:
                scoped = client._scoped(
                    companies=args.company,
                    departments=args.department,
                    license_types=args.license_type,
                )
                reconcile_result = client._reconcile(
                    scoped,
                    operation="reconcile_scope",
                    output_dir=output_dir,
                    cache_dir=cache_dir,
                    report_dir=report_dir,
                    events_dir=events_dir,
                    emit_mode=args.emit,
                    offline=args.offline,
                    refresh=args.refresh,
                    fail_on_mismatch=args.fail_on_mismatch,
                )
            return _exit_code(reconcile_result)
    except ConfigError as exc:
        for problem in exc.problems:
            print(f"rbl-fetch: {problem}", file=sys.stderr)
        return EXIT_CONFIG
    return EXIT_CONFIG


if __name__ == "__main__":
    raise SystemExit(main())
