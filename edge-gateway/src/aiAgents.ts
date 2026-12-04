/**
 * Swarm 2-Agent + Rubric Extractor on Web Fetch (01-CONTRACTS.md §3.2 & SPEC-P01 §2.4)
 * - Agent 1: Vision Handwriting OCR (filters teacher red ink, tags `is_strikethrough`)
 * - Math Verifier: Deterministic algebraic & arithmetic audit (`verifyQuestionMath`)
 * - Agent 2: Step/Auto Reasoning Grader + Error Propagation + `fitResultToMax`
 * - Supports Google Gemini REST API (fallback chain: `gemini-3-flash-preview` -> `gemini-3.1-flash-lite` -> `gemini-3.1-flash-lite-preview`),
 *   OpenAI (`sk-`), OpenRouter (`sk-or-`), and deterministic offline Mock (`mock_*`).
 */

import { randomHex } from "./access.ts";
import { fitResultToMax, mergeMathVerifications, round2, verifyQuestionMath } from "./mathVerifier.ts";
import type {
  ConfidenceBadge,
  CriterionEvaluation,
  CriterionStatus,
  Env,
  ExamRubric,
  ExtractedLine,
  ExtractedQuestion,
  ExtractRubricRequest,
  GradeSubmissionRequest,
  GradingPayload,
  GradingTelemetry,
  LineType,
  MathVerificationSummary,
  PageImageInput,
  QuestionGradingResult,
  QuestionRubric,
  RegradeQuestionRequest,
  RubricCriterion,
  SecuritySettings,
} from "./types.ts";
import { GatewayError } from "./types.ts";

export const GEMINI_FALLBACK_MODELS: readonly string[] = [
  "gemini-3-flash-preview",
  "gemini-3.1-flash-lite",
  "gemini-3.1-flash-lite-preview",
];

export interface ResolvedAiConfig {
  configured: boolean;
  isMock: boolean;
  provider: "gemini" | "openai" | "openrouter" | "mock";
  apiKey: string;
  visionModel: string;
  reasoningModel: string;
}

/**
 * Priority order (SPEC-P01 §2.4):
 * 1. `security_settings.ai_api_key_override`
 * 2. `env.GEMINI_API_KEY`
 * 3. `env.OPENAI_API_KEY`
 */
export function resolveEffectiveAiConfig(settings: SecuritySettings, env: Env): ResolvedAiConfig {
  const overrideKey = (settings.ai_api_key_override || "").trim();
  const geminiKey = (env.GEMINI_API_KEY || "").trim();
  const openaiKey = (env.OPENAI_API_KEY || "").trim();

  let chosenKey = "";
  let preferredProvider = settings.ai_provider || "gemini";

  if (overrideKey) {
    chosenKey = overrideKey;
  } else if (
    (preferredProvider === "openai" || preferredProvider === "openrouter") &&
    openaiKey
  ) {
    chosenKey = openaiKey;
  } else if (geminiKey) {
    chosenKey = geminiKey;
    preferredProvider = "gemini";
  } else if (openaiKey) {
    chosenKey = openaiKey;
    preferredProvider = openaiKey.startsWith("sk-or-") ? "openrouter" : "openai";
  }

  if (!chosenKey) {
    return {
      configured: false,
      isMock: false,
      provider: "gemini",
      apiKey: "",
      visionModel: settings.vision_model || "gemini-3-flash-preview",
      reasoningModel: settings.reasoning_model || "gemini-3-flash-preview",
    };
  }

  if (chosenKey.startsWith("mock_")) {
    return {
      configured: true,
      isMock: true,
      provider: "mock",
      apiKey: chosenKey,
      visionModel: "mock-vision-v1",
      reasoningModel: "mock-grader-v1",
    };
  }

  let provider: "gemini" | "openai" | "openrouter";
  if (chosenKey.startsWith("sk-or-")) {
    provider = "openrouter";
  } else if (chosenKey.startsWith("sk-")) {
    provider = preferredProvider === "openrouter" ? "openrouter" : "openai";
  } else if (chosenKey.startsWith("AIza")) {
    provider = "gemini";
  } else {
    provider = preferredProvider;
  }

  const defaultOpenAiModel = provider === "openrouter" ? "openai/gpt-4o-mini" : "gpt-4o-mini";
  const visionModel =
    provider === "gemini"
      ? settings.vision_model || "gemini-3-flash-preview"
      : settings.vision_model && !settings.vision_model.startsWith("gemini-")
        ? settings.vision_model
        : defaultOpenAiModel;
  const reasoningModel =
    provider === "gemini"
      ? settings.reasoning_model || "gemini-3-flash-preview"
      : settings.reasoning_model && !settings.reasoning_model.startsWith("gemini-")
        ? settings.reasoning_model
        : defaultOpenAiModel;

  return {
    configured: true,
    isMock: false,
    provider,
    apiKey: chosenKey,
    visionModel,
    reasoningModel,
  };
}

// ============================================================================
// Prompts
// ============================================================================

const OCR_SYSTEM_PROMPT = `Bạn là chuyên gia Thị giác Máy tính & OCR chữ viết tay bài thi học sinh Việt Nam (Toán và các môn tự luận THCS/THPT).
NHIỆM VỤ: Đọc TRỌN VẸN 100% chữ viết tay trên mọi trang ảnh theo đúng thứ tự trang và câu hỏi.
QUY TẮC BẮT BUỘC:
1. TRUNG THỰC TUYỆT ĐỐI: Ghi chính xác những gì học sinh viết, kể cả khi tính sai. Bỏ qua con điểm / dấu tích mực đỏ của giáo viên.
2. NÉT GẠCH XÓA: Dòng bị học sinh gạch bỏ đặt "line_type": "scratch" và "is_strikethrough": true.
3. TÁCH CÂU RÕ RÀNG: Ghi đúng mã câu trên giấy ("Câu 1", "Câu 2a", ...).
4. Trong JSON, mọi dấu \\ của LaTeX PHẢI escape thành \\\\.

CHỈ TRẢ VỀ JSON OBJECT HỢP LỆ:
{
  "student_name_detected": "",
  "questions": [
    {
      "question_id": "Câu 1",
      "question_text": "",
      "confidence": 0.95,
      "lines": [
        {
          "line_no": 1,
          "page_no": 1,
          "raw_text": "2x + 4 = 10",
          "latex": "2x + 4 = 10",
          "line_type": "equation",
          "is_strikethrough": false,
          "confidence": 0.96
        }
      ]
    }
  ]
}`;

// ============================================================================
// Resilient JSON & LaTeX Backslash Parser
// ============================================================================

const LATEX_BS_CMD_RE =
  /^(?:frac|forall|text|times|to|tau|theta|tan|triangle|therefore|neq|nu|nabla|notin|not|begin|beta|boxed|bar|binom|bot|big|bmod|right|rightarrow|rho|radical|rangle)\b/;

export function repairJsonBackslashes(raw: string): string {
  let out = "";
  let i = 0;
  const n = raw.length;
  while (i < n) {
    const ch = raw[i]!;
    if (ch === "\\") {
      if (i + 1 < n) {
        const nxt = raw[i + 1]!;
        if (nxt === '"' || nxt === "\\" || nxt === "/") {
          out += ch + nxt;
          i += 2;
          continue;
        }
        if (nxt === "u" && i + 5 < n && /^[0-9a-fA-F]{4}$/.test(raw.slice(i + 2, i + 6))) {
          out += raw.slice(i, i + 6);
          i += 6;
          continue;
        }
        if (nxt === "b" || nxt === "f" || nxt === "n" || nxt === "r" || nxt === "t") {
          if (LATEX_BS_CMD_RE.test(raw.slice(i + 1, i + 15))) {
            out += "\\\\";
            i += 1;
            continue;
          }
          out += ch + nxt;
          i += 2;
          continue;
        }
      }
      out += "\\\\";
      i += 1;
    } else {
      out += ch;
      i += 1;
    }
  }
  return out;
}

function extractBalancedJson(text: string): string | null {
  const firstBrace = text.indexOf("{");
  const firstBracket = text.indexOf("[");
  let start = -1;
  let openCh = "{";
  let closeCh = "}";

  if (firstBrace !== -1 && (firstBracket === -1 || firstBrace < firstBracket)) {
    start = firstBrace;
  } else if (firstBracket !== -1) {
    start = firstBracket;
    openCh = "[";
    closeCh = "]";
  }
  if (start === -1) return null;

  let depth = 0;
  let inStr = false;
  let esc = false;
  for (let i = start; i < text.length; i++) {
    const ch = text[i]!;
    if (esc) {
      esc = false;
      continue;
    }
    if (ch === "\\" && inStr) {
      esc = true;
      continue;
    }
    if (ch === '"') {
      inStr = !inStr;
      continue;
    }
    if (!inStr) {
      if (ch === openCh) depth++;
      else if (ch === closeCh) {
        depth--;
        if (depth === 0) return text.slice(start, i + 1);
      }
    }
  }
  return null;
}

