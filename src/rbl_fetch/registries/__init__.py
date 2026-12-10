"""Registry adapter factory (spec.md §4.3.5)."""

from __future__ import annotations

from rbl_fetch.config.models import RegistryCfg
from rbl_fetch.registries.base import RegistryAdapter
from rbl_fetch.registries.file_csv import FileCsvAdapter
from rbl_fetch.registries.fstec import FstecSnapshotAdapter
from rbl_fetch.registries.rostrans import ROSTRANS_CARD_URL, RostransLookupAdapter

FSTEC_DEFAULT_URL = (
    "https://reestr.fstec.ru/?option=com_rajax&module=rfiles&method=download"
    "&format=file&mod=207&file=1"
)


class AdapterNotImplemented(Exception):
    """The adapter is declared in the schema but not implemented yet (M8 in spec.md)."""


def build_adapter(
    cfg: RegistryCfg, *, user_agent: str = "", timeout_s: float = 30.0
) -> RegistryAdapter:
    if cfg.adapter == "file_csv":
        assert cfg.path is not None  # guaranteed by the model validator
        return FileCsvAdapter(
            cfg.path,
            cfg.mapping,
            delimiter=cfg.delimiter,
            encoding=cfg.encoding,
            activity_separator=cfg.activity_separator,
            status_map=cfg.status_map,
            dataset_id=cfg.dataset_id,
        )
    if cfg.adapter == "fstec_snapshot":
        return FstecSnapshotAdapter(
            cfg.url or FSTEC_DEFAULT_URL,
            cfg.dataset_id,
            status_map=cfg.status_map,
            activity_separator=cfg.activity_separator,
        )
    if cfg.adapter == "rostrans_lookup":
        return RostransLookupAdapter(
            cfg.url or ROSTRANS_CARD_URL,
            cfg.dataset_id,
            status_map=cfg.status_map,
            user_agent=user_agent,
            timeout_s=timeout_s,
        )
    raise AdapterNotImplemented(cfg.adapter)
