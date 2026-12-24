COMPOSE := docker compose -f deploy/compose.yaml

.DEFAULT_GOAL := help
DATA ?= data/kaggle-linkedin/postings.csv
LIMIT ?= 20000
SOURCES ?= config/job_sources.toml
ONLY ?=
SUB ?= dev-user
ADMIN ?=
HOUR ?= 10
MINUTE ?= 0
ROUNDS ?= 20
EVENTS ?= 10000
GROUP ?=
TOPIC ?=
DRY ?=

.PHONY: help secret token install up stack down logs migrate model ingest-check ingest sync-check sync schedule-on schedule-off schedule-status schedule-run run workers dlq-replay chaos test test-unit lint fmt typecheck check

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install: ## Install dependencies from the lockfile
	uv sync --frozen

up: ## Start Postgres, Redis and Kafka, then migrate
	$(COMPOSE) up -d --wait postgres redis kafka
	$(MAKE) migrate

stack: secret model ## Build and run everything, API included, in containers
	$(COMPOSE) --env-file .env --profile app up -d --build --wait

secret: ## Write a random TA_JWT_SECRET to .env (keeps an existing one)
	uv run python -I scripts/dev_token.py secret

token: ## Print a local API token: make token SUB=alice [ADMIN=1]
	@uv run python -I scripts/dev_token.py token --sub '$(SUB)' $(if $(ADMIN),--admin)

down: ## Stop containers (data volume is kept)
	$(COMPOSE) --profile app down

logs: ## Follow container logs
	$(COMPOSE) --profile app logs -f

migrate: ## Apply database migrations
	uv run alembic upgrade head

model: ## Download the pinned embedding model into models/ (checksum-verified)
	uv run python -I scripts/fetch_model.py

ingest-check: ## Dry run on $(DATA): clean, de-duplicate, sample, report. No database or model
	uv run python -I scripts/ingest.py kaggle-linkedin --path $(DATA) --limit $(LIMIT) --dry-run

ingest: ## Import $(LIMIT) jobs from $(DATA) (needs `make up` and `make model`)
	uv run python -I scripts/ingest.py kaggle-linkedin --path $(DATA) --limit $(LIMIT)

sync-check: ## Dry run of the daily sync: fetch the job boards in $(SOURCES), report. No database
	uv run python -I scripts/sync_jobs.py --config $(SOURCES) --dry-run $(foreach s,$(ONLY),--only $(s))

sync: ## Daily sync: import changed jobs, close vanished ones (needs `make up` and `make model`)
	uv run python -I scripts/sync_jobs.py --config $(SOURCES) $(foreach s,$(ONLY),--only $(s))

schedule-on: ## Sync every day at HOUR:MINUTE (macOS launchd; installs a copy outside this folder)
	uv run python -I scripts/schedule.py on --hour $(HOUR) --minute $(MINUTE)

schedule-off: ## Remove the daily schedule and the installed copy
	uv run python -I scripts/schedule.py off

schedule-status: ## Show the schedule, last exit code and end of the log
	uv run python -I scripts/schedule.py status

schedule-run: ## Run the scheduled job now
	uv run python -I scripts/schedule.py run

run: secret ## Run the API on the host with reload (needs `make up` and `make model`)
	uv run uvicorn app.main:create_app --factory --reload --port 8000

workers: ## Run the outbox relay and the three consumers on the host (needs `make up`)
	uv run python -m app.workers all

dlq-replay: ## Resend dead letters: make dlq-replay GROUP=analytics TOPIC=talent.job.v1 [DRY=1]
	uv run python -I scripts/replay_dlq.py '$(GROUP)' '$(TOPIC)' $(if $(DRY),--dry-run)

chaos: ## Full fault matrix: ROUNDS rounds of EVENTS events (about an hour; needs `make up`)
	uv run python -m tests.chaos.run --rounds $(ROUNDS) --events $(EVENTS)

test: ## All tests (needs `make up`)
	uv run pytest

test-unit: ## Tests that need no services
	uv run pytest -m "not integration"

lint: ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

fmt: ## Fix lint findings and format
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Static types
	uv run mypy

check: lint typecheck test ## What CI runs, except migration rollback and the image build
