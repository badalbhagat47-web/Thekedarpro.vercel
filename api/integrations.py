"""
THEKEDAR PRO — Phase 3 Real External API Integrations (Zero Fake Data Policy):
1. GST Verification API (gstincheck | sandbox | mastergst | cleartax) with retry, 429 rate-limit handling & logging
2. Meta WhatsApp Business Cloud API (template delivery, 10 ERP event hooks, webhook verification & status tracking)
3. Gmail API via Google OAuth 2.0 (minimum gmail.send + userinfo.email scopes, MIME + PDF attachments, encrypted tokens)
4. Phone SMS OTP (fast2sms | msg91 | whatsapp_auth) & Email OTP (Gmail OAuth / Resend / Brevo)
5. Server-side Integration Health & Missing-Credential Validation (never leaks secrets/tokens)
"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import secrets
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple

from api.email_templates import render_otp_email
from api.security import (
    create_session_token,
    decrypt_secret_blob,
    encrypt_secret_blob,
    get_otp_secret,
    validate_email,
    validate_gstin_strict,
    validate_mobile,
    verify_session_token,
)


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_endpoint(url: str) -> str:
    """Strip inline API keys or query secrets before persisting endpoint to DB logs."""
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path
    if "gstincheck.co.in" in parsed.netloc and "/check/" in path:
        parts = path.split("/")
        if len(parts) >= 4:
            parts[2] = "***"
        path = "/".join(parts)
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _http_request(
    db,
    service_name: str,
    provider_name: str,
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Any] = None,
    form_encoded: bool = False,
    timeout: int = 8,
    max_retries: int = 2,
    company_id: Optional[str] = None,
) -> Tuple[int, Dict[str, Any], Optional[str], bool]:
    """
    Strict TLS HTTPS request helper with bounded retry + HTTP 429 Retry-After backoff
    and automatic audit logging into `integration_api_logs`.
    """
    req_headers = {"Accept": "application/json", "User-Agent": "ThekedarPro-ERP/3.0"}
    if headers:
        req_headers.update(headers)

    data_bytes = None
    if payload is not None:
        if form_encoded and isinstance(payload, dict):
            data_bytes = urllib.parse.urlencode(payload).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            data_bytes = json.dumps(payload).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")

    ctx = ssl.create_default_context()
    last_status = 0
    last_body: Dict[str, Any] = {}
    last_err: Optional[str] = None
    rate_limited = False
    attempts = 0
    t_start = time.monotonic()

    for attempt in range(max_retries + 1):
        attempts = attempt
        req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw) if raw else {}
                except Exception:
                    parsed = {"raw": raw[:300]}
                latency_ms = int((time.monotonic() - t_start) * 1000)
                if db:
                    db.log_integration_api_call(
                        service_name, provider_name, _sanitize_endpoint(url),
                        resp.status, latency_ms, True, retry_count=attempts,
                        rate_limited=rate_limited, company_id=company_id,
                    )
                return resp.status, parsed if isinstance(parsed, dict) else {"data": parsed}, None, rate_limited

        except urllib.error.HTTPError as he:
            last_status = he.code
            raw_err = he.read().decode("utf-8", errors="replace") if he.fp else ""
            try:
                parsed = json.loads(raw_err) if raw_err else {}
            except Exception:
                parsed = {"raw": raw_err[:300]}
            last_body = parsed if isinstance(parsed, dict) else {"data": parsed}
            err_detail = last_body.get("message") or last_body.get("error_description") or (
                last_body.get("error", {}).get("message") if isinstance(last_body.get("error"), dict) else last_body.get("error")
            ) or he.reason
            last_err = f"HTTP {he.code}: {err_detail}"

            if he.code == 429:
                rate_limited = True
                if attempt < max_retries:
                    retry_after = he.headers.get("Retry-After") if he.headers else None
                    delay = min(float(retry_after), 2.0) if (retry_after and str(retry_after).isdigit()) else 0.5 * (attempt + 1)
                    time.sleep(delay)
                    continue
            elif he.code in (500, 502, 503, 504) and attempt < max_retries:
                time.sleep(0.3 * (attempt + 1))
                continue
            break

        except Exception as ex:
            last_status = 0
            last_err = f"Network error: {type(ex).__name__}"
            if attempt < max_retries:
                time.sleep(0.3 * (attempt + 1))
                continue
            break

    latency_ms = int((time.monotonic() - t_start) * 1000)
    if db:
        db.log_integration_api_call(
            service_name, provider_name, _sanitize_endpoint(url),
            last_status, latency_ms, False, retry_count=attempts,
            rate_limited=rate_limited, error_summary=last_err, company_id=company_id,
        )
    return last_status, last_body, last_err, rate_limited


# ==============================================================================
# 1. GST VERIFICATION SERVICE (OFFICIAL PROVIDERS + RETRY + RATE-LIMIT HANDLING)
# ==============================================================================
def get_gst_config() -> Dict[str, str]:
    provider = os.environ.get("GST_PROVIDER", "").strip().lower()
    api_key = (
        os.environ.get("GST_API_KEY")
        or os.environ.get("GSTIN_API_KEY")
        or os.environ.get("GSP_API_KEY")
        or ""
    ).strip()
    api_secret = os.environ.get("GST_API_SECRET", "").strip()
    client_id = os.environ.get("GST_CLIENT_ID", "").strip()
    owner_id = os.environ.get("GST_OWNER_ID", "").strip()
    if api_key and not provider:
        provider = "gstincheck"
    return {
        "provider": provider,
        "api_key": api_key,
        "api_secret": api_secret,
        "client_id": client_id,
        "owner_id": owner_id,
    }


def _normalize_gst_taxpayer(gstin: str, d: Dict[str, Any], source: str) -> Dict[str, Any]:
    addr = (d.get("pradr") or {}).get("addr") or d.get("principalAddress") or {}
    return {
        "gstin": gstin,
        "legalName": d.get("lgnm") or d.get("legalName") or d.get("tradeNam") or "",
        "tradeName": d.get("tradeNam") or d.get("tradeName") or d.get("lgnm") or "",
        "pan": gstin[2:12],
        "gstStatus": d.get("sts") or d.get("status") or "ACTIVE",
        "businessType": d.get("ctb") or d.get("constitutionOfBusiness") or "",
        "registrationDate": d.get("rgdt") or d.get("registrationDate") or "",
        "addressLine1": " ".join(filter(None, [addr.get("bno"), addr.get("bnm"), addr.get("st")])).strip(),
        "addressLine2": addr.get("loc") or "",
        "city": addr.get("dst") or "",
        "state": addr.get("stcd") or "",
        "pincode": addr.get("pncd") or "",
        "country": "India",
        "source": source,
    }


def verify_gstin_with_provider(db, gstin_raw: str, skip_duplicate_check: bool = False) -> Tuple[int, Dict[str, Any]]:
    ok, result = validate_gstin_strict(gstin_raw)
    if not ok:
        return 400, {"success": False, "verified": False, "error": result}
    gstin = result

    if not skip_duplicate_check:
        existing = db.find_company_by_gstin(gstin)
        if existing:
            return 409, {
                "success": False,
                "verified": False,
                "isDuplicate": True,
                "error": "This GSTIN is already registered with another company/account.",
            }

    cfg = get_gst_config()
    if not cfg["api_key"] or not cfg["provider"]:
        db.update_integration_status(
            "GST_API", cfg["provider"] or "UNASSIGNED", "NOT_CONFIGURED",
            error_msg="Missing GST_PROVIDER / GST_API_KEY environment variables.",
        )
        return 503, {
            "success": False, "verified": False, "configured": False,
            "status": "NOT_CONFIGURED", "isApiError": True,
            "error": "GST API provider is NOT CONFIGURED on the server. Set GST_PROVIDER and GST_API_KEY in environment variables.",
        }

    provider = cfg["provider"]
    api_key = cfg["api_key"]

    if provider == "gstincheck":
        url = f"https://sheet.gstincheck.co.in/check/{urllib.parse.quote(api_key)}/{gstin}"
        st, body, err, rate_limited = _http_request(db, "GST_API", provider, url, method="GET", timeout=8)
        if st == 429:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="Rate limit reached (HTTP 429)")
            return 429, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST API rate limit reached. Please retry shortly."}
        if err or st >= 400:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg=err or f"HTTP {st}")
            return 502, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": f"GST provider lookup failed ({err or st})."}
        if not body.get("flag") or not body.get("data"):
            msg = body.get("message") or "GSTIN not found or inactive."
            db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True)
            return 404, {"success": False, "verified": False, "configured": True, "error": msg}

        data = _normalize_gst_taxpayer(gstin, body["data"], "GSTINCHECK_API")
        db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True, account_label="gstincheck.co.in")
        return 200, {"success": True, "verified": True, "configured": True, "source": "GSTINCHECK_API", "data": data}

    if provider == "sandbox":
        if not cfg["api_secret"]:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="Missing GST_API_SECRET for Sandbox.co.in")
            return 503, {"success": False, "verified": False, "configured": False, "isApiError": True, "error": "GST_API_SECRET is required for Sandbox.co.in provider."}
        auth_st, auth_body, auth_err, _ = _http_request(
            db, "GST_API", provider, "https://api.sandbox.co.in/authenticate",
            method="POST", headers={"x-api-key": api_key, "x-api-secret": cfg["api_secret"], "x-api-version": "1.0"},
        )
        access_token = (auth_body.get("data") or {}).get("access_token") or auth_body.get("access_token")
        if auth_err or auth_st >= 400 or not access_token:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg=auth_err or "Sandbox auth failed")
            return 502, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST provider authentication failed."}

        st, body, err, rate_limited = _http_request(
            db, "GST_API", provider, f"https://api.sandbox.co.in/gst/compliance/public/gstin/search?gstin={gstin}",
            method="GET", headers={"Authorization": access_token, "x-api-key": api_key, "x-api-version": "1.0"},
        )
        if st == 429:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="Sandbox rate limit reached (HTTP 429)")
            return 429, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST API rate limit exceeded."}
        if err or st >= 400:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg=err or f"HTTP {st}")
            return 502, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST provider lookup failed."}
        d = (body.get("data") or {}).get("data") or body.get("data") or {}
        if not d.get("lgnm"):
            db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True)
            return 404, {"success": False, "verified": False, "configured": True, "error": "GSTIN not found in GSTN registry."}
        data = _normalize_gst_taxpayer(gstin, d, "SANDBOX_GSP_API")
        db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True, account_label="sandbox.co.in")
        return 200, {"success": True, "verified": True, "configured": True, "source": "SANDBOX_GSP_API", "data": data}

    if provider == "mastergst":
        if not cfg["api_secret"] or not cfg["client_id"]:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="GST_CLIENT_ID and GST_API_SECRET required for MasterGST")
            return 503, {"success": False, "verified": False, "configured": False, "isApiError": True, "error": "GST_CLIENT_ID and GST_API_SECRET required for MasterGST."}
        url = f"https://api.mastergst.com/public/search?gstin={gstin}"
        headers = {"client_id": cfg["client_id"], "client_secret": cfg["api_secret"], "x-api-key": api_key}
        st, body, err, rate_limited = _http_request(db, "GST_API", provider, url, method="GET", headers=headers)
        if st == 429:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="MasterGST rate limit reached")
            return 429, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST API rate limit exceeded."}
        if err or st >= 400:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg=err or f"HTTP {st}")
            return 502, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "MasterGST lookup failed."}
        d = body.get("data") or body
        if not d.get("lgnm"):
            db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True)
            return 404, {"success": False, "verified": False, "configured": True, "error": "GSTIN not found."}
        data = _normalize_gst_taxpayer(gstin, d, "MASTERGST_API")
        db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True, account_label="mastergst.com")
        return 200, {"success": True, "verified": True, "configured": True, "source": "MASTERGST_API", "data": data}

    if provider == "cleartax":
        headers = {"x-cleartax-auth-token": api_key}
        if cfg["owner_id"]:
            headers["owner_id"] = cfg["owner_id"]
        url = f"https://api.clear.in/api/v1/gstin/{gstin}"
        st, body, err, rate_limited = _http_request(db, "GST_API", provider, url, method="GET", headers=headers)
        if st == 429:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg="ClearTax API rate limit reached")
            return 429, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "GST API rate limit exceeded."}
        if err or st >= 400:
            db.update_integration_status("GST_API", provider, "ERROR", error_msg=err or f"HTTP {st}")
            return 502, {"success": False, "verified": False, "configured": True, "isApiError": True, "error": "ClearTax GST lookup failed."}
        d = body.get("taxpayerInfo") or body.get("data") or body
        if not (d.get("lgnm") or d.get("legalName")):
            db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True)
            return 404, {"success": False, "verified": False, "configured": True, "error": "GSTIN not found."}
        data = _normalize_gst_taxpayer(gstin, d, "CLEARTAX_GSP_API")
        db.update_integration_status("GST_API", provider, "CONNECTED", verified_ok=True, account_label="api.clear.in")
        return 200, {"success": True, "verified": True, "configured": True, "source": "CLEARTAX_GSP_API", "data": data}

    db.update_integration_status("GST_API", provider, "ERROR", error_msg=f"Unsupported GST_PROVIDER '{provider}'")
    return 501, {"success": False, "verified": False, "configured": False, "isApiError": True, "error": f"Unsupported GST_PROVIDER '{provider}'. Supported: gstincheck, sandbox, mastergst, cleartax."}


def test_gst_connection(db, probe_gstin: Optional[str] = None) -> Tuple[bool, Dict[str, Any]]:
    """Verify server GST API credentials against a real GSP endpoint without fake PASS."""
    cfg = get_gst_config()
    if not cfg["provider"] or not cfg["api_key"]:
        db.update_integration_status("GST_API", cfg["provider"] or "UNASSIGNED", "NOT_CONFIGURED", error_msg="Missing GST_PROVIDER or GST_API_KEY.")
        return False, {"status": "NOT_CONFIGURED", "error": "GST_PROVIDER / GST_API_KEY not configured."}

    if cfg["provider"] == "sandbox":
        if not cfg["api_secret"]:
            db.update_integration_status("GST_API", "sandbox", "ERROR", error_msg="Missing GST_API_SECRET.")
            return False, {"status": "ERROR", "error": "GST_API_SECRET required for Sandbox.co.in."}
        st, body, err, _ = _http_request(
            db, "GST_API", "sandbox", "https://api.sandbox.co.in/authenticate",
            method="POST", headers={"x-api-key": cfg["api_key"], "x-api-secret": cfg["api_secret"], "x-api-version": "1.0"},
        )
        ok = (not err and st < 400 and bool((body.get("data") or {}).get("access_token") or body.get("access_token")))
        if ok:
            db.update_integration_status("GST_API", "sandbox", "CONNECTED", verified_ok=True, account_label="sandbox.co.in")
            return True, {"status": "CONNECTED", "provider": "sandbox"}
        db.update_integration_status("GST_API", "sandbox", "ERROR", error_msg=err or "Auth failed")
        return False, {"status": "ERROR", "error": err or "Sandbox authentication failed"}

    if not probe_gstin:
        db.update_integration_status("GST_API", cfg["provider"], "CONFIGURED", error_msg="Provide a valid company GSTIN in Settings Test to verify live GSP lookup.")
        return False, {"status": "CONFIGURED", "error": "Supply a GSTIN to run live lookup test for this provider."}

    st, res = verify_gstin_with_provider(db, probe_gstin, skip_duplicate_check=True)
    if st == 400:
        return False, {"status": "CONFIGURED", **res}
    ok = st in (200, 404)
    return ok, {"status": "CONNECTED" if ok else "ERROR", **res}


# ==============================================================================
# 2. WHATSAPP BUSINESS CLOUD API (META OFFICIAL + WEBHOOKS + 10 EVENT HOOKS)
# ==============================================================================
def get_whatsapp_config() -> Dict[str, str]:
    return {
        "provider": os.environ.get("WHATSAPP_PROVIDER", "meta_cloud").strip().lower(),
        "version": os.environ.get("WHATSAPP_GRAPH_VERSION", "v21.0").strip(),
        "token": (os.environ.get("WHATSAPP_TOKEN") or os.environ.get("WHATSAPP_API_KEY") or "").strip(),
        "phone_number_id": os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
        "waba_id": os.environ.get("WHATSAPP_WABA_ID", "").strip(),
        "webhook_verify_token": os.environ.get("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "").strip(),
        "app_secret": os.environ.get("WHATSAPP_APP_SECRET", "").strip(),
        "business_phone_hint": os.environ.get("WHATSAPP_BUSINESS_PHONE", "7542810377").strip(),
    }


def check_whatsapp_connectivity(db) -> Tuple[bool, Dict[str, Any]]:
    cfg = get_whatsapp_config()
    if not cfg["token"] or not cfg["phone_number_id"]:
        db.update_integration_status(
            "WHATSAPP_API", cfg["provider"], "NOT_CONFIGURED",
            error_msg="Missing WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID.",
        )
        return False, {"status": "NOT_CONFIGURED", "error": "Missing WHATSAPP_TOKEN or WHATSAPP_PHONE_NUMBER_ID."}

    url = f"https://graph.facebook.com/{cfg['version']}/{urllib.parse.quote(cfg['phone_number_id'])}?fields=id,verified_name,display_phone_number,quality_rating,code_verification_status"
    st, body, err, _ = _http_request(
        db, "WHATSAPP_API", cfg["provider"], url,
        method="GET", headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=8,
    )
    if err or st >= 400 or "id" not in body:
        db.update_integration_status("WHATSAPP_API", cfg["provider"], "ERROR", error_msg=err or f"HTTP {st}")
        return False, {"status": "ERROR", "error": err or "WhatsApp Cloud API verification failed."}

    label = body.get("display_phone_number") or body.get("verified_name") or cfg["phone_number_id"]
    db.update_integration_status("WHATSAPP_API", cfg["provider"], "CONNECTED", verified_ok=True, account_label=label)
    return True, {
        "status": "CONNECTED",
        "displayPhone": body.get("display_phone_number"),
        "verifiedName": body.get("verified_name"),
        "qualityRating": body.get("quality_rating"),
        "codeVerificationStatus": body.get("code_verification_status"),
    }


def send_whatsapp_template(
    db,
    to_mobile: str,
    template_name: str,
    body_params: Optional[list] = None,
    language_code: str = "en",
    company_id: Optional[str] = None,
    worker_id: Optional[str] = None,
    event_key: str = "custom_template",
) -> Tuple[bool, Dict[str, Any]]:
    ok_mob, clean_mob = validate_mobile(to_mobile)
    if not ok_mob:
        return False, {"configured": True, "error": clean_mob}

    cfg = get_whatsapp_config()
    if not cfg["token"] or not cfg["phone_number_id"]:
        err_msg = "WhatsApp Business API is NOT CONFIGURED (missing WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID)."
        db.update_integration_status("WHATSAPP_API", cfg["provider"], "NOT_CONFIGURED", error_msg=err_msg)
        msg_id = db.log_whatsapp_message(company_id, clean_mob, template_name, "NOT_CONFIGURED", event_key=event_key, worker_id=worker_id, last_error=err_msg, params=body_params)
        return False, {"configured": False, "status": "NOT_CONFIGURED", "logId": msg_id, "error": err_msg}

    url = f"https://graph.facebook.com/{cfg['version']}/{urllib.parse.quote(cfg['phone_number_id'])}/messages"
    components = []
    if body_params:
        components.append({
            "type": "body",
            "parameters": [{"type": "text", "text": str(p)} for p in body_params],
        })

    payload = {
        "messaging_product": "whatsapp",
        "to": f"91{clean_mob}",
        "type": "template",
        "template": {
            "name": template_name,
            "language": {"code": language_code},
            "components": components,
        },
    }
    st, body, err, _ = _http_request(
        db, "WHATSAPP_API", cfg["provider"], url,
        method="POST", headers={"Authorization": f"Bearer {cfg['token']}"},
        payload=payload, timeout=10, company_id=company_id,
    )
    if err or st >= 400:
        err_str = err or f"HTTP {st}"
        db.update_integration_status("WHATSAPP_API", cfg["provider"], "ERROR", error_msg=err_str)
        log_id = db.log_whatsapp_message(company_id, clean_mob, template_name, "FAILED", event_key=event_key, worker_id=worker_id, last_error=err_str, params=body_params)
        return False, {"configured": True, "logId": log_id, "error": err_str}

    wa_msg_id = ((body.get("messages") or [{}])[0]).get("id")
    db.update_integration_status("WHATSAPP_API", cfg["provider"], "CONNECTED", verified_ok=True)
    log_id = db.log_whatsapp_message(company_id, clean_mob, template_name, "SENT", event_key=event_key, worker_id=worker_id, wa_message_id=wa_msg_id, params=body_params)
    return True, {"configured": True, "logId": log_id, "messageId": wa_msg_id}


def dispatch_whatsapp_event(
    db,
    company_id: str,
    event_key: str,
    to_mobile: str,
    params: Optional[List[Any]] = None,
    worker_id: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    """Send any of the 10 standard Thekedar Pro notification templates via Meta Cloud API."""
    tpl = db.get_whatsapp_template(event_key)
    tpl_name = tpl["template_name"] if tpl else f"thekedar_{event_key}"
    lang = tpl["language_code"] if tpl else "en"
    return send_whatsapp_template(
        db, to_mobile, tpl_name, body_params=params or [], language_code=lang,
        company_id=company_id, worker_id=worker_id, event_key=event_key,
    )


def retry_whatsapp_message(db, msg_id: str, company_id: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    row = db.get_whatsapp_message(msg_id)
    if not row:
        return 404, {"success": False, "error": "WhatsApp message record not found."}
    if company_id and row.get("company_id") and row["company_id"] != company_id:
        return 403, {"success": False, "error": "Forbidden."}
    params = json.loads(row.get("params_json") or "[]")
    ok, res = send_whatsapp_template(
        db, row["recipient_mobile"], row["template_name"], body_params=params,
        company_id=row.get("company_id"), worker_id=row.get("worker_id"), event_key=row.get("event_key") or "retry",
    )
    if ok:
        db.update_whatsapp_message_status(msg_id=msg_id, delivery_status="RETRIED_SENT", last_error=None, retry_increment=1, new_wa_message_id=res.get("messageId"))
        return 200, {"success": True, **res}
    db.update_whatsapp_message_status(msg_id=msg_id, delivery_status=row["delivery_status"], last_error=res.get("error"), retry_increment=1)
    return 503 if not res.get("configured", True) else 502, {"success": False, **res}


def verify_whatsapp_webhook_challenge(query_params: Dict[str, List[str]]) -> Tuple[int, str]:
    cfg = get_whatsapp_config()
    mode = (query_params.get("hub.mode") or [""])[0]
    token = (query_params.get("hub.verify_token") or [""])[0]
    challenge = (query_params.get("hub.challenge") or [""])[0]
    if not cfg["webhook_verify_token"]:
        return 503, "WHATSAPP_WEBHOOK_VERIFY_TOKEN not configured"
    if mode == "subscribe" and hmac.compare_digest(token, cfg["webhook_verify_token"]):
        return 200, challenge
    return 403, "Invalid webhook verify token"


def process_whatsapp_webhook_event(db, raw_body: bytes, headers: Any) -> Tuple[int, Dict[str, Any]]:
    cfg = get_whatsapp_config()
    sig_header = (headers.get("X-Hub-Signature-256") or headers.get("x-hub-signature-256") or "").strip() if headers else ""
    sig_valid = False

    if cfg["app_secret"]:
        expected = "sha256=" + hmac.new(cfg["app_secret"].encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        sig_valid = bool(sig_header and hmac.compare_digest(sig_header, expected))
        if not sig_valid:
            db.log_webhook_event("WHATSAPP_META", "signature_rejected", False, False, {"reason": "Invalid X-Hub-Signature-256"})
            return 403, {"success": False, "error": "Invalid Meta webhook signature."}
    else:
        sig_valid = False  # Record explicitly that app_secret was absent

    try:
        body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        return 400, {"success": False, "error": "Invalid JSON webhook payload."}

    processed_statuses = 0
    processed_messages = 0
    for entry in body.get("entry") or []:
        for change in entry.get("changes") or []:
            val = change.get("value") or {}
            for st_obj in val.get("statuses") or []:
                wamid = st_obj.get("id")
                status_str = str(st_obj.get("status") or "").upper()
                errs = st_obj.get("errors") or []
                err_msg = errs[0].get("message") if errs and isinstance(errs[0], dict) else None
                if wamid and status_str:
                    db.update_whatsapp_message_status(wa_message_id=wamid, delivery_status=status_str, last_error=err_msg)
                    processed_statuses += 1
            for msg_obj in val.get("messages") or []:
                sender = str(msg_obj.get("from") or "")[-10:]
                wamid = msg_obj.get("id")
                text_body = (msg_obj.get("text") or {}).get("body") or msg_obj.get("type") or ""
                if sender:
                    db.log_whatsapp_message(None, sender, "incoming_message", "RECEIVED", event_key="inbound", wa_message_id=wamid, params=[text_body[:160]])
                    processed_messages += 1

    db.log_webhook_event("WHATSAPP_META", body.get("object") or "whatsapp_business_account", sig_valid, True, {"statuses": processed_statuses, "messages": processed_messages})
    return 200, {"success": True, "statusesProcessed": processed_statuses, "messagesProcessed": processed_messages}


# ==============================================================================
# 3. GMAIL API VIA GOOGLE OAUTH 2.0 (MIN SCOPES + HTML & PDF ATTACHMENTS)
# ==============================================================================
GMAIL_SCOPES = "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/userinfo.email"


def get_gmail_oauth_config(base_url: str = "http://localhost:8000") -> Dict[str, str]:
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    redirect_uri = os.environ.get("GOOGLE_REDIRECT_URI", "").strip() or f"{base_url.rstrip('/')}/api/integrations/gmail/oauth/callback"
    business_email = os.environ.get("BUSINESS_GMAIL_ADDRESS", "badalbhagat70@gmail.com").strip()
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "business_email": business_email,
    }


def build_gmail_oauth_start_url(claims: Dict[str, Any], base_url: str) -> Tuple[int, Dict[str, Any]]:
    cfg = get_gmail_oauth_config(base_url)
    if not cfg["client_id"] or not cfg["client_secret"]:
        return 503, {
            "success": False,
            "configured": False,
            "status": "NOT_CONFIGURED",
            "error": "Google OAuth credentials not set. Configure GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET on the server.",
        }
    state = create_session_token({
        "uid": claims["uid"],
        "companyId": claims.get("companyId") or "PLATFORM_GLOBAL",
        "purpose": "gmail_oauth",
    }, ttl_seconds=600)
    params = {
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "scope": GMAIL_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    if cfg["business_email"]:
        params["login_hint"] = cfg["business_email"]
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
    return 200, {"success": True, "authUrl": auth_url, "redirectUri": cfg["redirect_uri"]}


def complete_gmail_oauth_callback(db, code: str, state: str, base_url: str) -> Tuple[bool, str]:
    claims = verify_session_token(state)
    if not claims or claims.get("purpose") != "gmail_oauth":
        return False, "Invalid or expired OAuth state token."
    cfg = get_gmail_oauth_config(base_url)
    if not cfg["client_id"] or not cfg["client_secret"]:
        return False, "Server Google OAuth client credentials missing."

    st, token_body, err, _ = _http_request(
        db, "GMAIL_API", "google_oauth2", "https://oauth2.googleapis.com/token",
        method="POST", form_encoded=True,
        payload={
            "code": code,
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "redirect_uri": cfg["redirect_uri"],
            "grant_type": "authorization_code",
        },
        company_id=claims.get("companyId"),
    )
    access_token = token_body.get("access_token")
    refresh_token = token_body.get("refresh_token")
    expires_in = int(token_body.get("expires_in") or 3500)
    if err or st >= 400 or not access_token:
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "ERROR", error_msg=err or "Token exchange failed")
        return False, err or "Google OAuth token exchange failed."

    u_st, u_body, u_err, _ = _http_request(
        db, "GMAIL_API", "google_oauth2", "https://www.googleapis.com/oauth2/v2/userinfo",
        method="GET", headers={"Authorization": f"Bearer {access_token}"},
        company_id=claims.get("companyId"),
    )
    account_email = (u_body.get("email") or cfg["business_email"] or "").strip() if not u_err and u_st == 200 else cfg["business_email"]

    db.save_oauth_connection(
        claims.get("companyId") or "PLATFORM_GLOBAL",
        "GMAIL_API",
        "gmail_oauth2",
        account_email,
        token_body.get("scope") or GMAIL_SCOPES,
        encrypt_secret_blob(access_token),
        encrypt_secret_blob(refresh_token) if refresh_token else None,
        int(time.time()) + expires_in,
    )
    db.update_integration_status("GMAIL_API", "gmail_oauth2", "CONNECTED", verified_ok=True, account_label=account_email)
    return True, account_email


def get_valid_gmail_access_token(db, company_id: Optional[str]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Returns (access_token, account_email, error_message). Automatically refreshes expired tokens."""
    conn = db.get_oauth_connection(company_id, "GMAIL_API")
    if not conn or conn.get("status") == "DISCONNECTED":
        return None, None, "Gmail OAuth 2.0 is not connected. Click Connect Gmail in Admin > Settings > Integrations."

    access_token = decrypt_secret_blob(conn.get("access_token_enc"))
    expires_at = int(conn.get("token_expires_at") or 0)
    if access_token and int(time.time()) + 60 < expires_at:
        return access_token, conn.get("account_email"), None

    refresh_token = decrypt_secret_blob(conn.get("refresh_token_enc"))
    cfg = get_gmail_oauth_config()
    if not refresh_token or not cfg["client_id"] or not cfg["client_secret"]:
        return None, conn.get("account_email"), "Gmail access token expired and refresh token/client credentials unavailable. Please reconnect Gmail."

    st, body, err, _ = _http_request(
        db, "GMAIL_API", "google_oauth2", "https://oauth2.googleapis.com/token",
        method="POST", form_encoded=True,
        payload={
            "client_id": cfg["client_id"],
            "client_secret": cfg["client_secret"],
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        company_id=company_id,
    )
    new_token = body.get("access_token")
    if err or st >= 400 or not new_token:
        db.update_oauth_tokens(conn["id"], "", 0, error_msg=err or "Token refresh failed")
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "ERROR", error_msg=err or "Token refresh failed")
        return None, conn.get("account_email"), "Failed to refresh Gmail OAuth token. Please reconnect."

    new_exp = int(time.time()) + int(body.get("expires_in") or 3500)
    db.update_oauth_tokens(conn["id"], encrypt_secret_blob(new_token), new_exp)
    return new_token, conn.get("account_email"), None


