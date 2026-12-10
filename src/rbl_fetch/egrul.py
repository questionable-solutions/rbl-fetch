"""HTTP client for egrul.nalog.ru (spec.md §5.1)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from rbl_fetch.config.models import EgrulCfg, Retries, RunCfg


class EgrulError(Exception):
    """A step of the EGRUL protocol failed."""


class CaptchaRequired(EgrulError):
    """The service demanded a captcha; the run must stop (exit code 75)."""


class ExtractNotFound(EgrulError):
    """No company matched the INN."""


@dataclass(frozen=True)
class SearchRow:
    inn: str
    ogrn: str
    name: str
    token: str


class EgrulClient:
    def __init__(self, cfg: EgrulCfg, run: RunCfg) -> None:
        self.cfg = cfg
        self.run = run
        self.retries: Retries = run.retries
        self._client = httpx.Client(
            base_url=cfg.base_url.rstrip("/"),
            timeout=httpx.Timeout(run.timeouts.read_s, connect=run.timeouts.connect_s),
            headers={
                "User-Agent": run.user_agent,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "ru-RU,ru;q=0.9",
                "Referer": f"{cfg.base_url.rstrip('/')}{cfg.index_path}",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": cfg.base_url.rstrip("/"),
            },
            follow_redirects=True,
        )

    def __enter__(self) -> EgrulClient:
        self.open_session()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def open_session(self) -> None:
        response = self._get(self.cfg.index_path)
        if response.status_code >= 400:
            raise EgrulError(f"index.html returned {response.status_code}")

    # -- transport ------------------------------------------------------
    def _get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self._call("GET", path, **kwargs)

    def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        backoff = self.retries.backoff_s
        last_error: Exception | None = None
        for attempt in range(1, self.retries.attempts + 1):
            try:
                response = self._client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                last_error = exc
            else:
                if response.status_code < 500:
                    return response
                last_error = EgrulError(f"{path}: HTTP {response.status_code}")
            if attempt < self.retries.attempts:
                time.sleep(backoff)
                backoff = min(backoff * 2, self.retries.max_backoff_s)
        raise EgrulError(f"{path}: {last_error}")

    def _json(self, response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise EgrulError(f"expected JSON, got {response.text[:120]!r}") from exc
        if not isinstance(payload, dict):
            raise EgrulError("expected a JSON object")
        errors = payload.get("ERRORS")
        if isinstance(errors, dict) and errors:
            if errors.get("captchaSearch") or errors.get("captchaVyp"):
                raise CaptchaRequired("service reported captcha in ERRORS")
            raise EgrulError(f"service errors: {errors}")
        return payload

    # -- protocol -------------------------------------------------------
    def search(self, inn: str) -> SearchRow | None:
        response = self._client.post(
            "/",
            data={
                "vyp3CaptchaToken": "",
                "page": "",
                "query": inn,
                "region": "",
                "PreventChromeAutocomplete": "",
            },
        )
        if response.status_code >= 500:
            raise EgrulError(f"search returned {response.status_code}")
        payload = self._json(response)
        if payload.get("captchaRequired"):
            raise CaptchaRequired("captchaRequired on search")
        token = payload.get("t")
        if not token:
            raise EgrulError("search returned no token")
        rows = self._poll_rows(str(token))
        for row in rows:
            if str(row.get("i", "")).strip() == inn:
                return SearchRow(
                    inn=str(row.get("i", "")),
                    ogrn=str(row.get("o", "")),
                    name=str(row.get("n", "")),
                    token=str(row.get("t", "")),
                )
        return None

    def _poll_rows(self, token: str) -> list[dict[str, Any]]:
        deadline = time.monotonic() + self.cfg.poll_timeout_s
        while time.monotonic() < deadline:
            payload = self._json(
                self._get(f"/search-result/{token}", params={"r": int(time.time() * 1000)})
            )
            if payload.get("status") == "wait":
                time.sleep(self.cfg.poll_interval_s)
                continue
            if payload.get("captchaRequired"):
                raise CaptchaRequired("captchaRequired on search-result")
            rows = payload.get("rows")
            return (
                [item for item in rows if isinstance(item, dict)] if isinstance(rows, list) else []
            )
        raise EgrulError("search timed out")

    def download(self, row: SearchRow) -> bytes:
        response = self._get(f"/vyp-request/{row.token}", params={"r": ""})
        payload = self._json(response)
        if payload.get("captchaRequired"):
            raise CaptchaRequired("captchaRequired on vyp-request")
        token = payload.get("t")
        if not token:
            raise EgrulError("vyp-request returned no token")
        self._wait_ready(str(token))
        response = self._get(f"/vyp-download/{token}")
        if response.status_code >= 400:
            raise EgrulError(f"vyp-download returned {response.status_code}")
        content = response.content
        if not content.startswith(b"%PDF"):
            raise EgrulError("download is not a PDF")
        return content

    def _wait_ready(self, token: str) -> None:
        deadline = time.monotonic() + self.cfg.poll_timeout_s
        while time.monotonic() < deadline:
            payload = self._json(
                self._get(f"/vyp-status/{token}", params={"r": int(time.time() * 1000)})
            )
            status = payload.get("status")
            if status == "ready":
                return
            if status == "error":
                raise EgrulError("vyp-status returned error")
            time.sleep(self.cfg.poll_interval_s)
        raise EgrulError("vyp-status timed out")
