"""Event documents: envelope, emitting to file/stdout (spec.md §7.3, §7.4)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

from rbl_fetch.config.loader import LoadedConfig

EmitMode = Literal["stdout", "file", "both"]


def envelope(
    *,
    run_id: str,
    version: str,
    mode: Literal["fetch", "reconcile"],
    started_at: str,
    finished_at: str,
    loaded: LoadedConfig,
    schema_version: int,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "run_id": run_id,
        "tool": {"name": "rbl-fetch", "version": version},
        "mode": mode,
        "started_at": started_at,
        "finished_at": finished_at,
        "config_sha256": loaded.sha256,
        "config_files": [{"path": item.path, "sha256": item.sha256} for item in loaded.files],
    }


def emit(
    event: dict[str, Any],
    *,
    mode: Literal["fetch", "reconcile"],
    events_dir: Path,
    emit_mode: EmitMode,
    stdout: bool,
) -> Path | None:
    """Write the event as ``<events>/<mode>/<year>/<month>/<run_id>.json``; echo to stdout."""
    written: Path | None = None
    if emit_mode in ("file", "both"):
        stamp = str(event["started_at"])[:7].replace("-", "/")
        target = events_dir / mode / stamp / f"{event['run_id']}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with part.open("w", encoding="utf-8") as handle:
            json.dump(event, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, target)
        written = target
    if stdout and emit_mode in ("stdout", "both"):
        print(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
    return written