def test_gmail_connection(db, company_id: Optional[str]) -> Tuple[bool, Dict[str, Any]]:
    cfg = get_gmail_oauth_config()
    if not cfg["client_id"] or not cfg["client_secret"]:
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "NOT_CONFIGURED", error_msg="Missing GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET.")
        return False, {"status": "NOT_CONFIGURED", "error": "Missing GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET environment variables."}

    token, acct, err = get_valid_gmail_access_token(db, company_id)
    if not token:
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "CONFIGURED", error_msg=err)
        return False, {"status": "CONFIGURED", "error": err}

    st, body, u_err, _ = _http_request(
        db, "GMAIL_API", "gmail_oauth2", "https://www.googleapis.com/oauth2/v2/userinfo",
        method="GET", headers={"Authorization": f"Bearer {token}"}, company_id=company_id,
    )
    if u_err or st >= 400 or not body.get("email"):
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "ERROR", error_msg=u_err or f"HTTP {st}")
        return False, {"status": "ERROR", "error": u_err or "Gmail token validation failed."}

    email = body.get("email")
    db.update_integration_status("GMAIL_API", "gmail_oauth2", "CONNECTED", verified_ok=True, account_label=email)
    return True, {"status": "CONNECTED", "connectedAccount": email}


def _build_mime_message(
    sender_email: str,
    to_email: str,
    subject: str,
    html_body: str,
    attachment: Optional[Tuple[str, bytes, str]] = None,
) -> bytes:
    outer = MIMEMultipart("mixed")
    outer["To"] = to_email
    outer["From"] = f"THEKEDAR PRO <{sender_email}>"
    outer["Subject"] = subject
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(html_body, "html", "utf-8"))
    outer.attach(alt)
    if attachment:
        filename, content_bytes, subtype = attachment
        part = MIMEApplication(content_bytes, _subtype=subtype)
        part.add_header("Content-Disposition", "attachment", filename=filename)
        outer.attach(part)
    return outer.as_bytes()


