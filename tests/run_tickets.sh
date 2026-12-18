#!/usr/bin/env bash
set -euo pipefail

project="nimbus-tickets-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
compose=(docker compose -p "$project" -f docker-compose.yml -f tests/compose.yaml)
trap '"${compose[@]}" down -v --rmi local' EXIT
"${compose[@]}" up -d --wait --build --wait-timeout 60 domain
"${compose[@]}" exec -T db psql -U nimbus -d nimbus -v ON_ERROR_STOP=1 \
    --single-transaction -f - < nimbus/storage/schema.sql
"${compose[@]}" exec -T domain python -m nimbus.seed < data/service_state.json
"${compose[@]}" exec -T domain python - < tests/test_domain.py
"${compose[@]}" exec -T domain python - < tests/test_tickets.py
