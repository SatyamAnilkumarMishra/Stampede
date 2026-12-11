-- start_checkout.lua
-- Transition a hold state to 'checkout_started' and add grace period to expiration.
-- Prevents race where an expiry worker reclaims a hold while the user is actively submitting payment.
--
-- KEYS:
--   1: hold:{hold_id}
--   2: holds_expiry
-- ARGV:
--   1: hold_id
--   2: grace_seconds (e.g. 60)
--   3: current_timestamp (seconds)
--
-- RETURNS:
--   {"OK", event_id, tier_id, user_id, quantity, locked_cents} on success
--   {"ERR", reason} on failure

local hold_key = KEYS[1]
local expiry_zset = KEYS[2]

local hold_id = ARGV[1]
local grace_seconds = tonumber(ARGV[2])
local current_time = tonumber(ARGV[3])

if redis.call("EXISTS", hold_key) == 0 then
    return {"ERR", "HOLD_NOT_FOUND"}
end

local status = redis.call("HGET", hold_key, "status")
if status == "checkout_started" then
    -- Already checked out or checkout in progress
    local event_id = redis.call("HGET", hold_key, "event_id")
    local tier_id = redis.call("HGET", hold_key, "tier_id")
    local user_id = redis.call("HGET", hold_key, "user_id")
    local qty = redis.call("HGET", hold_key, "quantity")
    local locked_price = redis.call("HGET", hold_key, "locked_price_cents")
    return {"OK", event_id, tier_id, user_id, qty, locked_price}
elseif status ~= "active" then
    return {"ERR", "HOLD_INVALID_STATUS"}
end

-- Update status and extend expiration by grace_seconds
redis.call("HSET", hold_key, "status", "checkout_started")
redis.call("HSET", hold_key, "checkout_started_at", current_time)

-- Update score in holds_expiry to current_time + grace_seconds
local new_expiry = current_time + grace_seconds
redis.call("ZADD", expiry_zset, new_expiry, hold_id)

local event_id = redis.call("HGET", hold_key, "event_id")
local tier_id = redis.call("HGET", hold_key, "tier_id")
local user_id = redis.call("HGET", hold_key, "user_id")
local qty = redis.call("HGET", hold_key, "quantity")
local locked_price = redis.call("HGET", hold_key, "locked_price_cents")

return {"OK", event_id, tier_id, user_id, qty, locked_price}
