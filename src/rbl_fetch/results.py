"""Semantic results shared by Python, CLI and TaskFlow entry points."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class RunStatus(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    MISMATCHES = "mismatches"
    FAILED = "failed"
    RETRY_LATER = "retry_later"


@dataclass(frozen=True)
class OperationResult:
    status: RunStatus
    event: dict[str, Any]
    artifacts: list[str]

    @property
    def summary(self) -> dict[str, Any]:
        return {
            "run_id": self.event.get("run_id"),
            "operation": self.event.get("operation"),
            "status": self.status.value,
            "totals": self.event.get("totals", {}),
            "artifacts": self.artifacts,
        }

    def raise_for_failure(self) -> None:
        if self.status is RunStatus.FAILED:
            raise RunFailedError(self)
        if self.status is RunStatus.RETRY_LATER:
            raise RetryLaterError(self)


class OperationError(RuntimeError):
    def __init__(self, result: OperationResult) -> None:
        super().__init__(f"rbl-fetch: {result.status.value}; run_id={result.event.get('run_id')}")
        self.result = result


class RunFailedError(OperationError):
    pass


class RetryLaterError(OperationError):
    pass
