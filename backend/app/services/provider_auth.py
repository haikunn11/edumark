from __future__ import annotations

import base64
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import httpx

from backend.app.core.cache import cache
from backend.app.core.config import settings
from backend.app.core.database import db

_RUNTIME_SYNC_LOCK = threading.RLock()
_OAUTH_REFRESH_LOCKS_GUARD = threading.Lock()
_OAUTH_REFRESH_LOCKS: dict[str, threading.Lock] = {}

_SECRET_PATTERN_RE = re.compile(
    r"(?:"
    r"AIza[0-9A-Za-z_\-]{12,}"
    r"|sk-(?:or-v1-|proj-)?[0-9A-Za-z_\-]{10,}"
    r"|ya29\.[0-9A-Za-z_\-\.]{10,}"
    r"|1//[0-9A-Za-z_\-]{10,}"
    r")"
)
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)[0-9A-Za-z_\-\.]{12,}", flags=re.IGNORECASE)

_BUILTIN_SAFE_HOSTS = frozenset(
    {
        "openrouter.ai",
        "api.openai.com",
        "api.groq.com",
        "api.deepseek.com",
        "generativelanguage.googleapis.com",
        "oauth2.googleapis.com",
    }
)


def _redact_secret(msg: str, secret: str = "") -> str:
    """Ẩn toàn bộ API key / OAuth token (raw key + mẫu AIza/sk-/ya29./Bearer) khỏi log và lỗi trả về."""
    text = str(msg or "")
    if not text:
        return ""
    clean_secret = (secret or "").strip()
    if len(clean_secret) >= 4:
        text = text.replace(clean_secret, "[REDACTED]")
    text = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", text)
    text = _SECRET_PATTERN_RE.sub("[REDACTED]", text)
    return text


redact_secret = _redact_secret


def _is_forbidden_cloud_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def _get_refresh_lock(account_id: str) -> threading.Lock:
    key = account_id or "__runtime__"
    with _OAUTH_REFRESH_LOCKS_GUARD:
        lock = _OAUTH_REFRESH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _OAUTH_REFRESH_LOCKS[key] = lock
        return lock


def _validate_provider_base_url(base_url: str, provider: str = "custom") -> str:
    """Chống SSRF (kể cả DNS-rebinding ở non-local) cho base_url; giữ Ollama localhost khi ENVIRONMENT=local."""
    raw = (base_url or "").strip()
    if not raw:
        return ""
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise ValueError("Base URL chứa ký tự điều khiển không hợp lệ.")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in ("http", "https") or not host:
        raise ValueError("Base URL phải bắt đầu bằng http:// hoặc https:// và có tên miền hợp lệ.")

    blocked_hosts = {"metadata.google.internal", "169.254.169.254", "metadata"}
    if host in blocked_hosts or host.endswith(".internal"):
        raise ValueError(f"Base URL không được phép trỏ vào host nội bộ/metadata: {host}")

    is_literal_ip = False
    try:
        ip_obj = ipaddress.ip_address(host)
        is_literal_ip = True
        norm_ip = ip_obj.ipv4_mapped if (isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped) else ip_obj
        if norm_ip.is_link_local or str(norm_ip) == "169.254.169.254" or norm_ip.is_multicast or norm_ip.is_unspecified:
            raise ValueError(f"Base URL không được phép dùng dải IP link-local/metadata: {host}")
        if settings.ENVIRONMENT != "local" and _is_forbidden_cloud_ip(norm_ip):
            raise ValueError("Môi trường Cloud không cho phép base_url trỏ vào IP nội bộ/localhost.")
    except ValueError as ip_err:
        if "Base URL" in str(ip_err) or "Môi trường Cloud" in str(ip_err):
            raise

    if settings.ENVIRONMENT != "local":
        if scheme != "https":
            raise ValueError("Môi trường Cloud yêu cầu Base URL dùng giao thức https://.")
        if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
            raise ValueError("Môi trường Cloud không cho phép Base URL trỏ về localhost.")
        if not is_literal_ip and host not in _BUILTIN_SAFE_HOSTS:
            try:
                infos = socket.getaddrinfo(host, None)
            except OSError as dns_err:
                raise ValueError(
                    f"Môi trường Cloud không thể phân giải DNS cho Base URL host '{host}': {dns_err}"
                ) from dns_err
            if not infos:
                raise ValueError(f"Môi trường Cloud không phân giải được địa chỉ IP cho Base URL host '{host}'.")
            for info in infos:
                sockaddr = info[4]
                if not sockaddr:
                    continue
                resolved_ip_raw = str(sockaddr[0]).split("%")[0]
                try:
                    resolved_ip = ipaddress.ip_address(resolved_ip_raw)
                except ValueError:
                    continue
                if _is_forbidden_cloud_ip(resolved_ip):
                    raise ValueError(
                        f"Môi trường Cloud chặn Base URL '{host}' phân giải vào dải IP nội bộ/private."
                    )

    return raw.rstrip("/")


PROVIDER_PRESETS: dict[str, dict] = {
    "openrouter": {
        "provider": "openrouter",
        "display_name": "OpenRouter",
        "protocol": "openai_compatible",
        "supports_oauth": True,
        "oauth_mode": "pkce_1click",
        "requires_oauth_client": False,
        "default_base_url": "https://openrouter.ai/api/v1",
        "default_vision_model": "google/gemini-2.5-flash",
        "default_reasoning_model": "google/gemini-2.5-flash",
        "extra_headers": {
            "HTTP-Referer": "https://edumark.local",
            "X-Title": "EduMark AI",
        },
        "description": "Đăng nhập OAuth 1-click không cần tạo app Cloud, dùng chung Gemini / GPT-4o / Qwen / DeepSeek.",
    },
    "gemini": {
        "provider": "gemini",
        "display_name": "Google Gemini",
        "protocol": "gemini",
        "supports_oauth": True,
        "oauth_mode": "google_oauth2",
        "requires_oauth_client": True,
        "default_base_url": "",
        "default_vision_model": "gemini-3-flash-preview",
        "default_reasoning_model": "gemini-3-flash-preview",
        "extra_headers": {},
        "description": "Hỗ trợ Google OAuth 2.0 (tự làm mới refresh_token) hoặc dán Gemini API Key (AIza...).",
    },
    "openai": {
        "provider": "openai",
        "display_name": "OpenAI",
        "protocol": "openai_compatible",
        "supports_oauth": False,
        "oauth_mode": "",
        "requires_oauth_client": False,
        "default_base_url": "",
        "default_vision_model": "gpt-4o-mini",
        "default_reasoning_model": "gpt-4o-mini",
        "extra_headers": {},
        "description": "OpenAI Platform API (gpt-4o-mini, gpt-4o) xác thực bằng API Key (sk-...).",
    },
    "groq": {
        "provider": "groq",
        "display_name": "Groq Cloud",
        "protocol": "openai_compatible",
        "supports_oauth": False,
        "oauth_mode": "",
        "requires_oauth_client": False,
        "default_base_url": "https://api.groq.com/openai/v1",
        "default_vision_model": "meta-llama/llama-4-scout-17b-16e-instruct",
        "default_reasoning_model": "llama-3.3-70b-versatile",
        "extra_headers": {},
        "description": "Suy luận tốc độ cao qua endpoint tương thích OpenAI của Groq.",
    },
    "deepseek": {
        "provider": "deepseek",
        "display_name": "DeepSeek",
        "protocol": "openai_compatible",
        "supports_oauth": False,
        "oauth_mode": "",
        "requires_oauth_client": False,
        "default_base_url": "https://api.deepseek.com/v1",
        "default_vision_model": "deepseek-chat",
        "default_reasoning_model": "deepseek-chat",
        "extra_headers": {},
        "description": "API DeepSeek (deepseek-chat / deepseek-reasoner) cho chấm luận lý.",
    },
    "custom": {
        "provider": "custom",
        "display_name": "Custom / Ollama / vLLM",
        "protocol": "openai_compatible",
        "supports_oauth": False,
        "oauth_mode": "",
        "requires_oauth_client": False,
        "default_base_url": "http://localhost:11434/v1",
        "default_vision_model": "qwen2.5vl:7b",
        "default_reasoning_model": "qwen2.5:14b",
        "extra_headers": {},
        "description": "Endpoint tương thích OpenAI bất kỳ (Ollama local, LM Studio, vLLM, Proxy nội bộ).",
    },
}


