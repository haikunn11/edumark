import * as SQLite from 'expo-sqlite';
import { deletePersistedPageFiles, resolvePageUri } from '../services/imagePrep';
import type {
  ExamRubric,
  ExtractedQuestion,
  GradingTelemetry,
  MathVerificationSummary,
  QuestionGradingResult,
  QuestionRubric,
  SubmissionRecord,
  SubmissionStatus,
} from './types';

const DB_NAME = 'edumark_local.db';

interface LocalExamRow {
  exam_id: string;
  title: string;
  grade: number;
  total_points: number;
  questions_json: string;
  updated_at: string;
}

interface LocalSubmissionRow {
  submission_id: string;
  exam_id: string;
  exam_title: string;
  student_name: string;
  status: string;
  ai_total_score: number;
  final_score: number;
  total_points: number;
  needs_teacher_review: number;
  teacher_note: string;
  page_uris_json: string;
  payload_json: string;
  created_at: string;
  updated_at: string;
}

interface SubmissionPayloadStored {
  extracted_questions?: ExtractedQuestion[];
  math_verification?: MathVerificationSummary;
  question_results?: QuestionGradingResult[];
  telemetry?: GradingTelemetry;
}

let dbInstance: SQLite.SQLiteDatabase | null = null;
let useMemoryFallback = false;
let initPromise: Promise<void> | null = null;

const memoryExams = new Map<string, ExamRubric>();
const memorySubmissions = new Map<string, SubmissionRecord>();

function buildSeedAutoExam(nowIso: string): ExamRubric {
  return {
    exam_id: 'AUTO',
    title: 'Tự động nhận diện Đề bài (AI Auto)',
    grade: 9,
    total_points: 10,
    questions: [
      {
        question_id: 'AUTO',
        question_text: 'Tự động nhận diện đề bài từ ảnh chụp và chia tiêu chí chấm từng bước',
        max_score: 10,
        allow_error_propagation: true,
        criteria: [],
      },
    ],
    updated_at: nowIso,
  };
}

function buildSeedToan9Exam(nowIso: string): ExamRubric {
  return {
    exam_id: 'TOAN9_01',
    title: 'Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu',
    grade: 9,
    total_points: 2.0,
    questions: [
      {
        question_id: 'Câu 1',
        question_text: 'Giải phương trình: x/(x-2) + 1 = 4/(x-2)',
        max_score: 2.0,
        allow_error_propagation: true,
        criteria: [
          {
            criterion_id: 'Q1_C1_DKXD',
            name: 'Tìm điều kiện xác định',
            description: 'Đặt điều kiện mẫu thức khác 0: x != 2',
            max_points: 0.5,
            required_logic: 'x \\neq 2',
          },
          {
            criterion_id: 'Q1_C2_BIEN_DOI',
            name: 'Quy đồng và giải phương trình',
            description: 'Quy đồng khử mẫu ra 2x = 6 <=> x = 3',
            max_points: 1.0,
            required_logic: 'x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow 3 = x',
          },
          {
            criterion_id: 'Q1_C3_KET_LUAN',
            name: 'Đối chiếu điều kiện và kết luận tập nghiệm',
            description: 'Đối chiếu x = 3 thỏa mãn ĐKXĐ, S = {3}',
            max_points: 0.5,
            required_logic: 'x = 3 thỏa mãn ĐKXĐ, S = {3}',
          },
        ],
      },
    ],
    updated_at: nowIso,
  };
}

