.PHONY: setup lock build test lint fmt check run-example run-reconcile clean

PYTEST ?= uv run pytest

# Gates expected by the agent hypervisor: setup must work on a cold checkout and be idempotent.
setup:
	uv sync --frozen

lock:
	uv lock

build:
	uv build

test:
	$(PYTEST)

lint:
	uv run ruff check
	uv run mypy

fmt:
	uv run ruff format
	uv run ruff check --fix

check: lint test

# Requires a real config; never point this at production data by accident.
run-example:
	uv run rbl-fetch fetch --config config/local.yaml

run-reconcile:
	uv run rbl-fetch reconcile --config config/local.yaml --offline

clean:
	rm -rf dist build .pytest_cache .mypy_cache .ruff_cache out
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
