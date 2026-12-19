#!/bin/sh
# Run the host-side API for apps/web against the local development container.
set -eu
cd "$(dirname "$0")"

PGPASSWORD=$(docker exec slotsure-local-pg printenv POSTGRES_PASSWORD)
export PGPASSWORD
export DATABASE_URL=postgresql://slotsure@127.0.0.1:5432/slotsure_dev
exec .venv/bin/python -m uvicorn slotsure.main:app --host 127.0.0.1 --port 8000 \
    --env-file ../web/.env.local