def _send_via_gmail_smtp(
    cfg: Dict[str, str],
    to_email: str,
    subject: str,
    html_body: str,
    attachment: Optional[Tuple[str, bytes, str]] = None,
) -> Tuple[bool, Optional[str]]:
    sender = cfg.get("smtp_from") or cfg.get("gmail_user") or ""
    raw_mime = _build_mime_message(sender, to_email, subject, html_body, attachment=attachment)
    ctx = ssl.create_default_context()
    try:
        with smtplib.SMTP(cfg.get("smtp_host") or "smtp.gmail.com", 587, timeout=12) as server:
            server.ehlo()
            server.starttls(context=ctx)
            server.ehlo()
            server.login(cfg["gmail_user"], cfg["gmail_pass"])
            server.sendmail(sender, [to_email], raw_mime)
        return True, None
    except Exception as ex:
        return False, type(ex).__name__


def send_email_via_integration(
    db,
    company_id: Optional[str],
    to_email: str,
    subject: str,
    html_body: str,
    template_type: str = "general",
    attachment: Optional[Tuple[str, bytes, str]] = None,
    entity_ref: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    ok_e, clean_email = validate_email(to_email)
    if not ok_e:
        return 400, {"success": False, "error": clean_email}

    att_name = attachment[0] if attachment else None
    last_provider_err = None

    # Priority 1: Official Gmail API via Google OAuth 2.0
    token, acct_email, oauth_err = get_valid_gmail_access_token(db, company_id)
    if token:
        sender = acct_email or os.environ.get("BUSINESS_GMAIL_ADDRESS", "badalbhagat70@gmail.com")
        raw_mime = _build_mime_message(sender, clean_email, subject, html_body, attachment=attachment)
        b64_raw = base64.urlsafe_b64encode(raw_mime).decode("ascii")
        st, body, err, _ = _http_request(
            db, "GMAIL_API", "gmail_oauth2", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            method="POST", headers={"Authorization": f"Bearer {token}"},
            payload={"raw": b64_raw}, timeout=12, company_id=company_id,
        )
        if not err and st in (200, 201):
            db.update_integration_status("GMAIL_API", "gmail_oauth2", "CONNECTED", verified_ok=True, account_label=sender)
            log_id = db.log_email_dispatch(
                company_id, clean_email, template_type, subject, "gmail_oauth2", "SENT",
                provider_message_id=body.get("id"), attachment_name=att_name, entity_ref=entity_ref,
            )
            return 200, {"success": True, "provider": "gmail_oauth2", "logId": log_id, "messageId": body.get("id")}
        db.update_integration_status("GMAIL_API", "gmail_oauth2", "ERROR", error_msg=err or f"HTTP {st}")
        log_id = db.log_email_dispatch(
            company_id, clean_email, template_type, subject, "gmail_oauth2", "FAILED",
            attachment_name=att_name, entity_ref=entity_ref, last_error=err or f"HTTP {st}",
        )
        return 502, {"success": False, "configured": True, "logId": log_id, "error": err or "Gmail API send failed."}

    # Priority 2: Official HTTP Email Providers (Resend / Brevo) + Gmail SMTP Fallback
    cfg = get_email_otp_config()
    if cfg["resend"]:
        payload: Dict[str, Any] = {
            "from": os.environ.get("EMAIL_FROM", "THEKEDAR PRO <onboarding@resend.dev>"),
            "to": [clean_email],
            "subject": subject,
            "html": html_body,
        }
        if attachment:
            payload["attachments"] = [{"filename": attachment[0], "content": base64.b64encode(attachment[1]).decode("ascii")}]
        st, body, err, _ = _http_request(
            db, "EMAIL_OTP", "resend", "https://api.resend.com/emails",
            method="POST", headers={"Authorization": f"Bearer {cfg['resend']}"},
            payload=payload, timeout=12, company_id=company_id,
        )
        if not err and st in (200, 201):
            log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "resend", "SENT", provider_message_id=body.get("id"), attachment_name=att_name, entity_ref=entity_ref)
            return 200, {"success": True, "provider": "resend", "logId": log_id, "messageId": body.get("id")}
        last_provider_err = err or f"HTTP {st}"
        if not cfg["brevo"] and not (cfg["gmail_user"] and cfg["gmail_pass"]):
            log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "resend", "FAILED", attachment_name=att_name, entity_ref=entity_ref, last_error=last_provider_err)
            return 502, {"success": False, "configured": True, "logId": log_id, "error": err or "Resend API failed."}

    if cfg["brevo"]:
        payload_b: Dict[str, Any] = {
            "sender": {"name": "THEKEDAR PRO", "email": cfg["smtp_from"]},
            "to": [{"email": clean_email}],
            "subject": subject,
            "htmlContent": html_body,
        }
        if attachment:
            payload_b["attachment"] = [{"name": attachment[0], "content": base64.b64encode(attachment[1]).decode("ascii")}]
        st, body, err, _ = _http_request(
            db, "EMAIL_OTP", "brevo", "https://api.brevo.com/v3/smtp/email",
            method="POST", headers={"api-key": cfg["brevo"]}, payload=payload_b, timeout=12, company_id=company_id,
        )
        if not err and st in (200, 201):
            log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "brevo", "SENT", provider_message_id=body.get("messageId"), attachment_name=att_name, entity_ref=entity_ref)
            return 200, {"success": True, "provider": "brevo", "logId": log_id, "messageId": body.get("messageId")}
        last_provider_err = err or f"HTTP {st}"
        if not (cfg["gmail_user"] and cfg["gmail_pass"]):
            log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "brevo", "FAILED", attachment_name=att_name, entity_ref=entity_ref, last_error=last_provider_err)
            return 502, {"success": False, "configured": True, "logId": log_id, "error": err or "Brevo API failed."}

    if cfg["gmail_user"] and cfg["gmail_pass"]:
        ok_smtp, smtp_err = _send_via_gmail_smtp(cfg, clean_email, subject, html_body, attachment=attachment)
        if ok_smtp:
            db.update_integration_status("EMAIL_OTP", "gmail_smtp", "CONNECTED", verified_ok=True, account_label=cfg["gmail_user"])
            log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "gmail_smtp", "SENT", attachment_name=att_name, entity_ref=entity_ref)
            return 200, {"success": True, "provider": "gmail_smtp", "logId": log_id}
        log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "gmail_smtp", "FAILED", attachment_name=att_name, entity_ref=entity_ref, last_error=smtp_err)
        return 502, {"success": False, "configured": True, "logId": log_id, "error": f"SMTP delivery failed ({smtp_err})."}

    err_final = last_provider_err or oauth_err or "Email service is NOT CONFIGURED. Connect Gmail OAuth 2.0 or set RESEND_API_KEY / BREVO_API_KEY."
    log_id = db.log_email_dispatch(company_id, clean_email, template_type, subject, "gmail_oauth2", "NOT_CONFIGURED", attachment_name=att_name, entity_ref=entity_ref, last_error=err_final)
    return 503, {"success": False, "configured": False, "status": "NOT_CONFIGURED", "logId": log_id, "error": err_final}


