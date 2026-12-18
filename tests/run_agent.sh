#!/usr/bin/env bash
set -euo pipefail
project="nimbus-eval-$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
compose=(docker compose -p "$project" -f docker-compose.yml -f tests/compose.yaml)
trap '"${compose[@]}" down -v --rmi local' EXIT
"${compose[@]}" build domain agent
"${compose[@]}" up -d --wait --wait-timeout 60 domain
"${compose[@]}" exec -T db psql -U nimbus -d nimbus -v ON_ERROR_STOP=1 -1 -f - < nimbus/storage/schema.sql
mkdir -p results
run=("${compose[@]}" run --user "$(id -u):$(id -g)" --rm -T --no-deps -v "$PWD/results:/app/results")
case "$1" in
    test) "${run[@]}" -v "$PWD/tests:/app/tests:ro" agent python -m unittest discover -s tests -p test_agent.py -v ;;
    all)
        for version in baseline candidate; do
            "${run[@]}" -e CONFIG=$version agent python -m nimbus.evaluate eval
        done
        for parallel in 1 4; do
            "${run[@]}" -e CONFIG=baseline agent python -m nimbus.evaluate load "$parallel"
        done ;;
    *) "${run[@]}" agent python -m nimbus.evaluate "$@" ;;
esac
