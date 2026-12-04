/**
 * Edge Access Control Engine (01-CONTRACTS.md §3.1 & SPEC-P01 §2.3)
 * - Constant-time X-Admin-Token Anti-Lockout Bypass
 * - Sliding-window brute-force rate limit (15 failures / 60s / client_ip -> 429 E010 + 1 audit log)
 * - Edge IP Guard (off | blacklist | whitelist, hit_count tracking)
 * - 2-Tier Persistent Device Limit (global_max_devices + access_keys.max_devices)
 * - Bound Key enforcement + (created_at ASC, device_id ASC) deterministic eviction on quota shrink
 * - Device approval queue (`pending`) & SHA-256 `anon_<hex16>` fallback
 */

import { extractClientIp, matchIpOrCidr, validateIpOrCidr } from "./ip.ts";
import type {
  AccessAuditLog,
  AccessDecision,
  AccessKey,
  AiProviderName,
  DevicePlatform,
  DeviceStatus,
  Env,
  IpCheckMode,
  IpRule,
  IpRuleType,
  RegisteredDevice,
  SecuritySettings,
} from "./types.ts";
import { GatewayError } from "./types.ts";

const DEVICE_ID_RE = /^[A-Za-z0-9._-]{6,80}$/;
const RATE_LIMIT_WINDOW_MS = 60_000;
export const RATE_LIMIT_DEVICE_MAX_FAILURES = 10;
export const RATE_LIMIT_IP_MAX_FAILURES = 60;
const RATE_LIMIT_MAX_BUCKETS = 4096;
export const RATE_LIMIT_MESSAGE =
  "Quá nhiều lần thử mã không hợp lệ. Vui lòng thử lại sau 60 giây.";
export const UNCONFIGURED_ADMIN_TOKEN_MESSAGE =
  "Chưa cấu hình ADMIN_API_TOKEN trên Edge Gateway. Hãy đặt biến bí mật ADMIN_API_TOKEN trước khi mở khóa Quản trị.";

const DEFAULT_APK_URL =
  "https://github.com/haikunn11/edumark/releases/download/latest-apk/EduMarkAI-Standalone.apk";

const authFailuresByDevice = new Map<string, number[]>();
const authFailuresByIp = new Map<string, number[]>();
const rateLimitLoggedKeys = new Set<string>();
const initializedDbs = new WeakSet<object>();

export function clearRateLimitState(): void {
  authFailuresByDevice.clear();
  authFailuresByIp.clear();
  rateLimitLoggedKeys.clear();
}

export function nowIso(): string {
  return new Date().toISOString();
}

/**
 * Constant-time string comparison (prevents timing side-channels on X-Admin-Token).
 */
export function timingSafeEqualStr(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const bytesA = enc.encode(a);
  const bytesB = enc.encode(b);
  const maxLen = Math.max(bytesA.length, bytesB.length);
  let diff = bytesA.length ^ bytesB.length;
  for (let i = 0; i < maxLen; i++) {
    const ba = i < bytesA.length ? (bytesA[i] ?? 0) : 0;
    const bb = i < bytesB.length ? (bytesB[i] ?? 0) : 0;
    diff |= ba ^ bb;
  }
  return bytesA.length > 0 && bytesB.length > 0 && diff === 0;
}

export function isValidAdminToken(providedToken: string | null | undefined, env: Env): boolean {
  const expected = (env.ADMIN_API_TOKEN || "").trim();
  const provided = (providedToken || "").trim();
  if (!expected || !provided) return false;
  return timingSafeEqualStr(provided, expected);
}

export function maskSecret(raw: string | null | undefined): string {
  const s = (raw || "").trim();
  if (!s) return "";
  if (s.length <= 8) {
    return `${s.slice(0, 2)}...${s.slice(-2)}`;
  }
  return `${s.slice(0, 4)}...${s.slice(-4)}`;
}

export function sanitizeDeviceId(raw: string | null | undefined): string {
  const val = (raw || "").trim();
  if (!val || val.includes("..")) return "";
  return DEVICE_ID_RE.test(val) ? val : "";
}

export async function deriveDeviceId(
  rawDeviceId: string | null | undefined,
  clientIp: string,
  userAgent: string,
  fallbackAnon = true,
): Promise<string> {
  const clean = sanitizeDeviceId(rawDeviceId);
  if (clean) return clean;
  if (!fallbackAnon) return "";

  const payload = new TextEncoder().encode(`${clientIp}|${userAgent}`);
  const digestBuf = await crypto.subtle.digest("SHA-256", payload);
  const bytes = new Uint8Array(digestBuf);
  let hex = "";
  for (let i = 0; i < 8 && i < bytes.length; i++) {
    hex += (bytes[i] ?? 0).toString(16).padStart(2, "0");
  }
  return `anon_${hex}`;
}

export function cleanDeviceName(rawName: string | null | undefined): string {
  if (!rawName) return "";
  let decoded = rawName;
  try {
    decoded = decodeURIComponent(rawName);
  } catch {
    decoded = rawName;
  }
  return decoded.replace(/[\r\n\t]/g, " ").trim().slice(0, 80);
}

export function detectPlatform(
  rawPlatform: string | null | undefined,
  userAgent: string | null | undefined,
): DevicePlatform {
  const p = (rawPlatform || "").trim().toLowerCase();
  if (p === "ios" || p === "android" || p === "desktop") return p;
  const ua = (userAgent || "").toLowerCase();
  if (ua.includes("iphone") || ua.includes("ipad") || ua.includes("ipod") || ua.includes("ios")) {
    return "ios";
  }
  if (ua.includes("android")) return "android";
  if (
    ua.includes("windows") ||
    ua.includes("macintosh") ||
    ua.includes("mac os x") ||
    ua.includes("linux")
  ) {
    return "desktop";
  }
  return p === "unknown" ? "unknown" : "unknown";
}

export function isExpired(expiresAt: string | null | undefined): boolean {
  const exp = (expiresAt || "").trim();
  if (!exp) return false;
  const ts = Date.parse(exp);
  if (!Number.isNaN(ts)) {
    return ts < Date.now();
  }
  return exp < nowIso();
}

function pruneSlidingWindow(
  map: Map<string, number[]>,
  key: string,
  cutoff: number,
): number[] {
  const queue = map.get(key);
  if (!queue || queue.length === 0) {
    if (queue) map.delete(key);
    return [];
  }
  while (queue.length > 0 && (queue[0] ?? 0) <= cutoff) {
    queue.shift();
  }
  if (queue.length === 0) {
    map.delete(key);
    return [];
  }
  return queue;
}

