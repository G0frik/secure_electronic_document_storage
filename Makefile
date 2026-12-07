.PHONY: up down logs build migrate revision shell-backend shell-db test coverage seed-dev seed-demo ensure-test-db mtls-check env lint format clean certs research playground playground-down

# `docker compose up` runs this automatically; the target is kept for
# regenerating after deleting docker/nginx/certs/selfsigned.*.
certs:
	docker compose run --rm certs

# .env and .env.init with random secrets; keeps values that are already your own.
env:
	sh docker/init-env.sh

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

build:
	docker compose build

migrate:
	docker compose exec backend alembic upgrade head

revision:
	@read -p "Migration message: " msg; \
	docker compose exec backend alembic revision --autogenerate -m "$$msg"

shell-backend:
	docker compose exec backend bash

shell-db:
	docker compose exec db psql -U docstore -d docstore

test: ensure-test-db
	docker compose exec backend pytest

# Phase 16 — same as test, with branch coverage + terminal report.
# CI uploads coverage.xml as an artifact; locally just inspect stdout.
coverage: ensure-test-db
	docker compose exec backend pytest --cov=app --cov-report=term-missing --cov-report=xml

# Phase 1 — idempotent dev user/department seed.
seed-dev:
	docker compose exec backend flask seed-dev

# Phase 16 — richer demo seed (users + files + folders + shares + link + override).
# Requires `make seed-dev` to have run at least once.
seed-demo:
	docker compose exec backend flask seed-demo

# Idempotent: creates docstore_test if missing, then applies migrations
# against it. Keeps the dev DB untouched.
ensure-test-db:
	@docker compose exec -T db psql -U docstore -d postgres -tAc \
	  "SELECT 1 FROM pg_database WHERE datname='docstore_test'" | grep -q 1 \
	  || docker compose exec -T db psql -U docstore -d postgres -c \
	  "CREATE DATABASE docstore_test OWNER docstore"
	docker compose exec -T -e DATABASE_URL="postgresql+psycopg://docstore@db:5432/docstore_test?sslmode=verify-full&sslrootcert=/tls/ca.crt&sslcert=/tls/client.crt&sslkey=/tls/client.key" backend alembic upgrade head

# Servers refuse clients without the right certificate and the public example credentials
# (stack must be running).
mtls-check:
	docker compose run --rm -T --no-deps --entrypoint sh internal-ca -s < docker/internal-tls/check.sh
	@for s in db redis minio; do docker compose exec -T $$s sh -c '[ -z "$$KEK$$SECRET_KEY" ]' \
	  && echo "PASS  $$s does not hold the encryption key" || { echo "FAIL  $$s holds the encryption key"; exit 1; }; done

lint:
	cd backend && ruff check . && mypy app/
	cd frontend && npm run lint

format:
	cd backend && black . && ruff format .
	cd frontend && npm run format

clean:
	docker compose down -v

# Research harness (backend/research). Example:
#   make research MOD=classify_dir ARGS="research/smoke/docs --configs nli_en --labels research/smoke/labels.csv"
# Host GGUFs are mounted read-only at /models so runs can hash them into the manifest.
LLM_MODELS_DIR ?= $(HOME)/llm/models
research:
	docker compose run --rm --no-deps -e GIT_COMMIT=$$(git describe --always --dirty) \
	  -v "$(LLM_MODELS_DIR):/models:ro" worker python -m research.$(MOD) $(ARGS)

# Admin playground: LLM router + GPU NLI server on the host, stack with the playground API and worker.
# `make up` / `docker compose up` start the stack without it.
PLAYGROUND_COMPOSE = docker compose -f docker-compose.yml -f docker-compose.playground.yml
playground:
	python backend/research/playground_host.py start
	$(PLAYGROUND_COMPOSE) up -d
	docker compose restart nginx  # the backend was recreated; nginx must resolve its new address

playground-down:
	$(PLAYGROUND_COMPOSE) rm -sf playground-worker
	docker compose up -d backend
	docker compose restart nginx
	python backend/research/playground_host.py stop