# ==============================================================================
# 4. OTP SERVICES (HASHED, EXPIRY, COOLDOWN, MAX ATTEMPTS)
# ==============================================================================
def _hash_otp(channel: str, target: str, otp_code: str) -> str:
    msg = f"{channel}:{target}:{otp_code}".encode("utf-8")
    return hmac.new(get_otp_secret(), msg, hashlib.sha256).hexdigest()


def get_email_otp_config() -> Dict[str, str]:
    resend = os.environ.get("RESEND_API_KEY", "").strip()
    brevo = (os.environ.get("BREVO_API_KEY") or os.environ.get("SENDINBLUE_API_KEY") or "").strip()
    gmail_user = (os.environ.get("GMAIL_USER") or os.environ.get("SMTP_USER") or "").strip()
    gmail_pass = (os.environ.get("GMAIL_APP_PASSWORD") or os.environ.get("SMTP_PASS") or "").replace(" ", "").strip()
    provider = "resend" if resend else ("brevo" if brevo else ("gmail_smtp" if (gmail_user and gmail_pass) else ""))
    return {
        "provider": provider,
        "resend": resend,
        "brevo": brevo,
        "gmail_user": gmail_user,
        "gmail_pass": gmail_pass,
        "smtp_host": os.environ.get("SMTP_HOST", "smtp.gmail.com").strip(),
        "smtp_from": os.environ.get("SMTP_FROM", gmail_user or "no-reply@thekedarpro.com").strip(),
    }