function pushFailureBucket(
  map: Map<string, number[]>,
  key: string,
  cutoff: number,
  nowMs: number,
): number[] {
  let queue = map.get(key);
  if (!queue) {
    if (map.size >= RATE_LIMIT_MAX_BUCKETS) {
      const oldestKey = map.keys().next().value;
      if (oldestKey !== undefined) {
        map.delete(oldestKey);
        rateLimitLoggedKeys.delete(oldestKey);
      }
    }
    queue = [];
    map.set(key, queue);
  } else {
    while (queue.length > 0 && (queue[0] ?? 0) <= cutoff) {
      queue.shift();
    }
  }
  queue.push(nowMs);
  return queue;
}

function markRateLimitLoggedOnce(key: string): boolean {
  if (rateLimitLoggedKeys.has(key)) {
    return false;
  }
  if (rateLimitLoggedKeys.size >= RATE_LIMIT_MAX_BUCKETS) {
    const oldestKey = rateLimitLoggedKeys.values().next().value;
    if (oldestKey !== undefined) {
      rateLimitLoggedKeys.delete(oldestKey);
    }
  }
  rateLimitLoggedKeys.add(key);
  return true;
}

export function checkRateLimited(
  clientIp: string,
  deviceId?: string,
  nowMs = Date.now(),
): { limited: boolean; shouldLogOnce: boolean } {
  const devKey = `dev:${clientIp}|${(deviceId || "").trim() || "anon"}`;
  const ipKey = `ip:${clientIp}`;
  const cutoff = nowMs - RATE_LIMIT_WINDOW_MS;

  const ipQueue = pruneSlidingWindow(authFailuresByIp, ipKey, cutoff);
  if (ipQueue.length < RATE_LIMIT_IP_MAX_FAILURES) {
    rateLimitLoggedKeys.delete(ipKey);
  }

  const devQueue = pruneSlidingWindow(authFailuresByDevice, devKey, cutoff);
  if (devQueue.length < RATE_LIMIT_DEVICE_MAX_FAILURES) {
    rateLimitLoggedKeys.delete(devKey);
  }

  if (ipQueue.length >= RATE_LIMIT_IP_MAX_FAILURES) {
    return { limited: true, shouldLogOnce: markRateLimitLoggedOnce(ipKey) };
  }

  if (devQueue.length >= RATE_LIMIT_DEVICE_MAX_FAILURES) {
    return { limited: true, shouldLogOnce: markRateLimitLoggedOnce(devKey) };
  }

  return { limited: false, shouldLogOnce: false };
}

export const isRateLimited = checkRateLimited;

export function recordAuthFailure(
  clientIp: string,
  deviceId?: string,
  nowMs = Date.now(),
): { limited: boolean; shouldLogOnce: boolean } {
  const devKey = `dev:${clientIp}|${(deviceId || "").trim() || "anon"}`;
  const ipKey = `ip:${clientIp}`;
  const cutoff = nowMs - RATE_LIMIT_WINDOW_MS;

  const devQueue = pushFailureBucket(authFailuresByDevice, devKey, cutoff, nowMs);
  const ipQueue = pushFailureBucket(authFailuresByIp, ipKey, cutoff, nowMs);

  if (ipQueue.length >= RATE_LIMIT_IP_MAX_FAILURES) {
    return { limited: true, shouldLogOnce: markRateLimitLoggedOnce(ipKey) };
  }
  rateLimitLoggedKeys.delete(ipKey);

  if (devQueue.length >= RATE_LIMIT_DEVICE_MAX_FAILURES) {
    return { limited: true, shouldLogOnce: markRateLimitLoggedOnce(devKey) };
  }
  rateLimitLoggedKeys.delete(devKey);

  return { limited: false, shouldLogOnce: false };
}

/**
 * Verify `X-Admin-Token` in constant time with 2-tier brute-force rate limiting.
 * Rejects with `503 E008` immediately (without recording an auth failure) if `ADMIN_API_TOKEN` is unset.
 */
export async function verifyAdminToken(req: Request, env: Env): Promise<string> {
  await ensureDbInitialized(env);
  const expected = (env.ADMIN_API_TOKEN || "").trim();
  if (!expected) {
    throw new GatewayError(503, "E008", UNCONFIGURED_ADMIN_TOKEN_MESSAGE);
  }

  const clientIp = extractClientIp(req);
  const deviceId = sanitizeDeviceId(req.headers.get("x-device-id")) || "anon";
  const url = new URL(req.url);
  const provided = (req.headers.get("x-admin-token") || "").trim();

  if (provided && timingSafeEqualStr(provided, expected)) {
    return clientIp;
  }

  const preCheck = checkRateLimited(clientIp, deviceId);
  if (preCheck.limited) {
    if (preCheck.shouldLogOnce) {
      await logAccessAudit(env, {
        clientIp,
        deviceId: deviceId === "anon" ? "" : deviceId,
        path: url.pathname,
        action: "rate_limited",
        reason: RATE_LIMIT_MESSAGE,
      });
    }
    throw new GatewayError(429, "E010", RATE_LIMIT_MESSAGE);
  }

  if (provided) {
    const fail = recordAuthFailure(clientIp, deviceId);
    if (fail.limited) {
      if (fail.shouldLogOnce) {
        await logAccessAudit(env, {
          clientIp,
          deviceId: deviceId === "anon" ? "" : deviceId,
          path: url.pathname,
          action: "rate_limited",
          reason: RATE_LIMIT_MESSAGE,
        });
      }
      throw new GatewayError(429, "E010", RATE_LIMIT_MESSAGE);
    }
  }

  throw new GatewayError(403, "E007", "Sai hoặc thiếu mã quản trị X-Admin-Token.");
}

export function randomHex(byteCount = 6): string {
  const arr = new Uint8Array(byteCount);
  crypto.getRandomValues(arr);
  let out = "";
  for (const b of arr) {
    out += b.toString(16).padStart(2, "0");
  }
  return out;
}

// ============================================================================
// D1 Schema Auto-Bootstrap & Data Mappers
// ============================================================================

