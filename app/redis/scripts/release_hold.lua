-- release_hold.lua
-- Idempotently release a reserved hold and return stock to the tier.
-- KEYS:
--   1: hold:{hold_id}
--   2: stock:{tier_id}
--   3: holds_expiry
--   4: user_qty:{event_id}:{user_id}
--   5: user_active_hold:{tier_id}:{user_id}
-- ARGV:
--   1: hold_id
--   2: caller_scope ("expiry", "user", "order_saga")

local hold_id = ARGV[1]
local caller_scope = ARGV[2] or "user"

-- 1. Check if hold exists
if redis.call("EXISTS", KEYS[1]) == 0 then
    return {"NOOP", "HOLD_NOT_FOUND"}
end

-- 2. Inspect state
local state = redis.call("HGET", KEYS[1], "state") or "active"
if state == "checkout_started" and caller_scope ~= "order_saga" then
    return {"NOOP", "CHECKOUT_IN_PROGRESS"}
end

-- 3. Retrieve held quantity
local quantity = tonumber(redis.call("HGET", KEYS[1], "quantity") or "0")

-- 4. Revert inventory and limits
if quantity > 0 then
    redis.call("INCRBY", KEYS[2], quantity)
    local cur_user_qty = tonumber(redis.call("GET", KEYS[4]) or "0")
    if cur_user_qty >= quantity then
        redis.call("DECRBY", KEYS[4], quantity)
    else
        redis.call("SET", KEYS[4], "0")
    end
end

-- 5. Clean up keys
redis.call("DEL", KEYS[5])
redis.call("DEL", KEYS[1])
redis.call("ZREM", KEYS[3], hold_id)

return {"OK", "RELEASED", tostring(quantity)}