export function parseLooseJson(rawText: string): unknown {
  let cleaned = (rawText || "").trim();
  if (!cleaned) {
    throw new GatewayError(503, "E008", "AI trả về phản hồi rỗng.");
  }
  if (cleaned.startsWith("```")) {
    cleaned = cleaned.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "").trim();
  }

  try {
    return JSON.parse(cleaned);
  } catch {
    try {
      return JSON.parse(repairJsonBackslashes(cleaned));
    } catch {
      const extracted = extractBalancedJson(cleaned);
      if (extracted) {
        try {
          return JSON.parse(extracted);
        } catch {
          try {
            return JSON.parse(repairJsonBackslashes(extracted));
          } catch {
            // fall through
          }
        }
      }
      throw new GatewayError(503, "E008", "Không thể giải mã cấu trúc JSON từ phản hồi AI.");
    }
  }
}

export function stripDataUrlPrefix(rawBase64: string): string {
  const trimmed = (rawBase64 || "").trim();
  if (!trimmed.startsWith("data:")) return trimmed;
  const commaIdx = trimmed.indexOf(",");
  if (commaIdx !== -1) {
    return trimmed.slice(commaIdx + 1).trim();
  }
  return trimmed;
}

function cleanLatexText(s: string): string {
  if (!s) return "";
  return s
    .trim()
    .replace(/⇔/g, "\\Leftrightarrow")
    .replace(/⇒/g, "\\Rightarrow")
    .replace(/≠/g, "\\neq")
    .replace(/≤/g, "\\le")
    .replace(/≥/g, "\\ge")
    .replace(/−/g, "-")
    .replace(/[ \t]{2,}/g, " ");
}

function normalizeLineType(raw: unknown, isStrike: boolean): LineType {
  if (isStrike) return "scratch";
  const s = String(raw || "equation").trim().toLowerCase();
  if (
    s === "condition" ||
    s === "equation" ||
    s === "text" ||
    s === "conclusion" ||
    s === "scratch" ||
    s === "unknown"
  ) {
    return s;
  }
  return "equation";
}

export function normalizeExtractedLine(raw: Record<string, unknown>, idx: number): ExtractedLine {
  const rawType = String(raw.line_type || "equation").toLowerCase();
  const isStrike = Boolean(raw.is_strikethrough) || rawType === "scratch";
  const confRaw = Number(raw.confidence ?? 0.92);
  const confidence = Number.isFinite(confRaw) ? Math.max(0, Math.min(1, round2(confRaw))) : 0.92;
  const latex = cleanLatexText(
    String(raw.latex ?? raw.raw_latex ?? raw.raw_text ?? ""),
  );
  const rawText = cleanLatexText(String(raw.raw_text ?? latex));
  const lineType = normalizeLineType(rawType, isStrike);
  const unclear = Boolean(raw.unclear) || confidence < 0.5 || lineType === "unknown";

  return {
    line_no: Math.max(1, Number(raw.line_no ?? idx + 1) || idx + 1),
    line_index: Number(raw.line_index ?? idx) || idx,
    page_no: Math.max(1, Number(raw.page_no ?? 1) || 1),
    raw_text: rawText,
    latex: latex || rawText,
    line_type: lineType,
    is_strikethrough: isStrike,
    confidence,
    unclear,
  };
}

export function activeLinesOf(question: ExtractedQuestion): ExtractedLine[] {
  return (question.lines || []).filter(
    (l) => !l.is_strikethrough && l.line_type !== "scratch",
  );
}

// ============================================================================
// Upstream LLM Transport (Gemini REST + OpenAI / OpenRouter REST)
// ============================================================================

interface LlmCallResult {
  text: string;
  model: string;
  totalTokens: number;
}

export const UPSTREAM_TIMEOUT_MS = 45_000;
export const UPSTREAM_TIMEOUT_MESSAGE =
  "Quá thời gian chờ phản hồi từ mô hình AI (45 giây). Vui lòng thử lại.";

function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const name = (err as { name?: unknown }).name;
  return name === "AbortError" || name === "TimeoutError";
}

async function fetchWithUpstreamTimeout(
  endpoint: string,
  init: RequestInit,
  timeoutMs = UPSTREAM_TIMEOUT_MS,
): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => {
    controller.abort();
  }, timeoutMs);
  try {
    return await fetch(endpoint, {
      ...init,
      signal: controller.signal,
    });
  } catch (err) {
    if (isAbortError(err) || controller.signal.aborted) {
      throw new GatewayError(504, "E006", UPSTREAM_TIMEOUT_MESSAGE);
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function buildGeminiCandidateChain(primaryModel: string): string[] {
  const chain: string[] = [];
  for (const m of [primaryModel, ...GEMINI_FALLBACK_MODELS]) {
    const clean = (m || "").trim();
    if (clean && !chain.includes(clean)) {
      chain.push(clean);
    }
  }
  return chain;
}

async function callGeminiNative(
  apiKey: string,
  primaryModel: string,
  prompt: string,
  images: PageImageInput[] = [],
): Promise<LlmCallResult> {
  const candidates = buildGeminiCandidateChain(primaryModel);
  const parts: Array<Record<string, unknown>> = [];

  for (let i = 0; i < images.length; i++) {
    const img = images[i]!;
    const cleanB64 = stripDataUrlPrefix(img.base64);
    const mimeType = (img.mime_type || "image/jpeg").trim() || "image/jpeg";
    parts.push({ text: `Trang ${img.page_no ?? i + 1}/${images.length}:` });
    parts.push({
      inline_data: {
        mime_type: mimeType,
        data: cleanB64,
      },
    });
  }
  parts.push({ text: prompt });

  const requestBody = JSON.stringify({
    contents: [{ role: "user", parts }],
    generationConfig: {
      temperature: 0,
      responseMimeType: "application/json",
    },
  });

  let lastErrorMsg = "Không nhận được phản hồi từ Gemini API.";

  for (const model of candidates) {
    const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;
    let res: Response;
    try {
      res = await fetchWithUpstreamTimeout(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: requestBody,
      });
    } catch (err) {
      if (err instanceof GatewayError) throw err;
      lastErrorMsg = err instanceof Error ? err.message : String(err);
      continue;
    }

    if (res.status === 401 || res.status === 403) {
      const errBody = await res.text().catch(() => "");
      throw new GatewayError(
        503,
        "E008",
        `Gemini API Key không hợp lệ hoặc bị từ chối (${res.status}): ${errBody.slice(0, 180)}`,
      );
    }

    // Fallback to next model on 404 / 429 / 500 / 502 / 503
    if (!res.ok) {
      const errBody = await res.text().catch(() => "");
      lastErrorMsg = `HTTP ${res.status} on ${model}: ${errBody.slice(0, 180)}`;
      continue;
    }

    const data = (await res.json()) as Record<string, unknown>;
    const cands = Array.isArray(data.candidates) ? data.candidates : [];
    const firstCand = (cands[0] || {}) as Record<string, unknown>;
    const content = (firstCand.content || {}) as Record<string, unknown>;
    const respParts = Array.isArray(content.parts) ? content.parts : [];
    const textChunks: string[] = [];
    for (const part of respParts) {
      if (part && typeof part === "object") {
        const p = part as Record<string, unknown>;
        if (!p.thought && typeof p.text === "string" && p.text.trim()) {
          textChunks.push(p.text);
        }
      }
    }
    const combinedText = textChunks.join("\n").trim();
    if (!combinedText) {
      lastErrorMsg = `Gemini model ${model} trả về nội dung rỗng.`;
      continue;
    }

    const usage = (data.usageMetadata || {}) as Record<string, unknown>;
    const totalTokens =
      Number(usage.totalTokenCount ?? 0) ||
      Number(usage.promptTokenCount ?? 0) + Number(usage.candidatesTokenCount ?? 0);

    return {
      text: combinedText,
      model,
      totalTokens,
    };
  }

  throw new GatewayError(
    503,
    "E008",
    `Gemini API thất bại trên toàn bộ chuỗi model dự phòng: ${lastErrorMsg}`,
  );
}

async function callOpenAiCompatible(
  provider: "openai" | "openrouter",
  apiKey: string,
  model: string,
  prompt: string,
  images: PageImageInput[] = [],
): Promise<LlmCallResult> {
  const endpoint =
    provider === "openrouter"
      ? "https://openrouter.ai/api/v1/chat/completions"
      : "https://api.openai.com/v1/chat/completions";

  const contentBlocks: Array<Record<string, unknown>> = [{ type: "text", text: prompt }];
  for (const img of images) {
    const cleanB64 = stripDataUrlPrefix(img.base64);
    const mime = (img.mime_type || "image/jpeg").trim() || "image/jpeg";
    contentBlocks.push({
      type: "image_url",
      image_url: {
        url: `data:${mime};base64,${cleanB64}`,
        detail: "high",
      },
    });
  }

  const headers: Record<string, string> = {
    Authorization: `Bearer ${apiKey}`,
    "Content-Type": "application/json",
  };
  if (provider === "openrouter") {
    headers["HTTP-Referer"] = "https://edumark.ai";
    headers["X-Title"] = "EduMark AI Mobile";
  }

  const sendOnce = async (includeJsonFormat: boolean): Promise<Response> => {
    const payload: Record<string, unknown> = {
      model,
      messages: [
        {
          role: "user",
          content: images.length > 0 ? contentBlocks : prompt,
        },
      ],
      temperature: 0,
    };
    if (includeJsonFormat) {
      payload.response_format = { type: "json_object" };
    }
    return fetchWithUpstreamTimeout(endpoint, {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });
  };

  let res: Response;
  try {
    res = await sendOnce(true);
    if (res.status === 400) {
      // Retry without response_format in case provider/model rejects json_object
      res = await sendOnce(false);
    }
  } catch (err) {
    if (err instanceof GatewayError) throw err;
    throw new GatewayError(
      503,
      "E008",
      `Lỗi kết nối ${provider}: ${err instanceof Error ? err.message : String(err)}`,
    );
  }

  if (!res.ok) {
    const errText = await res.text().catch(() => "");
    throw new GatewayError(
      503,
      "E008",
      `${provider.toUpperCase()} API trả lỗi HTTP ${res.status}: ${errText.slice(0, 200)}`,
    );
  }

  const data = (await res.json()) as Record<string, unknown>;
  const choices = Array.isArray(data.choices) ? data.choices : [];
  const firstChoice = (choices[0] || {}) as Record<string, unknown>;
  const msg = (firstChoice.message || {}) as Record<string, unknown>;
  const text = typeof msg.content === "string" ? msg.content.trim() : "";
  if (!text) {
    throw new GatewayError(503, "E008", `${provider.toUpperCase()} trả về nội dung rỗng.`);
  }

  const usage = (data.usage || {}) as Record<string, unknown>;
  const totalTokens =
    Number(usage.total_tokens ?? 0) ||
    Number(usage.prompt_tokens ?? 0) + Number(usage.completion_tokens ?? 0);

  return {
    text,
    model: String(data.model || model),
    totalTokens,
  };
}

async function callUpstreamJson(
  cfg: ResolvedAiConfig,
  model: string,
  prompt: string,
  images: PageImageInput[] = [],
): Promise<{ parsed: unknown; model: string; totalTokens: number }> {
  const raw =
    cfg.provider === "gemini"
      ? await callGeminiNative(cfg.apiKey, model, prompt, images)
      : await callOpenAiCompatible(
          cfg.provider === "openrouter" ? "openrouter" : "openai",
          cfg.apiKey,
          model,
          prompt,
          images,
        );
  const parsed = parseLooseJson(raw.text);
  return { parsed, model: raw.model, totalTokens: raw.totalTokens };
}

// ============================================================================
// Question Matching & Deterministic Rule / Mock Fallback Engine
// ============================================================================

export function canonicalQuestionKey(qid: string): string {
  const s = (qid || "")
    .trim()
    .toLowerCase()
    .replace(/^(?:câu|cau|bài|bai|question|q)\s*/i, "")
    .replace(/[.:)\-\s]+/g, "");
  return s || qid.trim().toLowerCase();
}

