/**
 * Remote Admin CRUD Handlers (`/v1/admin/*` — 01-CONTRACTS.md §3.3)
 * Protected by constant-time `X-Admin-Token` guard + brute-force rate limiter.
 */

import {
  cleanDeviceName,
  detectPlatform,
  getRawSecuritySettings,
  isExpired,
  mapAccessKeyRow,
  mapAuditLogRow,
  mapDeviceRow,
  mapIpRuleRow,
  maskSecret,
  nowIso,
  randomHex,
  sanitizeDeviceId,
  validateIpOrCidr,
  validateSafeEntityId,
  verifyAdminToken,
} from "./access.ts";
import { resolveEffectiveAiConfig } from "./aiAgents.ts";
import { matchIpOrCidr, tryParseIp } from "./ip.ts";
import type {
  AccessAuditLog,
  AccessKey,
  AiProviderName,
  DeviceStatus,
  Env,
  IpCheckMode,
  IpRule,
  IpRuleType,
  RegisteredDevice,
  SecuritySettings,
} from "./types.ts";
import { GatewayError } from "./types.ts";

/**
 * Verify `X-Admin-Token` in constant time via 2-tier sliding-window rate limiter.
 * Throws `503 E008` immediately if `ADMIN_API_TOKEN` is unconfigured.
 */
export async function assertAdminAuthorized(req: Request, env: Env): Promise<string> {
  return verifyAdminToken(req, env);
}

export function sanitizeSettingsForClient(
  sec: SecuritySettings,
  env: Env,
): {
  settings: SecuritySettings & { has_ai_api_key_override: boolean };
  ai_key_masked: string;
  ai_configured: boolean;
} {
  const aiCfg = resolveEffectiveAiConfig(sec, env);
  const overrideRaw = (sec.ai_api_key_override || "").trim();
  return {
    settings: {
      ...sec,
      // Never expose raw secret override in JSON responses (SPEC-P01 §2.4)
      ai_api_key_override: overrideRaw ? maskSecret(overrideRaw) : "",
      has_ai_api_key_override: Boolean(overrideRaw),
    },
    ai_key_masked: maskSecret(aiCfg.apiKey),
    ai_configured: aiCfg.configured,
  };
}

function validateSafeUrl(
  rawUrl: string,
  fieldLabel: string,
  allowedSchemes: readonly string[],
): string {
  const s = (rawUrl || "").trim();
  if (!s) return "";
  if (/[\r\n\0]/.test(s)) {
    throw new GatewayError(400, "E001", `${fieldLabel} chứa ký tự điều khiển không hợp lệ.`);
  }
  let parsed: URL;
  try {
    parsed = new URL(s);
  } catch {
    throw new GatewayError(400, "E001", `${fieldLabel} không đúng định dạng URL hợp lệ.`);
  }
  const scheme = parsed.protocol.toLowerCase();
  if (!allowedSchemes.includes(scheme) || !parsed.hostname) {
    throw new GatewayError(
      400,
      "E001",
      `${fieldLabel} chỉ chấp nhận giao thức ${allowedSchemes.join(", ")}.`,
    );
  }
  return s;
}

// ============================================================================
// 1. Overview & Security Settings
// ============================================================================

