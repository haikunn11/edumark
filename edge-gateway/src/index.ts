/**
 * EduMark AI v1.0.0 — Serverless Edge Gateway Entrypoint (`src/index.ts`)
 * Cloudflare Worker + D1 SQLite ($0 Free Tier, 0 external runtime dependencies)
 */

import { evaluateAccess, getRawSecuritySettings } from "./access.ts";
import {
  extractExamRubric,
  gradeSubmissionPages,
  regradeSingleQuestion,
  resolveEffectiveAiConfig,
} from "./aiAgents.ts";
import {
  handleAdminOverview,
  handleClearAuditLogs,
  handleCreateAccessKey,
  handleCreateDevice,
  handleCreateIpRule,
  handleDeleteAccessKey,
  handleDeleteDevice,
  handleDeleteIpRule,
  handleGetAdminSettings,
  handleListAccessKeys,
  handleListAuditLogs,
  handleListDevices,
  handleListIpRules,
  handleRevokeAllDevices,
  handleUpdateAccessKey,
  handleUpdateAdminSettings,
  handleUpdateDevice,
  handleUpdateIpRule,
} from "./crud.ts";
import type {
  ActivateAccessRequest,
  Env,
  ExecutionContext,
  ExtractRubricRequest,
  GradeSubmissionRequest,
  RegradeQuestionRequest,
} from "./types.ts";
import { GatewayError } from "./types.ts";

export const CORS_HEADERS: Record<string, string> = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS",
  "Access-Control-Allow-Headers":
    "Content-Type, Authorization, X-Device-Id, X-Device-Name, X-Device-Platform, X-Access-Key, X-Admin-Token",
  "Access-Control-Max-Age": "86400",
};

export function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      ...CORS_HEADERS,
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

const MAX_BODY_BYTES = 8 * 1024 * 1024;
const BODY_TOO_LARGE_MESSAGE =
  "Dung lượng dữ liệu gửi lên vượt quá giới hạn 8MB. Vui lòng giảm số trang hoặc chụp lại.";

async function parseJsonBody<T = Record<string, unknown>>(
  req: Request,
  allowEmpty = false,
): Promise<T> {
  const contentLen = Number(req.headers.get("content-length") || "0");
  if (contentLen > MAX_BODY_BYTES) {
    throw new GatewayError(413, "E001", BODY_TOO_LARGE_MESSAGE);
  }
  const raw = await req.text();
  if (raw.length > MAX_BODY_BYTES) {
    throw new GatewayError(413, "E001", BODY_TOO_LARGE_MESSAGE);
  }
  if (!raw || !raw.trim()) {
    if (allowEmpty) return {} as T;
    throw new GatewayError(400, "E001", "Body JSON không được để trống.");
  }
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new GatewayError(400, "E001", "Body JSON phải là một đối tượng (JSON object).");
    }
    return parsed as T;
  } catch (err) {
    if (err instanceof GatewayError) throw err;
    throw new GatewayError(400, "E001", "Định dạng JSON trong body không hợp lệ.");
  }
}

function stripPublicDecisionFields(decision: Record<string, unknown>): Record<string, unknown> {
  const copy = { ...decision };
  delete copy.http_status;
  delete copy._sec;
  return copy;
}

