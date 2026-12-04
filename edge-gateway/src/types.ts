/**
 * EduMark AI Edge Gateway v1.0.0 — Web/WinterCG Type Definitions & DTOs
 */

export interface D1Meta {
  duration?: number;
  changes?: number;
  last_row_id?: number;
  changed_db?: boolean;
  size_after?: number;
  rows_read?: number;
  rows_written?: number;
}

export interface D1Result<T = Record<string, unknown>> {
  results: T[];
  success: boolean;
  meta: D1Meta;
}

export interface D1ExecResult {
  count: number;
  duration: number;
}

export interface D1PreparedStatement {
  bind(...values: unknown[]): D1PreparedStatement;
  first<T = Record<string, unknown>>(colName?: string): Promise<T | null>;
  run<T = Record<string, unknown>>(): Promise<D1Result<T>>;
  all<T = Record<string, unknown>>(): Promise<D1Result<T>>;
}

export interface D1Database {
  prepare(query: string): D1PreparedStatement;
  batch<T = Record<string, unknown>>(statements: D1PreparedStatement[]): Promise<D1Result<T>[]>;
  exec(query: string): Promise<D1ExecResult>;
}

export interface ExecutionContext {
  waitUntil(promise: Promise<unknown>): void;
  passThroughOnException(): void;
}

export interface Env {
  DB: D1Database;
  ADMIN_API_TOKEN?: string;
  GEMINI_API_KEY?: string;
  OPENAI_API_KEY?: string;
  DEFAULT_IP_CHECK_MODE?: string;
  DEFAULT_ACCESS_KEYS?: string;
}

export type IpCheckMode = "off" | "blacklist" | "whitelist";
export type IpRuleType = "allow" | "block";
export type DeviceStatus = "active" | "blocked" | "pending";
export type DevicePlatform = "ios" | "android" | "desktop" | "unknown";
export type AiProviderName = "gemini" | "openai" | "openrouter";

export interface SecuritySettings {
  id: number;
  ip_check_mode: IpCheckMode;
  device_limit_enabled: boolean;
  global_max_devices: number;
  require_access_key: boolean;
  require_device_approval: boolean;
  ai_provider: AiProviderName;
  ai_api_key_override: string;
  vision_model: string;
  reasoning_model: string;
  apk_download_url: string;
  expo_project_url: string;
  updated_at: string;
}

export interface IpRule {
  rule_id: string;
  ip_or_cidr: string;
  rule_type: IpRuleType;
  label: string;
  is_active: boolean;
  expires_at: string;
  hit_count: number;
  last_hit_at: string;
  created_at: string;
  updated_at: string;
}

export interface AccessKey {
  key_id: string;
  code: string;
  owner_name: string;
  max_devices: number;
  allowed_cidr: string;
  is_active: boolean;
  expires_at: string;
  note: string;
  created_at: string;
  updated_at: string;
  active_device_count?: number;
}

export interface RegisteredDevice {
  device_id: string;
  access_key_id: string;
  access_key_code?: string;
  device_name: string;
  platform: DevicePlatform;
  first_ip: string;
  last_ip: string;
  status: DeviceStatus;
  request_count: number;
  created_at: string;
  last_seen_at: string;
}

export interface AccessAuditLog {
  log_id: number;
  client_ip: string;
  device_id: string;
  access_key_code: string;
  path: string;
  action: string;
  reason: string;
  created_at: string;
}

export interface AccessDecision {
  allowed: boolean;
  ip_allowed: boolean;
  device_allowed: boolean;
  client_ip: string;
  ip_check_mode: IpCheckMode;
  device_id: string;
  device_status: string;
  active_devices: number;
  max_devices: number;
  device_limit_enabled: boolean;
  require_access_key: boolean;
  access_key_valid: boolean;
  apk_download_url: string;
  expo_project_url: string;
  error_code: string;
  message: string;
  http_status: number;
  _sec?: SecuritySettings;
}

export interface ActivateAccessRequest {
  device_id?: string;
  device_name?: string;
  platform?: string;
  access_key?: string;
}

export type LineType = "condition" | "equation" | "text" | "conclusion" | "scratch" | "unknown";

export interface ExtractedLine {
  line_no: number;
  line_index?: number;
  page_no: number;
  raw_text: string;
  latex: string;
  line_type: LineType;
  is_strikethrough: boolean;
  confidence: number;
  unclear?: boolean;
}

export interface ExtractedQuestion {
  question_id: string;
  question_text: string;
  grade_level?: string;
  confidence: number;
  has_unclear?: boolean;
  lines: ExtractedLine[];
}

export interface MathVerificationSummary {
  equations_checked: number;
  valid_transitions: number;
  invalid_transitions: number;
  detected_roots?: string[];
  issues: string[];
  summary: string;
}

export interface RubricCriterion {
  criterion_id: string;
  name: string;
  description?: string;
  max_points: number;
  max_score?: number;
  required_logic?: string;
  keywords?: string[];
}

export interface QuestionRubric {
  question_id: string;
  question_text: string;
  max_score: number;
  total_points?: number;
  allow_error_propagation?: boolean;
  criteria: RubricCriterion[];
}

export interface ExamRubric {
  exam_id: string;
  title: string;
  exam_title?: string;
  grade: number;
  total_points: number;
  raw_rubric_text?: string;
  questions: QuestionRubric[];
}

export type CriterionStatus = "passed" | "partial" | "failed";
export type ConfidenceBadge = "green" | "yellow" | "red";

export interface CriterionEvaluation {
  criterion_id: string;
  name: string;
  earned_points: number;
  max_points: number;
  score?: number;
  max_score?: number;
  status: CriterionStatus;
  error_type?: string;
  feedback: string;
}

export interface QuestionGradingResult {
  question_id: string;
  suggested_score: number;
  earned_points?: number;
  max_score: number;
  total_points?: number;
  confidence?: number;
  confidence_badge: ConfidenceBadge;
  confidence_level?: ConfidenceBadge;
  needs_review: boolean;
  review_reasons: string[];
  error_propagation_detected?: boolean;
  affected_steps?: string[];
  teacher_summary_comment: string;
  criteria_evaluations: CriterionEvaluation[];
}

export interface PageImageInput {
  page_no?: number;
  mime_type?: string;
  base64: string;
}

export interface GradeSubmissionRequest {
  pages: PageImageInput[];
  rubric?: ExamRubric | null;
  student_name_hint?: string;
}

export interface GradingTelemetry {
  ocr_ms: number;
  grading_ms: number;
  total_tokens: number;
  model: string;
  provider?: string;
}

export interface GradingPayload {
  detected_student_name: string;
  extracted_questions: ExtractedQuestion[];
  math_verification: MathVerificationSummary;
  question_results: QuestionGradingResult[];
  ai_total_score: number;
  total_points: number;
  needs_teacher_review: boolean;
  telemetry: GradingTelemetry;
}

export interface RegradeQuestionRequest {
  question_id: string;
  question_text?: string;
  lines: ExtractedLine[];
  question_rubric?: QuestionRubric | null;
}

export interface ExtractRubricRequest {
  exam_text?: string;
  pages?: PageImageInput[];
  title?: string;
  grade?: number;
  total_points?: number;
}

export class GatewayError extends Error {
  readonly statusCode: number;
  readonly errorCode: string;
  readonly payload?: Record<string, unknown>;

  constructor(
    statusCode: number,
    errorCode: string,
    message: string,
    payload?: Record<string, unknown>,
  ) {
    super(message);
    this.name = "GatewayError";
    this.statusCode = statusCode;
    this.errorCode = errorCode;
    this.payload = payload;
  }
}
