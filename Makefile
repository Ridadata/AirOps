# Day-1 targets only.
#
# NOTE: `make` is not installed on the development machine (Windows/Git Bash).
# Every target below is a thin wrapper over a `python -m airops.cli` command that
# can be run directly, so the Makefile is documentation of the interface and the
# path CI uses -- not a hard dependency. See README.
PY ?= python
DBT_BIN := $(if $(wildcard .venv-dbt/Scripts),Scripts,bin)
DAY ?= 2022-06-27

.PHONY: help bootstrap up down migrate ingest query test lint fmt check bench census clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-12s %s\n", $$1, $$2}'

bootstrap:  ## install dependencies and pre-commit hooks
	$(PY) -m pip install -e ".[dev]"
	$(PY) -m pre_commit install

up:         ## start ClickHouse
	docker compose up -d --wait clickhouse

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

test-integration:  ## idempotency + crash safety (needs ClickHouse up)
	$(PY) -m pytest tests/integration -m integration -q

localstack:  ## start the IaC emulator (a test fixture -- NOT durability, see ADR-033)
	docker compose up -d localstack

tf-verify:  ## apply -> stable plan -> destroy against LocalStack (needs `make localstack`)
	bash scripts/tf.sh init -input=false
	bash scripts/tf.sh apply -auto-approve
	bash scripts/tf.sh plan -detailed-exitcode
	bash scripts/tf.sh destroy -auto-approve

tf-fmt:     ## format and validate the Terraform
	bash scripts/tf.sh fmt -recursive /infra
	bash scripts/tf.sh validate

test-iac:   ## the IaC cycle as a test (needs `make localstack`)
	$(PY) -m pytest tests/integration -m iac -q

coverage:   ## measure coverage of the algorithm modules; no gate, just the number
	$(PY) -m pytest tests/unit --cov --cov-report=term --cov-report=xml -q

lint:       ## ruff + mypy + import boundaries
	$(PY) -m ruff check .
	$(PY) -m mypy airops services
	lint-imports

fmt:        ## format
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

check: lint test  ## everything CI runs

api:        ## serve the read API and the UI at http://127.0.0.1:8000
	$(PY) -m uvicorn services.api.main:app --host 127.0.0.1 --port 8000 --reload

dbt-venv:   ## create the isolated dbt environment (once)
	# dbt lives in its OWN virtualenv, deliberately. It is a CLI, not a library
	# this project imports, and installing it alongside the application pinned
	# pathspec back to 0.12 and broke mypy outright. Two tools, two dependency
	# trees, no shared blast radius.
	$(PY) -m venv .venv-dbt
	.venv-dbt/$(DBT_BIN)/python -m pip install -q --upgrade pip
	.venv-dbt/$(DBT_BIN)/python -m pip install -q "dbt-clickhouse==1.10.2"

dbt:        ## build the marts and run their data tests (needs ClickHouse up)
	cd analytics/dbt_airops && DBT_PROFILES_DIR=$$(pwd) ../../.venv-dbt/$(DBT_BIN)/dbt build

bench:      ## pydantic vs columnar benchmark
	$(PY) -m benchmarks.pydantic_vs_arrow

clean:      ## remove derived data (NOT raw archives)
	docker compose down -v
