# Stage S6 Walkthrough: Scheduler, Crowd Simulator & Vanilla Frontend

## 1. What Was Built
Stage S6 brings the system to life visually and operationally:

1. **Event Lifecycle Scheduler (`workers/scheduler.py`) & Worker Launcher (`workers/launcher.py`):**
   - Uses conditional SQL updates (`UPDATE events SET status = ... WHERE status = expected`) so multiple scheduler instances never double-transition.
   - `launcher.py` spawns and supervises the processes listed in `WORKERS`.
2. **UI-Supporting Endpoints (`app/routers/orders.py`, `app/routers/events.py`):**
   - `GET /orders`: Returns the authenticated customer's orders newest-first.
   - `GET /organizer/events/{id}/stats`: Returns `{sold, held, available, revenue_cents}` for organizers.
3. **Crowd Simulator (`workers/crowd_simulator.py`, `app/routers/admin.py`):**
   - `POST /admin/simulations`, `GET /admin/simulations/{id}`, `DELETE /admin/simulations/{id}`.
   - Drives concurrent bot users through waiting room -> atomic hold -> checkout/abandon -> saga settlement while tracking `oversold` (must remain `0`).
4. **Vanilla HTML / CSS / ES Module Frontend (`frontend/`):**
   - `index.html`, `login.html`, `event.html`, `orders.html`, `organizer.html`, `admin.html`, `simulator.html`.
   - Zero framework, zero bundler, zero npm dependencies. Hand-drawn inline SVG sparklines (`js/charts.js`), visibility-aware polling (`js/ui.js`), `crypto.randomUUID()` idempotency keys (`js/api.js`), and safe DOM `textContent` rendering throughout.

---

## 2. Design Decisions & Rejected Alternatives

### Decision A: Vanilla ES Modules vs. React/Vite Build Pipeline
- **Chosen:** Static HTML + CSS + ES modules served directly by Nginx at `/`.
- **Rejected Alternative 1 (React/Next.js):** Adds Node build tooling, `node_modules` bloat, and slows down Docker builds on the 2-OCPU Oracle Always Free VM.
- **Rejected Alternative 2 (Server-side Jinja2 templates):** Couples frontend rendering to API containers and makes live 1–2s dashboard polling noisier.

### Decision B: Server-Driven Crowd Simulator vs. Browser-Driven Loop
- **Chosen:** `POST /admin/simulations` executes bot threads on the backend and `simulator.html` polls `GET /admin/simulations/{id}` every 1 second.
- **Rejected Alternative (500 `fetch()` calls from browser JS):** Browsers cap concurrent HTTP/1.1 connections per origin (~6), throttling the stampede and freezing the tab.

### Decision C: Conditional `UPDATE ... WHERE` in `EventScheduler`
- **Chosen:** Rely on database row-level atomicity via conditional `WHERE status = expected`.
- **Rejected Alternative (Read-then-write in Python):** Two scheduler workers could both read `SCHEDULED`, both emit transitions, or overwrite a manual `PAUSED` transition.

---

## 3. Failure Modes & System Behavior

1. **Multiple `EventScheduler` Replicas Running Simultaneously:**
   - *Behavior:* Only the first `UPDATE ... WHERE status = 'scheduled'` matches; the second gets `rowcount == 0` and exits cleanly.
2. **User Closes or Switches Browser Tab During Live Event / Simulator:**
   - *Behavior:* `pollWithVisibility` checks `document.visibilityState` and skips polling while hidden, preventing wasted API load.
3. **Simulator Stopped Mid-Run (`DELETE /admin/simulations/{id}`):**
   - *Behavior:* Sets `stop_requested = True`, halts remaining bots cleanly, and removes synthetic bot users that have no orders.
