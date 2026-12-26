UV = uv run --locked
.PHONY: check lint format type test build smoke docker-test

check: lint type test build smoke

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .

format:
	$(UV) ruff check --fix .
	$(UV) ruff format .

type:
	$(UV) mypy

test:
	$(UV) pytest -q -ra

build:
	$(UV) python tools/build.py

smoke: build
	$(UV) python tools/smoke.py

docker-test: build
	bash tools/isolation.sh
