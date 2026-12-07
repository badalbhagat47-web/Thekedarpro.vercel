"""
SQLite -> Supabase PostgreSQL Migration & Dry-Run Verification Tool.
Usage:
  python scripts/migrate_sqlite_to_postgres.py --dry-run
  python scripts/migrate_sqlite_to_postgres.py --generate-sql backups/phase2_20261207/postgres_seed.sql
"""
import argparse
import json
import os
import sqlite3
import sys
import uuid
from typing import Any, Dict

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from api.security import hash_password  # noqa: E402


def deterministic_uuid(namespace: str, key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"thekedarpro:{namespace}:{key}"))


def sql_str(val: Any) -> str:
    if val is None:
        return "NULL"
    s = str(val).replace("'", "''")
    return f"'{s}'"


def load_merged_legacy(root: str) -> Dict[str, Any]:
    merged: Dict[str, Any] = {
        "companies": {},
        "workers": {},
        "codes": {},
        "attendance": {},
        "advances": {},
        "holidays": {},
    }
    for db_name in ("attendance.db", "attendance_v6.db"):
        p = os.path.join(root, db_name)
        if not os.path.exists(p):
            continue
        conn = sqlite3.connect(p)
        row = conn.execute("SELECT val FROM app_state WHERE key = 'store_data'").fetchone()
        conn.close()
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
            merged["attendance"][f"{a['workerId']}_{a['date']}"] = a
        for adv in data.get("advances", []):
            merged["advances"][adv["id"]] = adv
        for ann in data.get("companyAnnouncements", []):
            merged["holidays"][ann["id"]] = ann
    return merged


