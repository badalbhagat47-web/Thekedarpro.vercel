"""
THEKEDAR PRO — Authoritative API Handler (Vercel Serverless + Local server.py)
Enforces server-side authentication, RBAC, tenant isolation, rate limiting,
audit logging, financial integrity, and non-fake external API integrations.
"""
import datetime
import json
import os
from http.server import BaseHTTPRequestHandler
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from api.db import Database
from api.email_templates import (
    render_admin_notification_email,
    render_gst_invoice_email,
    render_password_reset_email,
    render_payment_confirmation_email,
    render_salary_slip_email,
    render_worker_welcome_email,
)
from api.gst_engine import build_gst_report, calculate_gst_invoice
from api.integrations import (
    build_gmail_oauth_start_url,
    build_integration_status_report,
    check_whatsapp_connectivity,
    complete_gmail_oauth_callback,
    dispatch_whatsapp_event,
    process_whatsapp_webhook_event,
    retry_whatsapp_message,
    send_email_otp,
    send_email_via_integration,
    send_phone_otp,
    send_whatsapp_template,
    test_gmail_connection,
    test_gst_connection,
    verify_gstin_with_provider,
    verify_otp_code,
    verify_whatsapp_webhook_challenge,
)
from api.payroll import calculate_monthly_salary
from api.pdf_generator import generate_gst_invoice_pdf, generate_salary_slip_pdf
from api.security import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_session_token,
    extract_token_from_headers,
    has_permission,
    validate_image_data_url,
    verify_session_token,
)

_DB_INSTANCE: Optional[Database] = None


def get_db() -> Database:
    global _DB_INSTANCE
    if _DB_INSTANCE is None:
        _DB_INSTANCE = Database()
    return _DB_INSTANCE