export async function handleAdminOverview(
  req: Request,
  env: Env,
): Promise<Record<string, unknown>> {
  const callerIp = await assertAdminAuthorized(req, env);
  const sec = await getRawSecuritySettings(env);
  const { settings, ai_key_masked, ai_configured } = sanitizeSettingsForClient(sec, env);

  const [ipRulesCnt, keysCnt, totalDevsCnt, activeDevsCnt, blockedDevsCnt, pendingDevsCnt, logsCnt] =
    await Promise.all([
      env.DB.prepare("SELECT COUNT(*) AS c FROM ip_rules").first<{ c: number }>(),
      env.DB.prepare("SELECT COUNT(*) AS c FROM access_keys").first<{ c: number }>(),
      env.DB.prepare("SELECT COUNT(*) AS c FROM registered_devices").first<{ c: number }>(),
      env.DB.prepare("SELECT COUNT(*) AS c FROM registered_devices WHERE status = 'active'").first<{
        c: number;
      }>(),
      env.DB.prepare(
        "SELECT COUNT(*) AS c FROM registered_devices WHERE status = 'blocked'",
      ).first<{ c: number }>(),
      env.DB.prepare(
        "SELECT COUNT(*) AS c FROM registered_devices WHERE status = 'pending'",
      ).first<{ c: number }>(),
      env.DB.prepare("SELECT COUNT(*) AS c FROM access_audit_logs").first<{ c: number }>(),
    ]);

  const rawLogsRes = await env.DB.prepare(
    "SELECT * FROM access_audit_logs ORDER BY log_id DESC LIMIT 50",
  ).all();
  const allLogs = (rawLogsRes.results || []).map(mapAuditLogRow);
  const nonAllowed = allLogs.filter((lg) => lg.action !== "allowed").slice(0, 15);
  const recentLogs = nonAllowed.length > 0 ? nonAllowed : allLogs.slice(0, 10);

  return {
    caller_ip: callerIp,
    counts: {
      ip_rules: Number(ipRulesCnt?.c ?? 0),
      access_keys: Number(keysCnt?.c ?? 0),
      active_devices: Number(activeDevsCnt?.c ?? 0),
      total_devices: Number(totalDevsCnt?.c ?? 0),
      blocked_devices: Number(blockedDevsCnt?.c ?? 0),
      pending_devices: Number(pendingDevsCnt?.c ?? 0),
      audit_logs: Number(logsCnt?.c ?? 0),
    },
    settings,
    security_settings: settings,
    ai_key_masked,
    ai_configured,
    recent_logs: recentLogs,
  };
}

export async function handleGetAdminSettings(
  req: Request,
  env: Env,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const sec = await getRawSecuritySettings(env);
  const { settings, ai_key_masked, ai_configured } = sanitizeSettingsForClient(sec, env);
  return {
    ...settings,
    settings,
    security_settings: settings,
    ai_key_masked,
    ai_configured,
  };
}

