# syntax=docker/dockerfile:1

# ---- build stage: resolve and install into an isolated venv ------------------
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---- runtime stage: no uv, no build cache, non-root ------------------------
FROM python:3.12-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=builder /opt/venv /opt/venv

# Root and intermediate CAs of the Ministry of Digital Development. Departmental
# registries (reestr.fstec.ru and others) serve certificates from this chain, which the
# Mozilla bundle in the base image does not trust; without them every registry snapshot
# fails with "unable to get local issuer certificate".
#
# The intermediates are taken from the official archive, not from a single .crt file:
# the Ministry has rotated the issuing CA, and reestr.fstec.ru is signed by
# russian_trusted_sub_ca_2024_pem.crt (SKI 77:3D:D9...), while the unversioned
# russian_trusted_sub_ca_pem.crt (SKI D1:E1:71...) no longer covers it. The archive
# carries every current intermediate (RSA and GOST); GOST ones are harmless here.
#
# Best-effort by design: a build without access to gu-st.ru must still succeed.
# The command then fails loudly per registry instead of at build time. TLS
# verification is never disabled. Source: https://gu-st.ru/content/lending/
ARG MINCIFRY_CA_URL="https://gu-st.ru/content/lending"
RUN set -eux; \
    dir=/usr/local/share/ca-certificates/mincifry; \
    mkdir -p "$dir"; \
    python - "$dir" "$MINCIFRY_CA_URL" <<'PY' \
        || echo "warn: Минцифры CA not installed (best-effort build)"
import io
import pathlib
import sys
import urllib.request
import zipfile

dst = pathlib.Path(sys.argv[1])
base = sys.argv[2].rstrip("/")
failed: list[str] = []

try:
    urllib.request.urlretrieve(  # noqa: S310 - fixed https URL from the build arg
        f"{base}/russian_trusted_root_ca_pem.crt",
        dst / "russian_trusted_root_ca_pem.crt",
    )
except Exception as exc:  # noqa: BLE001 - build must not fail on a missing CA
    failed.append(f"root CA: {exc}")

try:
    payload = urllib.request.urlopen(  # noqa: S310 - fixed https URL from the build arg
        f"{base}/russian_trusted_sub_ca_pem.zip", timeout=60
    ).read()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        for name in archive.namelist():
            if name.endswith(".crt"):
                (dst / pathlib.Path(name).name).write_bytes(archive.read(name))
except Exception as exc:  # noqa: BLE001 - build must not fail on a missing CA
    failed.append(f"sub CAs: {exc}")

for message in failed:
    print(f"warn: {message}", file=sys.stderr)
raise SystemExit(1 if len(failed) == 2 else 0)
PY
RUN if command -v update-ca-certificates >/dev/null 2>&1; then \
        update-ca-certificates; \
    else \
        echo "warn: update-ca-certificates is missing, CA bundle unchanged"; \
    fi

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data /config \
    && chown -R app:app /data /config

USER app

ENTRYPOINT ["rbl-fetch"]
CMD ["--help"]
