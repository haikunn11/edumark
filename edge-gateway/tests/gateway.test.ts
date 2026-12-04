/**
 * EduMark AI Edge Gateway v1.0.0 — Full Integration & Security Test Suite
 * Runs 100% offline in Node.js v24 via built-in `node:test` + `node:sqlite` D1 Adapter.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { DatabaseSync, type SQLInputValue } from "node:sqlite";
import { beforeEach, describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  checkRateLimited,
  clearRateLimitState,
  maskSecret,
  recordAuthFailure,
  sanitizeDeviceId,
  timingSafeEqualStr,
} from "../src/access.ts";
import { stripDataUrlPrefix } from "../src/aiAgents.ts";
import { handleRequest } from "../src/index.ts";
import { extractClientIp, matchIpOrCidr, validateIpOrCidr } from "../src/ip.ts";
import { fitResultToMax, round2, verifyQuestionMath } from "../src/mathVerifier.ts";
import type {
  D1Database,
  D1ExecResult,
  D1PreparedStatement,
  D1Result,
  Env,
  ExtractedQuestion,
  GradingPayload,
  QuestionGradingResult,
} from "../src/types.ts";

const __dirname = dirname(fileURLToPath(import.meta.url));
const SCHEMA_SQL = readFileSync(join(__dirname, "..", "schema.sql"), "utf-8");

/**
 * Authentic Cloudflare D1Database adapter backed by `node:sqlite` (`:memory:`).
 */
function createMemoryD1Database(initSchema = true): D1Database {
  const sqlite = new DatabaseSync(":memory:");
  if (initSchema) {
    sqlite.exec(SCHEMA_SQL);
  }

  const createStatement = (sql: string, boundValues: SQLInputValue[] = []): D1PreparedStatement => ({
    bind(...values: unknown[]): D1PreparedStatement {
      const normalized = values.map((v) => {
        if (v === undefined) return null;
        if (typeof v === "boolean") return v ? 1 : 0;
        return v as SQLInputValue;
      });
      return createStatement(sql, normalized);
    },

    async first<T = Record<string, unknown>>(colName?: string): Promise<T | null> {
      const stmt = sqlite.prepare(sql);
      const row = stmt.get(...boundValues) as Record<string, unknown> | undefined;
      if (!row) return null;
      const plain = { ...row };
      if (colName !== undefined) {
        return ((plain[colName] as T) ?? null) as T | null;
      }
      return plain as unknown as T;
    },

    async all<T = Record<string, unknown>>(): Promise<D1Result<T>> {
      const stmt = sqlite.prepare(sql);
      const rows = stmt.all(...boundValues) as Array<Record<string, unknown>>;
      const plainRows = rows.map((r) => ({ ...r }) as unknown as T);
      return {
        results: plainRows,
        success: true,
        meta: { rows_read: plainRows.length },
      };
    },

    async run<T = Record<string, unknown>>(): Promise<D1Result<T>> {
      const stmt = sqlite.prepare(sql);
      const res = stmt.run(...boundValues);
      return {
        results: [],
        success: true,
        meta: {
          changes: Number(res.changes ?? 0),
          last_row_id: Number(res.lastInsertRowid ?? 0),
          changed_db: Number(res.changes ?? 0) > 0,
        },
      };
    },
  });

  return {
    prepare(query: string): D1PreparedStatement {
      return createStatement(query);
    },

    async batch<T = Record<string, unknown>>(
      statements: D1PreparedStatement[],
    ): Promise<D1Result<T>[]> {
      const out: D1Result<T>[] = [];
      sqlite.exec("BEGIN");
      try {
        for (const st of statements) {
          // Support both SELECT and DML statements in D1 batch()
          out.push(await st.all<T>());
        }
        sqlite.exec("COMMIT");
      } catch (err) {
        sqlite.exec("ROLLBACK");
        throw err;
      }
      return out;
    },

    async exec(query: string): Promise<D1ExecResult> {
      const t0 = Date.now();
      sqlite.exec(query);
      return { count: 1, duration: Date.now() - t0 };
    },
  };
}

function createTestEnv(overrides: Partial<Env> = {}, initSchema = true): Env {
  return {
    DB: createMemoryD1Database(initSchema),
    ADMIN_API_TOKEN: "adm_super_secret_2026",
    GEMINI_API_KEY: "mock_gemini_key",
    OPENAI_API_KEY: "",
    DEFAULT_IP_CHECK_MODE: "blacklist",
    DEFAULT_ACCESS_KEYS: "",
    ...overrides,
  };
}

async function callGateway(
  env: Env,
  path: string,
  init: {
    method?: string;
    headers?: Record<string, string>;
    body?: unknown;
  } = {},
): Promise<{ status: number; headers: Headers; json: Record<string, unknown> | unknown[] }> {
  const method = init.method || "GET";
  const headers: Record<string, string> = { ...(init.headers || {}) };
  let bodyStr: string | undefined;
  if (init.body !== undefined) {
    bodyStr = typeof init.body === "string" ? init.body : JSON.stringify(init.body);
    if (!headers["Content-Type"] && !headers["content-type"]) {
      headers["Content-Type"] = "application/json";
    }
  }

  const req = new Request(`https://edumark-edge.workers.dev${path}`, {
    method,
    headers,
    body: bodyStr,
  });
  const res = await handleRequest(req, env);
  const text = await res.text();
  const parsed = text ? (JSON.parse(text) as Record<string, unknown> | unknown[]) : {};
  return { status: res.status, headers: res.headers, json: parsed };
}