export function matchStudentQuestionsToRubric(
  studentQs: ExtractedQuestion[],
  rubricQs: QuestionRubric[],
): Map<string, ExtractedQuestion> {
  const matched = new Map<string, ExtractedQuestion>();
  const usedIndices = new Set<number>();

  // Pass 1: Exact canonical match (e.g. "Bài 2a" == "Câu 2a")
  for (const rq of rubricQs) {
    const rKey = canonicalQuestionKey(rq.question_id);
    for (let i = 0; i < studentQs.length; i++) {
      if (usedIndices.has(i)) continue;
      const sq = studentQs[i]!;
      if (
        canonicalQuestionKey(sq.question_id) === rKey ||
        sq.question_id.trim().toLowerCase() === rq.question_id.trim().toLowerCase()
      ) {
        matched.set(rq.question_id, sq);
        usedIndices.add(i);
        break;
      }
    }
  }

  // Pass 2: Sub-letter match ("a" -> "Câu 1a") if unambiguous
  for (let i = 0; i < studentQs.length; i++) {
    if (usedIndices.has(i)) continue;
    const sq = studentQs[i]!;
    const mLetter = /^(?:câu|cau|bài|bai)?\s*([a-z])$/i.exec(sq.question_id.trim());
    if (!mLetter) continue;
    const letter = (mLetter[1] || "").toLowerCase();
    const candidates = rubricQs.filter(
      (rq) =>
        !matched.has(rq.question_id) &&
        new RegExp(`\\d+\\s*${letter}$`, "i").test(rq.question_id.trim()),
    );
    if (candidates.length === 1) {
      matched.set(candidates[0]!.question_id, sq);
      usedIndices.add(i);
    }
  }

  // Pass 3: Merge child student answers ("1a", "1b") into parent rubric ("Câu 1")
  for (const rq of rubricQs) {
    if (matched.has(rq.question_id)) continue;
    const mParent = /(\d+)$/.exec(rq.question_id.trim());
    if (!mParent) continue;
    const pNum = mParent[1]!;
    const children: ExtractedQuestion[] = [];
    for (let i = 0; i < studentQs.length; i++) {
      if (usedIndices.has(i)) continue;
      const sKey = canonicalQuestionKey(studentQs[i]!.question_id);
      if (new RegExp(`^${pNum}[a-z]$`, "i").test(sKey)) {
        usedIndices.add(i);
        children.push(studentQs[i]!);
      }
    }
    if (children.length > 0) {
      const mergedLines: ExtractedLine[] = [];
      for (const ch of children) {
        for (const ln of ch.lines) {
          mergedLines.push({ ...ln, line_no: mergedLines.length + 1 });
        }
      }
      matched.set(rq.question_id, {
        question_id: rq.question_id,
        question_text: rq.question_text,
        confidence: round2(
          children.reduce((acc, c) => acc + c.confidence, 0) / children.length,
        ),
        lines: mergedLines,
      });
    }
  }

  return matched;
}

function syncQuestionResultContract(clamped: QuestionGradingResult): QuestionGradingResult {
  return {
    ...clamped,
    earned_points: clamped.suggested_score,
    total_points: clamped.max_score,
    confidence_level: clamped.confidence_badge,
    review_reasons: Array.isArray(clamped.review_reasons) ? clamped.review_reasons : [],
    teacher_summary_comment: clamped.teacher_summary_comment || "",
    criteria_evaluations: (clamped.criteria_evaluations || []).map((c, idx) => ({
      criterion_id: String(c.criterion_id || `C${idx + 1}`),
      name: String(c.name || `Tiêu chí ${idx + 1}`),
      earned_points: c.earned_points,
      max_points: c.max_points,
      score: c.earned_points,
      max_score: c.max_points,
      status: c.status,
      error_type: c.error_type || "none",
      feedback: String(c.feedback ?? ""),
    })),
  };
}

