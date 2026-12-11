# Stage S5 Walkthrough: Waitlist, Notifications, Reconciler & DLQ (Features F10, F12, F13, F14)

## 1. What Was Built
Stage S5 completes the reliability, recovery, and operational control loops:

1. **Database Models & Migration (`app/db/models.py`, `app/db/migrations/versions/0004_s5_waitlist_notifications_dlq_audit.py`):**
   - `waitlist_entries`: FIFO waitlist with a partial unique index on `(user_id, tier_id) WHERE status = 'waiting'`.
   - `notifications`: Simulated in-app notifications persisted by `notification_consumer`.
   - `dead_letters`: Stores failed Kafka messages (`original_topic`, `payload`, `headers`, `error_type`, `error_message`, `attempts`, `replayed_at`).
   - `audit_log`: Immutable audit trail for admin actions (`admin.reconcile`, `dlq.replay`, `tier.increase_quantity`).
2. **Auto-Promoting Waitlist (`app/services/waitlist_service.py`, `app/routers/waitlist.py`, `workers/waitlist_promoter.py`):**
   - `POST /events/{id}/waitlist` & `DELETE /events/{id}/waitlist`.
   - `expiry_worker.py` and `order_finalizer.py` now emit `inventory.released` whenever stock returns.
   - `WaitlistPromoter` consumes `inventory.released`, skips entries whose `quantity > available` (so smaller requests aren't blocked), reserves a 120s hold via `reserve_hold.lua`, marks `PROMOTED`, and emits `waitlist.promoted`.
3. **Simulated Notifications (`workers/notification_consumer.py`, `app/routers/waitlist.py`):**
   - Consumes `order.confirmed`, `order.failed`, `waitlist.promoted`, and `event.cancelled`, deduplicated via `processed_events`.
   - Exposed to customers via `GET /notifications`.
4. **Inventory Reconciler (`app/services/reconciler.py`):**
   - Recomputes `expected_available = total_quantity - confirmed_qty - pending_qty - unlinked_holds_qty` under a Redis distributed lock `lock:rebuild:{tier_id}` (`SET NX PX 5000`).
   - Rebuilds missing or drifted `stock:{tier_id}` keys after a Redis `FLUSHALL` or restart.
5. **DLQ & Admin Endpoints (`app/kafka/dlq.py`, `app/routers/admin.py`):**
   - `GET /admin/dlq`, `POST /admin/dlq/{id}/replay`, `POST /admin/reconcile`, `GET /admin/stats`, `POST /admin/tiers/{id}/increase-quantity`.

---

## 2. Design Decisions & Rejected Alternatives

### Decision A: Reconciler Lock (`lock:rebuild:{tier_id}`) vs. Lock-Free Rebuild
- **Chosen:** `SET lock:rebuild:{tier_id} <token> NX PX 5000` with token-checked deletion.
- **Rejected Alternative 1 (Lock-free `SET stock:{tier_id}`):** Two API or reconciler instances starting together after a Redis restart could read stale Postgres snapshots at different moments and overwrite newer hold decrements.
- **Rejected Alternative 2 (Postgres advisory locks):** Ties Redis key rebuild coordination to Postgres connection lifetimes even when the target is Redis key initialization.

### Decision B: Waitlist Promotion via `reserve_hold.lua` vs. Flagging User "Eligible"
- **Chosen:** Immediately reserve a 120-second hold via `reserve_hold.lua` when inventory is released.
- **Rejected Alternative 1 (Notify user to race for stock):** Recreates a mini-stampede on every cancellation and leaves users frustrated when someone else grabs the released ticket first.
- **Rejected Alternative 2 (Reserve indefinitely without TTL):** Abandoned promotions would permanently lock inventory.

### Decision C: Postgres `dead_letters` Table + Kafka `dlq.*` Topic
- **Chosen:** Persist to `dead_letters` in Postgres *and* publish to `dlq.<original_topic>`.
- **Rejected Alternative (Kafka `dlq.*` topic only):** Querying, filtering, and replaying individual poisoned messages by ID in an admin UI is awkward against raw Kafka partitions.

---

## 3. Failure Modes & System Behavior

1. **Catastrophic Redis Restart (`FLUSHALL`):**
   - *Behavior:* Stock keys and active holds vanish. `reconcile_all()` recomputes `expected_available` from Postgres `confirmed` + `pending_payment` orders, restores `stock:{tier_id}`, and `check_invariant.py` passes.
2. **Waitlist Entry Too Large for Released Stock:**
   - *Behavior:* If 1 ticket is released and the head of the queue wants 3, `WaitlistPromoter` leaves the head entry `WAITING` and promotes the next fitting 1-ticket entry so stock does not sit idle.
3. **Duplicate Notification Event Delivery:**
   - *Behavior:* `NotificationConsumer` checks `(event_id, "notification_consumer")` in `processed_events` inside the same DB transaction as the `Notification` insert, preventing duplicate notifications.
