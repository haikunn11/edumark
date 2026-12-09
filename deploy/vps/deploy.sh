#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# EduMark AI VPS — One-Command Hardened Production Deployment Script
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.vps.yml"
ENV_FILE="$SCRIPT_DIR/.env.vps"

if ! command -v docker >/dev/null 2>&1; then
  echo "[ERROR] Docker is not installed. Install Docker Engine + Compose plugin first." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "[ERROR] Docker Compose v2 plugin ('docker compose') is not available." >&2
  exit 1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "[ERROR] Missing $ENV_FILE. Copy .env.vps.example to .env.vps and fill real secrets first." >&2
  exit 1
fi

chmod 600 "$ENV_FILE"

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

validate_secret() {
  local name="$1"
  local val="${!name:-}"
  if [[ -z "$val" || "$val" == *"CHANGE_ME"* || "$val" == *"example.com"* ]]; then
    echo "[ERROR] Variable '$name' in $ENV_FILE is missing or still uses a placeholder value!" >&2
    exit 1
  fi
}

validate_secret APP_DOMAIN
validate_secret ADMIN_DOMAIN
validate_secret ACME_EMAIL
validate_secret POSTGRES_PASSWORD
validate_secret EDUMARK_DB_ENCRYPTION_KEY
validate_secret ADMIN_API_TOKEN

if [[ "$APP_DOMAIN" == "$ADMIN_DOMAIN" ]]; then
  echo "[ERROR] APP_DOMAIN and ADMIN_DOMAIN must be distinct hostnames (e.g. app.domain.vn vs admin.domain.vn)." >&2
  exit 1
fi

echo "[INFO] Building and starting EduMark AI 24/7 VPS stack..."
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" up -d --build --remove-orphans

wait_healthy() {
  local container="$1"
  local max_wait=90
  local elapsed=0
  while (( elapsed < max_wait )); do
    local status
    status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container" 2>/dev/null || echo "missing")"
    if [[ "$status" == "healthy" ]]; then
      echo "[OK] $container is healthy."
      return 0
    fi
    if [[ "$status" == "exited" || "$status" == "dead" ]]; then
      echo "[ERROR] $container stopped unexpectedly (status=$status). Inspect with: docker logs $container" >&2
      return 1
    fi
    sleep 3
    elapsed=$((elapsed + 3))
  done
  echo "[ERROR] Timed out waiting for $container to become healthy." >&2
  return 1
}

wait_healthy edumark-vps-db
wait_healthy edumark-vps-api
wait_healthy edumark-vps-admin

if docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" port db 5432 >/dev/null 2>&1; then
  echo "[ERROR] Security check failed: PostgreSQL port 5432 appears exposed on the host!" >&2
  exit 1
fi
echo "[OK] Confirmed PostgreSQL has ZERO host-exposed ports."

echo ""
echo "========================================================================"
echo "  EduMark AI VPS Stack Deployed Successfully!"
echo "  Teacher App  : https://${APP_DOMAIN}/app"
echo "  Admin Portal : https://${ADMIN_DOMAIN}/"
echo "========================================================================"