function deterministicGradeSingle(
  question: ExtractedQuestion,
  rubric: QuestionRubric,
  mv: MathVerificationSummary,
): QuestionGradingResult {
  const activeLines = activeLinesOf(question);
  const targetMax = round2(Number(rubric.max_score ?? rubric.total_points ?? 10) || 10);

  if (activeLines.length === 0) {
    return syncQuestionResultContract(
      fitResultToMax(
        {
          question_id: rubric.question_id,
          suggested_score: 0,
          max_score: targetMax,
          confidence: 1,
          confidence_badge: "green",
          needs_review: false,
          review_reasons: [],
          teacher_summary_comment: "Học sinh chưa làm câu này (hoặc toàn bộ dòng đã bị gạch bỏ).",
          criteria_evaluations: (rubric.criteria || []).map((c) => ({
            criterion_id: c.criterion_id,
            name: c.name,
            earned_points: 0,
            max_points: Number(c.max_points ?? c.max_score ?? 0),
            status: "failed",
            feedback: "Không có nội dung bài làm.",
          })),
        },
        targetMax,
      ),
    );
  }

  const hasMathError = mv.invalid_transitions > 0;
  const hasUnclear = activeLines.some((l) => Boolean(l.unclear) || l.confidence < 0.5);
  const reviewReasons: string[] = [];
  if (hasMathError) {
    reviewReasons.push(...mv.issues.slice(0, 2));
  }
  if (hasUnclear) {
    reviewReasons.push("Bài làm có nét chữ mờ hoặc độ tự tin nhận dạng thấp.");
  }

  const criteriaList: RubricCriterion[] =
    rubric.criteria && rubric.criteria.length > 0
      ? rubric.criteria
      : [
          {
            criterion_id: `${rubric.question_id}_C1`,
            name: "Phương pháp và biến đổi đại số",
            max_points: round2(targetMax * 0.7),
          },
          {
            criterion_id: `${rubric.question_id}_C2`,
            name: "Tính toán và kết luận nghiệm",
            max_points: round2(targetMax - round2(targetMax * 0.7)),
          },
        ];

  const evals: CriterionEvaluation[] = criteriaList.map((crit, idx) => {
    const mp = round2(Number(crit.max_points ?? crit.max_score ?? 0) || 0);
    if (!hasMathError) {
      return {
        criterion_id: crit.criterion_id,
        name: crit.name,
        earned_points: mp,
        max_points: mp,
        status: "passed",
        error_type: "none",
        feedback: `Thực hiện chính xác bước: ${crit.name}.`,
      };
    }
    // Apply 50% method credit on first step, 50% error propagation on subsequent steps if multi-step
    const partialScore = idx === 0 ? round2(mp * 0.5) : round2(mp * 0.5);
    return {
      criterion_id: crit.criterion_id,
      name: crit.name,
      earned_points: partialScore,
      max_points: mp,
      status: partialScore > 0 ? "partial" : "failed",
      error_type: idx === 0 ? "calculation" : "error_propagation",
      feedback:
        idx === 0
          ? `Có sai sót biến đổi/tính toán (${mv.issues[0] || "cần kiểm tra lại"}).`
          : "Lỗi lan truyền từ bước trước, bảo lưu 50% điểm phương pháp.",
    };
  });

  const badge: ConfidenceBadge = hasUnclear ? "red" : hasMathError ? "yellow" : "green";
  const needsReview = badge === "red" || hasMathError;

  return syncQuestionResultContract(
    fitResultToMax(
      {
        question_id: rubric.question_id,
        suggested_score: round2(evals.reduce((s, c) => s + c.earned_points, 0)),
        max_score: targetMax,
        confidence: hasUnclear ? 0.65 : 0.95,
        confidence_badge: badge,
        needs_review: needsReview,
        review_reasons: reviewReasons,
        error_propagation_detected: hasMathError && evals.length > 1,
        teacher_summary_comment: hasMathError
          ? "Em nắm được hướng giải nhưng có bước biến đổi chưa tương đương, thầy/cô nên kiểm tra lại dòng được đánh dấu."
          : "Bài làm trình bày rõ ràng, các bước biến đổi đại số tương đương và ra đáp số chính xác.",
        criteria_evaluations: evals,
      },
      targetMax,
    ),
  );
}

function parseOcrPayload(
  rawData: unknown,
  studentNameHint: string,
): { detectedStudentName: string; questions: ExtractedQuestion[] } {
  let rootName = "";
  let rawQuestions: unknown[] = [];

  if (Array.isArray(rawData)) {
    rawQuestions = rawData;
  } else if (rawData && typeof rawData === "object") {
    const obj = rawData as Record<string, unknown>;
    rootName = String(obj.student_name_detected ?? obj.detected_student_name ?? "").trim();
    if (Array.isArray(obj.questions)) {
      rawQuestions = obj.questions;
    } else if (Array.isArray(obj.extracted_questions)) {
      rawQuestions = obj.extracted_questions;
    } else if (Array.isArray(obj.lines)) {
      rawQuestions = [obj];
    }
  }

  const parsedQuestions: ExtractedQuestion[] = [];
  for (let qIdx = 0; qIdx < rawQuestions.length; qIdx++) {
    const item = rawQuestions[qIdx];
    if (!item || typeof item !== "object") continue;
    const qObj = item as Record<string, unknown>;
    const qid = String(qObj.question_id || `Câu ${qIdx + 1}`).trim();
    const qText = String(qObj.question_text ?? qObj.title ?? "").trim();
    const rawLines = Array.isArray(qObj.lines) ? qObj.lines : [];
    const lines: ExtractedLine[] = rawLines
      .filter((l): l is Record<string, unknown> => Boolean(l && typeof l === "object"))
      .map((l, idx) => normalizeExtractedLine(l, idx));

    const active = lines.filter((l) => !l.is_strikethrough);
    const avgConf =
      active.length > 0
        ? round2(active.reduce((s, l) => s + l.confidence, 0) / active.length)
        : round2(Number(qObj.confidence ?? 0.92) || 0.92);

    parsedQuestions.push({
      question_id: qid,
      question_text: qText,
      grade_level: String(qObj.grade_level ?? ""),
      confidence: avgConf,
      has_unclear: active.some((l) => Boolean(l.unclear)),
      lines,
    });
  }

  if (parsedQuestions.length === 0) {
    throw new GatewayError(400, "E001", "Không tìm thấy nội dung bài làm viết tay hợp lệ trong ảnh.");
  }

  return {
    detectedStudentName: rootName || studentNameHint.trim(),
    questions: parsedQuestions,
  };
}

function unwrapQuestionListPayload(raw: unknown): unknown[] {
  if (Array.isArray(raw)) return raw;
  if (!raw || typeof raw !== "object") return [];
  const obj = raw as Record<string, unknown>;
  for (const k of ["questions", "question_results", "results", "items"]) {
    if (Array.isArray(obj[k])) return obj[k] as unknown[];
  }
  for (const k of ["result", "grading", "data"]) {
    const inner = obj[k];
    if (inner && typeof inner === "object") {
      const nested = unwrapQuestionListPayload(inner);
      if (nested.length > 0) return nested;
    }
  }
  return [obj];
}

function unwrapSingleQuestionPayload(
  raw: unknown,
  fallbackQid: string,
): Record<string, unknown> {
  if (Array.isArray(raw)) {
    const objs = raw.filter(
      (x): x is Record<string, unknown> => Boolean(x && typeof x === "object" && !Array.isArray(x)),
    );
    const matched = objs.find(
      (x) =>
        typeof x.question_id === "string" &&
        canonicalQuestionKey(x.question_id) === canonicalQuestionKey(fallbackQid),
    );
    return matched || objs[0] || {};
  }
  if (!raw || typeof raw !== "object") return {};
  const obj = raw as Record<string, unknown>;

  for (const arrKey of ["questions", "question_results", "results", "items"]) {
    if (Array.isArray(obj[arrKey]) && (obj[arrKey] as unknown[]).length > 0) {
      return unwrapSingleQuestionPayload(obj[arrKey], fallbackQid);
    }
  }

  for (const objKey of ["question_result", "result", "question", "data"]) {
    const inner = obj[objKey];
    if (inner && typeof inner === "object") {
      return unwrapSingleQuestionPayload(inner, fallbackQid);
    }
  }

  return obj;
}

function unwrapRubricPayload(raw: unknown): Record<string, unknown> {
  if (Array.isArray(raw)) {
    if (raw.length === 0) return {};
    const first = raw[0];
    if (first && typeof first === "object" && !Array.isArray(first)) {
      const firstObj = first as Record<string, unknown>;
      if (Array.isArray(firstObj.questions) || firstObj.rubric || firstObj.exam) {
        return unwrapRubricPayload(firstObj);
      }
      return { questions: raw };
    }
    return {};
  }
  if (!raw || typeof raw !== "object") return {};
  let current = raw as Record<string, unknown>;
  for (let depth = 0; depth < 3; depth++) {
    let unwrappedNext: Record<string, unknown> | null = null;
    for (const key of ["rubric", "exam", "exam_rubric", "data", "result"]) {
      const candidate = current[key];
      if (candidate && typeof candidate === "object" && !Array.isArray(candidate)) {
        unwrappedNext = candidate as Record<string, unknown>;
        break;
      }
    }
    if (!unwrappedNext) break;
    current = unwrappedNext;
  }
  return current;
}

