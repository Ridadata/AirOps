# Day-1 targets only.
#
# NOTE: `make` is not installed on the development machine (Windows/Git Bash).
# Every target below is a thin wrapper over a `python -m airops.cli` command that
# can be run directly, so the Makefile is documentation of the interface and the
# path CI uses -- not a hard dependency. See README.
PY ?= python
DAY ?= 2022-06-27

.PHONY: help bootstrap up down migrate ingest query test lint fmt check bench census clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-12s %s\n", $$1, $$2}'

bootstrap:  ## install dependencies and pre-commit hooks
	$(PY) -m pip install -e ".[dev]"
	$(PY) -m pre_commit install

up:         ## start ClickHouse
	docker compose up -d clickhouse

down:       ## stop ClickHouse
	docker compose down

migrate:    ## apply ClickHouse migrations (idempotent)
	$(PY) -m airops.cli migrate

fetch:      ## download one corpus day (~3.5 GB, ~3 h -- see docs/measurements)
	bash scripts/fetch_day.sh $(DAY)

ingest:     ## archive -> canonical -> ClickHouse for DAY (idempotent)
	$(PY) -m airops.cli ingest --source opensky-sample --day $(DAY)

census:     ## OPDI eligible-population census for DAY
	$(PY) -m airops.cli opdi-census --day $(DAY)

query:      ## run SQL: make query SQL="SELECT count() FROM obs_state_vector"
	$(PY) -m airops.cli query "$(SQL)"

test:       ## unit tests
	$(PY) -m pytest tests/unit -q

lint:       ## ruff + mypy + import boundaries
	$(PY) -m ruff check .
	$(PY) -m mypy airops
	lint-imports

fmt:        ## format
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

check: lint test  ## everything CI runs

bench:      ## pydantic vs columnar benchmark
	$(PY) -m benchmarks.pydantic_vs_arrow

clean:      ## remove derived data (NOT raw archives)
	docker compose down -v
