# Stampede API Examples

Base URL: `http://localhost/api` (via Nginx) or `http://localhost:8000/api` (direct `api_1`).

```bash
# 1. Register & Login
curl -s -X POST http://localhost/api/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"Password123!","role":"customer"}'

TOKEN=$(curl -s -X POST http://localhost/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"alice@example.com","password":"Password123!"}' | jq -r .access_token)

# 2. Join Waiting Room & Poll Status
curl -s -X POST http://localhost/api/events/$EVENT_ID/waiting-room/join \
  -H "Authorization: Bearer $TOKEN"

ADMISSION_TOKEN=$(curl -s http://localhost/api/events/$EVENT_ID/waiting-room/status \
  -H "Authorization: Bearer $TOKEN" | jq -r .admission_token)

# 3. Create Atomic Hold
HOLD_ID=$(curl -s -X POST http://localhost/api/events/$EVENT_ID/holds \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(uuidgen)" \
  -H "X-Admission-Token: $ADMISSION_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"tier_id\":\"$TIER_ID\",\"quantity\":2}" | jq -r .hold_id)

# 4. Idempotent Checkout
curl -s -X POST http://localhost/api/holds/$HOLD_ID/checkout \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(uuidgen)"

# 5. Admin Reconcile & Invariant Check
curl -s -X POST http://localhost/api/admin/reconcile \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```