function parseLlmQuestionResult(
  rawItem: Record<string, unknown>,
  fallbackQid: string,
  targetMax: number,
  mv?: MathVerificationSummary,
): QuestionGradingResult {
  const rawCrits = Array.isArray(rawItem.criteria_evaluations)
    ? rawItem.criteria_evaluations
    : Array.isArray(rawItem.criteria_evaluation)
      ? rawItem.criteria_evaluation
      : Array.isArray(rawItem.criteria)
        ? rawItem.criteria
        : [];

  const evals: CriterionEvaluation[] = rawCrits
    .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === "object"))
    .map((c, idx) => {
      const mp = Math.max(0, Number(c.max_points ?? c.max_score ?? c.points ?? 0) || 0);
      const ep = Math.max(
        0,
        Number(c.earned_points ?? c.points_earned ?? c.score ?? c.awarded_points ?? 0) || 0,
      );
      const stRaw = String(c.status || "").toLowerCase();
      const status: CriterionStatus =
        stRaw === "passed" || stRaw === "partial" || stRaw === "failed"
          ? stRaw
          : ep >= mp && mp > 0
            ? "passed"
            : ep > 0
              ? "partial"
              : "failed";
      return {
        criterion_id: String(c.criterion_id || c.id || `C${idx + 1}`),
        name: String(c.name || c.title || c.description || `Tiêu chí ${idx + 1}`),
        earned_points: ep,
        max_points: mp,
        score: ep,
        max_score: mp,
        status,
        error_type: String(c.error_type || "none"),
        feedback: String(c.feedback ?? c.comment ?? c.reason ?? ""),
      };
    });

  const confNum = Math.max(0, Math.min(1, Number(rawItem.confidence ?? 0.94) || 0.94));
  const rawBadge = String(
    rawItem.confidence_badge ?? rawItem.confidence_level ?? "",
  ).toLowerCase();
  const badge: ConfidenceBadge =
    rawBadge === "green" || rawBadge === "yellow" || rawBadge === "red"
      ? rawBadge
      : confNum >= 0.9
        ? "green"
        : confNum >= 0.7
          ? "yellow"
          : "red";

  const reviewReasons: string[] = Array.isArray(rawItem.review_reasons)
    ? rawItem.review_reasons.map((r) => String(r)).filter(Boolean)
    : [];
  if (mv && mv.invalid_transitions > 0 && reviewReasons.length === 0) {
    reviewReasons.push(...mv.issues.slice(0, 2));
  }

  const errProp = Boolean(rawItem.error_propagation_detected);
  const needsReview =
    Boolean(rawItem.needs_review) ||
    badge === "red" ||
    errProp ||
    Boolean(mv && mv.invalid_transitions > 0);

  const rawMax =
    Number(rawItem.max_score ?? rawItem.total_points ?? rawItem.max_points ?? targetMax) ||
    targetMax;
  const evalEarnedSum = round2(evals.reduce((s, c) => s + c.earned_points, 0));
  const explicitScore =
    rawItem.suggested_score ?? rawItem.earned_points ?? rawItem.points_earned ?? rawItem.score;
  const rawSuggested =
    explicitScore !== undefined ? Number(explicitScore) || 0 : evalEarnedSum;

  const summaryComment = String(
    rawItem.teacher_summary_comment ??
      rawItem.summary_comment ??
      rawItem.comment ??
      rawItem.feedback ??
      "Đã hoàn tất chấm bài.",
  );

  return syncQuestionResultContract(
    fitResultToMax(
      {
        question_id: String(rawItem.question_id || fallbackQid),
        suggested_score: rawSuggested,
        max_score: rawMax,
        total_points: rawMax,
        confidence: round2(confNum),
        confidence_badge: badge,
        confidence_level: badge,
        needs_review: needsReview,
        review_reasons: reviewReasons,
        error_propagation_detected: errProp,
        affected_steps: Array.isArray(rawItem.affected_steps)
          ? rawItem.affected_steps.map((s) => String(s))
          : [],
        teacher_summary_comment: summaryComment,
        criteria_evaluations: evals,
      },
      targetMax,
    ),
  );
}

// ============================================================================
// Public AI Pipeline Entrypoints (01-CONTRACTS.md §3.2)
// ============================================================================

/**
 * `POST /v1/ai/grade-submission`
 * Runs Agent 1 (Vision OCR) -> `verifyQuestionMath` -> Agent 2 (Grader) -> `fitResultToMax`.
 */
