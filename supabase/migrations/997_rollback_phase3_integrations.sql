-- Rollback Phase 3 Integrations Migration (Leaves Phase 1/2 business data untouched)
DROP TABLE IF EXISTS webhook_events;
DROP TABLE IF EXISTS integration_api_logs;
DROP TABLE IF EXISTS email_logs;
DROP TABLE IF EXISTS whatsapp_messages;
DROP TABLE IF EXISTS whatsapp_templates;
DROP TABLE IF EXISTS oauth_connections;
