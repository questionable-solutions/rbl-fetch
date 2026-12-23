.PHONY: setup lock build test lint docs docs-serve fmt check run-example run-reconcile clean

PYTEST ?= uv run pytest

setup:
	uv sync --frozen --all-groups

lock:
	uv lock

build:
	uv build

test:
	$(PYTEST)

lint:
	uv run ruff check
	uv run mypy

docs:
	uv run --group docs mkdocs build --strict

docs-serve:
	uv run --group docs mkdocs serve

fmt:
	uv run ruff format
	uv run ruff check --fix

check: lint test docs

run-example:
	uv run rbl-fetch fetch --config config/local.yaml

run-reconcile:
	uv run rbl-fetch reconcile --config config/local.yaml --offline

clean:
	rm -rf dist build site .pytest_cache .mypy_cache .ruff_cache out
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