export async function gradeSubmissionPages(
  body: GradeSubmissionRequest,
  settings: SecuritySettings,
  env: Env,
): Promise<GradingPayload> {
  if (!body || !Array.isArray(body.pages) || body.pages.length === 0) {
    throw new GatewayError(400, "E001", "Vui lòng gửi ít nhất 1 trang ảnh bài làm (`pages`).");
  }
  if (body.pages.length > 10) {
    throw new GatewayError(400, "E001", "Mỗi lượt chấm tối đa 10 trang ảnh bài làm.");
  }
  for (let i = 0; i < body.pages.length; i++) {
    const p = body.pages[i];
    if (!p || typeof p.base64 !== "string" || !stripDataUrlPrefix(p.base64)) {
      throw new GatewayError(400, "E001", `Trang ảnh thứ ${i + 1} thiếu dữ liệu base64 hợp lệ.`);
    }
  }

  const cfg = resolveEffectiveAiConfig(settings, env);
  if (!cfg.configured) {
    throw new GatewayError(
      503,
      "E008",
      "Chưa cấu hình GEMINI_API_KEY hoặc khóa AI trên Edge Gateway.",
    );
  }

  const studentHint = (body.student_name_hint || "").trim();
  const rubric = body.rubric && body.rubric.exam_id !== "AUTO" && Array.isArray(body.rubric.questions) && body.rubric.questions.length > 0
    ? body.rubric
    : null;

  // --------------------------------------------------------------------------
  // Deterministic Offline Mock Mode (`mock_*` key)
  // --------------------------------------------------------------------------
  if (cfg.isMock) {
    const t0 = Date.now();
    const mockQuestions: ExtractedQuestion[] = rubric
      ? rubric.questions.map((rq, idx) => ({
          question_id: rq.question_id,
          question_text: rq.question_text || `Giải ${rq.question_id}`,
          confidence: 0.96,
          lines: [
            {
              line_no: 1,
              page_no: Math.min(body.pages.length, idx + 1),
              raw_text: "2x - 4 = 10 (nháp sai dấu)",
              latex: "2x - 4 = 10",
              line_type: "scratch",
              is_strikethrough: true,
              confidence: 0.91,
            },
            {
              line_no: 2,
              page_no: Math.min(body.pages.length, idx + 1),
              raw_text: "2x + 4 = 10",
              latex: "2x + 4 = 10",
              line_type: "equation",
              is_strikethrough: false,
              confidence: 0.97,
            },
            {
              line_no: 3,
              page_no: Math.min(body.pages.length, idx + 1),
              raw_text: "2x = 6 <=> x = 3",
              latex: "2x = 6 \\Leftrightarrow x = 3",
              line_type: "equation",
              is_strikethrough: false,
              confidence: 0.96,
            },
            {
              line_no: 4,
              page_no: Math.min(body.pages.length, idx + 1),
              raw_text: "Vậy x = 3",
              latex: "x = 3",
              line_type: "conclusion",
              is_strikethrough: false,
              confidence: 0.96,
            },
          ],
        }))
      : [
          {
            question_id: "Câu 1",
            question_text: "Giải phương trình bậc nhất",
            confidence: 0.96,
            lines: [
              {
                line_no: 1,
                page_no: 1,
                raw_text: "2x + 4 = 12 (gạch bỏ)",
                latex: "2x + 4 = 12",
                line_type: "scratch",
                is_strikethrough: true,
                confidence: 0.9,
              },
              {
                line_no: 2,
                page_no: 1,
                raw_text: "2x + 4 = 10",
                latex: "2x + 4 = 10",
                line_type: "equation",
                is_strikethrough: false,
                confidence: 0.97,
              },
              {
                line_no: 3,
                page_no: 1,
                raw_text: "2x = 6 <=> x = 3",
                latex: "2x = 6 \\Leftrightarrow x = 3",
                line_type: "equation",
                is_strikethrough: false,
                confidence: 0.96,
              },
              {
                line_no: 4,
                page_no: 1,
                raw_text: "Vậy S = {3}",
                latex: "S = \\{3\\}",
                line_type: "conclusion",
                is_strikethrough: false,
                confidence: 0.96,
              },
            ],
          },
        ];

    const mvByQid = new Map<string, MathVerificationSummary>();
    const mvList: MathVerificationSummary[] = [];
    for (const q of mockQuestions) {
      const mv = verifyQuestionMath(q);
      mvByQid.set(q.question_id, mv);
      mvList.push(mv);
    }
    const mergedMv = mergeMathVerifications(mvList);

    const questionResults: QuestionGradingResult[] = rubric
      ? rubric.questions.map((rq, idx) => {
          const sq = mockQuestions[idx]!;
          return deterministicGradeSingle(sq, rq, mvByQid.get(sq.question_id)!);
        })
      : mockQuestions.map((sq) =>
          deterministicGradeSingle(
            sq,
            {
              question_id: sq.question_id,
              question_text: sq.question_text,
              max_score: 10,
              criteria: [
                { criterion_id: "C1", name: "Biến đổi phương trình", max_points: 6 },
                { criterion_id: "C2", name: "Tính nghiệm và kết luận", max_points: 4 },
              ],
            },
            mvByQid.get(sq.question_id)!,
          ),
        );

    const totalPoints = rubric
      ? round2(rubric.total_points || rubric.questions.reduce((s, q) => s + q.max_score, 0))
      : round2(questionResults.reduce((s, q) => s + q.max_score, 0));
    const aiTotalScore = round2(
      Math.min(
        totalPoints,
        questionResults.reduce((s, q) => s + q.suggested_score, 0),
      ),
    );
    const elapsed = Math.max(1, Date.now() - t0);

    return {
      detected_student_name: studentHint || "Nguyễn Văn An",
      extracted_questions: mockQuestions,
      math_verification: mergedMv,
      question_results: questionResults,
      ai_total_score: aiTotalScore,
      total_points: totalPoints,
      needs_teacher_review: questionResults.some((q) => q.needs_review),
      telemetry: {
        ocr_ms: elapsed,
        grading_ms: elapsed,
        total_tokens: 0,
        model: cfg.visionModel,
        provider: "mock",
      },
    };
  }

  // --------------------------------------------------------------------------
  // Live Swarm 2-Agent Pipeline (Agent 1 Vision OCR -> Math Verifier -> Agent 2 Grader)
  // --------------------------------------------------------------------------
  const ocrStart = Date.now();
  const ocrResp = await callUpstreamJson(cfg, cfg.visionModel, OCR_SYSTEM_PROMPT, body.pages);
  const ocrMs = Math.max(1, Date.now() - ocrStart);
  const { detectedStudentName, questions: extractedQuestions } = parseOcrPayload(
    ocrResp.parsed,
    studentHint,
  );

  // Deterministic Math Verification (skips `is_strikethrough` lines)
  const mvByQid = new Map<string, MathVerificationSummary>();
  const mvList: MathVerificationSummary[] = [];
  for (const q of extractedQuestions) {
    const mv = verifyQuestionMath(q);
    mvByQid.set(q.question_id, mv);
    mvList.push(mv);
  }
  const mergedMv = mergeMathVerifications(mvList);

  const gradeStart = Date.now();
  let totalTokens = ocrResp.totalTokens;
  let activeModel = ocrResp.model;
  let questionResults: QuestionGradingResult[] = [];

  if (rubric) {
    const matchedMap = matchStudentQuestionsToRubric(extractedQuestions, rubric.questions);
    const attemptedPairs: Array<{ rq: QuestionRubric; sq: ExtractedQuestion }> = [];
    for (const rq of rubric.questions) {
      const sq = matchedMap.get(rq.question_id);
      if (sq && activeLinesOf(sq).length > 0) {
        attemptedPairs.push({ rq, sq });
      }
    }

    const gradedByQid = new Map<string, QuestionGradingResult>();
    if (attemptedPairs.length > 0) {
      const blocks = attemptedPairs.map(({ rq, sq }) => {
        const critsTxt = (rq.criteria || [])
          .map(
            (c) =>
              `  - [${c.criterion_id}] ${c.name} (tối đa ${c.max_points ?? c.max_score}đ): ${c.required_logic || c.description || ""}`,
          )
          .join("\n");
        const linesTxt = activeLinesOf(sq)
          .map((l) => `  Dòng ${l.line_no} [${l.line_type}]: ${l.raw_text || l.latex}`)
          .join("\n");
        const qMv = mvByQid.get(sq.question_id);
        const mvNote =
          qMv && qMv.equations_checked > 0 ? `\n  [Kiểm chứng toán học]: ${qMv.summary}` : "";
        return `=== ${rq.question_id} (Tối đa: ${rq.max_score}đ) ===\nĐỀ BÀI: ${rq.question_text}\nBIỂU ĐIỂM:\n${critsTxt}\nBÀI LÀM HỌC SINH (đã lọc bỏ dòng gạch xóa):\n${linesTxt}${mvNote}`;
      });

      const graderPrompt = `Bạn là Giám khảo chấm thi Toán THCS/THPT Việt Nam.
ĐỀ THI: ${rubric.title} (Tổng điểm: ${rubric.total_points}đ).
${blocks.join("\n\n")}

QUY TẮC:
1. Chấm bám sát BIỂU ĐIỂM từng câu, giữ nguyên question_id và max_score của từng tiêu chí.
2. Áp dụng Error Propagation (bảo lưu 50% điểm phương pháp bước sau nếu sai tính toán nhẹ bước trước).
3. Chỉ trả về JSON hợp lệ:
{
  "questions": [
    {
      "question_id": "Câu 1",
      "max_score": 2.0,
      "suggested_score": 2.0,
      "confidence": 0.95,
      "confidence_badge": "green",
      "needs_review": false,
      "error_propagation_detected": false,
      "teacher_summary_comment": "...",
      "criteria_evaluations": [
        { "criterion_id": "C1", "name": "...", "earned_points": 2.0, "max_points": 2.0, "status": "passed", "feedback": "..." }
      ]
    }
  ]
}`;

      const gradeResp = await callUpstreamJson(cfg, cfg.reasoningModel, graderPrompt, []);
      totalTokens += gradeResp.totalTokens;
      activeModel = gradeResp.model;

      const rawList = unwrapQuestionListPayload(gradeResp.parsed);

      for (let i = 0; i < rawList.length; i++) {
        const item = rawList[i];
        if (!item || typeof item !== "object") continue;
        const rec = item as Record<string, unknown>;
        const fallbackPair = attemptedPairs[i];
        const rawQid = String(rec.question_id || fallbackPair?.rq.question_id || "");
        const targetPair =
          attemptedPairs.find(
            (p) => canonicalQuestionKey(p.rq.question_id) === canonicalQuestionKey(rawQid),
          ) || fallbackPair;
        if (targetPair) {
          const parsedRes = parseLlmQuestionResult(
            rec,
            targetPair.rq.question_id,
            targetPair.rq.max_score,
            mvByQid.get(targetPair.sq.question_id),
          );
          parsedRes.question_id = targetPair.rq.question_id;
          gradedByQid.set(targetPair.rq.question_id, parsedRes);
        }
      }
    }

    for (const rq of rubric.questions) {
      const graded = gradedByQid.get(rq.question_id);
      if (graded) {
        questionResults.push(graded);
      } else {
        const sq = matchedMap.get(rq.question_id);
        if (!sq || activeLinesOf(sq).length === 0) {
          questionResults.push(
            syncQuestionResultContract(
              fitResultToMax(
                {
                  question_id: rq.question_id,
                  suggested_score: 0,
                  max_score: rq.max_score,
                  confidence: 1,
                  confidence_badge: "green",
                  needs_review: false,
                  review_reasons: [],
                  teacher_summary_comment: "Học sinh chưa làm câu này (không tìm thấy trong bài nộp).",
                  criteria_evaluations: (rq.criteria || []).map((c) => ({
                    criterion_id: c.criterion_id,
                    name: c.name,
                    earned_points: 0,
                    max_points: Number(c.max_points ?? c.max_score ?? 0),
                    status: "failed",
                    feedback: "Chưa làm bài.",
                  })),
                },
                rq.max_score,
              ),
            ),
          );
        } else {
          questionResults.push(
            deterministicGradeSingle(sq, rq, mvByQid.get(sq.question_id)!),
          );
        }
      }
    }
  } else {
    // Auto-Rubric Multi-Question Grading (10.0 total scale unless specified)
    const solutionBlocks = extractedQuestions.map((sq) => {
      const linesTxt = activeLinesOf(sq)
        .map((l) => `  Trang ${l.page_no} - Dòng ${l.line_no} [${l.line_type}]: ${l.raw_text || l.latex}`)
        .join("\n");
      const qMv = mvByQid.get(sq.question_id);
      const mvTxt =
        qMv && qMv.equations_checked > 0 ? `\n  [Kiểm chứng toán học]: ${qMv.summary}` : "";
      return `=== ${sq.question_id}: ${sq.question_text || "Bài làm học sinh"} ===\n${linesTxt || "  (Không có dòng hợp lệ sau khi lọc gạch xóa)"}${mvTxt}`;
    });

    const autoPrompt = `Bạn là Giám khảo chấm thi Toán THCS/THPT Việt Nam.
BÀI LÀM CỦA HỌC SINH (đã lọc bỏ hoàn toàn dòng gạch xóa is_strikethrough):
${solutionBlocks.join("\n\n")}

NHIỆM VỤ:
1. Chấm độc lập từng câu hỏi, phân bổ hợp lý tổng thang điểm 10.0đ cho toàn bài.
2. Đối chiếu kết quả kiểm chứng toán học, áp dụng Error Propagation nếu có sai số nhẹ ở bước đầu.
3. Chỉ trả về JSON hợp lệ:
{
  "questions": [
    {
      "question_id": "Câu 1",
      "max_score": 10.0,
      "suggested_score": 10.0,
      "confidence": 0.95,
      "confidence_badge": "green",
      "needs_review": false,
      "teacher_summary_comment": "...",
      "criteria_evaluations": [
        { "criterion_id": "C1", "name": "...", "earned_points": 6.0, "max_points": 6.0, "status": "passed", "feedback": "..." },
        { "criterion_id": "C2", "name": "...", "earned_points": 4.0, "max_points": 4.0, "status": "passed", "feedback": "..." }
      ]
    }
  ]
}`;

    const gradeResp = await callUpstreamJson(cfg, cfg.reasoningModel, autoPrompt, []);
    totalTokens += gradeResp.totalTokens;
    activeModel = gradeResp.model;

    const rawList = unwrapQuestionListPayload(gradeResp.parsed);

    const fallbackPerQ = round2(10 / Math.max(1, extractedQuestions.length));
    for (let i = 0; i < extractedQuestions.length; i++) {
      const sq = extractedQuestions[i]!;
      const rawItem = rawList[i];
      const defaultMax =
        i === extractedQuestions.length - 1
          ? round2(10 - fallbackPerQ * (extractedQuestions.length - 1))
          : fallbackPerQ;

      if (rawItem && typeof rawItem === "object") {
        const rec = rawItem as Record<string, unknown>;
        const qMax = Number(rec.max_score ?? rec.total_points ?? defaultMax) || defaultMax;
        questionResults.push(
          parseLlmQuestionResult(rec, sq.question_id, qMax, mvByQid.get(sq.question_id)),
        );
      } else {
        questionResults.push(
          deterministicGradeSingle(
            sq,
            { question_id: sq.question_id, question_text: sq.question_text, max_score: defaultMax, criteria: [] },
            mvByQid.get(sq.question_id)!,
          ),
        );
      }
    }
  }

  const gradingMs = Math.max(1, Date.now() - gradeStart);
  const totalPoints = rubric
    ? round2(rubric.total_points || rubric.questions.reduce((s, q) => s + q.max_score, 0))
    : round2(questionResults.reduce((s, q) => s + q.max_score, 0));
  const aiTotalScore = round2(
    Math.min(
      totalPoints,
      questionResults.reduce((s, q) => s + q.suggested_score, 0),
    ),
  );

  return {
    detected_student_name: detectedStudentName,
    extracted_questions: extractedQuestions,
    math_verification: mergedMv,
    question_results: questionResults,
    ai_total_score: aiTotalScore,
    total_points: totalPoints,
    needs_teacher_review:
      questionResults.some((q) => q.needs_review) || mergedMv.invalid_transitions > 0,
    telemetry: {
      ocr_ms: ocrMs,
      grading_ms: gradingMs,
      total_tokens: totalTokens,
      model: activeModel,
      provider: cfg.provider,
    },
  };
}

