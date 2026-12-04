from __future__ import annotations

import os
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PROJECT_ROOT = os.path.dirname(_BACKEND_DIR)
_DATA_DIR = os.path.join(_BACKEND_DIR, "data")


class Settings(BaseSettings):
    PROJECT_NAME: str = "EduMark AI - Hệ thống Chấm bài Tự động Thông minh"
    VERSION: str = "1.3.2"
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
if settings.DB_PATH != ":memory:":
    os.makedirs(os.path.dirname(os.path.abspath(settings.DB_PATH)), exist_ok=True)