def mask_secret(secret: str) -> str:
    """Ẩn bí mật để không bao giờ lộ raw API key / token ra API response hoặc log."""
    s = (secret or "").strip()
    if not s:
        return "(none)"
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}...{s[-4:]}"


def _decode_secret_json(row: dict) -> dict:
    raw = row.get("secret_json") or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def sanitize_account(row: dict) -> dict:
    """Chuyển bản ghi DB thành dữ liệu an toàn trả cho UI/API (tuyệt đối không trả raw secret)."""
    provider = str(row.get("provider") or "custom").lower()
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])
    secret = _decode_secret_json(row)
    raw_secret = str(secret.get("api_key") or secret.get("access_token") or "")
    return {
        "account_id": row.get("account_id", ""),
        "provider": provider,
        "provider_display_name": preset["display_name"],
        "protocol": preset["protocol"],
        "auth_type": row.get("auth_type", "api_key"),
        "label": row.get("label", preset["display_name"]),
        "account_email": row.get("account_email", ""),
        "base_url": row.get("base_url") or preset["default_base_url"],
        "vision_model": row.get("vision_model") or preset["default_vision_model"],
        "reasoning_model": row.get("reasoning_model") or preset["default_reasoning_model"],
        "secret_masked": mask_secret(raw_secret),
        "has_refresh_token": bool(secret.get("refresh_token")),
        "expires_at": secret.get("expires_at", ""),
        "is_active": bool(row.get("is_active")),
        "status": row.get("status", "connected"),
        "last_tested_at": row.get("last_tested_at", ""),
        "last_error": row.get("last_error", ""),
        "created_at": row.get("created_at", ""),
        "updated_at": row.get("updated_at", ""),
    }


def get_provider_catalog() -> list[dict]:
    items = []
    for key, preset in PROVIDER_PRESETS.items():
        item = dict(preset)
        if key == "gemini":
            item["oauth_configured"] = bool(
                settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET
            )
        elif key == "openrouter":
            item["oauth_configured"] = True
        else:
            item["oauth_configured"] = False
        items.append(item)
    return items


def build_openai_client(
    api_key: str,
    base_url: str = "",
    extra_headers: dict | None = None,
    timeout: float = 45.0,
):
    from openai import OpenAI

    kwargs: dict = {
        "api_key": (api_key or "").strip() or "local-no-key",
        "timeout": timeout,
    }
    if (base_url or "").strip():
        kwargs["base_url"] = base_url.strip()
    if extra_headers:
        kwargs["default_headers"] = dict(extra_headers)
    return OpenAI(**kwargs)


def _is_token_expiring(expires_at_iso: str, leeway_seconds: int = 120) -> bool:
    if not expires_at_iso:
        return False
    try:
        dt = datetime.fromisoformat(expires_at_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) + timedelta(seconds=leeway_seconds) >= dt
    except Exception:
        return False