def _dispatch_email_otp(db, to_email: str, otp_code: str) -> Tuple[bool, str]:
    tpl = render_otp_email(otp_code)
    st, res = send_email_via_integration(db, None, to_email, tpl["subject"], tpl["html"], template_type="otp_verification")
    if st == 200 and res.get("success"):
        db.update_integration_status("EMAIL_OTP", res.get("provider", "gmail_oauth2"), "CONNECTED", verified_ok=True)
        return True, "SENT"
    db.update_integration_status("EMAIL_OTP", res.get("provider") or "UNASSIGNED", "NOT_CONFIGURED" if st == 503 else "ERROR", error_msg=res.get("error"))
    return False, res.get("error") or "Email OTP service is NOT CONFIGURED on the server."


def send_email_otp(db, email_raw: str) -> Tuple[int, Dict[str, Any]]:
    ok, clean_email = validate_email(email_raw)
    if not ok:
        return 400, {"success": False, "error": clean_email}

    cooldown = db.check_otp_cooldown("EMAIL", clean_email)
    if cooldown > 0:
        return 429, {"success": False, "error": f"Please wait {cooldown} seconds before requesting a new OTP.", "cooldown": cooldown}

    otp_code = f"{secrets.randbelow(900000) + 100000}"
    otp_hash = _hash_otp("EMAIL", clean_email, otp_code)

    sent_ok, msg_res = _dispatch_email_otp(db, clean_email, otp_code)
    if not sent_ok:
        return 503 if "NOT CONFIGURED" in msg_res else 502, {"success": False, "configured": "NOT CONFIGURED" not in msg_res, "error": msg_res}

    db.save_otp("EMAIL", clean_email, otp_hash, ttl_seconds=600, cooldown_seconds=60)
    return 200, {
        "success": True,
        "message": f"6-digit verification code sent to {clean_email}. Valid for 10 minutes.",
        "cooldown": 60,
    }


