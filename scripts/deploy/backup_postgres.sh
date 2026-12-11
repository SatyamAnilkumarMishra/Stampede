#!/usr/bin/env bash
# Nightly PostgreSQL backup script with 7-day local retention.
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-$HOME/stampede-backups}"
mkdir -p "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/stampede_${STAMP}.sql.gz"

docker exec stampede-postgres pg_dump -U stampede -d stampede | gzip > "$OUT_FILE"
echo "Saved backup: $OUT_FILE"

find "$BACKUP_DIR" -name "stampede_*.sql.gz" -type f -mtime +7 -delete