export async function handleUpdateAdminSettings(
  req: Request,
  env: Env,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const callerIp = await assertAdminAuthorized(req, env);
  const current = await getRawSecuritySettings(env);

  let ipCheckMode: IpCheckMode = current.ip_check_mode;
  if (body.ip_check_mode !== undefined) {
    const m = String(body.ip_check_mode).trim().toLowerCase();
    if (m !== "off" && m !== "blacklist" && m !== "whitelist") {
      throw new GatewayError(
        400,
        "E001",
        "ip_check_mode chỉ chấp nhận 'off', 'blacklist' hoặc 'whitelist'.",
      );
    }
    ipCheckMode = m;
  }

  const deviceLimitEnabled =
    body.device_limit_enabled !== undefined
      ? Boolean(body.device_limit_enabled)
      : current.device_limit_enabled;

  let globalMaxDevices = current.global_max_devices;
  if (body.global_max_devices !== undefined) {
    const n = Number(body.global_max_devices);
    if (!Number.isInteger(n) || n < 1 || n > 10000) {
      throw new GatewayError(400, "E001", "global_max_devices phải là số nguyên từ 1 đến 10000.");
    }
    globalMaxDevices = n;
  }

  const requireAccessKey =
    body.require_access_key !== undefined
      ? Boolean(body.require_access_key)
      : current.require_access_key;

  const requireDeviceApproval =
    body.require_device_approval !== undefined
      ? Boolean(body.require_device_approval)
      : current.require_device_approval;

  let aiProvider: AiProviderName = current.ai_provider;
  if (body.ai_provider !== undefined) {
    const p = String(body.ai_provider).trim().toLowerCase();
    if (p !== "gemini" && p !== "openai" && p !== "openrouter") {
      throw new GatewayError(
        400,
        "E001",
        "ai_provider chỉ chấp nhận 'gemini', 'openai' hoặc 'openrouter'.",
      );
    }
    aiProvider = p;
  }

  let aiApiKeyOverride = current.ai_api_key_override;
  if (body.ai_api_key_override !== undefined) {
    const rawKey = String(body.ai_api_key_override ?? "").trim();
    if (/[\r\n\0]/.test(rawKey)) {
      throw new GatewayError(400, "E001", "ai_api_key_override không hợp lệ.");
    }
    // Preserve existing key if UI echoed back the masked form (`AIza...abcd`)
    if (!rawKey.includes("...")) {
      aiApiKeyOverride = rawKey;
    }
  }

  let visionModel = current.vision_model;
  if (body.vision_model !== undefined) {
    const vm = String(body.vision_model).trim();
    if (vm && !/^[A-Za-z0-9._:/-]{2,100}$/.test(vm)) {
      throw new GatewayError(400, "E001", "vision_model không hợp lệ.");
    }
    if (vm) visionModel = vm;
  }

  let reasoningModel = current.reasoning_model;
  if (body.reasoning_model !== undefined) {
    const rm = String(body.reasoning_model).trim();
    if (rm && !/^[A-Za-z0-9._:/-]{2,100}$/.test(rm)) {
      throw new GatewayError(400, "E001", "reasoning_model không hợp lệ.");
    }
    if (rm) reasoningModel = rm;
  }

  let apkDownloadUrl = current.apk_download_url;
  const rawApkInput =
    body.apk_download_url !== undefined ? body.apk_download_url : body.public_apk_url;
  if (rawApkInput !== undefined) {
    apkDownloadUrl = validateSafeUrl(String(rawApkInput ?? ""), "apk_download_url", [
      "https:",
      "http:",
    ]);
  }

  let expoProjectUrl = current.expo_project_url;
  if (body.expo_project_url !== undefined) {
    expoProjectUrl = validateSafeUrl(String(body.expo_project_url ?? ""), "expo_project_url", [
      "https:",
      "http:",
      "exp:",
      "exps:",
    ]);
  }

  const ts = nowIso();
  await env.DB.prepare(
    `UPDATE security_settings
     SET ip_check_mode = ?,
         device_limit_enabled = ?,
         global_max_devices = ?,
         require_access_key = ?,
         require_device_approval = ?,
         ai_provider = ?,
         ai_api_key_override = ?,
         vision_model = ?,
         reasoning_model = ?,
         apk_download_url = ?,
         expo_project_url = ?,
         updated_at = ?
     WHERE id = 1`,
  )
    .bind(
      ipCheckMode,
      deviceLimitEnabled ? 1 : 0,
      globalMaxDevices,
      requireAccessKey ? 1 : 0,
      requireDeviceApproval ? 1 : 0,
      aiProvider,
      aiApiKeyOverride,
      visionModel,
      reasoningModel,
      apkDownloadUrl,
      expoProjectUrl,
      ts,
    )
    .run();

  // Auto-whitelist Admin's caller_ip when switching to `whitelist` mode (Invariant B4)
  let autoWhitelistedIp = "";
  const autoWhitelistCaller = body.auto_whitelist_caller !== false;
  if (ipCheckMode === "whitelist" && autoWhitelistCaller && tryParseIp(callerIp)) {
    const allowRes = await env.DB.prepare(
      "SELECT * FROM ip_rules WHERE rule_type = 'allow' AND is_active = 1",
    ).all();
    const activeAllows = (allowRes.results || [])
      .map(mapIpRuleRow)
      .filter((r) => r.is_active && !isExpired(r.expires_at));
    const alreadyCovered = activeAllows.some((r) => matchIpOrCidr(callerIp, r.ip_or_cidr));
    if (!alreadyCovered) {
      const normCallerIp = validateIpOrCidr(callerIp);
      const ruleId = `ipr_${randomHex(4)}`;
      await env.DB.prepare(
        `INSERT INTO ip_rules
         (rule_id, ip_or_cidr, rule_type, label, is_active, expires_at, hit_count, last_hit_at, created_at, updated_at)
         VALUES (?, ?, 'allow', 'IP Quản trị viên (Tự động)', 1, '', 0, '', ?, ?)`,
      )
        .bind(ruleId, normCallerIp, ts, ts)
        .run();
      autoWhitelistedIp = normCallerIp;
    }
  }

  const saved = await getRawSecuritySettings(env);
  const { settings, ai_key_masked, ai_configured } = sanitizeSettingsForClient(saved, env);
  const message = autoWhitelistedIp
    ? `Đã lưu cấu hình bảo mật và tự động thêm IP quản trị (${autoWhitelistedIp}) vào Whitelist.`
    : "Đã lưu cấu hình bảo mật hệ thống.";

  return {
    ...settings,
    status: "ok",
    settings,
    security_settings: settings,
    ai_key_masked,
    ai_configured,
    auto_whitelisted_ip: autoWhitelistedIp,
    message,
  };
}

// ============================================================================
// 2. IP Rules CRUD (`/v1/admin/ip-rules`)
// ============================================================================

