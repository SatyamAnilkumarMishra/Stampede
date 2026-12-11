-- rate_limit.lua
-- Sliding window rate limiter using a Redis sorted set.
-- KEYS:
--   1: ratelimit:{scope}:{id}
-- ARGV:
--   1: now_ms (current timestamp in milliseconds)
--   2: window_ms (duration of sliding window in milliseconds)
--   3: max_limit (maximum allowed requests within window)

local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local max_limit = tonumber(ARGV[3])

-- Remove timestamps outside the sliding window
local clear_before = now_ms - window_ms
redis.call("ZREMRANGEBYSCORE", key, "-inf", clear_before)

-- Count current entries in window
local current_requests = redis.call("ZCARD", key)
if current_requests >= max_limit then
    local oldest = redis.call("ZRANGE", key, 0, 0, "WITHSCORES")
    local oldest_time = tonumber(oldest[2])
    local retry_after = math.ceil((oldest_time + window_ms - now_ms) / 1000)
    if retry_after < 1 then retry_after = 1 end
    return {"BLOCKED", tostring(retry_after)}
end

-- Add current timestamp with unique member tag
local unique_member = now_ms .. ":" .. math.random(100000, 999999)
redis.call("ZADD", key, now_ms, unique_member)
redis.call("PEXPIRE", key, window_ms)

return {"OK", tostring(current_requests + 1)}
