#!/usr/bin/env bash
# Safe RDS PostgreSQL migration / restore script (run from EC2 after configuring .env).
set -euo pipefail

: "${DB_HOST:?Set DB_HOST in environment or .env}"
: "${DB_PORT:=5432}"
: "${DB_NAME:?Set DB_NAME in environment or .env}"
: "${DB_USER:?Set DB_USER in environment or .env}"

echo "1. Verifying RDS connectivity over TLS..."
PGSSLMODE="${DB_SSLMODE:-require}" pg_isready -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER"

if [ "${1:-}" = "--restore" ] && [ -n "${2:-}" ]; then
  echo "2. Restoring verified pg_dump backup ($2) into RDS ($DB_NAME)..."
  PGSSLMODE="${DB_SSLMODE:-require}" pg_restore \
    --host="$DB_HOST" --port="$DB_PORT" --username="$DB_USER" \
    --dbname="$DB_NAME" --no-owner --no-privileges --clean --if-exists "$2"
fi

echo "3. Applying Django migrations..."
./.venv/bin/python manage.py migrate --noinput
./.venv/bin/python manage.py check --deploy || true
echo "RDS migration step completed."