def refresh_google_oauth_token(account_id: str, oauth_creds: dict) -> dict:
    """Tự động làm mới Google OAuth2 access_token từ refresh_token (thread-safe per account_id)."""
    with _get_refresh_lock(account_id):
        # Double-check sau khi giữ lock xem thread khác vừa refresh sang token mới chưa
        if account_id:
            latest = db.get_provider_account(account_id)
            if latest:
                latest_creds = _decode_secret_json(latest)
                stale_tok = str(oauth_creds.get("access_token") or "")
                fresh_tok = str(latest_creds.get("access_token") or "")
                if (
                    fresh_tok
                    and fresh_tok != stale_tok
                    and not _is_token_expiring(str(latest_creds.get("expires_at") or ""))
                ):
                    return latest_creds

        refresh_token = str(oauth_creds.get("refresh_token") or "").strip()
        client_id = str(oauth_creds.get("client_id") or settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
        client_secret = str(oauth_creds.get("client_secret") or settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()
        if not (refresh_token and client_id and client_secret):
            raise ValueError("Thiếu refresh_token hoặc Google OAuth Client ID/Secret để làm mới phiên.")

        permanent_revoked = False
        try:
            resp = httpx.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
                timeout=20.0,
            )
            if resp.status_code >= 400:
                body_lower = (resp.text or "").lower()
                if resp.status_code in (400, 401) and any(k in body_lower for k in ("invalid_grant", "invalid_client", "unauthorized")):
                    permanent_revoked = True
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            payload = resp.json()
        except Exception as exc:
            if account_id:
                acct = db.get_provider_account(account_id)
                if acct:
                    acct["status"] = "expired" if permanent_revoked else "error"
                    acct["last_error"] = f"Làm mới token thất bại: {exc}"
                    db.save_provider_account(acct)
            db.log_provider_auth_event(
                provider="gemini",
                event_type="token_refresh_fail",
                status="failed",
                detail=f"Không thể làm mới Google OAuth token cho tài khoản {account_id or 'runtime'}: {exc}",
                account_id=account_id,
            )
            raise

        new_access = str(payload.get("access_token") or oauth_creds.get("access_token") or "")
        expires_in = int(payload.get("expires_in") or 3600)
        new_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()

        updated_creds = dict(oauth_creds)
        updated_creds["access_token"] = new_access
        updated_creds["expires_at"] = new_expires_at
        if payload.get("refresh_token"):
            updated_creds["refresh_token"] = payload["refresh_token"]
        if payload.get("scope"):
            updated_creds["scope"] = payload["scope"]

        if account_id:
            acct = db.get_provider_account(account_id)
            if acct:
                acct["secret_json"] = json.dumps(updated_creds, ensure_ascii=False)
                acct["status"] = "connected"
                acct["last_error"] = ""
                db.save_provider_account(acct)

        from backend.app.services.agent1_ocr import vision_agent
        from backend.app.services.agent2_grader import reasoning_agent

        with _RUNTIME_SYNC_LOCK:
            if vision_agent.active_account_id == account_id:
                vision_agent.gemini_oauth_credentials = dict(updated_creds)
            if reasoning_agent.active_account_id == account_id:
                reasoning_agent.gemini_oauth_credentials = dict(updated_creds)

        db.log_provider_auth_event(
            provider="gemini",
            event_type="token_refreshed",
            status="success",
            detail=f"Làm mới Google OAuth access_token thành công ({mask_secret(new_access)})",
            account_id=account_id,
        )
        return updated_creds


def build_gemini_client(
    api_key: str = "",
    oauth_credentials: dict | None = None,
    account_id: str = "",
    timeout_ms: int = 45_000,
):
    from google import genai

    client_kwargs: dict = {}
    try:
        from google.genai import types

        if hasattr(types, "HttpOptions"):
            client_kwargs["http_options"] = types.HttpOptions(timeout=int(timeout_ms))
    except Exception:
        pass

    if oauth_credentials and oauth_credentials.get("access_token"):
        creds_dict = dict(oauth_credentials)
        if _is_token_expiring(str(creds_dict.get("expires_at") or "")) and creds_dict.get("refresh_token"):
            creds_dict = refresh_google_oauth_token(account_id, creds_dict)

        from google.oauth2.credentials import Credentials

        creds = Credentials(
            token=creds_dict.get("access_token"),
            refresh_token=creds_dict.get("refresh_token") or None,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=creds_dict.get("client_id") or settings.GOOGLE_OAUTH_CLIENT_ID or None,
            client_secret=creds_dict.get("client_secret") or settings.GOOGLE_OAUTH_CLIENT_SECRET or None,
            scopes=str(creds_dict.get("scope") or "").split() or None,
        )
        return genai.Client(credentials=creds, **client_kwargs)

    return genai.Client(api_key=api_key, **client_kwargs)


def sync_active_provider_to_runtime() -> dict | None:
    """
    Đồng bộ ĐÚNG 1 tài khoản AI đang Active vào vision_agent & reasoning_agent.
    TUYỆT ĐỐI không tự fallback sang provider/account khác khi đã chọn Active Account.
    """
    from backend.app.services.agent1_ocr import vision_agent
    from backend.app.services.agent2_grader import reasoning_agent

    with _RUNTIME_SYNC_LOCK:
        active = db.get_active_provider_account()
        if not active:
            for ag in (vision_agent, reasoning_agent):
                ag.active_provider_name = ""
                ag.active_account_id = ""
                ag.gemini_oauth_credentials = None
                ag.openai_base_url = ""
                ag.openai_extra_headers = {}
                ag.api_key = settings.GEMINI_API_KEY
                ag.openai_api_key = settings.OPENAI_API_KEY
                ag.openai_model = settings.DEFAULT_OPENAI_MODEL
            vision_agent.model_name = settings.DEFAULT_VISION_MODEL
            reasoning_agent.model_name = settings.DEFAULT_REASONING_MODEL
            return None

        provider = str(active.get("provider") or "custom").lower()
        preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])
        protocol = preset["protocol"]
        secret = _decode_secret_json(active)
        acct_id = active["account_id"]
        v_model = active.get("vision_model") or preset["default_vision_model"]
        r_model = active.get("reasoning_model") or preset["default_reasoning_model"]

        if protocol == "gemini":
            for ag in (vision_agent, reasoning_agent):
                ag.active_provider_name = "gemini"
                ag.active_account_id = acct_id
                ag.openai_api_key = ""
                ag.openai_base_url = ""
                ag.openai_extra_headers = {}
                if active.get("auth_type") == "oauth":
                    ag.api_key = ""
                    ag.gemini_oauth_credentials = dict(secret)
                else:
                    ag.gemini_oauth_credentials = None
                    ag.api_key = str(secret.get("api_key") or "")
            vision_agent.model_name = v_model
            reasoning_agent.model_name = r_model
        else:
            base_url = active.get("base_url") or preset["default_base_url"]
            extra_headers = dict(preset.get("extra_headers") or {})
            api_key = str(secret.get("api_key") or secret.get("access_token") or "").strip() or "local-no-key"
            for ag in (vision_agent, reasoning_agent):
                ag.active_provider_name = provider
                ag.active_account_id = acct_id
                ag.api_key = ""
                ag.gemini_oauth_credentials = None
                ag.openai_api_key = api_key
                ag.openai_base_url = base_url
                ag.openai_extra_headers = extra_headers
            vision_agent.openai_model = v_model
            reasoning_agent.openai_model = r_model

        return sanitize_account(active)


def _is_credits_402_error(msg: str) -> bool:
    low = (msg or "").lower()
    return (
        "402" in low
        or "insufficient credits" in low
        or "requires more credits" in low
        or "more credits" in low
        or "payment required" in low
    )


def _format_credits_402_hint(provider: str) -> str:
    if provider == "openrouter":
        return (
            "Tài khoản OpenRouter hiện chưa đủ credit cho model trả phí (HTTP 402). "
            "Anh/chị có thể nạp thêm credit trên OpenRouter, bấm chọn preset model miễn phí (:free), "
            "hoặc chuyển sang Google AI Studio API Key miễn phí."
        )
    return "Tài khoản AI hiện không đủ hạn mức/credit (HTTP 402). Vui lòng nạp thêm credit hoặc chuyển sang gói miễn phí."


def _run_live_probe(account: dict) -> tuple[bool, str]:
    """Kiểm tra kết nối thực tới provider bằng đúng thông tin của account."""
    provider = str(account.get("provider") or "custom").lower()
    preset = PROVIDER_PRESETS.get(provider, PROVIDER_PRESETS["custom"])
    secret = _decode_secret_json(account)

    try:
        if preset["protocol"] == "gemini":
            if account.get("auth_type") == "oauth":
                client = build_gemini_client(oauth_credentials=secret, account_id=account.get("account_id", ""))
            else:
                client = build_gemini_client(api_key=str(secret.get("api_key") or ""))
            model = account.get("vision_model") or preset["default_vision_model"]
            client.models.generate_content(model=model, contents="ping")
            return True, f"Kết nối thành công tới {preset['display_name']} ({model})"

        api_key = str(secret.get("api_key") or secret.get("access_token") or "")
        base_url = _validate_provider_base_url(account.get("base_url") or preset["default_base_url"], provider)
        client = build_openai_client(
            api_key=api_key,
            base_url=base_url,
            extra_headers=preset.get("extra_headers"),
            timeout=20.0,
        )
        model = account.get("reasoning_model") or account.get("vision_model") or preset["default_reasoning_model"]
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=5,
        )
        return True, f"Kết nối thành công tới {preset['display_name']} ({model})"
    except Exception as exc:
        raw_sec = str(secret.get("api_key") or secret.get("access_token") or "")
        clean_err = _redact_secret(str(exc), raw_sec)
        if _is_credits_402_error(clean_err):
            return False, _format_credits_402_hint(provider)
        return False, clean_err


