from __future__ import annotations

import ipaddress
import os
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PROJECT_ROOT = os.path.dirname(_BACKEND_DIR)
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")


def parse_trusted_proxy_cidrs(raw: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    if not raw or not raw.strip():
        return []
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if token:
            networks.append(ipaddress.ip_network(token, strict=False))
    return networks


class Settings(BaseSettings):
    PROJECT_NAME: str = "EduMark AI - Hệ thống Chấm bài Tự động Thông minh"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "local")

    # Security, Auth & CORS
    AUTH_DISABLED_LOCAL: bool = os.getenv("AUTH_DISABLED_LOCAL", "false").lower() in ("1", "true", "yes")
    BOOTSTRAP_ADMIN_EMAIL: str = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "")
    BOOTSTRAP_ADMIN_PASSWORD: str = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
    TRUSTED_PROXY_CIDRS: str = os.getenv("TRUSTED_PROXY_CIDRS", "")
    SESSION_IDLE_MINUTES: int = int(os.getenv("SESSION_IDLE_MINUTES", "720"))
    SESSION_ABSOLUTE_DAYS: int = int(os.getenv("SESSION_ABSOLUTE_DAYS", "7"))
    SESSION_COOKIE_NAME: str = "edumark_session"
    COOKIE_SECURE: bool | None = None
    PUBLIC_APP_URL: str = os.getenv("PUBLIC_APP_URL", "")
    ADMIN_API_TOKEN: str = os.getenv("ADMIN_API_TOKEN", "")
    CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "*")

    # AI Model & Provider Auth Settings
    @field_validator("ENVIRONMENT")
    @classmethod
    def validate_environment(cls, v: str) -> str:
        val = (v or "").strip().lower()
        if val not in ("local", "staging", "production"):
            raise ValueError("ENVIRONMENT must be one of: local, staging, production")
        return val

    @field_validator("SESSION_IDLE_MINUTES")
    @classmethod
    def validate_idle_minutes(cls, v: int) -> int:
        if not (15 <= v <= 720):
            raise ValueError("SESSION_IDLE_MINUTES must be between 15 and 720")
        return v

    @field_validator("SESSION_ABSOLUTE_DAYS")
    @classmethod
    def validate_abs_days(cls, v: int) -> int:
        if not (1 <= v <= 14):
            raise ValueError("SESSION_ABSOLUTE_DAYS must be between 1 and 14")
        return v

    def validate_deployment_security(self) -> None:
        if self.ENVIRONMENT in ("staging", "production"):
            if self.AUTH_DISABLED_LOCAL:
                raise RuntimeError("AUTH_DISABLED_LOCAL=true is forbidden in staging/production")
            origins = [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]
            if not origins or "*" in origins:
                raise RuntimeError("Wildcard or empty CORS_ORIGINS is forbidden in staging/production")
        parse_trusted_proxy_cidrs(self.TRUSTED_PROXY_CIDRS)

    @property
    def trusted_proxy_networks(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        return parse_trusted_proxy_cidrs(self.TRUSTED_PROXY_CIDRS)

    @property
    def is_cookie_secure(self) -> bool:
        if self.COOKIE_SECURE is not None:
            return self.COOKIE_SECURE
        return self.ENVIRONMENT in ("staging", "production")

    # AI Model Settings
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "openai")  # "openai" hoặc "gemini"
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    DEFAULT_OPENAI_MODEL: str = os.getenv("DEFAULT_OPENAI_MODEL", "gpt-4o-mini")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    DEFAULT_VISION_MODEL: str = os.getenv("DEFAULT_VISION_MODEL", "gemini-3.1-flash-lite")
    DEFAULT_REASONING_MODEL: str = os.getenv("DEFAULT_REASONING_MODEL", "gemini-3-flash-preview")
    GOOGLE_OAUTH_CLIENT_ID: str = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET: str = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "")

    # Storage, Database & Cache Settings
    UPLOAD_DIR: str = os.path.join(_DATA_DIR, "uploads")
    DB_PATH: str = os.getenv("EDUMARK_DB_PATH", os.path.join(_DATA_DIR, "edumark.db"))
    CACHE_TTL_SECONDS: int = 86400  # 24 giờ
    USE_REDIS: bool = False
    REDIS_URL: str = "redis://localhost:6379/0"

    # Quality Gate thresholds
    BLUR_THRESHOLD: float = 80.0
    MIN_BRIGHTNESS: float = 60.0
    MAX_BRIGHTNESS: float = 248.0
    MIN_CONFIDENCE_AUTO_APPROVE: float = 0.90

    model_config = SettingsConfigDict(
        env_file=os.path.join(_PROJECT_ROOT, ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
os.makedirs(os.path.dirname(os.path.abspath(settings.DB_PATH)), exist_ok=True)