def generate_sql_statements(merged: Dict[str, Any]) -> str:
    lines = [
        "-- Generated PostgreSQL Migration Seed (Deterministic UUIDs + PBKDF2 Password Hashes)",
        "BEGIN;",
    ]
    for cid, c in merged["companies"].items():
        comp_uuid = deterministic_uuid("company", cid)
        admin_uuid = deterministic_uuid("user", f"admin:{cid}")
        pw_hash = hash_password(c.get("password") or "ChangeMe@123")
        lines.append(
            "INSERT INTO companies (id, legacy_id, name, legal_name, trade_name, gst_status, gstin, business_type, "
            "owner_name, mobile, email, email_verified, address, tagline, website, status, settings, subscription) VALUES ("
            f"{sql_str(comp_uuid)}, {sql_str(cid)}, {sql_str(c['name'])}, {sql_str(c.get('legalName') or c['name'])}, "
            f"{sql_str(c.get('tradeName') or c['name'])}, {sql_str(c.get('gstStatus') or 'NON_GST_REGISTERED')}, "
            f"{sql_str(c.get('gstin'))}, {sql_str(c.get('businessType') or 'Proprietorship')}, "
            f"{sql_str(c.get('ownerName') or c['name'])}, {sql_str(c.get('mobile') or '')}, "
            f"{sql_str(str(c.get('email') or '').lower())}, TRUE, {sql_str(c.get('address') or '')}, "
            f"{sql_str(c.get('tagline') or '')}, {sql_str(c.get('website') or '')}, "
            f"{sql_str(c.get('status') or 'ACTIVE')}, {sql_str(json.dumps(c.get('settings') or {}))}::jsonb, "
            f"{sql_str(json.dumps(c.get('subscription') or {}))}::jsonb) ON CONFLICT (legacy_id) DO NOTHING;"
        )
        lines.append(
            "INSERT INTO users (id, company_id, role_id, role_code, full_name, email, mobile, password_hash, status) "
            f"SELECT {sql_str(admin_uuid)}, {sql_str(comp_uuid)}, ur.id, 'COMPANY_ADMIN', "
            f"{sql_str(c.get('ownerName') or c['name'])}, {sql_str(str(c.get('email') or '').lower())}, "
            f"{sql_str(c.get('mobile') or '')}, {sql_str(pw_hash)}, {sql_str(c.get('status') or 'ACTIVE')} "
            "FROM user_roles ur WHERE ur.code = 'COMPANY_ADMIN' ON CONFLICT DO NOTHING;"
        )

    for wid, w in merged["workers"].items():
        comp_uuid = deterministic_uuid("company", w["companyId"])
        w_uuid = deterministic_uuid("worker", wid)
        u_uuid = deterministic_uuid("user", f"worker:{wid}")
        pw_hash = hash_password(w.get("password") or "password123")
        lines.append(
            "INSERT INTO users (id, company_id, role_id, role_code, full_name, email, mobile, password_hash, must_reset_password, status) "
            f"SELECT {sql_str(u_uuid)}, {sql_str(comp_uuid)}, ur.id, 'WORKER', {sql_str(w['fullName'])}, "
            f"{sql_str(str(w.get('email') or '').lower() or None)}, {sql_str(w['mobile'])}, {sql_str(pw_hash)}, "
            f"{'TRUE' if w.get('isFirstLogin') else 'FALSE'}, {sql_str(w.get('status') or 'ACTIVE')} "
            "FROM user_roles ur WHERE ur.code = 'WORKER' ON CONFLICT DO NOTHING;"
        )
        lines.append(
            "INSERT INTO workers (id, legacy_id, company_id, user_id, employee_code, full_name, mobile, email, "
            "job_role, department, unit, salary_type, daily_wage, ot_rate_per_hour, joining_date, status, registration_code) VALUES ("
            f"{sql_str(w_uuid)}, {sql_str(wid)}, {sql_str(comp_uuid)}, {sql_str(u_uuid)}, "
            f"{sql_str(w.get('workerId') or wid)}, {sql_str(w['fullName'])}, {sql_str(w['mobile'])}, "
            f"{sql_str(str(w.get('email') or '').lower() or None)}, {sql_str(w.get('jobRole') or 'Worker')}, "
            f"{sql_str(w.get('department') or 'General')}, {sql_str(w.get('unit') or 'Main Site')}, "
            f"{sql_str(w.get('salaryType') or 'DAILY')}, {float(w.get('dailyWage') or 700)}, "
            f"{float(w.get('otRatePerHour') or 100)}, {sql_str(w.get('joiningDate') or '2026-01-01')}, "
            f"{sql_str(w.get('status') or 'ACTIVE')}, {sql_str(w.get('joinedCode'))}) ON CONFLICT (legacy_id) DO NOTHING;"
        )
        lines.append(
            "INSERT INTO worker_profiles (worker_id, company_id, address, documents_note) VALUES ("
            f"{sql_str(w_uuid)}, {sql_str(comp_uuid)}, {sql_str(w.get('address') or '')}, {sql_str(w.get('documents') or '')}"
            ") ON CONFLICT (worker_id) DO NOTHING;"
        )

    for _, a in merged["attendance"].items():
        comp_uuid = deterministic_uuid("company", a["companyId"])
        w_uuid = deterministic_uuid("worker", a["workerId"])
        a_uuid = deterministic_uuid("attendance", a["id"])
        lines.append(
            "INSERT INTO attendance (id, legacy_id, company_id, worker_id, attendance_date, check_in_time, check_out_time, "
            "status, ot_hours, work_location, work_note) VALUES ("
            f"{sql_str(a_uuid)}, {sql_str(a['id'])}, {sql_str(comp_uuid)}, {sql_str(w_uuid)}, {sql_str(a['date'])}, "
            f"{sql_str(a.get('checkIn'))}, {sql_str(a.get('checkOut'))}, {sql_str(a.get('status') or 'PENDING')}, "
            f"{float(a.get('otHours') or 0)}, {sql_str(a.get('workLocation') or '')}, {sql_str(a.get('workNote') or '')}"
            ") ON CONFLICT (worker_id, attendance_date) DO NOTHING;"
        )

    for adv_id, adv in merged["advances"].items():
        comp_uuid = deterministic_uuid("company", adv["companyId"])
        w_uuid = deterministic_uuid("worker", adv["workerId"])
        u_adv = deterministic_uuid("advance", adv_id)
        amt = float(adv.get("amount") or 0)
        st = str(adv.get("status") or "APPROVED").upper()
        lines.append(
            "INSERT INTO advances (id, legacy_id, company_id, worker_id, amount, outstanding_amount, advance_date, reason, status, idempotency_key) VALUES ("
            f"{sql_str(u_adv)}, {sql_str(adv_id)}, {sql_str(comp_uuid)}, {sql_str(w_uuid)}, {amt}, {amt if st == 'APPROVED' else 0}, "
            f"{sql_str(adv.get('date') or '2026-10-01')}, {sql_str(adv.get('reason') or 'Advance')}, {sql_str(st)}, {sql_str('MIG-' + adv_id)}"
            ") ON CONFLICT (legacy_id) DO NOTHING;"
        )

    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate Thekedar Pro SQLite records to PostgreSQL SQL.")
    parser.add_argument("--dry-run", action="store_true", help="Validate merge counts without writing files.")
    parser.add_argument("--generate-sql", metavar="PATH", help="Write PostgreSQL migration SQL to file.")
    args = parser.parse_args()

    merged = load_merged_legacy(ROOT_DIR)
    adv_sum = sum(float(a.get("amount") or 0) for a in merged["advances"].values())
    print(f"[DRY-RUN SUMMARY] Companies={len(merged['companies'])}, Workers={len(merged['workers'])}, "
          f"Codes={len(merged['codes'])}, Attendance={len(merged['attendance'])}, "
          f"Advances={len(merged['advances'])} (Total ₹{adv_sum:.2f})")

    if args.generate_sql:
        sql_text = generate_sql_statements(merged)
        out_path = os.path.abspath(args.generate_sql)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(sql_text)
        print(f"[GENERATED] Wrote PostgreSQL seed SQL to {out_path}")


if __name__ == "__main__":
    main()