def create_or_update_api_key_account(
    provider: str,
    api_key: str = "",
    label: str = "",
    base_url: str = "",
    vision_model: str = "",
    reasoning_model: str = "",
    activate: bool = True,
    verify_live: bool = False,
    account_id: str = "",
    client_ip: str = "",
) -> dict:
    prov = (provider or "custom").strip().lower()
    if prov not in PROVIDER_PRESETS:
        raise ValueError(f"Provider không được hỗ trợ: {prov}")
    preset = PROVIDER_PRESETS[prov]
    clean_key = (api_key or "").strip()
    if prov != "custom" and not clean_key:
        raise ValueError(f"API Key cho {preset['display_name']} không được để trống.")

    acct_id = account_id or f"acc_{prov}_{uuid.uuid4().hex[:8]}"
    existing = db.get_provider_account(acct_id) if account_id else None
    final_base_url = _validate_provider_base_url((base_url or "").strip() or preset["default_base_url"], prov)
    final_v_model = (vision_model or "").strip() or preset["default_vision_model"]
    final_r_model = (reasoning_model or "").strip() or preset["default_reasoning_model"]
    final_label = (label or "").strip() or f"{preset['display_name']} ({mask_secret(clean_key)})"

    now = datetime.now(timezone.utc).isoformat()
    row = {
        "account_id": acct_id,
        "provider": prov,
        "auth_type": "api_key",
        "label": final_label,
        "account_email": (existing or {}).get("account_email", ""),
        "base_url": final_base_url,
        "vision_model": final_v_model,
        "reasoning_model": final_r_model,
        "secret_json": json.dumps({"api_key": clean_key}, ensure_ascii=False),
        "is_active": bool(activate),
        "status": "connected",
        "last_tested_at": now if verify_live else (existing or {}).get("last_tested_at", ""),
        "last_error": "",
        "created_at": (existing or {}).get("created_at") or now,
    }

    if verify_live and not clean_key.startswith("mock_"):
        ok, msg = _run_live_probe(row)
        if not ok:
            db.log_provider_auth_event(
                provider=prov,
                event_type="api_key_verify_fail",
                status="failed",
                detail=f"Xác thực {final_label} ({mask_secret(clean_key)}) thất bại: {msg[:180]}",
                account_id=acct_id,
                client_ip=client_ip,
            )
            raise ValueError(f"Không thể xác thực {preset['display_name']}: {msg}")

    saved = db.save_provider_account(row)
    cache.clear()
    sync_active_provider_to_runtime()

    db.log_provider_auth_event(
        provider=prov,
        event_type="api_key_added" if not existing else "api_key_updated",
        status="success",
        detail=f"Lưu tài khoản '{final_label}' ({mask_secret(clean_key)}), active={bool(activate)}",
        account_id=acct_id,
        client_ip=client_ip,
    )
    return sanitize_account(saved)


def activate_account(account_id: str, client_ip: str = "") -> dict | None:
    updated = db.set_active_provider_account(account_id)
    if not updated:
        return None
    cache.clear()
    sync_active_provider_to_runtime()
    db.log_provider_auth_event(
        provider=updated["provider"],
        event_type="activated",
        status="success",
        detail=f"Chuyển tài khoản AI mặc định sang '{updated['label']}' ({updated['vision_model']})",
        account_id=account_id,
        client_ip=client_ip,
    )
    return sanitize_account(updated)


def delete_account(account_id: str, client_ip: str = "") -> bool:
    existing = db.get_provider_account(account_id)
    if not existing:
        return False
    deleted = db.delete_provider_account(account_id)
    if deleted:
        cache.clear()
        sync_active_provider_to_runtime()
        db.log_provider_auth_event(
            provider=existing["provider"],
            event_type="deleted",
            status="success",
            detail=f"Đã xóa tài khoản '{existing['label']}'",
            account_id=account_id,
            client_ip=client_ip,
        )
    return deleted


