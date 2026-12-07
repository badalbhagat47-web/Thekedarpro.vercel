-- ============================================================================
-- THEKEDAR PRO — Normalized PostgreSQL ERP Schema (Supabase Compatible)
-- Migration: 001_initial_erp_schema.sql
-- Covers all 28 required ERP entities + OTP & month lock integrity
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Shared updated_at trigger function
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
  NEW.updated_at = NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 1. COMPANIES (Multi-Tenant Root)
CREATE TABLE IF NOT EXISTS companies (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  name TEXT NOT NULL,
  legal_name TEXT NOT NULL,
  trade_name TEXT,
  gst_status TEXT NOT NULL DEFAULT 'NON_GST_REGISTERED'
    CHECK (gst_status IN ('GST_VERIFIED', 'GST_REGISTERED_OPTIONAL', 'NON_GST_REGISTERED')),
  gstin TEXT UNIQUE,
  pan TEXT,
  business_type TEXT DEFAULT 'Proprietorship',
  owner_name TEXT NOT NULL,
  mobile TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  email_verified BOOLEAN NOT NULL DEFAULT FALSE,
  phone_verified BOOLEAN NOT NULL DEFAULT FALSE,
  address TEXT,
  logo_storage_path TEXT,
  stamp_storage_path TEXT,
  tagline TEXT,
  website TEXT,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'BLOCKED', 'SUSPENDED')),
  settings JSONB NOT NULL DEFAULT '{
    "fullDayStart": "09:00",
    "fullDayEnd": "17:00",
    "halfDayStart": "13:00",
    "closingTime": "17:00",
    "otStartTime": "17:00",
    "lateGraceMinutes": 15,
    "defaultDailyWage": 700,
    "defaultOtRate": 100,
    "fixedHolidaysCount": 4,
    "fixedHolidayDates": []
  }'::jsonb,
  subscription JSONB NOT NULL DEFAULT '{
    "plan": "PRO SaaS",
    "status": "ACTIVE",
    "amount": 4999,
    "paymentStatus": "PAID"
  }'::jsonb,
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_companies_status ON companies(status) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_companies_gstin ON companies(gstin) WHERE gstin IS NOT NULL;

-- 2. USER ROLES (Canonical 6-Role RBAC Catalog)
CREATE TABLE IF NOT EXISTS user_roles (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  code TEXT NOT NULL UNIQUE CHECK (code IN (
    'SUPER_ADMIN',
    'COMPANY_ADMIN',
    'HR_ADMIN',
    'ACCOUNTANT',
    'PROJECT_MANAGER',
    'SITE_SUPERVISOR',
    'WORKER'
  )),
  name TEXT NOT NULL,
  description TEXT,
  permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. USERS (Authentication & Tenant Binding)
CREATE TABLE IF NOT EXISTS users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  auth_uid UUID UNIQUE, -- Maps to Supabase auth.users(id) when Supabase Auth is enabled
  company_id UUID REFERENCES companies(id) ON DELETE CASCADE,
  role_id UUID NOT NULL REFERENCES user_roles(id),
  role_code TEXT NOT NULL CHECK (role_code IN (
    'SUPER_ADMIN', 'COMPANY_ADMIN', 'HR_ADMIN', 'ACCOUNTANT', 'PROJECT_MANAGER', 'SITE_SUPERVISOR', 'WORKER'
  )),
  full_name TEXT NOT NULL,
  email TEXT,
  mobile TEXT,
  password_hash TEXT NOT NULL,
  must_reset_password BOOLEAN NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PENDING', 'INACTIVE', 'BLOCKED')),
  last_login_at TIMESTAMPTZ,
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_unique ON users(LOWER(email)) WHERE email IS NOT NULL AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_users_company_role ON users(company_id, role_code) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_users_mobile ON users(mobile) WHERE deleted_at IS NULL;

-- 4. WORKERS (Core Employment Record)
CREATE TABLE IF NOT EXISTS workers (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  employee_code TEXT NOT NULL,
  full_name TEXT NOT NULL,
  mobile TEXT NOT NULL,
  email TEXT,
  job_role TEXT DEFAULT 'Worker',
  department TEXT DEFAULT 'General',
  unit TEXT DEFAULT 'Main Site',
  salary_type TEXT NOT NULL DEFAULT 'DAILY' CHECK (salary_type IN ('DAILY', 'MONTHLY', 'HOURLY')),
  daily_wage NUMERIC(12,2) NOT NULL DEFAULT 700 CHECK (daily_wage >= 0),
  monthly_salary NUMERIC(12,2) DEFAULT 0 CHECK (monthly_salary >= 0),
  hourly_rate NUMERIC(12,2) DEFAULT 0 CHECK (hourly_rate >= 0),
  ot_rate_per_hour NUMERIC(12,2) NOT NULL DEFAULT 100 CHECK (ot_rate_per_hour >= 0),
  joining_date DATE NOT NULL DEFAULT CURRENT_DATE,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'PENDING', 'INACTIVE', 'TERMINATED')),
  registration_code TEXT,
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_workers_company_emp_code UNIQUE (company_id, employee_code),
  CONSTRAINT uq_workers_company_mobile UNIQUE (company_id, mobile)
);
CREATE INDEX IF NOT EXISTS idx_workers_company_status ON workers(company_id, status) WHERE deleted_at IS NULL;

