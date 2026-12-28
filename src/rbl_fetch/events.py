"""Event envelopes and JSON output."""

from __future__ import annotations

import json
from typing import Any, Literal

from rbl_fetch.config.loader import LoadedConfig
from rbl_fetch.storage import Storage

EmitMode = Literal["stdout", "file", "both"]


def envelope(
    *,
    run_id: str,
    version: str,
    mode: Literal["fetch", "reconcile"],
    started_at: str,
    finished_at: str,
    loaded: LoadedConfig,
) -> dict[str, Any]:
    return {
        "schema_version": 3,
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
    storage: Storage,
    emit_mode: EmitMode,
    stdout: bool,
) -> str | None:
    written: str | None = None
    if emit_mode in ("file", "both"):
        stamp = str(event["started_at"])[:7].replace("-", "/")
        path = f"_events/{mode}/{stamp}/{event['run_id']}.json"
        written = storage.write_json(path, event)
    if stdout and emit_mode in ("stdout", "both"):
        print(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
    return written
