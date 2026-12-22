-- Tomato Live schema. Postgres is the source of truth for orders, offers and
-- rider capacity; Redis holds hot, rebuildable state (locations, queue, pub/sub).

CREATE TABLE users (
    id            UUID PRIMARY KEY,
    role          TEXT NOT NULL CHECK (role IN ('customer', 'restaurant', 'rider', 'admin')),
    name          TEXT NOT NULL,
    email         TEXT UNIQUE,
    password_hash TEXT,
    phone         TEXT,
    lat           DOUBLE PRECISION,          -- restaurant location / customer default drop-off
    lng           DOUBLE PRECISION,
    menu          JSONB,                     -- restaurants only: [{"id","name","price"}]
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per rider. slots_used = pending offers + accepted-but-undelivered orders.
-- The CHECK constraint is the last line of defence: Postgres itself refuses to
-- let a rider hold more than `capacity`, whatever the application code does.
CREATE TABLE riders (
    id            UUID PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    capacity      INT NOT NULL CHECK (capacity BETWEEN 1 AND 10),
    slots_used    INT NOT NULL DEFAULT 0,
    last_lat      DOUBLE PRECISION,          -- periodic snapshot of the Redis position (durability/analytics)
    last_lng      DOUBLE PRECISION,
    last_seen_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT riders_slots_within_capacity CHECK (slots_used >= 0 AND slots_used <= capacity)
);

CREATE TABLE orders (
    id                UUID PRIMARY KEY,
    customer_id       UUID NOT NULL REFERENCES users (id),
    restaurant_id     UUID NOT NULL REFERENCES users (id),
    rider_id          UUID REFERENCES riders (id),
    status            TEXT NOT NULL CHECK (status IN ('PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED')),
    payment_status    TEXT NOT NULL DEFAULT 'PENDING' CHECK (payment_status IN ('PENDING', 'PAID', 'FAILED', 'REFUND_REQUIRED')),
    payment_ref       TEXT,                  -- provider event id that paid this order
    items             JSONB NOT NULL,
    subtotal          NUMERIC(12, 2) NOT NULL CHECK (subtotal >= 0),
    delivery_fee      NUMERIC(12, 2) NOT NULL DEFAULT 0 CHECK (delivery_fee >= 0),
    total             NUMERIC(12, 2) NOT NULL CHECK (total >= 0),
    currency          TEXT NOT NULL DEFAULT 'INR',
    pickup_lat        DOUBLE PRECISION NOT NULL,
    pickup_lng        DOUBLE PRECISION NOT NULL,
    dropoff_lat       DOUBLE PRECISION NOT NULL,
    dropoff_lng       DOUBLE PRECISION NOT NULL,
    notes             TEXT,
    prep_minutes      DOUBLE PRECISION NOT NULL DEFAULT 15,
    promised_at       TIMESTAMPTZ NOT NULL,  -- delivery promise made at checkout; "late" = past this
    dispatch_attempts INT NOT NULL DEFAULT 0,
    next_dispatch_at  TIMESTAMPTZ,           -- when the reconciliation sweeper should (re)try dispatch
    batched_with      UUID,                  -- set when the rider already carries another order on the same route
    cancel_reason     TEXT,
    cancelled_by      TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at           TIMESTAMPTZ,
    accepted_at       TIMESTAMPTZ,
    ready_at          TIMESTAMPTZ,
    assigned_at       TIMESTAMPTZ,
    picked_up_at      TIMESTAMPTZ,
    delivered_at      TIMESTAMPTZ,
    cancelled_at      TIMESTAMPTZ,
    version           INT NOT NULL DEFAULT 1,
    CONSTRAINT orders_rider_only_from_ready CHECK (rider_id IS NULL OR status IN ('READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED')),
    CONSTRAINT orders_rider_required_in_transit CHECK (status NOT IN ('PICKED_UP', 'DELIVERED') OR rider_id IS NOT NULL)
);

CREATE INDEX orders_customer_idx   ON orders (customer_id, created_at DESC);
CREATE INDEX orders_restaurant_idx ON orders (restaurant_id, created_at DESC);
CREATE INDEX orders_rider_active   ON orders (rider_id) WHERE status IN ('READY', 'PICKED_UP');
CREATE INDEX orders_waiting_dispatch ON orders (next_dispatch_at) WHERE status = 'READY' AND rider_id IS NULL;
CREATE INDEX orders_open_idx       ON orders (status) WHERE status NOT IN ('DELIVERED', 'CANCELLED');

-- Append-only audit trail; also the evidence the AI support agent reads.
CREATE TABLE order_events (
    id          BIGSERIAL PRIMARY KEY,
    order_id    UUID NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    type        TEXT NOT NULL,               -- CREATED, PAYMENT_SUCCEEDED, STATUS_CHANGED, OFFERED, OFFER_EXPIRED, ASSIGNED, ...
    from_status TEXT,
    to_status   TEXT,
    actor_role  TEXT,                        -- customer | restaurant | rider | admin | system | payment_provider
    actor_id    TEXT,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX order_events_order_idx ON order_events (order_id, id);

-- Dispatch offers. The two partial unique indexes make double assignment
-- impossible at the database level:
--   * at most ONE pending offer per order  -> only one rider is ever being asked
--   * at most ONE accepted offer per order -> only one rider can ever win
CREATE TABLE dispatch_offers (
    id           UUID PRIMARY KEY,
    order_id     UUID NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    rider_id     UUID NOT NULL REFERENCES riders (id) ON DELETE CASCADE,
    status       TEXT NOT NULL CHECK (status IN ('PENDING', 'ACCEPTED', 'REJECTED', 'EXPIRED', 'CANCELLED')),
    attempt      INT NOT NULL DEFAULT 1,
    distance_km  DOUBLE PRECISION,
    score        DOUBLE PRECISION,
    batched_with UUID,
    surge_factor DOUBLE PRECISION,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    expires_at   TIMESTAMPTZ NOT NULL,
    responded_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX dispatch_offers_one_pending_per_order  ON dispatch_offers (order_id) WHERE status = 'PENDING';
CREATE UNIQUE INDEX dispatch_offers_one_accepted_per_order ON dispatch_offers (order_id) WHERE status = 'ACCEPTED';
CREATE INDEX dispatch_offers_rider_pending ON dispatch_offers (rider_id) WHERE status = 'PENDING';
CREATE INDEX dispatch_offers_expiry        ON dispatch_offers (expires_at) WHERE status = 'PENDING';
CREATE INDEX dispatch_offers_order_idx     ON dispatch_offers (order_id, created_at);

-- Idempotency-Key storage for POST /api/orders (scoped per customer).
CREATE TABLE idempotency_keys (
    customer_id  UUID NOT NULL REFERENCES users (id),
    key          TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    order_id     UUID NOT NULL REFERENCES orders (id) DEFERRABLE INITIALLY DEFERRED,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (customer_id, key)
);

-- Every webhook event we have processed. The PRIMARY KEY on event_id is what
-- makes webhook processing idempotent.
CREATE TABLE webhook_events (
    event_id    TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    order_id    UUID,
    amount      NUMERIC(12, 2),
    outcome     TEXT NOT NULL,               -- applied | duplicate_payment | amount_mismatch | order_not_found | refund_required | ignored
    payload     JSONB NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX webhook_events_order_idx ON webhook_events (order_id);
