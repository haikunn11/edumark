export type IpCheckMode = 'off' | 'blacklist' | 'whitelist';
export type DeviceStatus = 'active' | 'blocked' | 'pending' | 'unregistered' | 'bypass';
export type SubmissionStatus = 'GRADED_DRAFT' | 'FLAGGED_REVIEW' | 'APPROVED';

export interface RubricCriterion {
  criterion_id: string;
  name: string;
  description: string;
  max_points: number;
  required_logic?: string;
}

export interface QuestionRubric {
  question_id: string;
  question_text: string;
  max_score: number;
  allow_error_propagation?: boolean;
  criteria: RubricCriterion[];
}

export interface ExamRubric {
  exam_id: string;
  title: string;
  grade: number;
  total_points: number;
  questions: QuestionRubric[];
  updated_at?: string;
}

export interface ExtractedLine {
  line_no: number;
  page_no: number;
  raw_text: string;
  latex: string;
  line_type: 'equation' | 'text' | 'condition' | 'conclusion' | 'scratch' | 'unknown';
  is_strikethrough: boolean;
  confidence: number;
}

export interface ExtractedQuestion {
  question_id: string;
  question_text: string;
  confidence: number;
  lines: ExtractedLine[];
}

export interface CriterionEvaluation {
  criterion_id: string;
  name: string;
  earned_points: number;
  max_points: number;
  status: 'passed' | 'partial' | 'failed';
  feedback: string;
}

export interface QuestionGradingResult {
  question_id: string;
  suggested_score: number;
  max_score: number;
  confidence_badge: 'green' | 'yellow' | 'red';
  needs_review: boolean;
  review_reasons: string[];
  teacher_summary_comment: string;
  criteria_evaluations: CriterionEvaluation[];
}

export interface MathVerificationSummary {
  equations_checked: number;
  valid_transitions: number;
  invalid_transitions: number;
  issues: string[];
  summary: string;
}

export interface GradingTelemetry {
  ocr_ms: number;
  grading_ms: number;
  total_tokens: number;
  model: string;
}

export interface SubmissionRecord {
  submission_id: string;
  exam_id: string;
  exam_title: string;
  student_name: string;
  status: SubmissionStatus;
  ai_total_score: number;
  final_score: number;
  total_points: number;
  needs_teacher_review: boolean;
  teacher_note: string;
  page_uris: string[];
  extracted_questions: ExtractedQuestion[];
  math_verification: MathVerificationSummary;
  question_results: QuestionGradingResult[];
  telemetry?: GradingTelemetry;
  created_at: string;
  updated_at: string;
}

export interface CapturedPageDraft {
  id: string;
  uri: string;
  relativePath?: string;
  width?: number;
  height?: number;
  mimeType: string;
  base64?: string;
}

export interface AttentionItem {
  level: 'error' | 'warn';
  qid: string | null;
  title: string;
  detail: string;
}

export interface AccessStatusResponse {
  allowed: boolean;
  ip_allowed: boolean;
  device_allowed: boolean;
  client_ip: string;
  ip_check_mode: IpCheckMode;
  device_id: string;
  device_status: DeviceStatus;
  active_devices: number;
  max_devices: number;
  device_limit_enabled: boolean;
  require_access_key: boolean;
  access_key_valid: boolean;
  apk_download_url?: string;
  expo_project_url?: string;
  error_code: string;
  message: string;
}

export interface SecuritySettingsDto {
  ip_check_mode: IpCheckMode;
  device_limit_enabled: boolean;
  global_max_devices: number;
  require_access_key: boolean;
  require_device_approval: boolean;
  ai_provider: 'gemini' | 'openai' | 'openrouter';
  ai_api_key_override?: string;
  vision_model: string;
  reasoning_model: string;
  apk_download_url: string;
  expo_project_url: string;
  updated_at?: string;
}

export interface IpRuleDto {
  rule_id: string;
  ip_or_cidr: string;
  rule_type: 'allow' | 'block';
  label: string;
  is_active: boolean;
  expires_at: string;
  hit_count: number;
  last_hit_at?: string;
  created_at?: string;
}

export interface AccessKeyDto {
  key_id: string;
  code: string;
  owner_name: string;
  max_devices: number;
  active_device_count?: number;
  allowed_cidr: string;
  is_active: boolean;
  expires_at: string;
  note: string;
  created_at?: string;
}

export interface RegisteredDeviceDto {
  device_id: string;
  access_key_id: string;
  access_key_code?: string;
  owner_name?: string;
  device_name: string;
  platform: string;
  first_ip: string;
  last_ip: string;
  status: 'active' | 'blocked' | 'pending';
  request_count: number;
  created_at: string;
  last_seen_at: string;
}

export interface AccessAuditLogDto {
  log_id: number;
  client_ip: string;
  device_id: string;
  access_key_code: string;
  path: string;
  action: string;
  reason: string;
  created_at: string;
}

export interface AdminOverviewDto {
  caller_ip: string;
  counts: {
    ip_rules: number;
    access_keys: number;
    active_devices: number;
    total_devices: number;
  };
  settings: SecuritySettingsDto;
  ai_key_masked: string;
  recent_logs: AccessAuditLogDto[];
}

export class GatewayApiError extends Error {
  status: number;
  errorCode: string;
  detail: Partial<AccessStatusResponse> & Record<string, unknown>;

  constructor(status: number, errorCode: string, message: string, detail: Record<string, unknown> = {}) {
    super(message);
    this.name = 'GatewayApiError';
    this.status = status;
    this.errorCode = errorCode;
    this.detail = detail;
  }
}