const BOOTSTRAP_STATEMENTS = [
  `CREATE TABLE IF NOT EXISTS security_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ip_check_mode TEXT NOT NULL DEFAULT 'blacklist',
    device_limit_enabled INTEGER NOT NULL DEFAULT 1,
    global_max_devices INTEGER NOT NULL DEFAULT 10,
    require_access_key INTEGER NOT NULL DEFAULT 0,
    require_device_approval INTEGER NOT NULL DEFAULT 0,
    ai_provider TEXT NOT NULL DEFAULT 'gemini',
    ai_api_key_override TEXT DEFAULT '',
    vision_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    reasoning_model TEXT NOT NULL DEFAULT 'gemini-3-flash-preview',
    apk_download_url TEXT DEFAULT '${DEFAULT_APK_URL}',
    expo_project_url TEXT DEFAULT '',
    updated_at TEXT NOT NULL
  )`,
  `CREATE TABLE IF NOT EXISTS ip_rules (
    rule_id TEXT PRIMARY KEY,
    ip_or_cidr TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    label TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT DEFAULT '',
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_hit_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
  )`,
  `CREATE INDEX IF NOT EXISTS idx_ip_rules_active ON ip_rules(is_active, rule_type)`,
  `CREATE TABLE IF NOT EXISTS access_keys (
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
  )`,
  `CREATE INDEX IF NOT EXISTS idx_access_keys_code ON access_keys(code)`,
  `CREATE TABLE IF NOT EXISTS registered_devices (
    device_id TEXT PRIMARY KEY,
    access_key_id TEXT DEFAULT '',
    device_name TEXT NOT NULL DEFAULT 'Thiết bị di động',
    platform TEXT DEFAULT 'unknown',
    first_ip TEXT DEFAULT '',
    last_ip TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    request_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
  )`,
  `CREATE INDEX IF NOT EXISTS idx_devices_status_key ON registered_devices(status, access_key_id)`,
  `CREATE TABLE IF NOT EXISTS access_audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_ip TEXT NOT NULL,
    device_id TEXT DEFAULT '',
    access_key_code TEXT DEFAULT '',
    path TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
  )`,
  `CREATE INDEX IF NOT EXISTS idx_access_audit_created ON access_audit_logs(created_at DESC, log_id DESC)`,
];

async function seedDefaultSecuritySettings(env: Env): Promise<void> {
  const rawMode = (env.DEFAULT_IP_CHECK_MODE || "blacklist").trim().toLowerCase();
  const initMode: IpCheckMode =
    rawMode === "off" || rawMode === "whitelist" || rawMode === "blacklist"
      ? rawMode
      : "blacklist";
  const ts = nowIso();
  await env.DB.prepare(
    `INSERT OR IGNORE INTO security_settings (
      id, ip_check_mode, device_limit_enabled, global_max_devices,
      require_access_key, require_device_approval, ai_provider,
      ai_api_key_override, vision_model, reasoning_model,
      apk_download_url, expo_project_url, updated_at
    ) VALUES (1, ?, 1, 10, 0, 0, 'gemini', '', 'gemini-3-flash-preview', 'gemini-3-flash-preview', ?, '', ?)`,
  )
    .bind(initMode, DEFAULT_APK_URL, ts)
    .run();

  // Optional seed of DEFAULT_ACCESS_KEYS ("CODE:Owner:3;CODE2:2" or "CODE1,CODE2")
  const rawKeys = (env.DEFAULT_ACCESS_KEYS || "").trim();
  if (rawKeys) {
    const entries = rawKeys
      .split(/[;,]/)
      .map((s) => s.trim())
      .filter(Boolean);
    for (const entry of entries) {
      const parts = entry.split(":").map((p) => p.trim());
      const code = (parts[0] || "").toUpperCase();
      if (!code) continue;
      let ownerName = "Giáo viên";
      let maxDevs = 2;
      if (parts.length >= 3) {
        ownerName = parts[1] || "Giáo viên";
        maxDevs = Math.max(1, Number.parseInt(parts[2] || "2", 10) || 2);
      } else if (parts.length === 2) {
        const maybeNum = Number.parseInt(parts[1] || "", 10);
        if (!Number.isNaN(maybeNum) && String(maybeNum) === parts[1]) {
          maxDevs = Math.max(1, maybeNum);
        } else if (parts[1]) {
          ownerName = parts[1];
        }
      }
      await env.DB.prepare(
        `INSERT OR IGNORE INTO access_keys
         (key_id, code, owner_name, max_devices, allowed_cidr, is_active, expires_at, note, created_at, updated_at)
         VALUES (?, ?, ?, ?, '', 1, '', 'Seeded from DEFAULT_ACCESS_KEYS', ?, ?)`,
      )
        .bind(`ak_${randomHex(4)}`, code, ownerName, maxDevs, ts, ts)
        .run();
    }
  }
}

export async function ensureDbInitialized(env: Env): Promise<void> {
  const dbRef = env.DB as unknown as object;
  if (!initializedDbs.has(dbRef)) {
    for (const ddl of BOOTSTRAP_STATEMENTS) {
      await env.DB.prepare(ddl).run();
    }
    const existing = await env.DB.prepare("SELECT 1 FROM security_settings WHERE id = 1").first();
    if (!existing) {
      await seedDefaultSecuritySettings(env);
    }
    initializedDbs.add(dbRef);
  }
}

export function mapSecuritySettingsRow(row: Record<string, unknown>): SecuritySettings {
  const modeRaw = String(row.ip_check_mode || "blacklist").toLowerCase();
  const ip_check_mode: IpCheckMode =
    modeRaw === "off" || modeRaw === "whitelist" ? modeRaw : "blacklist";
  const provRaw = String(row.ai_provider || "gemini").toLowerCase();
  const ai_provider: AiProviderName =
    provRaw === "openai" || provRaw === "openrouter" ? provRaw : "gemini";

  return {
    id: 1,
    ip_check_mode,
    device_limit_enabled: Boolean(Number(row.device_limit_enabled ?? 1)),
    global_max_devices: Math.max(1, Number(row.global_max_devices ?? 10) || 10),
    require_access_key: Boolean(Number(row.require_access_key ?? 0)),
    require_device_approval: Boolean(Number(row.require_device_approval ?? 0)),
    ai_provider,
    ai_api_key_override: String(row.ai_api_key_override ?? ""),
    vision_model: String(row.vision_model || "gemini-3-flash-preview"),
    reasoning_model: String(row.reasoning_model || "gemini-3-flash-preview"),
    apk_download_url: String(row.apk_download_url ?? DEFAULT_APK_URL),
    expo_project_url: String(row.expo_project_url ?? ""),
    updated_at: String(row.updated_at || nowIso()),
  };
}

export function mapIpRuleRow(row: Record<string, unknown>): IpRule {
  const rt = String(row.rule_type || "block").toLowerCase();
  const rule_type: IpRuleType = rt === "allow" ? "allow" : "block";
  return {
    rule_id: String(row.rule_id || ""),
    ip_or_cidr: String(row.ip_or_cidr || ""),
    rule_type,
    label: String(row.label ?? ""),
    is_active: Boolean(Number(row.is_active ?? 1)),
    expires_at: String(row.expires_at ?? ""),
    hit_count: Number(row.hit_count ?? 0) || 0,
    last_hit_at: String(row.last_hit_at ?? ""),
    created_at: String(row.created_at || ""),
    updated_at: String(row.updated_at || ""),
  };
}

