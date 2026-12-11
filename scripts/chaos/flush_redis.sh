#!/usr/bin/env bash
# Chaos test: wipe Redis completely, trigger reconciler, and verify invariant.
set -euo pipefail

API_URL="${API_URL:-http://localhost}"
ADMIN_TOKEN="${ADMIN_TOKEN:?Set ADMIN_TOKEN to an admin JWT}"

echo "[Chaos] Executing FLUSHALL on stampede-redis..."
docker exec stampede-redis redis-cli FLUSHALL

echo "[Chaos] Triggering POST /api/admin/reconcile..."
curl -fsS -X POST "${API_URL}/api/admin/reconcile" \
  -H "Authorization: Bearer ${ADMIN_TOKEN}"
echo ""

echo "[Chaos] Verifying inventory conservation invariant..."
python3 -m scripts.check_invariant