class handler(BaseHTTPRequestHandler):
    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For") if self.headers else None
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def _cors_origin(self) -> str:
        allowed = os.environ.get("ALLOWED_ORIGIN", "").strip()
        origin = (self.headers.get("Origin") or "").strip() if self.headers else ""
        if allowed and origin == allowed:
            return allowed
        if origin and (origin.startswith("http://localhost:") or origin.startswith("http://127.0.0.1:")):
            return origin
        return allowed or ""

    def send_json(self, data: Any, status: int = 200, extra_headers: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        cors = self._cors_origin()
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors)
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def _read_raw_body(self) -> Optional[bytes]:
        cl_header = None
        if hasattr(self, "headers") and self.headers is not None:
            cl_header = self.headers.get("Content-Length") or self.headers.get("content-length")
        content_length = int(cl_header) if cl_header and str(cl_header).isdigit() else 0
        if content_length > 6 * 1024 * 1024:
            return None
        return self.rfile.read(content_length) if content_length > 0 else b""

    def _read_json_body(self) -> Dict[str, Any]:
        raw = self._read_raw_body()
        if raw is None:
            return {"__payload_too_large__": True}
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def _request_base_url(self) -> str:
        proto = (self.headers.get("X-Forwarded-Proto") or "http") if self.headers else "http"
        host = (self.headers.get("Host") or f"localhost:{os.environ.get('PORT', '8000')}") if self.headers else "localhost:8000"
        return f"{proto}://{host}"

    def send_text(self, text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(text.encode("utf-8"))

    def send_binary(self, data: bytes, filename: str, content_type: str = "application/pdf") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'inline; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _session_cookie_header(self, token: str, max_age: int) -> str:
        flags = "HttpOnly; Path=/; SameSite=Lax"
        if os.environ.get("VERCEL") or os.environ.get("APP_ENV") == "production":
            flags += "; Secure"
        return f"{SESSION_COOKIE_NAME}={token}; Max-Age={max_age}; {flags}"

    def _require_auth(self, required_permission: Optional[str] = None) -> Optional[Dict[str, Any]]:
        token = extract_token_from_headers(self.headers)
        claims = verify_session_token(token) if token else None
        if not claims:
            self.send_json({"success": False, "error": "Authentication required."}, status=401)
            return None
        if required_permission and not has_permission(claims.get("role", ""), required_permission):
            self.send_json({"success": False, "error": "Forbidden: insufficient role permissions."}, status=403)
            return None
        return claims

    def do_OPTIONS(self) -> None:
        self.send_response(200)
        cors = self._cors_origin()
        if cors:
            self.send_header("Access-Control-Allow-Origin", cors)
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        db = get_db()

        if path == "/api/health":
            with db.connect() as conn:
                user_cnt = conn.execute("SELECT COUNT(*) FROM users WHERE deleted_at IS NULL").fetchone()[0]
            supa_ok = bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY"))
            self.send_json({
                "status": "ok",
                "platform": "vercel" if os.environ.get("VERCEL") else "local",
                "db": "sqlite3_relational",
                "healthy": db.ping(),
                "hasUsers": bool(user_cnt > 0),
                "supabaseConfigured": supa_ok,
                "ephemeralWarning": bool(os.environ.get("VERCEL") and not supa_ok),
            })
            return

        if path == "/api/time":
            ist_tz = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
            now_ist = datetime.datetime.now(ist_tz)
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            self.send_json({
                "success": True,
                "iso_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "date_ist": now_ist.strftime("%Y-%m-%d"),
                "time_ist": now_ist.strftime("%H:%M:%S"),
                "time_24_ist": now_ist.strftime("%H:%M"),
                "year_month": now_ist.strftime("%Y-%m"),
                "timestamp_ms": int(now_ist.timestamp() * 1000),
            })
            return

        if path == "/api/auth/me":
            claims = self._require_auth()
            if not claims:
                return
            self.send_json({"success": True, "user": claims})
            return

        if path == "/api/full-store":
            claims = self._require_auth()
            if not claims:
                return
            self.send_json(db.get_scoped_store(claims))
            return

        if path == "/api/integrations/status":
            claims = self._require_auth("integrations:read")
            if not claims:
                return
            cid = None if claims["role"] == "SUPER_ADMIN" else claims.get("companyId")
            self.send_json({"success": True, "integrations": build_integration_status_report(db, company_id=cid)})
            return

        if path == "/api/integrations/logs":
            claims = self._require_auth("integrations:read")
            if not claims:
                return
            cid = None if claims["role"] == "SUPER_ADMIN" else claims.get("companyId")
            self.send_json({
                "success": True,
                "whatsappTemplates": db.list_whatsapp_templates(),
                "whatsappMessages": db.list_whatsapp_messages(company_id=cid, limit=40),
                "emailLogs": db.list_email_logs(company_id=cid, limit=40),
                "apiLogs": db.list_integration_api_logs(limit=40),
                "webhookEvents": db.list_webhook_events(limit=25),
            })
            return

        if path == "/api/whatsapp/webhook":
            qs = parse_qs(parsed.query)
            st, msg = verify_whatsapp_webhook_challenge(qs)
            self.send_text(msg, status=st)
            return

        if path == "/api/integrations/gmail/oauth/start":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            st, body = build_gmail_oauth_start_url(claims, self._request_base_url())
            self.send_json(body, status=st)
            return

        if path == "/api/integrations/gmail/oauth/callback":
            qs = parse_qs(parsed.query)
            err = (qs.get("error") or [""])[0]
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            if err:
                self.send_text(f"<h3>Gmail OAuth cancelled/denied: {err}</h3><a href='/#api-status'>Back to Thekedar Pro</a>", status=400, content_type="text/html; charset=utf-8")
                return
            if not code or not state:
                self.send_text("<h3>Missing OAuth code or state parameter.</h3><a href='/#api-status'>Back to Thekedar Pro</a>", status=400, content_type="text/html; charset=utf-8")
                return
            ok, detail = complete_gmail_oauth_callback(db, code, state, self._request_base_url())
            if ok:
                html_ok = f"<html><body style='font-family:Arial;padding:32px;background:#08172b;color:#f8fafc;'><h2>Gmail OAuth 2.0 Connected: {detail}</h2><p>Redirecting back to Thekedar Pro Integrations...</p><script>setTimeout(()=>window.location.href='/#api-status', 1200);</script></body></html>"
                self.send_text(html_ok, status=200, content_type="text/html; charset=utf-8")
            else:
                self.send_text(f"<h3>Gmail OAuth Error</h3><p>{detail}</p><a href='/#api-status'>Return to Thekedar Pro</a>", status=400, content_type="text/html; charset=utf-8")
            return

        if path == "/api/clients":
            claims = self._require_auth("invoices:read")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else (parse_qs(parsed.query).get("companyId") or [claims["companyId"]])[0]
            self.send_json({"success": True, "clients": db.list_clients(cid)})
            return

        if path == "/api/gst/invoices":
            claims = self._require_auth("invoices:read")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else (parse_qs(parsed.query).get("companyId") or [claims["companyId"]])[0]
            invs = db.list_gst_invoices(cid)
            self.send_json({"success": True, "invoices": invs, "report": build_gst_report(invs)})
            return

        if path == "/api/gst/reports":
            claims = self._require_auth("invoices:read")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else (parse_qs(parsed.query).get("companyId") or [claims["companyId"]])[0]
            invs = db.list_gst_invoices(cid)
            self.send_json({"success": True, "report": build_gst_report(invs)})
            return

        if path == "/api/gst/invoices/pdf":
            claims = self._require_auth("invoices:read")
            if not claims:
                return
            qs = parse_qs(parsed.query)
            inv_id = (qs.get("invoiceId") or [""])[0]
            cid = claims["companyId"]
            inv = db.get_gst_invoice(cid, inv_id)
            if not inv:
                self.send_json({"success": False, "error": "Invoice not found."}, status=404)
                return
            store = db.get_scoped_store(claims)
            comp = next((c for c in store["companies"] if c["id"] == cid), {"name": "THEKEDAR PRO"})
            client = next((c for c in db.list_clients(cid) if c["id"] == inv.get("clientId")), {"name": inv.get("clientName", "Client"), "gstin": inv.get("buyerGstin"), "email": inv.get("clientEmail"), "mobile": inv.get("clientMobile")})
            pdf_bytes = generate_gst_invoice_pdf(comp, client, inv)
            self.send_binary(pdf_bytes, f"Invoice_{inv['invoiceNumber']}.pdf")
            return

        if path == "/api/payroll/payslip/pdf":
            claims = self._require_auth()
            if not claims:
                return
            qs = parse_qs(parsed.query)
            worker_id = (qs.get("workerId") or [""])[0]
            ym = (qs.get("month") or [datetime.datetime.now().strftime("%Y-%m")])[0]
            store = db.get_scoped_store(claims)
            worker = next((w for w in store["workers"] if w["id"] == worker_id or w.get("workerId") == worker_id), None)
            if not worker:
                self.send_json({"success": False, "error": "Worker not found in your scope."}, status=404)
                return
            if claims["role"] == "WORKER" and worker["id"] != claims.get("workerId"):
                self.send_json({"success": False, "error": "Forbidden."}, status=403)
                return
            cid = worker["companyId"]
            comp = next((c for c in store["companies"] if c["id"] == cid), {"name": "THEKEDAR PRO"})
            att = [a for a in store["attendance"] if a["workerId"] == worker["id"] and str(a.get("date", "")).startswith(ym)]
            adv = [a for a in store["advances"] if a["workerId"] == worker["id"] and str(a.get("date", "")).startswith(ym)]
            hol = [h["date"] for h in store["companyAnnouncements"] if h["companyId"] == cid and h.get("type") == "PAID_HOLIDAY" and str(h.get("date", "")).startswith(ym)]
            sal = calculate_monthly_salary(worker, comp, att, adv, ym, holiday_dates=hol)
            pdf_bytes = generate_salary_slip_pdf(comp, worker, sal)
            self.send_binary(pdf_bytes, f"Payslip_{worker.get('workerId') or worker['id']}_{ym}.pdf")
            return

        if path == "/api/audit-logs":
            claims = self._require_auth("company:read")
            if not claims:
                return
            cid = None if claims["role"] == "SUPER_ADMIN" else claims["companyId"]
            self.send_json({"success": True, "logs": db.list_audit_logs(company_id=cid, limit=100)})
            return

        self.send_json({"error": "Endpoint not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        db = get_db()
        ip = self._client_ip()
        raw_body = self._read_raw_body()
        if raw_body is None:
            self.send_json({"success": False, "error": "Request payload too large."}, status=413)
            return

        # Meta WhatsApp Cloud API Webhook Receiver (validates X-Hub-Signature-256 against raw bytes)
        if path == "/api/whatsapp/webhook":
            st, body = process_whatsapp_webhook_event(db, raw_body, self.headers)
            self.send_json(body, status=st)
            return

        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception:
            payload = {}

        # --- AUTH: LOGIN ---
        if path == "/api/auth/login":
            if not db.check_rate_limit(f"login:{ip}", limit=30, window_seconds=300):
                self.send_json({"success": False, "error": "Too many login attempts. Please wait 5 minutes."}, status=429)
                return

            login_id = payload.get("loginId", "")
            password = payload.get("password", "")
            tab = payload.get("roleTab")
            ok, result = db.authenticate_user(login_id, password, requested_tab=tab)
            if not ok:
                db.log_audit("LOGIN_FAILED", "user", entity_id=str(login_id)[:64], details={"reason": result}, ip_address=ip)
                self.send_json({"success": False, "error": result}, status=401)
                return

            token = create_session_token(result)
            db.log_audit(
                "LOGIN_SUCCESS", "user", entity_id=result["uid"],
                company_id=None if result["role"] == "SUPER_ADMIN" else result["companyId"],
                actor_user_id=result["uid"], actor_role=result["role"], ip_address=ip,
            )
            self.send_json(
                {"success": True, "user": result, "token": token},
                status=200,
                extra_headers={"Set-Cookie": self._session_cookie_header(token, SESSION_TTL_SECONDS)},
            )
            return

        # --- AUTH: LOGOUT ---
        if path == "/api/auth/logout":
            self.send_json(
                {"success": True},
                status=200,
                extra_headers={"Set-Cookie": self._session_cookie_header("", 0)},
            )
            return

        # --- AUTH: CHANGE PASSWORD ---
        if path == "/api/auth/change-password":
            claims = self._require_auth()
            if not claims:
                return
            new_pw = str(payload.get("newPassword") or "")
            curr_pw = payload.get("currentPassword")
            skip_curr = bool(claims.get("isFirstLogin"))
            ok, msg = db.change_user_password(claims["uid"], new_pw, curr_pw, skip_current_check=skip_curr)
            if not ok:
                self.send_json({"success": False, "error": msg}, status=400)
                return
            claims["isFirstLogin"] = False
            new_token = create_session_token(claims)
            db.log_audit(
                "PASSWORD_CHANGED", "user", entity_id=claims["uid"],
                company_id=None if claims["role"] == "SUPER_ADMIN" else claims["companyId"],
                actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip,
            )
            self.send_json(
                {"success": True, "message": msg, "user": claims},
                status=200,
                extra_headers={"Set-Cookie": self._session_cookie_header(new_token, SESSION_TTL_SECONDS)},
            )
            return

        # --- ADMIN/COMPANY ADMIN: RESET WORKER PASSWORD ---
        if path == "/api/workers/reset-password":
            claims = self._require_auth("workers:write")
            if not claims:
                return
            worker_id = payload.get("workerId")
            new_pw = str(payload.get("newPassword") or "")
            if not worker_id or len(new_pw) < 4:
                self.send_json({"success": False, "error": "Valid workerId and password (min 4 chars) required."}, status=400)
                return
            with db.connect() as conn:
                w = conn.execute("SELECT user_id, company_id FROM workers WHERE id = ? AND deleted_at IS NULL", (worker_id,)).fetchone()
                if not w:
                    self.send_json({"success": False, "error": "Worker not found."}, status=404)
                    return
                if claims["role"] != "SUPER_ADMIN" and w["company_id"] != claims["companyId"]:
                    self.send_json({"success": False, "error": "Forbidden: cross-company access denied."}, status=403)
                    return
                ok, msg = db.change_user_password(w["user_id"], new_pw, skip_current_check=True)
                if ok:
                    conn.execute("UPDATE users SET must_reset_password = 1 WHERE id = ?", (w["user_id"],))
            db.log_audit(
                "WORKER_PASSWORD_RESET", "worker", entity_id=worker_id,
                company_id=w["company_id"], actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip,
            )
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 400)
            return

        # --- REGISTER COMPANY ---
        if path == "/api/auth/register-company":
            if not db.check_rate_limit(f"reg_comp:{ip}", limit=10, window_seconds=600):
                self.send_json({"success": False, "error": "Too many registration attempts. Please try again later."}, status=429)
                return
            ok, res = db.register_company(payload)
            if not ok:
                self.send_json({"success": False, "error": res}, status=400)
                return
            db.log_audit("COMPANY_REGISTERED", "company", entity_id=res["id"], company_id=res["id"], ip_address=ip)
            self.send_json({"success": True, "company": res}, status=201)
            return

        # --- SCOPED FULL STORE SYNC ---
        if path == "/api/full-store":
            claims = self._require_auth()
            if not claims:
                return
            for c in payload.get("companies", []):
                for field in ("logoUrl", "stampUrl"):
                    ok_img, err_img = validate_image_data_url(c.get(field))
                    if not ok_img:
                        self.send_json({"success": False, "error": err_img}, status=400)
                        return
            ok, msg = db.sync_scoped_store(claims, payload)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 409)
            return

        # --- DELETE COMPANY (SUPER ADMIN ONLY) ---
        if path == "/api/admin/delete-company":
            claims = self._require_auth("*")
            if not claims:
                return
            comp_id = payload.get("companyId")
            if not comp_id:
                self.send_json({"success": False, "error": "companyId required."}, status=400)
                return
            ok, msg = db.delete_company_by_id(comp_id)
            if ok:
                db.log_audit("COMPANY_DELETED", "company", entity_id=comp_id, actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 404)
            return

        # --- DELETE WORKER ---
        if path == "/api/workers/delete":
            claims = self._require_auth("workers:delete")
            if not claims:
                return
            worker_id = payload.get("workerId")
            cid = payload.get("companyId") if claims["role"] == "SUPER_ADMIN" else claims["companyId"]
            ok, msg = db.delete_worker_by_id(cid, worker_id)
            if ok:
                db.log_audit("WORKER_DELETED", "worker", entity_id=worker_id, company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 404)
            return

        # --- PAYROLL: CALCULATE / FINALIZE / PAY / ADVANCE REPAYMENT ---
        if path == "/api/payroll/calculate":
            claims = self._require_auth("payroll:read")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else (payload.get("companyId") or claims["companyId"])
            ym = str(payload.get("month") or "")
            if len(ym) != 7:
                self.send_json({"success": False, "error": "month (YYYY-MM) is required."}, status=400)
                return
            store = db.get_scoped_store(claims)
            comp = next((c for c in store["companies"] if c["id"] == cid), None)
            workers = [w for w in store["workers"] if w["companyId"] == cid]
            results = []
            for w in workers:
                att = [a for a in store["attendance"] if a["workerId"] == w["id"] and str(a.get("date", "")).startswith(ym)]
                adv = [a for a in store["advances"] if a["workerId"] == w["id"] and str(a.get("date", "")).startswith(ym)]
                hol = [h["date"] for h in store["companyAnnouncements"] if h["companyId"] == cid and h.get("type") == "PAID_HOLIDAY" and str(h.get("date", "")).startswith(ym)]
                results.append(calculate_monthly_salary(w, comp, att, adv, ym, holiday_dates=hol))
            self.send_json({"success": True, "month": ym, "records": results})
            return

        if path == "/api/payroll/finalize":
            claims = self._require_auth("payroll:finalize")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else payload.get("companyId")
            ym = str(payload.get("month") or "")
            if not cid or len(ym) != 7:
                self.send_json({"success": False, "error": "companyId and month (YYYY-MM) required."}, status=400)
                return
            ok, msg = db.finalize_month(cid, ym, claims["uid"], payload.get("summary") or {})
            if ok:
                db.log_audit("PAYROLL_FINALIZED", "finalized_months", entity_id=f"{cid}_{ym}", company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 409)
            return

        if path == "/api/payroll/pay":
            claims = self._require_auth("payroll:pay")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else payload.get("companyId")
            ok, msg = db.record_salary_payment(
                cid, str(payload.get("salaryRecordId") or ""),
                float(payload.get("amount") or 0),
                str(payload.get("paymentMode") or "BANK_TRANSFER"),
                str(payload.get("idempotencyKey") or ""),
                claims["uid"],
                str(payload.get("transactionRef") or ""),
                str(payload.get("notes") or ""),
            )
            if ok:
                db.log_audit("SALARY_PAYMENT", "salary_payments", entity_id=payload.get("salaryRecordId"), company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], details={"amount": payload.get("amount")}, ip_address=ip)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 400)
            return

        if path == "/api/advances/repay":
            claims = self._require_auth("advances:approve")
            if not claims:
                return
            cid = claims["companyId"] if claims["role"] != "SUPER_ADMIN" else payload.get("companyId")
            ok, msg = db.record_advance_repayment(
                cid, str(payload.get("advanceId") or ""),
                float(payload.get("amount") or 0),
                str(payload.get("repaymentMode") or "CASH"),
                str(payload.get("idempotencyKey") or ""),
                claims["uid"],
                payload.get("salaryRecordId"),
                str(payload.get("notes") or ""),
            )
            if ok:
                db.log_audit("ADVANCE_REPAYMENT", "advance_repayments", entity_id=payload.get("advanceId"), company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], details={"amount": payload.get("amount")}, ip_address=ip)
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 400)
            return

        # --- EXTERNAL APIS (REAL PROVIDERS ONLY; ZERO FAKE DATA) ---
        if path == "/api/gst/verify":
            if not db.check_rate_limit(f"gst:{ip}", limit=20, window_seconds=300):
                self.send_json({"success": False, "error": "Too many GST verification requests."}, status=429)
                return
            st, body = verify_gstin_with_provider(db, payload.get("gstin", ""))
            self.send_json(body, status=st)
            return

        if path == "/api/otp/send":
            if not db.check_rate_limit(f"email_otp:{ip}", limit=10, window_seconds=300):
                self.send_json({"success": False, "error": "Too many OTP requests. Please wait."}, status=429)
                return
            st, body = send_email_otp(db, payload.get("email", ""))
            self.send_json(body, status=st)
            return

        if path == "/api/otp/verify":
            if not db.check_rate_limit(f"email_otp_v:{ip}", limit=20, window_seconds=300):
                self.send_json({"success": False, "error": "Too many verification attempts."}, status=429)
                return
            st, body = verify_otp_code(db, "EMAIL", payload.get("email", ""), payload.get("otp", ""))
            self.send_json(body, status=st)
            return

        if path == "/api/otp/status":
            email = str(payload.get("email") or "").strip().lower()
            self.send_json({"success": True, "email": email, "verified": db.is_otp_verified("EMAIL", email)})
            return

        if path == "/api/phone-otp/send":
            if not db.check_rate_limit(f"phone_otp:{ip}", limit=8, window_seconds=300):
                self.send_json({"success": False, "error": "Too many Phone OTP requests. Please wait."}, status=429)
                return
            st, body = send_phone_otp(db, payload.get("mobile", ""))
            self.send_json(body, status=st)
            return

        if path == "/api/phone-otp/verify":
            if not db.check_rate_limit(f"phone_otp_v:{ip}", limit=15, window_seconds=300):
                self.send_json({"success": False, "error": "Too many verification attempts."}, status=429)
                return
            st, body = verify_otp_code(db, "PHONE", payload.get("mobile", ""), payload.get("otp", ""))
            self.send_json(body, status=st)
            return

        if path == "/api/whatsapp/verify-number":
            st_ok, _ = check_whatsapp_connectivity(db)
            if not st_ok:
                self.send_json({
                    "success": False,
                    "whatsappVerified": False,
                    "configured": False,
                    "status": "NOT_CONFIGURED",
                    "error": "WhatsApp Business API is NOT CONFIGURED. Phone verification requires Phone OTP credentials.",
                }, status=503)
                return
            mob = str(payload.get("mobile") or "").strip()
            if db.is_otp_verified("PHONE", mob):
                self.send_json({"success": True, "whatsappVerified": True, "message": "Phone verified via OTP."})
            else:
                self.send_json({
                    "success": False,
                    "whatsappVerified": False,
                    "configured": True,
                    "error": "Please verify this mobile number using Phone OTP.",
                }, status=400)
            return

        if path == "/api/whatsapp/send-template":
            claims = self._require_auth("company:write")
            if not claims:
                return
            ok, res = send_whatsapp_template(
                db,
                str(payload.get("mobile") or ""),
                str(payload.get("templateName") or ""),
                payload.get("params") or [],
                str(payload.get("language") or "en"),
                company_id=claims.get("companyId"),
            )
            self.send_json({"success": ok, **res}, status=200 if ok else (503 if not res.get("configured", True) else 502))
            return

        # --- PHASE 3: INTEGRATION TEST / RECONNECT / WHATSAPP EVENTS / GMAIL / GST INVOICING ---
        if path == "/api/integrations/test":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            service = str(payload.get("service") or "all").lower()
            cid = None if claims["role"] == "SUPER_ADMIN" else claims.get("companyId")
            results: Dict[str, Any] = {}
            if service in ("whatsapp", "all"):
                ok_w, res_w = check_whatsapp_connectivity(db)
                results["whatsapp"] = {"success": ok_w, **res_w}
            if service in ("gmail", "all"):
                ok_g, res_g = test_gmail_connection(db, cid)
                results["gmail"] = {"success": ok_g, **res_g}
            if service in ("gst", "all"):
                ok_gst, res_gst = test_gst_connection(db, payload.get("gstin"))
                results["gst"] = {"success": ok_gst, **res_gst}
            self.send_json({"success": True, "results": results, "integrations": build_integration_status_report(db, company_id=cid)})
            return

        if path == "/api/integrations/gmail/disconnect":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            cid = None if claims["role"] == "SUPER_ADMIN" else claims.get("companyId")
            db.disconnect_oauth_connection(cid, "GMAIL_API")
            db.update_integration_status("GMAIL_API", "gmail_oauth2", "CONFIGURED", error_msg="Gmail OAuth disconnected by admin.")
            db.log_audit("GMAIL_DISCONNECTED", "oauth_connections", company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], ip_address=ip)
            self.send_json({"success": True, "message": "Gmail OAuth connection removed."})
            return

        if path == "/api/integrations/whatsapp/send-event":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            ok, res = dispatch_whatsapp_event(
                db,
                claims.get("companyId") or "PLATFORM_GLOBAL",
                str(payload.get("eventKey") or ""),
                str(payload.get("mobile") or ""),
                payload.get("params") or [],
                worker_id=payload.get("workerId"),
            )
            self.send_json({"success": ok, **res}, status=200 if ok else (503 if not res.get("configured", True) else 502))
            return

        if path == "/api/integrations/whatsapp/retry":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            cid = None if claims["role"] == "SUPER_ADMIN" else claims.get("companyId")
            st, body = retry_whatsapp_message(db, str(payload.get("logId") or ""), company_id=cid)
            self.send_json(body, status=st)
            return

        if path == "/api/integrations/gmail/send":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            cid = claims.get("companyId")
            tpl_type = str(payload.get("templateType") or "admin_notification")
            to_email = str(payload.get("toEmail") or "")
            store = db.get_scoped_store(claims)
            comp = next((c for c in store["companies"] if c["id"] == cid), {"name": "THEKEDAR PRO"})
            attachment = None
            entity_ref = None

            if tpl_type == "salary_slip" and payload.get("workerId"):
                ym = str(payload.get("month") or datetime.datetime.now().strftime("%Y-%m"))
                worker = next((w for w in store["workers"] if w["id"] == payload["workerId"]), None)
                if not worker:
                    self.send_json({"success": False, "error": "Worker not found."}, status=404)
                    return
                att = [a for a in store["attendance"] if a["workerId"] == worker["id"] and str(a.get("date", "")).startswith(ym)]
                adv = [a for a in store["advances"] if a["workerId"] == worker["id"] and str(a.get("date", "")).startswith(ym)]
                hol = [h["date"] for h in store["companyAnnouncements"] if h["companyId"] == cid and h.get("type") == "PAID_HOLIDAY" and str(h.get("date", "")).startswith(ym)]
                sal = calculate_monthly_salary(worker, comp, att, adv, ym, holiday_dates=hol)
                tpl = render_salary_slip_email(comp, worker, sal)
                attachment = (f"Payslip_{worker.get('workerId') or worker['id']}_{ym}.pdf", generate_salary_slip_pdf(comp, worker, sal), "pdf")
                entity_ref = worker["id"]
                to_email = to_email or worker.get("email") or ""
            elif tpl_type == "gst_invoice" and payload.get("invoiceId"):
                inv = db.get_gst_invoice(cid, str(payload["invoiceId"]))
                if not inv:
                    self.send_json({"success": False, "error": "Invoice not found."}, status=404)
                    return
                client = {"name": inv.get("clientName", "Client"), "gstin": inv.get("buyerGstin"), "email": inv.get("clientEmail"), "mobile": inv.get("clientMobile")}
                tpl = render_gst_invoice_email(comp, client, inv)
                attachment = (f"Invoice_{inv['invoiceNumber']}.pdf", generate_gst_invoice_pdf(comp, client, inv), "pdf")
                entity_ref = inv["id"]
                to_email = to_email or inv.get("clientEmail") or ""
            elif tpl_type == "worker_welcome":
                worker = {"fullName": payload.get("workerName") or "Worker", "workerId": payload.get("workerCode") or "EMP", "jobRole": payload.get("jobRole") or "Worker", "department": "General", "dailyWage": payload.get("dailyWage") or 700}
                tpl = render_worker_welcome_email(comp, worker, self._request_base_url())
            elif tpl_type == "payment_confirmation":
                tpl = render_payment_confirmation_email(comp, str(payload.get("recipientName") or "Worker"), float(payload.get("amount") or 0), str(payload.get("mode") or "BANK_TRANSFER"), str(payload.get("ref") or ""))
            elif tpl_type == "password_reset":
                tpl = render_password_reset_email(str(payload.get("recipientName") or "User"), str(payload.get("message") or "Your account password was reset by Company Admin."))
            else:
                tpl = render_admin_notification_email(comp, str(payload.get("title") or "Thekedar Pro Notification"), str(payload.get("message") or "Automated test message from Thekedar Pro."), str(payload.get("severity") or "INFO"))

            st, res = send_email_via_integration(db, cid, to_email, tpl["subject"], tpl["html"], template_type=tpl_type, attachment=attachment, entity_ref=entity_ref)
            self.send_json(res, status=st)
            return

        if path == "/api/integrations/gmail/retry":
            claims = self._require_auth("integrations:write")
            if not claims:
                return
            log_row = db.get_email_log(str(payload.get("logId") or ""))
            if not log_row:
                self.send_json({"success": False, "error": "Email log not found."}, status=404)
                return
            cid = claims.get("companyId")
            if claims["role"] != "SUPER_ADMIN" and log_row.get("company_id") and log_row["company_id"] != cid:
                self.send_json({"success": False, "error": "Forbidden."}, status=403)
                return
            store = db.get_scoped_store(claims)
            comp = next((c for c in store["companies"] if c["id"] == (log_row.get("company_id") or cid)), {"name": "THEKEDAR PRO"})
            tpl = render_admin_notification_email(comp, log_row["subject"], f"Retry dispatch for {log_row['template_type']} notification.", "INFO")
            st, res = send_email_via_integration(db, cid, log_row["recipient_email"], log_row["subject"], tpl["html"], template_type=log_row["template_type"])
            db.update_email_log(log_row["id"], "RETRIED_SENT" if st == 200 else log_row["delivery_status"], res.get("messageId"), res.get("error"), retry_increment=1)
            self.send_json(res, status=st)
            return

        if path == "/api/clients":
            claims = self._require_auth("invoices:write")
            if not claims:
                return
            if not str(payload.get("name") or "").strip():
                self.send_json({"success": False, "error": "Client name is required."}, status=400)
                return
            client = db.create_client(claims["companyId"], payload)
            self.send_json({"success": True, "client": client}, status=201)
            return

        if path == "/api/gst/invoices":
            claims = self._require_auth("invoices:write")
            if not claims:
                return
            cid = claims["companyId"]
            store = db.get_scoped_store(claims)
            comp = next((c for c in store["companies"] if c["id"] == cid), {})
            ok_c, calc = calculate_gst_invoice(
                comp.get("gstin"),
                payload.get("buyerGstin"),
                payload.get("items") or [],
                payload.get("placeOfSupplyCode"),
            )
            if not ok_c:
                self.send_json({"success": False, **calc}, status=400)
                return
            inv_no = str(payload.get("invoiceNumber") or f"INV-{datetime.datetime.now().strftime('%Y%m%d')}-{cid[-4:]}").strip()
            try:
                inv = db.create_gst_invoice(cid, payload.get("clientId"), inv_no, (payload.get("buyerGstin") or "").strip().upper() or None, calc)
            except Exception as ex:
                self.send_json({"success": False, "error": f"Duplicate or invalid invoice: {ex}"}, status=409)
                return
            db.log_audit("GST_INVOICE_CREATED", "invoices", entity_id=inv["id"], company_id=cid, actor_user_id=claims["uid"], actor_role=claims["role"], details={"totalAmount": inv["totalAmount"]}, ip_address=ip)
            self.send_json({"success": True, "invoice": inv}, status=201)
            return

        if path == "/api/gst/invoices/pay":
            claims = self._require_auth("invoices:write")
            if not claims:
                return
            ok, msg = db.mark_gst_invoice_paid(claims["companyId"], str(payload.get("invoiceId") or ""))
            self.send_json({"success": ok, "message": msg}, status=200 if ok else 404)
            return

        self.send_json({"error": "Endpoint not found"}, status=404)
