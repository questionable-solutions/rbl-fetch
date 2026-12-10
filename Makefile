.PHONY: setup lock build test lint fmt check docker run-example run-reconcile clean

IMAGE ?= rbl-fetch
TAG ?= 0.2.0
PYTEST ?= uv run pytest

# Gates expected by the agent hypervisor: setup must work on a cold checkout and be idempotent.
setup:
	uv sync --frozen

lock:
	uv lock

build: docker

test:
	$(PYTEST)

lint:
	uv run ruff check
	uv run mypy

fmt:
	uv run ruff format
	uv run ruff check --fix

check: lint test

docker:
	docker build -t $(IMAGE):$(TAG) .

# Requires a real config; never point this at production data by accident.
run-example: docker
	mkdir -p out
	docker run --rm \
		-v "$(PWD)/config:/config:ro" \
		-v "$(PWD)/out:/data" \
		$(IMAGE):$(TAG) fetch --config /config/example.yaml --output /data

# Same image, different command: reconciliation with departmental registries.
run-reconcile: docker
	mkdir -p out
	docker run --rm \
		-v "$(PWD)/config:/config:ro" \
		-v "$(PWD)/out:/data" \
		$(IMAGE):$(TAG) reconcile --config /config/ --offline

clean:
	rm -rf dist build .pytest_cache .mypy_cache .ruff_cache out
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
