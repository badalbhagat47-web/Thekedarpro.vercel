-- ============================================================================
-- THEKEDAR PRO — Row Level Security (RLS) & Private Storage Buckets
-- Migration: 002_rls_and_storage.sql
-- ============================================================================

-- Helper functions reading JWT claims / user mapping from Supabase Auth
CREATE OR REPLACE FUNCTION public.current_app_user_id()
RETURNS UUID AS $$
  SELECT id FROM public.users WHERE auth_uid = auth.uid() AND deleted_at IS NULL LIMIT 1;
$$ LANGUAGE sql STABLE SECURITY DEFINER;

CREATE OR REPLACE FUNCTION public.current_app_company_id()
RETURNS UUID AS $$
  SELECT company_id FROM public.users WHERE auth_uid = auth.uid() AND deleted_at IS NULL LIMIT 1;
$$ LANGUAGE sql STABLE SECURITY DEFINER;

CREATE OR REPLACE FUNCTION public.current_app_role()
RETURNS TEXT AS $$
  SELECT role_code FROM public.users WHERE auth_uid = auth.uid() AND deleted_at IS NULL LIMIT 1;
$$ LANGUAGE sql STABLE SECURITY DEFINER;

CREATE OR REPLACE FUNCTION public.current_worker_id()
RETURNS UUID AS $$
  SELECT id FROM public.workers WHERE user_id = public.current_app_user_id() AND deleted_at IS NULL LIMIT 1;
$$ LANGUAGE sql STABLE SECURITY DEFINER;

-- Enable RLS on every application table
ALTER TABLE companies ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_roles ENABLE ROW LEVEL SECURITY;
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE workers ENABLE ROW LEVEL SECURITY;
ALTER TABLE worker_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE clients ENABLE ROW LEVEL SECURITY;
ALTER TABLE projects ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_sites ENABLE ROW LEVEL SECURITY;
ALTER TABLE supervisors ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_workers ENABLE ROW LEVEL SECURITY;
ALTER TABLE attendance ENABLE ROW LEVEL SECURITY;
ALTER TABLE attendance_photos ENABLE ROW LEVEL SECURITY;
ALTER TABLE attendance_corrections ENABLE ROW LEVEL SECURITY;
ALTER TABLE overtime_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE holidays ENABLE ROW LEVEL SECURITY;
ALTER TABLE leave_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE advances ENABLE ROW LEVEL SECURITY;
ALTER TABLE advance_repayments ENABLE ROW LEVEL SECURITY;
ALTER TABLE salary_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE salary_payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE salary_slips ENABLE ROW LEVEL SECURITY;
ALTER TABLE expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE inventory_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE inventory_transactions ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE api_integrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE otp_verifications ENABLE ROW LEVEL SECURITY;

-- 1. user_roles: read-only for authenticated users
CREATE POLICY user_roles_read ON user_roles
  FOR SELECT TO authenticated USING (true);

-- 2. companies: Super Admin sees all; company users see only their own company
CREATE POLICY companies_tenant_select ON companies
  FOR SELECT TO authenticated
  USING (public.current_app_role() = 'SUPER_ADMIN' OR id = public.current_app_company_id());

CREATE POLICY companies_admin_update ON companies
  FOR UPDATE TO authenticated
  USING (public.current_app_role() IN ('SUPER_ADMIN', 'HR_ADMIN') AND (public.current_app_role() = 'SUPER_ADMIN' OR id = public.current_app_company_id()));

-- 3. users: Super Admin or HR Admin within same company, or self
CREATE POLICY users_select_scoped ON users
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR id = public.current_app_user_id()
    OR (company_id = public.current_app_company_id() AND public.current_app_role() IN ('HR_ADMIN', 'PROJECT_MANAGER', 'ACCOUNTANT'))
  );

