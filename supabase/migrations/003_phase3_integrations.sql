-- Phase 3 Integrations & GST Billing Migration (Additive / Safe)
-- Preserves all existing companies, workers, attendance, advances, and payroll records.

ALTER TABLE api_integrations ADD COLUMN IF NOT EXISTS last_tested_at TIMESTAMPTZ;
ALTER TABLE api_integrations ADD COLUMN IF NOT EXISTS last_error_at TIMESTAMPTZ;
ALTER TABLE api_integrations ADD COLUMN IF NOT EXISTS account_label TEXT;

ALTER TABLE invoices ADD COLUMN IF NOT EXISTS supply_type TEXT DEFAULT 'INTRA_STATE';
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS place_of_supply TEXT;
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS buyer_gstin TEXT;
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS items_json JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS paid_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS oauth_connections (
    id TEXT PRIMARY KEY,
    company_id TEXT,
    service_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    account_email TEXT,
    scopes TEXT,
    access_token_enc TEXT,
    refresh_token_enc TEXT,
    token_expires_at BIGINT,
    status TEXT NOT NULL DEFAULT 'DISCONNECTED',
    last_verified_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (company_id, service_name)
);

CREATE TABLE IF NOT EXISTS whatsapp_templates (
    event_key TEXT PRIMARY KEY,
    template_name TEXT NOT NULL,
    language_code TEXT NOT NULL DEFAULT 'en',
    category TEXT NOT NULL DEFAULT 'UTILITY',
    description TEXT,
    sample_params_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    approval_status TEXT NOT NULL DEFAULT 'PENDING_META_APPROVAL',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS whatsapp_messages (
    id TEXT PRIMARY KEY,
    company_id TEXT REFERENCES companies(id) ON DELETE CASCADE,
    worker_id TEXT REFERENCES workers(id) ON DELETE SET NULL,
    event_key TEXT,
    template_name TEXT,
    recipient_mobile TEXT NOT NULL,
    wa_message_id TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    params_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_wa_msg_company ON whatsapp_messages(company_id);
CREATE INDEX IF NOT EXISTS idx_wa_msg_wamid ON whatsapp_messages(wa_message_id);

CREATE TABLE IF NOT EXISTS email_logs (
    id TEXT PRIMARY KEY,
    company_id TEXT REFERENCES companies(id) ON DELETE CASCADE,
    recipient_email TEXT NOT NULL,
    template_type TEXT NOT NULL,
    subject TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_message_id TEXT,
    has_attachment BOOLEAN NOT NULL DEFAULT FALSE,
    attachment_name TEXT,
    entity_ref TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_email_logs_company ON email_logs(company_id);

CREATE TABLE IF NOT EXISTS integration_api_logs (
    id TEXT PRIMARY KEY,
    company_id TEXT,
    service_name TEXT NOT NULL,
    provider_name TEXT,
    endpoint TEXT NOT NULL,
    http_status INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    rate_limited BOOLEAN NOT NULL DEFAULT FALSE,
    success BOOLEAN NOT NULL DEFAULT FALSE,
    error_summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_int_logs_service ON integration_api_logs(service_name, created_at DESC);

CREATE TABLE IF NOT EXISTS webhook_events (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    event_type TEXT NOT NULL,
    signature_valid BOOLEAN NOT NULL DEFAULT FALSE,
    processed BOOLEAN NOT NULL DEFAULT FALSE,
    summary_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