export async function handleRequest(
  req: Request,
  env: Env,
  _ctx?: ExecutionContext,
): Promise<Response> {
  const method = req.method.toUpperCase();

  // 0. Handle CORS Preflight
  if (method === "OPTIONS") {
    return new Response(null, {
      status: 204,
      headers: CORS_HEADERS,
    });
  }

  const url = new URL(req.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";

  try {
    // ========================================================================
    // §3.1. Public Health & Access Gate Endpoints
    // ========================================================================
    if (method === "GET" && (path === "/health" || path === "/")) {
      const sec = await getRawSecuritySettings(env);
      const aiCfg = resolveEffectiveAiConfig(sec, env);
      return jsonResponse({
        status: "ok",
        service: "EduMark AI Edge Gateway",
        version: "1.1.0",
        ai_configured: aiCfg.configured,
        ai_provider: aiCfg.provider,
      });
    }

    if (method === "GET" && path === "/v1/access/check") {
      const regParam = (url.searchParams.get("register") || "false").trim().toLowerCase();
      const registerIfAllowed = regParam === "true" || regParam === "1";
      const decision = await evaluateAccess(req, env, {
        registerIfAllowed,
        logAudit: false,
        strictUnknownKey: false,
        path,
      });
      const status = decision.http_status === 429 ? 429 : 200;
      return jsonResponse(
        stripPublicDecisionFields(decision as unknown as Record<string, unknown>),
        status,
      );
    }

    if (method === "POST" && path === "/v1/access/activate") {
      const body = await parseJsonBody<ActivateAccessRequest>(req, true);
      const explicitKey = (body.access_key || req.headers.get("x-access-key") || "").trim();
      const decision = await evaluateAccess(req, env, {
        deviceId: body.device_id,
        deviceName: body.device_name,
        platform: body.platform,
        accessKey: body.access_key,
        registerIfAllowed: true,
        logAudit: true,
        strictUnknownKey: Boolean(explicitKey),
        path,
      });
      const status = decision.allowed ? 200 : decision.http_status;
      return jsonResponse(
        stripPublicDecisionFields(decision as unknown as Record<string, unknown>),
        status,
      );
    }

    // ========================================================================
    // §3.2. Protected AI Grading Endpoints (Gated by IP + 2-Tier Device Limit)
    // ========================================================================
    if (path.startsWith("/v1/ai/")) {
      const decision = await evaluateAccess(req, env, {
        registerIfAllowed: true,
        logAudit: true,
        strictUnknownKey: false,
        path,
      });
      if (!decision.allowed) {
        return jsonResponse(
          stripPublicDecisionFields(decision as unknown as Record<string, unknown>),
          decision.http_status,
        );
      }

      const sec = decision._sec ?? (await getRawSecuritySettings(env));

      if (method === "POST" && path === "/v1/ai/grade-submission") {
        const body = await parseJsonBody<GradeSubmissionRequest>(req, false);
        const result = await gradeSubmissionPages(body, sec, env);
        return jsonResponse(result, 200);
      }

      if (method === "POST" && path === "/v1/ai/regrade-question") {
        const body = await parseJsonBody<RegradeQuestionRequest>(req, false);
        const result = await regradeSingleQuestion(body, sec, env);
        return jsonResponse(result, 200);
      }

      if (method === "POST" && path === "/v1/ai/extract-rubric") {
        const body = await parseJsonBody<ExtractRubricRequest>(req, false);
        const result = await extractExamRubric(body, sec, env);
        return jsonResponse(result, 200);
      }

      throw new GatewayError(404, "E002", `Không tìm thấy endpoint AI '${path}'.`);
    }

    // ========================================================================
    // §3.3. Remote Admin CRUD Endpoints (`/v1/admin/*` — Requires X-Admin-Token)
    // ========================================================================
    if (path.startsWith("/v1/admin/")) {
      if (method === "GET" && path === "/v1/admin/overview") {
        return jsonResponse(await handleAdminOverview(req, env), 200);
      }

      if (method === "GET" && path === "/v1/admin/settings") {
        return jsonResponse(await handleGetAdminSettings(req, env), 200);
      }

      if (method === "PUT" && path === "/v1/admin/settings") {
        const body = await parseJsonBody<Record<string, unknown>>(req, false);
        return jsonResponse(await handleUpdateAdminSettings(req, env, body), 200);
      }

      // IP Rules CRUD
      if (path === "/v1/admin/ip-rules") {
        if (method === "GET") {
          return jsonResponse(await handleListIpRules(req, env), 200);
        }
        if (method === "POST") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleCreateIpRule(req, env, body), 201);
        }
      }
      const ipRuleMatch = /^\/v1\/admin\/ip-rules\/([^/]+)$/.exec(path);
      if (ipRuleMatch) {
        const ruleId = ipRuleMatch[1]!;
        if (method === "PATCH") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleUpdateIpRule(req, env, ruleId, body), 200);
        }
        if (method === "DELETE") {
          return jsonResponse(await handleDeleteIpRule(req, env, ruleId), 200);
        }
      }

      // Access Keys CRUD
      if (path === "/v1/admin/access-keys") {
        if (method === "GET") {
          return jsonResponse(await handleListAccessKeys(req, env), 200);
        }
        if (method === "POST") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleCreateAccessKey(req, env, body), 201);
        }
      }
      const accessKeyMatch = /^\/v1\/admin\/access-keys\/([^/]+)$/.exec(path);
      if (accessKeyMatch) {
        const keyId = accessKeyMatch[1]!;
        if (method === "PATCH") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleUpdateAccessKey(req, env, keyId, body), 200);
        }
        if (method === "DELETE") {
          return jsonResponse(await handleDeleteAccessKey(req, env, keyId), 200);
        }
      }

      // Devices CRUD (match static `/revoke-all` BEFORE `:deviceId`!)
      if (method === "POST" && path === "/v1/admin/devices/revoke-all") {
        const body = await parseJsonBody<Record<string, unknown>>(req, true);
        return jsonResponse(await handleRevokeAllDevices(req, env, body), 200);
      }
      if (path === "/v1/admin/devices") {
        if (method === "GET") {
          return jsonResponse(await handleListDevices(req, env), 200);
        }
        if (method === "POST") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleCreateDevice(req, env, body), 201);
        }
      }
      const deviceMatch = /^\/v1\/admin\/devices\/([^/]+)$/.exec(path);
      if (deviceMatch) {
        const deviceId = deviceMatch[1]!;
        if (method === "PATCH") {
          const body = await parseJsonBody<Record<string, unknown>>(req, false);
          return jsonResponse(await handleUpdateDevice(req, env, deviceId, body), 200);
        }
        if (method === "DELETE") {
          return jsonResponse(await handleDeleteDevice(req, env, deviceId), 200);
        }
      }

      // Audit Logs CRUD
      if (path === "/v1/admin/audit-logs") {
        if (method === "GET") {
          return jsonResponse(await handleListAuditLogs(req, env), 200);
        }
        if (method === "DELETE") {
          return jsonResponse(await handleClearAuditLogs(req, env), 200);
        }
      }

      throw new GatewayError(404, "E002", `Không tìm thấy endpoint quản trị '${path}'.`);
    }

    throw new GatewayError(404, "E002", `Không tìm thấy đường dẫn '${path}'.`);
  } catch (err) {
    if (err instanceof GatewayError) {
      return jsonResponse(
        {
          ...(err.payload || {}),
          error_code: err.errorCode,
          message: err.message,
        },
        err.statusCode,
      );
    }

    const message = err instanceof Error ? err.message : "Lỗi nội bộ trên Edge Gateway.";
    return jsonResponse(
      {
        error_code: "E008",
        message,
      },
      500,
    );
  }
}

export default {
  fetch: handleRequest,
};