/**
 * `POST /v1/ai/regrade-question`
 * Re-runs `verifyQuestionMath` + Agent 2 + `fitResultToMax` for a single teacher-edited OCR question.
 */
export async function regradeSingleQuestion(
  body: RegradeQuestionRequest,
  settings: SecuritySettings,
  env: Env,
): Promise<
  QuestionGradingResult & {
    question_result: QuestionGradingResult;
    math_verification: MathVerificationSummary;
    telemetry: GradingTelemetry;
  }
> {
  if (!body || !Array.isArray(body.lines)) {
    throw new GatewayError(400, "E001", "Dữ liệu `lines` cần chấm lại không hợp lệ.");
  }

  const cfg = resolveEffectiveAiConfig(settings, env);
  if (!cfg.configured) {
    throw new GatewayError(
      503,
      "E008",
      "Chưa cấu hình GEMINI_API_KEY hoặc khóa AI trên Edge Gateway.",
    );
  }

  const qid = (body.question_id || "Câu 1").trim() || "Câu 1";
  const normalizedLines = body.lines
    .filter((l): l is ExtractedLine => Boolean(l && typeof l === "object"))
    .map((l, idx) => normalizeExtractedLine(l as unknown as Record<string, unknown>, idx));

  const extractedQ: ExtractedQuestion = {
    question_id: qid,
    question_text: (body.question_text || body.question_rubric?.question_text || "").trim(),
    confidence: 0.98,
    lines: normalizedLines,
  };

  const mv = verifyQuestionMath(extractedQ);
  const qRubric: QuestionRubric = body.question_rubric
    ? {
        ...body.question_rubric,
        question_id: body.question_rubric.question_id || qid,
        max_score: Number(body.question_rubric.max_score ?? body.question_rubric.total_points ?? 10) || 10,
      }
    : {
        question_id: qid,
        question_text: extractedQ.question_text || `Giải ${qid}`,
        max_score: 10,
        criteria: [],
      };

  const t0 = Date.now();
  let questionResult: QuestionGradingResult;
  let totalTokens = 0;
  let usedModel = cfg.reasoningModel;

  if (cfg.isMock) {
    questionResult = deterministicGradeSingle(extractedQ, qRubric, mv);
  } else {
    const critsDesc =
      qRubric.criteria && qRubric.criteria.length > 0
        ? qRubric.criteria
            .map(
              (c) =>
                `- [${c.criterion_id}] ${c.name} (tối đa ${c.max_points ?? c.max_score}đ): ${c.required_logic || ""}`,
            )
            .join("\n")
        : `(Tự xây dựng tiêu chí phù hợp, tổng tối đa ${qRubric.max_score}đ)`;
    const linesDesc = activeLinesOf(extractedQ)
      .map((l) => `Dòng ${l.line_no} [${l.line_type}]: ${l.raw_text || l.latex}`)
      .join("\n");

    const prompt = `Bạn là Giám khảo chấm lại câu ${qid} sau khi giáo viên hiệu đính OCR.
ĐỀ BÀI: ${qRubric.question_text || qid} (Điểm tối đa: ${qRubric.max_score}đ)
BAREM:
${critsDesc}
BÀI LÀM HỌC SINH (đã lọc bỏ gạch xóa):
${linesDesc || "(Trống)"}
KIỂM CHỨNG TOÁN HỌC: ${mv.summary}

Chỉ trả về JSON hợp lệ:
{
  "question_id": "${qid}",
  "max_score": ${qRubric.max_score},
  "suggested_score": ${qRubric.max_score},
  "confidence": 0.96,
  "confidence_badge": "green",
  "needs_review": false,
  "teacher_summary_comment": "...",
  "criteria_evaluations": [
    { "criterion_id": "C1", "name": "...", "earned_points": ${qRubric.max_score}, "max_points": ${qRubric.max_score}, "status": "passed", "feedback": "..." }
  ]
}`;

    const resp = await callUpstreamJson(cfg, cfg.reasoningModel, prompt, []);
    totalTokens = resp.totalTokens;
    usedModel = resp.model;
    const rawObj = unwrapSingleQuestionPayload(resp.parsed, qid);
    questionResult = parseLlmQuestionResult(rawObj, qid, qRubric.max_score, mv);
    questionResult.question_id = qid;
  }

  const gradingMs = Math.max(1, Date.now() - t0);
  const telemetry: GradingTelemetry = {
    ocr_ms: 0,
    grading_ms: gradingMs,
    total_tokens: totalTokens,
    model: usedModel,
    provider: cfg.provider,
  };

  return {
    ...questionResult,
    question_result: questionResult,
    math_verification: mv,
    telemetry,
  };
}

function slugifyAscii(title: string): string {
  return (title || "EXAM")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[đĐ]/g, "D")
    .replace(/[^A-Za-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 16)
    .toUpperCase();
}