function stripVietnameseAccents(input: string): string {
  return (input || '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'D')
    .toLowerCase();
}

function safeJsonParse<T>(raw: string | null | undefined, fallback: T): T {
  if (!raw) {
    return fallback;
  }
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function rowToExam(row: LocalExamRow): ExamRubric {
  const questions = safeJsonParse<QuestionRubric[]>(row.questions_json, []);
  return {
    exam_id: row.exam_id,
    title: row.title,
    grade: Number.isFinite(row.grade) ? row.grade : 9,
    total_points: Number.isFinite(row.total_points) ? row.total_points : 10,
    questions: Array.isArray(questions) ? questions : [],
    updated_at: row.updated_at,
  };
}

function defaultMathVerification(): MathVerificationSummary {
  return {
    equations_checked: 0,
    valid_transitions: 0,
    invalid_transitions: 0,
    issues: [],
    summary: 'Chưa có dữ liệu kiểm chứng toán học.',
  };
}

function normalizeStatus(status: string | undefined): SubmissionStatus {
  if (status === 'APPROVED' || status === 'FLAGGED_REVIEW' || status === 'GRADED_DRAFT') {
    return status;
  }
  return 'GRADED_DRAFT';
}

function toStoredPageRef(uriOrRel: string): string {
  const trimmed = (uriOrRel ?? '').trim();
  if (!trimmed) {
    return '';
  }
  if (trimmed.startsWith('edumark_pages/')) {
    const suffix = trimmed.slice('edumark_pages/'.length).trim();
    if (suffix && !suffix.includes('..')) {
      return `edumark_pages/${suffix}`;
    }
    return trimmed;
  }
  const marker = '/edumark_pages/';
  const idx = trimmed.lastIndexOf(marker);
  if (idx >= 0) {
    const suffix = trimmed.slice(idx + marker.length).trim();
    if (suffix && !suffix.includes('..')) {
      return `edumark_pages/${suffix}`;
    }
  }
  return trimmed;
}

function withResolvedPageUris(rec: SubmissionRecord): SubmissionRecord {
  return {
    ...rec,
    page_uris: Array.isArray(rec.page_uris)
      ? rec.page_uris.map((u) => resolvePageUri(u))
      : [],
  };
}

function rowToSubmission(row: LocalSubmissionRow): SubmissionRecord {
  const pageUris = safeJsonParse<string[]>(row.page_uris_json, []);
  const payload = safeJsonParse<SubmissionPayloadStored>(row.payload_json, {});
  return {
    submission_id: row.submission_id,
    exam_id: row.exam_id,
    exam_title: row.exam_title,
    student_name: row.student_name,
    status: normalizeStatus(row.status),
    ai_total_score: Number.isFinite(row.ai_total_score) ? row.ai_total_score : 0,
    final_score: Number.isFinite(row.final_score) ? row.final_score : 0,
    total_points: Number.isFinite(row.total_points) ? row.total_points : 10,
    needs_teacher_review: Boolean(row.needs_teacher_review),
    teacher_note: row.teacher_note ?? '',
    page_uris: Array.isArray(pageUris) ? pageUris.map((u) => resolvePageUri(u)) : [],
    extracted_questions: Array.isArray(payload.extracted_questions)
      ? payload.extracted_questions
      : [],
    math_verification: payload.math_verification ?? defaultMathVerification(),
    question_results: Array.isArray(payload.question_results) ? payload.question_results : [],
    telemetry: payload.telemetry,
    created_at: row.created_at,
    updated_at: row.updated_at,
  };
}

function sortExams(exams: ExamRubric[]): ExamRubric[] {
  return [...exams].sort((a, b) => {
    const aAuto = a.exam_id.toUpperCase() === 'AUTO' ? 0 : 1;
    const bAuto = b.exam_id.toUpperCase() === 'AUTO' ? 0 : 1;
    if (aAuto !== bAuto) {
      return aAuto - bAuto;
    }
    return (b.updated_at ?? '').localeCompare(a.updated_at ?? '');
  });
}

export async function initLocalDb(): Promise<void> {
  if (initPromise) {
    return initPromise;
  }

  initPromise = (async () => {
    const nowIso = new Date().toISOString();
    const autoExam = buildSeedAutoExam(nowIso);
    const toan9Exam = buildSeedToan9Exam(nowIso);

    try {
      const db = await SQLite.openDatabaseAsync(DB_NAME);
      await db.execAsync(`
        CREATE TABLE IF NOT EXISTS local_exams (
          exam_id TEXT PRIMARY KEY NOT NULL,
          title TEXT NOT NULL,
          grade INTEGER NOT NULL DEFAULT 9,
          total_points REAL NOT NULL DEFAULT 10,
          questions_json TEXT NOT NULL DEFAULT '[]',
          updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS local_submissions (
          submission_id TEXT PRIMARY KEY NOT NULL,
          exam_id TEXT NOT NULL,
          exam_title TEXT NOT NULL DEFAULT '',
          student_name TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'GRADED_DRAFT',
          ai_total_score REAL NOT NULL DEFAULT 0,
          final_score REAL NOT NULL DEFAULT 0,
          total_points REAL NOT NULL DEFAULT 10,
          needs_teacher_review INTEGER NOT NULL DEFAULT 0,
          teacher_note TEXT NOT NULL DEFAULT '',
          page_uris_json TEXT NOT NULL DEFAULT '[]',
          payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_local_submissions_created
          ON local_submissions(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_local_submissions_exam
          ON local_submissions(exam_id);
        CREATE INDEX IF NOT EXISTS idx_local_submissions_status
          ON local_submissions(status);

        CREATE TABLE IF NOT EXISTS local_app_meta (
          meta_key TEXT PRIMARY KEY NOT NULL,
          meta_value TEXT NOT NULL
        );
      `);

      await db.runAsync(
        `INSERT OR IGNORE INTO local_exams (exam_id, title, grade, total_points, questions_json, updated_at)
         VALUES (?, ?, ?, ?, ?, ?)`,
        [
          autoExam.exam_id,
          autoExam.title,
          autoExam.grade,
          autoExam.total_points,
          JSON.stringify(autoExam.questions),
          nowIso,
        ]
      );

      const seededRow = await db.getFirstAsync<{ meta_value: string }>(
        `SELECT meta_value FROM local_app_meta WHERE meta_key = ?`,
        ['seeded_v1']
      );

      if (!seededRow) {
        await db.runAsync(
          `INSERT OR IGNORE INTO local_exams (exam_id, title, grade, total_points, questions_json, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)`,
          [
            toan9Exam.exam_id,
            toan9Exam.title,
            toan9Exam.grade,
            toan9Exam.total_points,
            JSON.stringify(toan9Exam.questions),
            nowIso,
          ]
        );
        await db.runAsync(
          `INSERT OR REPLACE INTO local_app_meta (meta_key, meta_value) VALUES (?, ?)`,
          ['seeded_v1', '1']
        );
      }

      dbInstance = db;
      useMemoryFallback = false;
    } catch {
      useMemoryFallback = true;
      dbInstance = null;
      if (!memoryExams.has('AUTO')) {
        memoryExams.set('AUTO', autoExam);
      }
      if (!memoryExams.has('TOAN9_01') && memoryExams.size <= 1) {
        memoryExams.set('TOAN9_01', toan9Exam);
      }
    }
  })();

  return initPromise;
}

async function ensureDb(): Promise<SQLite.SQLiteDatabase | null> {
  await initLocalDb();
  return useMemoryFallback ? null : dbInstance;
}

export async function listLocalExams(): Promise<ExamRubric[]> {
  const db = await ensureDb();
  if (!db) {
    return sortExams(Array.from(memoryExams.values()));
  }

  const rows = await db.getAllAsync<LocalExamRow>(
    `SELECT exam_id, title, grade, total_points, questions_json, updated_at
     FROM local_exams
     ORDER BY CASE WHEN UPPER(exam_id) = 'AUTO' THEN 0 ELSE 1 END ASC, updated_at DESC`
  );
  return rows.map(rowToExam);
}

export async function getLocalExam(examId: string): Promise<ExamRubric | null> {
  const id = (examId ?? '').trim();
  if (!id) {
    return null;
  }

  const db = await ensureDb();
  if (!db) {
    return memoryExams.get(id) ?? null;
  }

  const row = await db.getFirstAsync<LocalExamRow>(
    `SELECT exam_id, title, grade, total_points, questions_json, updated_at
     FROM local_exams
     WHERE exam_id = ?`,
    [id]
  );
  return row ? rowToExam(row) : null;
}

export async function saveLocalExam(exam: ExamRubric): Promise<ExamRubric> {
  const db = await ensureDb();
  const nowIso = new Date().toISOString();
  const cleanId = (exam.exam_id ?? '').trim() || `EXAM_${Date.now().toString(36).toUpperCase()}`;
  const normalized: ExamRubric = {
    exam_id: cleanId,
    title: (exam.title ?? '').trim() || 'Đề kiểm tra EduMark',
    grade: Number.isFinite(exam.grade) && exam.grade > 0 ? Math.round(exam.grade) : 9,
    total_points:
      Number.isFinite(exam.total_points) && exam.total_points > 0
        ? Math.round(exam.total_points * 100) / 100
        : 10,
    questions: Array.isArray(exam.questions) ? exam.questions : [],
    updated_at: nowIso,
  };

  if (!db) {
    memoryExams.set(normalized.exam_id, normalized);
    return normalized;
  }

  await db.runAsync(
    `INSERT OR REPLACE INTO local_exams (exam_id, title, grade, total_points, questions_json, updated_at)
     VALUES (?, ?, ?, ?, ?, ?)`,
    [
      normalized.exam_id,
      normalized.title,
      normalized.grade,
      normalized.total_points,
      JSON.stringify(normalized.questions),
      nowIso,
    ]
  );

  return normalized;
}

export async function deleteLocalExam(examId: string): Promise<boolean> {
  const id = (examId ?? '').trim();
  if (!id || id.toUpperCase() === 'AUTO') {
    return false;
  }

  const db = await ensureDb();
  if (!db) {
    return memoryExams.delete(id);
  }

  const res = await db.runAsync(`DELETE FROM local_exams WHERE exam_id = ?`, [id]);
  return res.changes > 0;
}

export async function listLocalSubmissions(filter?: {
  search?: string;
  status?: string;
  examId?: string;
}): Promise<SubmissionRecord[]> {
  const db = await ensureDb();
  const statusFilter =
    filter?.status && filter.status.trim() && filter.status.trim().toUpperCase() !== 'ALL'
      ? filter.status.trim()
      : '';
  const examFilter =
    filter?.examId && filter.examId.trim() && filter.examId.trim().toUpperCase() !== 'ALL'
      ? filter.examId.trim()
      : '';
  const searchRaw = (filter?.search ?? '').trim();
  const searchNorm = searchRaw ? stripVietnameseAccents(searchRaw) : '';

  let records: SubmissionRecord[];

  if (!db) {
    records = Array.from(memorySubmissions.values())
      .map(withResolvedPageUris)
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
  } else {
    const clauses: string[] = [];
    const params: (string | number | null)[] = [];

    if (statusFilter) {
      clauses.push('status = ?');
      params.push(statusFilter);
    }
    if (examFilter) {
      clauses.push('exam_id = ?');
      params.push(examFilter);
    }

    const whereSql = clauses.length > 0 ? `WHERE ${clauses.join(' AND ')}` : '';
    const rows = await db.getAllAsync<LocalSubmissionRow>(
      `SELECT submission_id, exam_id, exam_title, student_name, status,
              ai_total_score, final_score, total_points, needs_teacher_review,
              teacher_note, page_uris_json, payload_json, created_at, updated_at
       FROM local_submissions
       ${whereSql}
       ORDER BY created_at DESC, updated_at DESC`,
      params
    );
    records = rows.map(rowToSubmission);
  }

  if (!db) {
    if (statusFilter) {
      records = records.filter((r) => r.status === statusFilter);
    }
    if (examFilter) {
      records = records.filter((r) => r.exam_id === examFilter);
    }
  }

  if (searchNorm) {
    records = records.filter((r) => {
      const haystack = stripVietnameseAccents(
        `${r.student_name} ${r.exam_title} ${r.exam_id} ${r.submission_id} ${r.teacher_note}`
      );
      return haystack.includes(searchNorm);
    });
  }

  return records;
}

export async function getLocalSubmission(submissionId: string): Promise<SubmissionRecord | null> {
  const id = (submissionId ?? '').trim();
  if (!id) {
    return null;
  }

  const db = await ensureDb();
  if (!db) {
    const mem = memorySubmissions.get(id);
    return mem ? withResolvedPageUris(mem) : null;
  }

  const row = await db.getFirstAsync<LocalSubmissionRow>(
    `SELECT submission_id, exam_id, exam_title, student_name, status,
            ai_total_score, final_score, total_points, needs_teacher_review,
            teacher_note, page_uris_json, payload_json, created_at, updated_at
     FROM local_submissions
     WHERE submission_id = ?`,
    [id]
  );
  return row ? rowToSubmission(row) : null;
}

export async function saveLocalSubmission(sub: SubmissionRecord): Promise<SubmissionRecord> {
  const db = await ensureDb();
  const nowIso = new Date().toISOString();
  const cleanId =
    (sub.submission_id ?? '').trim() ||
    `sub_${Date.now().toString(36)}_${Math.random().toString(16).slice(2, 8)}`;

  const totalPoints =
    Number.isFinite(sub.total_points) && sub.total_points > 0
      ? Math.round(sub.total_points * 100) / 100
      : 10;
  const aiTotal = Number.isFinite(sub.ai_total_score)
    ? Math.max(0, Math.min(totalPoints, Math.round(sub.ai_total_score * 100) / 100))
    : 0;
  const finalScore = Number.isFinite(sub.final_score)
    ? Math.max(0, Math.min(totalPoints, Math.round(sub.final_score * 100) / 100))
    : aiTotal;

  const storedPageRefs = Array.isArray(sub.page_uris)
    ? sub.page_uris.map(toStoredPageRef).filter((u) => u.length > 0)
    : [];
  const resolvedPageUris = storedPageRefs.map((u) => resolvePageUri(u));

  const normalized: SubmissionRecord = {
    submission_id: cleanId,
    exam_id: (sub.exam_id ?? '').trim() || 'AUTO',
    exam_title: (sub.exam_title ?? '').trim() || 'Bài chấm EduMark AI',
    student_name: (sub.student_name ?? '').trim() || 'Học sinh chưa rõ tên',
    status: normalizeStatus(sub.status),
    ai_total_score: aiTotal,
    final_score: finalScore,
    total_points: totalPoints,
    needs_teacher_review: Boolean(sub.needs_teacher_review),
    teacher_note: sub.teacher_note ?? '',
    page_uris: resolvedPageUris,
    extracted_questions: Array.isArray(sub.extracted_questions) ? sub.extracted_questions : [],
    math_verification: sub.math_verification ?? defaultMathVerification(),
    question_results: Array.isArray(sub.question_results) ? sub.question_results : [],
    telemetry: sub.telemetry,
    created_at: (sub.created_at ?? '').trim() || nowIso,
    updated_at: nowIso,
  };

  if (!db) {
    memorySubmissions.set(normalized.submission_id, {
      ...normalized,
      page_uris: storedPageRefs,
    });
    return normalized;
  }

  const payloadJson = JSON.stringify({
    extracted_questions: normalized.extracted_questions,
    math_verification: normalized.math_verification,
    question_results: normalized.question_results,
    telemetry: normalized.telemetry,
  } satisfies SubmissionPayloadStored);

  await db.runAsync(
    `INSERT OR REPLACE INTO local_submissions (
      submission_id, exam_id, exam_title, student_name, status,
      ai_total_score, final_score, total_points, needs_teacher_review,
      teacher_note, page_uris_json, payload_json, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    [
      normalized.submission_id,
      normalized.exam_id,
      normalized.exam_title,
      normalized.student_name,
      normalized.status,
      normalized.ai_total_score,
      normalized.final_score,
      normalized.total_points,
      normalized.needs_teacher_review ? 1 : 0,
      normalized.teacher_note,
      JSON.stringify(storedPageRefs),
      payloadJson,
      normalized.created_at,
      normalized.updated_at,
    ]
  );

  return normalized;
}

export async function deleteLocalSubmission(submissionId: string): Promise<boolean> {
  const id = (submissionId ?? '').trim();
  if (!id) {
    return false;
  }

  const db = await ensureDb();
  if (!db) {
    const existing = memorySubmissions.get(id);
    const deleted = memorySubmissions.delete(id);
    if (deleted && existing?.page_uris?.length) {
      await deletePersistedPageFiles(existing.page_uris);
    }
    return deleted;
  }

  const existingRow = await db.getFirstAsync<{ page_uris_json: string }>(
    `SELECT page_uris_json FROM local_submissions WHERE submission_id = ?`,
    [id]
  );
  const res = await db.runAsync(`DELETE FROM local_submissions WHERE submission_id = ?`, [id]);
  if (res.changes > 0 && existingRow?.page_uris_json) {
    const storedUris = safeJsonParse<string[]>(existingRow.page_uris_json, []);
    if (Array.isArray(storedUris) && storedUris.length > 0) {
      await deletePersistedPageFiles(storedUris);
    }
  }
  return res.changes > 0;
}

export async function deleteLocalSubmissionsBulk(ids: string[]): Promise<number> {
  if (!Array.isArray(ids) || ids.length === 0) {
    return 0;
  }

  const uniqueIds = Array.from(
    new Set(ids.map((id) => (id ?? '').trim()).filter((id) => id.length > 0))
  );
  if (uniqueIds.length === 0) {
    return 0;
  }

  const db = await ensureDb();
  if (!db) {
    let removed = 0;
    const filesToDelete: string[] = [];
    for (const id of uniqueIds) {
      const existing = memorySubmissions.get(id);
      if (memorySubmissions.delete(id)) {
        removed += 1;
        if (existing?.page_uris?.length) {
          filesToDelete.push(...existing.page_uris);
        }
      }
    }
    if (filesToDelete.length > 0) {
      await deletePersistedPageFiles(filesToDelete);
    }
    return removed;
  }

  const placeholders = uniqueIds.map(() => '?').join(', ');
  const existingRows = await db.getAllAsync<{ page_uris_json: string }>(
    `SELECT page_uris_json FROM local_submissions WHERE submission_id IN (${placeholders})`,
    uniqueIds
  );
  const res = await db.runAsync(
    `DELETE FROM local_submissions WHERE submission_id IN (${placeholders})`,
    uniqueIds
  );
  if (res.changes > 0 && existingRows.length > 0) {
    const filesToDelete: string[] = [];
    for (const row of existingRows) {
      const parsed = safeJsonParse<string[]>(row.page_uris_json, []);
      if (Array.isArray(parsed)) {
        filesToDelete.push(...parsed);
      }
    }
    if (filesToDelete.length > 0) {
      await deletePersistedPageFiles(filesToDelete);
    }
  }
  return res.changes;
}