export function mapAccessKeyRow(row: Record<string, unknown>): AccessKey {
  const out: AccessKey = {
    key_id: String(row.key_id || ""),
    code: String(row.code || ""),
    owner_name: String(row.owner_name || ""),
    max_devices: Math.max(1, Number(row.max_devices ?? 2) || 2),
    allowed_cidr: String(row.allowed_cidr ?? ""),
    is_active: Boolean(Number(row.is_active ?? 1)),
    expires_at: String(row.expires_at ?? ""),
    note: String(row.note ?? ""),
    created_at: String(row.created_at || ""),
    updated_at: String(row.updated_at || ""),
  };
  if (row.active_device_count !== undefined) {
    out.active_device_count = Number(row.active_device_count) || 0;
  }
  return out;
}

export function mapDeviceRow(row: Record<string, unknown>): RegisteredDevice {
  const stRaw = String(row.status || "active").toLowerCase();
  const status: DeviceStatus =
    stRaw === "blocked" || stRaw === "pending" ? stRaw : "active";
  const pfRaw = String(row.platform || "unknown").toLowerCase();
  const platform: DevicePlatform =
    pfRaw === "ios" || pfRaw === "android" || pfRaw === "desktop" ? pfRaw : "unknown";

  const out: RegisteredDevice = {
    device_id: String(row.device_id || ""),
    access_key_id: String(row.access_key_id ?? ""),
    device_name: String(row.device_name || "Thiết bị di động"),
    platform,
    first_ip: String(row.first_ip ?? ""),
    last_ip: String(row.last_ip ?? ""),
    status,
    request_count: Number(row.request_count ?? 0) || 0,
    created_at: String(row.created_at || ""),
    last_seen_at: String(row.last_seen_at || ""),
  };
  if (row.access_key_code !== undefined) {
    out.access_key_code = String(row.access_key_code ?? "");
  }
  return out;
}

export function mapAuditLogRow(row: Record<string, unknown>): AccessAuditLog {
  return {
    log_id: Number(row.log_id ?? 0),
    client_ip: String(row.client_ip || ""),
    device_id: String(row.device_id ?? ""),
    access_key_code: String(row.access_key_code ?? ""),
    path: String(row.path || "/"),
    action: String(row.action || ""),
    reason: String(row.reason ?? ""),
    created_at: String(row.created_at || ""),
  };
}

export async function getRawSecuritySettings(env: Env): Promise<SecuritySettings> {
  await ensureDbInitialized(env);
  let row = await env.DB.prepare("SELECT * FROM security_settings WHERE id = 1").first();
  if (!row) {
    await seedDefaultSecuritySettings(env);
    row = await env.DB.prepare("SELECT * FROM security_settings WHERE id = 1").first();
  }
  if (!row) {
    throw new GatewayError(500, "E008", "Không thể tải cấu hình bảo mật D1.");
  }
  return mapSecuritySettingsRow(row);
}

