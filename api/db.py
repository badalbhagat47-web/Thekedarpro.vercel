"""
Normalized Relational Database Engine (SQLite 3 Local + Supabase PostgreSQL Migration-Ready).
Preserves legacy attendance.db and attendance_v6.db untouched while migrating all companies,
workers, attendance, advances, and holidays into relational tables inside `thekedar_erp.db`.
"""
import contextlib
import datetime
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple

from api.payroll import calculate_monthly_salary
from api.security import hash_password, validate_gstin_strict, validate_mobile, verify_password


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ist_today_hhmm() -> Tuple[str, str]:
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now = datetime.datetime.now(ist)
    return now.strftime("%Y-%m-%d"), now.strftime("%H:%M")


def _resolve_db_dir() -> str:
    db_dir = os.environ.get("DB_DIR")
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
        return db_dir
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        probe = os.path.join(root_dir, ".write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
        return root_dir
    except Exception:
        os.makedirs("/tmp", exist_ok=True)
        return "/tmp"


class Database:
    def __init__(self, db_path: Optional[str] = None):
        self.root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.db_dir = _resolve_db_dir()
        self.db_path = db_path or os.path.join(self.db_dir, "thekedar_erp.db")
        self.init_schema()
        self.bootstrap_and_migrate_if_empty()

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def ping(self) -> bool:
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1").fetchone()
            return True
        except Exception:
            return False

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS user_roles (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT
                );

                CREATE TABLE IF NOT EXISTS companies (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    legal_name TEXT NOT NULL,
                    trade_name TEXT,
                    gst_status TEXT NOT NULL DEFAULT 'NON_GST_REGISTERED',
                    gstin TEXT UNIQUE,
                    pan TEXT,
                    business_type TEXT DEFAULT 'Proprietorship',
                    owner_name TEXT NOT NULL,
                    mobile TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    email_verified INTEGER NOT NULL DEFAULT 0,
                    phone_verified INTEGER NOT NULL DEFAULT 0,
                    address TEXT,
                    logo_url TEXT,
                    stamp_url TEXT,
                    tagline TEXT,
                    website TEXT,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    settings_json TEXT NOT NULL DEFAULT '{}',
                    subscription_json TEXT NOT NULL DEFAULT '{}',
                    deleted_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    company_id TEXT REFERENCES companies(id) ON DELETE CASCADE,
                    role_code TEXT NOT NULL REFERENCES user_roles(code),
                    full_name TEXT NOT NULL,
                    email TEXT,
                    mobile TEXT,
                    password_hash TEXT NOT NULL,
                    must_reset_password INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    last_login_at TEXT,
                    deleted_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_users_company ON users(company_id);
                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

                CREATE TABLE IF NOT EXISTS workers (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                    employee_code TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    mobile TEXT NOT NULL,
                    email TEXT,
                    job_role TEXT DEFAULT 'Worker',
                    department TEXT DEFAULT 'General',
                    unit TEXT DEFAULT 'Site A',
                    salary_type TEXT NOT NULL DEFAULT 'DAILY',
                    daily_wage REAL NOT NULL DEFAULT 700,
                    monthly_salary REAL DEFAULT 0,
                    hourly_rate REAL DEFAULT 0,
                    ot_rate_per_hour REAL NOT NULL DEFAULT 100,
                    joining_date TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    registration_code TEXT,
                    deleted_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (company_id, employee_code),
                    UNIQUE (company_id, mobile)
                );

                CREATE TABLE IF NOT EXISTS worker_profiles (
                    worker_id TEXT PRIMARY KEY REFERENCES workers(id) ON DELETE CASCADE,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    photo_url TEXT,
                    address TEXT,
                    id_document_type TEXT,
                    id_document_last4 TEXT,
                    id_verified INTEGER NOT NULL DEFAULT 0,
                    documents_note TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS registration_codes (
                    code TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    linked_worker_id TEXT REFERENCES workers(id) ON DELETE SET NULL,
                    status TEXT NOT NULL DEFAULT 'UNUSED',
                    used_by_worker_id TEXT,
                    used_by_name TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    project_code TEXT NOT NULL,
                    name TEXT NOT NULL,
                    client_name TEXT,
                    location TEXT,
                    budget REAL NOT NULL DEFAULT 0,
                    start_date TEXT,
                    end_date TEXT,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (company_id, project_code)
                );

                CREATE TABLE IF NOT EXISTS project_sites (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    site_name TEXT NOT NULL,
                    address TEXT,
                    latitude REAL,
                    longitude REAL,
                    geofence_radius_meters INTEGER DEFAULT 250,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS supervisors (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    UNIQUE (user_id, project_id)
                );

                CREATE TABLE IF NOT EXISTS project_workers (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    start_date TEXT NOT NULL,
                    end_date TEXT,
                    is_current INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS attendance (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                    attendance_date TEXT NOT NULL,
                    check_in TEXT,
                    check_out TEXT,
                    check_in_lat REAL,
                    check_in_lng REAL,
                    check_out_lat REAL,
                    check_out_lng REAL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    is_late INTEGER NOT NULL DEFAULT 0,
                    ot_hours REAL NOT NULL DEFAULT 0,
                    ot_approved INTEGER NOT NULL DEFAULT 0,
                    ot_status TEXT,
                    work_location TEXT,
                    work_note TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (worker_id, attendance_date)
                );

                CREATE TABLE IF NOT EXISTS attendance_photos (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    attendance_id TEXT NOT NULL REFERENCES attendance(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    photo_type TEXT NOT NULL,
                    storage_path TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS attendance_corrections (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    attendance_date TEXT NOT NULL,
                    requested_status TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    supervisor_status TEXT NOT NULL DEFAULT 'PENDING',
                    admin_status TEXT NOT NULL DEFAULT 'PENDING',
                    reviewed_by_user_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS overtime_requests (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    worker_name TEXT,
                    ot_date TEXT NOT NULL,
                    hours REAL NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    reason TEXT,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    approved_by_user_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS holidays (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    festival_code TEXT,
                    title TEXT NOT NULL,
                    title_hi TEXT,
                    holiday_date TEXT NOT NULL,
                    notice_type TEXT NOT NULL DEFAULT 'PAID_HOLIDAY',
                    is_paid INTEGER NOT NULL DEFAULT 1,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS leave_requests (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    leave_type TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    total_days REAL NOT NULL,
                    reason TEXT,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    reviewed_by_user_id TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS advances (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    worker_name TEXT,
                    amount REAL NOT NULL CHECK (amount > 0),
                    outstanding_amount REAL NOT NULL CHECK (outstanding_amount >= 0),
                    advance_date TEXT NOT NULL,
                    reason TEXT,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    idempotency_key TEXT UNIQUE,
                    requested_by_user_id TEXT,
                    approved_by_user_id TEXT,
                    approved_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS advance_repayments (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    advance_id TEXT NOT NULL REFERENCES advances(id) ON DELETE RESTRICT,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    salary_record_id TEXT,
                    amount REAL NOT NULL CHECK (amount > 0),
                    repayment_date TEXT NOT NULL,
                    repayment_mode TEXT NOT NULL DEFAULT 'SALARY_DEDUCTION',
                    idempotency_key TEXT UNIQUE,
                    recorded_by_user_id TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS salary_records (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    salary_month TEXT NOT NULL,
                    salary_type TEXT NOT NULL DEFAULT 'DAILY',
                    daily_wage REAL NOT NULL DEFAULT 0,
                    ot_rate_per_hour REAL NOT NULL DEFAULT 0,
                    payable_days REAL NOT NULL DEFAULT 0,
                    ot_hours REAL NOT NULL DEFAULT 0,
                    gross_salary REAL NOT NULL DEFAULT 0,
                    advance_deducted REAL NOT NULL DEFAULT 0,
                    other_deductions REAL NOT NULL DEFAULT 0,
                    bonus_amount REAL NOT NULL DEFAULT 0,
                    net_payable REAL NOT NULL DEFAULT 0,
                    payroll_status TEXT NOT NULL DEFAULT 'DRAFT',
                    payment_status TEXT NOT NULL DEFAULT 'UNPAID',
                    approved_by_user_id TEXT,
                    finalized_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (worker_id, salary_month)
                );

                CREATE TABLE IF NOT EXISTS salary_payments (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    salary_record_id TEXT NOT NULL REFERENCES salary_records(id) ON DELETE RESTRICT,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE RESTRICT,
                    amount REAL NOT NULL CHECK (amount > 0),
                    payment_date TEXT NOT NULL,
                    payment_mode TEXT NOT NULL,
                    transaction_ref TEXT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    paid_by_user_id TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS salary_slips (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    salary_record_id TEXT NOT NULL UNIQUE REFERENCES salary_records(id) ON DELETE CASCADE,
                    worker_id TEXT NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
                    slip_number TEXT NOT NULL UNIQUE,
                    salary_month TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    issued_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finalized_months (
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    salary_month TEXT NOT NULL,
                    closed_at TEXT NOT NULL,
                    closed_by_user_id TEXT,
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY (company_id, salary_month)
                );

                CREATE TABLE IF NOT EXISTS expenses (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                    category TEXT NOT NULL,
                    description TEXT NOT NULL,
                    amount REAL NOT NULL CHECK (amount >= 0),
                    expense_date TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inventory_items (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    sku TEXT NOT NULL,
                    name TEXT NOT NULL,
                    unit TEXT NOT NULL DEFAULT 'PCS',
                    current_stock REAL NOT NULL DEFAULT 0,
                    reorder_level REAL NOT NULL DEFAULT 10,
                    created_at TEXT NOT NULL,
                    UNIQUE (company_id, sku)
                );

                CREATE TABLE IF NOT EXISTS inventory_transactions (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    item_id TEXT NOT NULL REFERENCES inventory_items(id) ON DELETE RESTRICT,
                    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                    transaction_type TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK (quantity > 0),
                    transaction_date TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS clients (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    gstin TEXT,
                    email TEXT,
                    mobile TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS invoices (
                    id TEXT PRIMARY KEY,
                    company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                    client_id TEXT REFERENCES clients(id) ON DELETE SET NULL,
                    invoice_number TEXT NOT NULL,
                    taxable_amount REAL NOT NULL DEFAULT 0,
                    cgst_amount REAL NOT NULL DEFAULT 0,
                    sgst_amount REAL NOT NULL DEFAULT 0,
                    igst_amount REAL NOT NULL DEFAULT 0,
                    total_amount REAL NOT NULL DEFAULT 0,
                    payment_status TEXT NOT NULL DEFAULT 'UNPAID',
                    created_at TEXT NOT NULL,
                    UNIQUE (company_id, invoice_number)
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id TEXT PRIMARY KEY,
                    company_id TEXT,
                    user_id TEXT,
                    worker_id TEXT,
                    channel TEXT NOT NULL DEFAULT 'IN_APP',
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id TEXT PRIMARY KEY,
                    company_id TEXT,
                    actor_user_id TEXT,
                    actor_role TEXT,
                    action TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    ip_address TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS api_integrations (
                    service_name TEXT PRIMARY KEY,
                    provider_name TEXT,
                    config_status TEXT NOT NULL DEFAULT 'NOT_CONFIGURED',
                    last_verified_at TEXT,
                    last_error_message TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS otp_verifications (
                    channel TEXT NOT NULL,
                    target TEXT NOT NULL,
                    otp_hash TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    expires_at INTEGER NOT NULL,
                    resend_available_at INTEGER NOT NULL,
                    verified INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (channel, target)
                );

                CREATE TABLE IF NOT EXISTS rate_limits (
                    bucket_key TEXT PRIMARY KEY,
                    count INTEGER NOT NULL DEFAULT 0,
                    window_start INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS oauth_connections (
                    id TEXT PRIMARY KEY,
                    company_id TEXT,
                    service_name TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    account_email TEXT,
                    scopes TEXT,
                    access_token_enc TEXT,
                    refresh_token_enc TEXT,
                    token_expires_at INTEGER,
                    status TEXT NOT NULL DEFAULT 'DISCONNECTED',
                    last_verified_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (company_id, service_name)
                );

                CREATE TABLE IF NOT EXISTS whatsapp_templates (
                    event_key TEXT PRIMARY KEY,
                    template_name TEXT NOT NULL,
                    language_code TEXT NOT NULL DEFAULT 'en',
                    category TEXT NOT NULL DEFAULT 'UTILITY',
                    description TEXT,
                    sample_params_json TEXT NOT NULL DEFAULT '[]',
                    approval_status TEXT NOT NULL DEFAULT 'PENDING_META_APPROVAL',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS whatsapp_messages (
                    id TEXT PRIMARY KEY,
                    company_id TEXT,
                    worker_id TEXT,
                    event_key TEXT,
                    template_name TEXT,
                    recipient_mobile TEXT NOT NULL,
                    wa_message_id TEXT,
                    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    params_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_wa_msg_company ON whatsapp_messages(company_id);
                CREATE INDEX IF NOT EXISTS idx_wa_msg_wamid ON whatsapp_messages(wa_message_id);

                CREATE TABLE IF NOT EXISTS email_logs (
                    id TEXT PRIMARY KEY,
                    company_id TEXT,
                    recipient_email TEXT NOT NULL,
                    template_type TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    provider_message_id TEXT,
                    has_attachment INTEGER NOT NULL DEFAULT 0,
                    attachment_name TEXT,
                    entity_ref TEXT,
                    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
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
                    rate_limited INTEGER NOT NULL DEFAULT 0,
                    success INTEGER NOT NULL DEFAULT 0,
                    error_summary TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_int_logs_service ON integration_api_logs(service_name, created_at);

                CREATE TABLE IF NOT EXISTS webhook_events (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    signature_valid INTEGER NOT NULL DEFAULT 0,
                    processed INTEGER NOT NULL DEFAULT 0,
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
            """)
            # Safe additive column upgrades on existing tables (preserving all rows)
            for table, col, ddl in (
                ("api_integrations", "last_tested_at", "TEXT"),
                ("api_integrations", "last_error_at", "TEXT"),
                ("api_integrations", "account_label", "TEXT"),
                ("invoices", "supply_type", "TEXT DEFAULT 'INTRA_STATE'"),
                ("invoices", "place_of_supply", "TEXT"),
                ("invoices", "buyer_gstin", "TEXT"),
                ("invoices", "items_json", "TEXT DEFAULT '[]'"),
                ("invoices", "paid_at", "TEXT"),
            ):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if col not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

            now_tpl = _now_iso()
            wa_templates = [
                ("worker_registration", "thekedar_worker_welcome", "en", "UTILITY", "Worker registration welcome alert", '["Worker Name","Company Name","EMP-ID"]', "PENDING_META_APPROVAL", now_tpl),
                ("worker_attendance", "thekedar_attendance_update", "en", "UTILITY", "Daily attendance status update", '["Worker Name","Date","Status"]', "PENDING_META_APPROVAL", now_tpl),
                ("checkin_confirmation", "thekedar_checkin_confirm", "en", "UTILITY", "Site check-in confirmation", '["Worker Name","Time","Site"]', "PENDING_META_APPROVAL", now_tpl),
                ("checkout_confirmation", "thekedar_checkout_confirm", "en", "UTILITY", "Site check-out confirmation", '["Worker Name","Time","OT Hours"]', "PENDING_META_APPROVAL", now_tpl),
                ("leave_approval", "thekedar_leave_status", "en", "UTILITY", "Leave request status update", '["Worker Name","Dates","APPROVED"]', "PENDING_META_APPROVAL", now_tpl),
                ("salary_generated", "thekedar_salary_generated", "en", "UTILITY", "Monthly salary generated alert", '["Worker Name","Month","Net Amount"]', "PENDING_META_APPROVAL", now_tpl),
                ("salary_payment_confirmation", "thekedar_salary_paid", "en", "UTILITY", "Salary payout confirmation", '["Worker Name","Amount","Mode"]', "PENDING_META_APPROVAL", now_tpl),
                ("salary_slip_notification", "thekedar_salary_slip", "en", "UTILITY", "Salary slip ready notification", '["Worker Name","Month","Company"]', "PENDING_META_APPROVAL", now_tpl),
                ("advance_payment_confirmation", "thekedar_advance_paid", "en", "UTILITY", "Advance payment confirmation", '["Worker Name","Amount","Date"]', "PENDING_META_APPROVAL", now_tpl),
                ("project_notification", "thekedar_project_alert", "en", "UTILITY", "Project assignment or site update", '["Worker Name","Project","Message"]', "PENDING_META_APPROVAL", now_tpl),
            ]
            conn.executemany("""
                INSERT OR IGNORE INTO whatsapp_templates (
                    event_key, template_name, language_code, category, description, sample_params_json, approval_status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, wa_templates)
            roles = [
                ("SUPER_ADMIN", "Super Admin / Owner", "Full platform control"),
                ("COMPANY_ADMIN", "Company Admin", "Full company owner access"),
                ("HR_ADMIN", "HR Admin", "HR, workers, leaves, holidays"),
                ("ACCOUNTANT", "Accountant", "Payroll, advances, expenses, GST invoices"),
                ("PROJECT_MANAGER", "Project Manager", "Projects & manpower allocation"),
                ("SITE_SUPERVISOR", "Site Supervisor", "Assigned sites & daily attendance"),
                ("WORKER", "Worker", "Self-service portal"),
            ]
            conn.executemany(
                "INSERT OR IGNORE INTO user_roles (code, name, description) VALUES (?, ?, ?)",
                roles,
            )

    def _load_legacy_sources(self) -> Dict[str, Any]:
        """Deterministically merge attendance_v6.db and attendance.db without losing Power Solutions or Kajal."""
        merged: Dict[str, Any] = {
            "companies": {},
            "workers": {},
            "codes": {},
            "attendance": {},
            "advances": {},
            "companyHolidayData": {},
            "companyAnnouncements": {},
        }
        # Load attendance.db first, then overlay attendance_v6.db for matching IDs (preserving unique entries from both)
        for db_name in ("attendance.db", "attendance_v6.db"):
            path = os.path.join(self.root_dir, db_name)
            if not os.path.exists(path):
                continue
            try:
                sc = sqlite3.connect(path)
                row = sc.execute("SELECT val FROM app_state WHERE key = 'store_data'").fetchone()
                sc.close()
                if not row or not row[0]:
                    continue
                data = json.loads(row[0])
                for c in data.get("companies", []):
                    merged["companies"][c["id"]] = c
                for w in data.get("workers", []):
                    merged["workers"][w["id"]] = w
                for cd in data.get("codes", []):
                    merged["codes"][cd["code"]] = cd
                for a in data.get("attendance", []):
                    k = f"{a['workerId']}_{a['date']}"
                    merged["attendance"][k] = a
                for adv in data.get("advances", []):
                    merged["advances"][adv["id"]] = adv
                for cid, hdata in (data.get("companyHolidayData") or {}).items():
                    merged["companyHolidayData"][cid] = hdata
                for ann in data.get("companyAnnouncements", []):
                    merged["companyAnnouncements"][ann["id"]] = ann
            except Exception as ex:
                print(f"[DB MIGRATION WARN] Could not read {db_name}: {ex}")
        return merged

    def bootstrap_and_migrate_if_empty(self) -> None:
        with self.connect() as conn:
            comp_count = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
            if comp_count == 0:
                legacy = self._load_legacy_sources()
                now = _now_iso()

                for c in legacy["companies"].values():
                    conn.execute("""
                        INSERT OR IGNORE INTO companies (
                            id, name, legal_name, trade_name, gst_status, gstin, pan, business_type,
                            owner_name, mobile, email, email_verified, phone_verified, address,
                            logo_url, stamp_url, tagline, website, status, settings_json, subscription_json,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        c["id"], c["name"], c.get("legalName") or c["name"], c.get("tradeName") or c["name"],
                        c.get("gstStatus") or "NON_GST_REGISTERED", c.get("gstin"), c.get("pan"),
                        c.get("businessType") or "Proprietorship", c.get("ownerName") or c["name"],
                        str(c.get("mobile") or ""), str(c.get("email") or "").lower(),
                        1 if c.get("emailVerified") else 0, 0,
                        c.get("address") or "", c.get("logoUrl"), c.get("stampUrl"),
                        c.get("tagline") or "", c.get("website") or "", c.get("status") or "ACTIVE",
                        json.dumps(c.get("settings") or {}), json.dumps(c.get("subscription") or {}),
                        c.get("createdAt") or now, now,
                    ))
                    # Create COMPANY_ADMIN user with salted PBKDF2 hash (never plaintext)
                    raw_pwd = c.get("password") or secrets.token_urlsafe(12)
                    admin_uid = f"USR-{c['id']}"
                    conn.execute("""
                        INSERT OR IGNORE INTO users (
                            id, company_id, role_code, full_name, email, mobile, password_hash,
                            must_reset_password, status, created_at, updated_at
                        ) VALUES (?, ?, 'COMPANY_ADMIN', ?, ?, ?, ?, 0, ?, ?, ?)
                    """, (
                        admin_uid, c["id"], c.get("ownerName") or c["name"],
                        str(c.get("email") or "").lower(), str(c.get("mobile") or ""),
                        hash_password(raw_pwd), c.get("status") or "ACTIVE",
                        c.get("createdAt") or now, now,
                    ))

                for w in legacy["workers"].values():
                    ok_m, clean_m = validate_mobile(w.get("mobile"))
                    mob_val = clean_m if ok_m else str(w.get("mobile") or "")
                    w_uid = f"USR-{w['id']}"
                    raw_wpwd = w.get("password") or "password123"
                    conn.execute("""
                        INSERT OR IGNORE INTO users (
                            id, company_id, role_code, full_name, email, mobile, password_hash,
                            must_reset_password, status, created_at, updated_at
                        ) VALUES (?, ?, 'WORKER', ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        w_uid, w["companyId"], w["fullName"],
                        (w.get("email") or f"{mob_val}@worker.com").lower(), mob_val,
                        hash_password(raw_wpwd), 1 if w.get("isFirstLogin") else 0,
                        w.get("status") or "ACTIVE", now, now,
                    ))
                    conn.execute("""
                        INSERT OR IGNORE INTO workers (
                            id, company_id, user_id, employee_code, full_name, mobile, email,
                            job_role, department, unit, salary_type, daily_wage, ot_rate_per_hour,
                            joining_date, status, registration_code, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        w["id"], w["companyId"], w_uid, w.get("workerId") or w["id"],
                        w["fullName"], mob_val, (w.get("email") or "").lower(),
                        w.get("jobRole") or "Worker", w.get("department") or "General",
                        w.get("unit") or "Site A", w.get("salaryType") or "DAILY",
                        float(w.get("dailyWage") or 700), float(w.get("otRatePerHour") or 100),
                        w.get("joiningDate") or "2026-01-01", w.get("status") or "ACTIVE",
                        w.get("joinedCode"), now, now,
                    ))
                    conn.execute("""
                        INSERT OR IGNORE INTO worker_profiles (
                            worker_id, company_id, address, documents_note, updated_at
                        ) VALUES (?, ?, ?, ?, ?)
                    """, (
                        w["id"], w["companyId"], w.get("address") or "",
                        w.get("documents") or "", now,
                    ))

                for cd in legacy["codes"].values():
                    conn.execute("""
                        INSERT OR IGNORE INTO registration_codes (
                            code, company_id, linked_worker_id, status, used_by_worker_id, used_by_name, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        cd["code"], cd["companyId"], cd.get("linkedWorkerId"),
                        cd.get("status") or "UNUSED", cd.get("usedByWorkerId"),
                        cd.get("usedByName"), cd.get("createdAt") or now,
                    ))

                for a in legacy["attendance"].values():
                    conn.execute("""
                        INSERT OR IGNORE INTO attendance (
                            id, company_id, worker_id, attendance_date, check_in, check_out,
                            status, ot_hours, ot_approved, work_location, work_note, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        a["id"], a["companyId"], a["workerId"], a["date"],
                        a.get("checkIn"), a.get("checkOut"), a.get("status") or "PENDING",
                        float(a.get("otHours") or 0), 1 if float(a.get("otHours") or 0) > 0 else 0,
                        a.get("workLocation") or "", a.get("workNote") or "", now, now,
                    ))

                for adv in legacy["advances"].values():
                    amt = float(adv.get("amount") or 0)
                    st = str(adv.get("status") or "APPROVED").upper()
                    conn.execute("""
                        INSERT OR IGNORE INTO advances (
                            id, company_id, worker_id, worker_name, amount, outstanding_amount,
                            advance_date, reason, status, idempotency_key, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        adv["id"], adv["companyId"], adv["workerId"], adv.get("workerName") or "",
                        amt, amt if st == "APPROVED" else 0.0,
                        adv.get("date") or now[:10], adv.get("reason") or adv.get("note") or "Advance",
                        st, f"MIG-{adv['id']}", now, now,
                    ))

                for ann in legacy["companyAnnouncements"].values():
                    conn.execute("""
                        INSERT OR IGNORE INTO holidays (
                            id, company_id, title, holiday_date, notice_type, is_paid, message, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        ann["id"], ann["companyId"], ann["title"], ann["date"],
                        ann.get("type") or "PAID_HOLIDAY",
                        1 if (ann.get("type") or "PAID_HOLIDAY") == "PAID_HOLIDAY" else 0,
                        ann.get("message") or "", ann.get("createdAt") or now, now,
                    ))

            # Optional env-configured Super Admin bootstrap (ONLY if env SUPER_ADMIN_PASSWORD is set and 0 super_admins exist)
            sa_count = conn.execute("SELECT COUNT(*) FROM users WHERE role_code = 'SUPER_ADMIN' AND deleted_at IS NULL").fetchone()[0]
            sa_email = os.environ.get("SUPER_ADMIN_EMAIL", "").strip().lower()
            sa_pwd = os.environ.get("SUPER_ADMIN_PASSWORD", "").strip()
            if sa_count == 0 and sa_email and sa_pwd:
                now = _now_iso()
                conn.execute("""
                    INSERT INTO users (
                        id, company_id, role_code, full_name, email, mobile, password_hash,
                        must_reset_password, status, created_at, updated_at
                    ) VALUES (?, NULL, 'SUPER_ADMIN', 'Platform Owner', ?, NULL, ?, 0, 'ACTIVE', ?, ?)
                """, (f"USR-SA-{secrets.token_hex(4)}", sa_email, hash_password(sa_pwd), now, now))

    # --- RATE LIMITING ---
    def check_rate_limit(self, key: str, limit: int, window_seconds: int) -> bool:
        now = int(time.time())
        with self.connect() as conn:
            row = conn.execute("SELECT count, window_start FROM rate_limits WHERE bucket_key = ?", (key,)).fetchone()
            if not row or (now - int(row["window_start"])) >= window_seconds:
                conn.execute(
                    "INSERT INTO rate_limits (bucket_key, count, window_start) VALUES (?, 1, ?) "
                    "ON CONFLICT(bucket_key) DO UPDATE SET count=1, window_start=excluded.window_start",
                    (key, now),
                )
                return True
            if int(row["count"]) >= limit:
                return False
            conn.execute("UPDATE rate_limits SET count = count + 1 WHERE bucket_key = ?", (key,))
            return True

    # --- AUDIT LOGGING ---
    def log_audit(
        self,
        action: str,
        entity_type: str,
        entity_id: Optional[str] = None,
        company_id: Optional[str] = None,
        actor_user_id: Optional[str] = None,
        actor_role: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        ip_address: Optional[str] = None,
    ) -> None:
        safe_details = {k: v for k, v in (details or {}).items() if k.lower() not in ("password", "password_hash", "otp", "token", "secret")}
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO audit_logs (id, company_id, actor_user_id, actor_role, action, entity_type, entity_id, details_json, ip_address, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                f"AUD-{secrets.token_hex(8)}", company_id, actor_user_id, actor_role,
                action, entity_type, entity_id, json.dumps(safe_details), ip_address, _now_iso(),
            ))

    def list_audit_logs(self, company_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if company_id:
                rows = conn.execute(
                    "SELECT * FROM audit_logs WHERE company_id = ? ORDER BY created_at DESC LIMIT ?",
                    (company_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    # --- INTEGRATION STATUS ---
    def update_integration_status(
        self,
        service_name: str,
        provider_name: str,
        config_status: str,
        verified_ok: bool = False,
        error_msg: Optional[str] = None,
        tested: bool = True,
        account_label: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT last_verified_at, last_error_at, account_label FROM api_integrations WHERE service_name = ?",
                (service_name,),
            ).fetchone()
            last_ver = now if verified_ok else (existing["last_verified_at"] if existing else None)
            last_err_at = now if error_msg else (existing["last_error_at"] if existing else None)
            acct = account_label if account_label is not None else (existing["account_label"] if existing else None)
            tested_at = now if tested else None
            conn.execute("""
                INSERT INTO api_integrations (
                    service_name, provider_name, config_status, last_verified_at,
                    last_error_message, last_tested_at, last_error_at, account_label, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_name) DO UPDATE SET
                    provider_name = excluded.provider_name,
                    config_status = excluded.config_status,
                    last_verified_at = COALESCE(excluded.last_verified_at, api_integrations.last_verified_at),
                    last_error_message = excluded.last_error_message,
                    last_tested_at = COALESCE(excluded.last_tested_at, api_integrations.last_tested_at),
                    last_error_at = COALESCE(excluded.last_error_at, api_integrations.last_error_at),
                    account_label = COALESCE(excluded.account_label, api_integrations.account_label),
                    updated_at = excluded.updated_at
            """, (service_name, provider_name, config_status, last_ver, error_msg, tested_at, last_err_at, acct, now))

    def list_integrations(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM api_integrations").fetchall()
            return [dict(r) for r in rows]

    # --- OTP ---
    def check_otp_cooldown(self, channel: str, target: str) -> int:
        now_ts = int(time.time())
        with self.connect() as conn:
            row = conn.execute("SELECT resend_available_at FROM otp_verifications WHERE channel = ? AND target = ?", (channel, target)).fetchone()
            if row and now_ts < int(row["resend_available_at"]):
                return int(row["resend_available_at"]) - now_ts
        return 0

    def save_otp(self, channel: str, target: str, otp_hash: str, ttl_seconds: int = 600, cooldown_seconds: int = 60) -> None:
        now_ts = int(time.time())
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO otp_verifications (channel, target, otp_hash, attempts, max_attempts, expires_at, resend_available_at, verified, created_at)
                VALUES (?, ?, ?, 0, 5, ?, ?, 0, ?)
                ON CONFLICT(channel, target) DO UPDATE SET
                    otp_hash = excluded.otp_hash,
                    attempts = 0,
                    expires_at = excluded.expires_at,
                    resend_available_at = excluded.resend_available_at,
                    verified = 0,
                    created_at = excluded.created_at
            """, (channel, target, otp_hash, now_ts + ttl_seconds, now_ts + cooldown_seconds, _now_iso()))

    def verify_otp_record(self, channel: str, target: str, input_hash: str) -> Tuple[bool, str]:
        now_ts = int(time.time())
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM otp_verifications WHERE channel = ? AND target = ?", (channel, target)).fetchone()
            if not row:
                return False, "No OTP requested for this target. Please request an OTP first."
            if int(row["verified"]) == 1:
                return True, "Already verified."
            if int(row["attempts"]) >= int(row["max_attempts"]):
                return False, "Too many failed attempts. Please request a new OTP."
            if now_ts > int(row["expires_at"]):
                return False, "OTP expired. Please resend OTP."
            if input_hash != row["otp_hash"]:
                conn.execute("UPDATE otp_verifications SET attempts = attempts + 1 WHERE channel = ? AND target = ?", (channel, target))
                return False, "Invalid OTP code. Please check and try again."
            conn.execute("UPDATE otp_verifications SET verified = 1 WHERE channel = ? AND target = ?", (channel, target))
            return True, "Verified successfully!"

    def is_otp_verified(self, channel: str, target: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT verified FROM otp_verifications WHERE channel = ? AND target = ?", (channel, target)).fetchone()
            return bool(row and int(row["verified"]) == 1)

    # --- AUTHENTICATION ---
    def authenticate_user(self, login_id: str, password: str, requested_tab: Optional[str] = None) -> Tuple[bool, Any]:
        if not login_id or not password:
            return False, "Please enter both login ID and password."

        trimmed = login_id.strip()
        clean = trimmed.lower()
        clean_mob = "".join(ch for ch in trimmed if ch.isdigit())[-10:]

        with self.connect() as conn:
            candidates = conn.execute("SELECT * FROM users WHERE deleted_at IS NULL").fetchall()
            matched_user = None

            for u in candidates:
                role = u["role_code"]
                if requested_tab == "WORKER" and role != "WORKER":
                    continue
                if requested_tab == "COMPANY" and role == "WORKER":
                    continue

                if (
                    (u["email"] and u["email"].lower() == clean)
                    or (u["mobile"] and (u["mobile"] == trimmed or (len(clean_mob) == 10 and u["mobile"] == clean_mob)))
                ):
                    matched_user = u
                    break

                if role in ("COMPANY_ADMIN", "HR_ADMIN", "ACCOUNTANT", "PROJECT_MANAGER", "SITE_SUPERVISOR") and u["company_id"]:
                    comp = conn.execute("SELECT id, name, owner_name FROM companies WHERE id = ?", (u["company_id"],)).fetchone()
                    if comp and (comp["id"].lower() == clean or (comp["owner_name"] and comp["owner_name"].lower() == clean)):
                        matched_user = u
                        break

                if role == "WORKER":
                    w = conn.execute("SELECT id, employee_code FROM workers WHERE user_id = ? AND deleted_at IS NULL", (u["id"],)).fetchone()
                    if w and (w["employee_code"].lower() == clean or w["id"].lower() == clean):
                        matched_user = u
                        break

            if not matched_user:
                if len(candidates) == 0:
                    return False, "No user accounts exist in this server database yet. Configure Supabase PostgreSQL / SUPER_ADMIN env vars or register a Company Account first."
                return False, "Invalid credentials. Please check your login ID or password."

            if not verify_password(password, matched_user["password_hash"]):
                return False, "Invalid credentials. Please check your login ID or password."

            if matched_user["status"] == "PENDING":
                return False, "Your account status is PENDING approval. Access denied."
            if matched_user["status"] in ("INACTIVE", "BLOCKED"):
                return False, "Your account has been deactivated or blocked."

            comp_name = "THEKEDAR PRO Platform"
            if matched_user["company_id"]:
                comp = conn.execute("SELECT name, status FROM companies WHERE id = ? AND deleted_at IS NULL", (matched_user["company_id"],)).fetchone()
                if not comp:
                    return False, "Associated company not found."
                if comp["status"] == "BLOCKED":
                    return False, "Your company account has been blocked by Platform Super Admin."
                comp_name = comp["name"]

            worker_id = None
            emp_code = None
            if matched_user["role_code"] == "WORKER":
                w = conn.execute("SELECT id, employee_code, status FROM workers WHERE user_id = ? AND deleted_at IS NULL", (matched_user["id"],)).fetchone()
                if not w or w["status"] == "INACTIVE":
                    return False, "Worker account is inactive or unavailable."
                if w["status"] == "PENDING":
                    return False, "Your worker account status is PENDING approval by Company Admin."
                worker_id = w["id"]
                emp_code = w["employee_code"]

            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_now_iso(), matched_user["id"]))

            user_claims = {
                "uid": matched_user["id"],
                "role": matched_user["role_code"],
                "companyId": matched_user["company_id"] or "PLATFORM_SUPER_ADMIN",
                "companyName": comp_name,
                "workerId": worker_id,
                "employeeCode": emp_code,
                "name": matched_user["full_name"],
                "email": matched_user["email"],
                "mobile": matched_user["mobile"],
                "isFirstLogin": bool(matched_user["must_reset_password"]),
            }
            return True, user_claims

    def change_user_password(self, user_id: str, new_password: str, current_password: Optional[str] = None, skip_current_check: bool = False) -> Tuple[bool, str]:
        if not new_password or len(new_password) < 4:
            return False, "Password must be at least 4 characters long."
        with self.connect() as conn:
            u = conn.execute("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)).fetchone()
            if not u:
                return False, "User not found."
            if not skip_current_check:
                if not current_password or not verify_password(current_password, u["password_hash"]):
                    return False, "Current password is incorrect."
            conn.execute(
                "UPDATE users SET password_hash = ?, must_reset_password = 0, updated_at = ? WHERE id = ?",
                (hash_password(new_password), _now_iso(), user_id),
            )
            return True, "Password updated successfully."

    # --- COMPANY QUERIES & REGISTRATION ---
    def find_company_by_gstin(self, gstin: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM companies WHERE UPPER(gstin) = ? AND deleted_at IS NULL", (gstin.upper(),)).fetchone()
            return dict(row) if row else None

    def register_company(self, payload: Dict[str, Any]) -> Tuple[bool, Any]:
        email = str(payload.get("email") or "").strip().lower()
        ok_m, clean_mob = validate_mobile(payload.get("mobile"))
        if not ok_m:
            return False, clean_mob
        if not email or "@" not in email:
            return False, "Valid email address is required."
        password = str(payload.get("password") or "")
        if len(password) < 4:
            return False, "Password must be at least 4 characters."

        # Server-authoritative Email OTP check (unless explicitly skipped only in internal unit test setup)
        if not self.is_otp_verified("EMAIL", email):
            return False, "Email address must be verified via OTP before registering."

        gstin = payload.get("gstin")
        gstin_clean = re.sub(r"\s+", "", str(gstin)).upper() if gstin and str(gstin).strip() else None
        if gstin_clean:
            ok_g, g_res = validate_gstin_strict(gstin_clean)
            if not ok_g:
                return False, g_res
            gstin_clean = g_res

        with self.connect() as conn:
            dup = conn.execute(
                "SELECT id, email, mobile, gstin FROM companies WHERE LOWER(email) = ? OR mobile = ? OR (gstin IS NOT NULL AND UPPER(gstin) = ?)",
                (email, clean_mob, gstin_clean or ""),
            ).fetchone()
            if dup:
                if dup["email"].lower() == email:
                    return False, "A company with this email address is already registered."
                if dup["mobile"] == clean_mob:
                    return False, "A company with this mobile number is already registered."
                return False, "This GSTIN is already registered."

            company_id = (
                f"GST-{gstin_clean[:6]}-{secrets.randbelow(900) + 100}"
                if gstin_clean
                else f"COMP-{hashlib.sha256(email.encode()).hexdigest()[:6].upper()}-{clean_mob[-4:]}"
            )
            now = _now_iso()
            settings = {
                "fullDayStart": "09:00",
                "fullDayEnd": "17:00",
                "halfDayStart": "13:00",
                "closingTime": "17:00",
                "otStartTime": "17:00",
                "lateGraceMinutes": 15,
                "defaultDailyWage": int(payload.get("defaultDailyWage") or 700),
                "defaultOtRate": int(payload.get("defaultOtRate") or 100),
                "fixedHolidaysCount": 4,
                "fixedHolidayDates": [],
            }
            sub = {
                "plan": "PRO SaaS",
                "status": "ACTIVE",
                "startDate": now[:10],
                "expiryDate": "2027-12-31",
                "amount": 4999,
                "paymentStatus": "PAID",
            }
            comp_name = str(payload.get("name") or "").strip() or "Contractor Company"
            owner_name = str(payload.get("ownerName") or comp_name).strip()
            conn.execute("""
                INSERT INTO companies (
                    id, name, legal_name, trade_name, gst_status, gstin, pan, business_type,
                    owner_name, mobile, email, email_verified, phone_verified, address,
                    tagline, website, status, settings_json, subscription_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)
            """, (
                company_id, comp_name, payload.get("legalName") or comp_name,
                payload.get("tradeName") or comp_name,
                payload.get("gstStatus") or ("GST_VERIFIED" if gstin_clean else "NON_GST_REGISTERED"),
                gstin_clean, payload.get("pan"), payload.get("businessType") or "Proprietorship",
                owner_name, clean_mob, email, payload.get("address") or "Registered Business Address",
                payload.get("tagline") or "Registered Contractor Company", payload.get("website") or "",
                json.dumps(settings), json.dumps(sub), now, now,
            ))

            user_id = f"USR-{company_id}"
            conn.execute("""
                INSERT INTO users (
                    id, company_id, role_code, full_name, email, mobile, password_hash,
                    must_reset_password, status, created_at, updated_at
                ) VALUES (?, ?, 'COMPANY_ADMIN', ?, ?, ?, ?, 0, 'ACTIVE', ?, ?)
            """, (user_id, company_id, owner_name, email, clean_mob, hash_password(password), now, now))

            return True, {
                "id": company_id,
                "name": comp_name,
                "legalName": payload.get("legalName") or comp_name,
                "gstStatus": payload.get("gstStatus") or ("GST_VERIFIED" if gstin_clean else "NON_GST_REGISTERED"),
                "gstin": gstin_clean,
                "ownerName": owner_name,
                "mobile": clean_mob,
                "email": email,
                "emailVerified": True,
                "status": "ACTIVE",
                "settings": settings,
            }

    # --- FINANCIAL INTEGRITY HELPERS ---
    def is_month_finalized(self, company_id: str, year_month: str) -> bool:
        with self.connect() as conn:
            r = conn.execute(
                "SELECT 1 FROM finalized_months WHERE company_id = ? AND salary_month = ?",
                (company_id, year_month),
            ).fetchone()
            return bool(r)

    def finalize_month(self, company_id: str, year_month: str, actor_user_id: str, summary: Dict[str, Any]) -> Tuple[bool, str]:
        if self.is_month_finalized(company_id, year_month):
            return False, f"Payroll month {year_month} is already finalized and locked."
        now = _now_iso()
        with self.connect() as conn:
            workers = conn.execute(
                "SELECT * FROM workers WHERE company_id = ? AND deleted_at IS NULL",
                (company_id,),
            ).fetchall()
            comp_row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
            comp_dict = self._company_row_to_dict(comp_row) if comp_row else None
            today_ist, now_hhmm = _ist_today_hhmm()

            for w in workers:
                att_rows = conn.execute(
                    "SELECT * FROM attendance WHERE worker_id = ? AND attendance_date LIKE ?",
                    (w["id"], f"{year_month}-%"),
                ).fetchall()
                adv_rows = conn.execute(
                    "SELECT * FROM advances WHERE worker_id = ? AND advance_date LIKE ? AND status = 'APPROVED'",
                    (w["id"], f"{year_month}-%"),
                ).fetchall()
                hol_rows = conn.execute(
                    "SELECT holiday_date FROM holidays WHERE company_id = ? AND is_paid = 1 AND holiday_date LIKE ?",
                    (company_id, f"{year_month}-%"),
                ).fetchall()
                sal = calculate_monthly_salary(
                    dict(w), comp_dict, [dict(r) for r in att_rows], [dict(r) for r in adv_rows],
                    year_month, holiday_dates=[r["holiday_date"] for r in hol_rows],
                    today_ist_str=today_ist, now_ist_hhmm=now_hhmm,
                )
                rec_id = f"SAL-{year_month}-{w['id']}"
                conn.execute("""
                    INSERT INTO salary_records (
                        id, company_id, worker_id, salary_month, salary_type, daily_wage, ot_rate_per_hour,
                        payable_days, ot_hours, gross_salary, advance_deducted, other_deductions, bonus_amount,
                        net_payable, payroll_status, payment_status, approved_by_user_id, finalized_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'FINALIZED', 'UNPAID', ?, ?, ?, ?)
                    ON CONFLICT(worker_id, salary_month) DO UPDATE SET
                        payable_days = excluded.payable_days,
                        ot_hours = excluded.ot_hours,
                        gross_salary = excluded.gross_salary,
                        advance_deducted = excluded.advance_deducted,
                        net_payable = excluded.net_payable,
                        payroll_status = 'FINALIZED',
                        finalized_at = excluded.finalized_at,
                        updated_at = excluded.updated_at
                """, (
                    rec_id, company_id, w["id"], year_month, sal["salaryType"],
                    sal["dailyWage"], sal["otRatePerHour"], sal["payableDays"], sal["totalOtHoursMonth"],
                    sal["totalGrossSalary"], sal["totalAdvancesDeducted"], sal["otherDeductions"],
                    sal["bonusAmount"], sal["netSalary"], actor_user_id, now, now, now,
                ))

            conn.execute("""
                INSERT INTO finalized_months (company_id, salary_month, closed_at, closed_by_user_id, summary_json)
                VALUES (?, ?, ?, ?, ?)
            """, (company_id, year_month, now, actor_user_id, json.dumps(summary)))
        return True, f"Payroll for {year_month} finalized and locked."

    def record_advance_repayment(
        self, company_id: str, advance_id: str, amount: float, mode: str,
        idempotency_key: str, actor_user_id: str, salary_record_id: Optional[str] = None, notes: str = ""
    ) -> Tuple[bool, str]:
        if amount <= 0:
            return False, "Repayment amount must be positive."
        if not idempotency_key:
            return False, "Idempotency key is required to prevent duplicate repayments."
        with self.connect() as conn:
            dup = conn.execute("SELECT id FROM advance_repayments WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if dup:
                return False, "Duplicate repayment request blocked."
            adv = conn.execute("SELECT * FROM advances WHERE id = ? AND company_id = ?", (advance_id, company_id)).fetchone()
            if not adv:
                return False, "Advance record not found."
            if adv["status"] != "APPROVED":
                return False, "Only APPROVED advances can accept repayments."
            outstanding = float(adv["outstanding_amount"])
            if amount > outstanding + 1e-6:
                return False, f"Repayment ₹{amount} exceeds outstanding advance balance ₹{outstanding}."
            new_outstanding = round(max(0.0, outstanding - amount), 2)
            new_status = "SETTLED" if new_outstanding == 0 else "APPROVED"
            today_ist, _ = _ist_today_hhmm()
            now = _now_iso()
            conn.execute("""
                INSERT INTO advance_repayments (
                    id, company_id, advance_id, worker_id, salary_record_id, amount,
                    repayment_date, repayment_mode, idempotency_key, recorded_by_user_id, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                f"REP-{secrets.token_hex(6)}", company_id, advance_id, adv["worker_id"],
                salary_record_id, amount, today_ist, mode, idempotency_key, actor_user_id, notes, now,
            ))
            conn.execute(
                "UPDATE advances SET outstanding_amount = ?, status = ?, updated_at = ? WHERE id = ?",
                (new_outstanding, new_status, now, advance_id),
            )
        return True, "Advance repayment recorded."

    def record_salary_payment(
        self, company_id: str, salary_record_id: str, amount: float, mode: str,
        idempotency_key: str, actor_user_id: str, tx_ref: str = "", notes: str = ""
    ) -> Tuple[bool, str]:
        if amount <= 0:
            return False, "Payment amount must be positive."
        if not idempotency_key:
            return False, "Idempotency key is required to prevent duplicate salary payments."
        with self.connect() as conn:
            dup = conn.execute("SELECT id FROM salary_payments WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if dup:
                return False, "Duplicate salary payment blocked."
            rec = conn.execute("SELECT * FROM salary_records WHERE id = ? AND company_id = ?", (salary_record_id, company_id)).fetchone()
            if not rec:
                return False, "Salary record not found."
            if rec["payroll_status"] not in ("APPROVED", "FINALIZED", "PAID"):
                return False, "Salary must be approved or finalized before payment."
            paid_sum = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS total FROM salary_payments WHERE salary_record_id = ?",
                (salary_record_id,),
            ).fetchone()["total"]
            net_payable = float(rec["net_payable"])
            if float(paid_sum) + amount > net_payable + 1e-6:
                return False, f"Payment ₹{amount} exceeds remaining payable salary ₹{round(net_payable - float(paid_sum), 2)}."

            new_paid_total = float(paid_sum) + amount
            new_pay_status = "PAID" if abs(new_paid_total - net_payable) < 0.01 else "PARTIAL"
            new_payroll_status = "PAID" if new_pay_status == "PAID" else rec["payroll_status"]
            today_ist, _ = _ist_today_hhmm()
            now = _now_iso()
            conn.execute("""
                INSERT INTO salary_payments (
                    id, company_id, salary_record_id, worker_id, amount, payment_date,
                    payment_mode, transaction_ref, idempotency_key, paid_by_user_id, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                f"PAY-{secrets.token_hex(6)}", company_id, salary_record_id, rec["worker_id"],
                amount, today_ist, mode, tx_ref, idempotency_key, actor_user_id, notes, now,
            ))
            conn.execute(
                "UPDATE salary_records SET payment_status = ?, payroll_status = ?, updated_at = ? WHERE id = ?",
                (new_pay_status, new_payroll_status, now, salary_record_id),
            )
        return True, "Salary payment recorded."

    # --- TENANT-SCOPED STORE VIEW (COMPATIBLE WITH EXISTING SPA WITHOUT LEAKING SECRETS) ---
    def _company_row_to_dict(self, r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": r["id"],
            "name": r["name"],
            "legalName": r["legal_name"],
            "tradeName": r["trade_name"],
            "gstStatus": r["gst_status"],
            "gstin": r["gstin"],
            "pan": r["pan"],
            "businessType": r["business_type"],
            "ownerName": r["owner_name"],
            "mobile": r["mobile"],
            "email": r["email"],
            "emailVerified": bool(r["email_verified"]),
            "address": r["address"],
            "logoUrl": r["logo_url"],
            "stampUrl": r["stamp_url"],
            "tagline": r["tagline"],
            "website": r["website"],
            "createdAt": r["created_at"],
            "status": r["status"],
            "settings": json.loads(r["settings_json"] or "{}"),
            "subscription": json.loads(r["subscription_json"] or "{}"),
        }

    def get_scoped_store(self, user_claims: Dict[str, Any]) -> Dict[str, Any]:
        """Return strictly role- & tenant-scoped store payload; NEVER includes password_hash."""
        role = user_claims.get("role")
        cid = user_claims.get("companyId")
        wid = user_claims.get("workerId")

        with self.connect() as conn:
            if role == "SUPER_ADMIN":
                comp_rows = conn.execute("SELECT * FROM companies WHERE deleted_at IS NULL").fetchall()
                worker_rows = conn.execute("SELECT w.*, wp.address, wp.documents_note, u.must_reset_password FROM workers w LEFT JOIN worker_profiles wp ON wp.worker_id=w.id LEFT JOIN users u ON u.id=w.user_id WHERE w.deleted_at IS NULL").fetchall()
                att_rows = conn.execute("SELECT * FROM attendance").fetchall()
                adv_rows = conn.execute("SELECT * FROM advances").fetchall()
                ot_rows = conn.execute("SELECT * FROM overtime_requests").fetchall()
                hol_rows = conn.execute("SELECT * FROM holidays").fetchall()
                code_rows = conn.execute("SELECT * FROM registration_codes").fetchall()
                fin_rows = conn.execute("SELECT * FROM finalized_months").fetchall()
            elif role == "WORKER":
                comp_rows = conn.execute("SELECT * FROM companies WHERE id = ? AND deleted_at IS NULL", (cid,)).fetchall()
                worker_rows = conn.execute("SELECT w.*, wp.address, wp.documents_note, u.must_reset_password FROM workers w LEFT JOIN worker_profiles wp ON wp.worker_id=w.id LEFT JOIN users u ON u.id=w.user_id WHERE w.id = ? AND w.company_id = ? AND w.deleted_at IS NULL", (wid, cid)).fetchall()
                att_rows = conn.execute("SELECT * FROM attendance WHERE worker_id = ? AND company_id = ?", (wid, cid)).fetchall()
                adv_rows = conn.execute("SELECT * FROM advances WHERE worker_id = ? AND company_id = ?", (wid, cid)).fetchall()
                ot_rows = conn.execute("SELECT * FROM overtime_requests WHERE worker_id = ? AND company_id = ?", (wid, cid)).fetchall()
                hol_rows = conn.execute("SELECT * FROM holidays WHERE company_id = ?", (cid,)).fetchall()
                code_rows = []
                fin_rows = conn.execute("SELECT * FROM finalized_months WHERE company_id = ?", (cid,)).fetchall()
            else:
                comp_rows = conn.execute("SELECT * FROM companies WHERE id = ? AND deleted_at IS NULL", (cid,)).fetchall()
                worker_rows = conn.execute("SELECT w.*, wp.address, wp.documents_note, u.must_reset_password FROM workers w LEFT JOIN worker_profiles wp ON wp.worker_id=w.id LEFT JOIN users u ON u.id=w.user_id WHERE w.company_id = ? AND w.deleted_at IS NULL", (cid,)).fetchall()
                att_rows = conn.execute("SELECT * FROM attendance WHERE company_id = ?", (cid,)).fetchall()
                adv_rows = conn.execute("SELECT * FROM advances WHERE company_id = ?", (cid,)).fetchall()
                ot_rows = conn.execute("SELECT * FROM overtime_requests WHERE company_id = ?", (cid,)).fetchall()
                hol_rows = conn.execute("SELECT * FROM holidays WHERE company_id = ?", (cid,)).fetchall()
                code_rows = conn.execute("SELECT * FROM registration_codes WHERE company_id = ?", (cid,)).fetchall()
                fin_rows = conn.execute("SELECT * FROM finalized_months WHERE company_id = ?", (cid,)).fetchall()

            return {
                "companies": [self._company_row_to_dict(r) for r in comp_rows],
                "workers": [{
                    "id": r["id"],
                    "companyId": r["company_id"],
                    "fullName": r["full_name"],
                    "workerId": r["employee_code"],
                    "mobile": r["mobile"],
                    "email": r["email"],
                    "isFirstLogin": bool(r["must_reset_password"]),
                    "address": r["address"] or "",
                    "joiningDate": r["joining_date"],
                    "jobRole": r["job_role"],
                    "department": r["department"],
                    "unit": r["unit"],
                    "salaryType": r["salary_type"],
                    "dailyWage": r["daily_wage"],
                    "otRatePerHour": r["ot_rate_per_hour"],
                    "status": r["status"],
                    "joinedCode": r["registration_code"],
                    "documents": r["documents_note"] or "",
                } for r in worker_rows],
                "attendance": [{
                    "id": r["id"],
                    "companyId": r["company_id"],
                    "workerId": r["worker_id"],
                    "date": r["attendance_date"],
                    "checkIn": r["check_in"],
                    "checkOut": r["check_out"],
                    "otHours": r["ot_hours"],
                    "ot_approved": bool(r["ot_approved"]),
                    "otStatus": r["ot_status"],
                    "status": r["status"],
                    "workLocation": r["work_location"],
                    "workNote": r["work_note"],
                } for r in att_rows],
                "advances": [{
                    "id": r["id"],
                    "companyId": r["company_id"],
                    "workerId": r["worker_id"],
                    "workerName": r["worker_name"],
                    "amount": r["amount"],
                    "outstandingAmount": r["outstanding_amount"],
                    "date": r["advance_date"],
                    "reason": r["reason"],
                    "note": r["reason"],
                    "remarks": r["reason"],
                    "status": r["status"],
                } for r in adv_rows],
                "otRequests": [{
                    "id": r["id"],
                    "companyId": r["company_id"],
                    "workerId": r["worker_id"],
                    "workerName": r["worker_name"],
                    "date": r["ot_date"],
                    "hours": r["hours"],
                    "startTime": r["start_time"],
                    "endTime": r["end_time"],
                    "reason": r["reason"],
                    "status": r["status"],
                    "createdAt": r["created_at"],
                } for r in ot_rows],
                "companyAnnouncements": [{
                    "id": r["id"],
                    "companyId": r["company_id"],
                    "title": r["title"],
                    "date": r["holiday_date"],
                    "type": r["notice_type"],
                    "message": r["message"],
                    "createdAt": r["created_at"],
                } for r in hol_rows],
                "codes": [{
                    "code": r["code"],
                    "companyId": r["company_id"],
                    "linkedWorkerId": r["linked_worker_id"],
                    "status": r["status"],
                    "usedByWorkerId": r["used_by_worker_id"],
                    "usedByName": r["used_by_name"],
                    "createdAt": r["created_at"],
                } for r in code_rows],
                "finalizedMonths": [{
                    "companyId": r["company_id"],
                    "month": r["salary_month"],
                    "closedAt": r["closed_at"],
                    "summary": json.loads(r["summary_json"] or "{}"),
                } for r in fin_rows],
            }

    def sync_scoped_store(self, user_claims: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[bool, str]:
        """
        Authenticated, tenant-scoped persistence bridge for existing SPA modules.
        - Rejects cross-company tampering
        - Refuses silent modifications to finalized months
        - Never trusts client passwords or deletes companies implicitly
        """
        role = user_claims.get("role")
        cid = user_claims.get("companyId")
        wid = user_claims.get("workerId")
        now = _now_iso()

        with self.connect() as conn:
            if role == "WORKER":
                # Workers may only persist their own attendance (not finalized months) and own OT requests
                for a in payload.get("attendance", []):
                    if a.get("workerId") != wid or a.get("companyId") != cid:
                        continue
                    ym = str(a.get("date") or "")[:7]
                    if self.is_month_finalized(cid, ym):
                        return False, f"Month {ym} is finalized and locked."
                    conn.execute("""
                        INSERT INTO attendance (
                            id, company_id, worker_id, attendance_date, check_in, check_out, status,
                            ot_hours, ot_approved, work_location, work_note, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                        ON CONFLICT(worker_id, attendance_date) DO UPDATE SET
                            check_in = COALESCE(attendance.check_in, excluded.check_in),
                            check_out = excluded.check_out,
                            status = excluded.status,
                            work_location = excluded.work_location,
                            work_note = excluded.work_note,
                            updated_at = excluded.updated_at
                    """, (
                        a.get("id") or f"ATT-{a.get('date')}-{wid}", cid, wid, a.get("date"),
                        a.get("checkIn"), a.get("checkOut"), a.get("status") or "PRESENT",
                        a.get("workLocation") or "", a.get("workNote") or "", now, now,
                    ))
                for ot in payload.get("otRequests", []):
                    if ot.get("workerId") != wid or ot.get("companyId") != cid:
                        continue
                    conn.execute("""
                        INSERT OR IGNORE INTO overtime_requests (
                            id, company_id, worker_id, worker_name, ot_date, hours, start_time, end_time, reason, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
                    """, (
                        ot.get("id") or f"OT-{secrets.token_hex(5)}", cid, wid, ot.get("workerName") or "",
                        ot.get("date"), float(ot.get("hours") or 1), ot.get("startTime") or "17:00",
                        ot.get("endTime") or "20:00", ot.get("reason") or "Overtime", ot.get("createdAt") or now,
                    ))
                return True, "Worker records synced."

            # Company-scoped admin sync (or Super Admin across companies)
            allowed_company_ids = (
                [c["id"] for c in conn.execute("SELECT id FROM companies WHERE deleted_at IS NULL").fetchall()]
                if role == "SUPER_ADMIN"
                else [cid]
            )

            for c in payload.get("companies", []):
                if c.get("id") not in allowed_company_ids:
                    continue
                if role == "SUPER_ADMIN":
                    conn.execute(
                        "UPDATE companies SET status = ?, subscription_json = ?, updated_at = ? WHERE id = ?",
                        (c.get("status") or "ACTIVE", json.dumps(c.get("subscription") or {}), now, c["id"]),
                    )
                else:
                    existing_c = conn.execute("SELECT gstin FROM companies WHERE id = ?", (c["id"],)).fetchone()
                    new_gstin = re.sub(r"\s+", "", str(c.get("gstin"))).upper() if (c.get("gstin") and str(c.get("gstin")).strip()) else None
                    if new_gstin and (not existing_c or (existing_c["gstin"] or "").upper() != new_gstin):
                        ok_g, g_res = validate_gstin_strict(new_gstin)
                        if not ok_g:
                            return False, g_res
                        new_gstin = g_res
                    conn.execute("""
                        UPDATE companies SET
                            name = ?, legal_name = ?, address = ?, mobile = ?, email = ?, gstin = ?,
                            website = ?, tagline = ?, logo_url = ?, stamp_url = ?, settings_json = ?, updated_at = ?
                        WHERE id = ?
                    """, (
                        c.get("name"), c.get("legalName") or c.get("name"), c.get("address") or "",
                        c.get("mobile") or "", c.get("email") or "", new_gstin,
                        c.get("website") or "", c.get("tagline") or "", c.get("logoUrl"), c.get("stampUrl"),
                        json.dumps(c.get("settings") or {}), now, c["id"],
                    ))

            if role in ("SUPER_ADMIN", "COMPANY_ADMIN", "HR_ADMIN"):
                for w in payload.get("workers", []):
                    w_cid = w.get("companyId")
                    if w_cid not in allowed_company_ids:
                        continue
                    ok_m, clean_m = validate_mobile(w.get("mobile"))
                    if not ok_m:
                        continue
                    existing_w = conn.execute("SELECT id, user_id FROM workers WHERE id = ? AND company_id = ?", (w["id"], w_cid)).fetchone()
                    if existing_w:
                        conn.execute("""
                            UPDATE workers SET
                                employee_code = ?, full_name = ?, mobile = ?, email = ?,
                                job_role = ?, department = ?, unit = ?, salary_type = ?,
                                daily_wage = ?, ot_rate_per_hour = ?, status = ?, registration_code = ?, updated_at = ?
                            WHERE id = ? AND company_id = ?
                        """, (
                            w.get("workerId") or w["id"], w.get("fullName"), clean_m, w.get("email") or "",
                            w.get("jobRole") or "Worker", w.get("department") or "General",
                            w.get("unit") or "Site A", w.get("salaryType") or "DAILY",
                            float(w.get("dailyWage") or 700), float(w.get("otRatePerHour") or 100),
                            w.get("status") or "ACTIVE", w.get("joinedCode"), now, w["id"], w_cid,
                        ))
                        if existing_w["user_id"]:
                            conn.execute("UPDATE users SET status = ?, full_name = ?, mobile = ?, updated_at = ? WHERE id = ?",
                                         (w.get("status") or "ACTIVE", w.get("fullName"), clean_m, now, existing_w["user_id"]))
                    else:
                        w_uid = f"USR-{w['id']}"
                        pwd_to_hash = w.get("_initialPassword") or "password123"
                        conn.execute("""
                            INSERT OR IGNORE INTO users (
                                id, company_id, role_code, full_name, email, mobile, password_hash,
                                must_reset_password, status, created_at, updated_at
                            ) VALUES (?, ?, 'WORKER', ?, ?, ?, ?, 1, ?, ?, ?)
                        """, (
                            w_uid, w_cid, w.get("fullName"), w.get("email") or f"{clean_m}@worker.com",
                            clean_m, hash_password(pwd_to_hash), w.get("status") or "ACTIVE", now, now,
                        ))
                        conn.execute("""
                            INSERT INTO workers (
                                id, company_id, user_id, employee_code, full_name, mobile, email,
                                job_role, department, unit, salary_type, daily_wage, ot_rate_per_hour,
                                joining_date, status, registration_code, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            w["id"], w_cid, w_uid, w.get("workerId") or w["id"], w.get("fullName"),
                            clean_m, w.get("email") or "", w.get("jobRole") or "Worker",
                            w.get("department") or "General", w.get("unit") or "Site A",
                            w.get("salaryType") or "DAILY", float(w.get("dailyWage") or 700),
                            float(w.get("otRatePerHour") or 100), w.get("joiningDate") or now[:10],
                            w.get("status") or "ACTIVE", w.get("joinedCode"), now, now,
                        ))
                        conn.execute(
                            "INSERT OR IGNORE INTO worker_profiles (worker_id, company_id, address, documents_note, updated_at) VALUES (?, ?, ?, ?, ?)",
                            (w["id"], w_cid, w.get("address") or "", w.get("documents") or "", now),
                        )

            for a in payload.get("attendance", []):
                a_cid = a.get("companyId")
                if a_cid not in allowed_company_ids:
                    continue
                ym = str(a.get("date") or "")[:7]
                if self.is_month_finalized(a_cid, ym):
                    continue
                conn.execute("""
                    INSERT INTO attendance (
                        id, company_id, worker_id, attendance_date, check_in, check_out,
                        status, ot_hours, ot_approved, ot_status, work_location, work_note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(worker_id, attendance_date) DO UPDATE SET
                        check_in = excluded.check_in,
                        check_out = excluded.check_out,
                        status = excluded.status,
                        ot_hours = excluded.ot_hours,
                        ot_approved = excluded.ot_approved,
                        ot_status = excluded.ot_status,
                        work_location = excluded.work_location,
                        work_note = excluded.work_note,
                        updated_at = excluded.updated_at
                """, (
                    a.get("id") or f"ATT-{a.get('date')}-{a.get('workerId')}", a_cid, a.get("workerId"),
                    a.get("date"), a.get("checkIn"), a.get("checkOut"), a.get("status") or "PENDING",
                    float(a.get("otHours") or 0), 1 if float(a.get("otHours") or 0) > 0 else 0,
                    a.get("otStatus"), a.get("workLocation") or "", a.get("workNote") or "", now, now,
                ))

            for adv in payload.get("advances", []):
                adv_cid = adv.get("companyId")
                if adv_cid not in allowed_company_ids:
                    continue
                ym = str(adv.get("date") or "")[:7]
                if self.is_month_finalized(adv_cid, ym):
                    continue
                amt = float(adv.get("amount") or 0)
                if amt <= 0:
                    continue
                st = str(adv.get("status") or "APPROVED").upper()
                conn.execute("""
                    INSERT OR IGNORE INTO advances (
                        id, company_id, worker_id, worker_name, amount, outstanding_amount,
                        advance_date, reason, status, idempotency_key, approved_by_user_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    adv["id"], adv_cid, adv["workerId"], adv.get("workerName") or "",
                    amt, amt if st == "APPROVED" else 0.0, adv.get("date") or now[:10],
                    adv.get("reason") or "Advance", st, f"SYNC-{adv['id']}",
                    user_claims.get("uid") if st == "APPROVED" else None, now, now,
                ))

            for ot in payload.get("otRequests", []):
                if ot.get("companyId") not in allowed_company_ids:
                    continue
                conn.execute("""
                    INSERT INTO overtime_requests (
                        id, company_id, worker_id, worker_name, ot_date, hours, start_time, end_time, reason, status, approved_by_user_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET status = excluded.status, approved_by_user_id = excluded.approved_by_user_id
                """, (
                    ot["id"], ot["companyId"], ot["workerId"], ot.get("workerName") or "",
                    ot["date"], float(ot.get("hours") or 0), ot.get("startTime") or "17:00",
                    ot.get("endTime") or "20:00", ot.get("reason") or "", ot.get("status") or "PENDING",
                    user_claims.get("uid"), ot.get("createdAt") or now,
                ))

            for ann in payload.get("companyAnnouncements", []):
                if ann.get("companyId") not in allowed_company_ids:
                    continue
                conn.execute("""
                    INSERT INTO holidays (
                        id, company_id, title, holiday_date, notice_type, is_paid, message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        title = excluded.title, holiday_date = excluded.holiday_date,
                        notice_type = excluded.notice_type, is_paid = excluded.is_paid,
                        message = excluded.message, updated_at = excluded.updated_at
                """, (
                    ann["id"], ann["companyId"], ann.get("title") or "Holiday", ann.get("date"),
                    ann.get("type") or "PAID_HOLIDAY", 1 if (ann.get("type") or "PAID_HOLIDAY") == "PAID_HOLIDAY" else 0,
                    ann.get("message") or "", ann.get("createdAt") or now, now,
                ))

            for cd in payload.get("codes", []):
                if cd.get("companyId") not in allowed_company_ids:
                    continue
                conn.execute("""
                    INSERT OR IGNORE INTO registration_codes (
                        code, company_id, linked_worker_id, status, used_by_worker_id, used_by_name, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    cd["code"], cd["companyId"], cd.get("linkedWorkerId"), cd.get("status") or "UNUSED",
                    cd.get("usedByWorkerId"), cd.get("usedByName"), cd.get("createdAt") or now,
                ))
        return True, "Scoped store synchronized."

    def delete_company_by_id(self, company_id: str) -> Tuple[bool, str]:
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM companies WHERE id = ?", (company_id,)).fetchone()
            if not row:
                return False, "Company not found."
            conn.execute("DELETE FROM companies WHERE id = ?", (company_id,))
        return True, "Company deleted."

    def delete_worker_by_id(self, company_id: str, worker_id: str) -> Tuple[bool, str]:
        with self.connect() as conn:
            row = conn.execute("SELECT id, user_id FROM workers WHERE id = ? AND company_id = ?", (worker_id, company_id)).fetchone()
            if not row:
                return False, "Worker not found."
            conn.execute("DELETE FROM workers WHERE id = ? AND company_id = ?", (worker_id, company_id))
            if row["user_id"]:
                conn.execute("DELETE FROM users WHERE id = ?", (row["user_id"],))
        return True, "Worker deleted."

    # --- OAUTH CONNECTIONS (ENCRYPTED TOKENS ONLY) ---
    def save_oauth_connection(
        self,
        company_id: str,
        service_name: str,
        provider: str,
        account_email: str,
        scopes: str,
        access_token_enc: str,
        refresh_token_enc: Optional[str],
        expires_at: int,
    ) -> None:
        now = _now_iso()
        cid = company_id or "PLATFORM_GLOBAL"
        conn_id = f"OAUTH-{cid}-{service_name}"
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT refresh_token_enc FROM oauth_connections WHERE company_id = ? AND service_name = ?",
                (cid, service_name),
            ).fetchone()
            final_refresh = refresh_token_enc or (existing["refresh_token_enc"] if existing else "")
            conn.execute("""
                INSERT INTO oauth_connections (
                    id, company_id, service_name, provider, account_email, scopes,
                    access_token_enc, refresh_token_enc, token_expires_at, status,
                    last_verified_at, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'CONNECTED', ?, NULL, ?, ?)
                ON CONFLICT(company_id, service_name) DO UPDATE SET
                    account_email = excluded.account_email,
                    scopes = excluded.scopes,
                    access_token_enc = excluded.access_token_enc,
                    refresh_token_enc = COALESCE(NULLIF(excluded.refresh_token_enc, ''), oauth_connections.refresh_token_enc),
                    token_expires_at = excluded.token_expires_at,
                    status = 'CONNECTED',
                    last_verified_at = excluded.last_verified_at,
                    last_error = NULL,
                    updated_at = excluded.updated_at
            """, (conn_id, cid, service_name, provider, account_email, scopes, access_token_enc, final_refresh, expires_at, now, now, now))

    def get_oauth_connection(self, company_id: Optional[str], service_name: str) -> Optional[Dict[str, Any]]:
        cid = company_id or "PLATFORM_GLOBAL"
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM oauth_connections WHERE company_id = ? AND service_name = ?",
                (cid, service_name),
            ).fetchone()
            if not row and cid != "PLATFORM_GLOBAL":
                row = conn.execute(
                    "SELECT * FROM oauth_connections WHERE service_name = ? AND status = 'CONNECTED' ORDER BY updated_at DESC LIMIT 1",
                    (service_name,),
                ).fetchone()
            return dict(row) if row else None

    def update_oauth_tokens(
        self, conn_id: str, access_token_enc: str, expires_at: int, error_msg: Optional[str] = None
    ) -> None:
        now = _now_iso()
        with self.connect() as conn:
            if error_msg:
                conn.execute(
                    "UPDATE oauth_connections SET status = 'ERROR', last_error = ?, updated_at = ? WHERE id = ?",
                    (error_msg, now, conn_id),
                )
            else:
                conn.execute(
                    "UPDATE oauth_connections SET access_token_enc = ?, token_expires_at = ?, status = 'CONNECTED', last_verified_at = ?, last_error = NULL, updated_at = ? WHERE id = ?",
                    (access_token_enc, expires_at, now, now, conn_id),
                )

    def disconnect_oauth_connection(self, company_id: Optional[str], service_name: str) -> None:
        cid = company_id or "PLATFORM_GLOBAL"
        now = _now_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE oauth_connections SET access_token_enc = '', refresh_token_enc = '', status = 'DISCONNECTED', last_error = NULL, updated_at = ? WHERE company_id = ? AND service_name = ?",
                (now, cid, service_name),
            )

    # --- WHATSAPP TEMPLATES & MESSAGE LOGS ---
    def list_whatsapp_templates(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM whatsapp_templates ORDER BY event_key").fetchall()
            return [dict(r) for r in rows]

    def upsert_whatsapp_template(self, event_key: str, template_name: str, language_code: str = "en", approval_status: str = "PENDING_META_APPROVAL") -> None:
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO whatsapp_templates (event_key, template_name, language_code, category, description, sample_params_json, approval_status, updated_at)
                VALUES (?, ?, ?, 'UTILITY', 'Custom template', '[]', ?, ?)
                ON CONFLICT(event_key) DO UPDATE SET
                    template_name = excluded.template_name,
                    language_code = excluded.language_code,
                    approval_status = excluded.approval_status,
                    updated_at = excluded.updated_at
            """, (event_key, template_name, language_code, approval_status, now))

    def get_whatsapp_template(self, event_key: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM whatsapp_templates WHERE event_key = ?", (event_key,)).fetchone()
            return dict(row) if row else None

    def log_whatsapp_message(
        self,
        company_id: Optional[str],
        recipient_mobile: str,
        template_name: str,
        delivery_status: str,
        event_key: str = "",
        worker_id: Optional[str] = None,
        wa_message_id: Optional[str] = None,
        retry_count: int = 0,
        last_error: Optional[str] = None,
        params: Optional[List[Any]] = None,
    ) -> str:
        msg_id = f"WAM-{secrets.token_hex(6).upper()}"
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO whatsapp_messages (
                    id, company_id, worker_id, event_key, template_name, recipient_mobile,
                    wa_message_id, delivery_status, retry_count, last_error, params_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                msg_id, company_id, worker_id, event_key, template_name, recipient_mobile,
                wa_message_id, delivery_status, retry_count, last_error, json.dumps(params or []), now, now,
            ))
        return msg_id

    def update_whatsapp_message_status(
        self,
        wa_message_id: Optional[str] = None,
        msg_id: Optional[str] = None,
        delivery_status: str = "SENT",
        last_error: Optional[str] = None,
        retry_increment: int = 0,
        new_wa_message_id: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        with self.connect() as conn:
            if msg_id:
                conn.execute("""
                    UPDATE whatsapp_messages SET
                        delivery_status = ?,
                        last_error = ?,
                        retry_count = retry_count + ?,
                        wa_message_id = COALESCE(?, wa_message_id),
                        updated_at = ?
                    WHERE id = ?
                """, (delivery_status, last_error, retry_increment, new_wa_message_id, now, msg_id))
            elif wa_message_id:
                conn.execute("""
                    UPDATE whatsapp_messages SET delivery_status = ?, last_error = ?, updated_at = ? WHERE wa_message_id = ?
                """, (delivery_status, last_error, now, wa_message_id))

    def get_whatsapp_message(self, msg_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM whatsapp_messages WHERE id = ?", (msg_id,)).fetchone()
            return dict(row) if row else None

    def list_whatsapp_messages(self, company_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if company_id:
                rows = conn.execute("SELECT * FROM whatsapp_messages WHERE company_id = ? ORDER BY created_at DESC LIMIT ?", (company_id, limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM whatsapp_messages ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    # --- EMAIL LOGS ---
    def log_email_dispatch(
        self,
        company_id: Optional[str],
        recipient_email: str,
        template_type: str,
        subject: str,
        provider: str,
        delivery_status: str,
        provider_message_id: Optional[str] = None,
        attachment_name: Optional[str] = None,
        entity_ref: Optional[str] = None,
        retry_count: int = 0,
        last_error: Optional[str] = None,
    ) -> str:
        eid = f"EML-{secrets.token_hex(6).upper()}"
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO email_logs (
                    id, company_id, recipient_email, template_type, subject, provider,
                    provider_message_id, has_attachment, attachment_name, entity_ref,
                    delivery_status, retry_count, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                eid, company_id, recipient_email, template_type, subject, provider,
                provider_message_id, 1 if attachment_name else 0, attachment_name, entity_ref,
                delivery_status, retry_count, last_error, now, now,
            ))
        return eid

    def get_email_log(self, log_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM email_logs WHERE id = ?", (log_id,)).fetchone()
            return dict(row) if row else None

    def update_email_log(self, log_id: str, delivery_status: str, provider_message_id: Optional[str] = None, last_error: Optional[str] = None, retry_increment: int = 0) -> None:
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                UPDATE email_logs SET
                    delivery_status = ?,
                    provider_message_id = COALESCE(?, provider_message_id),
                    last_error = ?,
                    retry_count = retry_count + ?,
                    updated_at = ?
                WHERE id = ?
            """, (delivery_status, provider_message_id, last_error, retry_increment, now, log_id))

    def list_email_logs(self, company_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if company_id:
                rows = conn.execute("SELECT * FROM email_logs WHERE company_id = ? ORDER BY created_at DESC LIMIT ?", (company_id, limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM email_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    # --- API REQUEST & WEBHOOK EVENT LOGS ---
    def log_integration_api_call(
        self,
        service_name: str,
        provider_name: str,
        endpoint: str,
        http_status: int,
        latency_ms: int,
        success: bool,
        retry_count: int = 0,
        rate_limited: bool = False,
        error_summary: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> None:
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO integration_api_logs (
                    id, company_id, service_name, provider_name, endpoint, http_status,
                    latency_ms, retry_count, rate_limited, success, error_summary, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                f"APILOG-{secrets.token_hex(6).upper()}", company_id, service_name, provider_name,
                endpoint[:160], int(http_status), int(latency_ms), int(retry_count),
                1 if rate_limited else 0, 1 if success else 0, (error_summary or "")[:300] or None, now,
            ))

    def list_integration_api_logs(self, service_name: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if service_name:
                rows = conn.execute("SELECT * FROM integration_api_logs WHERE service_name = ? ORDER BY created_at DESC LIMIT ?", (service_name, limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM integration_api_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def log_webhook_event(self, source: str, event_type: str, signature_valid: bool, processed: bool, summary: Dict[str, Any]) -> str:
        wid = f"WHK-{secrets.token_hex(6).upper()}"
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO webhook_events (id, source, event_type, signature_valid, processed, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (wid, source, event_type, 1 if signature_valid else 0, 1 if processed else 0, json.dumps(summary), _now_iso()))
        return wid

    def list_webhook_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM webhook_events ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    # --- CLIENTS & GST INVOICES ---
    def create_client(self, company_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        cid = f"CLI-{secrets.token_hex(5).upper()}"
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO clients (id, company_id, name, gstin, email, mobile, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (cid, company_id, payload.get("name", "").strip(), (payload.get("gstin") or "").strip().upper() or None, (payload.get("email") or "").strip(), (payload.get("mobile") or "").strip(), now))
        return {"id": cid, "companyId": company_id, "name": payload.get("name", "").strip(), "gstin": (payload.get("gstin") or "").strip().upper() or None, "email": payload.get("email") or "", "mobile": payload.get("mobile") or "", "createdAt": now}

    def list_clients(self, company_id: str) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM clients WHERE company_id = ? ORDER BY created_at DESC", (company_id,)).fetchall()
            return [dict(r) for r in rows]

    def create_gst_invoice(self, company_id: str, client_id: Optional[str], invoice_number: str, buyer_gstin: Optional[str], calc: Dict[str, Any]) -> Dict[str, Any]:
        inv_id = f"INV-{secrets.token_hex(5).upper()}"
        now = _now_iso()
        with self.connect() as conn:
            conn.execute("""
                INSERT INTO invoices (
                    id, company_id, client_id, invoice_number, taxable_amount, cgst_amount,
                    sgst_amount, igst_amount, total_amount, payment_status, supply_type,
                    place_of_supply, buyer_gstin, items_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNPAID', ?, ?, ?, ?, ?)
            """, (
                inv_id, company_id, client_id, invoice_number, calc["taxableAmount"],
                calc["cgstAmount"], calc["sgstAmount"], calc["igstAmount"], calc["totalAmount"],
                calc["supplyType"], calc["placeOfSupply"], buyer_gstin, json.dumps(calc["items"]), now,
            ))
        return {
            "id": inv_id, "companyId": company_id, "clientId": client_id,
            "invoiceNumber": invoice_number, "buyerGstin": buyer_gstin,
            "paymentStatus": "UNPAID", "createdAt": now, **calc,
        }

    def list_gst_invoices(self, company_id: str) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("""
                SELECT i.*, c.name AS client_name, c.email AS client_email, c.mobile AS client_mobile
                FROM invoices i
                LEFT JOIN clients c ON c.id = i.client_id
                WHERE i.company_id = ?
                ORDER BY i.created_at DESC
            """, (company_id,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                out.append({
                    "id": d["id"],
                    "companyId": d["company_id"],
                    "clientId": d["client_id"],
                    "clientName": d.get("client_name") or "Direct Client",
                    "clientEmail": d.get("client_email") or "",
                    "clientMobile": d.get("client_mobile") or "",
                    "invoiceNumber": d["invoice_number"],
                    "taxableAmount": d["taxable_amount"],
                    "cgstAmount": d["cgst_amount"],
                    "sgstAmount": d["sgst_amount"],
                    "igstAmount": d["igst_amount"],
                    "totalAmount": d["total_amount"],
                    "paymentStatus": d["payment_status"],
                    "supplyType": d.get("supply_type") or "INTRA_STATE",
                    "placeOfSupply": d.get("place_of_supply") or "",
                    "buyerGstin": d.get("buyer_gstin"),
                    "items": json.loads(d.get("items_json") or "[]"),
                    "paidAt": d.get("paid_at"),
                    "createdAt": d["created_at"],
                })
            return out

    def get_gst_invoice(self, company_id: str, invoice_id: str) -> Optional[Dict[str, Any]]:
        for inv in self.list_gst_invoices(company_id):
            if inv["id"] == invoice_id:
                return inv
        return None

    def mark_gst_invoice_paid(self, company_id: str, invoice_id: str) -> Tuple[bool, str]:
        now = _now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE invoices SET payment_status = 'PAID', paid_at = ? WHERE id = ? AND company_id = ?",
                (now, invoice_id, company_id),
            )
            if cur.rowcount == 0:
                return False, "Invoice not found."
        return True, "Invoice marked as PAID."
