#!/usr/bin/env bash
# Chaos test: kill order-finalizer mid-run, restart it, and verify inventory invariant.
set -euo pipefail

echo "[Chaos] Killing stampede-order-finalizer..."
docker kill -s SIGKILL stampede-order-finalizer || true
sleep 2

echo "[Chaos] Restarting stampede-order-finalizer..."
docker start stampede-order-finalizer
sleep 5

echo "[Chaos] Verifying inventory conservation invariant..."
python3 -m scripts.check_invariant
