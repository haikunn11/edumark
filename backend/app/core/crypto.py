from __future__ import annotations

import base64
import hashlib
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from backend.app.core.config import settings

logger = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"
_HKDF_SALT = b"edumark-db-enc-salt-v1"
_HKDF_INFO = b"edumark-db-enc-v1"
_SENSITIVE_URL_QUERY_KEYS = frozenset({"password", "passfile"})


def _split_key_candidates(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def _derive_hkdf_fernet_key(raw_key: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=_HKDF_INFO,
    )
    return base64.urlsafe_b64encode(hkdf.derive(raw_key.encode("utf-8")))


def _derive_legacy_sha256_fernet_key(raw_key: str) -> bytes:
    return base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())


def _parse_single_key_variants(raw_key: str) -> tuple[bytes, bytes | None]:
    """Return (primary_fernet_key_bytes, optional_legacy_sha256_fallback_key_bytes)."""
    try:
        key_bytes = raw_key.encode("ascii")
        Fernet(key_bytes)
        return key_bytes, None
    except Exception:
        return _derive_hkdf_fernet_key(raw_key), _derive_legacy_sha256_fernet_key(raw_key)


def get_db_fernet() -> Fernet | MultiFernet | None:
    """
    Resolve the Fernet/MultiFernet cipher for database secrets at rest, or None if unconfigured.

    Security invariants:
    - Encryption activates ONLY when primary `DB_ENCRYPTION_KEY` is non-empty
      (never falls back to `ADMIN_API_TOKEN`, never encrypts using `DB_ENCRYPTION_KEY_PREV` alone).
    - Non-44-char keys are derived with domain-separated HKDF-SHA256.
    - Key rotation is supported via `MultiFernet([primary..., prev..., legacy_sha256_tail...])`.
    """
    primary_raws = _split_key_candidates(str(settings.DB_ENCRYPTION_KEY or ""))
    if not primary_raws:
        return None

    prev_raws = _split_key_candidates(str(getattr(settings, "DB_ENCRYPTION_KEY_PREV", "") or ""))
    ordered_primary_keys: list[bytes] = []
    legacy_tail_keys: list[bytes] = []

    for raw in (*primary_raws, *prev_raws):
        primary_key_bytes, legacy_key_bytes = _parse_single_key_variants(raw)
        ordered_primary_keys.append(primary_key_bytes)
        if legacy_key_bytes is not None:
            legacy_tail_keys.append(legacy_key_bytes)

    fernets: list[Fernet] = []
    seen: set[bytes] = set()
    for key_bytes in (*ordered_primary_keys, *legacy_tail_keys):
        if key_bytes in seen:
            continue
        seen.add(key_bytes)
        fernets.append(Fernet(key_bytes))

    if len(fernets) == 1:
        return fernets[0]
    return MultiFernet(fernets)


def is_db_encryption_enabled() -> bool:
    return get_db_fernet() is not None


def encrypt_secret_text(plaintext: str) -> str:
    """Encrypt secret text using Fernet/MultiFernet when configured; idempotent for existing enc:v1: blobs."""
    text = str(plaintext or "")
    if not text or text.startswith(ENC_PREFIX):
        return text
    fernet = get_db_fernet()
    if fernet is None:
        return text
    token = fernet.encrypt(text.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_secret_text(stored: str, default: str = "{}") -> str:
    """Decrypt enc:v1: blobs; transparently pass legacy plaintext or log error and return `default` on mismatch."""
    text = str(stored or "")
    if not text or not text.startswith(ENC_PREFIX):
        return text
    fernet = get_db_fernet()
    if fernet is None:
        logger.error("Failed to decrypt secret column: DB encryption key is not configured.")
        return default
    token = text[len(ENC_PREFIX) :]
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, Exception):
        logger.error("Failed to decrypt secret column (key mismatch or corrupted payload).")
        return default


def mask_database_url(url: str) -> str:
    """Redact credentials (userinfo password and password/passfile query params) from a DB DSN."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "[REDACTED_URL]"

    has_userinfo_pw = parts.password is not None
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    has_query_secret = any(k.lower() in _SENSITIVE_URL_QUERY_KEYS for k, _ in query_pairs)
    if not has_userinfo_pw and not has_query_secret:
        return raw

    netloc = parts.netloc
    if has_userinfo_pw:
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parts.port}" if parts.port is not None else ""
        user_part = parts.username or ""
        netloc = f"{user_part}:***@{host}{port_part}" if user_part else f"***@{host}{port_part}"

    masked_query = parts.query
    if has_query_secret:
        redacted_pairs = [
            (k, "***" if k.lower() in _SENSITIVE_URL_QUERY_KEYS else v)
            for k, v in query_pairs
        ]
        masked_query = urlencode(redacted_pairs, safe="*")

    return urlunsplit((parts.scheme, netloc, parts.path, masked_query, parts.fragment))


def mask_secret_code(code: str) -> str:
    """Mask an access key or secret code before persisting into audit logs."""
    raw = str(code or "").strip().upper()
    if not raw:
        return ""
    if "***" in raw:
        return raw
    if len(raw) <= 4:
        return "*" * len(raw)
    if len(raw) <= 8:
        return f"{raw[:2]}***{raw[-2:]}"
    return f"{raw[:3]}***{raw[-3:]}"