def get_phone_otp_config() -> Dict[str, str]:
    return {
        "provider": os.environ.get("PHONE_OTP_PROVIDER", "").strip().lower(),
        "api_key": os.environ.get("PHONE_OTP_API_KEY", "").strip(),
        "sender_id": os.environ.get("PHONE_OTP_SENDER_ID", "").strip(),
        "template_id": os.environ.get("PHONE_OTP_TEMPLATE_ID", "").strip(),
    }


def _dispatch_phone_otp(db, mobile: str, otp_code: str) -> Tuple[bool, str]:
    cfg = get_phone_otp_config()
    if not cfg["provider"] or (cfg["provider"] != "whatsapp_auth" and not cfg["api_key"]):
        db.update_integration_status("PHONE_OTP", cfg["provider"] or "UNASSIGNED", "NOT_CONFIGURED", error_msg="Missing PHONE_OTP_PROVIDER or PHONE_OTP_API_KEY.")
        return False, "Phone OTP provider is NOT CONFIGURED on the server."

    provider = cfg["provider"]
    if provider == "fast2sms":
        st, body, err, _ = _http_request(
            db, "PHONE_OTP", provider, "https://www.fast2sms.com/dev/bulkV2",
            method="POST", headers={"authorization": cfg["api_key"]},
            payload={"variables_values": otp_code, "route": "otp", "numbers": mobile}, timeout=10,
        )
        if not err and st == 200 and body.get("return") is True:
            db.update_integration_status("PHONE_OTP", provider, "CONNECTED", verified_ok=True)
            return True, "SENT"
        db.update_integration_status("PHONE_OTP", provider, "ERROR", error_msg=err or str(body.get("message")))
        return False, "SMS OTP dispatch failed via Fast2SMS."

    if provider == "msg91":
        if not cfg["template_id"]:
            db.update_integration_status("PHONE_OTP", provider, "ERROR", error_msg="PHONE_OTP_TEMPLATE_ID required for MSG91")
            return False, "PHONE_OTP_TEMPLATE_ID is required for MSG91."
        st, body, err, _ = _http_request(
            db, "PHONE_OTP", provider,
            f"https://control.msg91.com/api/v5/otp?template_id={urllib.parse.quote(cfg['template_id'])}&mobile=91{mobile}&otp={otp_code}",
            method="POST", headers={"authkey": cfg["api_key"]}, payload={}, timeout=10,
        )
        if not err and st in (200, 201) and body.get("type") == "success":
            db.update_integration_status("PHONE_OTP", provider, "CONNECTED", verified_ok=True)
            return True, "SENT"
        db.update_integration_status("PHONE_OTP", provider, "ERROR", error_msg=err or str(body.get("message")))
        return False, "SMS OTP dispatch failed via MSG91."

    if provider == "whatsapp_auth":
        tpl = cfg["template_id"] or "otp_verification"
        ok, res = send_whatsapp_template(db, mobile, tpl, body_params=[otp_code], event_key="phone_otp")
        if ok:
            db.update_integration_status("PHONE_OTP", provider, "CONNECTED", verified_ok=True)
            return True, "SENT"
        db.update_integration_status("PHONE_OTP", provider, "ERROR", error_msg=res.get("error", "Failed"))
        return False, res.get("error", "WhatsApp OTP dispatch failed.")

    db.update_integration_status("PHONE_OTP", provider, "ERROR", error_msg=f"Unsupported PHONE_OTP_PROVIDER '{provider}'")
    return False, f"Unsupported PHONE_OTP_PROVIDER '{provider}'."


