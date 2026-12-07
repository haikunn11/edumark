from __future__ import annotations

import os
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PROJECT_ROOT = os.path.dirname(_BACKEND_DIR)
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")


class Settings(BaseSettings):
    PROJECT_NAME: str = "EduMark AI - Hệ thống Chấm bài Tự động Thông minh"
    VERSION: str = "1.4.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "local")

    # Security, Proxy & App Distribution (v0.9.0)
    ADMIN_API_TOKEN: str = os.getenv("ADMIN_API_TOKEN", "")
    CORS_ORIGINS: str = os.getenv("CORS_ORIGINS", "*")
    TRUST_PROXY_HEADERS: bool = os.getenv("TRUST_PROXY_HEADERS", "true").lower() in ("1", "true", "yes")
    PUBLIC_APK_DOWNLOAD_URL: str = os.getenv(
        "PUBLIC_APK_DOWNLOAD_URL",
        "https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI.apk",
    )
    DEFAULT_IP_CHECK_MODE: str = os.getenv("DEFAULT_IP_CHECK_MODE", "")
    DEFAULT_IP_WHITELIST: str = os.getenv("DEFAULT_IP_WHITELIST", "")
    DEFAULT_IP_BLACKLIST: str = os.getenv("DEFAULT_IP_BLACKLIST", "")
    DEFAULT_DEVICE_LIMIT_ENABLED: str = os.getenv("DEFAULT_DEVICE_LIMIT_ENABLED", "")
    DEFAULT_GLOBAL_MAX_DEVICES: str = os.getenv("DEFAULT_GLOBAL_MAX_DEVICES", "")
    DEFAULT_REQUIRE_ACCESS_KEY: str = os.getenv("DEFAULT_REQUIRE_ACCESS_KEY", "")
    DEFAULT_ACCESS_KEYS: str = os.getenv("DEFAULT_ACCESS_KEYS", "")

    # AI Model & Provider Auth Settings
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "openai")  # "openai" hoặc "gemini"
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    DEFAULT_OPENAI_MODEL: str = os.getenv("DEFAULT_OPENAI_MODEL", "gpt-4o-mini")
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    DEFAULT_VISION_MODEL: str = os.getenv("DEFAULT_VISION_MODEL", "gemini-3-flash-preview")
    DEFAULT_REASONING_MODEL: str = os.getenv("DEFAULT_REASONING_MODEL", "gemini-3-flash-preview")
    GOOGLE_OAUTH_CLIENT_ID: str = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET: str = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "")

    # Storage, Database & Cache Settings
    DATA_DIR: str = _DATA_DIR
    UPLOAD_DIR: str = os.path.join(_DATA_DIR, "uploads")
    DATABASE_URL: str = ""
    DB_SSL_MODE: str = ""
    DB_POOL_MIN: int = 1
    DB_POOL_MAX: int = 10
    DB_STATEMENT_TIMEOUT_MS: int = 15000
    DB_LOCK_TIMEOUT_MS: int = 5000
    DB_ENCRYPTION_KEY: str = Field(
        default="",
        validation_alias=AliasChoices("EDUMARK_DB_ENCRYPTION_KEY", "DB_ENCRYPTION_KEY"),
    )
    DB_ENCRYPTION_KEY_PREV: str = Field(
        default="",
        validation_alias=AliasChoices("EDUMARK_DB_ENCRYPTION_KEY_PREV", "DB_ENCRYPTION_KEY_PREV"),
    )
    REQUIRE_POSTGRES: bool = False
    ALLOW_SQLITE_IN_PROD: bool = False
    ALLOW_PLAINTEXT_SECRETS_IN_PROD: bool = False
    DB_PATH: str = Field(
        default=os.path.join(_DATA_DIR, "edumark.db"),
        validation_alias=AliasChoices("EDUMARK_DB_PATH", "DB_PATH"),
    )
    CACHE_TTL_SECONDS: int = 86400  # 24 giờ
    USE_REDIS: bool = False
    REDIS_URL: str = "redis://localhost:6379/0"

    @field_validator("DB_PATH", mode="after")
    @classmethod
    def _default_blank_db_path(cls, value: str) -> str:
        cleaned = str(value or "").strip()
        return cleaned or os.path.join(_DATA_DIR, "edumark.db")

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
if not settings.DATABASE_URL and settings.DB_PATH != ":memory:":
    os.makedirs(os.path.dirname(os.path.abspath(settings.DB_PATH)), exist_ok=True)
