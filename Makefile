CONFIG ?= baseline
CONCURRENCY ?= 1
export CONFIG
export MODEL_ID := $(shell ollama list 2>/dev/null | awk '/^qwen3:8b /{print $$2}')

.PHONY: env models up health schema seed index rebuild-memory test-domain test-tickets test release-check eval dev load experiment down

env:
	python3 tools/init_env.py

models: env
	bash tools/local_models.sh up

schema: env
	docker compose up -d --wait db
	docker compose exec -T db psql -U nimbus -d nimbus -v ON_ERROR_STOP=1 -1 -f - < nimbus/storage/schema.sql

up: schema
	docker compose up -d --build --wait

health:
	docker compose ps
	curl -fsS http://127.0.0.1:8001/ready
	curl -fsS http://127.0.0.1:8000/health

seed: schema
	docker compose run --rm -T domain python -m nimbus.seed < data/service_state.json
	$(MAKE) index

index:
	docker compose exec -T agent python -m nimbus.index

rebuild-memory:
	docker compose exec -T agent python -m nimbus.index memory

test-domain:
	docker compose exec -T domain python - < tests/test_domain.py

test-tickets: env
	bash tests/run_tickets.sh

test: test-tickets
	bash tests/run_agent.sh test

release-check: test

eval dev: models
	bash tests/run_agent.sh $@

load: models
	bash tests/run_agent.sh load $(CONCURRENCY)

experiment: models
	bash tests/run_agent.sh all

down:
	docker compose down
	bash tools/local_models.sh down
