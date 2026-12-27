CREATE TABLE payments (
    payment_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    telegram_user_id INTEGER NOT NULL,
    invite_link TEXT NULL,
    invite_expires_at INTEGER NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'paid', 'granted', 'revoked', 'expired', 'refunded')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE UNIQUE INDEX idx_payments_active_attempt
    ON payments (slug, telegram_user_id)
    WHERE status IN ('pending', 'paid', 'granted');

CREATE INDEX idx_payments_telegram_user_id ON payments (telegram_user_id);

CREATE INDEX idx_payments_slug ON payments (slug);

CREATE TABLE webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL CHECK (
        event_type IN ('payment.confirmed', 'payment.refunded', 'subscription.cancelled', 'legacy')
    ),
    payment_id TEXT NOT NULL,
    raw_body BLOB NOT NULL,
    received_at INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('received', 'processed', 'failed', 'ignored')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NULL,
    processed_at INTEGER NULL
);

CREATE INDEX idx_webhook_events_status ON webhook_events (status, received_at);
