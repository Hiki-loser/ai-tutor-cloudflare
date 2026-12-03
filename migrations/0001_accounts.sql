CREATE TABLE accounts (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE
);

CREATE TABLE account_sessions (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);

CREATE INDEX account_sessions_expiry ON account_sessions(expires_at);

CREATE TABLE otp_deliveries (
    id TEXT PRIMARY KEY,
    email_key TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    consumed_by TEXT
);

CREATE INDEX otp_deliveries_email ON otp_deliveries(email_key, created_at DESC);
CREATE INDEX otp_deliveries_created ON otp_deliveries(created_at);
