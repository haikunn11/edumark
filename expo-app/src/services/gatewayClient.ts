import {
  DEFAULT_APK_DOWNLOAD_URL,
  GEMINI_FALLBACK_MODELS,
  MAX_CAPTURE_PAGES,
} from '../core/config';
import {
  getDeviceDisplayName,
  getDevicePlatform,
  getOrCreateDeviceId,
  getSavedAccessKey,
  getSavedAdminToken,
  getSavedDemoMode,
  getSavedDirectApiKey,
  getSavedGatewayUrl,
  saveAccessKey,
} from '../core/deviceIdentity';
import { saveLocalSubmission } from '../core/localDb';
import {
  type AccessAuditLogDto,
  type AccessKeyDto,
  type AccessStatusResponse,
  type AdminOverviewDto,
  type CapturedPageDraft,
  type CriterionEvaluation,
  type DeviceStatus,
  type ExamRubric,
  type ExtractedLine,
  type ExtractedQuestion,
  GatewayApiError,
  type GradingTelemetry,
  type IpCheckMode,
  type IpRuleDto,
  type MathVerificationSummary,
  type QuestionGradingResult,
  type QuestionRubric,
  type RegisteredDeviceDto,
  type RubricCriterion,
  type SecuritySettingsDto,
  type SubmissionRecord,
} from '../core/types';
import { ensurePageBase64 } from './imagePrep';
import {
  fitResultToMax,
  verifyQuestionMath,
  verifyQuestionsMathAggregate,
} from './mathVerifier';

export { GatewayApiError } from '../core/types';

interface GatewayGradingPayload {
  detected_student_name?: string;
  extracted_questions?: ExtractedQuestion[];
  math_verification?: MathVerificationSummary;
  question_results?: QuestionGradingResult[];
  ai_total_score?: number;
  total_points?: number;
  needs_teacher_review?: boolean;
  telemetry?: GradingTelemetry;
}

interface PageUploadPayload {
  page_no: number;
  mime_type: string;
  base64: string;
}

function round2(n: number): number {
  if (!Number.isFinite(n)) {
    return 0;
  }
  return Math.round((n + Number.EPSILON) * 100) / 100;
}

function toBool(val: unknown, fallback = false): boolean {
  if (typeof val === 'boolean') {
    return val;
  }
  if (typeof val === 'number') {
    return val !== 0;
  }
  if (typeof val === 'string') {
    const s = val.trim().toLowerCase();
    if (s === '1' || s === 'true' || s === 'yes' || s === 'on') {
      return true;
    }
    if (s === '0' || s === 'false' || s === 'no' || s === 'off' || s === '') {
      return false;
    }
  }
  return fallback;
}

function createSubmissionId(): string {
  return `sub_${Date.now().toString(36)}_${Math.random().toString(16).slice(2, 8)}`;
}

function inferDefaultErrorCode(status: number, isAdminRoute: boolean): string {
  if (isAdminRoute && (status === 401 || status === 403)) {
    return 'E007';
  }
  if (status === 400) {
    return 'E001';
  }
  if (status === 404) {
    return 'E002';
  }
  if (status === 429) {
    return 'E010';
  }
  if (status === 503) {
    return 'E008';
  }
  if (status === 504) {
    return 'E006';
  }
  if (status === 403) {
    return 'E010';
  }
  return `HTTP_${status}`;
}

function defaultVietnameseErrorMessage(errorCode: string, status: number): string {
  switch (errorCode) {
    case 'E001':
      return 'Dữ liệu gửi lên không hợp lệ. Vui lòng kiểm tra lại thông tin.';
    case 'E002':
      return 'Không tìm thấy bản ghi yêu cầu trên máy chủ.';
    case 'E006':
      return 'Quá thời gian chờ phản hồi (90 giây). Vui lòng kiểm tra mạng và thử lại.';
    case 'E007':
      return 'Mã quản trị (Admin Token) không đúng hoặc chưa được nhập.';
    case 'E008':
      return 'Chưa cấu hình khóa AI trên Edge Gateway hoặc dịch vụ AI tạm thời gián đoạn.';
    case 'E009':
      return 'Địa chỉ IP mạng hiện tại đang bị chặn theo chính sách bảo mật.';
    case 'E010':
      return status === 429
        ? 'Nhập sai mã quá nhiều lần. Vui lòng đợi 60 giây rồi thử lại.'
        : 'Thiết bị chưa được cấp quyền hoặc đã vượt giới hạn số máy cho phép.';
    default:
      return `Yêu cầu tới Edge Gateway thất bại (HTTP ${status}).`;
  }
}

async function buildDeviceHeaders(extraAccessKey?: string): Promise<Record<string, string>> {
  const deviceId = await getOrCreateDeviceId();
  const deviceName = getDeviceDisplayName();
  const platform = getDevicePlatform();
  const savedAccessKey =
    extraAccessKey !== undefined ? extraAccessKey.trim().toUpperCase() : await getSavedAccessKey();

  const headers: Record<string, string> = {
    Accept: 'application/json',
    'Content-Type': 'application/json',
    'X-Device-Id': deviceId,
    'X-Device-Name': encodeURIComponent(deviceName),
    'X-Device-Platform': platform,
  };

  if (savedAccessKey) {
    headers['X-Access-Key'] = savedAccessKey;
  }

  return headers;
}

async function buildAdminHeaders(tokenOverride?: string): Promise<Record<string, string>> {
  const headers = await buildDeviceHeaders();
  const adminToken =
    tokenOverride !== undefined ? tokenOverride.trim() : await getSavedAdminToken();
  if (!adminToken) {
    throw new GatewayApiError(
      403,
      'E007',
      'Vui lòng nhập Admin Token để mở khóa phân hệ Quản trị.'
    );
  }
  headers['X-Admin-Token'] = adminToken;
  return headers;
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit,
  timeoutMs = 90_000,
  externalSignal?: AbortSignal
): Promise<Response> {
  if (externalSignal?.aborted) {
    throw new GatewayApiError(499, 'ABORTED', 'Đã hủy thao tác chấm bài.');
  }

  const controller = new AbortController();
  let timedOut = false;
  let canceledByUser = false;

  const onExternalAbort = () => {
    canceledByUser = true;
    controller.abort();
  };

  if (externalSignal) {
    externalSignal.addEventListener('abort', onExternalAbort, { once: true });
  }

  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    return await fetch(url, {
      ...init,
      signal: controller.signal,
    });
  } catch (err) {
    if (canceledByUser || externalSignal?.aborted) {
      throw new GatewayApiError(499, 'ABORTED', 'Đã hủy thao tác chấm bài.');
    }
    if (timedOut) {
      throw new GatewayApiError(
        504,
        'E006',
        'Quá thời gian chờ phản hồi (90 giây). Vui lòng kiểm tra mạng và thử lại.'
      );
    }
    throw err;
  } finally {
    clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
}

async function requestGatewayJson<T>(
  path: string,
  init: RequestInit & {
    isAdmin?: boolean;
    accessKeyOverride?: string;
    tokenOverride?: string;
    timeoutMs?: number;
    externalSignal?: AbortSignal;
  } = {}
): Promise<T> {
  const gatewayUrl = await getSavedGatewayUrl();
  if (!gatewayUrl) {
    throw new GatewayApiError(
      503,
      'E008',
      'Chưa cấu hình địa chỉ Edge Gateway URL trong mục Thiết bị.'
    );
  }

  const baseHeaders = init.isAdmin
    ? await buildAdminHeaders(init.tokenOverride)
    : await buildDeviceHeaders(init.accessKeyOverride);

  const mergedHeaders: Record<string, string> = {
    ...baseHeaders,
    ...((init.headers as Record<string, string> | undefined) ?? {}),
  };

  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  const fullUrl = `${gatewayUrl}${normalizedPath}`;
  const isAiEndpoint = normalizedPath.startsWith('/v1/ai/');
  const timeoutMs = init.timeoutMs ?? (isAiEndpoint ? 90_000 : 30_000);

  let response: Response;
  try {
    response = await fetchWithTimeout(
      fullUrl,
      {
        method: init.method ?? 'GET',
        headers: mergedHeaders,
        body: init.body,
      },
      timeoutMs,
      init.externalSignal ?? (init.signal ?? undefined)
    );
  } catch (err) {
    if (err instanceof GatewayApiError) {
      throw err;
    }
    const detailMsg = err instanceof Error ? err.message : String(err);
    throw new GatewayApiError(
      0,
      'NETWORK_ERROR',
      `Không kết nối được tới Edge Gateway (${gatewayUrl}). Chi tiết: ${detailMsg}`
    );
  }

  const rawText = await response.text();
  let parsed: Record<string, unknown> = {};
  if (rawText) {
    try {
      const jsonVal = JSON.parse(rawText) as unknown;
      if (jsonVal && typeof jsonVal === 'object' && !Array.isArray(jsonVal)) {
        parsed = jsonVal as Record<string, unknown>;
      } else {
        parsed = { data: jsonVal };
      }
    } catch {
      parsed = { raw: rawText };
    }
  }

  if (!response.ok) {
    const errorCode =
      (typeof parsed.error_code === 'string' && parsed.error_code.trim()) ||
      (typeof parsed.code === 'string' && parsed.code.trim()) ||
      inferDefaultErrorCode(response.status, Boolean(init.isAdmin));

    const message =
      (typeof parsed.message === 'string' && parsed.message.trim()) ||
      (typeof parsed.error === 'string' && parsed.error.trim()) ||
      (typeof parsed.detail === 'string' && parsed.detail.trim()) ||
      defaultVietnameseErrorMessage(errorCode, response.status);

    throw new GatewayApiError(response.status, errorCode, message, parsed);
  }

  if ('data' in parsed && Object.keys(parsed).length === 1) {
    return parsed.data as T;
  }
  return parsed as unknown as T;
}