export async function handleListIpRules(req: Request, env: Env): Promise<IpRule[]> {
  await assertAdminAuthorized(req, env);
  const url = new URL(req.url);
  const rt = (url.searchParams.get("rule_type") || "").trim().toLowerCase();
  if (rt && rt !== "allow" && rt !== "block") {
    throw new GatewayError(400, "E001", "rule_type chỉ chấp nhận 'allow' hoặc 'block'.");
  }

  const res = rt
    ? await env.DB.prepare(
        "SELECT * FROM ip_rules WHERE rule_type = ? ORDER BY created_at DESC, rule_id DESC",
      )
        .bind(rt)
        .all()
    : await env.DB.prepare(
        "SELECT * FROM ip_rules ORDER BY created_at DESC, rule_id DESC",
      ).all();

  return (res.results || []).map(mapIpRuleRow);
}

export async function handleCreateIpRule(
  req: Request,
  env: Env,
  body: Record<string, unknown>,
): Promise<IpRule> {
  await assertAdminAuthorized(req, env);
  const normCidr = validateIpOrCidr(String(body.ip_or_cidr ?? ""));
  const rtRaw = String(body.rule_type ?? "block").trim().toLowerCase();
  if (rtRaw !== "allow" && rtRaw !== "block") {
    throw new GatewayError(400, "E001", "rule_type chỉ chấp nhận 'allow' hoặc 'block'.");
  }
  const ruleType: IpRuleType = rtRaw;
  const label = String(body.label ?? "").trim().slice(0, 120);
  const isActive = body.is_active !== undefined ? Boolean(body.is_active) : true;
  const expiresAt = String(body.expires_at ?? "").trim().slice(0, 64);
  const ts = nowIso();
  const ruleId = `ipr_${randomHex(4)}`;

  await env.DB.prepare(
    `INSERT INTO ip_rules
     (rule_id, ip_or_cidr, rule_type, label, is_active, expires_at, hit_count, last_hit_at, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, 0, '', ?, ?)`,
  )
    .bind(ruleId, normCidr, ruleType, label, isActive ? 1 : 0, expiresAt, ts, ts)
    .run();

  const row = await env.DB.prepare("SELECT * FROM ip_rules WHERE rule_id = ?")
    .bind(ruleId)
    .first();
  return mapIpRuleRow(row || {});
}

export async function handleUpdateIpRule(
  req: Request,
  env: Env,
  rawRuleId: string,
  body: Record<string, unknown>,
): Promise<IpRule> {
  await assertAdminAuthorized(req, env);
  const ruleId = validateSafeEntityId(rawRuleId, "Mã quy tắc IP");
  const existingRow = await env.DB.prepare("SELECT * FROM ip_rules WHERE rule_id = ?")
    .bind(ruleId)
    .first();
  if (!existingRow) {
    throw new GatewayError(404, "E002", `Không tìm thấy quy tắc IP '${ruleId}'.`);
  }
  const existing = mapIpRuleRow(existingRow);

  const nextCidr =
    body.ip_or_cidr !== undefined
      ? validateIpOrCidr(String(body.ip_or_cidr))
      : existing.ip_or_cidr;

  let nextType: IpRuleType = existing.rule_type;
  if (body.rule_type !== undefined) {
    const rt = String(body.rule_type).trim().toLowerCase();
    if (rt !== "allow" && rt !== "block") {
      throw new GatewayError(400, "E001", "rule_type chỉ chấp nhận 'allow' hoặc 'block'.");
    }
    nextType = rt;
  }

  const nextLabel =
    body.label !== undefined ? String(body.label).trim().slice(0, 120) : existing.label;
  const nextActive =
    body.is_active !== undefined ? Boolean(body.is_active) : existing.is_active;
  const nextExpires =
    body.expires_at !== undefined
      ? String(body.expires_at).trim().slice(0, 64)
      : existing.expires_at;
  const ts = nowIso();

  await env.DB.prepare(
    `UPDATE ip_rules
     SET ip_or_cidr = ?, rule_type = ?, label = ?, is_active = ?, expires_at = ?, updated_at = ?
     WHERE rule_id = ?`,
  )
    .bind(nextCidr, nextType, nextLabel, nextActive ? 1 : 0, nextExpires, ts, ruleId)
    .run();

  const updated = await env.DB.prepare("SELECT * FROM ip_rules WHERE rule_id = ?")
    .bind(ruleId)
    .first();
  return mapIpRuleRow(updated || {});
}

