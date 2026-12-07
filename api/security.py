"""
Security, Password Hashing, Signed Session Tokens, RBAC & Validation Utilities.
Zero hardcoded backdoor credentials or weak hashes.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Any, Dict, Optional, Tuple

SESSION_COOKIE_NAME = "thekedar_session"
SESSION_TTL_SECONDS = 60 * 60 * 12  # 12 hours

# Role permissions matrix (server-authoritative)
ROLE_PERMISSIONS = {
    "SUPER_ADMIN": {"*"},
    "COMPANY_ADMIN": {
        "company:read", "company:write", "company:settings",
        "workers:read", "workers:write", "workers:delete",
        "attendance:read", "attendance:write", "attendance:approve",
        "advances:read", "advances:write", "advances:approve",
        "payroll:read", "payroll:write", "payroll:approve", "payroll:pay", "payroll:finalize",
        "holidays:read", "holidays:write",
        "projects:read", "projects:write",
        "reports:read", "integrations:read", "integrations:write",
        "invoices:read", "invoices:write", "expenses:read", "expenses:write",
    },
    "HR_ADMIN": {
        "company:read", "company:settings",
        "workers:read", "workers:write", "workers:delete",
        "attendance:read", "attendance:write", "attendance:approve",
        "holidays:read", "holidays:write",
        "leaves:read", "leaves:approve",
    },
    "ACCOUNTANT": {
        "company:read",
        "workers:read",
        "attendance:read",
        "advances:read", "advances:write", "advances:approve",
        "payroll:read", "payroll:write", "payroll:approve", "payroll:pay", "payroll:finalize",
        "expenses:read", "expenses:write",
        "invoices:read", "invoices:write",
        "reports:read",
    },
    "PROJECT_MANAGER": {
        "company:read",
        "workers:read",
        "projects:read", "projects:write",
        "manpower:read", "manpower:write",
        "attendance:read", "attendance:approve",
        "expenses:read",
    },
    "SITE_SUPERVISOR": {
        "company:read",
        "workers:read_assigned",
        "projects:read_assigned",
        "attendance:read_assigned", "attendance:write_assigned", "attendance:approve_l1",
        "manpower:request_transfer",
    },
    "WORKER": {
        "self:read", "self:attendance", "self:requests", "self:payslip",
    },
}

_RUNTIME_EPHEMERAL_SECRET: Optional[str] = None


def get_session_secret() -> bytes:
    """Resolve session signing secret from env or local non-committed file / runtime CSPRNG."""
    global _RUNTIME_EPHEMERAL_SECRET
    env_secret = os.environ.get("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")

    # Local dev fallback stored outside git (in .session_secret) so restarts keep dev sessions valid
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    secret_file = os.path.join(base_dir, ".session_secret")
    if os.path.exists(secret_file):
        try:
            with open(secret_file, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if len(val) >= 32:
                    return val.encode("utf-8")
        except Exception:
            pass

    if not _RUNTIME_EPHEMERAL_SECRET:
        _RUNTIME_EPHEMERAL_SECRET = secrets.token_hex(32)
        try:
            with open(secret_file, "w", encoding="utf-8") as f:
                f.write(_RUNTIME_EPHEMERAL_SECRET)
        except Exception:
            pass
    return _RUNTIME_EPHEMERAL_SECRET.encode("utf-8")


def get_otp_secret() -> bytes:
    env_secret = os.environ.get("OTP_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    return hashlib.sha256(b"otp:" + get_session_secret()).digest()


def hash_password(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 and random 16-byte salt."""
    if not password or not isinstance(password, str):
        raise ValueError("Password must be a non-empty string")
    iterations = 200_000
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification against PBKDF2-HMAC-SHA256 hash."""
    if not password or not stored_hash:
        return False
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            _, iter_s, salt_hex, hash_hex = stored_hash.split("$", 3)
            iterations = int(iter_s)
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(hash_hex)
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
            return hmac.compare_digest(actual, expected)
        except Exception:
            return False
    return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def create_session_token(claims: Dict[str, Any], ttl_seconds: int = SESSION_TTL_SECONDS) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {**claims, "iat": now, "exp": now + ttl_seconds}
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(get_session_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_session_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    h_b64, p_b64, s_b64 = parts
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(get_session_secret(), signing_input, hashlib.sha256).digest()
    try:
        actual_sig = _b64url_decode(s_b64)
    except Exception:
        return None
    if not hmac.compare_digest(actual_sig, expected_sig):
        return None
    try:
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload


def extract_token_from_headers(headers) -> Optional[str]:
    if not headers:
        return None
    auth_header = headers.get("Authorization") or headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    cookie_header = headers.get("Cookie") or headers.get("cookie") or ""
    for part in cookie_header.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == SESSION_COOKIE_NAME and v:
                return v
    return None


def has_permission(role: str, permission: str) -> bool:
    perms = ROLE_PERMISSIONS.get(role, set())
    if "*" in perms or permission in perms:
        return True
    prefix = permission.split(":")[0] + ":*"
    return prefix in perms


def validate_mobile(mobile_raw: Any) -> Tuple[bool, str]:
    if not mobile_raw:
        return False, "Mobile number is required."
    clean = str(mobile_raw).strip().replace(" ", "").replace("-", "")
    if clean.startswith("+91"):
        clean = clean[3:]
    if len(clean) != 10 or not clean.isdigit():
        return False, "Mobile number must be exactly 10 digits."
    return True, clean


def validate_email(email_raw: Any) -> Tuple[bool, str]:
    if not email_raw:
        return False, "Email address is required."
    email = str(email_raw).strip().lower()
    if not re.match(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$", email):
        return False, "Please enter a valid email address."
    return True, email


VALID_GST_STATE_CODES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
    "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
    "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman & Diu", "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra", "28": "Andhra Pradesh (Old)", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman & Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory", "99": "Centre Jurisdiction",
}


def _gstin_check_char(prefix14: str) -> str:
    charset = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    factor = 1
    total = 0
    for ch in prefix14:
        code_point = charset.index(ch)
        digit = factor * code_point
        factor = 2 if factor == 1 else 1
        digit = (digit // 36) + (digit % 36)
        total += digit
    return charset[(36 - (total % 36)) % 36]


def validate_gstin_strict(gstin_raw: Any) -> Tuple[bool, str]:
    """Official 15-character GSTIN format, state code & mod-36 checksum validation."""
    if not gstin_raw:
        return False, "GSTIN is required."
    gstin = re.sub(r"\s+", "", str(gstin_raw)).upper()

    # Catch missing leading '0' on 14-char GSTINs (common Excel copy issue, e.g. 6AALPY8502A2ZO -> 06AALPY8502A2ZO)
    if len(gstin) == 14 and re.match(r"^[1-9][A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$", gstin):
        padded = "0" + gstin
        state_name = VALID_GST_STATE_CODES.get(padded[:2], padded[:2])
        if _gstin_check_char(padded[:14]) == padded[14]:
            return False, (
                f"GSTIN has 14 characters — missing leading '0' for state code {padded[:2]} ({state_name}). "
                f"Official GSTIN must be 15 characters (did you mean {padded}?)."
            )
        return False, f"GSTIN has 14 characters (expected 15). Single-digit state codes must start with '0' (e.g. 0{gstin[0]} for {state_name})."

    if not re.match(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$", gstin):
        return False, (
            f"Invalid GSTIN format (got {len(gstin)} chars). Must be 15 characters: "
            "2-digit State + 10-char PAN + Entity + Z + Checksum (e.g. 06AALPY8502A2ZO or 07ASRPB9910D1ZR)."
        )

    state_code = gstin[:2]
    if state_code not in VALID_GST_STATE_CODES:
        return False, f"Invalid GSTIN state code '{state_code}'. First 2 digits must be a valid Indian GST state code (01-38, 97, 99)."

    expected_char = _gstin_check_char(gstin[:14])
    if gstin[14] != expected_char:
        return False, (
            f"Invalid GSTIN check digit (15th character): got '{gstin[14]}', expected '{expected_char}'. "
            "Check carefully for typos (e.g. letter 'O' vs zero '0')."
        )
    return True, gstin


def validate_image_data_url(data_url: Optional[str], max_bytes: int = 2 * 1024 * 1024) -> Tuple[bool, str]:
    """Validate uploaded logo/stamp/photo data URL (MIME whitelist, size limit, no SVG script)."""
    if data_url is None or data_url == "":
        return True, ""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return False, "Only PNG, JPG, WEBP, or clean SVG images are allowed."
    match = re.match(r"^data:image/(png|jpeg|jpg|webp|svg\+xml);base64,(.+)$", data_url, re.DOTALL)
    if not match:
        return False, "Unsupported image encoding or MIME type."
    fmt, b64_payload = match.group(1), match.group(2)
    try:
        raw = base64.b64decode(b64_payload, validate=True)
    except Exception:
        return False, "Malformed base64 image payload."
    if len(raw) > max_bytes:
        return False, f"Image exceeds maximum size of {max_bytes // (1024 * 1024)} MB."
    if fmt == "svg+xml":
        lower = raw.decode("utf-8", errors="ignore").lower()
        if "<script" in lower or "onload=" in lower or "onerror=" in lower or "javascript:" in lower:
            return False, "Unsafe SVG content rejected."
    return True, data_url


def _get_token_crypto_keys() -> Tuple[bytes, bytes]:
    env_key = os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip()
    master_src = env_key.encode("utf-8") if env_key else get_session_secret()
    master = hashlib.sha256(b"thekedar:token-master:v1:" + master_src).digest()
    enc_key = hmac.new(master, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"mac", hashlib.sha256).digest()
    return enc_key, mac_key


def encrypt_secret_blob(plaintext: str) -> str:
    """Authenticated stream encryption (Encrypt-then-MAC) for OAuth tokens at rest."""
    if not plaintext:
        return ""
    enc_key, mac_key = _get_token_crypto_keys()
    nonce = secrets.token_bytes(16)
    pt_bytes = plaintext.encode("utf-8")
    out = bytearray(len(pt_bytes))
    offset = 0
    counter = 0
    while offset < len(pt_bytes):
        block = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        chunk = pt_bytes[offset:offset + len(block)]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(block)
        counter += 1
    ct_bytes = bytes(out)
    tag = hmac.new(mac_key, b"v1" + nonce + ct_bytes, hashlib.sha256).digest()
    return f"v1${_b64url_encode(nonce)}${_b64url_encode(ct_bytes)}${_b64url_encode(tag)}"


def decrypt_secret_blob(token: Optional[str]) -> Optional[str]:
    """Verify MAC and decrypt secret blob encrypted by encrypt_secret_blob()."""
    if not token or not isinstance(token, str):
        return None
    parts = token.split("$")
    if len(parts) != 4 or parts[0] != "v1":
        return None
    try:
        nonce = _b64url_decode(parts[1])
        ct_bytes = _b64url_decode(parts[2])
        actual_tag = _b64url_decode(parts[3])
    except Exception:
        return None
    enc_key, mac_key = _get_token_crypto_keys()
    expected_tag = hmac.new(mac_key, b"v1" + nonce + ct_bytes, hashlib.sha256).digest()
    if not hmac.compare_digest(actual_tag, expected_tag):
        return None
    out = bytearray(len(ct_bytes))
    offset = 0
    counter = 0
    while offset < len(ct_bytes):
        block = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        chunk = ct_bytes[offset:offset + len(block)]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(block)
        counter += 1
    try:
        return bytes(out).decode("utf-8")
    except Exception:
        return None


def mask_secret_hint(value: str) -> str:
    """Return a non-recoverable masked indicator showing only last 4 chars."""
    if not value:
        return ""
    s = value.strip()
    if len(s) <= 6:
        return "****"
    return f"****{s[-4:]}"