function normalizeAccessStatus(
  raw: Record<string, unknown>,
  fallbackDeviceId: string
): AccessStatusResponse {
  const modeRaw = String(raw.ip_check_mode ?? 'blacklist');
  const ipCheckMode: IpCheckMode =
    modeRaw === 'off' || modeRaw === 'whitelist' || modeRaw === 'blacklist'
      ? modeRaw
      : 'blacklist';

  const statusRaw = String(raw.device_status ?? 'unregistered');
  const deviceStatus: DeviceStatus =
    statusRaw === 'active' ||
    statusRaw === 'blocked' ||
    statusRaw === 'pending' ||
    statusRaw === 'bypass' ||
    statusRaw === 'unregistered'
      ? statusRaw
      : 'unregistered';

  return {
    allowed: toBool(raw.allowed, false),
    ip_allowed: toBool(raw.ip_allowed, true),
    device_allowed: toBool(raw.device_allowed, false),
    client_ip: String(raw.client_ip ?? ''),
    ip_check_mode: ipCheckMode,
    device_id: String(raw.device_id || fallbackDeviceId),
    device_status: deviceStatus,
    active_devices: Number(raw.active_devices ?? 0) || 0,
    max_devices: Number(raw.max_devices ?? 10) || 10,
    device_limit_enabled: toBool(raw.device_limit_enabled, true),
    require_access_key: toBool(raw.require_access_key, false),
    access_key_valid: toBool(raw.access_key_valid, true),
    apk_download_url: String(raw.apk_download_url || DEFAULT_APK_DOWNLOAD_URL),
    expo_project_url: String(raw.expo_project_url ?? ''),
    error_code: String(raw.error_code ?? ''),
    message: String(raw.message ?? ''),
  };
}

function normalizeSecuritySettings(raw: Record<string, unknown>): SecuritySettingsDto {
  const modeRaw = String(raw.ip_check_mode ?? 'blacklist');
  const ipCheckMode: IpCheckMode =
    modeRaw === 'off' || modeRaw === 'whitelist' || modeRaw === 'blacklist'
      ? modeRaw
      : 'blacklist';

  const provRaw = String(raw.ai_provider ?? 'gemini');
  const aiProvider: SecuritySettingsDto['ai_provider'] =
    provRaw === 'openai' || provRaw === 'openrouter' ? provRaw : 'gemini';

  return {
    ip_check_mode: ipCheckMode,
    device_limit_enabled: toBool(raw.device_limit_enabled, true),
    global_max_devices: Number(raw.global_max_devices ?? 10) || 10,
    require_access_key: toBool(raw.require_access_key, false),
    require_device_approval: toBool(raw.require_device_approval, false),
    ai_provider: aiProvider,
    ai_api_key_override:
      typeof raw.ai_api_key_override === 'string' ? raw.ai_api_key_override : undefined,
    vision_model: String(raw.vision_model || 'gemini-3-flash-preview'),
    reasoning_model: String(raw.reasoning_model || 'gemini-3-flash-preview'),
    apk_download_url: String(raw.apk_download_url || DEFAULT_APK_DOWNLOAD_URL),
    expo_project_url: String(raw.expo_project_url ?? ''),
    updated_at: typeof raw.updated_at === 'string' ? raw.updated_at : undefined,
  };
}

function normalizeIpRule(raw: Record<string, unknown>): IpRuleDto {
  return {
    rule_id: String(raw.rule_id ?? ''),
    ip_or_cidr: String(raw.ip_or_cidr ?? ''),
    rule_type: raw.rule_type === 'allow' ? 'allow' : 'block',
    label: String(raw.label ?? ''),
    is_active: toBool(raw.is_active, true),
    expires_at: String(raw.expires_at ?? ''),
    hit_count: Number(raw.hit_count ?? 0) || 0,
    last_hit_at: typeof raw.last_hit_at === 'string' ? raw.last_hit_at : undefined,
    created_at: typeof raw.created_at === 'string' ? raw.created_at : undefined,
  };
}

function normalizeAccessKey(raw: Record<string, unknown>): AccessKeyDto {
  return {
    key_id: String(raw.key_id ?? ''),
    code: String(raw.code ?? ''),
    owner_name: String(raw.owner_name ?? ''),
    max_devices: Number(raw.max_devices ?? 2) || 2,
    active_device_count:
      raw.active_device_count !== undefined ? Number(raw.active_device_count) || 0 : undefined,
    allowed_cidr: String(raw.allowed_cidr ?? ''),
    is_active: toBool(raw.is_active, true),
    expires_at: String(raw.expires_at ?? ''),
    note: String(raw.note ?? ''),
    created_at: typeof raw.created_at === 'string' ? raw.created_at : undefined,
  };
}

function normalizeRegisteredDevice(raw: Record<string, unknown>): RegisteredDeviceDto {
  const statusRaw = String(raw.status ?? 'active');
  const status: RegisteredDeviceDto['status'] =
    statusRaw === 'blocked' || statusRaw === 'pending' ? statusRaw : 'active';
  return {
    device_id: String(raw.device_id ?? ''),
    access_key_id: String(raw.access_key_id ?? ''),
    access_key_code: typeof raw.access_key_code === 'string' ? raw.access_key_code : undefined,
    owner_name: typeof raw.owner_name === 'string' ? raw.owner_name : undefined,
    device_name: String(raw.device_name || 'Thiết bị di động'),
    platform: String(raw.platform || 'unknown'),
    first_ip: String(raw.first_ip ?? ''),
    last_ip: String(raw.last_ip ?? ''),
    status,
    request_count: Number(raw.request_count ?? 0) || 0,
    created_at: String(raw.created_at ?? ''),
    last_seen_at: String(raw.last_seen_at ?? ''),
  };
}

function normalizeAuditLog(raw: Record<string, unknown>): AccessAuditLogDto {
  return {
    log_id: Number(raw.log_id ?? 0) || 0,
    client_ip: String(raw.client_ip ?? ''),
    device_id: String(raw.device_id ?? ''),
    access_key_code: String(raw.access_key_code ?? ''),
    path: String(raw.path ?? ''),
    action: String(raw.action ?? ''),
    reason: String(raw.reason ?? ''),
    created_at: String(raw.created_at ?? ''),
  };
}

function unwrapArray(raw: unknown, candidateKeys: string[]): Record<string, unknown>[] {
  if (Array.isArray(raw)) {
    return raw as Record<string, unknown>[];
  }
  if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>;
    for (const key of candidateKeys) {
      if (Array.isArray(obj[key])) {
        return obj[key] as Record<string, unknown>[];
      }
    }
  }
  return [];
}

function unwrapObject(raw: unknown, candidateKeys: string[]): Record<string, unknown> {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>;
    for (const key of candidateKeys) {
      const inner = obj[key];
      if (inner && typeof inner === 'object' && !Array.isArray(inner)) {
        return inner as Record<string, unknown>;
      }
    }
    return obj;
  }
  return {};
}

// ---------------------------------------------------------------------------
// Direct Personal Gemini Key Mode (Standalone On-Device Swarm 2-Agent)
// ---------------------------------------------------------------------------

function repairLatexJsonBackslashes(input: string): string {
  const latexCmdRe =
    /^(?:frac|forall|text|times|to|tau|theta|tan|triangle|therefore|neq|nu|nabla|notin|not|begin|beta|boxed|bar|binom|bot|big|bmod|right|rightarrow|rho|radical|rangle)\b/;
  let out = '';
  let i = 0;
  const n = input.length;

  while (i < n) {
    const ch = input[i];
    if (ch === '\\' && i + 1 < n) {
      const nxt = input[i + 1];
      if (nxt === '"' || nxt === '\\' || nxt === '/') {
        out += ch + nxt;
        i += 2;
        continue;
      }
      if (nxt === 'u' && i + 5 < n && /^[0-9a-fA-F]{4}$/.test(input.slice(i + 2, i + 6))) {
        out += input.slice(i, i + 6);
        i += 6;
        continue;
      }
      if (nxt === 'b' || nxt === 'f' || nxt === 'n' || nxt === 'r' || nxt === 't') {
        if (latexCmdRe.test(input.slice(i + 1, i + 14))) {
          out += '\\\\';
          i += 1;
          continue;
        }
        out += ch + nxt;
        i += 2;
        continue;
      }
      out += '\\\\';
      i += 1;
      continue;
    }
    out += ch;
    i += 1;
  }
  return out;
}

function parseAiJsonObject(rawText: string): Record<string, unknown> {
  let cleaned = (rawText ?? '').trim();
  if (cleaned.startsWith('```')) {
    cleaned = cleaned.replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '').trim();
  }

  const tryParse = (candidate: string): Record<string, unknown> | null => {
    try {
      const val = JSON.parse(candidate) as unknown;
      if (Array.isArray(val) && val.length > 0 && typeof val[0] === 'object' && val[0] !== null) {
        return val[0] as Record<string, unknown>;
      }
      if (val && typeof val === 'object' && !Array.isArray(val)) {
        return val as Record<string, unknown>;
      }
    } catch {
      return null;
    }
    return null;
  };

  const direct = tryParse(cleaned);
  if (direct) {
    return direct;
  }

  const repaired = repairLatexJsonBackslashes(cleaned);
  const fromRepaired = tryParse(repaired);
  if (fromRepaired) {
    return fromRepaired;
  }

  const firstBrace = repaired.indexOf('{');
  const lastBrace = repaired.lastIndexOf('}');
  if (firstBrace >= 0 && lastBrace > firstBrace) {
    const sliced = tryParse(repaired.slice(firstBrace, lastBrace + 1));
    if (sliced) {
      return sliced;
    }
  }

  throw new GatewayApiError(
    502,
    'E008',
    'Phản hồi từ mô hình AI không đúng cấu trúc JSON hợp lệ.'
  );
}