function offlineExtractRubricFromText(
  examText: string,
  title: string,
  grade: number,
  totalPoints: number,
): ExamRubric {
  const lines = (examText || "")
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);

  const chunks: Array<{ qid: string; body: string[] }> = [];
  const headerRe = /^((?:câu|cau|bài|bai)\s*\d+\s*[a-z]?|q\d+[a-z]?)\s*[:.)\-]?\s*(.*)$/i;

  for (const ln of lines) {
    const m = headerRe.exec(ln);
    if (m) {
      chunks.push({ qid: m[1]!.trim(), body: m[2] ? [m[2].trim()] : [] });
    } else if (chunks.length > 0) {
      chunks[chunks.length - 1]!.body.push(ln);
    } else {
      chunks.push({ qid: "Câu 1", body: [ln] });
    }
  }

  if (chunks.length === 0) {
    chunks.push({ qid: "Câu 1", body: ["Giải bài toán theo đề thi"] });
  }

  const perQ = round2(totalPoints / chunks.length);
  const questions: QuestionRubric[] = chunks.map((ch, idx) => {
    const pts =
      idx === chunks.length - 1 ? round2(totalPoints - perQ * (chunks.length - 1)) : perQ;
    const c1 = round2(pts * 0.6);
    const c2 = round2(pts - c1);
    const qText = ch.body.join(" ").trim() || `Giải ${ch.qid}`;
    return {
      question_id: ch.qid,
      question_text: qText,
      max_score: pts,
      total_points: pts,
      allow_error_propagation: true,
      criteria: [
        {
          criterion_id: `Q${idx + 1}_C1`,
          name: "Phương pháp và biến đổi đúng",
          description: "Phương pháp và biến đổi đúng",
          max_points: c1,
          max_score: c1,
          required_logic: qText,
        },
        {
          criterion_id: `Q${idx + 1}_C2`,
          name: "Tính toán và kết luận đáp số",
          description: "Tính toán và kết luận đáp số",
          max_points: c2,
          max_score: c2,
          required_logic: qText,
        },
      ],
    };
  });

  const finalTitle = title.trim() || "Đề kiểm tra Toán";
  const rawRubricText =
    examText.trim() ||
    questions.map((q) => `${q.question_id} (${q.max_score}đ): ${q.question_text}`).join("\n");
  return {
    exam_id: `EXAM_${slugifyAscii(finalTitle) || "TOAN"}_${randomHex(2).toUpperCase()}`,
    title: finalTitle,
    exam_title: finalTitle,
    grade,
    total_points: round2(questions.reduce((s, q) => s + q.max_score, 0)),
    raw_rubric_text: rawRubricText,
    questions,
  };
}

/**
 * `POST /v1/ai/extract-rubric`
 * Extracts standard `ExamRubric` from exam text and/or photographed exam pages.
 */
export async function extractExamRubric(
  body: ExtractRubricRequest,
  settings: SecuritySettings,
  env: Env,
): Promise<ExamRubric & { telemetry: GradingTelemetry }> {
  const examText = (body?.exam_text || "").trim();
  const pages = Array.isArray(body?.pages) ? body.pages : [];
  if (!examText && pages.length === 0) {
    throw new GatewayError(
      400,
      "E001",
      "Vui lòng cung cấp văn bản đề thi (`exam_text`) hoặc ảnh chụp tờ đề (`pages`).",
    );
  }
  if (pages.length > 10) {
    throw new GatewayError(400, "E001", "Tối đa 10 trang ảnh đề thi.");
  }

  const grade = Math.max(1, Math.min(12, Math.round(Number(body?.grade ?? 9) || 9)));
  const totalPoints = round2(Math.max(0.5, Math.min(100, Number(body?.total_points ?? 10) || 10)));
  const titleHint = (body?.title || "").trim();

  const cfg = resolveEffectiveAiConfig(settings, env);
  if (!cfg.configured) {
    throw new GatewayError(
      503,
      "E008",
      "Chưa cấu hình GEMINI_API_KEY hoặc khóa AI trên Edge Gateway.",
    );
  }

  const t0 = Date.now();
  if (cfg.isMock) {
    const rubric = offlineExtractRubricFromText(
      examText || "Câu 1: Giải phương trình 2x + 4 = 10\nCâu 2: Rút gọn biểu thức đại số",
      titleHint || "Đề kiểm tra Toán",
      grade,
      totalPoints,
    );
    return {
      ...rubric,
      telemetry: {
        ocr_ms: 0,
        grading_ms: Math.max(1, Date.now() - t0),
        total_tokens: 0,
        model: cfg.reasoningModel,
        provider: "mock",
      },
    };
  }

  const prompt = `Bạn là Chuyên gia Khảo thí Toán Việt Nam. Hãy trích xuất đề thi và xây dựng Biểu điểm chuẩn (ExamRubric) tổng ${totalPoints}đ cho khối ${grade}.
${examText ? `NỘI DUNG ĐỀ THI:\n${examText}\n` : ""}
YÊU CẦU:
1. Tách rõ từng câu/ý ("Câu 1", "Câu 2a"...), tự giải đáp số chuẩn vào required_logic nếu đề chưa kèm đáp án.
2. Tổng max_score các câu = ${totalPoints}. Trong JSON mọi dấu \\ của LaTeX phải viết thành \\\\.
3. Chỉ trả về JSON object hợp lệ:
{
  "title": "${titleHint || "Đề kiểm tra Toán"}",
  "grade": ${grade},
  "total_points": ${totalPoints},
  "questions": [
    {
      "question_id": "Câu 1",
      "question_text": "...",
      "max_score": 5.0,
      "criteria": [
        { "criterion_id": "Q1_C1", "name": "...", "max_points": 3.0, "required_logic": "..." },
        { "criterion_id": "Q1_C2", "name": "...", "max_points": 2.0, "required_logic": "..." }
      ]
    }
  ]
}`;

  const resp = await callUpstreamJson(
    cfg,
    pages.length > 0 ? cfg.visionModel : cfg.reasoningModel,
    prompt,
    pages,
  );
  const raw = unwrapRubricPayload(resp.parsed);

  const finalTitle =
    String(raw.title ?? raw.exam_title ?? titleHint ?? "Đề kiểm tra Toán").trim() ||
    "Đề kiểm tra Toán";
  const finalGrade = Math.max(1, Math.min(12, Number(raw.grade ?? grade) || grade));
  const rawQs = Array.isArray(raw.questions) ? raw.questions : [];
  if (rawQs.length === 0) {
    throw new GatewayError(400, "E001", "AI không trích xuất được câu hỏi nào từ đề thi đã gửi.");
  }

  const parsedQs: QuestionRubric[] = [];
  for (let i = 0; i < rawQs.length; i++) {
    const q = rawQs[i];
    if (!q || typeof q !== "object") continue;
    const qRec = q as Record<string, unknown>;
    const qid = String(qRec.question_id || `Câu ${i + 1}`).trim();
    const qText = String(qRec.question_text ?? qRec.text ?? qRec.prompt ?? "").trim();
    let qMax = round2(Math.max(0, Number(qRec.max_score ?? qRec.total_points ?? 0) || 0));

    const rawCrits = Array.isArray(qRec.criteria) ? qRec.criteria : [];
    const crits: RubricCriterion[] = rawCrits
      .filter((c): c is Record<string, unknown> => Boolean(c && typeof c === "object"))
      .map((c, cIdx) => {
        const mp = round2(Math.max(0, Number(c.max_points ?? c.max_score ?? c.points ?? 0) || 0));
        const name = String(c.name ?? c.description ?? `Bước ${cIdx + 1}`).trim();
        const description = String(c.description ?? name).trim();
        return {
          criterion_id: String(c.criterion_id || c.id || `Q${i + 1}_C${cIdx + 1}`).trim(),
          name,
          description,
          max_points: mp,
          max_score: mp,
          required_logic: String(c.required_logic ?? "").trim(),
        };
      });

    if (crits.length === 0) {
      const fallbackPts = qMax > 0 ? qMax : round2(totalPoints / rawQs.length);
      crits.push({
        criterion_id: `Q${i + 1}_C1`,
        name: "Lời giải và đáp số chính xác",
        description: "Lời giải và đáp số chính xác",
        max_points: fallbackPts,
        max_score: fallbackPts,
        required_logic: qText,
      });
      qMax = fallbackPts;
    } else if (qMax <= 0) {
      qMax = round2(crits.reduce((s, c) => s + c.max_points, 0));
    }

    const allowErrProp =
      qRec.allow_error_propagation !== undefined ? Boolean(qRec.allow_error_propagation) : true;

    parsedQs.push({
      question_id: qid,
      question_text: qText,
      max_score: qMax,
      total_points: qMax,
      allow_error_propagation: allowErrProp,
      criteria: crits,
    });
  }

  const computedTotal =
    round2(parsedQs.reduce((s, q) => s + q.max_score, 0)) || totalPoints;
  const rawRubricText =
    (typeof raw.raw_rubric_text === "string" && raw.raw_rubric_text.trim()) ||
    examText ||
    parsedQs.map((q) => `${q.question_id} (${q.max_score}đ): ${q.question_text}`).join("\n");

  return {
    exam_id: String(
      raw.exam_id || `EXAM_${slugifyAscii(finalTitle) || "TOAN"}_${randomHex(2).toUpperCase()}`,
    ),
    title: finalTitle,
    exam_title: finalTitle,
    grade: finalGrade,
    total_points: computedTotal,
    raw_rubric_text: rawRubricText,
    questions: parsedQs,
    telemetry: {
      ocr_ms: 0,
      grading_ms: Math.max(1, Date.now() - t0),
      total_tokens: resp.totalTokens,
      model: resp.model,
      provider: cfg.provider,
    },
  };
}
