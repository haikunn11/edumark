#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# EduMark AI VPS — Atomic Compressed PostgreSQL Backup (14-Day Retention)
# Cron example (03:00 daily):
#   0 3 * * * /opt/edumark/deploy/vps/backup_postgres.sh >> /var/log/edumark-backup.log 2>&1
#
# Restore drill command:
#   gunzip -c backups/edumark_YYYYMMDD_HHMMSS.sql.gz | \
#     docker compose -f deploy/vps/docker-compose.vps.yml --env-file deploy/vps/.env.vps \
#       exec -T db psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-$SCRIPT_DIR/docker-compose.vps.yml}"
ENV_FILE="${ENV_FILE:-$SCRIPT_DIR/.env.vps}"
BACKUP_DIR="${BACKUP_DIR:-$SCRIPT_DIR/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "[ERROR] Missing env file: $ENV_FILE" >&2
  exit 1
fi

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

PG_USER="${POSTGRES_USER:-edumark_app}"
PG_DB="${POSTGRES_DB:-edumark}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%d_%H%M%S)"
TMP_FILE="$BACKUP_DIR/.edumark_${STAMP}.sql.gz.tmp"
OUT_FILE="$BACKUP_DIR/edumark_${STAMP}.sql.gz"

trap 'rm -f "$TMP_FILE"' EXIT

echo "[INFO] Starting PostgreSQL backup -> $OUT_FILE"
docker compose -f "$COMPOSE_FILE" --env-file "$ENV_FILE" exec -T db \
  pg_dump -U "$PG_USER" -d "$PG_DB" --no-owner --no-acl | gzip -9 > "$TMP_FILE"

if ! gzip -t "$TMP_FILE"; then
  echo "[ERROR] Backup archive failed gzip integrity test!" >&2
  exit 1
fi

chmod 600 "$TMP_FILE"
mv "$TMP_FILE" "$OUT_FILE"
trap - EXIT

SIZE_BYTES="$(wc -c < "$OUT_FILE" | tr -d ' ')"
echo "[OK] Backup verified: $OUT_FILE (${SIZE_BYTES} bytes)"

find "$BACKUP_DIR" -maxdepth 1 -type f -name 'edumark_*.sql.gz' -mtime +"$RETENTION_DAYS" -delete
echo "[OK] Pruned backups older than ${RETENTION_DAYS} days in $BACKUP_DIR"