export async function handleDeleteIpRule(
  req: Request,
  env: Env,
  rawRuleId: string,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const ruleId = validateSafeEntityId(rawRuleId, "Mã quy tắc IP");
  const existing = await env.DB.prepare("SELECT rule_id FROM ip_rules WHERE rule_id = ?")
    .bind(ruleId)
    .first();
  if (!existing) {
    throw new GatewayError(404, "E002", `Không tìm thấy quy tắc IP '${ruleId}'.`);
  }
  await env.DB.prepare("DELETE FROM ip_rules WHERE rule_id = ?").bind(ruleId).run();
  return { status: "ok", deleted: true, rule_id: ruleId };
}

// ============================================================================
// 3. Access Keys CRUD (`/v1/admin/access-keys`)
// ============================================================================

async function fetchAccessKeyWithCount(env: Env, keyId: string): Promise<AccessKey | null> {
  const row = await env.DB.prepare(
    `SELECT ak.*,
       (SELECT COUNT(*) FROM registered_devices rd WHERE rd.access_key_id = ak.key_id AND rd.status = 'active') AS active_device_count
     FROM access_keys ak
     WHERE ak.key_id = ?`,
  )
    .bind(keyId)
    .first();
  return row ? mapAccessKeyRow(row) : null;
}

export async function handleListAccessKeys(req: Request, env: Env): Promise<AccessKey[]> {
  await assertAdminAuthorized(req, env);
  const res = await env.DB.prepare(
    `SELECT ak.*,
       (SELECT COUNT(*) FROM registered_devices rd WHERE rd.access_key_id = ak.key_id AND rd.status = 'active') AS active_device_count
     FROM access_keys ak
     ORDER BY ak.created_at DESC, ak.key_id DESC`,
  ).all();
  return (res.results || []).map(mapAccessKeyRow);
}