describe("EduMark AI Serverless Edge Gateway (v1.0.0)", () => {
  beforeEach(() => {
    clearRateLimitState();
  });

  // ==========================================================================
  // Test 01: Health Check, CORS Preflight & Auto-Bootstrap Default Access Keys
  // ==========================================================================
  it("01. serves CORS preflight + /health and bootstraps D1 schema + DEFAULT_ACCESS_KEYS", async () => {
    const preflightReq = new Request("https://edumark-edge.workers.dev/v1/ai/grade-submission", {
      method: "OPTIONS",
    });
    const envUnconfigured = createTestEnv(
      {
        GEMINI_API_KEY: "",
        OPENAI_API_KEY: "",
        DEFAULT_IP_CHECK_MODE: "whitelist",
        DEFAULT_ACCESS_KEYS: "SEED-TOAN9:Cô Lan:3;SEED-TOAN8:2",
      },
      false, // Intentionally empty DB to test auto-bootstrap!
    );

    const optRes = await handleRequest(preflightReq, envUnconfigured);
    assert.equal(optRes.status, 204);
    assert.equal(optRes.headers.get("access-control-allow-origin"), "*");
    assert.ok(optRes.headers.get("access-control-allow-headers")?.includes("X-Admin-Token"));
    assert.ok(optRes.headers.get("access-control-allow-headers")?.includes("X-Device-Id"));

    const health1 = await callGateway(envUnconfigured, "/health");
    assert.equal(health1.status, 200);
    const h1 = health1.json as Record<string, unknown>;
    assert.equal(h1.status, "ok");
    assert.equal(h1.version, "1.0.0");
    assert.equal(h1.ai_configured, false);

    // Verify seeded settings & access keys
    const keysRes = await callGateway(envUnconfigured, "/v1/admin/access-keys", {
      headers: { "X-Admin-Token": "adm_super_secret_2026" },
    });
    assert.equal(keysRes.status, 200);
    const keys = keysRes.json as Array<Record<string, unknown>>;
    assert.equal(keys.length, 2);
    const seedLan = keys.find((k) => k.code === "SEED-TOAN9");
    assert.ok(seedLan);
    assert.equal(seedLan.owner_name, "Cô Lan");
    assert.equal(seedLan.max_devices, 3);

    // Verify 100% D1 index parity between runtime auto-bootstrap and schema.sql
    const idxRes = await envUnconfigured.DB.prepare(
      "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%' ORDER BY name ASC",
    ).all<{ name: string }>();
    assert.deepEqual(
      idxRes.results.map((r) => r.name),
      [
        "idx_access_audit_created",
        "idx_access_keys_code",
        "idx_devices_status_key",
        "idx_ip_rules_active",
      ],
    );
  });

  // ==========================================================================
  // Test 02: Edge IP Extraction, IPv4/IPv6/CIDR & Anti-Loopback XFF Spoofing
  // ==========================================================================
  it("02. extracts authentic client IP (CF-Connecting-IP > rightmost XFF) and matches IPv4/IPv6/CIDR/mapped-IPv6", () => {
    // CF-Connecting-IP strictly wins over spoofed X-Forwarded-For
    const reqCf = new Request("https://edge.test/v1/access/check", {
      headers: {
        "CF-Connecting-IP": "203.113.148.10",
        "X-Forwarded-For": "1.1.1.1, 8.8.8.8",
      },
    });
    assert.equal(extractClientIp(reqCf), "203.113.148.10");

    // Rightmost valid hop in XFF, skipping malformed tail & port stripping
    const reqXff = new Request("https://edge.test/v1/access/check", {
      headers: {
        "X-Forwarded-For": "1.1.1.1, ::ffff:203.113.20.55:54321, unknown",
      },
    });
    assert.equal(extractClientIp(reqXff), "203.113.20.55");

    // Blocks loopback spoofing via X-Forwarded-For (both tail & standalone)
    const reqTailLoopback = new Request("https://edge.test/v1/access/check", {
      headers: { "X-Forwarded-For": "198.51.100.44, 127.0.0.1" },
    });
    assert.equal(extractClientIp(reqTailLoopback), "198.51.100.44");

    for (const spoof of ["127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"]) {
      const reqSpoof = new Request("https://edge.test/v1/access/check", {
        headers: { "X-Forwarded-For": spoof },
      });
      assert.equal(extractClientIp(reqSpoof), "0.0.0.0");
    }

    // CIDR validation & matching across IPv4, IPv6, /0..128, and IPv4-mapped IPv6
    assert.equal(validateIpOrCidr("203.113.148.99/24"), "203.113.148.0/24");
    assert.equal(validateIpOrCidr("2001:0db8:0000:0000::9/64"), "2001:db8::/64");
    assert.equal(validateIpOrCidr("::ffff:203.113.20.55"), "203.113.20.55");
    assert.equal(validateIpOrCidr("0.0.0.0/0"), "0.0.0.0/0");
    assert.equal(validateIpOrCidr("::/0"), "::/0");

    assert.equal(matchIpOrCidr("203.113.148.200", "203.113.148.0/24"), true);
    assert.equal(matchIpOrCidr("203.113.149.1", "203.113.148.0/24"), false);
    assert.equal(matchIpOrCidr("203.113.20.55", "::ffff:203.113.20.0/120"), true);
    assert.equal(matchIpOrCidr("::ffff:203.113.20.55", "203.113.20.0/24"), true);
    assert.equal(matchIpOrCidr("2001:db8:abcd:12::beef", "2001:db8:abcd:12::/64"), true);
    assert.equal(matchIpOrCidr("2001:db8:abcd:13::beef", "2001:db8:abcd:12::/64"), false);
    assert.equal(matchIpOrCidr("8.8.8.8", "0.0.0.0/0"), true);
    assert.equal(matchIpOrCidr("2001:db8::1", "0.0.0.0/0"), false);

    assert.throws(() => validateIpOrCidr("999.1.1.1"));
    assert.throws(() => validateIpOrCidr("203.113.1.0/33"));
    assert.throws(() => validateIpOrCidr("2001:db8::/129"));
  });

  // ==========================================================================
  // Test 03: Check IP Blacklist (Single IP + CIDR IPv4/IPv6) + hit_count
  // ==========================================================================
  it("03. enforces Blacklist for single IP and IPv4/IPv6 CIDR and increments hit_count", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    const rSingle = await callGateway(env, "/v1/admin/ip-rules", {
      method: "POST",
      headers: adminHdr,
      body: { ip_or_cidr: "203.113.10.5", rule_type: "block", label: "Spam IP" },
    });
    assert.equal(rSingle.status, 201);
    const singleId = String((rSingle.json as Record<string, unknown>).rule_id);

    const rCidr = await callGateway(env, "/v1/admin/ip-rules", {
      method: "POST",
      headers: adminHdr,
      body: { ip_or_cidr: "2001:db8:bad::/48", rule_type: "block", label: "Bad IPv6 Subnet" },
    });
    assert.equal(rCidr.status, 201);
    const cidrId = String((rCidr.json as Record<string, unknown>).rule_id);

    // Blocked via POST /v1/access/activate -> 403 E009
    const blk1 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.113.10.5" },
      body: { device_id: "dev_phone_01" },
    });
    assert.equal(blk1.status, 403);
    assert.equal((blk1.json as Record<string, unknown>).error_code, "E009");

    const blk2 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "2001:db8:bad:1::99" },
      body: { device_id: "dev_phone_02" },
    });
    assert.equal(blk2.status, 403);
    assert.equal((blk2.json as Record<string, unknown>).error_code, "E009");

    // Verify hit_count incremented on both rules
    const listRes = await callGateway(env, "/v1/admin/ip-rules", { headers: adminHdr });
    const rules = listRes.json as Array<Record<string, unknown>>;
    assert.equal(rules.find((r) => r.rule_id === singleId)?.hit_count, 1);
    assert.equal(rules.find((r) => r.rule_id === cidrId)?.hit_count, 1);

    // Clean IP passes -> 200 OK
    const clean = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "1.1.1.1" },
      body: { device_id: "dev_clean_01", device_name: "Samsung%20S24", platform: "android" },
    });
    assert.equal(clean.status, 200);
    assert.equal((clean.json as Record<string, unknown>).allowed, true);
  });

  // ==========================================================================
  // Test 04: Whitelist Auto-Allow Admin caller_ip + Anti-Lockout Bypass
  // ==========================================================================
  it("04. auto-whitelists Admin caller_ip on Whitelist activation and preserves X-Admin-Token Anti-Lockout", async () => {
    const env = createTestEnv();
    const adminIp = "203.0.113.77";

    const putRes = await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: {
        "X-Admin-Token": "adm_super_secret_2026",
        "CF-Connecting-IP": adminIp,
      },
      body: { ip_check_mode: "whitelist" },
    });
    assert.equal(putRes.status, 200);
    assert.equal((putRes.json as Record<string, unknown>).auto_whitelisted_ip, adminIp);

    // Admin's IP can use app normally without X-Admin-Token
    const okAdminIp = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": adminIp },
      body: { device_id: "dev_admin_iphone", platform: "ios" },
    });
    assert.equal(okAdminIp.status, 200);

    // Foreign IP and spoofed XFF loopback are blocked with 403 E009
    for (const badHdrs of [
      { "CF-Connecting-IP": "198.51.100.9" },
      { "X-Forwarded-For": "127.0.0.1" },
      { "X-Forwarded-For": "localhost" },
    ] as Array<Record<string, string>>) {
      const blocked = await callGateway(env, "/v1/access/activate", {
        method: "POST",
        headers: badHdrs,
        body: { device_id: "dev_stranger_01" },
      });
      assert.equal(blocked.status, 403);
      assert.equal((blocked.json as Record<string, unknown>).error_code, "E009");
    }

    // Anti-Lockout Invariant: Admin switching to 4G foreign IP still bypasses Whitelist with X-Admin-Token
    const antiLockout = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: {
        "CF-Connecting-IP": "198.51.100.9",
        "X-Admin-Token": "adm_super_secret_2026",
      },
      body: { device_id: "dev_stranger_01" },
    });
    assert.equal(antiLockout.status, 200);
    assert.equal((antiLockout.json as Record<string, unknown>).device_status, "bypass");
  });

  // ==========================================================================
  // Test 05: Global Device Limit + Sanitize `..` + `anon_<sha256[:16]>` Fallback + Slot Revoke
  // ==========================================================================
  it("05. enforces global_max_devices, sanitizes '..' device_id to anon_<sha256>, and frees slot on delete", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: true, global_max_devices: 2 },
    });

    assert.equal(sanitizeDeviceId("dev..evil_path"), "");
    assert.equal(timingSafeEqualStr("abc", "abc"), true);
    assert.equal(timingSafeEqualStr("abc", "abd"), false);

    // Slot 1: malicious `..` header gets sanitized to deterministic `anon_<16-hex>`
    const d1 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: {
        "CF-Connecting-IP": "203.0.113.11",
        "X-Device-Id": "dev..evil_traversal",
        "User-Agent": "EduMarkExpo/1.0",
      },
    });
    assert.equal(d1.status, 200);
    const anonId = String((d1.json as Record<string, unknown>).device_id);
    assert.match(anonId, /^anon_[0-9a-f]{16}$/);

    // Slot 2: normal device
    const d2 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.12" },
      body: { device_id: "dev_samsung_s23", device_name: "Samsung S23", platform: "android" },
    });
    assert.equal(d2.status, 200);
    assert.equal((d2.json as Record<string, unknown>).active_devices, 2);

    // Slot 3: rejected with 403 E010
    const d3 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.13" },
      body: { device_id: "dev_iphone_15", device_name: "iPhone 15", platform: "ios" },
    });
    assert.equal(d3.status, 403);
    assert.equal((d3.json as Record<string, unknown>).error_code, "E010");

    // Admin deletes `anonId` -> frees 1 slot -> `dev_iphone_15` succeeds!
    const delRes = await callGateway(env, `/v1/admin/devices/${anonId}`, {
      method: "DELETE",
      headers: adminHdr,
    });
    assert.equal(delRes.status, 200);

    const d3Retry = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.13" },
      body: { device_id: "dev_iphone_15", device_name: "iPhone 15", platform: "ios" },
    });
    assert.equal(d3Retry.status, 200);
  });

  // ==========================================================================
  // Test 06: Per-Key Device Limit (Tier 2) + Key CIDR Lock + Blocked Device
  // ==========================================================================
  it("06. enforces per-Access-Key max_devices, per-key allowed_cidr, and blocked device status", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: true, global_max_devices: 10, require_access_key: true },
    });

    await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: {
        code: "gv-lan",
        owner_name: "Cô Lan Tổ Toán",
        max_devices: 2,
        allowed_cidr: "192.0.2.0/24",
      },
    });
    await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-MINH", owner_name: "Thầy Minh", max_devices: 1 },
    });

    // Missing key -> 403 E010
    const noKey = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "192.0.2.10" },
      body: { device_id: "dev_nokey_01" },
    });
    assert.equal(noKey.status, 403);
    assert.equal((noKey.json as Record<string, unknown>).error_code, "E010");

    // Wrong CIDR for GV-LAN -> 403 E009
    const wrongIp = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "198.51.100.10" },
      body: { device_id: "dev_lan_01", access_key: "GV-LAN" },
    });
    assert.equal(wrongIp.status, 403);
    assert.equal((wrongIp.json as Record<string, unknown>).error_code, "E009");

    // 2 devices inside 192.0.2.0/24 for GV-LAN -> 200 OK
    assert.equal(
      (
        await callGateway(env, "/v1/access/activate", {
          method: "POST",
          headers: { "CF-Connecting-IP": "192.0.2.11" },
          body: { device_id: "dev_lan_01", access_key: "gv-lan" },
        })
      ).status,
      200,
    );
    assert.equal(
      (
        await callGateway(env, "/v1/access/activate", {
          method: "POST",
          headers: { "CF-Connecting-IP": "192.0.2.12" },
          body: { device_id: "dev_lan_02", access_key: "GV-LAN" },
        })
      ).status,
      200,
    );

    // 3rd device for GV-LAN -> 403 E010
    const lan3 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "192.0.2.13" },
      body: { device_id: "dev_lan_03", access_key: "GV-LAN" },
    });
    assert.equal(lan3.status, 403);
    assert.equal((lan3.json as Record<string, unknown>).error_code, "E010");

    // Meanwhile GV-MINH's 1st device from any IP succeeds -> 200 OK
    assert.equal(
      (
        await callGateway(env, "/v1/access/activate", {
          method: "POST",
          headers: { "CF-Connecting-IP": "198.51.100.55" },
          body: { device_id: "dev_minh_01", access_key: "GV-MINH" },
        })
      ).status,
      200,
    );

    // Admin blocks `dev_lan_01` -> subsequent requests get 403 E010
    await callGateway(env, "/v1/admin/devices/dev_lan_01", {
      method: "PATCH",
      headers: adminHdr,
      body: { status: "blocked" },
    });
    const blockedRes = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "192.0.2.11" },
      body: { device_id: "dev_lan_01", access_key: "GV-LAN" },
    });
    assert.equal(blockedRes.status, 403);
    assert.equal((blockedRes.json as Record<string, unknown>).error_code, "E010");
  });

  // ==========================================================================
  // Test 07: Bound Key Anti-Header-Strip Enforcement
  // ==========================================================================
  it("07. blocks device bound to deactivated/expired Access Key even when X-Access-Key header is stripped", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: true, require_access_key: false },
    });

    const createKey = await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-BOUND01", owner_name: "Cô Hương", max_devices: 2 },
    });
    const keyId = String((createKey.json as Record<string, unknown>).key_id);

    // Device binds to GV-BOUND01
    const act = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.40" },
      body: { device_id: "dev_bound_phone01", access_key: "GV-BOUND01" },
    });
    assert.equal(act.status, 200);

    // Admin deactivates GV-BOUND01
    await callGateway(env, `/v1/admin/access-keys/${keyId}`, {
      method: "PATCH",
      headers: adminHdr,
      body: { is_active: false },
    });

    // Client strips X-Access-Key header to try sneaking in under global pool -> MUST BE BLOCKED 403 E010!
    const sneak1 = await callGateway(env, "/v1/ai/grade-submission", {
      method: "POST",
      headers: {
        "CF-Connecting-IP": "203.0.113.40",
        "X-Device-Id": "dev_bound_phone01",
      },
      body: { pages: [{ page_no: 1, base64: "AA==" }] },
    });
    assert.equal(sneak1.status, 403);
    assert.equal((sneak1.json as Record<string, unknown>).error_code, "E010");

    // Even if Admin turns off device_limit_enabled globally, bound deactivated key still blocks!
    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: false, require_access_key: false },
    });
    const sneak2 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.40" },
      body: { device_id: "dev_bound_phone01" },
    });
    assert.equal(sneak2.status, 403);
    assert.equal((sneak2.json as Record<string, unknown>).error_code, "E010");
  });

  // ==========================================================================
  // Test 08: Quota Shrink Deterministic Order `(created_at ASC, device_id ASC)` & `pending` Approval
  // ==========================================================================
  it("08. enforces (created_at ASC, device_id ASC) when lowering max_devices and supports pending approval", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: true, global_max_devices: 3 },
    });

    // Insert 3 devices with deterministic timestamps / IDs
    await env.DB.prepare(
      `INSERT INTO registered_devices (device_id, device_name, platform, status, created_at, last_seen_at)
       VALUES
         ('dev_rank_b', 'Phone B', 'android', 'active', '2026-12-03T08:00:00.000Z', '2026-12-03T08:00:00.000Z'),
         ('dev_rank_a', 'Phone A', 'ios',     'active', '2026-12-03T08:00:00.000Z', '2026-12-03T08:00:00.000Z'),
         ('dev_rank_c', 'Phone C', 'android', 'active', '2026-12-03T08:05:00.000Z', '2026-12-03T08:05:00.000Z')`,
    ).run();

    // Lower global_max_devices from 3 -> 1: `(created_at ASC, device_id ASC)` picks `dev_rank_a` ONLY!
    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { global_max_devices: 1 },
    });

    const resA = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.1" },
      body: { device_id: "dev_rank_a" },
    });
    assert.equal(resA.status, 200);

    for (const evictedId of ["dev_rank_b", "dev_rank_c"]) {
      const resEvicted = await callGateway(env, "/v1/access/activate", {
        method: "POST",
        headers: { "CF-Connecting-IP": "203.0.113.2" },
        body: { device_id: evictedId },
      });
      assert.equal(resEvicted.status, 403);
      assert.equal((resEvicted.json as Record<string, unknown>).error_code, "E010");
    }

    // Enable `require_device_approval` and raise limit to 5
    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { global_max_devices: 5, require_device_approval: true },
    });

    const pendingRes = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.50" },
      body: { device_id: "dev_new_teacher", device_name: "iPhone Cô Mai", platform: "ios" },
    });
    assert.equal(pendingRes.status, 403);
    assert.equal((pendingRes.json as Record<string, unknown>).device_status, "pending");

    // Admin approves `dev_new_teacher` -> 200 OK
    await callGateway(env, "/v1/admin/devices/dev_new_teacher", {
      method: "PATCH",
      headers: adminHdr,
      body: { status: "active" },
    });
    const approvedRes = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.50" },
      body: { device_id: "dev_new_teacher" },
    });
    assert.equal(approvedRes.status, 200);
  });

  // ==========================================================================
  // Test 09: 2-Tier Sliding-Window Brute-Force Rate Limit (`429 E010` + Single Audit Log)
  // ==========================================================================
  it("09. rate-limits device after 10 failed Access Key attempts in 60s -> 429 E010 + single rate_limited log while sparing shared-IP peers", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { require_access_key: true },
    });
    await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-VALID", owner_name: "Thầy An", max_devices: 3 },
    });

    const attackerIp = "198.51.100.250";
    for (let i = 0; i < 9; i++) {
      const r = await callGateway(env, "/v1/access/activate", {
        method: "POST",
        headers: { "CF-Connecting-IP": attackerIp },
        body: { device_id: "dev_bf_01", access_key: `WRONG-${i}` },
      });
      assert.equal(r.status, 403);
      assert.equal((r.json as Record<string, unknown>).error_code, "E010");
    }

    // 10th & 11th attempts from dev_bf_01 -> 429 E010 (Tier 1 device cap = 10/60s)
    const r10 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": attackerIp },
      body: { device_id: "dev_bf_01", access_key: "WRONG-9" },
    });
    assert.equal(r10.status, 429);
    assert.equal((r10.json as Record<string, unknown>).error_code, "E010");

    const r11Check = await callGateway(env, "/v1/access/check", {
      headers: {
        "CF-Connecting-IP": attackerIp,
        "X-Device-Id": "dev_bf_01",
        "X-Access-Key": "WRONG-10",
      },
    });
    assert.equal(r11Check.status, 429);

    // Honest teacher on the SAME school Wi-Fi IP (`attackerIp`) with a different device_id is unaffected!
    const sameWifiColleague = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": attackerIp },
      body: { device_id: "dev_colleague_teacher", access_key: "GV-VALID" },
    });
    assert.equal(sameWifiColleague.status, 200);

    // Innocent external IP is also completely unaffected
    const cleanPeer = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "198.51.100.251" },
      body: { device_id: "dev_legit_peer", access_key: "GV-VALID" },
    });
    assert.equal(cleanPeer.status, 200);

    // Audit log must contain EXACTLY 1 `rate_limited` entry for attackerIp
    const logsRes = await callGateway(env, "/v1/admin/audit-logs?action=rate_limited", {
      headers: adminHdr,
    });
    const rlLogs = (logsRes.json as Array<Record<string, unknown>>).filter(
      (l) => l.client_ip === attackerIp,
    );
    assert.equal(rlLogs.length, 1);
  });

  // ==========================================================================
  // Test 10: Admin Guard (`403 E007`), `maskSecret` Leak Prevention & Malicious URL Rejection
  // ==========================================================================
  it("10. protects all /v1/admin/* with 403 E007, masks AI keys in responses, and rejects unsafe URLs", async () => {
    const env = createTestEnv({ GEMINI_API_KEY: "AIzaSyEnvLiveSecretKey9999" });

    assert.equal(maskSecret("AIzaSyEnvLiveSecretKey9999"), "AIza...9999");

    // Missing or wrong token -> 403 E007
    for (const hdrs of [{}, { "X-Admin-Token": "wrong_token" }] as Array<Record<string, string>>) {
      const r1 = await callGateway(env, "/v1/admin/overview", { headers: hdrs });
      assert.equal(r1.status, 403);
      assert.equal((r1.json as Record<string, unknown>).error_code, "E007");

      const r2 = await callGateway(env, "/v1/admin/settings", { headers: hdrs });
      assert.equal(r2.status, 403);
      assert.equal((r2.json as Record<string, unknown>).error_code, "E007");
    }

    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    // Override AI key via Admin Settings -> never leak plaintext in overview or settings!
    const putKey = await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { ai_api_key_override: "AIzaSyOverrideTopSecretKey1234" },
    });
    assert.equal(putKey.status, 200);
    assert.equal(JSON.stringify(putKey.json).includes("OverrideTopSecretKey"), false);
    assert.equal((putKey.json as Record<string, unknown>).ai_key_masked, "AIza...1234");

    const overview = await callGateway(env, "/v1/admin/overview", { headers: adminHdr });
    assert.equal(overview.status, 200);
    assert.equal(JSON.stringify(overview.json).includes("OverrideTopSecretKey"), false);
    assert.equal((overview.json as Record<string, unknown>).ai_key_masked, "AIza...1234");

    // Echoing masked value `AIza...1234` back in PUT preserves underlying override key
    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { ai_api_key_override: "AIza...1234", global_max_devices: 15 },
    });
    const rawRow = await env.DB.prepare(
      "SELECT ai_api_key_override FROM security_settings WHERE id = 1",
    ).first<{ ai_api_key_override: string }>();
    assert.equal(rawRow?.ai_api_key_override, "AIzaSyOverrideTopSecretKey1234");

    // Reject dangerous apk_download_url & expo_project_url schemes (`javascript:`, `data:`, CRLF)
    for (const badUrl of [
      "javascript:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "file:///etc/passwd",
      "https://example.com/app.apk\r\nX-Injected: 1",
    ]) {
      const badPut = await callGateway(env, "/v1/admin/settings", {
        method: "PUT",
        headers: adminHdr,
        body: { apk_download_url: badUrl },
      });
      assert.equal(badPut.status, 400);
      assert.equal((badPut.json as Record<string, unknown>).error_code, "E001");
    }

    // Allow `exp://` scheme for `expo_project_url` (Expo Go native deep link)
    const expOk = await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { expo_project_url: "exp://u.expo.dev/edumark-project" },
    });
    assert.equal(expOk.status, 200);
  });

  // ==========================================================================
  // Test 11: Full Remote Admin CRUD Lifecycle (IP Rules, Access Keys, Devices, Audit Logs)
  // ==========================================================================
  it("11. executes full CRUD lifecycle across IP rules, Access keys, Devices, revoke-all, and Audit logs", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    // 1) IP Rules CRUD
    const cIp = await callGateway(env, "/v1/admin/ip-rules", {
      method: "POST",
      headers: adminHdr,
      body: { ip_or_cidr: "198.51.100.0/24", rule_type: "block", label: "Test Net" },
    });
    assert.equal(cIp.status, 201);
    const ruleId = String((cIp.json as Record<string, unknown>).rule_id);

    const pIp = await callGateway(env, `/v1/admin/ip-rules/${ruleId}`, {
      method: "PATCH",
      headers: adminHdr,
      body: { label: "Updated Net", is_active: false },
    });
    assert.equal(pIp.status, 200);
    assert.equal((pIp.json as Record<string, unknown>).label, "Updated Net");
    assert.equal((pIp.json as Record<string, unknown>).is_active, false);

    assert.equal(
      (await callGateway(env, `/v1/admin/ip-rules/${ruleId}`, { method: "DELETE", headers: adminHdr })).status,
      200,
    );
    assert.equal(
      (await callGateway(env, `/v1/admin/ip-rules/${ruleId}`, { method: "DELETE", headers: adminHdr })).status,
      404,
    );

    // 2) Access Keys CRUD (auto-generated code `EM-XXXX-XXXX`)
    const cKey = await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { owner_name: "Thầy Hùng Tổ Trưởng", max_devices: 3 },
    });
    assert.equal(cKey.status, 201);
    const keyObj = cKey.json as Record<string, unknown>;
    const keyId = String(keyObj.key_id);
    assert.match(String(keyObj.code), /^EM-[0-9A-F]{4}-[0-9A-F]{4}$/);

    const pKey = await callGateway(env, `/v1/admin/access-keys/${keyId}`, {
      method: "PATCH",
      headers: adminHdr,
      body: { max_devices: 5, note: "Tổ Toán Lý" },
    });
    assert.equal(pKey.status, 200);
    assert.equal((pKey.json as Record<string, unknown>).max_devices, 5);

    // 3) Devices CRUD + revoke-all
    const cDev = await callGateway(env, "/v1/admin/devices", {
      method: "POST",
      headers: adminHdr,
      body: {
        device_id: "dev_ipad_pro_01",
        device_name: "iPad Pro Thầy Hùng",
        platform: "ios",
        access_key_id: keyId,
      },
    });
    assert.equal(cDev.status, 201);
    assert.equal((cDev.json as Record<string, unknown>).access_key_code, keyObj.code);

    const pDev = await callGateway(env, "/v1/admin/devices/dev_ipad_pro_01", {
      method: "PATCH",
      headers: adminHdr,
      body: { device_name: "iPad Đã Đổi Tên" },
    });
    assert.equal(pDev.status, 200);
    assert.equal((pDev.json as Record<string, unknown>).device_name, "iPad Đã Đổi Tên");

    const revAll = await callGateway(env, "/v1/admin/devices/revoke-all", {
      method: "POST",
      headers: adminHdr,
      body: { access_key_id: keyId },
    });
    assert.equal(revAll.status, 200);
    assert.equal((revAll.json as Record<string, unknown>).revoked_count, 1);

    assert.equal(
      (await callGateway(env, `/v1/admin/access-keys/${keyId}`, { method: "DELETE", headers: adminHdr })).status,
      200,
    );

    // 4) Audit Logs CRUD
    await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.99" },
      body: { device_id: "dev_audit_sample" },
    });
    const logsBefore = await callGateway(env, "/v1/admin/audit-logs", { headers: adminHdr });
    assert.ok((logsBefore.json as unknown[]).length >= 1);

    const clrLogs = await callGateway(env, "/v1/admin/audit-logs", {
      method: "DELETE",
      headers: adminHdr,
    });
    assert.equal(clrLogs.status, 200);
    const logsAfter = await callGateway(env, "/v1/admin/audit-logs", { headers: adminHdr });
    assert.equal((logsAfter.json as unknown[]).length, 0);
  });

  // ==========================================================================
  // Test 12: `verifyQuestionMath` (Safe Algebraic AST) & `fitResultToMax` Score Invariant
  // ==========================================================================
  it("12. verifies algebraic/arithmetic equivalence safely without eval() and clamps scores via fitResultToMax", () => {
    // 12a. Valid rational equation clearing denominator + ignores strikethrough scratch line
    const validQ: ExtractedQuestion = {
      question_id: "Câu 1",
      question_text: "Giải phương trình chứa ẩn ở mẫu",
      confidence: 0.96,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: "2x + 99 = 0 (nháp bỏ)",
          latex: "2x + 99 = 0",
          line_type: "scratch",
          is_strikethrough: true,
          confidence: 0.9,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: "\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
          latex: "\\frac{x}{x-2} + 1 = \\frac{4}{x-2}",
          line_type: "equation",
          is_strikethrough: false,
          confidence: 0.96,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: "x + (x - 2) = 4 <=> 2x = 6 <=> x = 3",
          latex: "x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3",
          line_type: "equation",
          is_strikethrough: false,
          confidence: 0.96,
        },
      ],
    };
    const mvOk = verifyQuestionMath(validQ);
    assert.equal(mvOk.equations_checked, 4);
    assert.equal(mvOk.valid_transitions, 3);
    assert.equal(mvOk.invalid_transitions, 0);
    assert.deepEqual(mvOk.detected_roots, ["x = 3"]);

    // 12b. Detects sign mistake in algebra + wrong degree arithmetic
    const wrongQ: ExtractedQuestion = {
      question_id: "Câu 2",
      question_text: "Tìm x và số đo góc",
      confidence: 0.95,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: "2x + 4 = 10",
          latex: "2x + 4 = 10",
          line_type: "equation",
          is_strikethrough: false,
          confidence: 0.95,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: "2x = 14 <=> x = 7",
          latex: "2x = 14 \\Leftrightarrow x = 7",
          line_type: "equation",
          is_strikethrough: false,
          confidence: 0.95,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: "180° - 70° = 120°",
          latex: "180^\\circ - 70^\\circ = 120^\\circ",
          line_type: "equation",
          is_strikethrough: false,
          confidence: 0.95,
        },
      ],
    };
    const mvBad = verifyQuestionMath(wrongQ);
    assert.ok(mvBad.invalid_transitions >= 2);
    assert.ok(mvBad.issues.length >= 2);

    // 12c. `fitResultToMax`: LLM hallucinates 10-point scale (6 + 4 = 10, suggested_score = 15) on a 2.0-point rubric!
    const inflated: QuestionGradingResult = {
      question_id: "Câu 1",
      suggested_score: 15.0,
      max_score: 10.0,
      confidence_badge: "green",
      needs_review: false,
      review_reasons: [],
      teacher_summary_comment: "Tốt",
      criteria_evaluations: [
        { criterion_id: "C1", name: "Bước 1", earned_points: 7.5, max_points: 6.0, status: "passed", feedback: "" },
        { criterion_id: "C2", name: "Bước 2", earned_points: 3.0, max_points: 4.0, status: "partial", feedback: "" },
      ],
    };
    const clamped = fitResultToMax(inflated, 2.0);
    assert.equal(clamped.max_score, 2.0);
    assert.equal(clamped.criteria_evaluations[0]!.max_points, 1.2);
    assert.equal(clamped.criteria_evaluations[0]!.earned_points, 1.2); // 7.5 clamped to 6.0 then scaled * 0.2 = 1.2
    assert.equal(clamped.criteria_evaluations[1]!.max_points, 0.8);
    assert.equal(clamped.criteria_evaluations[1]!.earned_points, 0.6); // 3.0 * 0.2 = 0.6
    assert.equal(clamped.suggested_score, 1.8);
    assert.equal(
      clamped.suggested_score,
      round2(clamped.criteria_evaluations.reduce((s, c) => s + c.earned_points, 0)),
    );

    // 12d. Repeating decimals (3 equal 4.0/4.0 criteria scaled into maxScore = 1.0) never exceed 1.00!
    const repeating = fitResultToMax(
      {
        question_id: "Câu 3",
        suggested_score: 12,
        max_score: 12,
        confidence_badge: "green",
        needs_review: false,
        review_reasons: [],
        teacher_summary_comment: "",
        criteria_evaluations: [
          { criterion_id: "A", name: "A", earned_points: 3.5, max_points: 3.5, status: "passed", feedback: "" },
          { criterion_id: "B", name: "B", earned_points: 3.5, max_points: 3.5, status: "passed", feedback: "" },
          { criterion_id: "C", name: "C", earned_points: 3.5, max_points: 3.5, status: "passed", feedback: "" },
        ],
      },
      1.0,
    );
    assert.ok(repeating.suggested_score <= 1.0 && repeating.suggested_score >= 0);
    assert.equal(
      repeating.suggested_score,
      round2(repeating.criteria_evaluations.reduce((s, c) => s + c.earned_points, 0)),
    );
  });

  // ==========================================================================
  // Test 13: `POST /v1/ai/grade-submission` Offline `mock_*` Key + IP/Device Gate Enforcement
  // ==========================================================================
  it("13. gates POST /v1/ai/grade-submission behind IP + Device check and runs deterministic mock_* pipeline", async () => {
    const envNoKey = createTestEnv({ GEMINI_API_KEY: "", OPENAI_API_KEY: "" });
    const noAiRes = await callGateway(envNoKey, "/v1/ai/grade-submission", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.5", "X-Device-Id": "dev_mobile_01" },
      body: { pages: [{ page_no: 1, mime_type: "image/jpeg", base64: "dGVzdA==" }] },
    });
    assert.equal(noAiRes.status, 503);
    assert.equal((noAiRes.json as Record<string, unknown>).error_code, "E008");

    const env = createTestEnv({ GEMINI_API_KEY: "mock_offline_test" });
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    // Block attacker IP -> AI endpoint rejects BEFORE touching AI pipeline
    await callGateway(env, "/v1/admin/ip-rules", {
      method: "POST",
      headers: adminHdr,
      body: { ip_or_cidr: "198.51.100.66", rule_type: "block" },
    });
    const ipBlockedAi = await callGateway(env, "/v1/ai/grade-submission", {
      method: "POST",
      headers: { "CF-Connecting-IP": "198.51.100.66", "X-Device-Id": "dev_mobile_01" },
      body: { pages: [{ page_no: 1, mime_type: "image/jpeg", base64: "dGVzdA==" }] },
    });
    assert.equal(ipBlockedAi.status, 403);
    assert.equal((ipBlockedAi.json as Record<string, unknown>).error_code, "E009");

    // Authorized mobile device grades with custom 2.0-point rubric using `mock_` key
    const okGrade = await callGateway(env, "/v1/ai/grade-submission", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.10", "X-Device-Id": "dev_mobile_01" },
      body: {
        pages: [{ page_no: 1, mime_type: "image/jpeg", base64: "dGVzdA==" }],
        student_name_hint: "Trần Thị Bình",
        rubric: {
          exam_id: "TOAN9_01",
          title: "Kiểm tra 15 phút",
          grade: 9,
          total_points: 2.0,
          questions: [
            {
              question_id: "Câu 1",
              question_text: "Giải phương trình 2x + 4 = 10",
              max_score: 2.0,
              criteria: [
                { criterion_id: "C1", name: "Chuyển vế đúng", max_points: 1.0 },
                { criterion_id: "C2", name: "Tìm đúng x = 3", max_points: 1.0 },
              ],
            },
          ],
        },
      },
    });
    assert.equal(okGrade.status, 200);
    const payload = okGrade.json as unknown as GradingPayload;
    assert.equal(payload.detected_student_name, "Trần Thị Bình");
    assert.equal(payload.total_points, 2.0);
    assert.equal(payload.ai_total_score, 2.0);
    assert.equal(payload.question_results[0]!.suggested_score, 2.0);
    assert.equal(payload.math_verification.invalid_transitions, 0);
  });

  // ==========================================================================
  // Test 14: Live Gemini REST Mock `fetch` (Fallback 429 -> 3.1-flash-lite, Strikethrough Filter & Regrade/Extract)
  // ==========================================================================
  it("14. executes Gemini REST fallback chain via fetch, strips strikethrough lines, clamps LLM score, and supports regrade + extract-rubric + OpenRouter", async () => {
    const env = createTestEnv({ GEMINI_API_KEY: "AIzaSySimulatedLiveGeminiKey" });
    const originalFetch = globalThis.fetch;
    const calledUrls: string[] = [];
    const capturedPromptBodies: string[] = [];

    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const urlStr = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      calledUrls.push(urlStr);
      const bodyText = typeof init?.body === "string" ? init.body : "";
      capturedPromptBodies.push(bodyText);

      // Simulate HTTP 429 quota exhausted on primary model `gemini-3-flash-preview` to verify fallback chain!
      if (urlStr.includes("models/gemini-3-flash-preview:generateContent")) {
        return new Response(JSON.stringify({ error: { code: 429, status: "RESOURCE_EXHAUSTED" } }), {
          status: 429,
          headers: { "Content-Type": "application/json" },
        });
      }

      // Fallback model `gemini-3.1-flash-lite` succeeds!
      if (urlStr.includes("models/gemini-3.1-flash-lite:generateContent")) {
        // Distinguish OCR call (contains inline_data) vs Grader / Rubric call
        if (bodyText.includes("inline_data")) {
          const ocrJson = {
            student_name_detected: "Lê Hoàng Nam",
            questions: [
              {
                question_id: "Câu 1",
                question_text: "Giải 2x + 4 = 10",
                confidence: 0.97,
                lines: [
                  {
                    line_no: 1,
                    page_no: 1,
                    raw_text: "SCRATCH_WRONG_LINE_999 = 0",
                    latex: "2x = 999",
                    line_type: "scratch",
                    is_strikethrough: true,
                    confidence: 0.88,
                  },
                  {
                    line_no: 2,
                    page_no: 1,
                    raw_text: "2x + 4 = 10",
                    latex: "2x + 4 = 10",
                    line_type: "equation",
                    is_strikethrough: false,
                    confidence: 0.98,
                  },
                  {
                    line_no: 3,
                    page_no: 1,
                    raw_text: "2x = 6 <=> x = 3",
                    latex: "2x = 6 \\Leftrightarrow x = 3",
                    line_type: "equation",
                    is_strikethrough: false,
                    confidence: 0.97,
                  },
                ],
              },
            ],
          };
          return new Response(
            JSON.stringify({
              candidates: [{ content: { parts: [{ text: JSON.stringify(ocrJson) }] } }],
              usageMetadata: { totalTokenCount: 420 },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        if (bodyText.includes("ExamRubric")) {
          const rubricJson = {
            title: "Đề Toán 9 Giữa Kỳ",
            grade: 9,
            total_points: 10,
            questions: [
              {
                question_id: "Câu 1",
                question_text: "Giải phương trình $2x + 4 = 10$",
                max_score: 10,
                criteria: [
                  { criterion_id: "Q1_C1", name: "Biến đổi", max_points: 6, required_logic: "2x = 6" },
                  { criterion_id: "Q1_C2", name: "Kết luận", max_points: 4, required_logic: "x = 3" },
                ],
              },
            ],
          };
          return new Response(
            JSON.stringify({
              candidates: [{ content: { parts: [{ text: JSON.stringify(rubricJson) }] } }],
              usageMetadata: { totalTokenCount: 300 },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }

        // Grader response intentionally returns inflated 10-point scale (6 + 4 = 10) for a 2.5-point rubric!
        const graderJson = {
          questions: [
            {
              question_id: "Câu 1",
              max_score: 10.0,
              suggested_score: 10.0,
              confidence: 0.96,
              confidence_badge: "green",
              needs_review: false,
              teacher_summary_comment: "Lời giải hoàn chỉnh.",
              criteria_evaluations: [
                { criterion_id: "C1", name: "Biến đổi", earned_points: 6.0, max_points: 6.0, status: "passed", feedback: "Đúng" },
                { criterion_id: "C2", name: "Kết luận", earned_points: 4.0, max_points: 4.0, status: "passed", feedback: "Đúng" },
              ],
            },
          ],
        };
        return new Response(
          JSON.stringify({
            candidates: [{ content: { parts: [{ text: JSON.stringify(graderJson) }] } }],
            usageMetadata: { totalTokenCount: 380 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      // OpenRouter mock endpoint (`sk-or-`)
      if (urlStr === "https://openrouter.ai/api/v1/chat/completions") {
        return new Response(
          JSON.stringify({
            model: "openai/gpt-4o-mini",
            choices: [
              {
                message: {
                  content: JSON.stringify({
                    question_id: "Câu 1",
                    max_score: 2.0,
                    suggested_score: 2.0,
                    confidence: 0.95,
                    confidence_badge: "green",
                    teacher_summary_comment: "Chấm lại qua OpenRouter thành công.",
                    criteria_evaluations: [
                      { criterion_id: "C1", name: "Giải đúng", earned_points: 2.0, max_points: 2.0, status: "passed", feedback: "Tốt" },
                    ],
                  }),
                },
              },
            ],
            usage: { total_tokens: 190 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      return new Response("Unexpected upstream URL", { status: 500 });
    };

    try {
      // 1) Grade submission via Gemini fallback chain (`gemini-3-flash-preview` 429 -> `gemini-3.1-flash-lite` 200)
      const gradeRes = await callGateway(env, "/v1/ai/grade-submission", {
        method: "POST",
        headers: { "CF-Connecting-IP": "203.0.113.88", "X-Device-Id": "dev_gemini_live_01" },
        body: {
          pages: [{ page_no: 1, mime_type: "image/jpeg", base64: "data:image/jpeg;base64,dGVzdGltZw==" }],
          rubric: {
            exam_id: "EXAM_25",
            title: "Câu 2.5 điểm",
            grade: 9,
            total_points: 2.5,
            questions: [
              {
                question_id: "Câu 1",
                question_text: "Giải 2x + 4 = 10",
                max_score: 2.5,
                criteria: [
                  { criterion_id: "C1", name: "Biến đổi", max_points: 1.5 },
                  { criterion_id: "C2", name: "Kết luận", max_points: 1.0 },
                ],
              },
            ],
          },
        },
      });
      assert.equal(gradeRes.status, 200);
      const gp = gradeRes.json as unknown as GradingPayload;
      assert.equal(gp.detected_student_name, "Lê Hoàng Nam");
      assert.equal(gp.telemetry.model, "gemini-3.1-flash-lite");
      assert.equal(gp.telemetry.total_tokens, 800);
      // Verify `fitResultToMax` scaled 10.0 down to 2.5 (1.5 + 1.0)!
      assert.equal(gp.question_results[0]!.max_score, 2.5);
      assert.equal(gp.question_results[0]!.suggested_score, 2.5);
      assert.equal(gp.ai_total_score, 2.5);

      // Verify strikethrough line `SCRATCH_WRONG_LINE_999` was filtered out of Agent 2 prompt!
      const graderBody = capturedPromptBodies[capturedPromptBodies.length - 1] || "";
      assert.equal(graderBody.includes("SCRATCH_WRONG_LINE_999"), false);
      assert.ok(calledUrls.some((u) => u.includes("gemini-3-flash-preview")));
      assert.ok(calledUrls.some((u) => u.includes("gemini-3.1-flash-lite")));

      // 2) Extract rubric via Gemini
      const extRes = await callGateway(env, "/v1/ai/extract-rubric", {
        method: "POST",
        headers: { "CF-Connecting-IP": "203.0.113.88", "X-Device-Id": "dev_gemini_live_01" },
        body: { exam_text: "Câu 1: Giải phương trình 2x + 4 = 10", grade: 9, total_points: 10 },
      });
      assert.equal(extRes.status, 200);
      assert.equal((extRes.json as Record<string, unknown>).title, "Đề Toán 9 Giữa Kỳ");

      // 3) Switch override key to OpenRouter (`sk-or-`) and call `POST /v1/ai/regrade-question`
      await callGateway(env, "/v1/admin/settings", {
        method: "PUT",
        headers: { "X-Admin-Token": "adm_super_secret_2026" },
        body: { ai_provider: "openrouter", ai_api_key_override: "sk-or-v1-testopenrouterkey" },
      });

      const regradeRes = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: { "CF-Connecting-IP": "203.0.113.88", "X-Device-Id": "dev_gemini_live_01" },
        body: {
          question_id: "Câu 1",
          lines: [
            {
              line_no: 1,
              page_no: 1,
              raw_text: "2x + 4 = 10 <=> x = 3",
              latex: "2x + 4 = 10 \\Leftrightarrow x = 3",
              line_type: "equation",
              is_strikethrough: false,
              confidence: 0.99,
            },
          ],
          question_rubric: {
            question_id: "Câu 1",
            question_text: "Giải 2x + 4 = 10",
            max_score: 2.0,
            criteria: [{ criterion_id: "C1", name: "Giải đúng", max_points: 2.0 }],
          },
        },
      });
      assert.equal(regradeRes.status, 200);
      const rg = regradeRes.json as Record<string, unknown>;
      assert.equal(rg.suggested_score, 2.0);
      assert.equal((rg.telemetry as Record<string, unknown>).provider, "openrouter");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  // ==========================================================================
  // Test 15: Unconfigured `ADMIN_API_TOKEN` -> `503 E008` Without Burning Rate Limit
  // ==========================================================================
  it("15. returns 503 E008 when ADMIN_API_TOKEN is empty/unconfigured without recording auth failures", async () => {
    const envNoAdmin = createTestEnv({ ADMIN_API_TOKEN: "   " });
    const adminCallerIp = "203.0.113.200";

    for (let i = 0; i < 15; i++) {
      const res = await callGateway(envNoAdmin, "/v1/admin/overview", {
        headers: {
          "CF-Connecting-IP": adminCallerIp,
          "X-Device-Id": "dev_admin_probe",
          "X-Admin-Token": `attempt_${i}`,
        },
      });
      assert.equal(res.status, 503);
      const payload = res.json as Record<string, unknown>;
      assert.equal(payload.error_code, "E008");
      assert.ok(String(payload.message).includes("ADMIN_API_TOKEN"));
    }

    // Verify zero auth failures were recorded against the caller!
    assert.equal(checkRateLimited(adminCallerIp, "dev_admin_probe").limited, false);
  });

  // ==========================================================================
  // Test 16: 8MB Request Body Cap (`413 E001`) & Internal `_sec` Field Stripping
  // ==========================================================================
  it("16. rejects payloads exceeding 8MB with 413 E001 and never leaks internal _sec/http_status fields", async () => {
    const env = createTestEnv();

    // 1) Fast rejection via Content-Length > 8MB header
    const headerOversizedReq = new Request(
      "https://edumark-edge.workers.dev/v1/ai/grade-submission",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Content-Length": String(8 * 1024 * 1024 + 1024),
          "CF-Connecting-IP": "203.0.113.15",
          "X-Device-Id": "dev_upload_test",
        },
        body: JSON.stringify({ pages: [{ page_no: 1, base64: "dGVzdA==" }] }),
      },
    );
    const rHeader = await handleRequest(headerOversizedReq, env);
    assert.equal(rHeader.status, 413);
    const jHeader = (await rHeader.json()) as Record<string, unknown>;
    assert.equal(jHeader.error_code, "E001");

    // 2) Rejection when actual raw text > 8MB without Content-Length header
    const hugeBase64 = "A".repeat(8 * 1024 * 1024 + 128);
    const rawOversized = await callGateway(env, "/v1/ai/grade-submission", {
      method: "POST",
      headers: {
        "CF-Connecting-IP": "203.0.113.15",
        "X-Device-Id": "dev_upload_test",
      },
      body: `{"pages":[{"page_no":1,"base64":"${hugeBase64}"}]}`,
    });
    assert.equal(rawOversized.status, 413);
    assert.equal((rawOversized.json as Record<string, unknown>).error_code, "E001");

    // 3) Verify public /v1/access/check and /v1/access/activate strip `_sec` & `http_status`
    const chk = await callGateway(env, "/v1/access/check?register=false", {
      headers: { "CF-Connecting-IP": "203.0.113.15", "X-Device-Id": "dev_upload_test" },
    });
    assert.equal(chk.status, 200);
    assert.equal("_sec" in (chk.json as Record<string, unknown>), false);
    assert.equal("http_status" in (chk.json as Record<string, unknown>), false);
  });

  // ==========================================================================
  // Test 17: 2-Tier Rate Limiter IP Cap on Device Rotation + Passive Check Non-Burn + O(1) Eviction
  // ==========================================================================
  it("17. enforces Tier-2 IP cap (60/60s) against X-Device-Id rotation while passive GET /v1/access/check?register=false never burns quota", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { require_access_key: true },
    });
    await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-SCHOOL", owner_name: "Tổ Toán", max_devices: 10 },
    });

    const passiveIp = "198.51.100.77";
    // 1) Passive status polling (`register=false`) with stale/wrong key 25 times MUST NOT burn failure quota!
    for (let i = 0; i < 25; i++) {
      const poll = await callGateway(env, "/v1/access/check?register=false", {
        headers: {
          "CF-Connecting-IP": passiveIp,
          "X-Device-Id": "dev_passive_teacher",
          "X-Access-Key": "STALE-OLD-KEY",
        },
      });
      assert.equal(poll.status, 200);
      assert.equal((poll.json as Record<string, unknown>).allowed, false);
    }
    // Teacher can immediately activate with valid key (not rate-limited!)
    const okAfterPassive = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": passiveIp },
      body: { device_id: "dev_passive_teacher", access_key: "GV-SCHOOL" },
    });
    assert.equal(okAfterPassive.status, 200);

    // 2) Attacker rotates 60 distinct `device_id`s from one IP -> hits Tier-2 IP cap on 60th attempt!
    const rotatorIp = "198.51.100.188";
    for (let i = 0; i < 59; i++) {
      const r = await callGateway(env, "/v1/access/activate", {
        method: "POST",
        headers: { "CF-Connecting-IP": rotatorIp },
        body: {
          device_id: `dev_rot_${String(i).padStart(3, "0")}`,
          access_key: `BADKEY-${i}`,
        },
      });
      assert.equal(r.status, 403);
    }

    const r60 = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": rotatorIp },
      body: { device_id: "dev_rot_060", access_key: "BADKEY-60" },
    });
    assert.equal(r60.status, 429);
    assert.equal((r60.json as Record<string, unknown>).error_code, "E010");

    // Passive check on already-rate-limited IP still reports 429 E010!
    const passiveAfterLimit = await callGateway(env, "/v1/access/check?register=false", {
      headers: { "CF-Connecting-IP": rotatorIp, "X-Device-Id": "dev_rot_999" },
    });
    assert.equal(passiveAfterLimit.status, 429);
    assert.equal((passiveAfterLimit.json as Record<string, unknown>).error_code, "E010");

    // 3) O(1) FIFO eviction safety past 4096 keys
    clearRateLimitState();
    for (let i = 0; i < 4105; i++) {
      recordAuthFailure(`10.0.${Math.floor(i / 256)}.${i % 256}`, `dev_evict_${i}`, 1_000_000);
    }
    // Earliest bucket (i = 0 -> 10.0.0.0) was evicted cleanly in O(1), newest remains tracked
    assert.equal(checkRateLimited("10.0.16.8", "dev_evict_4104", 1_000_000).limited, false);
  });

  // ==========================================================================
  // Test 18: Orphan Device Cleanup on Access Key Delete & O(1) Audit Log Trim
  // ==========================================================================
  it("18. deletes bound registered_devices when deleting an Access Key and frees device seats immediately", async () => {
    const env = createTestEnv();
    const adminHdr = { "X-Admin-Token": "adm_super_secret_2026" };

    await callGateway(env, "/v1/admin/settings", {
      method: "PUT",
      headers: adminHdr,
      body: { device_limit_enabled: true, global_max_devices: 2, require_access_key: true },
    });

    const k1Res = await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-DEL01", owner_name: "Cô Thảo", max_devices: 2 },
    });
    const key1Id = String((k1Res.json as Record<string, unknown>).key_id);

    await callGateway(env, "/v1/admin/access-keys", {
      method: "POST",
      headers: adminHdr,
      body: { code: "GV-STAY02", owner_name: "Thầy Nam", max_devices: 2 },
    });

    // Activate 2 devices bound to GV-DEL01 (filling global_max_devices = 2)
    for (const devId of ["dev_orphan_a", "dev_orphan_b"]) {
      const act = await callGateway(env, "/v1/access/activate", {
        method: "POST",
        headers: { "CF-Connecting-IP": "203.0.113.60" },
        body: { device_id: devId, access_key: "GV-DEL01" },
      });
      assert.equal(act.status, 200);
    }

    // Delete GV-DEL01 WITHOUT any query flag -> must clean up both bound devices automatically!
    const delKeyRes = await callGateway(env, `/v1/admin/access-keys/${key1Id}`, {
      method: "DELETE",
      headers: adminHdr,
    });
    assert.equal(delKeyRes.status, 200);
    const delJson = delKeyRes.json as Record<string, unknown>;
    assert.equal(delJson.deleted, true);
    assert.equal(delJson.key_id, key1Id);
    assert.equal(delJson.revoked_devices, 2);

    // Verify bound devices are completely removed from registered_devices (no longer active!)
    const devsList = await callGateway(env, "/v1/admin/devices", { headers: adminHdr });
    assert.equal((devsList.json as unknown[]).length, 0);

    // Verify GV-STAY02 can immediately register 2 new devices because global seats were freed!
    const newAct = await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.61" },
      body: { device_id: "dev_fresh_after_delete", access_key: "GV-STAY02" },
    });
    assert.equal(newAct.status, 200);
    assert.equal((newAct.json as Record<string, unknown>).device_status, "active");

    // Verify O(1) PK seek audit log trim bounds access_audit_logs to 1000 newest entries
    await env.DB.exec(
      `WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM seq WHERE x < 1005)
       INSERT INTO access_audit_logs (client_ip, device_id, access_key_code, path, action, reason, created_at)
       SELECT '192.0.2.1', 'dev_seq', '', '/v1/access/activate', 'allowed', '', '2026-12-03T00:00:00Z' FROM seq;`,
    );
    await callGateway(env, "/v1/access/activate", {
      method: "POST",
      headers: { "CF-Connecting-IP": "203.0.113.61" },
      body: { device_id: "dev_fresh_after_delete", access_key: "GV-STAY02" },
    });
    const cntAfterTrim = await env.DB.prepare(
      "SELECT COUNT(*) AS cnt FROM access_audit_logs",
    ).first<{ cnt: number }>();
    assert.equal(Number(cntAfterTrim?.cnt ?? 0), 1000);
  });

  // ==========================================================================
  // Test 19: AI Contract Unwrapping (`regrade-question` & `extract-rubric`), Gemini `thought` Filter & `504 E006` Timeout
  // ==========================================================================
  it("19. unwraps nested LLM payloads for regradeSingleQuestion/extractExamRubric, filters Gemini thought parts, and maps AbortError to 504 E006", async () => {
    assert.equal(stripDataUrlPrefix("  dGVzdF9yYXdfYjY0  "), "dGVzdF9yYXdfYjY0");
    assert.equal(
      stripDataUrlPrefix("data:image/jpeg;base64,dGVzdF9kYXRhX3VybA=="),
      "dGVzdF9kYXRhX3VybA==",
    );

    const env = createTestEnv({ GEMINI_API_KEY: "AIzaSyContractTestKey2026" });
    const originalFetch = globalThis.fetch;
    let mode:
      | "regrade_questions_arr"
      | "regrade_question_results_arr"
      | "regrade_question_result_obj"
      | "regrade_array_root"
      | "rubric_nested"
      | "exam_nested"
      | "abort_timeout" = "regrade_questions_arr";

    globalThis.fetch = async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => {
      if (mode === "abort_timeout") {
        const abortErr = new Error("The operation was aborted.");
        abortErr.name = "AbortError";
        throw abortErr;
      }

      if (mode === "regrade_question_results_arr") {
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    {
                      text: JSON.stringify({
                        question_results: [
                          {
                            question_id: "Câu 1b",
                            suggested_score: 1.5,
                            max_score: 1.5,
                            confidence_badge: "green",
                            needs_review: false,
                            review_reasons: [],
                            teacher_summary_comment: "Chính xác.",
                            criteria_evaluations: [
                              {
                                criterion_id: "C1",
                                name: "Giải đúng",
                                earned_points: 1.5,
                                max_points: 1.5,
                                status: "passed",
                                feedback: "Tốt",
                              },
                            ],
                          },
                        ],
                      }),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 120 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (mode === "regrade_question_result_obj") {
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    {
                      text: JSON.stringify({
                        question_result: {
                          question_id: "Câu 1c",
                          suggested_score: 1.0,
                          max_score: 1.0,
                          confidence_badge: "green",
                          needs_review: false,
                          review_reasons: [],
                          teacher_summary_comment: "Đúng hoàn toàn.",
                          criteria_evaluations: [
                            {
                              criterion_id: "C1",
                              name: "Kết quả",
                              earned_points: 1.0,
                              max_points: 1.0,
                              status: "passed",
                              feedback: "Đúng",
                            },
                          ],
                        },
                      }),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 110 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (mode === "exam_nested") {
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    {
                      text: JSON.stringify({
                        exam: {
                          exam_id: "EXAM_WRAP_10",
                          title: "Đề Ôn Tập Cuối Kỳ",
                          grade: 10,
                          total_points: 4.0,
                          questions: [
                            {
                              question_id: "Câu 1",
                              question_text: "Xét dấu tam thức bậc hai",
                              max_score: 4.0,
                              criteria: [
                                {
                                  criterion_id: "Q1_C1",
                                  name: "Tính biệt thức Delta",
                                  max_points: 4.0,
                                  required_logic: "Delta > 0",
                                },
                              ],
                            },
                          ],
                        },
                      }),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 140 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (mode === "regrade_questions_arr") {
        // Gemini 2.5/3 response with `{ thought: true }` block + nested `{ questions: [item] }` + inflated scale!
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    { thought: true, text: "Thinking step: let me check 2x + 4 = 10 -> x = 3..." },
                    {
                      text: JSON.stringify({
                        questions: [
                          {
                            question_id: "Câu 1",
                            points_earned: 8.0,
                            max_score: 10.0,
                            confidence_badge: "yellow",
                            needs_review: true,
                            review_reasons: ["Thiếu kết luận tập nghiệm"],
                            teacher_summary_comment: "Biến đổi đúng nhưng thiếu kết luận.",
                            criteria_evaluations: [
                              {
                                criterion_id: "C1",
                                name: "Biến đổi",
                                points_earned: 6.0,
                                max_points: 6.0,
                                status: "passed",
                                feedback: "Đúng",
                              },
                              {
                                criterion_id: "C2",
                                name: "Kết luận",
                                points_earned: 2.0,
                                max_points: 4.0,
                                status: "partial",
                                feedback: "Thiếu S = {3}",
                              },
                            ],
                          },
                        ],
                      }),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 250 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      if (mode === "regrade_array_root") {
        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    {
                      text: JSON.stringify([
                        {
                          question_id: "Câu 2",
                          suggested_score: 2.0,
                          max_score: 2.0,
                          confidence_badge: "green",
                          needs_review: false,
                          review_reasons: [],
                          teacher_summary_comment: "Đầy đủ và chính xác.",
                          criteria_evaluations: [
                            {
                              criterion_id: "C1",
                              name: "Toàn bộ",
                              earned_points: 2.0,
                              max_points: 2.0,
                              status: "passed",
                              feedback: "Đúng hoàn toàn",
                            },
                          ],
                        },
                      ]),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 180 },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }

      // `rubric_nested`: LLM wraps rubric inside `{ rubric: { ... } }`
      return new Response(
        JSON.stringify({
          candidates: [
            {
              content: {
                parts: [
                  { thought: true, text: "Analyzing exam text to build rubric..." },
                  {
                    text: JSON.stringify({
                      rubric: {
                        exam_id: "EXAM_NESTED_09",
                        title: "Đề Kiểm Tra Chương 3",
                        grade: 9,
                        total_points: 5.0,
                        questions: [
                          {
                            question_id: "Câu 1",
                            question_text: "Giải hệ phương trình bậc nhất hai ẩn",
                            max_score: 5.0,
                            allow_error_propagation: true,
                            criteria: [
                              {
                                criterion_id: "Q1_C1",
                                name: "Khử ẩn đúng",
                                description: "Cộng đại số khử y tìm x",
                                max_points: 3.0,
                                required_logic: "3x = 6 <=> x = 2",
                              },
                              {
                                criterion_id: "Q1_C2",
                                name: "Tìm ẩn còn lại và kết luận",
                                description: "Thay x = 2 tìm y = 1",
                                max_points: 2.0,
                                required_logic: "(x, y) = (2, 1)",
                              },
                            ],
                          },
                        ],
                      },
                    }),
                  },
                ],
              },
            },
          ],
          usageMetadata: { totalTokenCount: 310 },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    };

    try {
      const devHeaders = {
        "CF-Connecting-IP": "203.0.113.95",
        "X-Device-Id": "dev_contract_01",
      };

      // 1) Regrade unwraps `{ questions: [item] }`, ignores `{ thought: true }`, maps `points_earned` & clamps 8/10 -> 1.6/2.0!
      mode = "regrade_questions_arr";
      const rg1 = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: devHeaders,
        body: {
          question_id: "Câu 1",
          lines: [
            {
              line_no: 1,
              page_no: 1,
              raw_text: "2x + 4 = 10 <=> x = 3",
              latex: "2x + 4 = 10 \\Leftrightarrow x = 3",
              line_type: "equation",
              is_strikethrough: false,
              confidence: 0.98,
            },
          ],
          question_rubric: {
            question_id: "Câu 1",
            question_text: "Giải 2x + 4 = 10",
            max_score: 2.0,
            criteria: [
              { criterion_id: "C1", name: "Biến đổi", max_points: 1.2 },
              { criterion_id: "C2", name: "Kết luận", max_points: 0.8 },
            ],
          },
        },
      });
      assert.equal(rg1.status, 200);
      const rg1Json = rg1.json as unknown as QuestionGradingResult & {
        question_result: QuestionGradingResult;
      };
      assert.equal(rg1Json.question_id, "Câu 1");
      assert.equal(rg1Json.max_score, 2.0);
      assert.equal(rg1Json.suggested_score, 1.6);
      assert.equal(rg1Json.confidence_badge, "yellow");
      assert.equal(rg1Json.needs_review, true);
      assert.equal(rg1Json.teacher_summary_comment, "Biến đổi đúng nhưng thiếu kết luận.");
      assert.equal(rg1Json.criteria_evaluations.length, 2);
      assert.equal(rg1Json.criteria_evaluations[0]!.earned_points, 1.2);
      assert.equal(rg1Json.criteria_evaluations[1]!.earned_points, 0.4);
      assert.equal(rg1Json.question_result.suggested_score, 1.6);

      // 2) Regrade unwraps top-level array `[item]`
      mode = "regrade_array_root";
      const rg2 = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: devHeaders,
        body: {
          question_id: "Câu 2",
          lines: [
            {
              line_no: 1,
              page_no: 1,
              raw_text: "x = 5",
              latex: "x = 5",
              line_type: "conclusion",
              is_strikethrough: false,
              confidence: 0.99,
            },
          ],
          question_rubric: {
            question_id: "Câu 2",
            question_text: "Tìm x",
            max_score: 2.0,
            criteria: [],
          },
        },
      });
      assert.equal(rg2.status, 200);
      assert.equal((rg2.json as Record<string, unknown>).suggested_score, 2.0);

      // 2b) Regrade also unwraps `{ question_results: [item] }` and `{ question_result: item }`
      mode = "regrade_question_results_arr";
      const rgQrArr = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: devHeaders,
        body: {
          question_id: "Câu 1b",
          lines: [{ line_no: 1, page_no: 1, raw_text: "x = 2", latex: "x = 2", line_type: "conclusion", is_strikethrough: false, confidence: 0.99 }],
          question_rubric: { question_id: "Câu 1b", question_text: "Tìm x", max_score: 1.5, criteria: [] },
        },
      });
      assert.equal(rgQrArr.status, 200);
      assert.equal((rgQrArr.json as Record<string, unknown>).suggested_score, 1.5);

      mode = "regrade_question_result_obj";
      const rgQrObj = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: devHeaders,
        body: {
          question_id: "Câu 1c",
          lines: [{ line_no: 1, page_no: 1, raw_text: "y = 4", latex: "y = 4", line_type: "conclusion", is_strikethrough: false, confidence: 0.99 }],
          question_rubric: { question_id: "Câu 1c", question_text: "Tìm y", max_score: 1.0, criteria: [] },
        },
      });
      assert.equal(rgQrObj.status, 200);
      assert.equal((rgQrObj.json as Record<string, unknown>).suggested_score, 1.0);

      // 3) Extract rubric unwraps `{ rubric: { ... } }` and `{ exam: { ... } }` and populates top-level fields + `raw_rubric_text`
      mode = "rubric_nested";
      const ext = await callGateway(env, "/v1/ai/extract-rubric", {
        method: "POST",
        headers: devHeaders,
        body: {
          exam_text: "Câu 1 (5đ): Giải hệ phương trình bậc nhất hai ẩn",
          grade: 9,
          total_points: 5.0,
        },
      });
      assert.equal(ext.status, 200);
      const extJson = ext.json as Record<string, unknown>;
      assert.equal(extJson.exam_id, "EXAM_NESTED_09");
      assert.equal(extJson.title, "Đề Kiểm Tra Chương 3");
      assert.equal(extJson.exam_title, "Đề Kiểm Tra Chương 3");
      assert.equal(extJson.total_points, 5.0);
      assert.ok(typeof extJson.raw_rubric_text === "string" && extJson.raw_rubric_text.length > 0);
      const qs = extJson.questions as Array<Record<string, unknown>>;
      assert.equal(qs.length, 1);
      assert.equal(qs[0]!.allow_error_propagation, true);
      const crits = qs[0]!.criteria as Array<Record<string, unknown>>;
      assert.equal(crits[0]!.description, "Cộng đại số khử y tìm x");

      mode = "exam_nested";
      const extExam = await callGateway(env, "/v1/ai/extract-rubric", {
        method: "POST",
        headers: devHeaders,
        body: {
          exam_text: "Câu 1 (4đ): Xét dấu tam thức bậc hai",
          grade: 10,
          total_points: 4.0,
        },
      });
      assert.equal(extExam.status, 200);
      assert.equal((extExam.json as Record<string, unknown>).exam_id, "EXAM_WRAP_10");
      assert.equal((extExam.json as Record<string, unknown>).grade, 10);

      // 4) Upstream timeout AbortError -> 504 E006
      mode = "abort_timeout";
      const timeoutRes = await callGateway(env, "/v1/ai/regrade-question", {
        method: "POST",
        headers: devHeaders,
        body: {
          question_id: "Câu 1",
          lines: [
            {
              line_no: 1,
              page_no: 1,
              raw_text: "x = 3",
              latex: "x = 3",
              line_type: "conclusion",
              is_strikethrough: false,
              confidence: 0.99,
            },
          ],
        },
      });
      assert.equal(timeoutRes.status, 504);
      assert.equal((timeoutRes.json as Record<string, unknown>).error_code, "E006");
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});
