-- reserve_hold.lua
-- Atomically reserve inventory and record hold state in Redis.
-- KEYS:
--   1: stock:{tier_id}
--   2: hold:{hold_id}
--   3: holds_expiry
--   4: user_qty:{event_id}:{user_id}
--   5: user_active_hold:{tier_id}:{user_id}
--   6: demand:{tier_id}
--   7: pricing:{tier_id}
-- ARGV:
--   1: hold_id
--   2: user_id
--   3: event_id
--   4: tier_id
--   5: quantity (int)
--   6: now_ms (int timestamp ms)
--   7: ttl_seconds (int)
--   8: per_user_limit (int)
--   9: fallback_base_price_cents (int)

local hold_id = ARGV[1]
local user_id = ARGV[2]
local event_id = ARGV[3]
local tier_id = ARGV[4]
local quantity = tonumber(ARGV[5])
local now_ms = tonumber(ARGV[6])
local ttl_seconds = tonumber(ARGV[7])
local per_user_limit = tonumber(ARGV[8])
local fallback_price = tonumber(ARGV[9])

-- 1. Check if user already holds tickets for this tier
if redis.call("EXISTS", KEYS[5]) == 1 then
    return {"ERROR", "ACTIVE_HOLD_EXISTS"}
end

-- 2. Check stock availability
local raw_stock = redis.call("GET", KEYS[1])
if not raw_stock then
    return {"ERROR", "STOCK_NOT_INITIALIZED"}
end
local stock = tonumber(raw_stock)
if stock <= 0 then
    return {"ERROR", "SOLD_OUT"}
end
if stock < quantity then
    return {"ERROR", "INSUFFICIENT_STOCK"}
end

-- 3. Check per-user purchase limit across event
local user_qty = tonumber(redis.call("GET", KEYS[4]) or "0")
if (user_qty + quantity) > per_user_limit then
    return {"ERROR", "USER_LIMIT_EXCEEDED"}
end

-- 4. Determine locked price per ticket
local dynamic_price = redis.call("HGET", KEYS[7], "price_cents")
local unit_price = dynamic_price and tonumber(dynamic_price) or fallback_price
local total_cents = unit_price * quantity
local expires_at_ms = now_ms + (ttl_seconds * 1000)

-- 5. Atomically apply mutations
redis.call("DECRBY", KEYS[1], quantity)
redis.call("INCRBY", KEYS[4], quantity)
redis.call("SET", KEYS[5], hold_id, "EX", ttl_seconds)

-- Store hold hash
redis.call(
    "HSET", KEYS[2],
    "hold_id", hold_id,
    "user_id", user_id,
    "event_id", event_id,
    "tier_id", tier_id,
    "quantity", quantity,
    "unit_price_cents", unit_price,
    "total_cents", total_cents,
    "expires_at", expires_at_ms,
    "state", "active",
    "checkout_key", ""
)
-- Safety TTL on the hash (TTL + 60s grace)
redis.call("EXPIRE", KEYS[2], ttl_seconds + 60)

-- 6. Add to sorted sets: holds_expiry and demand
redis.call("ZADD", KEYS[3], expires_at_ms, hold_id)
redis.call("ZADD", KEYS[6], now_ms, hold_id)

return {
    "OK",
    hold_id,
    tier_id,
    tostring(quantity),
    tostring(unit_price),
    tostring(total_cents),
    tostring(expires_at_ms)
}
