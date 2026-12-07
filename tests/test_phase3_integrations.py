"""
THEKEDAR PRO — Phase 3 Real API Integrations Automated Test Suite
Verifies encryption, DB migrations, WhatsApp Cloud API webhooks/events/retries,
Gmail OAuth 2.0 + HTML/PDF templates, GST billing/CGST/SGST/IGST/PDF/rate-limits,
and strict zero-secret / non-fake behavior.
"""
import hashlib
import hmac
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from typing import Any
from unittest.mock import patch

import api.index as api_index
from api.db import Database
from api.gst_engine import calculate_gst_invoice
from api.security import decrypt_secret_blob, encrypt_secret_blob, validate_gstin_strict


class _FakeHTTPResponse:
    def __init__(self, status: int, body: dict):
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _MockReqHeaders(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default


def _invoke_api(method: str, path: str, payload: Any = None, headers: dict = None):
    raw_bytes = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else (payload or b"")
    req_headers = _MockReqHeaders(headers or {})
    if raw_bytes and "Content-Length" not in req_headers:
        req_headers["Content-Length"] = str(len(raw_bytes))

    h = api_index.handler.__new__(api_index.handler)
    h.path = path
    h.headers = req_headers
    h.client_address = ("127.0.0.1", 54321)
    h.rfile = io.BytesIO(raw_bytes)
    h.wfile = io.BytesIO()
    h._status = 200
    h._resp_headers = {}

    def _send_response(code, message=None):
        h._status = code

    def _send_header(k, v):
        h._resp_headers[k.lower()] = v

    h.send_response = _send_response
    h.send_header = _send_header
    h.end_headers = lambda: None

    if method == "GET":
        h.do_GET()
    else:
        h.do_POST()
    return h._status, h._resp_headers, h.wfile.getvalue()


class TestPhase3Integrations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.mkdtemp(prefix="thekedar_p3_")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        shutil.copy2(os.path.join(root, "thekedar_erp.db"), os.path.join(cls.tmp_dir, "thekedar_erp.db"))
        cls.db = Database(db_path=os.path.join(cls.tmp_dir, "thekedar_erp.db"))
        api_index._DB_INSTANCE = cls.db

        # Sign in as existing Company Admin
        st, _, raw = _invoke_api(
            "POST", "/api/auth/login",
            {"loginId": "rlv@powersolutions.com", "password": "password123", "roleTab": "COMPANY"},
        )
        assert st == 200
        data = json.loads(raw.decode("utf-8"))
        cls.admin_token = data["token"]
        cls.admin_headers = {"Authorization": f"Bearer {cls.admin_token}"}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def test_01_token_encryption_roundtrip_and_tamper(self):
        secret = "ya29.test-oauth-access-token-12345"
        blob = encrypt_secret_blob(secret)
        self.assertTrue(blob.startswith("v1$"))
        self.assertNotIn(secret, blob)
        self.assertEqual(decrypt_secret_blob(blob), secret)
        tampered = blob[:-4] + ("AAAA" if not blob.endswith("AAAA") else "BBBB")
        self.assertIsNone(decrypt_secret_blob(tampered))

    def test_02_non_fake_unconfigured_defaults_and_templates_seeded(self):
        templates = self.db.list_whatsapp_templates()
        self.assertGreaterEqual(len(templates), 10)
        keys = {t["event_key"] for t in templates}
        self.assertIn("worker_registration", keys)
        self.assertIn("salary_slip_notification", keys)
        self.assertIn("project_notification", keys)

        st, _, raw = _invoke_api("GET", "/api/integrations/status", headers=self.admin_headers)
        self.assertEqual(st, 200)
        ints = json.loads(raw.decode("utf-8"))["integrations"]
        self.assertEqual(ints["whatsapp"]["status"], "NOT_CONFIGURED")
        self.assertEqual(ints["gmail"]["status"], "NOT_CONFIGURED")
        self.assertEqual(ints["gst"]["status"], "NOT_CONFIGURED")
        self.assertEqual(ints["database"]["status"], "CONNECTED")

        # Unauthenticated status access must fail
        st_unauth, _, _ = _invoke_api("GET", "/api/integrations/status")
        self.assertEqual(st_unauth, 401)

    def test_03_whatsapp_webhook_and_events_with_mocked_meta_api(self):
        env_patch = {
            "WHATSAPP_TOKEN": "EAAG_TEST_TOKEN_SECRET",
            "WHATSAPP_PHONE_NUMBER_ID": "123456789012345",
            "WHATSAPP_WABA_ID": "999888777",
            "WHATSAPP_WEBHOOK_VERIFY_TOKEN": "verify_secret_abc",
            "WHATSAPP_APP_SECRET": "app_secret_xyz",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            # 1. Challenge GET verification
            st_ok, _, raw_ok = _invoke_api(
                "GET",
                "/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=verify_secret_abc&hub.challenge=CHAL991",
            )
            self.assertEqual(st_ok, 200)
            self.assertEqual(raw_ok.decode("utf-8"), "CHAL991")

            st_bad, _, _ = _invoke_api(
                "GET",
                "/api/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=CHAL991",
            )
            self.assertEqual(st_bad, 403)

            # 2. Outgoing template event
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(200, {"messages": [{"id": "wamid.HBgM123"}]})):
                st_send, _, raw_send = _invoke_api(
                    "POST",
                    "/api/integrations/whatsapp/send-event",
                    {"eventKey": "salary_generated", "mobile": "7542810377", "params": ["Ramesh", "2026-12", "18500"]},
                    headers=self.admin_headers,
                )
            self.assertEqual(st_send, 200)
            res_send = json.loads(raw_send.decode("utf-8"))
            self.assertTrue(res_send["success"])
            self.assertEqual(res_send["messageId"], "wamid.HBgM123")

            # 3. Webhook POST signature verification & delivery status update
            wb_payload = json.dumps({
                "object": "whatsapp_business_account",
                "entry": [{
                    "changes": [{
                        "value": {
                            "statuses": [{"id": "wamid.HBgM123", "status": "delivered"}],
                        }
                    }]
                }],
            }).encode("utf-8")
            sig = "sha256=" + hmac.new(b"app_secret_xyz", wb_payload, hashlib.sha256).hexdigest()

            st_bad_sig, _, _ = _invoke_api("POST", "/api/whatsapp/webhook", wb_payload, headers={"X-Hub-Signature-256": "sha256=deadbeef"})
            self.assertEqual(st_bad_sig, 403)

            st_wb, _, raw_wb = _invoke_api("POST", "/api/whatsapp/webhook", wb_payload, headers={"X-Hub-Signature-256": sig})
            self.assertEqual(st_wb, 200)
            self.assertEqual(json.loads(raw_wb.decode("utf-8"))["statusesProcessed"], 1)

            msgs = self.db.list_whatsapp_messages(limit=5)
            matched = [m for m in msgs if m["wa_message_id"] == "wamid.HBgM123"]
            self.assertEqual(matched[0]["delivery_status"], "DELIVERED")

    def test_04_gmail_oauth_flow_encrypted_storage_and_pdf_email(self):
        env_patch = {
            "GOOGLE_CLIENT_ID": "test-google-client-id.apps.googleusercontent.com",
            "GOOGLE_CLIENT_SECRET": "test-google-client-secret",
            "GOOGLE_REDIRECT_URI": "http://localhost:8000/api/integrations/gmail/oauth/callback",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            # 1. Start OAuth
            st_s, _, raw_s = _invoke_api("GET", "/api/integrations/gmail/oauth/start", headers=self.admin_headers)
            self.assertEqual(st_s, 200)
            auth_url = json.loads(raw_s.decode("utf-8"))["authUrl"]
            self.assertIn("https://accounts.google.com/o/oauth2/v2/auth", auth_url)
            self.assertIn("gmail.send", auth_url)

            import urllib.parse
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
            state_tok = qs["state"][0]

            # 2. OAuth Callback exchange
            def _fake_google_urlopen(req, context=None, timeout=8):
                u = req.full_url
                if "oauth2.googleapis.com/token" in u:
                    return _FakeHTTPResponse(200, {"access_token": "ya29.real_mock_tok", "refresh_token": "1//mock_refresh", "expires_in": 3600})
                if "googleapis.com/oauth2/v2/userinfo" in u:
                    return _FakeHTTPResponse(200, {"email": "badalbhagat70@gmail.com"})
                if "gmail.googleapis.com/gmail/v1/users/me/messages/send" in u:
                    return _FakeHTTPResponse(200, {"id": "gmail_msg_991"})
                return _FakeHTTPResponse(404, {})

            with patch("urllib.request.urlopen", side_effect=_fake_google_urlopen):
                st_cb, _, raw_cb = _invoke_api(
                    "GET",
                    f"/api/integrations/gmail/oauth/callback?code=4/authcode&state={urllib.parse.quote(state_tok)}",
                )
                self.assertEqual(st_cb, 200)
                self.assertIn("badalbhagat70@gmail.com", raw_cb.decode("utf-8"))

                # Verify tokens are encrypted at rest in DB
                conn = self.db.get_oauth_connection("RLV-POWER-8821", "GMAIL_API")
                self.assertIsNotNone(conn)
                self.assertNotIn("ya29.real_mock_tok", conn["access_token_enc"])
                self.assertEqual(decrypt_secret_blob(conn["access_token_enc"]), "ya29.real_mock_tok")

                # Verify status never returns secret token
                st_stat, _, raw_stat = _invoke_api("GET", "/api/integrations/status", headers=self.admin_headers)
                self.assertEqual(st_stat, 200)
                stat_text = raw_stat.decode("utf-8")
                self.assertNotIn("ya29.real_mock_tok", stat_text)
                self.assertNotIn("1//mock_refresh", stat_text)
                self.assertEqual(json.loads(stat_text)["integrations"]["gmail"]["status"], "CONNECTED")

                # 3. Send Salary Slip PDF email via Gmail API
                store = self.db.get_scoped_store({"role": "COMPANY_ADMIN", "companyId": "RLV-POWER-8821"})
                worker_id = store["workers"][0]["id"]
                st_mail, _, raw_mail = _invoke_api(
                    "POST",
                    "/api/integrations/gmail/send",
                    {"templateType": "salary_slip", "workerId": worker_id, "month": "2026-12", "toEmail": "badalbhagat70@gmail.com"},
                    headers=self.admin_headers,
                )
                self.assertEqual(st_mail, 200)
                self.assertEqual(json.loads(raw_mail.decode("utf-8"))["messageId"], "gmail_msg_991")

    def test_05_gst_calculation_invoice_pdf_and_masked_api_logs(self):
        # 1. Intra-state CGST + SGST calculation
        ok_i, calc_intra = calculate_gst_invoice("07AAACR8821F1Z5", None, [{"description": "Wiring Work", "quantity": 2, "unitPrice": 1000, "gstRate": 18}], "07")
        self.assertTrue(ok_i)
        self.assertEqual(calc_intra["supplyType"], "INTRA_STATE")
        self.assertEqual(calc_intra["cgstAmount"], 180.0)
        self.assertEqual(calc_intra["sgstAmount"], 180.0)
        self.assertEqual(calc_intra["igstAmount"], 0.0)
        self.assertEqual(calc_intra["totalAmount"], 2360.0)

        # 2. Create invoice via API & download genuine PDF
        st_inv, _, raw_inv = _invoke_api(
            "POST",
            "/api/gst/invoices",
            {"invoiceNumber": "INV-P3-001", "items": [{"description": "Panel Setup", "quantity": 1, "unitPrice": 10000, "gstRate": 18}]},
            headers=self.admin_headers,
        )
        self.assertEqual(st_inv, 201)
        inv = json.loads(raw_inv.decode("utf-8"))["invoice"]

        st_pdf, hdr_pdf, raw_pdf = _invoke_api("GET", f"/api/gst/invoices/pdf?invoiceId={inv['id']}", headers=self.admin_headers)
        self.assertEqual(st_pdf, 200)
        self.assertIn("application/pdf", hdr_pdf.get("content-type", ""))
        self.assertTrue(raw_pdf.startswith(b"%PDF-1.4"))

        # 3. Reports check
        st_rep, _, raw_rep = _invoke_api("GET", "/api/gst/reports", headers=self.admin_headers)
        self.assertEqual(st_rep, 200)
        self.assertEqual(json.loads(raw_rep.decode("utf-8"))["report"]["invoiceCount"], 1)

        # 4. Verify GSTIN provider call masks key in integration_api_logs & handles 429 retry
        prefix14 = "07AAACR8821F1Z"
        charset = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        factor, total = 1, 0
        for ch in prefix14:
            d = factor * charset.index(ch)
            factor = 2 if factor == 1 else 1
            total += (d // 36) + (d % 36)
        valid_gstin = prefix14 + charset[(36 - (total % 36)) % 36]

        calls = {"n": 0}
        def _rate_limit_then_ok(req, context=None, timeout=8):
            calls["n"] += 1
            if calls["n"] == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "0"}, io.BytesIO(b'{"message":"Slow down"}'))
            return _FakeHTTPResponse(200, {"flag": True, "data": {"lgnm": "TEST INFRA PVT LTD", "sts": "Active", "pradr": {"addr": {"stcd": "Delhi"}}}})

        with patch.dict(os.environ, {"GST_PROVIDER": "gstincheck", "GST_API_KEY": "SECRET_GST_KEY_999"}, clear=False):
            with patch("urllib.request.urlopen", side_effect=_rate_limit_then_ok):
                st_g, _, raw_g = _invoke_api(
                    "POST", "/api/gst/verify",
                    {"gstin": valid_gstin}, headers=self.admin_headers,
                )
                self.assertEqual(st_g, 200)
                self.assertEqual(json.loads(raw_g.decode("utf-8"))["data"]["legalName"], "TEST INFRA PVT LTD")
                self.assertEqual(calls["n"], 2)

        api_logs = self.db.list_integration_api_logs("GST_API", limit=5)
        self.assertGreaterEqual(len(api_logs), 1)
        self.assertNotIn("SECRET_GST_KEY_999", api_logs[0]["endpoint"])
        self.assertEqual(api_logs[0]["rate_limited"], 1)
        self.assertEqual(api_logs[0]["retry_count"], 1)

    def test_06_gst_a_to_z_validation_6AALPY8502A2ZO(self):
        # 1. Exact 14-char missing leading zero diagnostic
        ok14, msg14 = validate_gstin_strict("6AALPY8502A2ZO")
        self.assertFalse(ok14)
        self.assertIn("14 characters", msg14)
        self.assertIn("Haryana", msg14)
        self.assertIn("06AALPY8502A2ZO", msg14)

        # 2. Exact 15-char valid Haryana GSTIN
        ok15, clean15 = validate_gstin_strict("06AALPY8502A2ZO")
        self.assertTrue(ok15)
        self.assertEqual(clean15, "06AALPY8502A2ZO")

        # 3. '0' vs 'O' check digit typo diagnostic
        ok_zero, msg_zero = validate_gstin_strict("06AALPY8502A2Z0")
        self.assertFalse(ok_zero)
        self.assertIn("got '0', expected 'O'", msg_zero)

        # 4. Invalid state code diagnostic
        ok_st, msg_st = validate_gstin_strict("00AALPY8502A2ZO")
        self.assertFalse(ok_st)
        self.assertIn("state code '00'", msg_st)

        # 5. API /api/gst/verify with 6AALPY8502A2ZO -> 400 exact diagnostic; 06AALPY8502A2ZO unconfigured -> 503 non-fake
        st14, _, raw14 = _invoke_api("POST", "/api/gst/verify", {"gstin": "6AALPY8502A2ZO"}, headers=self.admin_headers)
        self.assertEqual(st14, 400)
        self.assertIn("06AALPY8502A2ZO", json.loads(raw14.decode("utf-8"))["error"])

        st15, _, raw15 = _invoke_api("POST", "/api/gst/verify", {"gstin": "06AALPY8502A2ZO"}, headers=self.admin_headers)
        self.assertEqual(st15, 503)
        self.assertEqual(json.loads(raw15.decode("utf-8"))["status"], "NOT_CONFIGURED")

        # 6. Inter-state IGST vs Intra-state CGST+SGST for 06AALPY8502A2ZO
        ok_inter, calc_inter = calculate_gst_invoice("07ASRPB9910D1ZR", "06AALPY8502A2ZO", [{"description": "Cable Laying", "quantity": 1, "unitPrice": 10000, "gstRate": 18}])
        self.assertTrue(ok_inter)
        self.assertEqual(calc_inter["supplyType"], "INTER_STATE")
        self.assertEqual(calc_inter["placeOfSupply"], "Haryana")
        self.assertEqual(calc_inter["igstAmount"], 1800.0)
        self.assertEqual(calc_inter["cgstAmount"], 0.0)

        ok_intra, calc_intra = calculate_gst_invoice("06AALPY8502A2ZO", "06AALPY8502A2ZO", [{"description": "Cable Laying", "quantity": 1, "unitPrice": 10000, "gstRate": 18}])
        self.assertTrue(ok_intra)
        self.assertEqual(calc_intra["supplyType"], "INTRA_STATE")
        self.assertEqual(calc_intra["cgstAmount"], 900.0)
        self.assertEqual(calc_intra["sgstAmount"], 900.0)

        # 7. Reject invalid buyer GSTIN on invoice POST, accept valid 06AALPY8502A2ZO
        st_bad_inv, _, raw_bad_inv = _invoke_api(
            "POST", "/api/gst/invoices",
            {"buyerGstin": "6AALPY8502A2ZO", "items": [{"description": "Work", "quantity": 1, "unitPrice": 1000, "gstRate": 18}]},
            headers=self.admin_headers,
        )
        self.assertEqual(st_bad_inv, 400)
        self.assertIn("06AALPY8502A2ZO", json.loads(raw_bad_inv.decode("utf-8"))["error"])

        st_ok_inv, _, raw_ok_inv = _invoke_api(
            "POST", "/api/gst/invoices",
            {"invoiceNumber": "INV-HR-001", "buyerGstin": "06AALPY8502A2ZO", "items": [{"description": "Work", "quantity": 1, "unitPrice": 1000, "gstRate": 18}]},
            headers=self.admin_headers,
        )
        self.assertEqual(st_ok_inv, 201)
        inv_hr = json.loads(raw_ok_inv.decode("utf-8"))["invoice"]
        self.assertEqual(inv_hr["supplyType"], "INTER_STATE")
        self.assertEqual(inv_hr["igstAmount"], 180.0)


if __name__ == "__main__":
    unittest.main()
