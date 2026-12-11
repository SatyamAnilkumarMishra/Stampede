-- confirm_hold.lua
-- Finalize hold consumption after order confirmation.
-- Stock is NOT returned; user_qty remains counted against limit.
-- KEYS:
--   1: hold:{hold_id}
--   2: holds_expiry
--   3: user_active_hold:{tier_id}:{user_id}
-- ARGV:
--   1: hold_id

local hold_id = ARGV[1]

if redis.call("EXISTS", KEYS[1]) == 0 then
    return {"NOOP", "HOLD_NOT_FOUND"}
end

redis.call("DEL", KEYS[3])
redis.call("DEL", KEYS[1])
redis.call("ZREM", KEYS[2], hold_id)

return {"OK", "CONFIRMED"}
