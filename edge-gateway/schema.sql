-- EduMark AI v1.0.0 — Cloudflare D1 SQLite Schema (01-CONTRACTS.md §2)

CREATE TABLE IF NOT EXISTS security_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ip_check_mode TEXT NOT NULL DEFAULT 'blacklist',      -- 'off' | 'blacklist' | 'whitelist'
    device_limit_enabled INTEGER NOT NULL DEFAULT 1,      -- Mặc định bật trên App Gateway!
    global_max_devices INTEGER NOT NULL DEFAULT 10,
    require_access_key INTEGER NOT NULL DEFAULT 0,
    require_device_approval INTEGER NOT NULL DEFAULT 0,
    ai_provider TEXT NOT NULL DEFAULT 'gemini',           -- 'gemini' | 'openai' | 'openrouter'
    ai_api_key_override TEXT DEFAULT '',                  -- Cho phép Admin đổi API Key ngay từ trong App!
    vision_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    reasoning_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    apk_download_url TEXT DEFAULT 'https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI-Standalone.apk',
    expo_project_url TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ip_rules (
    rule_id TEXT PRIMARY KEY,
    ip_or_cidr TEXT NOT NULL,
    rule_type TEXT NOT NULL,                              -- 'allow' | 'block'
    label TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_hit_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ip_rules_active ON ip_rules(is_active, rule_type);

CREATE TABLE IF NOT EXISTS access_keys (
    key_id TEXT PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    owner_name TEXT NOT NULL,
    max_devices INTEGER NOT NULL DEFAULT 2,
    allowed_cidr TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_access_keys_code ON access_keys(code);

CREATE TABLE IF NOT EXISTS registered_devices (
    device_id TEXT PRIMARY KEY,
    access_key_id TEXT DEFAULT '',
    device_name TEXT NOT NULL DEFAULT 'Thiết bị di động',
    platform TEXT DEFAULT 'unknown',
    first_ip TEXT DEFAULT '',
    last_ip TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',                -- 'active' | 'blocked' | 'pending'
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_devices_status_key ON registered_devices(status, access_key_id);

CREATE TABLE IF NOT EXISTS access_audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip TEXT NOT NULL,
    device_id TEXT DEFAULT '',
    access_key_code TEXT DEFAULT '',
    path TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_access_audit_created ON access_audit_logs(created_at DESC, log_id DESC);

INSERT OR IGNORE INTO security_settings (
    id,
    ip_check_mode,
    device_limit_enabled,
    global_max_devices,
    require_access_key,
    require_device_approval,
    ai_provider,
    ai_api_key_override,
    vision_model,
    reasoning_model,
    apk_download_url,
    expo_project_url,
    updated_at
) VALUES (
    1,
    'blacklist',
    1,
    10,
    0,
    0,
    'gemini',
    '',
    'gemini-3-flash-preview',
    'gemini-3-flash-preview',
    'https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI-Standalone.apk',
    '',
    strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
);