export async function logAccessAudit(
  env: Env,
  params: {
    clientIp: string;
    deviceId?: string;
    accessKeyCode?: string;
    path: string;
    action: string;
    reason?: string;
  },
): Promise<void> {
  const ts = nowIso();
  await env.DB.prepare(
    `INSERT INTO access_audit_logs (client_ip, device_id, access_key_code, path, action, reason, created_at)
     VALUES (?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(
      params.clientIp,
      params.deviceId || "",
      params.accessKeyCode || "",
      params.path || "/",
      params.action,
      params.reason || "",
      ts,
    )
    .run();

  // Keep audit log table bounded (max 1000 newest entries) via O(1) PK index seek to protect $0 D1 quota
  await env.DB.prepare(
    `DELETE FROM access_audit_logs
     WHERE log_id <= (SELECT COALESCE(MAX(log_id), 0) - 1000 FROM access_audit_logs)`,
  ).run();
}

async function countActiveDevices(env: Env, accessKeyId: string | null): Promise<number> {
  if (accessKeyId !== null) {
    const r = await env.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM registered_devices WHERE status = 'active' AND access_key_id = ?",
    )
      .bind(accessKeyId)
      .first<{ cnt: number }>();
    return Number(r?.cnt ?? 0);
  }
  const r = await env.DB.prepare(
    "SELECT COUNT(*) AS cnt FROM registered_devices WHERE status = 'active'",
  ).first<{ cnt: number }>();
  return Number(r?.cnt ?? 0);
}

async function listActiveDevicesOrdered(
  env: Env,
  accessKeyId: string | null,
): Promise<RegisteredDevice[]> {
  const res =
    accessKeyId !== null
      ? await env.DB.prepare(
          `SELECT * FROM registered_devices
           WHERE status = 'active' AND access_key_id = ?
           ORDER BY created_at ASC, device_id ASC`,
        )
          .bind(accessKeyId)
          .all()
      : await env.DB.prepare(
          `SELECT * FROM registered_devices
           WHERE status = 'active'
           ORDER BY created_at ASC, device_id ASC`,
        ).all();
  return (res.results || []).map(mapDeviceRow);
}

async function getDeviceById(env: Env, deviceId: string): Promise<RegisteredDevice | null> {
  if (!deviceId) return null;
  const row = await env.DB.prepare("SELECT * FROM registered_devices WHERE device_id = ?")
    .bind(deviceId)
    .first();
  return row ? mapDeviceRow(row) : null;
}

async function getAccessKeyByCode(env: Env, code: string): Promise<AccessKey | null> {
  if (!code) return null;
  const row = await env.DB.prepare("SELECT * FROM access_keys WHERE code = ?")
    .bind(code.trim().toUpperCase())
    .first();
  return row ? mapAccessKeyRow(row) : null;
}

async function getAccessKeyById(env: Env, keyId: string): Promise<AccessKey | null> {
  if (!keyId) return null;
  const row = await env.DB.prepare("SELECT * FROM access_keys WHERE key_id = ?")
    .bind(keyId)
    .first();
  return row ? mapAccessKeyRow(row) : null;
}

async function upsertDeviceRegistration(
  env: Env,
  dev: {
    device_id: string;
    access_key_id: string;
    device_name: string;
    platform: DevicePlatform;
    first_ip: string;
    last_ip: string;
    status: DeviceStatus;
    request_count: number;
    created_at?: string;
  },
): Promise<void> {
  const ts = nowIso();
  const createdAt = dev.created_at || ts;
  await env.DB.prepare(
    `INSERT INTO registered_devices (
      device_id, access_key_id, device_name, platform,
      first_ip, last_ip, status, request_count, created_at, last_seen_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(device_id) DO UPDATE SET
      access_key_id = excluded.access_key_id,
      device_name = excluded.device_name,
      platform = excluded.platform,
      first_ip = CASE WHEN registered_devices.first_ip = '' THEN excluded.first_ip ELSE registered_devices.first_ip END,
      last_ip = excluded.last_ip,
      status = excluded.status,
      request_count = excluded.request_count,
      last_seen_at = excluded.last_seen_at`,
  )
    .bind(
      dev.device_id,
      dev.access_key_id,
      dev.device_name,
      dev.platform,
      dev.first_ip,
      dev.last_ip,
      dev.status,
      dev.request_count,
      createdAt,
      ts,
    )
    .run();
}

async function touchDeviceActivity(
  env: Env,
  existing: RegisteredDevice,
  clientIp: string,
  deviceName: string,
  platform: DevicePlatform,
): Promise<void> {
  const ts = nowIso();
  const nextName = deviceName || existing.device_name || "Thiết bị di động";
  const nextPlatform = platform !== "unknown" ? platform : existing.platform;
  const firstIp = existing.first_ip || clientIp;
  await env.DB.prepare(
    `UPDATE registered_devices
     SET device_name = ?, platform = ?, first_ip = ?, last_ip = ?,
         request_count = request_count + 1, last_seen_at = ?
     WHERE device_id = ?`,
  )
    .bind(nextName, nextPlatform, firstIp, clientIp, ts, existing.device_id)
    .run();
}

async function incrementIpRuleHit(env: Env, ruleId: string): Promise<void> {
  const ts = nowIso();
  await env.DB.prepare(
    "UPDATE ip_rules SET hit_count = hit_count + 1, last_hit_at = ? WHERE rule_id = ?",
  )
    .bind(ts, ruleId)
    .run();
}

export interface EvaluateAccessOptions {
  deviceId?: string;
  deviceName?: string;
  platform?: string;
  accessKey?: string;
  registerIfAllowed?: boolean;
  logAudit?: boolean;
  strictUnknownKey?: boolean;
  path?: string;
}

function buildDecision(
  sec: SecuritySettings,
  fields: Omit<
    AccessDecision,
    | "ip_check_mode"
    | "device_limit_enabled"
    | "require_access_key"
    | "apk_download_url"
    | "expo_project_url"
    | "_sec"
  >,
): AccessDecision {
  return {
    allowed: fields.allowed,
    ip_allowed: fields.ip_allowed,
    device_allowed: fields.device_allowed,
    client_ip: fields.client_ip,
    ip_check_mode: sec.ip_check_mode,
    device_id: fields.device_id,
    device_status: fields.device_status,
    active_devices: fields.active_devices,
    max_devices: fields.max_devices,
    device_limit_enabled: sec.device_limit_enabled,
    require_access_key: sec.require_access_key,
    access_key_valid: fields.access_key_valid,
    apk_download_url: sec.apk_download_url,
    expo_project_url: sec.expo_project_url,
    error_code: fields.error_code,
    message: fields.message,
    http_status: fields.http_status,
    _sec: sec,
  };
}

/**
 * Deterministic Access Evaluation (01-CONTRACTS.md §3.1):
 * Order: Admin Bypass -> Brute-Force Rate-Limit -> Edge IP Guard -> 2-Tier Device & Bound Key Limit
 */
export async function evaluateAccess(
  req: Request,
  env: Env,
  opts: EvaluateAccessOptions = {},
): Promise<AccessDecision> {
  const sec = await getRawSecuritySettings(env);
  const url = new URL(req.url);
  const reqPath = opts.path || url.pathname || "/";
  const registerIfAllowed = opts.registerIfAllowed ?? true;
  const logAudit = opts.logAudit ?? false;
  const strictUnknownKey = opts.strictUnknownKey ?? false;

  const clientIp = extractClientIp(req);
  const userAgent = (req.headers.get("user-agent") || "").trim();
  const rawDeviceId = opts.deviceId ?? req.headers.get("x-device-id") ?? "";
  const rawDeviceName = opts.deviceName ?? req.headers.get("x-device-name") ?? "";
  const rawPlatform = opts.platform ?? req.headers.get("x-device-platform") ?? "";
  const rawAccessKey = opts.accessKey ?? req.headers.get("x-access-key") ?? "";
  const rawAdminToken = (req.headers.get("x-admin-token") || "").trim();

  const normKeyCode = rawAccessKey.trim().toUpperCase();
  const normName = cleanDeviceName(rawDeviceName);
  const normPlatform = detectPlatform(rawPlatform, userAgent);

  const needAnonFallback = Boolean(
    sec.device_limit_enabled || sec.require_access_key || normKeyCode,
  );
  let normDeviceId = await deriveDeviceId(rawDeviceId, clientIp, userAgent, needAnonFallback);

  const globalActive = await countActiveDevices(env, null);

  const finish = async (decision: AccessDecision, action: string): Promise<AccessDecision> => {
    if (logAudit) {
      await logAccessAudit(env, {
        clientIp,
        deviceId: decision.device_id,
        accessKeyCode: normKeyCode,
        path: reqPath,
        action,
        reason: decision.message,
      });
    }
    return decision;
  };

  const makeRateLimitedResponse = async (shouldLogOnce: boolean): Promise<AccessDecision> => {
    if (shouldLogOnce) {
      await logAccessAudit(env, {
        clientIp,
        deviceId: normDeviceId,
        accessKeyCode: normKeyCode,
        path: reqPath,
        action: "rate_limited",
        reason: RATE_LIMIT_MESSAGE,
      });
    }
    return buildDecision(sec, {
      allowed: false,
      ip_allowed: true,
      device_allowed: false,
      client_ip: clientIp,
      device_id: normDeviceId,
      device_status: "unregistered",
      active_devices: globalActive,
      max_devices: sec.global_max_devices,
      access_key_valid: false,
      error_code: "E010",
      message: RATE_LIMIT_MESSAGE,
      http_status: 429,
    });
  };

  let authFailureRecorded = false;
  const rlDeviceId = normDeviceId || sanitizeDeviceId(rawDeviceId) || "anon";
  const noteAuthFailureAndCheck = async (): Promise<AccessDecision | null> => {
    if (!registerIfAllowed) {
      return null;
    }
    const res = authFailureRecorded
      ? checkRateLimited(clientIp, rlDeviceId)
      : ((authFailureRecorded = true), recordAuthFailure(clientIp, rlDeviceId));
    if (res.limited) {
      return makeRateLimitedResponse(res.shouldLogOnce);
    }
    return null;
  };

  // 1. Constant-Time Admin Anti-Lockout Bypass (Invariant B4)
  const adminBypass = isValidAdminToken(rawAdminToken, env);
  if (adminBypass) {
    return finish(
      buildDecision(sec, {
        allowed: true,
        ip_allowed: true,
        device_allowed: true,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "bypass",
        active_devices: globalActive,
        max_devices: sec.global_max_devices,
        access_key_valid: true,
        error_code: "",
        message: "Miễn trừ kiểm tra cho Quản trị viên (Admin Bypass).",
        http_status: 200,
      }),
      "allowed",
    );
  }

  // 1b. 2-Tier Sliding-Window Rate Limit Check
  const preLimit = checkRateLimited(clientIp, rlDeviceId);
  if (preLimit.limited) {
    return makeRateLimitedResponse(preLimit.shouldLogOnce);
  }

  if (rawAdminToken && !adminBypass && Boolean((env.ADMIN_API_TOKEN || "").trim())) {
    const rlHit = await noteAuthFailureAndCheck();
    if (rlHit) return rlHit;
  }

  // 2. Edge IP Guard (`off` | `blacklist` | `whitelist`)
  if (sec.ip_check_mode !== "off") {
    const rulesRes = await env.DB.prepare(
      "SELECT * FROM ip_rules WHERE is_active = 1 ORDER BY created_at DESC",
    ).all();
    const activeRules = (rulesRes.results || [])
      .map(mapIpRuleRow)
      .filter((r) => r.is_active && !isExpired(r.expires_at));

    const matchedBlock = activeRules.find(
      (r) => r.rule_type === "block" && matchIpOrCidr(clientIp, r.ip_or_cidr),
    );
    if (matchedBlock) {
      await incrementIpRuleHit(env, matchedBlock.rule_id);
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: false,
          device_allowed: true,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "unregistered",
          active_devices: globalActive,
          max_devices: sec.global_max_devices,
          access_key_valid: !sec.require_access_key,
          error_code: "E009",
          message: `Địa chỉ IP ${clientIp} đã bị chặn bởi danh sách đen (Blacklist).`,
          http_status: 403,
        }),
        "ip_blocked",
      );
    }

    if (sec.ip_check_mode === "whitelist") {
      const matchedAllow = activeRules.find(
        (r) => r.rule_type === "allow" && matchIpOrCidr(clientIp, r.ip_or_cidr),
      );
      if (matchedAllow) {
        await incrementIpRuleHit(env, matchedAllow.rule_id);
      } else {
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: false,
            device_allowed: true,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: "unregistered",
            active_devices: globalActive,
            max_devices: sec.global_max_devices,
            access_key_valid: !sec.require_access_key,
            error_code: "E009",
            message: `Địa chỉ IP ${clientIp} không nằm trong danh sách cho phép (Whitelist).`,
            http_status: 403,
          }),
          "ip_blocked",
        );
      }
    }
  }

  // 3. Access Key Validation & 2-Tier Device Limit
  let keyRow: AccessKey | null = null;
  let keyValid = !sec.require_access_key;

  if (sec.require_access_key) {
    if (!normKeyCode) {
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: true,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "unregistered",
          active_devices: globalActive,
          max_devices: sec.global_max_devices,
          access_key_valid: false,
          error_code: "E010",
          message: "Hệ thống yêu cầu nhập Mã truy cập (Access Key) để sử dụng.",
          http_status: 403,
        }),
        "key_invalid",
      );
    }

    keyRow = await getAccessKeyByCode(env, normKeyCode);
    if (!keyRow || !keyRow.is_active || isExpired(keyRow.expires_at)) {
      const rlHit = await noteAuthFailureAndCheck();
      if (rlHit) return rlHit;
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: true,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "unregistered",
          active_devices: globalActive,
          max_devices: sec.global_max_devices,
          access_key_valid: false,
          error_code: "E010",
          message: "Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
          http_status: 403,
        }),
        "key_invalid",
      );
    }
    keyValid = true;
  } else if (normKeyCode) {
    keyRow = await getAccessKeyByCode(env, normKeyCode);
    if (keyRow) {
      if (!keyRow.is_active || isExpired(keyRow.expires_at)) {
        const rlHit = await noteAuthFailureAndCheck();
        if (rlHit) return rlHit;
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: true,
            device_allowed: false,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: "unregistered",
            active_devices: globalActive,
            max_devices: sec.global_max_devices,
            access_key_valid: false,
            error_code: "E010",
            message: "Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
            http_status: 403,
          }),
          "key_invalid",
        );
      }
      keyValid = true;
    } else {
      const rlHit = await noteAuthFailureAndCheck();
      if (rlHit) return rlHit;
      if (strictUnknownKey) {
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: true,
            device_allowed: false,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: "unregistered",
            active_devices: globalActive,
            max_devices: sec.global_max_devices,
            access_key_valid: false,
            error_code: "E010",
            message: "Mã truy cập không tồn tại, đã bị khóa hoặc đã hết hạn.",
            http_status: 403,
          }),
          "key_invalid",
        );
      }
      keyValid = false;
    }
  }

  // Optional per-key CIDR lock
  if (keyRow && keyRow.allowed_cidr.trim()) {
    if (!matchIpOrCidr(clientIp, keyRow.allowed_cidr)) {
      const keyActive = await countActiveDevices(env, keyRow.key_id);
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: false,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "unregistered",
          active_devices: keyActive,
          max_devices: keyRow.max_devices,
          access_key_valid: true,
          error_code: "E009",
          message: "Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
          http_status: 403,
        }),
        "ip_blocked",
      );
    }
  }

  // Branch when both device_limit_enabled and require_access_key are disabled and no valid key was passed:
  // Still enforce explicit device block & bound_key anti-strip check!
  if (!sec.device_limit_enabled && !sec.require_access_key && !keyRow) {
    let devStatus = "unregistered";
    if (normDeviceId) {
      const existingDev = await getDeviceById(env, normDeviceId);
      if (existingDev) {
        if (existingDev.status === "blocked") {
          return finish(
            buildDecision(sec, {
              allowed: false,
              ip_allowed: true,
              device_allowed: false,
              client_ip: clientIp,
              device_id: normDeviceId,
              device_status: "blocked",
              active_devices: globalActive,
              max_devices: sec.global_max_devices,
              access_key_valid: keyValid,
              error_code: "E010",
              message: "Thiết bị này đã bị Quản trị viên khóa.",
              http_status: 403,
            }),
            "device_blocked",
          );
        }
        if (existingDev.status === "pending") {
          return finish(
            buildDecision(sec, {
              allowed: false,
              ip_allowed: true,
              device_allowed: false,
              client_ip: clientIp,
              device_id: normDeviceId,
              device_status: "pending",
              active_devices: globalActive,
              max_devices: sec.global_max_devices,
              access_key_valid: keyValid,
              error_code: "E010",
              message: "Thiết bị đang chờ Quản trị viên phê duyệt.",
              http_status: 403,
            }),
            "device_blocked",
          );
        }
        if (existingDev.access_key_id) {
          const boundKey = await getAccessKeyById(env, existingDev.access_key_id);
          if (!boundKey || !boundKey.is_active || isExpired(boundKey.expires_at)) {
            return finish(
              buildDecision(sec, {
                allowed: false,
                ip_allowed: true,
                device_allowed: false,
                client_ip: clientIp,
                device_id: normDeviceId,
                device_status: existingDev.status,
                active_devices: globalActive,
                max_devices: sec.global_max_devices,
                access_key_valid: false,
                error_code: "E010",
                message: "Mã truy cập gắn với thiết bị này đã bị khóa hoặc hết hạn.",
                http_status: 403,
              }),
              "key_invalid",
            );
          }
          if (boundKey.allowed_cidr && !matchIpOrCidr(clientIp, boundKey.allowed_cidr)) {
            return finish(
              buildDecision(sec, {
                allowed: false,
                ip_allowed: false,
                device_allowed: false,
                client_ip: clientIp,
                device_id: normDeviceId,
                device_status: existingDev.status,
                active_devices: globalActive,
                max_devices: boundKey.max_devices,
                access_key_valid: true,
                error_code: "E009",
                message: "Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
                http_status: 403,
              }),
              "ip_blocked",
            );
          }
        }
        if (registerIfAllowed) {
          await touchDeviceActivity(env, existingDev, clientIp, normName, normPlatform);
        }
        devStatus = existingDev.status;
      }
    }

    return finish(
      buildDecision(sec, {
        allowed: true,
        ip_allowed: true,
        device_allowed: true,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: devStatus,
        active_devices: globalActive,
        max_devices: sec.global_max_devices,
        access_key_valid: keyValid,
        error_code: "",
        message: "Thiết bị hợp lệ.",
        http_status: 200,
      }),
      "allowed",
    );
  }

  // Determine 2-Tier Scope: Per-Key quota vs Global quota
  const effectiveMax = keyRow ? keyRow.max_devices : sec.global_max_devices;
  const scopeKeyId: string | null = keyRow ? keyRow.key_id : null;

  if (!normDeviceId) {
    normDeviceId = await deriveDeviceId("", clientIp, userAgent, true);
  }

  const existingDev = await getDeviceById(env, normDeviceId);
  if (existingDev) {
    if (existingDev.status === "blocked") {
      const activeCount = await countActiveDevices(env, scopeKeyId);
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: true,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "blocked",
          active_devices: activeCount,
          max_devices: effectiveMax,
          access_key_valid: keyValid,
          error_code: "E010",
          message: "Thiết bị này đã bị Quản trị viên khóa.",
          http_status: 403,
        }),
        "device_blocked",
      );
    }

    if (existingDev.status === "pending") {
      const activeCount = await countActiveDevices(env, scopeKeyId);
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: true,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "pending",
          active_devices: activeCount,
          max_devices: effectiveMax,
          access_key_valid: keyValid,
          error_code: "E010",
          message: "Thiết bị đang chờ Quản trị viên phê duyệt.",
          http_status: 403,
        }),
        "device_blocked",
      );
    }

    // Bound Key anti-bypass check when X-Access-Key header was stripped
    if (!keyRow && existingDev.access_key_id) {
      const boundKey = await getAccessKeyById(env, existingDev.access_key_id);
      if (!boundKey || !boundKey.is_active || isExpired(boundKey.expires_at)) {
        const activeCount = await countActiveDevices(env, scopeKeyId);
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: true,
            device_allowed: false,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: existingDev.status,
            active_devices: activeCount,
            max_devices: effectiveMax,
            access_key_valid: false,
            error_code: "E010",
            message: "Mã truy cập gắn với thiết bị này đã bị khóa hoặc hết hạn.",
            http_status: 403,
          }),
          "key_invalid",
        );
      }
      if (boundKey.allowed_cidr && !matchIpOrCidr(clientIp, boundKey.allowed_cidr)) {
        const activeCount = await countActiveDevices(env, boundKey.key_id);
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: false,
            device_allowed: false,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: existingDev.status,
            active_devices: activeCount,
            max_devices: boundKey.max_devices,
            access_key_valid: true,
            error_code: "E009",
            message: "Mã truy cập này chỉ được phép sử dụng tại dải IP đã đăng ký.",
            http_status: 403,
          }),
          "ip_blocked",
        );
      }
    }

    // Switching to a new valid Access Key
    if (scopeKeyId !== null && existingDev.access_key_id !== scopeKeyId) {
      const newKeyActive = await countActiveDevices(env, scopeKeyId);
      if (newKeyActive >= effectiveMax) {
        return finish(
          buildDecision(sec, {
            allowed: false,
            ip_allowed: true,
            device_allowed: false,
            client_ip: clientIp,
            device_id: normDeviceId,
            device_status: existingDev.status,
            active_devices: newKeyActive,
            max_devices: effectiveMax,
            access_key_valid: keyValid,
            error_code: "E010",
            message: `Mã truy cập đã đạt giới hạn thiết bị tối đa (${newKeyActive}/${effectiveMax}).`,
            http_status: 403,
          }),
          "device_limit",
        );
      }
      // Also enforce global_max_devices ceiling if device_limit_enabled is true and global_max_devices was shrunk
      if (sec.device_limit_enabled) {
        const globalList = await listActiveDevicesOrdered(env, null);
        const globalAllowed = new Set(
          globalList.slice(0, sec.global_max_devices).map((d) => d.device_id),
        );
        if (!globalAllowed.has(normDeviceId) && globalList.length >= sec.global_max_devices) {
          return finish(
            buildDecision(sec, {
              allowed: false,
              ip_allowed: true,
              device_allowed: false,
              client_ip: clientIp,
              device_id: normDeviceId,
              device_status: existingDev.status,
              active_devices: globalList.length,
              max_devices: sec.global_max_devices,
              access_key_valid: keyValid,
              error_code: "E010",
              message: `Hệ thống đã đạt giới hạn thiết bị toàn cục (${globalList.length}/${sec.global_max_devices}).`,
              http_status: 403,
            }),
            "device_limit",
          );
        }
      }
      if (registerIfAllowed) {
        await upsertDeviceRegistration(env, {
          device_id: normDeviceId,
          access_key_id: scopeKeyId,
          device_name: normName || existingDev.device_name || "Thiết bị di động",
          platform: normPlatform !== "unknown" ? normPlatform : existingDev.platform,
          first_ip: existingDev.first_ip || clientIp,
          last_ip: clientIp,
          status: "active",
          request_count: existingDev.request_count + 1,
          created_at: existingDev.created_at,
        });
      }
    } else {
      // Deterministic rank check `(created_at ASC, device_id ASC)` when max_devices is lowered
      if (sec.device_limit_enabled || scopeKeyId !== null) {
        const activeInScope = await listActiveDevicesOrdered(env, scopeKeyId);
        const allowedIds = new Set(activeInScope.slice(0, effectiveMax).map((d) => d.device_id));
        if (!allowedIds.has(normDeviceId)) {
          return finish(
            buildDecision(sec, {
              allowed: false,
              ip_allowed: true,
              device_allowed: false,
              client_ip: clientIp,
              device_id: normDeviceId,
              device_status: existingDev.status,
              active_devices: activeInScope.length,
              max_devices: effectiveMax,
              access_key_valid: keyValid,
              error_code: "E010",
              message: `Đã vượt quá giới hạn thiết bị hoạt động (${activeInScope.length}/${effectiveMax}).`,
              http_status: 403,
            }),
            "device_limit",
          );
        }

        // Tier 1 Global Cap check even when using an Access Key
        if (sec.device_limit_enabled && scopeKeyId !== null) {
          const allGlobalActive = await listActiveDevicesOrdered(env, null);
          const globalAllowedIds = new Set(
            allGlobalActive.slice(0, sec.global_max_devices).map((d) => d.device_id),
          );
          if (!globalAllowedIds.has(normDeviceId)) {
            return finish(
              buildDecision(sec, {
                allowed: false,
                ip_allowed: true,
                device_allowed: false,
                client_ip: clientIp,
                device_id: normDeviceId,
                device_status: existingDev.status,
                active_devices: allGlobalActive.length,
                max_devices: sec.global_max_devices,
                access_key_valid: keyValid,
                error_code: "E010",
                message: `Đã vượt quá giới hạn thiết bị toàn cục (${allGlobalActive.length}/${sec.global_max_devices}).`,
                http_status: 403,
              }),
              "device_limit",
            );
          }
        }
      }

      if (registerIfAllowed) {
        await touchDeviceActivity(env, existingDev, clientIp, normName, normPlatform);
      }
    }

    const activeCount = await countActiveDevices(env, scopeKeyId);
    return finish(
      buildDecision(sec, {
        allowed: true,
        ip_allowed: true,
        device_allowed: true,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "active",
        active_devices: activeCount,
        max_devices: effectiveMax,
        access_key_valid: keyValid,
        error_code: "",
        message: "Thiết bị hợp lệ.",
        http_status: 200,
      }),
      "allowed",
    );
  }

  // Unregistered (New) Device
  const activeCount = await countActiveDevices(env, scopeKeyId);
  if (activeCount >= effectiveMax) {
    return finish(
      buildDecision(sec, {
        allowed: false,
        ip_allowed: true,
        device_allowed: false,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "unregistered",
        active_devices: activeCount,
        max_devices: effectiveMax,
        access_key_valid: keyValid,
        error_code: "E010",
        message: `Đã vượt quá giới hạn thiết bị hoạt động (${activeCount}/${effectiveMax}).`,
        http_status: 403,
      }),
      "device_limit",
    );
  }

  // Also check Tier-1 Global ceiling when registering under an Access Key
  if (sec.device_limit_enabled && scopeKeyId !== null && globalActive >= sec.global_max_devices) {
    return finish(
      buildDecision(sec, {
        allowed: false,
        ip_allowed: true,
        device_allowed: false,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "unregistered",
        active_devices: globalActive,
        max_devices: sec.global_max_devices,
        access_key_valid: keyValid,
        error_code: "E010",
        message: `Đã vượt quá giới hạn thiết bị toàn cục (${globalActive}/${sec.global_max_devices}).`,
        http_status: 403,
      }),
      "device_limit",
    );
  }

  if (registerIfAllowed) {
    const defaultLabel =
      normDeviceId.startsWith("anon_") && !normName
        ? "Thiết bị ẩn danh"
        : normName || "Thiết bị di động";

    if (sec.require_device_approval) {
      await upsertDeviceRegistration(env, {
        device_id: normDeviceId,
        access_key_id: scopeKeyId || "",
        device_name: defaultLabel,
        platform: normPlatform,
        first_ip: clientIp,
        last_ip: clientIp,
        status: "pending",
        request_count: 1,
      });
      return finish(
        buildDecision(sec, {
          allowed: false,
          ip_allowed: true,
          device_allowed: false,
          client_ip: clientIp,
          device_id: normDeviceId,
          device_status: "pending",
          active_devices: activeCount,
          max_devices: effectiveMax,
          access_key_valid: keyValid,
          error_code: "E010",
          message: "Thiết bị mới đã được ghi nhận và đang chờ Quản trị viên phê duyệt.",
          http_status: 403,
        }),
        "device_blocked",
      );
    }

    await upsertDeviceRegistration(env, {
      device_id: normDeviceId,
      access_key_id: scopeKeyId || "",
      device_name: defaultLabel,
      platform: normPlatform,
      first_ip: clientIp,
      last_ip: clientIp,
      status: "active",
      request_count: 1,
    });
    const updatedActiveCount = await countActiveDevices(env, scopeKeyId);
    return finish(
      buildDecision(sec, {
        allowed: true,
        ip_allowed: true,
        device_allowed: true,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "active",
        active_devices: updatedActiveCount,
        max_devices: effectiveMax,
        access_key_valid: keyValid,
        error_code: "",
        message: "Đăng ký thiết bị và truy cập hợp lệ.",
        http_status: 200,
      }),
      "allowed",
    );
  }

  // Read-only probe (`register=false`)
  if (sec.require_device_approval) {
    return finish(
      buildDecision(sec, {
        allowed: false,
        ip_allowed: true,
        device_allowed: false,
        client_ip: clientIp,
        device_id: normDeviceId,
        device_status: "unregistered",
        active_devices: activeCount,
        max_devices: effectiveMax,
        access_key_valid: keyValid,
        error_code: "E010",
        message: "Thiết bị mới cần Quản trị viên phê duyệt trước khi sử dụng.",
        http_status: 403,
      }),
      "device_blocked",
    );
  }

  return finish(
    buildDecision(sec, {
      allowed: true,
      ip_allowed: true,
      device_allowed: true,
      client_ip: clientIp,
      device_id: normDeviceId,
      device_status: "unregistered",
      active_devices: activeCount,
      max_devices: effectiveMax,
      access_key_valid: keyValid,
      error_code: "",
      message: "Thiết bị đủ điều kiện đăng ký sử dụng.",
      http_status: 200,
    }),
    "allowed",
  );
}

/**
 * Helper to validate safe IDs for CRUD route parameters.
 */
export function validateSafeEntityId(rawId: string | null | undefined, label = "Mã định danh"): string {
  let decoded = (rawId || "").trim();
  try {
    decoded = decodeURIComponent(decoded).trim();
  } catch {
    // keep trimmed raw
  }
  if (!decoded || decoded.includes("..") || decoded.includes("/") || decoded.includes("\\")) {
    throw new GatewayError(400, "E001", `${label} không hợp lệ.`);
  }
  if (!/^[A-Za-z0-9._-]{2,80}$/.test(decoded)) {
    throw new GatewayError(400, "E001", `${label} không đúng định dạng cho phép.`);
  }
  return decoded;
}

export { validateIpOrCidr };
