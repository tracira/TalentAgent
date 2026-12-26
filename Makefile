COMPOSE := docker compose -f deploy/compose.yaml
# Pinned by digest, as in compose.yaml and CI.
PROMETHEUS_IMAGE := prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c
TRIVY_IMAGE := aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36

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

.PHONY: help secret token install up stack down logs migrate model ingest-check ingest sync-check sync schedule-on schedule-off schedule-status schedule-run run workers dlq-replay chaos alerts-test drill audit scan lambda loadreport test test-unit lint fmt typecheck check

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install: ## Install dependencies from the lockfile
	uv sync --frozen

up: ## Start Postgres, Redis and Kafka, then migrate
	$(COMPOSE) up -d --wait postgres redis kafka
	$(MAKE) migrate

stack: secret model ## Build and run everything in containers: API, workers, Prometheus, Grafana
	$(COMPOSE) --env-file .env --profile app up -d --build --wait
	@echo "API http://localhost:8000/docs, Prometheus http://localhost:9090, Grafana http://localhost:3000"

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

assistant: secret ## Job-search web page on http://127.0.0.1:8080 (needs `make run` as well)
	uv run uvicorn app.assistant.web:create_app --factory --reload --host 127.0.0.1 --port 8080

workers: ## Run the outbox relay and the three consumers on the host (needs `make up`)
	uv run python -m app.workers all

dlq-replay: ## Resend dead letters: make dlq-replay GROUP=analytics TOPIC=talent.job.v1 [DRY=1]
	uv run python -I scripts/replay_dlq.py '$(GROUP)' '$(TOPIC)' $(if $(DRY),--dry-run)

chaos: ## Full fault matrix: ROUNDS rounds of EVENTS events (about an hour; needs `make up`)
	uv run python -m tests.chaos.run --rounds $(ROUNDS) --events $(EVENTS)

alerts-test: ## Check the alert rules and their tests (needs Docker)
	docker run --rm --network none -v "$(CURDIR)/deploy/prometheus:/p:ro" --entrypoint sh $(PROMETHEUS_IMAGE) \
		-c 'cd /p && promtool check config prometheus.yml && promtool test rules alerts_test.yml'

drill: model ## Break a throwaway stack and see every alert fire (about half an hour)
	uv run python -I scripts/drill.py

lambda: ## Collect the notify function and its dependencies into build/ for Terraform
	uv pip install --target build/notify -r lambdas/notify/requirements.txt \
		--python-platform x86_64-manylinux2014 --python-version 3.12 --only-binary=:all:
	cp lambdas/notify/handler.py build/notify/

loadreport: ## Write the load-test reports from the k6 results in loadtest/results
	uv run python -I scripts/loadreport.py loadtest/results

audit: ## Known vulnerabilities in the locked dependencies
	@mkdir -p .scan
	uv export --frozen --no-emit-project --quiet -o .scan/requirements.txt
	uvx --from pip-audit==2.10.1 pip-audit -r .scan/requirements.txt --disable-pip --require-hashes

# .env holds a local secret on purpose, and the skipped folders are not in the repository.
scan: model ## Scan the image and the repository's files with Trivy (needs Docker)
	docker run --rm -v "$(CURDIR):/src:ro" $(TRIVY_IMAGE) fs --scanners secret --exit-code 1 \
		--skip-dirs .git --skip-dirs .venv --skip-dirs .scan --skip-dirs data --skip-dirs models \
		--skip-files .env /src
	@mkdir -p .scan
	docker build -q -t talentagent:scan .
	docker save talentagent:scan -o .scan/image.tar
	docker run --rm -v "$(CURDIR)/.scan/image.tar:/image.tar:ro" -v talentagent-trivy:/root/.cache/trivy \
		$(TRIVY_IMAGE) image --input /image.tar --scanners vuln,secret --severity HIGH,CRITICAL \
		--ignore-unfixed --exit-code 1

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
