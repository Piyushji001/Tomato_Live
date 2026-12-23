# Tomato Live - order dispatch & live tracking

A backend (plus a web app to drive it) for a food-delivery city doing **50,000 orders/day**. When an order is ready, the nearest free rider is
offered it within seconds, nobody can double-book an order or overload a rider, and customers watch the rider
move live with an updating ETA.

**Live demo:** https://tomato.piyushsharma.engineer · **API docs:** https://tomato.piyushsharma.engineer/docs · **Design:** [`ARCHITECTURE.md`](ARCHITECTURE.md)

**Contents:** [Try it](#try-it-in-two-minutes) · [Test logins](#test-logins) · [Feature status](#feature-status) ·
[How it works](#how-it-works) · [API](#api-contract) · [Setup](#run-locally) · [Tests](#tests) · [Deploy](#deploy) ·
[AI usage log](#ai-usage-log)

## Try it in two minutes

1. Open the live demo and click **Create demo city** (riders, restaurants and customers, all through the public API).
2. Sign in to **Ops dashboard** with the demo admin below and press **Start** on *City autopilot*: customers order,
   restaurants cook, riders drive.
3. Watch *Dispatch safety* stay at 0 double assignments, and click any order in the *Live dispatch feed* to see which
   riders were asked, in what order, and why.
4. Open an order's page to follow the rider on the map with a live ETA, and ask the support chat "Where is my order?".

Prefer the API? `POST /api/eval/actors` returns ready-to-use tokens; everything is documented at `/docs`.

## Test logins

Created at startup when `SEED_DEMO_ACCOUNTS=true` (on for the live demo and `docker compose`). Password for all four:
**`tomato-demo-123`**

| Role | Email | Start here |
|---|---|---|
| Customer | `customer@demo.tomato` | `/login`, then order from *Demo Kitchen* |
| Restaurant | `restaurant@demo.tomato` | `/login`, then accept the order and mark it ready |
| Rider | `rider@demo.tomato` | `/login`, press *Go online*, or switch on the autopilot |
| Admin (ops) | `admin@demo.tomato` | `/login`, then the ops dashboard |

All four are in Pune, away from the demo cities, so they always find each other. You can stay signed in as several of them in
one browser. New accounts: `/login` or `POST /api/auth/register`.

## Feature status

| Requirement | Status | Where | Proven by |
|---|---|---|---|
| M1 Auth, roles, validation, one error format | Done | `app/security.py`, `app/auth/`, `app/errors.py` | `test_auth_validation.py`, `test_errors.py` |
| M2 State machine, idempotent order creation | Done | `app/orders/` | `test_state_machine.py`, `test_orders.py` |
| M3 Rider locations (Redis GEO), offline after 60 s | Done | `app/riders/` | `test_locations.py` |
| M4 Dispatch: nearest rider, 30 s offers, race-safe | Done | `app/dispatch/` | `test_dispatch.py`, `test_dispatch_races.py` |
| M5 Live tracking (SSE) with updating ETA | Done | `app/tracking/` | `test_tracking.py`, `test_eta.py` |
| M6 Signed, replay-safe payment webhook | Done | `app/payments/` | `test_signature.py`, `test_payments.py` |
| M7 AI support and delay reasons for ops | Done; LLM path tested against simulated provider responses | `app/support/`, `app/ops/` | `test_support_agent.py`, `test_support.py`, `test_ops.py` |
| G1 Dispatch race tests | Done | `tests/integration/test_dispatch_races.py` | runs in CI |
| G2 Simulator: 200 orders, 100 moving riders | Done | `scripts/simulate.py` | exits non-zero on any violation |
| Bonus: batching, surge-aware assignment, rate limiting | Done | `app/dispatch/`, `app/ratelimit.py` | `test_dispatch_ranking.py`, `test_rate_limit.py` |
| Extra: web app, dispatch explainer, Prometheus metrics | Done | `frontend/`, `app/ops/`, `app/metrics.py` | `npm run check`, `test_observability.py` |

Known limits: ETA uses straight-line distance with a road factor (no routing engine), refunds are recorded but not
executed, and payments use a mock provider.

## How it works

An order becomes READY in Postgres and a job goes onto a Redis Stream. The dispatch worker picks the nearest online rider
with a free slot and offers them the order for 30 seconds; no answer moves it to the next rider. Accepting is one locked,
conditional transaction, so two riders can never win the same order. Rider pings go to Redis only and are pushed to the
customer over Server-Sent Events with a fresh ETA.

**Stack:** Python 3.12, FastAPI, PostgreSQL 16 (source of truth), Redis 7 (GEO, Streams, Pub/Sub); React 19, TypeScript,
Vite, Tailwind CSS and Leaflet for the web app. One container serves all of it.

| Module | Path | Brief item |
|---|---|---|
| Auth, roles, errors | `app/security.py`, `app/auth/`, `app/errors.py` | M1 |
| Orders + state machine + idempotency | `app/orders/` | M2 |
| Rider location store + offline detection | `app/riders/`, `app/dispatch/worker.py` | M3 |
| Dispatch (queue, offers, timeouts, batching, surge) | `app/dispatch/` | M4, bonus |
| Live tracking (SSE) + ETA | `app/tracking/` | M5 |
| Payments webhook + mock provider | `app/payments/` | M6 |
| AI support + delay classification | `app/support/`, `app/ops/` | M7 |
| Test hooks | `app/eval/` | eval |
| Rate limiting | `app/ratelimit.py` | bonus |
| Restaurant catalogue | `app/restaurants/` | web app |
| Metrics | `app/metrics.py` | observability |
| Web app | `frontend/` (built into `frontend/dist`, served at `/`) | optional frontend |

Diagrams, data model, trade-offs and failure modes: [`ARCHITECTURE.md`](ARCHITECTURE.md). Web app: [`frontend/README.md`](frontend/README.md).

## API contract

All requests/responses are JSON. Auth: `Authorization: Bearer <JWT>`.
Every error has one shape: `{"error": {"code": "INVALID_TRANSITION", "message": "...", "details": {...}, "request_id": "..."}}`.

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/api/auth/register` | anyone | role `customer` / `restaurant` / `rider` |
| POST | `/api/auth/login` | anyone | admin is bootstrapped from `ADMIN_EMAIL`/`ADMIN_PASSWORD` |
| POST | `/api/orders` | customer | **`Idempotency-Key` header required**. Same key + same body returns the same order (`Idempotent-Replayed: true`) |
| GET | `/api/orders/{id}` | owner / restaurant / assigned rider / admin | includes `rider`, `eta`, `delay`, `timeline` |
| POST | `/api/orders/{id}/status` | depends on transition | body `{"status": "ACCEPTED", "reason": "..."}` |
| GET | `/api/orders/{id}/track` | same as GET order | **Server-Sent Events** stream (see below) |
| GET | `/api/orders` | any role | the caller's orders (`?status=&limit=&offset=`) |
| GET | `/api/orders/{id}/eta` | same as GET order | polling fallback |
| POST | `/api/riders/{id}/location` | that rider | `{"lat", "lng", "speed?", "heading?", "timestamp?"}` |
| GET | `/api/riders/{id}/offers` | that rider | `{"offers": [{"offer_id", "order_id", ...}]}` |
| POST | `/api/riders/{id}/offers/{offerId}/accept` | that rider | 409 `OFFER_EXPIRED` after 30s |
| POST | `/api/riders/{id}/offers/{offerId}/reject` | that rider | moves the order to the next rider |
| GET | `/api/riders/{id}` | that rider / admin | online status, position, capacity, slots used, active orders |
| POST | `/api/payments/webhook` | payment provider | `X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>` |
| POST | `/api/payments/mock/checkout` | customer | in-process mock provider that signs + delivers a webhook; 409 for cancelled or already paid orders |
| POST | `/api/support/ask` | customer / admin | `{"order_id", "question"}` -> grounded answer + tool trace |
| GET | `/api/ops/delays` | admin | delay reasons classified for ops |
| GET | `/api/ops/invariants` | admin | proves no double assignment / no over-capacity |
| GET | `/api/ops/surge?lat&lng` | admin | demand/supply around a point |
| GET | `/api/ops/stats`, `/api/ops/riders/online` | admin | counts, dispatch latency, online riders |
| GET | `/api/ops/orders/{id}/dispatch` | admin | **dispatch explainer**: every offer for the order, the ranking at decision time, timeouts, who accepted |
| GET | `/api/ops/dispatches` | admin | live feed of recent offers and their outcome |
| GET | `/api/ops/config` | admin | live dispatch / batching / surge / rate-limit settings |
| GET | `/api/restaurants`, `/api/restaurants/{id}` | any role | restaurants nearest first, with menus |
| PUT | `/api/restaurants/{id}/menu` | that restaurant / admin | replace the menu (`{"items": [{"id?", "name", "price"}]}`) |
| GET | `/metrics` | Prometheus | request rate/latency per route, dispatch latency histogram, offer outcomes, pings, SSE connections, orders by status |
| POST | `/api/eval/actors` | test hook | needs `EVAL_ENABLED=true` |
| GET | `/api/eval/invariants` | test hook | needs `EVAL_ENABLED=true` |

### Order lifecycle

```
PLACED --(restaurant, only after payment.succeeded)--> ACCEPTED --(restaurant)--> READY --(assigned rider)--> PICKED_UP --(assigned rider)--> DELIVERED
PLACED  -> CANCELLED : customer, restaurant, admin
ACCEPTED-> CANCELLED : restaurant, admin
READY   -> CANCELLED : admin (pending offer cancelled, rider slot released)
PICKED_UP/DELIVERED  : cannot be cancelled
```
Any other move returns `409 INVALID_TRANSITION` with `details.allowed_next`. Accepting an unpaid order returns
`409 PAYMENT_REQUIRED`. Cancelling a paid order marks `payment_status = REFUND_REQUIRED`.

### Live tracking (SSE)

```
GET /api/orders/{id}/track
Authorization: Bearer <customer token>        # or ?token=<jwt> for browser EventSource
```
Events are **unnamed** (default SSE `message` events), so any client receives all of them, including
`EventSource.onmessage`. The kind is in the JSON `type` field: `snapshot` (sent first), `status` (every order
change) and `location` (every rider ping, ~5s, with a recomputed ETA).
```
retry: 3000

id: 1
data: {"type":"snapshot","order_id":"...","status":"READY","rider":null,"location":null,"eta":{"seconds":1260,"stage":"finding_rider",...}}

id: 2
data: {"type":"status","event":"RIDER_ASSIGNED","status":"READY","rider":{"id":"...","lat":12.97,"lng":77.59,"online":true},"location":{"lat":12.97,"lng":77.59},"eta":{...}}

id: 3
data: {"type":"location","status":"PICKED_UP","location":{"lat":12.971,"lng":77.598},"eta":{"seconds":412,"minutes":6.9,"at":"...","stage":"to_customer","distance_km":1.9},...}
```
The stream closes after the `DELIVERED` / `CANCELLED` status event. A `: keep-alive` comment is sent every 15s.
`GET /api/orders/{id}/eta` returns the same view for clients that prefer polling.

```js
const es = new EventSource(`${BASE}/api/orders/${id}/track?token=${jwt}`);
es.onmessage = (e) => { const ev = JSON.parse(e.data); console.log(ev.type, ev.location, ev.eta.minutes); };
```

### Payment webhook

| Request | Response |
|---|---|
| Valid signature, new event id | `200 {"outcome": "applied", "payment_status": "PAID"}` |
| Bad / forged signature, wrong secret | `401 SIGNATURE_INVALID` |
| `t` older (or newer) than 5 minutes: replay of an old capture | `401 SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE` |
| Byte-identical resend (same `t` and `v1`): replay of a fresh capture | `409 WEBHOOK_REPLAYED` |
| Provider re-delivery of the same event id with a new `t` | `200 {"duplicate": true}`, not applied twice |
| Missing / malformed `X-Signature` | `400 SIGNATURE_MISSING` / `400 SIGNATURE_MALFORMED` |
| `amount` does not match the order total (major or minor units accepted) | `422 PAYMENT_AMOUNT_MISMATCH`, order stays unpaid |

Mock provider: `POST /api/payments/mock/checkout {"order_id"}` (in-process) or
`python scripts/mock_payment.py --base-url URL --order-id ID [--repeat N] [--replay]`.

### AI support

`POST /api/support/ask {"order_id": "...", "question": "where is my order?"}` (`message`/`query` also accepted; if
`order_id` is omitted, the customer's latest active order is used). The answer comes back with the facts it was
built from, the tool calls made, the delay classification and the guardrail result. `GET /api/orders/{id}` also
carries the same `delay` object (`code`, `is_late`, `minutes_late`, `evidence`), and `GET /api/ops/delays`
aggregates delay reasons for ops.

---

## Observability

* **`/metrics`** (Prometheus text format): `tomato_http_requests_total` / `tomato_http_request_duration_seconds`
  per route template, `tomato_ready_to_assigned_seconds` (dispatch latency histogram),
  `tomato_offer_outcomes_total{outcome}`, `tomato_dispatch_attempts_total{outcome}`, `tomato_rider_pings_total`,
  `tomato_payment_webhooks_total{outcome}`, `tomato_sse_connections`, plus gauges computed at scrape time
  (`tomato_orders{status}`, `tomato_riders_online`, `tomato_orders_waiting_for_rider`, `tomato_offers_pending`).
  Set `METRICS_TOKEN` to require a bearer token.
* **Request ids:** every response carries `X-Request-ID` (reused from the request if sent). It also appears in
  every error body and every log line.
* **Client IP behind a proxy:** rate limiting uses the address uvicorn resolves from `X-Forwarded-For` only for
  proxies listed in `FORWARDED_ALLOW_IPS` (set it to your reverse proxy's IP/CIDR in production).
* **Rate-limit headers:** `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` on every rate-limited
  response, and `Retry-After` on 429s.

## Run locally

**No API keys or accounts needed.** Everything works out of the box, including AI support (see below).

**With Docker (one command):**
```bash
docker compose up --build
```
Open http://localhost:8000 for the web app and http://localhost:8000/docs for the API. The [test logins](#test-logins)
already exist.

**Without Docker for the app** (Python 3.12+, Node 22+; Docker only for the databases):
```bash
docker compose up -d postgres redis
cp .env.example .env                          # Windows: copy .env.example .env
python -m venv .venv
. .venv/bin/activate                          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cd frontend && npm ci && npm run build && cd ..   # the web app; skip it if you only need the API
uvicorn app.main:app --env-file .env
```
Database migrations run by themselves at startup. For hot reload on the web app: `cd frontend && npm run dev`, then
http://localhost:5173.

**AI support without a key:** `POST /api/support/ask` always works. With no key, a wrong key, an exhausted quota or a
provider that is down, it answers from the same order data through the built-in rules engine (`"provider": "rules"` in the
response) and never returns an error for that reason. To use an LLM, put `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY` plus
`OPENAI_BASE_URL` for any OpenAI-compatible service, in `.env` and restart.

Code quality: `make lint` (ruff) and `cd frontend && npm run check` (tsc + eslint + prettier + unit tests). CI runs both.

## Tests

414 backend tests: pure unit tests (state machine, signatures, ETA, ranking/batching, delay classifier, LLM tool loop and
guardrail, error envelope) and integration tests that boot a real server against real Postgres + Redis.

```bash
make test          # unit + integration (boots a real server against real Postgres + Redis)
make test-unit     # pure unit tests, no services needed
```
Integration tests use `TEST_DATABASE_URL` (default `postgresql://postgres@127.0.0.1:5432/tomato_test`) and
`TEST_REDIS_URL` (default `redis://127.0.0.1:6379/15`). The test DB schema is dropped and recreated each run.
With the Compose databases:
```bash
docker compose exec postgres createdb -U tomato tomato_test
TEST_DATABASE_URL=postgresql://tomato:tomato@127.0.0.1:5432/tomato_test make test
```
`tests/integration/test_dispatch_races.py` is the dispatch-race suite (G1): 20 concurrent accepts of one offer,
30 riders x 80 orders with duplicate/stolen accepts, accept racing expiry, admin cancel racing accept, and capacity
under simultaneous READY orders. Every run ends with the SQL invariant check.

Latest evaluator-style run (`simulate.py --riders 100 --orders 300 --duration-seconds 120`): 300 orders, 297 paid
and delivered, 3 cancelled; **0 double assignments, 0 capacity violations, invariants OK**, 0 5xx, 0 429.
READY -> first offer p50 0.01s; READY -> assigned p50 0.71s (the p95 is the deliberately ignored offers
timing out after 30s and moving to the next rider).

## Simulator (G2)

```bash
python scripts/simulate.py --base-url http://localhost:8000 --riders 100 --orders 200
python scripts/simulate.py --base-url https://tomato.piyushsharma.engineer --riders 100 --orders 300 --duration-seconds 120   # evaluator scenario
python scripts/race_check.py --base-url http://localhost:8000
```
The simulator creates actors through `/api/eval/actors`, moves 100 riders (pinging every 5s), places orders with
idempotency keys, pays via signed webhooks, walks every order through the state machine, keeps SSE trackers open,
and finally checks a client-side ledger **and** `/api/eval/invariants`. It exits non-zero on any double assignment
or capacity violation.

## Deploy

The evaluators need: a public URL, `EVAL_ENABLED=true`, `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`.

Set `SEED_DEMO_ACCOUNTS=true` as well if the test logins above should work.

**Any Docker host (VPS):** `docker compose up -d --build` runs the app, Postgres and Redis on one machine. Put a reverse
proxy with HTTPS in front of port 8000, and set `JWT_SECRET` in a `.env` file next to `docker-compose.yml`.

**Railway:** New project -> Deploy from GitHub repo (uses the `Dockerfile`) -> add **PostgreSQL** and
**Redis** plugins -> on the service set `DATABASE_URL=${{Postgres.DATABASE_URL}}`, `REDIS_URL=${{Redis.REDIS_URL}}`,
`EVAL_ENABLED=true`, `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`, `JWT_SECRET=<long random>`,
`ADMIN_EMAIL`, `ADMIN_PASSWORD` -> Settings -> Networking -> Generate domain.
Always set `JWT_SECRET`: without it the container (which runs with `APP_ENV=production`) generates a random secret
on every boot, so tokens stop working after a restart.

**Render:** New -> Blueprint -> pick the repo (uses `render.yaml`: web service + Postgres + Key Value).
Use a paid instance for the evaluation window: free instances sleep and the first request takes ~1 min.

All settings are documented in [`.env.example`](.env.example).

## AI usage log

The brief allows any AI tool. This is an honest record of how one was used.

**Tool:** Claude (Anthropic; Opus 5.5 and 5.6) running as a coding agent. Claude wrote most of the code, tests and docs in
this repository under my direction. I chose the stack and scope, and I am responsible for every line of it.

| Date | What the AI was asked to do | Outcome |
|---|---|---|
| 21 Dec | Backend from the brief, Python + FastAPI (my choice). Schema and shared contracts first, then orders/payments, dispatch, tracking/support and simulator/deployment in parallel | M1-M7, G1, G2 and the bonus features, with tests against real Postgres and Redis |
| 21 Dec | Independent review of the backend by a separate AI session | Found and fixed the problems listed below |
| 21-22 Dec | A web app in the same repo, making the bonus features visible | Customer, restaurant, rider and ops screens; dispatch explainer; metrics |
| 22 Dec | Review of the web app, real sign-up and login, submission checklist | Accessibility and safety fixes, test logins, `ARCHITECTURE.md` |

**Mistakes the AI made that review and testing caught**

* The nearest-rider search stopped at the 50 nearest riders *before* checking who was free, so free riders further out
  were never asked. Fixed with a widening search and a test with 60 riders.
* A byte-identical payment webhook was acknowledged with `200`. It is now rejected with `409 WEBHOOK_REPLAYED`.
* The web app offered to take payment for a cancelled order. Fixed in the UI and in the API.
* Rate limiting trusted a client-supplied `X-Forwarded-For` header.
* An edit broke the Dockerfile's start command. Fixed, and a test now guards it.