def send_phone_otp(db, mobile_raw: str) -> Tuple[int, Dict[str, Any]]:
    ok, clean_mob = validate_mobile(mobile_raw)
    if not ok:
        return 400, {"success": False, "error": clean_mob}

    cooldown = db.check_otp_cooldown("PHONE", clean_mob)
    if cooldown > 0:
        return 429, {"success": False, "error": f"Please wait {cooldown} seconds before requesting a new OTP.", "cooldown": cooldown}

    otp_code = f"{secrets.randbelow(900000) + 100000}"
    otp_hash = _hash_otp("PHONE", clean_mob, otp_code)

    sent_ok, msg_res = _dispatch_phone_otp(db, clean_mob, otp_code)
    if not sent_ok:
        return 503 if "NOT CONFIGURED" in msg_res else 502, {
            "success": False, "configured": "NOT CONFIGURED" not in msg_res,
            "status": "NOT_CONFIGURED" if "NOT CONFIGURED" in msg_res else "ERROR", "error": msg_res,
        }

    db.save_otp("PHONE", clean_mob, otp_hash, ttl_seconds=300, cooldown_seconds=60)
    return 200, {"success": True, "message": f"6-digit verification OTP sent to +91-{clean_mob}. Valid for 5 minutes.", "cooldown": 60}


