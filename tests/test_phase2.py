"""
THEKEDAR PRO — Phase 2 Automated Regression, Security & Financial Integrity Test Suite.
Tests handler HTTP routing, cookies, headers, DB persistence, RBAC, salary engine, and APIs.
Run: python -m unittest tests/test_phase2.py -v
"""
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

import api.index as api_index  # noqa: E402
from api.db import Database  # noqa: E402
from api.integrations import _hash_otp  # noqa: E402
from api.payroll import calculate_monthly_salary  # noqa: E402
from api.security import hash_password, validate_gstin_strict, validate_image_data_url, verify_password  # noqa: E402
from scripts.migrate_sqlite_to_postgres import generate_sql_statements, load_merged_legacy  # noqa: E402
from server import ThekedarServerHandler  # noqa: E402


class _FakeSocket:
    def makefile(self, *args, **kwargs):
        return io.BytesIO()


class _TestHandler(ThekedarServerHandler):
    """In-process HTTP test harness for ThekedarServerHandler without TCP sockets."""
    def __init__(self, method, path, body=None, token=None):
        self.command = method
        self.path = path
        self.request_version = "HTTP/1.1"
        self.client_address = ("127.0.0.1", 55000)
        self.server = type("Srv", (), {"server_name": "localhost", "server_port": 8000})()
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        self.rfile = io.BytesIO(raw_body)
        self.wfile = io.BytesIO()
        self.headers = {"Host": "localhost:8000"}
        if body is not None:
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(raw_body))
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self._status = 200
        self._resp_headers = {}

    def send_response(self, code, message=None):
        self._status = code

    def send_header(self, keyword, value):
        self._resp_headers[keyword] = value

    def end_headers(self):
        pass

    def send_error(self, code, message=None, explain=None):
        self._status = code
        self.wfile.write(json.dumps({"error": message or str(code)}).encode("utf-8"))

    def log_message(self, format, *args):
        pass


class TestFinancialPayrollEngine(unittest.TestCase):
    def test_only_approved_advances_deducted(self):
        worker = {"id": "W-1", "fullName": "Test", "dailyWage": 700, "otRatePerHour": 100, "salaryType": "DAILY"}
        company = {"id": "C-1", "settings": {"closingTime": "17:00", "fixedHolidayDates": []}}
        att = [
            {"date": "2026-10-01", "status": "FULL_DAY", "otHours": 2, "ot_approved": True},
            {"date": "2026-10-02", "status": "HALF_DAY", "otHours": 0},
        ]
        advances = [
            {"id": "A1", "date": "2026-10-05", "amount": 1000, "status": "APPROVED"},
            {"id": "A2", "date": "2026-10-06", "amount": 5000, "status": "PENDING"},
            {"id": "A3", "date": "2026-10-07", "amount": 3000, "status": "REJECTED"},
            {"id": "A4", "date": "2026-10-08", "amount": 2000, "status": "SETTLED"},
        ]
        res = calculate_monthly_salary(
            worker, company, att, advances, "2026-10",
            today_ist_str="2026-10-03", now_ist_hhmm="10:00",
        )
        self.assertEqual(res["totalGrossSalary"], 1250.0)
        self.assertEqual(res["totalAdvancesDeducted"], 1000.0)
        self.assertEqual(res["netSalary"], 250.0)

    def test_monthly_and_hourly_salary_types(self):
        company = {"id": "C-1", "settings": {"fullDayStart": "09:00", "fullDayEnd": "17:00", "closingTime": "17:00", "fixedHolidayDates": []}}
        w_monthly = {"id": "W-M", "fullName": "Monthly", "salaryType": "MONTHLY", "dailyWage": 31000, "otRatePerHour": 150}
        att = [{"date": "2026-10-01", "status": "FULL_DAY"}, {"date": "2026-10-02", "status": "HALF_DAY"}]
        res_m = calculate_monthly_salary(w_monthly, company, att, [], "2026-10", today_ist_str="2026-10-03", now_ist_hhmm="10:00")
        self.assertEqual(res_m["dailyWage"], 1000.0)
        self.assertEqual(res_m["netSalary"], 1500.0)

        w_hourly = {"id": "W-H", "fullName": "Hourly", "salaryType": "HOURLY", "dailyWage": 100, "otRatePerHour": 100}
        res_h = calculate_monthly_salary(w_hourly, company, att, [], "2026-10", today_ist_str="2026-10-03", now_ist_hhmm="10:00")
        self.assertEqual(res_h["dailyWage"], 800.0)
        self.assertEqual(res_h["netSalary"], 1200.0)

    def test_festival_holidays_and_paid_leaves(self):
        worker = {"id": "W-1", "fullName": "Holiday Test", "dailyWage": 700, "otRatePerHour": 100}
        company = {"id": "C-1", "settings": {"closingTime": "17:00", "fixedHolidayDates": ["2026-10-02"]}}
        res = calculate_monthly_salary(
            worker, company, [], [], "2026-10",
            approved_paid_leave_dates=["2026-10-03"],
            today_ist_str="2026-10-04", now_ist_hhmm="10:00",
        )
        self.assertEqual(res["companyFixedHolidays"], 1)
        self.assertEqual(res["paidLeaveDays"], 1)
        self.assertEqual(res["payableDays"], 2.0)
        self.assertEqual(res["netSalary"], 1400.0)


class TestSecurityAndApiIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.mkdtemp(prefix="thekedar_test_")
        cls.db_path = os.path.join(cls.tmp_dir, "test_erp.db")
        cls.db = Database(db_path=cls.db_path)
        api_index._DB_INSTANCE = cls.db

    @classmethod
    def tearDownClass(cls):
        api_index._DB_INSTANCE = None
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _req(self, method, path, body=None, token=None):
        h = _TestHandler(method, path, body=body, token=token)
        if method == "GET":
            h.do_GET()
        elif method == "POST":
            h.do_POST()
        raw = h.wfile.getvalue().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except Exception:
            data = {"raw": raw}
        return h._status, data

    def test_01_legacy_migration_and_sql_generation(self):
        merged = load_merged_legacy(ROOT_DIR)
        self.assertEqual(len(merged["companies"]), 4)
        self.assertEqual(len(merged["workers"]), 6)
        self.assertEqual(len(merged["attendance"]), 3)
        self.assertEqual(len(merged["advances"]), 3)

        sql_text = generate_sql_statements(merged)
        self.assertIn("Power Solutions", sql_text)
        self.assertIn("Kajal", sql_text)
        self.assertIn("Deepak Verma", sql_text)
        self.assertNotIn("password123", sql_text)  # Never plaintext in generated SQL

        with self.db.connect() as conn:
            comp_ids = {r["id"] for r in conn.execute("SELECT id FROM companies").fetchall()}
            self.assertEqual(comp_ids, {"RLV-POWER-8821", "MAHA-POWER-4412", "COMP-VXJC-521", "COMP-E44Z-679"})
            pw_hashes = [r["password_hash"] for r in conn.execute("SELECT password_hash FROM users").fetchall()]
            for h in pw_hashes:
                self.assertTrue(h.startswith("pbkdf2_sha256$200000$"))

    def test_02_password_hashing_and_backdoor_removal(self):
        h = hash_password("Secret@2026")
        self.assertTrue(verify_password("Secret@2026", h))
        self.assertFalse(verify_password("wrong", h))

        st, _ = self._req("POST", "/api/auth/login", {"loginId": "superadmin", "password": "anything"})
        self.assertEqual(st, 401)

        st2, _ = self._req("POST", "/api/auth/login", {"loginId": "rlv@powersolutions.com", "password": "asdf@#123"})
        self.assertEqual(st2, 401)

    def test_03_unauthenticated_endpoints_blocked(self):
        for method, path in [
            ("GET", "/api/full-store"),
            ("POST", "/api/full-store"),
            ("GET", "/api/integrations/status"),
            ("GET", "/api/audit-logs"),
            ("POST", "/api/payroll/calculate"),
            ("POST", "/api/payroll/finalize"),
            ("POST", "/api/admin/delete-company"),
        ]:
            st, _ = self._req(method, path, {} if method == "POST" else None)
            self.assertEqual(st, 401, f"{method} {path} should return 401")

    def test_04_existing_logins_and_tenant_isolation(self):
        st, res = self._req("POST", "/api/auth/login", {"loginId": "rlv@powersolutions.com", "password": "password123", "roleTab": "COMPANY"})
        self.assertEqual(st, 200)
        rlv_token = res["token"]
        self.assertEqual(res["user"]["companyId"], "RLV-POWER-8821")

        # Legacy companies Power Solutions & Kajal preserved and able to log in
        st_ps, res_ps = self._req("POST", "/api/auth/login", {"loginId": "newadmin@powersolutions.com", "password": "admin123", "roleTab": "COMPANY"})
        self.assertEqual(st_ps, 200)
        self.assertEqual(res_ps["user"]["companyId"], "COMP-VXJC-521")

        st_kj, res_kj = self._req("POST", "/api/auth/login", {"loginId": "badalbhagat7@gmail.com", "password": "asdf", "roleTab": "COMPANY"})
        self.assertEqual(st_kj, 200)
        self.assertEqual(res_kj["user"]["companyId"], "COMP-E44Z-679")

        # Scoped store for RLV only returns RLV company & workers, zero passwords
        st_store, store = self._req("GET", "/api/full-store", token=rlv_token)
        self.assertEqual(st_store, 200)
        self.assertEqual([c["id"] for c in store["companies"]], ["RLV-POWER-8821"])
        self.assertTrue(all(w["companyId"] == "RLV-POWER-8821" for w in store["workers"]))
        self.assertTrue(all("password" not in w and "password_hash" not in w for w in store["workers"]))

        # Worker login (Rahul Kumar EMP-101) & Deepak Verma (EMP-279)
        st_w, res_w = self._req("POST", "/api/auth/login", {"loginId": "EMP-101", "password": "password123", "roleTab": "WORKER"})
        self.assertEqual(st_w, 200)
        w_token = res_w["token"]

        st_dv, _ = self._req("POST", "/api/auth/login", {"loginId": "EMP-279", "password": "worker123", "roleTab": "WORKER"})
        self.assertEqual(st_dv, 200)

        # Worker scoped store contains ONLY Rahul Kumar
        st_ws, wstore = self._req("GET", "/api/full-store", token=w_token)
        self.assertEqual(st_ws, 200)
        self.assertEqual(len(wstore["workers"]), 1)
        self.assertEqual(wstore["workers"][0]["id"], "W-101")

        # Worker blocked from admin endpoints (403)
        st_403, _ = self._req("POST", "/api/payroll/finalize", {"companyId": "RLV-POWER-8821", "month": "2026-10"}, token=w_token)
        self.assertEqual(st_403, 403)

    def test_05_advance_repayment_and_payroll_integrity(self):
        _, res = self._req("POST", "/api/auth/login", {"loginId": "rlv@powersolutions.com", "password": "password123"})
        token = res["token"]

        st1, _ = self._req("POST", "/api/advances/repay", {
            "advanceId": "ADV-2001", "amount": 500, "repaymentMode": "CASH", "idempotencyKey": "KEY-REP-1"
        }, token=token)
        self.assertEqual(st1, 200)

        # Duplicate idempotencyKey blocked
        st_dup, _ = self._req("POST", "/api/advances/repay", {
            "advanceId": "ADV-2001", "amount": 500, "repaymentMode": "CASH", "idempotencyKey": "KEY-REP-1"
        }, token=token)
        self.assertEqual(st_dup, 400)

        # Overpayment blocked
        st_over, _ = self._req("POST", "/api/advances/repay", {
            "advanceId": "ADV-2001", "amount": 5000, "repaymentMode": "CASH", "idempotencyKey": "KEY-REP-OVER"
        }, token=token)
        self.assertEqual(st_over, 400)

        # Calculate October 2026 salary on server for W-101:
        # 1 full (700) + 1 half (350) + 4 fixed company paid holidays (2800) = 3850 gross;
        # Remaining approved advances = 3500 + (2000 - 500) = 5000 -> net 0
        st_calc, calc_body = self._req("POST", "/api/payroll/calculate", {"month": "2026-10"}, token=token)
        self.assertEqual(st_calc, 200)
        w101 = next(r for r in calc_body["records"] if r["workerId"] == "W-101")
        self.assertEqual(w101["totalGrossSalary"], 3850.0)
        self.assertEqual(w101["totalAdvancesDeducted"], 5000.0)
        self.assertEqual(w101["netSalary"], 0.0)

        # W-102 has 4 paid holidays (2026-10-04,11,18,25) * 750 = 3000 net; finalize Oct & test duplicate payment guard
        st_fin, _ = self._req("POST", "/api/payroll/finalize", {"companyId": "RLV-POWER-8821", "month": "2026-10"}, token=token)
        self.assertEqual(st_fin, 200)
        st_fin2, _ = self._req("POST", "/api/payroll/finalize", {"companyId": "RLV-POWER-8821", "month": "2026-10"}, token=token)
        self.assertEqual(st_fin2, 409)

        # Pay W-102 ₹3000 once -> 200; duplicate idempotencyKey -> 400; overpayment -> 400
        st_pay1, _ = self._req("POST", "/api/payroll/pay", {
            "salaryRecordId": "SAL-2026-10-W-102", "amount": 3000, "paymentMode": "BANK_TRANSFER", "idempotencyKey": "PAY-W102-OCT"
        }, token=token)
        self.assertEqual(st_pay1, 200)
        st_pay_dup, _ = self._req("POST", "/api/payroll/pay", {
            "salaryRecordId": "SAL-2026-10-W-102", "amount": 3000, "paymentMode": "BANK_TRANSFER", "idempotencyKey": "PAY-W102-OCT"
        }, token=token)
        self.assertEqual(st_pay_dup, 400)
        st_pay_over, _ = self._req("POST", "/api/payroll/pay", {
            "salaryRecordId": "SAL-2026-10-W-102", "amount": 100, "paymentMode": "CASH", "idempotencyKey": "PAY-W102-OVER"
        }, token=token)
        self.assertEqual(st_pay_over, 400)

    def test_06_company_registration_enforces_email_otp(self):
        # Attempt registration without verified email OTP -> must fail 400
        st_unv, body_unv = self._req("POST", "/api/auth/register-company", {
            "name": "Unverified Co", "ownerName": "Test", "mobile": "9123456789",
            "email": "unverified@example.com", "password": "password123"
        })
        self.assertEqual(st_unv, 400)
        self.assertIn("OTP", body_unv["error"])

        # Seed verified OTP record via hash check and verify via /api/otp/verify
        email = "verified_new@example.com"
        self.db.save_otp("EMAIL", email, _hash_otp("EMAIL", email, "654321"), ttl_seconds=600, cooldown_seconds=0)
        st_bad, _ = self._req("POST", "/api/otp/verify", {"email": email, "otp": "111111"})
        self.assertEqual(st_bad, 400)
        st_ok, _ = self._req("POST", "/api/otp/verify", {"email": email, "otp": "654321"})
        self.assertEqual(st_ok, 200)

        st_reg, reg_body = self._req("POST", "/api/auth/register-company", {
            "name": "Verified Infra", "ownerName": "Owner", "mobile": "9123456780",
            "email": email, "password": "StrongPassword1"
        })
        self.assertEqual(st_reg, 201)
        self.assertTrue(reg_body["success"])

    def test_07_no_fake_apis_and_integration_status(self):
        for k in ("GST_API_KEY", "GST_PROVIDER", "WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "PHONE_OTP_PROVIDER", "PHONE_OTP_API_KEY"):
            os.environ.pop(k, None)

        # Compute valid checksum GSTIN dynamically for test (e.g. 29ABCDE1234F1Z + mod36 check)
        charset = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        prefix = "29ABCDE1234F1Z"
        factor, total = 1, 0
        for ch in prefix:
            d = factor * charset.index(ch)
            factor = 2 if factor == 1 else 1
            total += (d // 36) + (d % 36)
        valid_gstin = prefix + charset[(36 - (total % 36)) % 36]

        st_gst, gst_body = self._req("POST", "/api/gst/verify", {"gstin": valid_gstin})
        self.assertEqual(st_gst, 503)
        self.assertFalse(gst_body["verified"])
        self.assertEqual(gst_body["status"], "NOT_CONFIGURED")

        ok_bad, _ = validate_gstin_strict("07AAACR8821F1Z0")
        self.assertFalse(ok_bad)

        st_wa, wa_body = self._req("POST", "/api/whatsapp/verify-number", {"mobile": "9811122233"})
        self.assertEqual(st_wa, 503)
        self.assertEqual(wa_body["status"], "NOT_CONFIGURED")

        st_po, po_body = self._req("POST", "/api/phone-otp/send", {"mobile": "9811122233"})
        self.assertEqual(st_po, 503)
        self.assertEqual(po_body["status"], "NOT_CONFIGURED")

        _, res = self._req("POST", "/api/auth/login", {"loginId": "rlv@powersolutions.com", "password": "password123"})
        st_int, int_body = self._req("GET", "/api/integrations/status", token=res["token"])
        self.assertEqual(st_int, 200)
        self.assertEqual(int_body["integrations"]["gst"]["status"], "NOT_CONFIGURED")
        self.assertEqual(int_body["integrations"]["whatsapp"]["status"], "NOT_CONFIGURED")
        self.assertEqual(int_body["integrations"]["phoneOtp"]["status"], "NOT_CONFIGURED")
        self.assertEqual(int_body["integrations"]["database"]["status"], "CONNECTED")

    def test_08_static_binary_blocked_and_backup_integrity(self):
        st_exe, _ = self._req("GET", "/css/cloudflared.exe")
        self.assertEqual(st_exe, 403)
        ok_svg, _ = validate_image_data_url("data:image/svg+xml;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==")
        self.assertFalse(ok_svg)

        # Verify SQLite backups can be opened and restored cleanly
        bak = os.path.join(ROOT_DIR, "backups", "phase2_20261207", "attendance_v6.db.bak")
        self.assertTrue(os.path.exists(bak))
        c = sqlite3.connect(bak)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