-- 4. workers & worker_profiles: Workers see ONLY their own row; supervisors see assigned project workers; HR/Accountant/PM see company workers
CREATE POLICY workers_select_scoped ON workers
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT', 'PROJECT_MANAGER')
      OR (public.current_app_role() = 'WORKER' AND id = public.current_worker_id())
      OR (public.current_app_role() = 'SITE_SUPERVISOR' AND id IN (
        SELECT pw.worker_id FROM project_workers pw
        JOIN supervisors s ON s.project_id = pw.project_id
        WHERE s.user_id = public.current_app_user_id() AND s.is_active = TRUE AND pw.is_current = TRUE
      ))
    ))
  );

CREATE POLICY worker_profiles_select_scoped ON worker_profiles
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT', 'PROJECT_MANAGER')
      OR (public.current_app_role() = 'WORKER' AND worker_id = public.current_worker_id())
    ))
  );

-- 5. Company-scoped operational & financial tables macro-style policies
CREATE POLICY projects_tenant_select ON projects
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT', 'PROJECT_MANAGER')
      OR (public.current_app_role() = 'SITE_SUPERVISOR' AND id IN (
        SELECT project_id FROM supervisors WHERE user_id = public.current_app_user_id() AND is_active = TRUE
      ))
      OR (public.current_app_role() = 'WORKER' AND id IN (
        SELECT project_id FROM project_workers WHERE worker_id = public.current_worker_id() AND is_current = TRUE
      ))
    ))
  );

CREATE POLICY attendance_scoped_select ON attendance
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT', 'PROJECT_MANAGER')
      OR (public.current_app_role() = 'WORKER' AND worker_id = public.current_worker_id())
      OR (public.current_app_role() = 'SITE_SUPERVISOR' AND project_id IN (
        SELECT project_id FROM supervisors WHERE user_id = public.current_app_user_id() AND is_active = TRUE
      ))
    ))
  );

CREATE POLICY advances_scoped_select ON advances
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT')
      OR (public.current_app_role() = 'WORKER' AND worker_id = public.current_worker_id())
    ))
  );

CREATE POLICY salary_records_scoped_select ON salary_records
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT')
      OR (public.current_app_role() = 'WORKER' AND worker_id = public.current_worker_id())
    ))
  );

CREATE POLICY salary_slips_scoped_select ON salary_slips
  FOR SELECT TO authenticated
  USING (
    public.current_app_role() = 'SUPER_ADMIN'
    OR (company_id = public.current_app_company_id() AND (
      public.current_app_role() IN ('HR_ADMIN', 'ACCOUNTANT')
      OR (public.current_app_role() = 'WORKER' AND worker_id = public.current_worker_id())
    ))
  );

-- Restrict sensitive backend-only tables (service_role bypasses RLS automatically)
CREATE POLICY audit_logs_admin_select ON audit_logs
  FOR SELECT TO authenticated
  USING (public.current_app_role() = 'SUPER_ADMIN');

CREATE POLICY api_integrations_admin_select ON api_integrations
  FOR SELECT TO authenticated
  USING (public.current_app_role() = 'SUPER_ADMIN');

-- Private Storage Buckets (Supabase Storage)
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types) VALUES
  ('worker-photos', 'worker-photos', FALSE, 2097152, ARRAY['image/jpeg', 'image/png', 'image/webp']),
  ('attendance-selfies', 'attendance-selfies', FALSE, 2097152, ARRAY['image/jpeg', 'image/png', 'image/webp']),
  ('work-progress-photos', 'work-progress-photos', FALSE, 5242880, ARRAY['image/jpeg', 'image/png', 'image/webp']),
  ('company-branding', 'company-branding', FALSE, 2097152, ARRAY['image/jpeg', 'image/png', 'image/svg+xml', 'image/webp']),
  ('salary-slips', 'salary-slips', FALSE, 5242880, ARRAY['application/pdf'])
ON CONFLICT (id) DO NOTHING;

-- Storage objects policy: signed URLs issued by server or scoped to company prefix `<company_id>/...`
CREATE POLICY private_bucket_company_read ON storage.objects
  FOR SELECT TO authenticated
  USING (
    bucket_id IN ('worker-photos', 'attendance-selfies', 'work-progress-photos', 'company-branding', 'salary-slips')
    AND (
      public.current_app_role() = 'SUPER_ADMIN'
      OR (storage.foldername(name))[1] = public.current_app_company_id()::text
    )
  );