export async function handleCreateAccessKey(
  req: Request,
  env: Env,
  body: Record<string, unknown>,
): Promise<AccessKey> {
  await assertAdminAuthorized(req, env);
  let code = String(body.code ?? "").trim().toUpperCase();
  if (!code) {
    code = `EM-${randomHex(2).toUpperCase()}-${randomHex(2).toUpperCase()}`;
  }
  if (!/^[A-Z0-9._-]{3,40}$/.test(code)) {
    throw new GatewayError(
      400,
      "E001",
      "Mã truy cập (code) chỉ gồm chữ cái in hoa, chữ số và ký tự '-', '_', '.' (3-40 ký tự).",
    );
  }

  const dup = await env.DB.prepare("SELECT key_id FROM access_keys WHERE code = ?")
    .bind(code)
    .first();
  if (dup) {
    throw new GatewayError(400, "E001", `Mã truy cập '${code}' đã tồn tại.`);
  }

  const ownerName = String(body.owner_name ?? "").trim().slice(0, 80);
  if (!ownerName) {
    throw new GatewayError(400, "E001", "Vui lòng nhập tên người sở hữu (owner_name).");
  }

  const maxDevices = Number(body.max_devices ?? 2);
  if (!Number.isInteger(maxDevices) || maxDevices < 1 || maxDevices > 1000) {
    throw new GatewayError(400, "E001", "max_devices phải là số nguyên từ 1 đến 1000.");
  }

  const rawAllowedCidr = String(body.allowed_cidr ?? "").trim();
  const allowedCidr = rawAllowedCidr ? validateIpOrCidr(rawAllowedCidr) : "";
  const isActive = body.is_active !== undefined ? Boolean(body.is_active) : true;
  const expiresAt = String(body.expires_at ?? "").trim().slice(0, 64);
  const note = String(body.note ?? "").trim().slice(0, 200);

  const keyId = `ak_${randomHex(4)}`;
  const ts = nowIso();

  await env.DB.prepare(
    `INSERT INTO access_keys
     (key_id, code, owner_name, max_devices, allowed_cidr, is_active, expires_at, note, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(
      keyId,
      code,
      ownerName,
      maxDevices,
      allowedCidr,
      isActive ? 1 : 0,
      expiresAt,
      note,
      ts,
      ts,
    )
    .run();

  const created = await fetchAccessKeyWithCount(env, keyId);
  if (!created) {
    throw new GatewayError(500, "E008", "Không thể đọc lại Mã truy cập vừa tạo.");
  }
  return created;
}

export async function handleUpdateAccessKey(
  req: Request,
  env: Env,
  rawKeyId: string,
  body: Record<string, unknown>,
): Promise<AccessKey> {
  await assertAdminAuthorized(req, env);
  const keyId = validateSafeEntityId(rawKeyId, "Mã truy cập");
  const existing = await fetchAccessKeyWithCount(env, keyId);
  if (!existing) {
    throw new GatewayError(404, "E002", `Không tìm thấy Mã truy cập '${keyId}'.`);
  }

  let nextCode = existing.code;
  if (body.code !== undefined) {
    const c = String(body.code).trim().toUpperCase();
    if (!/^[A-Z0-9._-]{3,40}$/.test(c)) {
      throw new GatewayError(400, "E001", "Định dạng code không hợp lệ.");
    }
    if (c !== existing.code) {
      const dup = await env.DB.prepare("SELECT key_id FROM access_keys WHERE code = ?")
        .bind(c)
        .first();
      if (dup) {
        throw new GatewayError(400, "E001", `Mã truy cập '${c}' đã tồn tại.`);
      }
    }
    nextCode = c;
  }

  let nextOwner = existing.owner_name;
  if (body.owner_name !== undefined) {
    const o = String(body.owner_name).trim().slice(0, 80);
    if (!o) {
      throw new GatewayError(400, "E001", "owner_name không được để trống.");
    }
    nextOwner = o;
  }

  let nextMax = existing.max_devices;
  if (body.max_devices !== undefined) {
    const m = Number(body.max_devices);
    if (!Number.isInteger(m) || m < 1 || m > 1000) {
      throw new GatewayError(400, "E001", "max_devices phải là số nguyên từ 1 đến 1000.");
    }
    nextMax = m;
  }

  let nextCidr = existing.allowed_cidr;
  if (body.allowed_cidr !== undefined) {
    const raw = String(body.allowed_cidr).trim();
    nextCidr = raw ? validateIpOrCidr(raw) : "";
  }

  const nextActive =
    body.is_active !== undefined ? Boolean(body.is_active) : existing.is_active;
  const nextExpires =
    body.expires_at !== undefined
      ? String(body.expires_at).trim().slice(0, 64)
      : existing.expires_at;
  const nextNote =
    body.note !== undefined ? String(body.note).trim().slice(0, 200) : existing.note;
  const ts = nowIso();

  await env.DB.prepare(
    `UPDATE access_keys
     SET code = ?, owner_name = ?, max_devices = ?, allowed_cidr = ?,
         is_active = ?, expires_at = ?, note = ?, updated_at = ?
     WHERE key_id = ?`,
  )
    .bind(
      nextCode,
      nextOwner,
      nextMax,
      nextCidr,
      nextActive ? 1 : 0,
      nextExpires,
      nextNote,
      ts,
      keyId,
    )
    .run();

  const updated = await fetchAccessKeyWithCount(env, keyId);
  return updated!;
}

export async function handleDeleteAccessKey(
  req: Request,
  env: Env,
  rawKeyId: string,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const keyId = validateSafeEntityId(rawKeyId, "Mã truy cập");
  const existing = await env.DB.prepare("SELECT key_id FROM access_keys WHERE key_id = ?")
    .bind(keyId)
    .first();
  if (!existing) {
    throw new GatewayError(404, "E002", `Không tìm thấy Mã truy cập '${keyId}'.`);
  }

  const delDevicesRes = await env.DB.prepare(
    "DELETE FROM registered_devices WHERE access_key_id = ?",
  )
    .bind(keyId)
    .run();
  const revoked_devices = Number(delDevicesRes.meta?.changes ?? 0) || 0;

  await env.DB.prepare("DELETE FROM access_keys WHERE key_id = ?").bind(keyId).run();

  return {
    status: "ok",
    deleted: true,
    key_id: keyId,
    revoked_devices,
  };
}

// ============================================================================
// 4. Registered Devices CRUD (`/v1/admin/devices`)
// ============================================================================

export async function handleListDevices(
  req: Request,
  env: Env,
): Promise<RegisteredDevice[]> {
  await assertAdminAuthorized(req, env);
  const url = new URL(req.url);
  const st = (url.searchParams.get("status") || "").trim().toLowerCase();
  if (st && st !== "active" && st !== "blocked" && st !== "pending") {
    throw new GatewayError(
      400,
      "E001",
      "status chỉ chấp nhận 'active', 'blocked' hoặc 'pending'.",
    );
  }
  const akId = (url.searchParams.get("access_key_id") || "").trim();

  const clauses: string[] = [];
  const binds: unknown[] = [];
  if (st) {
    clauses.push("rd.status = ?");
    binds.push(st);
  }
  if (akId) {
    clauses.push("rd.access_key_id = ?");
    binds.push(akId);
  }
  const whereSql = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";

  const stmt = env.DB.prepare(
    `SELECT rd.*, COALESCE(ak.code, '') AS access_key_code
     FROM registered_devices rd
     LEFT JOIN access_keys ak ON ak.key_id = rd.access_key_id
     ${whereSql}
     ORDER BY rd.last_seen_at DESC, rd.created_at DESC`,
  );
  const res = binds.length > 0 ? await stmt.bind(...binds).all() : await stmt.all();
  return (res.results || []).map(mapDeviceRow);
}

export async function handleCreateDevice(
  req: Request,
  env: Env,
  body: Record<string, unknown>,
): Promise<RegisteredDevice> {
  await assertAdminAuthorized(req, env);
  const safeDeviceId = sanitizeDeviceId(String(body.device_id ?? ""));
  if (!safeDeviceId) {
    throw new GatewayError(
      400,
      "E001",
      "device_id không hợp lệ (6-80 ký tự chữ, số, '.', '_', '-' và không chứa '..').",
    );
  }

  const deviceName = cleanDeviceName(String(body.device_name ?? "")) || "Thiết bị di động";
  const platform = detectPlatform(String(body.platform ?? "unknown"), "");
  const stRaw = String(body.status ?? "active").trim().toLowerCase();
  if (stRaw !== "active" && stRaw !== "blocked" && stRaw !== "pending") {
    throw new GatewayError(
      400,
      "E001",
      "status chỉ chấp nhận 'active', 'blocked' hoặc 'pending'.",
    );
  }
  const status: DeviceStatus = stRaw;
  const accessKeyId = String(body.access_key_id ?? "").trim();
  if (accessKeyId) {
    const keyRow = await env.DB.prepare("SELECT key_id FROM access_keys WHERE key_id = ?")
      .bind(accessKeyId)
      .first();
    if (!keyRow) {
      throw new GatewayError(400, "E001", `Không tìm thấy access_key_id '${accessKeyId}'.`);
    }
  }

  const ts = nowIso();
  await env.DB.prepare(
    `INSERT INTO registered_devices
     (device_id, access_key_id, device_name, platform, first_ip, last_ip, status, request_count, created_at, last_seen_at)
     VALUES (?, ?, ?, ?, '', '', ?, 0, ?, ?)
     ON CONFLICT(device_id) DO UPDATE SET
       access_key_id = excluded.access_key_id,
       device_name = excluded.device_name,
       platform = excluded.platform,
       status = excluded.status,
       last_seen_at = excluded.last_seen_at`,
  )
    .bind(safeDeviceId, accessKeyId, deviceName, platform, status, ts, ts)
    .run();

  const row = await env.DB.prepare(
    `SELECT rd.*, COALESCE(ak.code, '') AS access_key_code
     FROM registered_devices rd
     LEFT JOIN access_keys ak ON ak.key_id = rd.access_key_id
     WHERE rd.device_id = ?`,
  )
    .bind(safeDeviceId)
    .first();
  return mapDeviceRow(row || {});
}

export async function handleUpdateDevice(
  req: Request,
  env: Env,
  rawDeviceId: string,
  body: Record<string, unknown>,
): Promise<RegisteredDevice> {
  await assertAdminAuthorized(req, env);
  const deviceId = validateSafeEntityId(rawDeviceId, "Mã thiết bị");
  const existingRow = await env.DB.prepare(
    "SELECT * FROM registered_devices WHERE device_id = ?",
  )
    .bind(deviceId)
    .first();
  if (!existingRow) {
    throw new GatewayError(404, "E002", `Không tìm thấy thiết bị '${deviceId}'.`);
  }
  const existing = mapDeviceRow(existingRow);

  const nextName =
    body.device_name !== undefined
      ? cleanDeviceName(String(body.device_name)) || existing.device_name
      : existing.device_name;
  const nextPlatform =
    body.platform !== undefined
      ? detectPlatform(String(body.platform), "")
      : existing.platform;

  let nextStatus: DeviceStatus = existing.status;
  if (body.status !== undefined) {
    const st = String(body.status).trim().toLowerCase();
    if (st !== "active" && st !== "blocked" && st !== "pending") {
      throw new GatewayError(
        400,
        "E001",
        "status chỉ chấp nhận 'active', 'blocked' hoặc 'pending'.",
      );
    }
    nextStatus = st;
  }

  let nextKeyId = existing.access_key_id;
  if (body.access_key_id !== undefined) {
    nextKeyId = String(body.access_key_id).trim();
    if (nextKeyId) {
      const k = await env.DB.prepare("SELECT key_id FROM access_keys WHERE key_id = ?")
        .bind(nextKeyId)
        .first();
      if (!k) {
        throw new GatewayError(400, "E001", `Không tìm thấy access_key_id '${nextKeyId}'.`);
      }
    }
  }

  const ts = nowIso();
  await env.DB.prepare(
    `UPDATE registered_devices
     SET device_name = ?, platform = ?, status = ?, access_key_id = ?, last_seen_at = ?
     WHERE device_id = ?`,
  )
    .bind(nextName, nextPlatform, nextStatus, nextKeyId, ts, deviceId)
    .run();

  const updated = await env.DB.prepare(
    `SELECT rd.*, COALESCE(ak.code, '') AS access_key_code
     FROM registered_devices rd
     LEFT JOIN access_keys ak ON ak.key_id = rd.access_key_id
     WHERE rd.device_id = ?`,
  )
    .bind(deviceId)
    .first();
  return mapDeviceRow(updated || {});
}

export async function handleDeleteDevice(
  req: Request,
  env: Env,
  rawDeviceId: string,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const deviceId = validateSafeEntityId(rawDeviceId, "Mã thiết bị");
  const existing = await env.DB.prepare(
    "SELECT device_id FROM registered_devices WHERE device_id = ?",
  )
    .bind(deviceId)
    .first();
  if (!existing) {
    throw new GatewayError(404, "E002", `Không tìm thấy thiết bị '${deviceId}'.`);
  }
  await env.DB.prepare("DELETE FROM registered_devices WHERE device_id = ?")
    .bind(deviceId)
    .run();
  return { status: "ok", deleted: true, device_id: deviceId };
}

export async function handleRevokeAllDevices(
  req: Request,
  env: Env,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const url = new URL(req.url);
  const keyId = String(body.access_key_id ?? url.searchParams.get("access_key_id") ?? "").trim();

  let deletedCount = 0;
  if (keyId) {
    const cntRow = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM registered_devices WHERE access_key_id = ?",
    )
      .bind(keyId)
      .first<{ c: number }>();
    deletedCount = Number(cntRow?.c ?? 0);
    await env.DB.prepare("DELETE FROM registered_devices WHERE access_key_id = ?")
      .bind(keyId)
      .run();
  } else {
    const cntRow = await env.DB.prepare(
      "SELECT COUNT(*) AS c FROM registered_devices",
    ).first<{ c: number }>();
    deletedCount = Number(cntRow?.c ?? 0);
    await env.DB.prepare("DELETE FROM registered_devices").run();
  }

  return {
    status: "ok",
    revoked_count: deletedCount,
    deleted_count: deletedCount,
  };
}

// ============================================================================
// 5. Access Audit Logs CRUD (`/v1/admin/audit-logs`)
// ============================================================================

export async function handleListAuditLogs(
  req: Request,
  env: Env,
): Promise<AccessAuditLog[]> {
  await assertAdminAuthorized(req, env);
  const url = new URL(req.url);
  const rawLimit = Number(url.searchParams.get("limit") ?? 100);
  const limit = Number.isFinite(rawLimit)
    ? Math.max(1, Math.min(1000, Math.floor(rawLimit)))
    : 100;
  const action = (url.searchParams.get("action") || "").trim();

  const res = action
    ? await env.DB.prepare(
        "SELECT * FROM access_audit_logs WHERE action = ? ORDER BY log_id DESC LIMIT ?",
      )
        .bind(action, limit)
        .all()
    : await env.DB.prepare(
        "SELECT * FROM access_audit_logs ORDER BY log_id DESC LIMIT ?",
      )
        .bind(limit)
        .all();

  return (res.results || []).map(mapAuditLogRow);
}

export async function handleClearAuditLogs(
  req: Request,
  env: Env,
): Promise<Record<string, unknown>> {
  await assertAdminAuthorized(req, env);
  const cntRow = await env.DB.prepare(
    "SELECT COUNT(*) AS c FROM access_audit_logs",
  ).first<{ c: number }>();
  const clearedCount = Number(cntRow?.c ?? 0);
  await env.DB.prepare("DELETE FROM access_audit_logs").run();
  return {
    status: "ok",
    deleted_count: clearedCount,
    cleared_count: clearedCount,
  };
}