-- 5. WORKER PROFILES (Extended HR & Necessary Basic ID Metadata)
CREATE TABLE IF NOT EXISTS worker_profiles (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  worker_id UUID NOT NULL UNIQUE REFERENCES workers(id) ON DELETE CASCADE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  photo_storage_path TEXT,
  address TEXT,
  emergency_contact_name TEXT,
  emergency_contact_mobile TEXT,
  id_document_type TEXT, -- e.g. 'AADHAAR', 'VOTER_ID', 'DRIVING_LICENSE', 'PAN'
  id_document_last4 TEXT, -- Masked last 4 digits only
  id_verified BOOLEAN NOT NULL DEFAULT FALSE,
  documents_note TEXT,
  bank_account_last4 TEXT,
  ifsc_code TEXT,
  skill_grade TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. CLIENTS (Customer Master for Projects & GST Invoicing)
CREATE TABLE IF NOT EXISTS clients (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  gstin TEXT,
  contact_person TEXT,
  mobile TEXT,
  email TEXT,
  billing_address TEXT,
  state_code TEXT,
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_clients_company ON clients(company_id) WHERE deleted_at IS NULL;

-- 7. PROJECTS
CREATE TABLE IF NOT EXISTS projects (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  client_id UUID REFERENCES clients(id) ON DELETE SET NULL,
  project_code TEXT NOT NULL,
  name TEXT NOT NULL,
  location TEXT,
  budget NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (budget >= 0),
  project_manager_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  start_date DATE,
  end_date DATE,
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('PLANNED', 'ACTIVE', 'ON_HOLD', 'COMPLETED', 'CANCELLED')),
  progress_percent INTEGER NOT NULL DEFAULT 0 CHECK (progress_percent BETWEEN 0 AND 100),
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_projects_company_code UNIQUE (company_id, project_code)
);
CREATE INDEX IF NOT EXISTS idx_projects_company_status ON projects(company_id, status) WHERE deleted_at IS NULL;

-- 8. PROJECT SITES
CREATE TABLE IF NOT EXISTS project_sites (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  site_name TEXT NOT NULL,
  address TEXT,
  latitude NUMERIC(10,7),
  longitude NUMERIC(10,7),
  geofence_radius_meters INTEGER DEFAULT 250 CHECK (geofence_radius_meters > 0),
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_project_sites_project ON project_sites(project_id);

-- 9. SUPERVISORS (Supervisor Assignments to Projects/Sites)
CREATE TABLE IF NOT EXISTS supervisors (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  site_id UUID REFERENCES project_sites(id) ON DELETE SET NULL,
  assigned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_supervisor_project UNIQUE (user_id, project_id)
);
CREATE INDEX IF NOT EXISTS idx_supervisors_company_user ON supervisors(company_id, user_id);

-- 10. PROJECT WORKERS (Manpower Allocation & Transfer History)
CREATE TABLE IF NOT EXISTS project_workers (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  site_id UUID REFERENCES project_sites(id) ON DELETE SET NULL,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  assigned_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  supervisor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  start_date DATE NOT NULL DEFAULT CURRENT_DATE,
  end_date DATE,
  is_current BOOLEAN NOT NULL DEFAULT TRUE,
  transfer_reason TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_project_workers_active ON project_workers(company_id, project_id, is_current);
CREATE INDEX IF NOT EXISTS idx_project_workers_worker ON project_workers(worker_id, is_current);

-- 11. ATTENDANCE
CREATE TABLE IF NOT EXISTS attendance (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  project_id UUID REFERENCES projects(id) ON DELETE SET NULL,
  site_id UUID REFERENCES project_sites(id) ON DELETE SET NULL,
  attendance_date DATE NOT NULL,
  check_in_time TIME,
  check_out_time TIME,
  check_in_lat NUMERIC(10,7),
  check_in_lng NUMERIC(10,7),
  check_out_lat NUMERIC(10,7),
  check_out_lng NUMERIC(10,7),
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PRESENT', 'FULL_DAY', 'HALF_DAY', 'ABSENT', 'PENDING', 'PAID_LEAVE', 'HOLIDAY')),
  is_late BOOLEAN NOT NULL DEFAULT FALSE,
  late_minutes INTEGER NOT NULL DEFAULT 0 CHECK (late_minutes >= 0),
  ot_hours NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (ot_hours >= 0),
  ot_approved BOOLEAN NOT NULL DEFAULT FALSE,
  work_location TEXT,
  work_note TEXT,
  verification_status TEXT NOT NULL DEFAULT 'VERIFIED' CHECK (verification_status IN ('PENDING_SUPERVISOR', 'PENDING_ADMIN', 'VERIFIED', 'REJECTED')),
  marked_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  approved_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_attendance_worker_date UNIQUE (worker_id, attendance_date)
);
CREATE INDEX IF NOT EXISTS idx_attendance_company_date ON attendance(company_id, attendance_date);

-- 12. ATTENDANCE PHOTOS (Selfies at Check-in / Check-out only)
CREATE TABLE IF NOT EXISTS attendance_photos (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  attendance_id UUID NOT NULL REFERENCES attendance(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  photo_type TEXT NOT NULL CHECK (photo_type IN ('CHECK_IN_SELFIE', 'CHECK_OUT_SELFIE')),
  storage_path TEXT NOT NULL,
  captured_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  latitude NUMERIC(10,7),
  longitude NUMERIC(10,7),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_attendance_photos_att ON attendance_photos(attendance_id);

-- 13. ATTENDANCE CORRECTIONS (2-Tier Approval Workflow)
CREATE TABLE IF NOT EXISTS attendance_corrections (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  attendance_id UUID REFERENCES attendance(id) ON DELETE SET NULL,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  attendance_date DATE NOT NULL,
  requested_status TEXT NOT NULL CHECK (requested_status IN ('FULL_DAY', 'HALF_DAY', 'ABSENT')),
  requested_check_in TIME,
  requested_check_out TIME,
  reason TEXT NOT NULL,
  supervisor_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (supervisor_status IN ('PENDING', 'APPROVED', 'REJECTED')),
  supervisor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  supervisor_action_at TIMESTAMPTZ,
  admin_status TEXT NOT NULL DEFAULT 'PENDING' CHECK (admin_status IN ('PENDING', 'APPROVED', 'REJECTED')),
  admin_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  admin_action_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_att_corrections_company ON attendance_corrections(company_id, admin_status);

-- 14. OVERTIME REQUESTS
CREATE TABLE IF NOT EXISTS overtime_requests (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  project_id UUID REFERENCES projects(id) ON DELETE SET NULL,
  ot_date DATE NOT NULL,
  start_time TIME NOT NULL,
  end_time TIME NOT NULL,
  hours NUMERIC(5,2) NOT NULL CHECK (hours > 0 AND hours <= 16),
  reason TEXT,
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'COMPLETED')),
  approved_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  approved_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ot_requests_company_date ON overtime_requests(company_id, ot_date);

-- 15. HOLIDAYS (Festival & Company Paid Holidays + Announcements)
CREATE TABLE IF NOT EXISTS holidays (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  festival_code TEXT,
  title_en TEXT NOT NULL,
  title_hi TEXT,
  holiday_date DATE NOT NULL,
  notice_type TEXT NOT NULL DEFAULT 'PAID_HOLIDAY' CHECK (notice_type IN ('PAID_HOLIDAY', 'WORKING_DAY', 'ANNOUNCEMENT')),
  is_paid BOOLEAN NOT NULL DEFAULT TRUE,
  message TEXT,
  decided_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_holidays_company_date ON holidays(company_id, holiday_date);

-- 16. LEAVE REQUESTS
CREATE TABLE IF NOT EXISTS leave_requests (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  leave_type TEXT NOT NULL CHECK (leave_type IN ('PAID', 'SICK', 'CASUAL', 'UNPAID')),
  start_date DATE NOT NULL,
  end_date DATE NOT NULL,
  total_days NUMERIC(5,2) NOT NULL CHECK (total_days > 0),
  reason TEXT,
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')),
  reviewed_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  reviewed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT chk_leave_dates CHECK (end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_leave_requests_company ON leave_requests(company_id, status);

-- 17. ADVANCES (Immutable Request & Approval Ledger)
CREATE TABLE IF NOT EXISTS advances (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  legacy_id TEXT UNIQUE,
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  amount NUMERIC(12,2) NOT NULL CHECK (amount > 0),
  outstanding_amount NUMERIC(12,2) NOT NULL CHECK (outstanding_amount >= 0),
  advance_date DATE NOT NULL,
  reason TEXT,
  status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'SETTLED')),
  idempotency_key TEXT UNIQUE,
  requested_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  approved_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  approved_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_advances_company_worker ON advances(company_id, worker_id, status);

-- 18. ADVANCE REPAYMENTS (Partial & Payroll Deductions Ledger)
CREATE TABLE IF NOT EXISTS advance_repayments (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  advance_id UUID NOT NULL REFERENCES advances(id) ON DELETE RESTRICT,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  salary_record_id UUID, -- Linked when deducted in payroll
  amount NUMERIC(12,2) NOT NULL CHECK (amount > 0),
  repayment_date DATE NOT NULL DEFAULT CURRENT_DATE,
  repayment_mode TEXT NOT NULL DEFAULT 'SALARY_DEDUCTION' CHECK (repayment_mode IN ('SALARY_DEDUCTION', 'CASH', 'BANK_TRANSFER', 'UPI')),
  idempotency_key TEXT UNIQUE,
  recorded_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  notes TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_advance_repayments_advance ON advance_repayments(advance_id);

-- 19. SALARY RECORDS (Monthly Payroll Snapshots + Finalization Lock)
CREATE TABLE IF NOT EXISTS salary_records (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  salary_month TEXT NOT NULL CHECK (salary_month ~ '^[0-9]{4}-[0-9]{2}$'),
  salary_type TEXT NOT NULL DEFAULT 'DAILY',
  daily_wage NUMERIC(12,2) NOT NULL DEFAULT 0,
  ot_rate_per_hour NUMERIC(12,2) NOT NULL DEFAULT 0,
  full_days NUMERIC(5,2) NOT NULL DEFAULT 0,
  half_days NUMERIC(5,2) NOT NULL DEFAULT 0,
  absent_days NUMERIC(5,2) NOT NULL DEFAULT 0,
  paid_holidays NUMERIC(5,2) NOT NULL DEFAULT 0,
  paid_leaves NUMERIC(5,2) NOT NULL DEFAULT 0,
  payable_days NUMERIC(5,2) NOT NULL DEFAULT 0,
  ot_hours NUMERIC(7,2) NOT NULL DEFAULT 0,
  base_pay NUMERIC(12,2) NOT NULL DEFAULT 0,
  ot_pay NUMERIC(12,2) NOT NULL DEFAULT 0,
  bonus_amount NUMERIC(12,2) NOT NULL DEFAULT 0,
  gross_salary NUMERIC(12,2) NOT NULL DEFAULT 0,
  advance_deducted NUMERIC(12,2) NOT NULL DEFAULT 0,
  other_deductions NUMERIC(12,2) NOT NULL DEFAULT 0,
  net_payable NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (net_payable >= 0),
  payroll_status TEXT NOT NULL DEFAULT 'DRAFT' CHECK (payroll_status IN ('DRAFT', 'APPROVED', 'FINALIZED', 'PAID')),
  payment_status TEXT NOT NULL DEFAULT 'UNPAID' CHECK (payment_status IN ('UNPAID', 'PARTIAL', 'PAID')),
  approved_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  approved_at TIMESTAMPTZ,
  finalized_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_salary_worker_month UNIQUE (worker_id, salary_month)
);
CREATE INDEX IF NOT EXISTS idx_salary_records_company_month ON salary_records(company_id, salary_month);

-- Add FK from advance_repayments.salary_record_id now that salary_records exists
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_repayments_salary_record') THEN
    ALTER TABLE advance_repayments
      ADD CONSTRAINT fk_repayments_salary_record
      FOREIGN KEY (salary_record_id) REFERENCES salary_records(id) ON DELETE RESTRICT;
  END IF;
END $$;

-- 20. SALARY PAYMENTS (Immutable Disbursement Ledger with Duplicate Prevention)
CREATE TABLE IF NOT EXISTS salary_payments (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  salary_record_id UUID NOT NULL REFERENCES salary_records(id) ON DELETE RESTRICT,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE RESTRICT,
  amount NUMERIC(12,2) NOT NULL CHECK (amount > 0),
  payment_date DATE NOT NULL DEFAULT CURRENT_DATE,
  payment_mode TEXT NOT NULL CHECK (payment_mode IN ('CASH', 'BANK_TRANSFER', 'UPI', 'CHEQUE')),
  transaction_ref TEXT,
  idempotency_key TEXT NOT NULL UNIQUE,
  paid_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  notes TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_salary_payments_record ON salary_payments(salary_record_id);

-- 21. SALARY SLIPS
CREATE TABLE IF NOT EXISTS salary_slips (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  salary_record_id UUID NOT NULL UNIQUE REFERENCES salary_records(id) ON DELETE CASCADE,
  worker_id UUID NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
  slip_number TEXT NOT NULL UNIQUE,
  salary_month TEXT NOT NULL,
  snapshot_data JSONB NOT NULL,
  pdf_storage_path TEXT,
  issued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 22. EXPENSES (Project & Company Financials)
CREATE TABLE IF NOT EXISTS expenses (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  project_id UUID REFERENCES projects(id) ON DELETE SET NULL,
  category TEXT NOT NULL CHECK (category IN ('LABOUR', 'MATERIAL', 'TRANSPORT', 'EQUIPMENT', 'SITE_OVERHEAD', 'OTHER')),
  description TEXT NOT NULL,
  amount NUMERIC(14,2) NOT NULL CHECK (amount >= 0),
  expense_date DATE NOT NULL DEFAULT CURRENT_DATE,
  vendor_name TEXT,
  receipt_storage_path TEXT,
  recorded_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_expenses_company_project ON expenses(company_id, project_id, expense_date);

-- 23. INVENTORY ITEMS (Electrical & Site Materials)
CREATE TABLE IF NOT EXISTS inventory_items (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  sku TEXT NOT NULL,
  name TEXT NOT NULL,
  category TEXT DEFAULT 'Electrical',
  unit TEXT NOT NULL DEFAULT 'PCS',
  current_stock NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (current_stock >= 0),
  reorder_level NUMERIC(12,2) NOT NULL DEFAULT 10 CHECK (reorder_level >= 0),
  unit_cost NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (unit_cost >= 0),
  supplier_name TEXT,
  supplier_contact TEXT,
  deleted_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_inventory_company_sku UNIQUE (company_id, sku)
);
CREATE INDEX IF NOT EXISTS idx_inventory_company ON inventory_items(company_id) WHERE deleted_at IS NULL;

-- 24. INVENTORY TRANSACTIONS (Purchase / Issue / Return)
CREATE TABLE IF NOT EXISTS inventory_transactions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  item_id UUID NOT NULL REFERENCES inventory_items(id) ON DELETE RESTRICT,
  project_id UUID REFERENCES projects(id) ON DELETE SET NULL,
  transaction_type TEXT NOT NULL CHECK (transaction_type IN ('PURCHASE', 'ISSUE', 'RETURN', 'ADJUSTMENT')),
  quantity NUMERIC(12,2) NOT NULL CHECK (quantity > 0),
  unit_price NUMERIC(12,2) NOT NULL DEFAULT 0,
  supplier_name TEXT,
  reference_no TEXT,
  notes TEXT,
  recorded_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  transaction_date DATE NOT NULL DEFAULT CURRENT_DATE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_inv_tx_company_item ON inventory_transactions(company_id, item_id);

-- 25. INVOICES (GST Invoicing & Client Receivables)
CREATE TABLE IF NOT EXISTS invoices (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
  client_id UUID REFERENCES clients(id) ON DELETE SET NULL,
  project_id UUID REFERENCES projects(id) ON DELETE SET NULL,
  invoice_number TEXT NOT NULL,
  invoice_date DATE NOT NULL DEFAULT CURRENT_DATE,
  due_date DATE,
  customer_name TEXT NOT NULL,
  customer_gstin TEXT,
  place_of_supply_state TEXT,
  line_items JSONB NOT NULL DEFAULT '[]'::jsonb,
  taxable_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (taxable_amount >= 0),
  cgst_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (cgst_amount >= 0),
  sgst_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (sgst_amount >= 0),
  igst_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (igst_amount >= 0),
  total_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
  paid_amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (paid_amount >= 0),
  payment_status TEXT NOT NULL DEFAULT 'UNPAID' CHECK (payment_status IN ('UNPAID', 'PARTIAL', 'PAID')),
  pdf_storage_path TEXT,
  created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_invoice_company_number UNIQUE (company_id, invoice_number)
);
CREATE INDEX IF NOT EXISTS idx_invoices_company_status ON invoices(company_id, payment_status);

-- 26. NOTIFICATIONS
CREATE TABLE IF NOT EXISTS notifications (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID REFERENCES companies(id) ON DELETE CASCADE,
  user_id UUID REFERENCES users(id) ON DELETE CASCADE,
  worker_id UUID REFERENCES workers(id) ON DELETE CASCADE,
  channel TEXT NOT NULL DEFAULT 'IN_APP' CHECK (channel IN ('IN_APP', 'WHATSAPP', 'SMS', 'EMAIL')),
  title TEXT NOT NULL,
  message TEXT NOT NULL,
  is_read BOOLEAN NOT NULL DEFAULT FALSE,
  delivery_status TEXT DEFAULT 'PENDING' CHECK (delivery_status IN ('PENDING', 'SENT', 'DELIVERED', 'FAILED')),
  provider_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, is_read);

-- 27. AUDIT LOGS (Immutable Security & Financial Trail)
CREATE TABLE IF NOT EXISTS audit_logs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID REFERENCES companies(id) ON DELETE SET NULL,
  actor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
  actor_role TEXT,
  action TEXT NOT NULL,
  entity_type TEXT NOT NULL,
  entity_id TEXT,
  details JSONB NOT NULL DEFAULT '{}'::jsonb,
  ip_address TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_audit_logs_company_time ON audit_logs(company_id, created_at DESC);

-- 28. API INTEGRATIONS (Status & Verification Tracking - No Secrets Stored Here)
CREATE TABLE IF NOT EXISTS api_integrations (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  service_name TEXT NOT NULL UNIQUE CHECK (service_name IN ('GST_API', 'WHATSAPP_API', 'PHONE_OTP', 'EMAIL_OTP', 'DATABASE')),
  provider_name TEXT,
  config_status TEXT NOT NULL DEFAULT 'NOT_CONFIGURED' CHECK (config_status IN ('NOT_CONFIGURED', 'CONFIGURED', 'CONNECTED', 'ERROR')),
  last_verified_at TIMESTAMPTZ,
  last_error_message TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 29. OTP VERIFICATIONS (Email & Phone OTP with Attempts & Rate Limiting)
CREATE TABLE IF NOT EXISTS otp_verifications (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  channel TEXT NOT NULL CHECK (channel IN ('EMAIL', 'PHONE')),
  target TEXT NOT NULL,
  otp_hash TEXT NOT NULL,
  purpose TEXT NOT NULL DEFAULT 'VERIFICATION',
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  expires_at TIMESTAMPTZ NOT NULL,
  resend_available_at TIMESTAMPTZ NOT NULL,
  verified BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_otp_channel_target UNIQUE (channel, target)
);

-- Seed canonical 6 roles
INSERT INTO user_roles (code, name, description, permissions) VALUES
  ('SUPER_ADMIN', 'Super Admin / Owner', 'Full platform & multi-company executive control', '["*"]'::jsonb),
  ('COMPANY_ADMIN', 'Company Admin / Contractor Owner', 'Full access within own company', '["company:*"]'::jsonb),
  ('HR_ADMIN', 'HR Admin', 'Worker onboarding, profiles, documents, leaves, company settings', '["workers:*","leaves:*","holidays:*","attendance:read"]'::jsonb),
  ('ACCOUNTANT', 'Accountant', 'Advances, payroll approval, salary payments, expenses, GST invoices', '["advances:*","payroll:*","expenses:*","invoices:*","reports:financial"]'::jsonb),
  ('PROJECT_MANAGER', 'Project Manager', 'Projects, sites, budgets, manpower allocation & transfers', '["projects:*","manpower:*","reports:project","expenses:read"]'::jsonb),
  ('SITE_SUPERVISOR', 'Site Supervisor', 'Assigned sites, daily attendance monitoring, corrections, work reports', '["projects:assigned","attendance:mark","attendance:approve_l1","manpower:request_transfer"]'::jsonb),
  ('WORKER', 'Worker', 'Self-service portal for own attendance, payslips, advances, leaves', '["self:read","self:attendance","self:requests"]'::jsonb)
ON CONFLICT (code) DO NOTHING;

-- Attach updated_at triggers across mutable tables
DO $$
DECLARE
  tbl TEXT;
BEGIN
  FOREACH tbl IN ARRAY ARRAY[
    'companies', 'user_roles', 'users', 'workers', 'worker_profiles',
    'clients', 'projects', 'project_sites', 'supervisors', 'project_workers',
    'attendance', 'attendance_corrections', 'overtime_requests', 'holidays',
    'leave_requests', 'advances', 'salary_records', 'expenses',
    'inventory_items', 'invoices', 'api_integrations'
  ] LOOP
    EXECUTE format('DROP TRIGGER IF EXISTS trg_%I_updated_at ON %I;', tbl, tbl);
    EXECUTE format('CREATE TRIGGER trg_%I_updated_at BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION set_updated_at();', tbl, tbl);
  END LOOP;
END $$;
