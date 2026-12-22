# Architecture

How Tomato Live works and why it is built this way. Setup, test logins and the API reference are in
[`README.md`](README.md).

**Contents:** [Overview](#1-overview) · [Life of an order](#2-life-of-an-order) · [Data model](#3-data-model) ·
[No double assignment](#4-no-double-assignment-no-overloaded-rider) · [Late accepts](#5-offer-timeouts-and-late-accepts) ·
[Location writes](#6-location-writes-at-scale) · [Orders](#7-order-state-machine-and-idempotency) · [Payments](#8-payments) ·
[Tracking](#9-live-tracking-and-eta) · [AI support](#10-ai-support) · [Bonus features](#11-batching-surge-and-rate-limiting) ·
[Observability](#12-observability-and-the-dispatch-explainer) · [Failure modes](#13-failure-modes) ·
[Trade-offs](#14-trade-offs) · [Next steps](#15-what-i-would-do-next) · [Code tour](#16-code-tour)

## 1. Overview

```mermaid
flowchart LR
  C[Customer app] -- REST --> API
  R[Restaurant app] -- REST --> API
  RD[Rider app] -- "POST location every 5s" --> API
  PSP[Payment provider] -- "signed webhook" --> API
  subgraph API[FastAPI process]
    O[orders + state machine]
    P[payments webhook]
    L[location ingestion]
    T[SSE gateway / TrackingHub]
    S[AI support agent]
    W[dispatch worker - async tasks]
  end
  O -- "XADD dispatch:jobs" --> RS[(Redis Stream)]
  RS -- XREADGROUP --> W
  L -- "Lua: GEOADD + ZADD lastseen" --> RG[(Redis GEO / ZSET)]
  W -- "GEOSEARCH nearest" --> RG
  W -- "FOR UPDATE + conditional UPDATE" --> PG[(PostgreSQL)]
  O --> PG
  P --> PG
  L -- "PUBLISH track:order" --> PS[(Redis Pub/Sub)]
  O -- "PUBLISH status" --> PS
  PS -- "PSUBSCRIBE track:*" --> T
  T -- "text/event-stream" --> C
  S -- "tool calls" --> PG
```

* **Postgres is the source of truth** for orders, offers and rider capacity. Every safety guarantee (no double
  assignment, no over-capacity, legal transitions only, idempotent create, idempotent webhooks) is enforced by
  Postgres: row locks, conditional `UPDATE ... WHERE`, unique indexes and CHECK constraints.
* **Redis holds hot, rebuildable state**: rider positions (GEO), last-seen times (ZSET), the dispatch queue
  (Stream), offer deadlines (ZSET), and live tracking fan-out (Pub/Sub). If Redis is wiped, riders re-appear on
  their next 5-second ping and the reconciliation sweeper re-enqueues every READY order from Postgres.
* **HTTP handlers never dispatch.** Marking an order READY commits to Postgres and `XADD`s a job; the async
  dispatch worker (`app/dispatch/worker.py`) does the matching.

**Load this is sized for:** 50,000 orders/day is ~0.6 orders/s on average and maybe 5/s at the dinner peak. If
~5,000 riders are online and ping every 5s, that is **~1,000 location writes/s**, which is why pings never touch
Postgres.

## 2. Life of an order

```mermaid
sequenceDiagram
  autonumber
  participant C as Customer
  participant A as API
  participant P as Payment provider
  participant K as Restaurant
  participant W as Dispatch worker
  participant R1 as Nearest rider
  participant R2 as Next rider
  C->>A: POST /api/orders + Idempotency-Key
  A-->>C: 201 PLACED
  P->>A: signed webhook payment.succeeded
  K->>A: ACCEPTED (409 if unpaid), then READY
  A->>W: job on the Redis Stream (after commit)
  W->>R1: offer, valid for 30 s
  Note over R1,W: no answer: the offer expires and the slot is released
  W->>R2: offer to the next-nearest rider
  R2->>A: accept (locked, conditional UPDATE)
  A-->>C: SSE status RIDER_ASSIGNED
  loop every 5 s
    R2->>A: POST location
    A-->>C: SSE location + new ETA
  end
  R2->>A: PICKED_UP, then DELIVERED
  A-->>C: SSE status DELIVERED, stream closes
```

## 3. Data model

PostgreSQL ([`migrations/`](migrations)) holds everything that must never be lost or wrong:

```mermaid
erDiagram
  users ||--o| riders : "role = rider"
  users ||--o{ orders : "places / cooks"
  riders ||--o{ orders : delivers
  orders ||--o{ dispatch_offers : "is offered through"
  riders ||--o{ dispatch_offers : receives
  orders ||--o{ order_events : "audit trail"
  orders ||--|| idempotency_keys : "created with"
  orders ||--o{ webhook_events : "paid by"
  users {
    uuid id PK
    text role
    text email UK
    jsonb menu
  }
  riders {
    uuid id PK
    int capacity
    int slots_used "CHECK between 0 and capacity"
  }
  orders {
    uuid id PK
    uuid customer_id FK
    uuid restaurant_id FK
    uuid rider_id FK
    text status
    text payment_status
    numeric total
    timestamptz next_dispatch_at
  }
  dispatch_offers {
    uuid id PK
    uuid order_id FK "one PENDING and one ACCEPTED per order"
    uuid rider_id FK
    text status
    timestamptz expires_at
  }
  order_events {
    bigint id PK
    uuid order_id FK
    text type
    jsonb data
  }
  idempotency_keys {
    uuid customer_id PK
    text key PK
    text request_hash
    uuid order_id FK
  }
  webhook_events {
    text event_id PK
    text signature
    text outcome
  }
```

Redis holds hot state that can be rebuilt from Postgres or the next ping (all key names: `app/redis_client.py`):

| Key | Type | Purpose |
|---|---|---|
| `riders:geo` | GEO | Online riders by position; the nearest-rider search reads this |
| `riders:lastseen` | ZSET | Last ping time per rider; older than 60 s = offline |
| `rider:{id}:loc` | HASH | Latest position, speed, heading |
| `rider:{id}:orders` | SET | Orders a rider is carrying, so a ping fans out without SQL |
| `order:{id}:track` | HASH | What is needed to recompute an ETA without SQL |
| `dispatch:jobs` | STREAM | Dispatch queue, read by one consumer group |
| `dispatch:offer_timeouts` | ZSET | Offer deadlines |
| `track:{order_id}` | Pub/Sub | Live tracking events |

## 4. No double assignment, no overloaded rider

Three independent layers. Any one of them alone is enough; together they are defence in depth.

1. **One rider is asked at a time.** The partial unique index
   `dispatch_offers_one_pending_per_order ON dispatch_offers(order_id) WHERE status='PENDING'`
   means the database cannot hold two live offers for the same order.
2. **Accept is a locked, conditional transaction** (`app/dispatch/service.py`, `accept_offer`):
   ```sql
   SELECT ... FROM orders WHERE id = $order FOR UPDATE;          -- serialise everything for this order
   SELECT ... FROM dispatch_offers WHERE id = $offer FOR UPDATE;
   -- must still be PENDING and not past expires_at (clock_timestamp())
   UPDATE dispatch_offers SET status='ACCEPTED' WHERE id=$offer AND status='PENDING';
   UPDATE orders SET rider_id=$rider WHERE id=$order AND status='READY' AND rider_id IS NULL;   -- must hit 1 row
   ```
   Two concurrent accepts for the same order queue on the `FOR UPDATE` row lock. The second one wakes up,
   re-reads the row, sees the offer is no longer `PENDING` (or `rider_id` is set) and gets `409`.
3. **The database refuses a second winner anyway**: `dispatch_offers_one_accepted_per_order` (unique index on
   `order_id WHERE status='ACCEPTED'`).

Capacity works the same way. `riders.slots_used` counts pending offers plus active orders. A slot is taken with
`UPDATE riders SET slots_used = slots_used + 1 WHERE id=$1 AND slots_used < capacity` (`app/dispatch/slots.py`),
which is atomic. On top of that, `CHECK (slots_used <= capacity)` means Postgres throws rather than store an
over-capacity rider. The slot is reserved when the **offer** is created, not on accept, so a rider can never be
offered more than they can carry.

Parallel dispatchers: each dispatch transaction starts with `SELECT ... FROM orders WHERE id=$1 FOR UPDATE SKIP LOCKED`,
so two workers never work on the same order. Duplicate queue messages are harmless because dispatch is idempotent:
it does nothing if the order already has a pending offer or a rider.

Deadlocks: every multi-table transaction locks rows in the same order, **orders -> dispatch_offers -> riders**,
so a cycle cannot form. `db.with_retry` retries on a deadlock anyway, as a safety net.

Proof: `GET /api/ops/invariants` (or `/api/eval/invariants`) runs the checks straight in SQL: multiple accepted
offers, rider mismatch, over capacity, and slot bookkeeping drift.
`tests/integration/test_dispatch_races.py` attacks them concurrently (G1).

## 5. Offer timeouts and late accepts

* When the offer is created we store `expires_at = clock_timestamp() + 30s` in Postgres and put the offer id in
  the Redis ZSET `dispatch:offer_timeouts` (score = deadline).
* The worker polls that ZSET every 250ms. The process whose `ZREM` succeeds owns the expiry, so there is exactly
  one expirer even with many workers. It runs `expire_offer`: lock the order, then
  `UPDATE dispatch_offers SET status='EXPIRED' WHERE id=$1 AND status='PENDING' AND expires_at <= clock_timestamp()`,
  release the rider's slot, and re-enqueue the order. The next-nearest rider is offered it, and the timed-out
  rider is excluded for 2 minutes.
* **The late accept loses deterministically**, whatever the timing:
  * if the expiry already ran, the offer is `EXPIRED`, so the accept gets `409 OFFER_EXPIRED`;
  * if the expiry has not run yet (worker lag), `accept_offer` itself checks `expires_at <= clock_timestamp()`
    under the row lock, expires the offer on the spot, re-enqueues the order and returns `409 OFFER_EXPIRED`;
  * if both happen at the same instant, they serialise on the order's `FOR UPDATE` lock and exactly one wins.
* Backstops: a DB sweep expires any `PENDING` offer past its deadline every 5s, in case Redis lost the ZSET. If a
  rider goes offline (silent for 60s), their pending offers are expired immediately.

## 6. Location writes at scale

* `POST /api/riders/{id}/location` writes with **one atomic Lua script** in Redis (`app/riders/location.py`):
  stale-check -> `GEOADD riders:geo` -> `ZADD riders:lastseen` -> `HSET rider:{id}:loc` -> `SADD riders:dirty`
  -> return the rider's active order ids. The write is one Redis round trip with O(log N) work; the request also
  bumps its rate-limit counter (one pipelined round trip), and the JWT is checked in memory. **No SQL per ping.**
* Nearest-rider search is `GEOSEARCH riders:geo FROMLONLAT ... BYRADIUS 5 km ASC COUNT 50`: a geohash-indexed
  sorted set, so cost depends on riders in the area, not riders in the city. If the 50 nearest are all full or
  were already asked, the search widens (`COUNT 500`, then the whole radius) before giving up, so free riders
  further out are never starved (`app/dispatch/candidates.py`).
* Offline detection is a ZSET range on `riders:lastseen` (score = last ping time). An atomic Lua script removes
  riders older than 60s from both the GEO set and the ZSET. Offline riders are simply not in the GEO set, so they
  can never be found by dispatch.
* Durability: every ~10s the worker flushes `riders:dirty` to Postgres in one batched `executemany` (last known
  position for analytics/recovery). That is 1 SQL batch per 10s instead of 1,000 writes/s.
* Fan-out: the ping publishes one `location` event per active order (at most `capacity` of them) on
  `track:{order_id}`. ETA is computed from a cached Redis hash (`order:{id}:track`), not from Postgres.
* Out-of-order pings (mobile networks reorder them) never move the rider backwards: the script compares client
  timestamps. A stale ping still refreshes liveness (`ZADD XX`), because the phone is clearly alive.

## 7. Order state machine and idempotency

* Pure transition table in `app/orders/state_machine.py`: who may make each move and which moves are legal.
  The service applies it under `SELECT ... FOR UPDATE`, so two concurrent status changes cannot both succeed.
* Error order: not found `404` -> not your order `403` -> illegal move `409 INVALID_TRANSITION` -> role not allowed
  for this move `403` -> guards (`409 PAYMENT_REQUIRED`, `409 RIDER_NOT_ASSIGNED`).
* `POST /api/orders` requires `Idempotency-Key`. In the same transaction that creates the order we
  `INSERT INTO idempotency_keys (customer_id, key, request_hash, order_id) ON CONFLICT DO NOTHING`. If a concurrent
  request with the same key is mid-flight, our insert **waits on the unique index** until the other transaction
  commits, then conflicts, and we return the order it created. Same key + different body returns `422
  IDEMPOTENCY_KEY_REUSED` (Stripe semantics). Keys are scoped per customer.
* The client never sets the total: the server computes it from line items (menu price lookup when a price is not sent).

## 8. Payments

* Signature: `HMAC_SHA256(secret, f"{t}." + raw_body)` compared with `hmac.compare_digest` (constant time) over the
  **raw bytes**, before JSON parsing. Forged signature -> `401`.
* Replay of an old captured request: `t` must be within 5 minutes of server time, otherwise `401
  SIGNATURE_TIMESTAMP_OUT_OF_TOLERANCE`. Since `t` is inside the HMAC, an attacker cannot refresh it.
* Replay of a fresh captured request (byte-identical, same `t` and `v1`, inside the window): the event id is
  already processed **and** the signature matches the stored one, so it gets `409 WEBHOOK_REPLAYED`.
* Legitimate provider re-delivery of the same event (same `id`, new `t`, new signature): `webhook_events.event_id`
  is a primary key inserted in the same transaction that marks the order paid, so it gets `200 {"duplicate": true}`
  and changes nothing. The 2xx tells the provider to stop retrying.
* Business rules: amount must match the order total (major or minor units). Payment for a cancelled order is
  recorded as `REFUND_REQUIRED`. The restaurant cannot accept (`PLACED -> ACCEPTED`) until `payment_status = PAID`.

## 9. Live tracking and ETA

* `GET /api/orders/{id}/track` is SSE: plain HTTP, works through proxies and load balancers, and browsers reconnect
  automatically. Tracking is one-way (server -> customer), so WebSockets add nothing here.
* Events are sent **unnamed** (default `message` events) and carry their kind in the JSON `type` field
  (`snapshot` / `status` / `location`). Any SSE client, including `EventSource.onmessage`, receives everything.
* Each process has **one** Redis Pub/Sub connection (`PSUBSCRIBE track:*`) and fans out to in-memory queues per SSE
  client (`app/tracking/hub.py`). Thousands of watchers do not mean thousands of Redis connections.
* On connect we subscribe first, then send a `snapshot` built from Postgres + Redis, so no event can be lost
  between the two. On reconnect the snapshot brings the client up to date.
* ETA (`app/tracking/eta.py`): straight-line distance x road factor 1.3 / 20 km/h city speed, plus kitchen prep
  remaining, handover and drop-off allowances, all per stage (preparing -> finding rider -> rider to restaurant ->
  to customer). It is recomputed on every ping and every status change, so it moves as the rider moves.

## 10. AI support

* `POST /api/support/ask` -> the LLM gets **tools only** (order status, rider location, ETA, timeline, delay
  classifier), all scoped to the one order the caller is authorised for. It must finish through a `final_answer`
  tool that states which status it is citing.
* **Guardrail:** if the cited status differs from the real one, or the text claims a status the order is not in
  ("has been delivered" while it is `PICKED_UP`), the LLM answer is thrown away and the deterministic answer is
  returned. The same happens on timeout, HTTP error or missing API key, so the endpoint works with no key at all.
* Delay reasons for ops (`app/support/delay.py`) are **rules, not LLM**: deterministic, explainable, testable.
  Codes include `KITCHEN_PREP_DELAY`, `NO_RIDER_AVAILABLE`, `RIDERS_DECLINING_OFFERS`, `RIDER_OFFLINE`,
  `DELIVERY_IN_TRANSIT_DELAY`, each with numeric evidence. `GET /api/ops/delays` aggregates them.

## 11. Batching, surge and rate limiting

* **Batching:** when ranking riders, a rider who already carries an un-picked order from a restaurant within
  500 m, whose extra route for both drops is at most 2 km, gets a 1.5 km score bonus (doubled in surge). Capacity
  rules still apply. `orders.batched_with` records the pairing.
* **Surge-aware assignment:** waiting READY orders vs free riders around the pickup. When demand/supply >= 1.5 the
  search radius widens to 8 km and batching is favoured. Visible at `GET /api/ops/surge`.
* **Rate limiting:** Redis fixed window per JWT subject (or client IP when anonymous): 6,000/min for the API,
  1,200/min for pings, 600/min for `/api/auth`. These are generous so a load test is never throttled; the numbers
  are env-configurable. Returns `429` with `Retry-After`. Fails open if Redis is down.

## 12. Observability and the dispatch explainer

* `/metrics` (Prometheus): request rate and latency per **route template** (bounded label cardinality), a
  READY->assigned histogram, offer outcomes (accepted / rejected / expired), dispatch attempts (offered / no_rider),
  pings, webhook outcomes and open SSE streams. State gauges (orders by status, riders online, queue depth) are
  computed from Postgres/Redis at scrape time, so they stay correct with several replicas.
* Every `OFFERED` event stores the top of the ranking at decision time (rider, distance, score, batching), so
  `GET /api/ops/orders/{id}/dispatch` can explain *why* each rider was chosen and show the 30s hand-over from one
  rider to the next. The ops dashboard renders it as a timeline.
* Middleware is pure ASGI (request id, metrics, rate-limit headers), so it never buffers the SSE stream.

## 13. Failure modes

| What fails | What happens |
|---|---|
| Worker crashes mid-dispatch | Transaction rolls back. The un-ACKed stream message is reclaimed with `XAUTOCLAIM`, and the 1s reconciliation sweep re-enqueues READY orders with no pending offer. |
| Redis restarts / is wiped | Rider positions return on the next ping (5s). The dispatch queue and offer timers are rebuilt by the DB sweeps, and a 30s loop rebuilds each rider's active-order set and the ETA cache from Postgres. Postgres state is untouched. |
| Enqueue fails after commit | Logged. `next_dispatch_at` was set in the same transaction, so the sweeper picks the order up within ~3s. |
| Rider app goes silent | Removed from the GEO set after 60s. Pending offers expire immediately. Assigned orders keep their rider (ops sees `RIDER_OFFLINE`). |
| Two API replicas | Stateless. Locks are in Postgres and the stream consumer group gives each job to one worker. |
| Duplicate webhook | `event_id` primary key gives `200 duplicate`. |
| Client retries POST /orders | Same Idempotency-Key returns the same order. |

## 14. Trade-offs

| Decision | Why | What it costs |
|---|---|---|
| Raw SQL instead of an ORM | The concurrency guarantees are a few conditional `UPDATE`s; they should be readable line by line | More hand-written SQL |
| One rider is asked at a time, instead of broadcasting to several | Matches the brief ("moves to the next rider") and never makes riders race each other | An ignored offer costs up to 30 s |
| A batching rider can beat a slightly nearer free rider | Two orders on one route save a whole trip | Not strictly "nearest"; switch off with `BATCHING_ENABLED=false` |
| Dispatch worker inside the API process by default | One container is cheap to host and simple to deploy | API and worker share CPU until split with `python -m app.worker` |
| SSE instead of WebSocket | Tracking only flows server -> customer; SSE is plain HTTP and reconnects by itself | The browser API cannot send headers, so the token goes in the query string |
| ETA from straight-line distance x road factor | No external routing dependency; good enough within a few km | Ignores real roads and traffic |
| Delay reasons from rules, not an LLM | Ops needs stable, auditable categories | New reasons need code |
| JWTs in `localStorage` in the web app | One browser can act as customer, restaurant and rider at once for a demo | A public app should use short-lived tokens in `HttpOnly` cookies |

## 15. What I would do next

* Real road distances and ETAs from a routing engine (OSRM), then per-zone speeds learned from past deliveries.
* At 10x load: shard the GEO set by city zone, several API replicas behind a load balancer, separate worker processes,
  and rider pings over a persistent connection instead of one HTTP request each.
* A real payment provider with refunds: `REFUND_REQUIRED` is recorded today but nobody pays it back automatically.
* Push notifications for riders instead of polling for offers, and refresh tokens with revocation.

## 16. Code tour

1. `migrations/001_init.sql`: the data model and the constraints that make the guarantees (start here).
2. `app/main.py`: modules, lifespan (pool, migrations, Redis, tracking hub, dispatch worker).
3. `app/security.py`, `app/errors.py`, `app/ratelimit.py`: JWT + roles, the error envelope, 429s.
4. `app/orders/state_machine.py` -> `app/orders/service.py`: transitions under `FOR UPDATE`, idempotent create.
5. `app/payments/signature.py` -> `app/payments/service.py`: HMAC, tolerance window, replay, idempotency.
6. `app/riders/location.py`: the Lua ping script, offline detection, batched Postgres flush.
7. `app/dispatch/slots.py`, `app/dispatch/queue.py`: capacity bookkeeping, the stream and the timeout ZSET.
8. `app/dispatch/candidates.py` -> `app/dispatch/service.py`: nearest search, ranking/batching, offer/accept/expire.
9. `app/dispatch/worker.py`: the loops (consumer, timeouts, DB sweep, reconciliation, offline, flush, rebuild).
10. `app/tracking/eta.py` -> `publisher.py` -> `hub.py` -> `router.py`: ETA model, event contract, SSE fan-out.
11. `app/support/delay.py` -> `tools.py` -> `llm.py` -> `agent.py`: classifier, scoped tools, LLM loop, guardrail.
12. `app/metrics.py`, `app/ops/router.py`: Prometheus metrics, dispatch explainer, ops endpoints.
13. `tests/integration/test_dispatch_races.py`, `scripts/simulate.py`: how the guarantees are proven.
14. `frontend/`: the web app (see `frontend/README.md`); it only uses the public API.
