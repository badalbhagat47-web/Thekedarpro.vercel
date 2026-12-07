# THEKEDAR PRO — Environment Setup Guide

**Reference Template:** `.env.example` (do NOT commit `.env` to Git)

---

## 1. Local Development Setup (SQLite Relational Mode)

1. Copy `.env.example` to `.env` (or export variables in your shell):
   - Set `SESSION_SECRET` and `OTP_SECRET` to random 64-character hex strings.
   - Optionally set `SUPER_ADMIN_EMAIL` and `SUPER_ADMIN_PASSWORD` to bootstrap the Platform Owner account on first startup.
2. Start the local server:
   ```bash
   python server.py
   ```
3. Open `http://localhost:8000` in your browser.
   - Existing company & worker records from `attendance.db` and `attendance_v6.db` are migrated automatically into `thekedar_erp.db` with PBKDF2-SHA256 hashed passwords.

---

## 2. Supabase PostgreSQL Setup (Recommended for Vercel Production)

1. Create a Supabase project at `https://supabase.com`.
2. In Supabase **SQL Editor**, execute in order:
   1. `supabase/migrations/001_initial_erp_schema.sql`
   2. `supabase/migrations/002_rls_and_storage.sql`
3. Generate and review the migrated seed SQL from your local SQLite backups:
   ```bash
   python scripts/migrate_sqlite_to_postgres.py --generate-sql backups/phase2_20261207/postgres_seed.sql
   ```
   Execute `postgres_seed.sql` in Supabase SQL Editor after verifying the dry-run counts.
4. Configure Vercel Environment Variables (Project Settings -> Environment Variables):
   - `APP_ENV=production`
   - `ALLOWED_ORIGIN=https://your-domain.vercel.app`
   - `SESSION_SECRET=<64-char-random-hex>`
   - `OTP_SECRET=<64-char-random-hex>`
   - `DB_BACKEND=supabase`
   - `SUPABASE_URL=<your-supabase-url>`
   - `SUPABASE_ANON_KEY=<your-supabase-anon-key>`
   - `SUPABASE_SERVICE_ROLE_KEY=<your-supabase-service-role-key>` *(server-side only)*
   - `DATABASE_URL=<your-supabase-postgres-connection-string>`

---

## 3. External API Credentials (Required for Phase 3 Live Verification)

| Service | Required Environment Variables | Supported Providers |
|---------|-------------------------------|---------------------|
| **GST API** | `GST_PROVIDER`, `GST_API_KEY` (`GST_API_SECRET` / `GST_CLIENT_ID` / `GST_OWNER_ID` as required) | `gstincheck`, `sandbox`, `mastergst`, `cleartax` |
| **WhatsApp Business API** | `WHATSAPP_PROVIDER=meta_cloud`, `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_WABA_ID`, `WHATSAPP_WEBHOOK_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET` | Meta WhatsApp Cloud API (`v21.0`) |
| **Gmail OAuth 2.0 API** | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` (authorize via Admin > Settings > Integrations — no Gmail password!) | Google Gmail API (`gmail.send` + `userinfo.email`) |
| **Phone SMS OTP** | `PHONE_OTP_PROVIDER`, `PHONE_OTP_API_KEY`, (`PHONE_OTP_TEMPLATE_ID` for MSG91/WhatsApp) | `fast2sms`, `msg91`, `whatsapp_auth` |
| **Optional Email Fallback** | `RESEND_API_KEY` or `BREVO_API_KEY` | Resend, Brevo |