def test_provider_account(account_id: str, client_ip: str = "") -> dict:
    acct = db.get_provider_account(account_id)
    if not acct:
        raise ValueError(f"Không tìm thấy tài khoản {account_id}")
    ok, msg = _run_live_probe(acct)
    now = datetime.now(timezone.utc).isoformat()
    acct["last_tested_at"] = now
    acct["status"] = "connected" if ok else "error"
    acct["last_error"] = "" if ok else msg[:300]
    saved = db.save_provider_account(acct)
    if acct.get("is_active"):
        sync_active_provider_to_runtime()
    db.log_provider_auth_event(
        provider=acct["provider"],
        event_type="test_ok" if ok else "test_fail",
        status="success" if ok else "failed",
        detail=msg[:240],
        account_id=account_id,
        client_ip=client_ip,
    )
    return {"ok": ok, "message": msg, "account": sanitize_account(saved)}


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def start_oauth_flow(
    provider: str,
    base_origin: str,
    label: str = "",
    vision_model: str = "",
    reasoning_model: str = "",
    client_id: str = "",
    client_secret: str = "",
    client_ip: str = "",
) -> dict:
    prov = (provider or "").strip().lower()
    if prov not in ("openrouter", "gemini"):
        raise ValueError(f"Provider '{prov}' không hỗ trợ OAuth trình duyệt.")

    preset = PROVIDER_PRESETS[prov]
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    origin = (settings.PUBLIC_BASE_URL or base_origin or "").strip().rstrip("/")
    callback_path = f"{settings.API_V1_STR}/auth/providers/{prov}/callback"
    redirect_uri = f"{origin}{callback_path}"
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(minutes=15)).isoformat()

    extra: dict = {}
    if prov == "openrouter":
        auth_url = "https://openrouter.ai/auth?" + urlencode(
            {
                "callback_url": f"{redirect_uri}?state={state}",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    else:
        cid = (client_id or settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
        csec = (client_secret or settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()
        if not cid or not csec:
            raise ValueError(
                "Google Gemini OAuth cần GOOGLE_OAUTH_CLIENT_ID và GOOGLE_OAUTH_CLIENT_SECRET "
                f"(điền trong form hoặc file .env). Redirect URI cần khai báo trên Google Cloud Console: {redirect_uri}"
            )
        extra = {"client_id": cid, "client_secret": csec}
        auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
            {
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email https://www.googleapis.com/auth/generative-language.retriever",
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )

    db.save_oauth_state(
        {
            "state": state,
            "provider": prov,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "label": (label or "").strip() or f"{preset['display_name']} (OAuth)",
            "vision_model": (vision_model or "").strip() or preset["default_vision_model"],
            "reasoning_model": (reasoning_model or "").strip() or preset["default_reasoning_model"],
            "extra": extra,
            "created_at": now.isoformat(),
            "expires_at": expires_at,
        }
    )
    db.log_provider_auth_event(
        provider=prov,
        event_type="oauth_start",
        status="pending",
        detail=f"Bắt đầu luồng OAuth PKCE cho {preset['display_name']} (redirect: {redirect_uri})",
        client_ip=client_ip,
    )
    return {
        "provider": prov,
        "auth_url": auth_url,
        "redirect_uri": redirect_uri,
        "state": state,
        "expires_at": expires_at,
    }


def complete_openrouter_oauth(code: str, state: str, client_ip: str = "") -> dict:
    st_row = db.pop_oauth_state(state)
    if not st_row or st_row.get("provider") != "openrouter":
        db.log_provider_auth_event(
            provider="openrouter",
            event_type="oauth_callback_fail",
            status="failed",
            detail="OAuth state không hợp lệ hoặc đã hết hạn.",
            client_ip=client_ip,
        )
        raise ValueError("Phiên đăng nhập OpenRouter không hợp lệ hoặc đã hết hạn. Vui lòng thử lại.")

    try:
        resp = httpx.post(
            "https://openrouter.ai/api/v1/auth/keys",
            json={
                "code": code,
                "code_verifier": st_row["code_verifier"],
                "code_challenge_method": "S256",
            },
            timeout=25.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        api_key = str(data.get("key") or "").strip()
        if not api_key:
            raise RuntimeError("OpenRouter không trả về key.")
    except Exception as exc:
        db.log_provider_auth_event(
            provider="openrouter",
            event_type="oauth_callback_fail",
            status="failed",
            detail=f"Trao đổi mã OpenRouter OAuth thất bại: {exc}",
            client_ip=client_ip,
        )
        raise ValueError(f"Đăng nhập OpenRouter thất bại: {exc}")

    preset = PROVIDER_PRESETS["openrouter"]
    acct_id = f"acc_openrouter_{uuid.uuid4().hex[:8]}"
    raw_label = str(st_row.get("label") or "").strip()
    label = f"OpenRouter ({mask_secret(api_key)})" if (not raw_label or raw_label == "OpenRouter (OAuth)") else raw_label
    now = datetime.now(timezone.utc).isoformat()
    saved = db.save_provider_account(
        {
            "account_id": acct_id,
            "provider": "openrouter",
            "auth_type": "oauth",
            "label": label,
            "account_email": str(data.get("user_id") or ""),
            "base_url": preset["default_base_url"],
            "vision_model": st_row.get("vision_model") or preset["default_vision_model"],
            "reasoning_model": st_row.get("reasoning_model") or preset["default_reasoning_model"],
            "secret_json": json.dumps({"api_key": api_key}, ensure_ascii=False),
            "is_active": True,
            "status": "connected",
            "last_tested_at": now,
            "last_error": "",
            "created_at": now,
        }
    )
    cache.clear()
    sync_active_provider_to_runtime()
    db.log_provider_auth_event(
        provider="openrouter",
        event_type="oauth_callback_ok",
        status="success",
        detail=f"Đăng nhập OpenRouter OAuth thành công ({mask_secret(api_key)}), đã kích hoạt làm mặc định.",
        account_id=acct_id,
        client_ip=client_ip,
    )
    return sanitize_account(saved)


def complete_google_oauth(code: str, state: str, client_ip: str = "") -> dict:
    st_row = db.pop_oauth_state(state)
    if not st_row or st_row.get("provider") != "gemini":
        db.log_provider_auth_event(
            provider="gemini",
            event_type="oauth_callback_fail",
            status="failed",
            detail="Google OAuth state không hợp lệ hoặc đã hết hạn.",
            client_ip=client_ip,
        )
        raise ValueError("Phiên đăng nhập Google Gemini không hợp lệ hoặc đã hết hạn. Vui lòng thử lại.")

    try:
        extra = json.loads(st_row.get("extra_json") or "{}")
    except Exception:
        extra = {}
    client_id = str(extra.get("client_id") or settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
    client_secret = str(extra.get("client_secret") or settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()

    try:
        resp = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": st_row["redirect_uri"],
                "grant_type": "authorization_code",
                "code_verifier": st_row["code_verifier"],
            },
            timeout=25.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:220]}")
        token_data = resp.json()
        access_token = str(token_data.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("Google OAuth không trả về access_token.")
    except Exception as exc:
        db.log_provider_auth_event(
            provider="gemini",
            event_type="oauth_callback_fail",
            status="failed",
            detail=f"Đổi Google OAuth code thất bại: {exc}",
            client_ip=client_ip,
        )
        raise ValueError(f"Đăng nhập Google OAuth thất bại: {exc}")

    email = ""
    try:
        ui_resp = httpx.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10.0,
        )
        if ui_resp.status_code < 400:
            email = str(ui_resp.json().get("email") or "").strip()
    except Exception:
        pass

    expires_in = int(token_data.get("expires_in") or 3600)
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    secret_payload = {
        "access_token": access_token,
        "refresh_token": str(token_data.get("refresh_token") or ""),
        "expires_at": expires_at,
        "scope": str(token_data.get("scope") or ""),
        "client_id": client_id,
        "client_secret": client_secret,
    }

    preset = PROVIDER_PRESETS["gemini"]
    acct_id = f"acc_gemini_{uuid.uuid4().hex[:8]}"
    label = st_row.get("label") or (f"Gemini ({email})" if email else "Google Gemini OAuth")
    if email and "(OAuth)" in label:
        label = f"Gemini ({email})"
    now = datetime.now(timezone.utc).isoformat()
    saved = db.save_provider_account(
        {
            "account_id": acct_id,
            "provider": "gemini",
            "auth_type": "oauth",
            "label": label,
            "account_email": email,
            "base_url": "",
            "vision_model": st_row.get("vision_model") or preset["default_vision_model"],
            "reasoning_model": st_row.get("reasoning_model") or preset["default_reasoning_model"],
            "secret_json": json.dumps(secret_payload, ensure_ascii=False),
            "is_active": True,
            "status": "connected",
            "last_tested_at": now,
            "last_error": "",
            "created_at": now,
        }
    )
    cache.clear()
    sync_active_provider_to_runtime()
    db.log_provider_auth_event(
        provider="gemini",
        event_type="oauth_callback_ok",
        status="success",
        detail=f"Đăng nhập Google OAuth thành công ({email or mask_secret(access_token)}), đã kích hoạt làm mặc định.",
        account_id=acct_id,
        client_ip=client_ip,
    )
    return sanitize_account(saved)


# ==============================================================================
# v1.3.0 — Per-Request AI Quota ContextVar (Zero Global Mutation)
# ==============================================================================
@dataclass(frozen=True)
class AIProviderConfig:
    provider: str
    protocol: str  # "gemini" | "openai_compatible"
    auth_type: str = "api_key"  # "api_key" | "oauth"
    api_key: str = ""
    access_token: str = ""
    base_url: str = ""
    vision_model: str = ""
    reasoning_model: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict)
    is_user_override: bool = True

    @property
    def effective_secret(self) -> str:
        return (self.access_token or self.api_key or "").strip()

    @property
    def active_protocol_key(self) -> str:
        return "gemini" if self.protocol == "gemini" else "openai"


def _empty_ocr_usage() -> dict:
    return {
        "provider": "mock",
        "model": "mock",
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
    }


def _empty_grader_usage() -> dict:
    return {
        "provider": "rule",
        "model": "rule-based",
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
        "total_tokens": 0,
    }


@dataclass
class AIRequestContext:
    config: AIProviderConfig | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    ocr_usage: dict = field(default_factory=_empty_ocr_usage)
    grader_usage: dict = field(default_factory=_empty_grader_usage)

    def reset_ocr_usage(self) -> None:
        with self.lock:
            self.ocr_usage = _empty_ocr_usage()

    def reset_grader_usage(self) -> None:
        with self.lock:
            self.grader_usage = _empty_grader_usage()

    def record_ocr_usage(self, usage: dict | None) -> None:
        if not usage:
            return
        with self.lock:
            prov = str(usage.get("provider") or "")
            mod = str(usage.get("model") or "")
            if prov and prov not in ("mock", "cache"):
                self.ocr_usage["provider"] = prov
            elif self.ocr_usage["provider"] in ("", "mock") and prov:
                self.ocr_usage["provider"] = prov
            if mod and mod not in ("mock", "cache"):
                self.ocr_usage["model"] = mod
            elif self.ocr_usage["model"] in ("", "mock") and mod:
                self.ocr_usage["model"] = mod
            self.ocr_usage["input_tokens"] += int(usage.get("input_tokens", 0) or 0)
            self.ocr_usage["output_tokens"] += int(usage.get("output_tokens", 0) or 0)
            self.ocr_usage["thinking_tokens"] += int(usage.get("thinking_tokens", 0) or 0)
            self.ocr_usage["total_tokens"] += int(usage.get("total_tokens", 0) or 0)

    def record_grader_usage(self, usage: dict | None) -> None:
        if not usage:
            return
        with self.lock:
            prov = str(usage.get("provider") or "")
            mod = str(usage.get("model") or "")
            if prov and prov not in ("rule", "mock"):
                self.grader_usage["provider"] = prov
            elif self.grader_usage["provider"] in ("", "rule", "mock") and prov:
                self.grader_usage["provider"] = prov
            if mod and mod not in ("rule-based", "mock"):
                self.grader_usage["model"] = mod
            elif self.grader_usage["model"] in ("", "rule-based", "mock") and mod:
                self.grader_usage["model"] = mod
            self.grader_usage["input_tokens"] += int(usage.get("input_tokens", 0) or 0)
            self.grader_usage["output_tokens"] += int(usage.get("output_tokens", 0) or 0)
            self.grader_usage["thinking_tokens"] += int(usage.get("thinking_tokens", 0) or 0)
            self.grader_usage["total_tokens"] += int(usage.get("total_tokens", 0) or 0)

    def snapshot_ocr_usage(self) -> dict:
        with self.lock:
            return dict(self.ocr_usage)

    def snapshot_grader_usage(self) -> dict:
        with self.lock:
            return dict(self.grader_usage)


_AI_REQUEST_CTX: ContextVar[AIRequestContext | None] = ContextVar("edumark_ai_request_ctx", default=None)


def get_ai_request_context() -> AIRequestContext | None:
    return _AI_REQUEST_CTX.get()


def set_ai_request_context(ctx: AIRequestContext | None):
    return _AI_REQUEST_CTX.set(ctx)


def reset_ai_request_context(token) -> None:
    _AI_REQUEST_CTX.reset(token)


@contextmanager
def ai_request_scope(config: AIProviderConfig | None = None):
    ctx = AIRequestContext(config=config)
    token = _AI_REQUEST_CTX.set(ctx)
    try:
        yield ctx
    finally:
        _AI_REQUEST_CTX.reset(token)


def parse_user_ai_headers(headers) -> AIProviderConfig | None:
    """
    Đọc bộ header chuẩn X-User-AI-* cho chế độ quota AI cá nhân.
    - Nếu hoàn toàn không có header X-User-AI-* -> trả None (dùng cấu hình server mặc định).
    - Nếu có bất kỳ header nào -> xác thực nghiêm ngặt (CẤM tự động rơi về key server!).
    """
    def _h(name: str) -> str:
        val = headers.get(name) if hasattr(headers, "get") else None
        return str(val or "").strip()

    raw_provider = _h("x-user-ai-provider")
    raw_auth_type = _h("x-user-ai-auth-type")
    raw_key = _h("x-user-ai-key")
    raw_base_url = _h("x-user-ai-base-url")
    raw_v_model = _h("x-user-ai-vision-model")
    raw_r_model = _h("x-user-ai-reasoning-model")

    if not any((raw_provider, raw_auth_type, raw_key, raw_base_url, raw_v_model, raw_r_model)):
        return None

    for field_val in (raw_provider, raw_auth_type, raw_key, raw_base_url, raw_v_model, raw_r_model):
        if any(ch in field_val for ch in ("\r", "\n", "\x00")):
            raise ValueError("Header cấu hình AI cá nhân chứa ký tự điều khiển không hợp lệ.")

    prov = raw_provider.lower()
    if not prov:
        if raw_key.startswith("sk-or-"):
            prov = "openrouter"
        elif raw_key.startswith("sk-"):
            prov = "openai"
        elif raw_key.startswith("AIza") or raw_key.startswith("ya29."):
            prov = "gemini"
        elif raw_base_url:
            prov = "custom"
        else:
            raise ValueError("Thiếu X-User-AI-Provider cho cấu hình AI cá nhân.")

    if prov not in PROVIDER_PRESETS:
        raise ValueError(f"Provider AI cá nhân không được hỗ trợ: {prov}")

    preset = PROVIDER_PRESETS[prov]
    auth_type = "oauth" if raw_auth_type.lower() == "oauth" else "api_key"
    if prov != "custom" and not raw_key:
        raise ValueError(f"Thiếu khóa/token cá nhân (X-User-AI-Key) cho {preset['display_name']}.")

    if prov == "custom" and not raw_base_url:
        raise ValueError("Provider custom yêu cầu X-User-AI-Base-Url hợp lệ.")

    final_base_url = ""
    if preset["protocol"] == "openai_compatible" or raw_base_url:
        final_base_url = _validate_provider_base_url(raw_base_url or preset["default_base_url"], prov)

    v_model = raw_v_model or preset["default_vision_model"]
    r_model = raw_r_model or preset["default_reasoning_model"]
    extra_headers = dict(preset.get("extra_headers") or {})

    if preset["protocol"] == "gemini" and auth_type == "oauth":
        return AIProviderConfig(
            provider=prov,
            protocol="gemini",
            auth_type="oauth",
            api_key="",
            access_token=raw_key,
            base_url=final_base_url,
            vision_model=v_model,
            reasoning_model=r_model,
            extra_headers=extra_headers,
            is_user_override=True,
        )

    return AIProviderConfig(
        provider=prov,
        protocol=preset["protocol"],
        auth_type=auth_type,
        api_key=raw_key or ("local-no-key" if prov == "custom" else ""),
        access_token="",
        base_url=final_base_url,
        vision_model=v_model,
        reasoning_model=r_model,
        extra_headers=extra_headers,
        is_user_override=True,
    )


# ==============================================================================
# v1.3.0 — Stateless Dual-Secret Mobile OAuth, Test & Refresh (ZERO SQLite)
# ==============================================================================
_STATELESS_OAUTH_LOCK = threading.Lock()
_STATELESS_OAUTH_STATES: dict[str, dict] = {}
_STATELESS_OAUTH_CLAIMS: dict[str, dict] = {}
_STATELESS_STATE_TTL_SECONDS = 600.0  # 10 phút
_STATELESS_CLAIM_TTL_SECONDS = 180.0  # 3 phút cho iPhone WebClip
_STATELESS_MAX_ENTRIES = 500
_STATELESS_MAX_CLAIM_FAILS = 5

_MOBILE_AUTH_RL_LOCK = threading.Lock()
_MOBILE_AUTH_RL: dict[str, deque[float]] = {}
_MOBILE_AUTH_RL_WINDOW_SECONDS = 60.0
_MOBILE_AUTH_RL_MAX_REQUESTS = 20


def clear_mobile_auth_rate_limits() -> None:
    with _MOBILE_AUTH_RL_LOCK:
        _MOBILE_AUTH_RL.clear()


def clear_stateless_oauth_stores() -> None:
    with _STATELESS_OAUTH_LOCK:
        _STATELESS_OAUTH_STATES.clear()
        _STATELESS_OAUTH_CLAIMS.clear()


def check_mobile_auth_rate_limit(client_ip: str, now_mono: float | None = None) -> bool:
    """Sliding-window rate limit 20 req/60s theo IP cho nhóm endpoint /api/v1/auth/mobile/*."""
    ip = (client_ip or "unknown").strip() or "unknown"
    now_ts = time.monotonic() if now_mono is None else now_mono
    cutoff = now_ts - _MOBILE_AUTH_RL_WINDOW_SECONDS
    with _MOBILE_AUTH_RL_LOCK:
        if len(_MOBILE_AUTH_RL) > 4096 and ip not in _MOBILE_AUTH_RL:
            stale = [k for k, dq in _MOBILE_AUTH_RL.items() if not dq or dq[-1] <= cutoff]
            for k in stale:
                _MOBILE_AUTH_RL.pop(k, None)
        dq = _MOBILE_AUTH_RL.get(ip)
        if dq is None:
            dq = deque()
            _MOBILE_AUTH_RL[ip] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= _MOBILE_AUTH_RL_MAX_REQUESTS:
            return False
        dq.append(now_ts)
        return True


def _purge_stateless_store_locked(store: dict[str, dict], now_mono: float) -> None:
    expired = [k for k, v in store.items() if float(v.get("expires_at", 0.0)) <= now_mono]
    for k in expired:
        store.pop(k, None)
    while len(store) >= _STATELESS_MAX_ENTRIES:
        oldest_key = min(store.keys(), key=lambda k: float(store[k].get("created_at", 0.0)))
        store.pop(oldest_key, None)


def _hash_claim_secret(secret_val: str) -> str:
    return hashlib.sha256((secret_val or "").encode("utf-8")).hexdigest()


def start_stateless_mobile_oauth(
    provider: str,
    base_origin: str,
    vision_model: str = "",
    reasoning_model: str = "",
) -> dict:
    """Khởi tạo luồng Mobile OAuth hoàn toàn stateless trên RAM (0 SQLite), trả về cặp dual-secret {flow_id, claim_secret}."""
    prov = (provider or "").strip().lower()
    if prov not in ("openrouter", "gemini"):
        raise ValueError(f"Provider '{prov}' không hỗ trợ đăng nhập OAuth trên Mobile.")

    preset = PROVIDER_PRESETS[prov]
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    flow_id = secrets.token_urlsafe(18)
    claim_secret = secrets.token_urlsafe(32)

    origin = (settings.PUBLIC_BASE_URL or base_origin or "").strip().rstrip("/")
    callback_path = f"{settings.API_V1_STR}/auth/providers/{prov}/callback"
    redirect_uri = f"{origin}{callback_path}"

    cid = ""
    csec = ""
    if prov == "openrouter":
        auth_url = "https://openrouter.ai/auth?" + urlencode(
            {
                "callback_url": f"{redirect_uri}?state={state}",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    else:
        cid = (settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
        csec = (settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()
        if not cid or not csec:
            raise ValueError(
                "Máy chủ chưa cấu hình GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET cho Google Gemini OAuth."
            )
        auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(
            {
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email https://www.googleapis.com/auth/generative-language.retriever",
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )

    now_mono = time.monotonic()
    with _STATELESS_OAUTH_LOCK:
        _purge_stateless_store_locked(_STATELESS_OAUTH_STATES, now_mono)
        _STATELESS_OAUTH_STATES[state] = {
            "state": state,
            "flow_id": flow_id,
            "claim_secret_hash": _hash_claim_secret(claim_secret),
            "provider": prov,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "vision_model": (vision_model or "").strip() or preset["default_vision_model"],
            "reasoning_model": (reasoning_model or "").strip() or preset["default_reasoning_model"],
            "client_id": cid,
            "client_secret": csec,
            "created_at": now_mono,
            "expires_at": now_mono + _STATELESS_STATE_TTL_SECONDS,
        }

    return {
        "provider": prov,
        "auth_url": auth_url,
        "flow_id": flow_id,
        "claim_secret": claim_secret,
        "expires_in": int(_STATELESS_STATE_TTL_SECONDS),
        "redirect_uri": redirect_uri,
    }


def has_stateless_oauth_state(state: str, provider: str = "") -> bool:
    st = (state or "").strip()
    if not st:
        return False
    now_mono = time.monotonic()
    with _STATELESS_OAUTH_LOCK:
        entry = _STATELESS_OAUTH_STATES.get(st)
        if not entry:
            return False
        if float(entry.get("expires_at", 0.0)) <= now_mono:
            _STATELESS_OAUTH_STATES.pop(st, None)
            return False
        if provider and entry.get("provider") != provider.lower():
            return False
        return True


def pop_stateless_oauth_state(state: str, provider: str = "") -> dict | None:
    st = (state or "").strip()
    if not st:
        return None
    now_mono = time.monotonic()
    with _STATELESS_OAUTH_LOCK:
        entry = _STATELESS_OAUTH_STATES.get(st)
        if not entry:
            return None
        if provider and entry.get("provider") != provider.lower():
            return None
        _STATELESS_OAUTH_STATES.pop(st, None)
        if float(entry.get("expires_at", 0.0)) <= now_mono:
            return None
        return entry


def complete_stateless_mobile_oauth(provider: str, code: str, state: str) -> tuple[str, str] | None:
    """
    Hoàn tất OAuth callback cho Mobile trên RAM (0 SQLite).
    Trả về (flow_id, provider) nếu state thuộc luồng mobile stateless; trả về None nếu miss (để fallback luồng desktop SQLite).
    """
    prov = (provider or "").strip().lower()
    st_entry = pop_stateless_oauth_state(state, provider=prov)
    if st_entry is None:
        return None

    preset = PROVIDER_PRESETS[prov]
    flow_id = str(st_entry["flow_id"])
    claim_secret_hash = str(st_entry["claim_secret_hash"])

    if prov == "openrouter":
        try:
            resp = httpx.post(
                "https://openrouter.ai/api/v1/auth/keys",
                json={
                    "code": code,
                    "code_verifier": st_entry["code_verifier"],
                    "code_challenge_method": "S256",
                },
                timeout=25.0,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:180]}")
            data = resp.json()
            api_key = str(data.get("key") or "").strip()
            if not api_key:
                raise RuntimeError("OpenRouter không trả về key.")
        except Exception as exc:
            raise ValueError(_redact_secret(f"Đăng nhập OpenRouter thất bại: {exc}")) from exc

        cred_payload = {
            "provider": "openrouter",
            "auth_type": "oauth",
            "api_key": api_key,
            "access_token": "",
            "refresh_token": "",
            "expires_at": "",
            "base_url": preset["default_base_url"],
            "vision_model": st_entry.get("vision_model") or preset["default_vision_model"],
            "reasoning_model": st_entry.get("reasoning_model") or preset["default_reasoning_model"],
            "label": f"OpenRouter ({mask_secret(api_key)})",
            "account_email": str(data.get("user_id") or ""),
        }
    else:
        cid = str(st_entry.get("client_id") or settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
        csec = str(st_entry.get("client_secret") or settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()
        try:
            resp = httpx.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": cid,
                    "client_secret": csec,
                    "redirect_uri": st_entry["redirect_uri"],
                    "grant_type": "authorization_code",
                    "code_verifier": st_entry["code_verifier"],
                },
                timeout=25.0,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:180]}")
            token_data = resp.json()
            access_token = str(token_data.get("access_token") or "").strip()
            if not access_token:
                raise RuntimeError("Google OAuth không trả về access_token.")
        except Exception as exc:
            raise ValueError(_redact_secret(f"Đăng nhập Google OAuth thất bại: {exc}", csec)) from exc

        email = ""
        try:
            ui_resp = httpx.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10.0,
            )
            if ui_resp.status_code < 400:
                email = str(ui_resp.json().get("email") or "").strip()
        except Exception:
            pass

        expires_in = int(token_data.get("expires_in") or 3600)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        cred_payload = {
            "provider": "gemini",
            "auth_type": "oauth",
            "api_key": "",
            "access_token": access_token,
            "refresh_token": str(token_data.get("refresh_token") or ""),
            "expires_at": expires_at,
            "base_url": "",
            "vision_model": st_entry.get("vision_model") or preset["default_vision_model"],
            "reasoning_model": st_entry.get("reasoning_model") or preset["default_reasoning_model"],
            "label": f"Gemini ({email})" if email else "Google Gemini (OAuth)",
            "account_email": email,
        }

    now_mono = time.monotonic()
    with _STATELESS_OAUTH_LOCK:
        _purge_stateless_store_locked(_STATELESS_OAUTH_CLAIMS, now_mono)
        _STATELESS_OAUTH_CLAIMS[flow_id] = {
            "flow_id": flow_id,
            "claim_secret_hash": claim_secret_hash,
            "failed_attempts": 0,
            "payload": cred_payload,
            "created_at": now_mono,
            "expires_at": now_mono + _STATELESS_CLAIM_TTL_SECONDS,
        }

    return flow_id, prov


def claim_stateless_mobile_oauth(flow_id: str, claim_secret: str) -> tuple[int, dict]:
    """
    Nhận credentials một lần duy nhất bằng cặp dual-secret {flow_id, claim_secret}.
    - Sai claim_secret -> 403 KHÔNG xóa slot (chỉ xóa sau 5 lần thử sai để chống brute-force).
    - Đúng claim_secret -> pop() ngay lập tức và trả 200.
    - Không tồn tại / đã nhận / hết hạn -> 404.
    """
    fid = (flow_id or "").strip()
    csec = (claim_secret or "").strip()
    now_mono = time.monotonic()
    with _STATELESS_OAUTH_LOCK:
        _purge_stateless_store_locked(_STATELESS_OAUTH_CLAIMS, now_mono)
        entry = _STATELESS_OAUTH_CLAIMS.get(fid)
        if not entry:
            return 404, {
                "error_code": "E002",
                "message": "Phiên nhận thông tin OAuth không tồn tại, đã được nhận hoặc đã hết hạn.",
            }
        provided_hash = _hash_claim_secret(csec)
        expected_hash = str(entry.get("claim_secret_hash") or "")
        if not csec or not hmac.compare_digest(provided_hash.encode("ascii"), expected_hash.encode("ascii")):
            fails = int(entry.get("failed_attempts", 0)) + 1
            entry["failed_attempts"] = fails
            if fails >= _STATELESS_MAX_CLAIM_FAILS:
                _STATELESS_OAUTH_CLAIMS.pop(fid, None)
            return 403, {
                "error_code": "E007",
                "message": "Mã bí mật xác nhận (claim_secret) không khớp.",
            }
        popped = _STATELESS_OAUTH_CLAIMS.pop(fid)
        return 200, dict(popped["payload"])


def test_stateless_mobile_provider(
    provider: str,
    auth_type: str = "api_key",
    api_key: str = "",
    access_token: str = "",
    base_url: str = "",
    vision_model: str = "",
    reasoning_model: str = "",
) -> dict:
    """Kiểm tra kết nối live tới provider cá nhân hoàn toàn stateless (SSRF-checked, 0 SQLite)."""
    prov = (provider or "custom").strip().lower()
    if prov not in PROVIDER_PRESETS:
        raise ValueError(f"Provider không được hỗ trợ: {prov}")
    preset = PROVIDER_PRESETS[prov]
    norm_auth = "oauth" if (auth_type or "").strip().lower() == "oauth" else "api_key"
    clean_key = (
        (access_token or api_key or "").strip()
        if (preset["protocol"] == "gemini" and norm_auth == "oauth")
        else (api_key or access_token or "").strip()
    )
    if prov != "custom" and not clean_key:
        raise ValueError(f"Thiếu khóa/token kiểm tra cho {preset['display_name']}.")

    final_base_url = ""
    if preset["protocol"] == "openai_compatible" or (base_url or "").strip():
        final_base_url = _validate_provider_base_url((base_url or "").strip() or preset["default_base_url"], prov)

    v_model = (vision_model or "").strip() or preset["default_vision_model"]
    r_model = (reasoning_model or "").strip() or preset["default_reasoning_model"]

    secret_obj = {"access_token": clean_key} if (preset["protocol"] == "gemini" and norm_auth == "oauth") else {"api_key": clean_key}
    fake_account = {
        "account_id": "",
        "provider": prov,
        "auth_type": norm_auth,
        "base_url": final_base_url,
        "vision_model": v_model,
        "reasoning_model": r_model,
        "secret_json": secret_obj,
    }
    t0 = time.perf_counter()
    ok, msg = _run_live_probe(fake_account)
    latency_ms = int(round((time.perf_counter() - t0) * 1000))
    safe_msg = _redact_secret(msg, clean_key)
    err_code = "E_CREDITS_402" if (not ok and _is_credits_402_error(safe_msg)) else ""
    if err_code == "E_CREDITS_402":
        safe_msg = _format_credits_402_hint(prov)
    return {
        "ok": ok,
        "provider": prov,
        "model": v_model if preset["protocol"] == "gemini" else r_model,
        "latency_ms": latency_ms,
        "error_code": err_code,
        "message": safe_msg,
    }


def refresh_stateless_google_oauth(refresh_token: str) -> dict:
    """Làm mới Google OAuth access_token trực tiếp bằng refresh_token của client (0 SQLite, 0 global mutation)."""
    rtok = (refresh_token or "").strip()
    if not rtok:
        raise ValueError("Thiếu refresh_token để làm mới phiên Google OAuth.")
    cid = (settings.GOOGLE_OAUTH_CLIENT_ID or "").strip()
    csec = (settings.GOOGLE_OAUTH_CLIENT_SECRET or "").strip()
    if not (cid and csec):
        raise ValueError("Máy chủ chưa cấu hình GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET.")

    try:
        resp = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": cid,
                "client_secret": csec,
                "refresh_token": rtok,
                "grant_type": "refresh_token",
            },
            timeout=20.0,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:180]}")
        payload = resp.json()
        new_access = str(payload.get("access_token") or "").strip()
        if not new_access:
            raise RuntimeError("Google OAuth không trả về access_token mới.")
    except Exception as exc:
        raise ValueError(_redact_secret(f"Không thể làm mới Google OAuth token: {exc}", csec)) from exc

    expires_in = int(payload.get("expires_in") or 3600)
    new_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    return {
        "provider": "gemini",
        "auth_type": "oauth",
        "access_token": new_access,
        "refresh_token": str(payload.get("refresh_token") or rtok),
        "expires_in": expires_in,
        "expires_at": new_expires_at,
    }