async function callDirectGeminiJson(
  apiKey: string,
  parts: Array<Record<string, unknown>>,
  externalSignal?: AbortSignal
): Promise<{ json: Record<string, unknown>; tokens: number; model: string }> {
  let lastError: Error | null = null;

  for (const model of GEMINI_FALLBACK_MODELS) {
    const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(
      apiKey
    )}`;

    let resp: Response;
    try {
      resp = await fetchWithTimeout(
        endpoint,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            contents: [{ role: 'user', parts }],
            generationConfig: {
              temperature: 0.1,
              responseMimeType: 'application/json',
            },
          }),
        },
        90_000,
        externalSignal
      );
    } catch (err) {
      if (
        err instanceof GatewayApiError &&
        (err.errorCode === 'ABORTED' || err.errorCode === 'E006')
      ) {
        throw err;
      }
      lastError = err instanceof Error ? err : new Error(String(err));
      continue;
    }

    if (resp.status === 429 || resp.status === 503 || resp.status === 404) {
      lastError = new Error(`Model ${model} trả mã ${resp.status}`);
      continue;
    }

    const bodyText = await resp.text();
    if (!resp.ok) {
      throw new GatewayApiError(
        resp.status === 400 || resp.status === 401 || resp.status === 403 ? 403 : 503,
        'E008',
        `Khóa Gemini cá nhân báo lỗi (HTTP ${resp.status}). Vui lòng kiểm tra lại Direct API Key.`
      );
    }

    let rawResp: Record<string, unknown>;
    try {
      rawResp = JSON.parse(bodyText) as Record<string, unknown>;
    } catch {
      throw new GatewayApiError(502, 'E008', 'Không đọc được JSON trả về từ Gemini API.');
    }

    const candidates = Array.isArray(rawResp.candidates) ? rawResp.candidates : [];
    const firstCand = (candidates[0] ?? {}) as Record<string, unknown>;
    const content = (firstCand.content ?? {}) as Record<string, unknown>;
    const outParts = Array.isArray(content.parts) ? content.parts : [];
    const textPieces = outParts
      .filter(
        (p) =>
          p &&
          typeof p === 'object' &&
          !(p as Record<string, unknown>).thought &&
          typeof (p as Record<string, unknown>).text === 'string'
      )
      .map((p) => (p as Record<string, unknown>).text as string)
      .join('\n')
      .trim();

    const usage = (rawResp.usageMetadata ?? {}) as Record<string, unknown>;
    const totalTokens = Number(usage.totalTokenCount ?? 0) || 0;

    return {
      json: parseAiJsonObject(textPieces),
      tokens: totalTokens,
      model,
    };
  }

  throw new GatewayApiError(
    503,
    'E008',
    `Không thể gọi Gemini API trực tiếp: ${lastError?.message ?? 'Hết hạn mức hoặc mất kết nối mạng'}.`
  );
}

function normalizeExtractedQuestions(rawQuestions: unknown): ExtractedQuestion[] {
  if (!Array.isArray(rawQuestions)) {
    return [];
  }

  return rawQuestions.map((rq, qIdx) => {
    const qObj = (rq && typeof rq === 'object' ? rq : {}) as Record<string, unknown>;
    const rawLines = Array.isArray(qObj.lines) ? qObj.lines : [];
    const lines: ExtractedLine[] = rawLines.map((rl, lIdx) => {
      const lObj = (rl && typeof rl === 'object' ? rl : {}) as Record<string, unknown>;
      const rawType = String(lObj.line_type ?? 'equation');
      const lineType: ExtractedLine['line_type'] =
        rawType === 'equation' ||
        rawType === 'text' ||
        rawType === 'condition' ||
        rawType === 'conclusion' ||
        rawType === 'scratch' ||
        rawType === 'unknown'
          ? rawType
          : 'equation';
      const isStrike = toBool(lObj.is_strikethrough, lineType === 'scratch');

      return {
        line_no: Number(lObj.line_no ?? lIdx + 1) || lIdx + 1,
        page_no: Number(lObj.page_no ?? 1) || 1,
        raw_text: String(lObj.raw_text ?? ''),
        latex: String(lObj.latex ?? lObj.raw_text ?? ''),
        line_type: isStrike ? 'scratch' : lineType,
        is_strikethrough: isStrike,
        confidence:
          typeof lObj.confidence === 'number' && Number.isFinite(lObj.confidence)
            ? Math.max(0, Math.min(1, lObj.confidence))
            : 0.9,
      };
    });

    return {
      question_id: String(qObj.question_id || `Câu ${qIdx + 1}`).trim(),
      question_text: String(qObj.question_text ?? '').trim(),
      confidence:
        typeof qObj.confidence === 'number' && Number.isFinite(qObj.confidence)
          ? Math.max(0, Math.min(1, qObj.confidence))
          : 0.9,
      lines,
    };
  });
}

function normalizeQuestionGradingResult(
  raw: Record<string, unknown>,
  fallbackQid: string,
  targetMaxScore: number
): QuestionGradingResult {
  const badgeRaw = String(raw.confidence_badge ?? 'green');
  const badge: QuestionGradingResult['confidence_badge'] =
    badgeRaw === 'red' || badgeRaw === 'yellow' ? badgeRaw : 'green';

  const rawCrits = Array.isArray(raw.criteria_evaluations) ? raw.criteria_evaluations : [];
  const criteria: CriterionEvaluation[] = rawCrits.map((rc, idx) => {
    const cObj = (rc && typeof rc === 'object' ? rc : {}) as Record<string, unknown>;
    const stRaw = String(cObj.status ?? 'partial');
    const status: CriterionEvaluation['status'] =
      stRaw === 'passed' || stRaw === 'failed' ? stRaw : 'partial';
    return {
      criterion_id: String(cObj.criterion_id || `C${idx + 1}`),
      name: String(cObj.name || `Bước ${idx + 1}`),
      earned_points: Number(cObj.earned_points ?? cObj.score ?? 0) || 0,
      max_points: Number(cObj.max_points ?? cObj.max_score ?? 0) || 0,
      status,
      feedback: String(cObj.feedback ?? ''),
    };
  });

  const rawReasons = Array.isArray(raw.review_reasons)
    ? raw.review_reasons.map((r) => String(r)).filter((s) => s.length > 0)
    : [];

  const draft: QuestionGradingResult = {
    question_id: String(raw.question_id || fallbackQid).trim(),
    suggested_score: Number(raw.suggested_score ?? 0) || 0,
    max_score: Number(raw.max_score ?? targetMaxScore) || targetMaxScore,
    confidence_badge: badge,
    needs_review: toBool(raw.needs_review, badge === 'red'),
    review_reasons: rawReasons,
    teacher_summary_comment: String(raw.teacher_summary_comment ?? ''),
    criteria_evaluations: criteria,
  };

  return fitResultToMax(draft, targetMaxScore);
}

async function runDirectGeminiGradeSubmission(
  apiKey: string,
  pagePayloads: PageUploadPayload[],
  rubric: ExamRubric | null | undefined,
  studentNameHint?: string,
  externalSignal?: AbortSignal
): Promise<GatewayGradingPayload> {
  const t0 = Date.now();
  const ocrPrompt = `Bạn là chuyên gia OCR chữ viết tay bài thi học sinh Việt Nam (EduMark AI Agent 1).
Đọc trung thực 100% toàn bộ chữ viết tay trên các trang ảnh theo thứ tự trang.
Quy tắc bắt buộc:
1. Tách riêng từng câu hỏi ("Câu 1", "Câu 2a", ...) vào mảng "questions".
2. Không tự sửa lỗi sai của học sinh; bỏ qua điểm/nét bút đỏ của giáo viên.
3. Dòng bị học sinh gạch bỏ phải đặt "is_strikethrough": true và "line_type": "scratch".
4. Trả về JSON:
{
  "detected_student_name": "",
  "questions": [
    {
      "question_id": "Câu 1",
      "question_text": "",
      "confidence": 0.95,
      "lines": [
        { "line_no": 1, "page_no": 1, "raw_text": "", "latex": "", "line_type": "equation", "is_strikethrough": false, "confidence": 0.95 }
      ]
    }
  ]
}`;

  const ocrParts: Array<Record<string, unknown>> = [{ text: ocrPrompt }];
  for (const p of pagePayloads) {
    ocrParts.push({
      inline_data: {
        mime_type: p.mime_type,
        data: p.base64,
      },
    });
  }

  const ocrCall = await callDirectGeminiJson(apiKey, ocrParts, externalSignal);
  const ocrMs = Date.now() - t0;

  const extractedQuestions = normalizeExtractedQuestions(ocrCall.json.questions);
  const mathVerification = verifyQuestionsMathAggregate(extractedQuestions);

  const isAuto = !rubric || rubric.exam_id.toUpperCase() === 'AUTO';
  const totalPoints =
    rubric && Number.isFinite(rubric.total_points) && rubric.total_points > 0
      ? rubric.total_points
      : 10;

  const activeQuestionsForGrader = extractedQuestions.map((q) => ({
    question_id: q.question_id,
    question_text: q.question_text,
    confidence: q.confidence,
    active_lines: q.lines.filter((l) => !l.is_strikethrough && l.line_type !== 'scratch'),
  }));

  const t1 = Date.now();
  const graderPrompt = `Bạn là Giáo viên Chấm thi Tự luận Toán Việt Nam (EduMark AI Agent 2).
Hãy chấm từng bước bài làm của học sinh dựa trên dữ liệu OCR (đã lọc bỏ dòng gạch xóa) và kết quả kiểm chứng toán học.
- Chế độ barem: ${
    isAuto
      ? `AUTO (tự chia điểm hợp lý cho các câu sao cho tổng thang điểm = ${totalPoints})`
      : `BAREM CỐ ĐỊNH: ${JSON.stringify(rubric)}`
  }
- Kết quả Kiểm toán Toán học tất định: ${JSON.stringify(mathVerification)}
- Bài làm của học sinh: ${JSON.stringify(activeQuestionsForGrader)}
Quy tắc bắt buộc:
1. Hỗ trợ Error Propagation: nếu bước trên tính sai số nhưng bước dưới biến đổi đúng logic theo kết quả đó thì vẫn cho điểm phần phương pháp nếu phù hợp.
2. Tổng earned_points của các tiêu chí trong mỗi câu KHÔNG vượt quá max_score của câu đó.
3. Trả về JSON:
{
  "question_results": [
    {
      "question_id": "Câu 1",
      "suggested_score": 1.5,
      "max_score": 2.0,
      "confidence_badge": "green",
      "needs_review": false,
      "review_reasons": [],
      "teacher_summary_comment": "Nhận xét ngắn gọn tiếng Việt",
      "criteria_evaluations": [
        { "criterion_id": "C1", "name": "Bước 1", "earned_points": 1.5, "max_points": 2.0, "status": "partial", "feedback": "..." }
      ]
    }
  ]
}`;

  const graderCall = await callDirectGeminiJson(apiKey, [{ text: graderPrompt }], externalSignal);
  const gradingMs = Date.now() - t1;

  const rawResults = Array.isArray(graderCall.json.question_results)
    ? graderCall.json.question_results
    : [];

  const rubricMap = new Map<string, number>();
  if (!isAuto && rubric) {
    for (const rq of rubric.questions) {
      rubricMap.set(rq.question_id.trim().toLowerCase(), rq.max_score);
    }
  }

  const fallbackPerQuestion =
    rawResults.length > 0 ? round2(totalPoints / rawResults.length) : totalPoints;

  const normalizedResults: QuestionGradingResult[] = rawResults.map((item, idx) => {
    const rObj = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>;
    const qid = String(rObj.question_id || `Câu ${idx + 1}`).trim();
    const maxFromRubric = rubricMap.get(qid.toLowerCase());
    const targetMax =
      maxFromRubric !== undefined
        ? maxFromRubric
        : Number(rObj.max_score ?? fallbackPerQuestion) || fallbackPerQuestion;
    return normalizeQuestionGradingResult(rObj, qid, targetMax);
  });

  const sumScore = round2(
    Math.min(
      totalPoints,
      normalizedResults.reduce((acc, q) => acc + q.suggested_score, 0)
    )
  );
  const needsReview =
    normalizedResults.some((q) => q.needs_review || q.confidence_badge === 'red') ||
    mathVerification.invalid_transitions > 0;

  return {
    detected_student_name:
      (studentNameHint ?? '').trim() || String(ocrCall.json.detected_student_name ?? '').trim(),
    extracted_questions: extractedQuestions,
    math_verification: mathVerification,
    question_results: normalizedResults,
    ai_total_score: sumScore,
    total_points: totalPoints,
    needs_teacher_review: needsReview,
    telemetry: {
      ocr_ms: ocrMs,
      grading_ms: gradingMs,
      total_tokens: ocrCall.tokens + graderCall.tokens,
      model: graderCall.model,
    },
  };
}

function throwGatewayUnconfiguredError(): never {
  throw new GatewayApiError(
    503,
    'GATEWAY_UNCONFIGURED',
    'Chưa cấu hình Cổng AI (Edge Gateway URL hoặc Gemini API Key). Hãy mở mục Thiết bị để cấu hình hoặc bật Chế độ Chấm thử Offline.'
  );
}

function buildOfflineDemoGradingPayload(
  rubric: ExamRubric | null | undefined,
  studentNameHint?: string
): GatewayGradingPayload {
  const isAuto =
    !rubric || rubric.exam_id.toUpperCase() === 'AUTO' || !Array.isArray(rubric.questions) || rubric.questions.length === 0;
  const totalPoints =
    rubric && Number.isFinite(rubric.total_points) && rubric.total_points > 0
      ? round2(rubric.total_points)
      : 10;

  let extractedQuestions: ExtractedQuestion[];
  let questionResults: QuestionGradingResult[];

  if (isAuto) {
    const q1Max = round2(totalPoints * 0.4);
    const q2Max = round2(totalPoints - q1Max);

    extractedQuestions = [
      {
        question_id: 'Câu 1',
        question_text: 'Giải phương trình bậc nhất: 2x + 4 = 10',
        confidence: 0.97,
        lines: [
          {
            line_no: 1,
            page_no: 1,
            raw_text: '2x + 4 = 10',
            latex: '2x + 4 = 10',
            line_type: 'equation',
            is_strikethrough: false,
            confidence: 0.98,
          },
          {
            line_no: 2,
            page_no: 1,
            raw_text: '2x = 6 <=> x = 3',
            latex: '2x = 6 \\Leftrightarrow x = 3',
            line_type: 'equation',
            is_strikethrough: false,
            confidence: 0.97,
          },
          {
            line_no: 3,
            page_no: 1,
            raw_text: 'Vậy tập nghiệm của phương trình là S = {3}',
            latex: '\\text{Vậy } S = \\{3\\}',
            line_type: 'conclusion',
            is_strikethrough: false,
            confidence: 0.96,
          },
        ],
      },
      {
        question_id: 'Câu 2',
        question_text: 'Giải phương trình với điều kiện x ≠ 2: x^2 - 5x + 6 = 0',
        confidence: 0.92,
        lines: [
          {
            line_no: 1,
            page_no: 1,
            raw_text: 'x^2 - 5x + 6 = 0',
            latex: 'x^2 - 5x + 6 = 0',
            line_type: 'equation',
            is_strikethrough: false,
            confidence: 0.94,
          },
          {
            line_no: 2,
            page_no: 1,
            raw_text: '(x - 2)*(x - 3) = 0',
            latex: '(x - 2)(x - 3) = 0',
            line_type: 'equation',
            is_strikethrough: false,
            confidence: 0.93,
          },
          {
            line_no: 3,
            page_no: 1,
            raw_text: 'x = 3',
            latex: 'x = 3',
            line_type: 'equation',
            is_strikethrough: false,
            confidence: 0.9,
          },
        ],
      },
    ];

    const q1c1 = round2(q1Max * 0.75);
    const q1c2 = round2(q1Max - q1c1);

    const q2c1 = round2(q2Max * 0.25);
    const q2c2 = round2(q2Max * 0.5);
    const q2c3 = round2(q2Max - q2c1 - q2c2);
    const q2c3Earned = round2(q2c3 * 0.5);
    const q2Earned = round2(q2c2 + q2c3Earned);

    questionResults = [
      fitResultToMax(
        {
          question_id: 'Câu 1',
          suggested_score: q1Max,
          max_score: q1Max,
          confidence_badge: 'green',
          needs_review: false,
          review_reasons: [],
          teacher_summary_comment: 'Biến đổi phương trình tương đương và kết luận nghiệm chính xác.',
          criteria_evaluations: [
            {
              criterion_id: 'Q1_C1',
              name: 'Chuyển vế và giải phương trình',
              earned_points: q1c1,
              max_points: q1c1,
              status: 'passed',
              feedback: 'Biến đổi 2x = 6 <=> x = 3 chính xác.',
            },
            {
              criterion_id: 'Q1_C2',
              name: 'Kết luận tập nghiệm',
              earned_points: q1c2,
              max_points: q1c2,
              status: 'passed',
              feedback: 'Kết luận tập nghiệm S = {3} đầy đủ.',
            },
          ],
        },
        q1Max
      ),
      fitResultToMax(
        {
          question_id: 'Câu 2',
          suggested_score: q2Earned,
          max_score: q2Max,
          confidence_badge: 'yellow',
          needs_review: true,
          review_reasons: [
            'Học sinh phân tích đúng (x - 2)(x - 3) = 0 và chọn x = 3 nhưng chưa ghi rõ dòng đối chiếu điều kiện x ≠ 2.',
          ],
          teacher_summary_comment:
            'Phân tích đa thức thành nhân tử đúng, cần bổ sung đối chiếu điều kiện xác định.',
          criteria_evaluations: [
            {
              criterion_id: 'Q2_C1',
              name: 'Nêu điều kiện xác định',
              earned_points: 0,
              max_points: q2c1,
              status: 'failed',
              feedback: 'Chưa ghi rõ điều kiện x ≠ 2 ở đầu bài giải.',
            },
            {
              criterion_id: 'Q2_C2',
              name: 'Phân tích thành nhân tử và tìm nghiệm',
              earned_points: q2c2,
              max_points: q2c2,
              status: 'passed',
              feedback: 'Biến đổi x^2 - 5x + 6 = 0 <=> (x - 2)(x - 3) = 0 chính xác.',
            },
            {
              criterion_id: 'Q2_C3',
              name: 'Đối chiếu điều kiện và kết luận',
              earned_points: q2c3Earned,
              max_points: q2c3,
              status: 'partial',
              feedback: 'Chọn đúng x = 3 nhưng thiếu lời giải thích loại x = 2.',
            },
          ],
        },
        q2Max
      ),
    ];
  } else {
    extractedQuestions = rubric!.questions.map((rq, idx) => {
      const isPartialQuestion = idx === 1;
      return {
        question_id: rq.question_id,
        question_text: rq.question_text,
        confidence: isPartialQuestion ? 0.92 : 0.97,
        lines: isPartialQuestion
          ? [
              {
                line_no: 1,
                page_no: 1,
                raw_text: 'x^2 - 5x + 6 = 0',
                latex: 'x^2 - 5x + 6 = 0',
                line_type: 'equation',
                is_strikethrough: false,
                confidence: 0.94,
              },
              {
                line_no: 2,
                page_no: 1,
                raw_text: '(x - 2)*(x - 3) = 0',
                latex: '(x - 2)(x - 3) = 0',
                line_type: 'equation',
                is_strikethrough: false,
                confidence: 0.93,
              },
              {
                line_no: 3,
                page_no: 1,
                raw_text: 'x = 3',
                latex: 'x = 3',
                line_type: 'equation',
                is_strikethrough: false,
                confidence: 0.9,
              },
            ]
          : [
              {
                line_no: 1,
                page_no: 1,
                raw_text: '2x + 4 = 10',
                latex: '2x + 4 = 10',
                line_type: 'equation',
                is_strikethrough: false,
                confidence: 0.98,
              },
              {
                line_no: 2,
                page_no: 1,
                raw_text: '2x = 6 <=> x = 3',
                latex: '2x = 6 \\Leftrightarrow x = 3',
                line_type: 'equation',
                is_strikethrough: false,
                confidence: 0.97,
              },
              {
                line_no: 3,
                page_no: 1,
                raw_text: 'Vậy nghiệm của phương trình là x = 3',
                latex: '\\text{Vậy } S = \\{3\\}',
                line_type: 'conclusion',
                is_strikethrough: false,
                confidence: 0.96,
              },
            ],
      };
    });

    questionResults = rubric!.questions.map((rq, idx) => {
      const qMax = rq.max_score > 0 ? rq.max_score : round2(totalPoints / rubric!.questions.length);
      const isPartialQuestion = idx === 1;
      const baseCrits: CriterionEvaluation[] =
        Array.isArray(rq.criteria) && rq.criteria.length > 0
          ? rq.criteria.map((rc, cIdx) => {
              const earned = isPartialQuestion
                ? cIdx === 0
                  ? round2(rc.max_points * 0.5)
                  : round2(rc.max_points * 0.8)
                : rc.max_points;
              return {
                criterion_id: rc.criterion_id || `Q${idx + 1}_C${cIdx + 1}`,
                name: rc.name || `Bước ${cIdx + 1}`,
                earned_points: earned,
                max_points: rc.max_points,
                status: isPartialQuestion ? 'partial' : 'passed',
                feedback: isPartialQuestion
                  ? 'Đúng hướng giải, thiếu giải thích điều kiện xác định chi tiết.'
                  : 'Trình bày đầy đủ và chính xác theo barem.',
              };
            })
          : [
              {
                criterion_id: `Q${idx + 1}_C1`,
                name: 'Lời giải và kết luận',
                earned_points: isPartialQuestion ? round2(qMax * 0.75) : qMax,
                max_points: qMax,
                status: isPartialQuestion ? 'partial' : 'passed',
                feedback: isPartialQuestion
                  ? 'Tìm đúng nghiệm nhưng thiếu bước đối chiếu điều kiện.'
                  : 'Biến đổi tương đương và kết luận đúng.',
              },
            ];

      const rawSum = round2(baseCrits.reduce((acc, c) => acc + c.earned_points, 0));
      return fitResultToMax(
        {
          question_id: rq.question_id,
          suggested_score: rawSum,
          max_score: qMax,
          confidence_badge: isPartialQuestion ? 'yellow' : 'green',
          needs_review: isPartialQuestion,
          review_reasons: isPartialQuestion
            ? ['Cần giáo viên xem lại bước đối chiếu điều kiện xác định (Chấm thử Offline).']
            : [],
          teacher_summary_comment: isPartialQuestion
            ? 'Biến đổi đúng nhưng thiếu giải thích điều kiện.'
            : 'Lời giải rõ ràng, biến đổi đại số chính xác.',
          criteria_evaluations: baseCrits,
        },
        qMax
      );
    });
  }

  const mathVerification = verifyQuestionsMathAggregate(extractedQuestions);
  const aiTotalScore = round2(
    Math.min(
      totalPoints,
      questionResults.reduce((acc, q) => acc + q.suggested_score, 0)
    )
  );
  const needsReview =
    questionResults.some((q) => q.needs_review || q.confidence_badge === 'red') ||
    mathVerification.invalid_transitions > 0;

  return {
    detected_student_name:
      (studentNameHint ?? '').trim() || 'Nguyễn Minh Anh (Chấm thử Offline)',
    extracted_questions: extractedQuestions,
    math_verification: mathVerification,
    question_results: questionResults,
    ai_total_score: aiTotalScore,
    total_points: totalPoints,
    needs_teacher_review: needsReview,
    telemetry: {
      ocr_ms: 120,
      grading_ms: 180,
      total_tokens: 0,
      model: 'offline-demo-v1',
    },
  };
}

function buildOfflineDemoRegradeResult(
  targetQid: string,
  normalizedLines: ExtractedLine[],
  matchedRubricQuestion: QuestionRubric | undefined,
  targetMaxScore: number,
  singleMathCheck: MathVerificationSummary
): QuestionGradingResult {
  const activeLines = normalizedLines.filter(
    (l) => !l.is_strikethrough && l.line_type !== 'scratch' && (l.latex || l.raw_text || '').trim().length > 0
  );
  const isCleanPass = activeLines.length > 0 && singleMathCheck.invalid_transitions === 0;
  const ratio = isCleanPass ? (singleMathCheck.valid_transitions > 0 ? 1.0 : 0.9) : 0.5;

  const criteria: CriterionEvaluation[] =
    matchedRubricQuestion?.criteria && matchedRubricQuestion.criteria.length > 0
      ? matchedRubricQuestion.criteria.map((rc, idx) => ({
          criterion_id: rc.criterion_id || `C${idx + 1}`,
          name: rc.name || `Bước ${idx + 1}`,
          earned_points: round2(rc.max_points * ratio),
          max_points: rc.max_points,
          status: ratio >= 0.99 ? 'passed' : 'partial',
          feedback: isCleanPass
            ? 'Biến đổi hợp lệ sau khi hiệu đính dòng OCR (Chấm thử Offline).'
            : singleMathCheck.issues[0] || 'Cần kiểm tra lại bước biến đổi hoặc bổ sung lời giải.',
        }))
      : [
          {
            criterion_id: 'C1',
            name: 'Biến đổi đại số và kết luận',
            earned_points: round2(targetMaxScore * ratio),
            max_points: targetMaxScore,
            status: ratio >= 0.99 ? 'passed' : 'partial',
            feedback: isCleanPass
              ? 'Các bước biến đổi hợp lệ theo bộ kiểm chứng toán học (Chấm thử Offline).'
              : singleMathCheck.issues[0] || 'Phát hiện bước biến đổi cần xem lại hoặc thiếu dòng lời giải.',
          },
        ];

  const earnedSum = round2(criteria.reduce((acc, c) => acc + c.earned_points, 0));

  return fitResultToMax(
    {
      question_id: targetQid,
      suggested_score: earnedSum,
      max_score: targetMaxScore,
      confidence_badge: isCleanPass ? 'green' : 'yellow',
      needs_review: !isCleanPass,
      review_reasons: isCleanPass
        ? []
        : [
            singleMathCheck.issues[0] ||
              'Bài làm còn thiếu bước hoặc có phép biến đổi sai (Chấm thử Offline).',
          ],
      teacher_summary_comment: isCleanPass
        ? 'Đã chấm lại Offline: các bước biến đổi toán học chính xác.'
        : 'Đã chấm lại Offline: ghi nhận 50% điểm thành phần, cần thầy cô kiểm tra thêm.',
      criteria_evaluations: criteria,
    },
    targetMaxScore
  );
}

function buildOfflineDemoRubric(input: {
  examText: string;
  title: string;
  grade: number;
  totalPoints: number;
}): ExamRubric {
  const safeTotal =
    Number.isFinite(input.totalPoints) && input.totalPoints > 0 ? round2(input.totalPoints) : 10;
  const safeGrade =
    Number.isFinite(input.grade) && input.grade > 0 ? Math.round(input.grade) : 9;
  const cleanTitle = input.title || 'Đề kiểm tra Toán (Chấm thử Offline)';

  const rawLines = input.examText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0);

  if (rawLines.length > 0) {
    const headerRe = /^(?:câu|bài)\s*(\d+[a-z]?)\s*(?:\(([\d.,]+)\s*(?:đ|điểm)?\))?\s*[:.-]?\s*(.*)$/iu;
    const parsedBlocks: Array<{ qid: string; text: string; hintPoints?: number }> = [];

    for (const line of rawLines) {
      const m = headerRe.exec(line);
      if (m) {
        const qid = `Câu ${m[1]}`;
        const ptsRaw = m[2] ? Number(m[2].replace(',', '.')) : NaN;
        const text = (m[3] || line).trim();
        parsedBlocks.push({
          qid,
          text,
          hintPoints: Number.isFinite(ptsRaw) && ptsRaw > 0 ? ptsRaw : undefined,
        });
      } else if (parsedBlocks.length > 0) {
        const last = parsedBlocks[parsedBlocks.length - 1];
        last.text = `${last.text} ${line}`.trim();
      }
    }

    const effectiveBlocks: Array<{ qid: string; text: string; hintPoints?: number }> =
      parsedBlocks.length > 0
        ? parsedBlocks
        : rawLines.slice(0, 5).map((line, idx) => ({
            qid: `Câu ${idx + 1}`,
            text: line,
          }));

    const hintSum = effectiveBlocks.reduce((acc, b) => acc + (b.hintPoints ?? 0), 0);
    let runningAllocated = 0;

    const rawQuestions = effectiveBlocks.map((b, idx) => {
      const isLast = idx === effectiveBlocks.length - 1;
      const qMax = isLast
        ? Math.max(0.25, round2(safeTotal - runningAllocated))
        : hintSum > 0 && b.hintPoints
          ? round2((b.hintPoints / hintSum) * safeTotal)
          : round2(safeTotal / effectiveBlocks.length);
      runningAllocated = round2(runningAllocated + qMax);

      const c1 = round2(qMax * 0.6);
      const c2 = round2(qMax - c1);

      return {
        question_id: b.qid,
        question_text: b.text,
        max_score: qMax,
        allow_error_propagation: true,
        criteria: [
          {
            criterion_id: `Q${idx + 1}_C1`,
            name: 'Phương pháp và biến đổi',
            description: 'Lập luận đúng hướng và biến đổi đại số hợp lệ',
            max_points: c1,
            required_logic: b.text,
          },
          {
            criterion_id: `Q${idx + 1}_C2`,
            name: 'Đáp số và kết luận',
            description: 'Tính đúng kết quả cuối cùng và kết luận đầy đủ',
            max_points: c2,
          },
        ],
      };
    });

    return normalizeExtractedRubric(
      {
        title: cleanTitle,
        grade: safeGrade,
        total_points: safeTotal,
        questions: rawQuestions,
      },
      { title: cleanTitle, grade: safeGrade, totalPoints: safeTotal }
    );
  }

  const q1Max = round2(safeTotal * 0.3);
  const q2Max = round2(safeTotal * 0.4);
  const q3Max = round2(safeTotal - q1Max - q2Max);

  return normalizeExtractedRubric(
    {
      title: cleanTitle,
      grade: safeGrade,
      total_points: safeTotal,
      questions: [
        {
          question_id: 'Câu 1',
          question_text: 'Giải phương trình bậc nhất: 2x + 4 = 10',
          max_score: q1Max,
          allow_error_propagation: true,
          criteria: [
            {
              criterion_id: 'Q1_C1',
              name: 'Biến đổi phương trình',
              description: 'Chuyển vế thu gọn 2x = 6 <=> x = 3',
              max_points: round2(q1Max * 0.7),
              required_logic: '2x = 6 <=> x = 3',
            },
            {
              criterion_id: 'Q1_C2',
              name: 'Kết luận tập nghiệm',
              description: 'Kết luận S = {3}',
              max_points: round2(q1Max - round2(q1Max * 0.7)),
            },
          ],
        },
        {
          question_id: 'Câu 2',
          question_text: 'Giải phương trình chứa ẩn ở mẫu: x/(x - 2) + 1 = 4/(x - 2)',
          max_score: q2Max,
          allow_error_propagation: true,
          criteria: [
            {
              criterion_id: 'Q2_C1',
              name: 'Tìm điều kiện xác định',
              description: 'ĐKXĐ: x ≠ 2',
              max_points: round2(q2Max * 0.25),
              required_logic: 'x != 2',
            },
            {
              criterion_id: 'Q2_C2',
              name: 'Quy đồng khử mẫu và kết luận',
              description: 'Giải ra x = 3, đối chiếu ĐKXĐ và kết luận',
              max_points: round2(q2Max - round2(q2Max * 0.25)),
              required_logic: '2x = 6 <=> x = 3',
            },
          ],
        },
        {
          question_id: 'Câu 3',
          question_text: 'Cho tam giác ABC vuông tại A, đường cao AH. Tính AH khi AB = 6cm, AC = 8cm.',
          max_score: q3Max,
          allow_error_propagation: true,
          criteria: [
            {
              criterion_id: 'Q3_C1',
              name: 'Tính cạnh huyền BC theo định lý Pythagore',
              description: 'BC = sqrt(6^2 + 8^2) = 10 cm',
              max_points: round2(q3Max * 0.5),
              required_logic: 'BC = 10',
            },
            {
              criterion_id: 'Q3_C2',
              name: 'Áp dụng hệ thức lượng tính AH',
              description: 'AH = (AB * AC) / BC = 4.8 cm',
              max_points: round2(q3Max - round2(q3Max * 0.5)),
              required_logic: 'AH = 4.8',
            },
          ],
        },
      ],
    },
    { title: cleanTitle, grade: safeGrade, totalPoints: safeTotal }
  );
}

function finalizeSubmissionRecord(
  payload: GatewayGradingPayload,
  pages: CapturedPageDraft[],
  rubric: ExamRubric | null | undefined,
  studentNameHint?: string
): SubmissionRecord {
  const nowIso = new Date().toISOString();
  const isAuto = !rubric || rubric.exam_id.toUpperCase() === 'AUTO';
  const rubricMaxByQid = new Map<string, number>();
  if (!isAuto && rubric) {
    for (const rq of rubric.questions) {
      rubricMaxByQid.set(rq.question_id.trim().toLowerCase(), rq.max_score);
    }
  }

  const extractedQuestions = normalizeExtractedQuestions(payload.extracted_questions ?? []);
  const mathVerification =
    payload.math_verification ?? verifyQuestionsMathAggregate(extractedQuestions);

  const rawResults = Array.isArray(payload.question_results) ? payload.question_results : [];
  const questionResults: QuestionGradingResult[] = rawResults.map((qr, idx) => {
    const rObj = qr as unknown as Record<string, unknown>;
    const qid = String(qr.question_id || `Câu ${idx + 1}`).trim();
    const mappedMax = rubricMaxByQid.get(qid.toLowerCase());
    const targetMax = mappedMax !== undefined ? mappedMax : qr.max_score;
    return normalizeQuestionGradingResult(rObj, qid, targetMax);
  });

  const computedMaxSum = round2(questionResults.reduce((acc, q) => acc + q.max_score, 0));
  const totalPoints =
    !isAuto && rubric && rubric.total_points > 0
      ? rubric.total_points
      : Number(payload.total_points) > 0
        ? round2(Number(payload.total_points))
        : computedMaxSum > 0
          ? computedMaxSum
          : 10;

  const aiTotalScore = round2(
    Math.max(
      0,
      Math.min(
        totalPoints,
        questionResults.reduce((acc, q) => acc + q.suggested_score, 0)
      )
    )
  );

  const needsReview =
    toBool(payload.needs_teacher_review, false) ||
    questionResults.some((q) => q.needs_review || q.confidence_badge === 'red') ||
    mathVerification.invalid_transitions > 0;

  const detectedName =
    (studentNameHint ?? '').trim() ||
    (payload.detected_student_name ?? '').trim() ||
    'Học sinh chưa rõ tên';

  return {
    submission_id: createSubmissionId(),
    exam_id: rubric?.exam_id || 'AUTO',
    exam_title: rubric?.title || 'Tự động nhận diện Đề bài (AI Auto)',
    student_name: detectedName,
    status: needsReview ? 'FLAGGED_REVIEW' : 'GRADED_DRAFT',
    ai_total_score: aiTotalScore,
    final_score: aiTotalScore,
    total_points: totalPoints,
    needs_teacher_review: needsReview,
    teacher_note: '',
    page_uris: pages.map((p) => p.relativePath || p.uri),
    extracted_questions: extractedQuestions,
    math_verification: mathVerification,
    question_results: questionResults,
    telemetry: payload.telemetry,
    created_at: nowIso,
    updated_at: nowIso,
  };
}

// ---------------------------------------------------------------------------
// Public Access & AI Endpoints
// ---------------------------------------------------------------------------

export async function checkAccessStatus(register = false): Promise<AccessStatusResponse> {
  const deviceId = await getOrCreateDeviceId();
  const query = register ? 'true' : 'false';
  const raw = await requestGatewayJson<Record<string, unknown>>(
    `/v1/access/check?register=${query}`,
    { method: 'GET' }
  );
  return normalizeAccessStatus(raw, deviceId);
}

export async function activateDeviceWithKey(accessKey: string): Promise<AccessStatusResponse> {
  const cleanKey = (accessKey ?? '').trim().toUpperCase();
  if (!cleanKey) {
    throw new GatewayApiError(400, 'E001', 'Vui lòng nhập Mã truy cập (Access Key).');
  }

  const deviceId = await getOrCreateDeviceId();
  const deviceName = getDeviceDisplayName();
  const platform = getDevicePlatform();

  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/access/activate', {
    method: 'POST',
    accessKeyOverride: cleanKey,
    body: JSON.stringify({
      device_id: deviceId,
      device_name: deviceName,
      platform,
      access_key: cleanKey,
    }),
  });

  const status = normalizeAccessStatus(raw, deviceId);
  if (!status.allowed) {
    throw new GatewayApiError(
      403,
      status.error_code || 'E010',
      status.message || 'Mã truy cập không hợp lệ hoặc đã hết lượt thiết bị.',
      raw
    );
  }

  await saveAccessKey(cleanKey);
  return status;
}

export interface GradeSubmissionObjectInput {
  pages: CapturedPageDraft[];
  rubric?: ExamRubric | null;
  studentNameHint?: string;
  student_name_hint?: string;
  signal?: AbortSignal;
}

export function gradeSubmissionSmart(
  pages: CapturedPageDraft[],
  rubric?: ExamRubric | null,
  studentNameHint?: string,
  signal?: AbortSignal
): Promise<SubmissionRecord>;
export function gradeSubmissionSmart(
  input: GradeSubmissionObjectInput
): Promise<SubmissionRecord>;
export async function gradeSubmissionSmart(
  pagesOrInput: CapturedPageDraft[] | GradeSubmissionObjectInput,
  rubricArg?: ExamRubric | null,
  studentNameHintArg?: string,
  signalArg?: AbortSignal
): Promise<SubmissionRecord> {
  const isObjectInput =
    pagesOrInput !== null &&
    typeof pagesOrInput === 'object' &&
    !Array.isArray(pagesOrInput);

  const pages = isObjectInput ? pagesOrInput.pages : pagesOrInput;
  const rubric = isObjectInput ? pagesOrInput.rubric : rubricArg;
  const studentNameHint = isObjectInput
    ? pagesOrInput.studentNameHint ?? pagesOrInput.student_name_hint
    : studentNameHintArg;
  const signal = isObjectInput ? pagesOrInput.signal : signalArg;

  if (!Array.isArray(pages) || pages.length === 0) {
    throw new GatewayApiError(
      400,
      'E001',
      'Vui lòng chụp hoặc chọn ít nhất 1 trang bài làm trước khi chấm.'
    );
  }

  if (signal?.aborted) {
    throw new GatewayApiError(499, 'ABORTED', 'Đã hủy thao tác chấm bài.');
  }

  const trimmedPages = pages.slice(0, MAX_CAPTURE_PAGES);
  const [directKey, gatewayUrl, demoMode] = await Promise.all([
    getSavedDirectApiKey(),
    getSavedGatewayUrl(),
    getSavedDemoMode(),
  ]);

  if (!directKey && !gatewayUrl && !demoMode) {
    throwGatewayUnconfiguredError();
  }

  let gradingPayload: GatewayGradingPayload;

  if (!directKey && !gatewayUrl && demoMode) {
    gradingPayload = buildOfflineDemoGradingPayload(rubric, studentNameHint);
  } else {
    const pagePayloads: PageUploadPayload[] = [];
    for (let i = 0; i < trimmedPages.length; i += 1) {
      if (signal?.aborted) {
        throw new GatewayApiError(499, 'ABORTED', 'Đã hủy thao tác chấm bài.');
      }
      const b64 = await ensurePageBase64(trimmedPages[i]);
      pagePayloads.push({
        page_no: i + 1,
        mime_type: trimmedPages[i].mimeType || 'image/jpeg',
        base64: b64,
      });
    }

    const effectiveRubric =
      rubric && rubric.exam_id.toUpperCase() !== 'AUTO' ? rubric : null;

    if (directKey) {
      gradingPayload = await runDirectGeminiGradeSubmission(
        directKey,
        pagePayloads,
        rubric,
        studentNameHint,
        signal
      );
    } else {
      gradingPayload = await requestGatewayJson<GatewayGradingPayload>('/v1/ai/grade-submission', {
        method: 'POST',
        externalSignal: signal,
        body: JSON.stringify({
          pages: pagePayloads,
          rubric: effectiveRubric,
          student_name_hint: (studentNameHint ?? '').trim(),
        }),
      });
    }
  }

  const record = finalizeSubmissionRecord(gradingPayload, trimmedPages, rubric, studentNameHint);
  return await saveLocalSubmission(record);
}

export interface RegradeSingleQuestionObjectInput {
  question_id?: string;
  questionId?: string;
  lines: ExtractedLine[];
  question_rubric?: QuestionRubric | null;
  questionRubric?: QuestionRubric | null;
}

async function executeSingleQuestionRegradeCall(
  targetQid: string,
  normalizedLines: ExtractedLine[],
  matchedRubricQuestion: QuestionRubric | undefined,
  targetMaxScore: number
): Promise<QuestionGradingResult> {
  const singleQuestionObj: ExtractedQuestion = {
    question_id: targetQid,
    question_text: matchedRubricQuestion?.question_text ?? '',
    confidence: 0.95,
    lines: normalizedLines,
  };
  const singleMathCheck = verifyQuestionMath(singleQuestionObj);
  const [directKey, gatewayUrl, demoMode] = await Promise.all([
    getSavedDirectApiKey(),
    getSavedGatewayUrl(),
    getSavedDemoMode(),
  ]);

  if (directKey) {
    const activeLines = normalizedLines.filter(
      (l) => !l.is_strikethrough && l.line_type !== 'scratch'
    );
    const regradePrompt = `Bạn là Giáo viên Chấm thi Tự luận Toán Việt Nam (EduMark AI Agent 2).
Giáo viên vừa hiệu đính lại các dòng OCR của câu "${targetQid}". Hãy chấm lại riêng câu này:
- Barem câu hỏi (max_score = ${targetMaxScore}): ${JSON.stringify(matchedRubricQuestion ?? { question_id: targetQid, max_score: targetMaxScore })}
- Kiểm chứng toán học tất định: ${JSON.stringify(singleMathCheck)}
- Các dòng bài làm hợp lệ của học sinh: ${JSON.stringify(activeLines)}
Trả về JSON đúng 1 đối tượng kết quả câu:
{
  "question_id": "${targetQid}",
  "suggested_score": 0,
  "max_score": ${targetMaxScore},
  "confidence_badge": "green",
  "needs_review": false,
  "review_reasons": [],
  "teacher_summary_comment": "...",
  "criteria_evaluations": [
    { "criterion_id": "C1", "name": "...", "earned_points": 0, "max_points": ${targetMaxScore}, "status": "passed", "feedback": "..." }
  ]
}`;
    const aiResp = await callDirectGeminiJson(directKey, [{ text: regradePrompt }]);
    const rawCandidate = unwrapObject(aiResp.json, ['question_result', 'result']);
    return normalizeQuestionGradingResult(rawCandidate, targetQid, targetMaxScore);
  }

  if (gatewayUrl) {
    const rawResp = await requestGatewayJson<Record<string, unknown>>('/v1/ai/regrade-question', {
      method: 'POST',
      body: JSON.stringify({
        question_id: targetQid,
        lines: normalizedLines,
        question_rubric: matchedRubricQuestion ?? null,
      }),
    });
    const rawCandidate = unwrapObject(rawResp, ['question_result', 'result']);
    return normalizeQuestionGradingResult(rawCandidate, targetQid, targetMaxScore);
  }

  if (demoMode) {
    return buildOfflineDemoRegradeResult(
      targetQid,
      normalizedLines,
      matchedRubricQuestion,
      targetMaxScore,
      singleMathCheck
    );
  }

  throwGatewayUnconfiguredError();
}

export function regradeSingleQuestionSmart(
  sub: SubmissionRecord,
  questionId: string,
  editedLines: ExtractedLine[],
  rubric?: ExamRubric | null
): Promise<SubmissionRecord>;
export function regradeSingleQuestionSmart(
  input: RegradeSingleQuestionObjectInput
): Promise<QuestionGradingResult>;
export async function regradeSingleQuestionSmart(
  subOrInput: SubmissionRecord | RegradeSingleQuestionObjectInput,
  questionIdArg?: string,
  editedLinesArg?: ExtractedLine[],
  rubricArg?: ExamRubric | null
): Promise<SubmissionRecord | QuestionGradingResult> {
  const isPositionalSub = 'submission_id' in subOrInput && questionIdArg !== undefined;

  if (!isPositionalSub) {
    const objInput = subOrInput as RegradeSingleQuestionObjectInput;
    const targetQid = (objInput.question_id ?? objInput.questionId ?? '').trim();
    if (!targetQid) {
      throw new GatewayApiError(400, 'E001', 'Thiếu mã câu hỏi cần chấm lại.');
    }
    const normalizedLines: ExtractedLine[] = (objInput.lines ?? []).map((ln, idx) => ({
      ...ln,
      line_no: idx + 1,
      page_no: ln.page_no || 1,
      raw_text: ln.raw_text ?? '',
      latex: ln.latex || ln.raw_text || '',
      line_type: ln.is_strikethrough ? 'scratch' : ln.line_type || 'equation',
      is_strikethrough: Boolean(ln.is_strikethrough),
      confidence: Number.isFinite(ln.confidence) ? ln.confidence : 0.95,
    }));
    const matchedQ = objInput.question_rubric ?? objInput.questionRubric ?? undefined;
    const targetMax = matchedQ?.max_score && matchedQ.max_score > 0 ? matchedQ.max_score : 2;
    return executeSingleQuestionRegradeCall(targetQid, normalizedLines, matchedQ, targetMax);
  }

  const sub = subOrInput as SubmissionRecord;
  const targetQid = (questionIdArg ?? '').trim();
  if (!targetQid) {
    throw new GatewayApiError(400, 'E001', 'Thiếu mã câu hỏi cần chấm lại.');
  }

  const normalizedLines: ExtractedLine[] = (editedLinesArg ?? []).map((ln, idx) => ({
    ...ln,
    line_no: idx + 1,
    page_no: ln.page_no || 1,
    raw_text: ln.raw_text ?? '',
    latex: ln.latex || ln.raw_text || '',
    line_type: ln.is_strikethrough ? 'scratch' : ln.line_type || 'equation',
    is_strikethrough: Boolean(ln.is_strikethrough),
    confidence: Number.isFinite(ln.confidence) ? ln.confidence : 0.95,
  }));

  const existingResult = sub.question_results.find(
    (qr) => qr.question_id.trim().toLowerCase() === targetQid.toLowerCase()
  );

  const matchedRubricQuestion: QuestionRubric | undefined =
    rubricArg?.questions.find(
      (rq) => rq.question_id.trim().toLowerCase() === targetQid.toLowerCase()
    ) ??
    (existingResult
      ? {
          question_id: existingResult.question_id,
          question_text:
            sub.extracted_questions.find(
              (eq) => eq.question_id.trim().toLowerCase() === targetQid.toLowerCase()
            )?.question_text ?? '',
          max_score: existingResult.max_score,
          allow_error_propagation: true,
          criteria: existingResult.criteria_evaluations.map((ce) => ({
            criterion_id: ce.criterion_id,
            name: ce.name,
            description: ce.name,
            max_points: ce.max_points,
          })),
        }
      : undefined);

  const targetMaxScore =
    matchedRubricQuestion?.max_score ?? existingResult?.max_score ?? sub.total_points ?? 2;

  const updatedExtractedQuestions: ExtractedQuestion[] = sub.extracted_questions.some(
    (eq) => eq.question_id.trim().toLowerCase() === targetQid.toLowerCase()
  )
    ? sub.extracted_questions.map((eq) =>
        eq.question_id.trim().toLowerCase() === targetQid.toLowerCase()
          ? { ...eq, lines: normalizedLines }
          : eq
      )
    : [
        ...sub.extracted_questions,
        {
          question_id: targetQid,
          question_text: matchedRubricQuestion?.question_text ?? '',
          confidence: 0.95,
          lines: normalizedLines,
        },
      ];

  const updatedQuestionResult = await executeSingleQuestionRegradeCall(
    targetQid,
    normalizedLines,
    matchedRubricQuestion,
    targetMaxScore
  );

  const nextQuestionResults = sub.question_results.some(
    (qr) => qr.question_id.trim().toLowerCase() === targetQid.toLowerCase()
  )
    ? sub.question_results.map((qr) =>
        qr.question_id.trim().toLowerCase() === targetQid.toLowerCase()
          ? updatedQuestionResult
          : qr
      )
    : [...sub.question_results, updatedQuestionResult];

  const aggregateMath = verifyQuestionsMathAggregate(updatedExtractedQuestions);
  const newAiTotal = round2(
    Math.max(
      0,
      Math.min(
        sub.total_points,
        nextQuestionResults.reduce((acc, q) => acc + q.suggested_score, 0)
      )
    )
  );
  const needsReview =
    nextQuestionResults.some((q) => q.needs_review || q.confidence_badge === 'red') ||
    aggregateMath.invalid_transitions > 0;

  const updatedRecord: SubmissionRecord = {
    ...sub,
    extracted_questions: updatedExtractedQuestions,
    math_verification: aggregateMath,
    question_results: nextQuestionResults,
    ai_total_score: newAiTotal,
    final_score: newAiTotal,
    needs_teacher_review: needsReview,
    status: needsReview ? 'FLAGGED_REVIEW' : 'GRADED_DRAFT',
    updated_at: new Date().toISOString(),
  };

  return await saveLocalSubmission(updatedRecord);
}

function normalizeExtractedRubric(
  raw: Record<string, unknown>,
  defaults: { title?: string; grade?: number; totalPoints?: number }
): ExamRubric {
  const nowIso = new Date().toISOString();
  const unwrapped = unwrapObject(raw, ['rubric', 'exam']);
  const title =
    String(unwrapped.title ?? defaults.title ?? '').trim() || 'Đề kiểm tra Toán EduMark';
  const grade = Number(unwrapped.grade ?? defaults.grade ?? 9) || 9;
  const requestedTotal = Number(unwrapped.total_points ?? defaults.totalPoints ?? 10) || 10;

  const rawQuestions = Array.isArray(unwrapped.questions) ? unwrapped.questions : [];
  if (rawQuestions.length === 0) {
    throw new GatewayApiError(
      400,
      'E001',
      'Không trích xuất được danh sách câu hỏi từ đề thi. Vui lòng chụp rõ hơn hoặc nhập văn bản đề.'
    );
  }

  const questions: QuestionRubric[] = rawQuestions.map((rq, qIdx) => {
    const qObj = (rq && typeof rq === 'object' ? rq : {}) as Record<string, unknown>;
    const qid = String(qObj.question_id || `Câu ${qIdx + 1}`).trim();
    const qText = String(qObj.question_text ?? '').trim();
    const rawCrits = Array.isArray(qObj.criteria) ? qObj.criteria : [];

    const criteria: RubricCriterion[] = rawCrits.map((rc, cIdx) => {
      const cObj = (rc && typeof rc === 'object' ? rc : {}) as Record<string, unknown>;
      const cMax = Number(cObj.max_points ?? cObj.max_score ?? 0) || 0;
      return {
        criterion_id: String(cObj.criterion_id || `Q${qIdx + 1}_C${cIdx + 1}`),
        name: String(cObj.name || `Bước ${cIdx + 1}`),
        description: String(cObj.description ?? cObj.name ?? ''),
        max_points: round2(cMax),
        required_logic: typeof cObj.required_logic === 'string' ? cObj.required_logic : undefined,
      };
    });

    const critSum = round2(criteria.reduce((acc, c) => acc + c.max_points, 0));
    const qMax = round2(
      Number(qObj.max_score ?? 0) > 0
        ? Number(qObj.max_score)
        : critSum > 0
          ? critSum
          : requestedTotal / rawQuestions.length
    );

    if (criteria.length === 0) {
      criteria.push({
        criterion_id: `Q${qIdx + 1}_C1`,
        name: 'Lời giải và đáp số chính xác',
        description: 'Trình bày đúng phương pháp và ra kết quả đúng',
        max_points: qMax,
        required_logic: qText,
      });
    }

    return {
      question_id: qid,
      question_text: qText,
      max_score: qMax,
      allow_error_propagation: toBool(qObj.allow_error_propagation, true),
      criteria,
    };
  });

  const computedTotal = round2(questions.reduce((acc, q) => acc + q.max_score, 0));
  const examId =
    (typeof unwrapped.exam_id === 'string' && unwrapped.exam_id.trim()) ||
    `EXAM_${Date.now().toString(36).toUpperCase()}`;

  return {
    exam_id: examId,
    title,
    grade,
    total_points: computedTotal > 0 ? computedTotal : requestedTotal,
    questions,
    updated_at: nowIso,
  };
}

export async function extractRubricSmart(input: {
  examText?: string;
  pages?: CapturedPageDraft[];
  title?: string;
  grade?: number;
  totalPoints?: number;
}): Promise<ExamRubric> {
  const examText = (input.examText ?? '').trim();
  const rawPages = Array.isArray(input.pages) ? input.pages.slice(0, MAX_CAPTURE_PAGES) : [];

  if (!examText && rawPages.length === 0) {
    throw new GatewayApiError(
      400,
      'E001',
      'Vui lòng nhập nội dung đề thi hoặc chọn ít nhất 1 ảnh chụp tờ đề.'
    );
  }

  const title = (input.title ?? '').trim();
  const grade = input.grade ?? 9;
  const totalPoints = input.totalPoints ?? 10;
  const [directKey, gatewayUrl, demoMode] = await Promise.all([
    getSavedDirectApiKey(),
    getSavedGatewayUrl(),
    getSavedDemoMode(),
  ]);

  if (!directKey && !gatewayUrl && !demoMode) {
    throwGatewayUnconfiguredError();
  }

  if (!directKey && !gatewayUrl && demoMode) {
    return buildOfflineDemoRubric({ examText, title, grade, totalPoints });
  }

  const pagePayloads: Array<{ mime_type: string; base64: string }> = [];
  for (const p of rawPages) {
    pagePayloads.push({
      mime_type: p.mimeType || 'image/jpeg',
      base64: await ensurePageBase64(p),
    });
  }

  if (directKey) {
    const prompt = `Bạn là Chuyên gia Khảo thí Toán học Bộ GD&ĐT Việt Nam.
Hãy trích xuất đề thi và xây dựng Biểu điểm chuẩn (ExamRubric) có tổng điểm = ${totalPoints}, khối lớp = ${grade}.
${examText ? `Nội dung đề thi / hướng dẫn chấm:\n${examText}\n` : ''}
Trả về JSON hợp lệ:
{
  "title": "${title || 'Đề kiểm tra Toán'}",
  "grade": ${grade},
  "total_points": ${totalPoints},
  "questions": [
    {
      "question_id": "Câu 1",
      "question_text": "...",
      "max_score": 2.0,
      "allow_error_propagation": true,
      "criteria": [
        { "criterion_id": "C1", "name": "Bước 1", "description": "...", "max_points": 1.0, "required_logic": "..." }
      ]
    }
  ]
}`;
    const parts: Array<Record<string, unknown>> = [{ text: prompt }];
    for (const p of pagePayloads) {
      parts.push({
        inline_data: {
          mime_type: p.mime_type,
          data: p.base64,
        },
      });
    }
    const aiResp = await callDirectGeminiJson(directKey, parts);
    return normalizeExtractedRubric(aiResp.json, { title, grade, totalPoints });
  }

  const rawResp = await requestGatewayJson<Record<string, unknown>>('/v1/ai/extract-rubric', {
    method: 'POST',
    body: JSON.stringify({
      exam_text: examText,
      pages: pagePayloads,
      title,
      grade,
      total_points: totalPoints,
    }),
  });

  return normalizeExtractedRubric(rawResp, { title, grade, totalPoints });
}

// ---------------------------------------------------------------------------
// Remote Admin CRUD Endpoints (/v1/admin/* — Requires X-Admin-Token)
// ---------------------------------------------------------------------------

export async function adminGetOverview(tokenOverride?: string): Promise<AdminOverviewDto> {
  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/admin/overview', {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });

  const countsRaw = (raw.counts && typeof raw.counts === 'object'
    ? raw.counts
    : {}) as Record<string, unknown>;
  const settingsRaw = (raw.settings && typeof raw.settings === 'object'
    ? raw.settings
    : {}) as Record<string, unknown>;
  const logsRaw = Array.isArray(raw.recent_logs) ? raw.recent_logs : [];

  return {
    caller_ip: String(raw.caller_ip ?? ''),
    counts: {
      ip_rules: Number(countsRaw.ip_rules ?? 0) || 0,
      access_keys: Number(countsRaw.access_keys ?? 0) || 0,
      active_devices: Number(countsRaw.active_devices ?? 0) || 0,
      total_devices: Number(countsRaw.total_devices ?? 0) || 0,
    },
    settings: normalizeSecuritySettings(settingsRaw),
    ai_key_masked: String(raw.ai_key_masked ?? ''),
    recent_logs: logsRaw.map((item) =>
      normalizeAuditLog((item && typeof item === 'object' ? item : {}) as Record<string, unknown>)
    ),
  };
}

export async function adminGetSettings(tokenOverride?: string): Promise<SecuritySettingsDto> {
  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/admin/settings', {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });
  return normalizeSecuritySettings(unwrapObject(raw, ['settings']));
}

export async function adminUpdateSettings(
  patch: Partial<SecuritySettingsDto> & Record<string, unknown>,
  tokenOverride?: string
): Promise<SecuritySettingsDto> {
  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/admin/settings', {
    method: 'PUT',
    isAdmin: true,
    tokenOverride,
    body: JSON.stringify(patch),
  });
  return normalizeSecuritySettings(unwrapObject(raw, ['settings']));
}

export async function adminListIpRules(tokenOverride?: string): Promise<IpRuleDto[]> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/ip-rules', {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });
  return unwrapArray(raw, ['items', 'rules', 'ip_rules']).map(normalizeIpRule);
}

export async function adminCreateIpRule(
  input: {
    ip_or_cidr: string;
    rule_type: 'allow' | 'block';
    label?: string;
    is_active?: boolean;
    expires_at?: string;
  },
  tokenOverride?: string
): Promise<IpRuleDto> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/ip-rules', {
    method: 'POST',
    isAdmin: true,
    tokenOverride,
    body: JSON.stringify(input),
  });
  return normalizeIpRule(unwrapObject(raw, ['item', 'rule', 'ip_rule']));
}

export async function adminUpdateIpRule(
  ruleId: string,
  patch: Partial<IpRuleDto>,
  tokenOverride?: string
): Promise<IpRuleDto> {
  const raw = await requestGatewayJson<unknown>(
    `/v1/admin/ip-rules/${encodeURIComponent(ruleId)}`,
    {
      method: 'PATCH',
      isAdmin: true,
      tokenOverride,
      body: JSON.stringify(patch),
    }
  );
  return normalizeIpRule(unwrapObject(raw, ['item', 'rule', 'ip_rule']));
}

export async function adminDeleteIpRule(
  ruleId: string,
  tokenOverride?: string
): Promise<boolean> {
  await requestGatewayJson<unknown>(`/v1/admin/ip-rules/${encodeURIComponent(ruleId)}`, {
    method: 'DELETE',
    isAdmin: true,
    tokenOverride,
  });
  return true;
}

export async function adminListAccessKeys(tokenOverride?: string): Promise<AccessKeyDto[]> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/access-keys', {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });
  return unwrapArray(raw, ['items', 'keys', 'access_keys']).map(normalizeAccessKey);
}

export async function adminCreateAccessKey(
  input: {
    code?: string;
    owner_name: string;
    max_devices?: number;
    allowed_cidr?: string;
    is_active?: boolean;
    expires_at?: string;
    note?: string;
  },
  tokenOverride?: string
): Promise<AccessKeyDto> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/access-keys', {
    method: 'POST',
    isAdmin: true,
    tokenOverride,
    body: JSON.stringify(input),
  });
  return normalizeAccessKey(unwrapObject(raw, ['item', 'key', 'access_key']));
}

export async function adminUpdateAccessKey(
  keyId: string,
  patch: Partial<AccessKeyDto>,
  tokenOverride?: string
): Promise<AccessKeyDto> {
  const raw = await requestGatewayJson<unknown>(
    `/v1/admin/access-keys/${encodeURIComponent(keyId)}`,
    {
      method: 'PATCH',
      isAdmin: true,
      tokenOverride,
      body: JSON.stringify(patch),
    }
  );
  return normalizeAccessKey(unwrapObject(raw, ['item', 'key', 'access_key']));
}

export async function adminDeleteAccessKey(
  keyId: string,
  tokenOverride?: string
): Promise<boolean> {
  await requestGatewayJson<unknown>(`/v1/admin/access-keys/${encodeURIComponent(keyId)}`, {
    method: 'DELETE',
    isAdmin: true,
    tokenOverride,
  });
  return true;
}

export async function adminListDevices(tokenOverride?: string): Promise<RegisteredDeviceDto[]> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/devices', {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });
  return unwrapArray(raw, ['items', 'devices', 'registered_devices']).map(normalizeRegisteredDevice);
}

export async function adminCreateDevice(
  input: {
    device_id: string;
    device_name?: string;
    platform?: string;
    status?: 'active' | 'blocked' | 'pending';
    access_key_id?: string;
  },
  tokenOverride?: string
): Promise<RegisteredDeviceDto> {
  const raw = await requestGatewayJson<unknown>('/v1/admin/devices', {
    method: 'POST',
    isAdmin: true,
    tokenOverride,
    body: JSON.stringify(input),
  });
  return normalizeRegisteredDevice(unwrapObject(raw, ['item', 'device']));
}

export async function adminUpdateDevice(
  deviceId: string,
  patch: Partial<RegisteredDeviceDto>,
  tokenOverride?: string
): Promise<RegisteredDeviceDto> {
  const raw = await requestGatewayJson<unknown>(
    `/v1/admin/devices/${encodeURIComponent(deviceId)}`,
    {
      method: 'PATCH',
      isAdmin: true,
      tokenOverride,
      body: JSON.stringify(patch),
    }
  );
  return normalizeRegisteredDevice(unwrapObject(raw, ['item', 'device']));
}

export async function adminDeleteDevice(
  deviceId: string,
  tokenOverride?: string
): Promise<boolean> {
  await requestGatewayJson<unknown>(`/v1/admin/devices/${encodeURIComponent(deviceId)}`, {
    method: 'DELETE',
    isAdmin: true,
    tokenOverride,
  });
  return true;
}

export async function adminRevokeAllDevices(tokenOverride?: string): Promise<number> {
  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/admin/devices/revoke-all', {
    method: 'POST',
    isAdmin: true,
    tokenOverride,
    body: JSON.stringify({}),
  });
  return Number(raw.revoked_count ?? raw.revoked ?? raw.deleted ?? raw.count ?? 0) || 0;
}

export async function adminListAuditLogs(
  limit = 100,
  tokenOverride?: string
): Promise<AccessAuditLogDto[]> {
  const safeLimit = Math.max(1, Math.min(500, Math.floor(limit)));
  const raw = await requestGatewayJson<unknown>(`/v1/admin/audit-logs?limit=${safeLimit}`, {
    method: 'GET',
    isAdmin: true,
    tokenOverride,
  });
  return unwrapArray(raw, ['items', 'logs', 'audit_logs']).map(normalizeAuditLog);
}

export async function adminClearAuditLogs(tokenOverride?: string): Promise<number> {
  const raw = await requestGatewayJson<Record<string, unknown>>('/v1/admin/audit-logs', {
    method: 'DELETE',
    isAdmin: true,
    tokenOverride,
  });
  return Number(raw.cleared_count ?? raw.deleted ?? raw.cleared ?? raw.count ?? 0) || 0;
}
