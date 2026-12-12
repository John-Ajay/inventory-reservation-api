CREATE TABLE IF NOT EXISTS inventory_stock (
    sku TEXT PRIMARY KEY,
    on_hand INTEGER NOT NULL CHECK (on_hand >= 0)
);

CREATE TABLE IF NOT EXISTS inventory_reservations (
    id UUID PRIMARY KEY,
    sku TEXT NOT NULL REFERENCES inventory_stock (sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    hold_seconds INTEGER NOT NULL CHECK (hold_seconds BETWEEN 1 AND 900),
    idempotency_key TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'held' CHECK (state IN ('held', 'confirmed', 'cancelled')),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS inventory_active_holds
    ON inventory_reservations (sku, expires_at) WHERE state = 'held';