def verify_otp_code(db, channel: str, target_raw: str, otp_code: str) -> Tuple[int, Dict[str, Any]]:
    ok, target = validate_email(target_raw) if channel == "EMAIL" else validate_mobile(target_raw)
    if not ok:
        return 400, {"success": False, "error": target}
    otp_clean = str(otp_code or "").strip()
    if len(otp_clean) != 6 or not otp_clean.isdigit():
        return 400, {"success": False, "error": "Please enter a valid 6-digit OTP code."}

    input_hash = _hash_otp(channel, target, otp_clean)
    verified, msg = db.verify_otp_record(channel, target, input_hash)
    if not verified:
        return 400, {"success": False, "verified": False, "error": msg}
    return 200, {"success": True, "verified": True, "emailVerified": channel == "EMAIL", "phoneVerified": channel == "PHONE", "message": msg}


# ==============================================================================
# 5. INTEGRATION HEALTH REPORT (STRICTLY NON-FAKE, NO FULL SECRETS EXPOSED)
# ==============================================================================
def build_integration_status_report(db, company_id: Optional[str] = None) -> Dict[str, Any]:
    """Never reports CONNECTED unless credentials exist and live verification has succeeded."""
    gst_cfg = get_gst_config()
    wa_cfg = get_whatsapp_config()
    phone_cfg = get_phone_otp_config()
    email_cfg = get_email_otp_config()
    gmail_cfg = get_gmail_oauth_config()
    gmail_oauth = db.get_oauth_connection(company_id, "GMAIL_API")

    stored = {r["service_name"]: r for r in db.list_integrations()}

    def _status_entry(
        service: str,
        configured: bool,
        provider: str,
        missing_vars: List[str],
        connected_account: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        rec = stored.get(service) or {}
        if not configured:
            base = {
                "service": service,
                "provider": provider or "None",
                "status": "NOT_CONFIGURED",
                "configured": False,
                "missingEnvVars": missing_vars,
                "connectedAccount": connected_account,
                "lastVerifiedAt": None,
                "lastTestedAt": rec.get("last_tested_at"),
                "lastError": rec.get("last_error_message") or (f"Missing server env vars: {', '.join(missing_vars)}" if missing_vars else "Credentials not configured on server."),
            }
            if extra:
                base.update(extra)
            return base
        st = rec.get("config_status") or "CONFIGURED"
        if st not in ("CONNECTED", "ERROR"):
            st = "CONFIGURED"
        base = {
            "service": service,
            "provider": provider,
            "status": st,
            "configured": True,
            "missingEnvVars": missing_vars,
            "connectedAccount": connected_account or rec.get("account_label"),
            "lastVerifiedAt": rec.get("last_verified_at"),
            "lastTestedAt": rec.get("last_tested_at"),
            "lastError": rec.get("last_error_message"),
        }
        if extra:
            base.update(extra)
        return base

    wa_missing = [k for k, v in (
        ("WHATSAPP_TOKEN", wa_cfg["token"]),
        ("WHATSAPP_PHONE_NUMBER_ID", wa_cfg["phone_number_id"]),
        ("WHATSAPP_WABA_ID", wa_cfg["waba_id"]),
        ("WHATSAPP_WEBHOOK_VERIFY_TOKEN", wa_cfg["webhook_verify_token"]),
    ) if not v]

    gmail_missing = [k for k, v in (
        ("GOOGLE_CLIENT_ID", gmail_cfg["client_id"]),
        ("GOOGLE_CLIENT_SECRET", gmail_cfg["client_secret"]),
    ) if not v]
    gmail_connected_db = bool(gmail_oauth and gmail_oauth.get("status") == "CONNECTED" and gmail_oauth.get("access_token_enc"))
    gmail_configured = bool(gmail_cfg["client_id"] and gmail_cfg["client_secret"] and gmail_connected_db)
    gmail_status_override = None
    if gmail_cfg["client_id"] and gmail_cfg["client_secret"] and not gmail_connected_db:
        gmail_status_override = {
            "service": "GMAIL_API",
            "provider": "gmail_oauth2",
            "status": "CONFIGURED",
            "configured": True,
            "oauthReady": True,
            "oauthConnected": False,
            "missingEnvVars": [],
            "connectedAccount": gmail_cfg["business_email"],
            "lastVerifiedAt": None,
            "lastTestedAt": (stored.get("GMAIL_API") or {}).get("last_tested_at"),
            "lastError": "Google OAuth client ready. Click 'Connect Gmail (OAuth 2.0)' to authorize.",
        }

    gst_missing = []
    if not gst_cfg["provider"]:
        gst_missing.append("GST_PROVIDER")
    if not gst_cfg["api_key"]:
        gst_missing.append("GST_API_KEY")
    if gst_cfg["provider"] == "sandbox" and not gst_cfg["api_secret"]:
        gst_missing.append("GST_API_SECRET")
    if gst_cfg["provider"] == "mastergst":
        if not gst_cfg["client_id"]:
            gst_missing.append("GST_CLIENT_ID")
        if not gst_cfg["api_secret"]:
            gst_missing.append("GST_API_SECRET")

    supa_configured = bool(os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY"))
    db_status = {
        "service": "DATABASE",
        "provider": "supabase_postgres" if supa_configured else "sqlite_relational",
        "status": "CONNECTED" if db.ping() else "ERROR",
        "configured": True,
        "supabaseConfigured": supa_configured,
        "missingEnvVars": [] if supa_configured else ["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "DATABASE_URL"],
        "lastVerifiedAt": _utc_now_iso(),
        "lastTestedAt": _utc_now_iso(),
        "lastError": None if db.ping() else "Database ping failed",
    }

    gmail_entry = gmail_status_override or _status_entry(
        "GMAIL_API", gmail_configured, "gmail_oauth2", gmail_missing,
        connected_account=(gmail_oauth or {}).get("account_email") or gmail_cfg["business_email"],
        extra={"oauthReady": bool(gmail_cfg["client_id"] and gmail_cfg["client_secret"]), "oauthConnected": gmail_connected_db},
    )

    return {
        "database": db_status,
        "whatsapp": _status_entry(
            "WHATSAPP_API", bool(wa_cfg["token"] and wa_cfg["phone_number_id"]),
            wa_cfg["provider"], wa_missing, connected_account=wa_cfg["business_phone_hint"],
            extra={"webhookConfigured": bool(wa_cfg["webhook_verify_token"])},
        ),
        "gmail": gmail_entry,
        "gst": _status_entry("GST_API", bool(gst_cfg["api_key"] and gst_cfg["provider"] and not gst_missing), gst_cfg["provider"], gst_missing),
        "phoneOtp": _status_entry(
            "PHONE_OTP", bool(phone_cfg["provider"] and (phone_cfg["api_key"] or phone_cfg["provider"] == "whatsapp_auth")),
            phone_cfg["provider"], [] if phone_cfg["provider"] else ["PHONE_OTP_PROVIDER", "PHONE_OTP_API_KEY"],
        ),
        "emailOtp": _status_entry(
            "EMAIL_OTP", bool(email_cfg["provider"] or gmail_configured),
            "gmail_oauth2" if gmail_configured else email_cfg["provider"],
            [] if (email_cfg["provider"] or gmail_configured) else ["GOOGLE_CLIENT_ID / RESEND_API_KEY"],
        ),
    }
