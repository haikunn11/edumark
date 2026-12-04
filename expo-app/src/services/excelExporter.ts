import * as XLSX from 'xlsx';
import type { SubmissionRecord, SubmissionStatus } from '../core/types';

type XlsxModule = typeof XLSX;

function getXlsx(): XlsxModule {
  const candidate = XLSX as XlsxModule & { default?: XlsxModule };
  return candidate.utils ? candidate : (candidate.default ?? candidate);
}

function formatStatusVi(status: SubmissionStatus): string {
  switch (status) {
    case 'APPROVED':
      return 'Đã duyệt';
    case 'FLAGGED_REVIEW':
      return 'Cần kiểm tra';
    case 'GRADED_DRAFT':
    default:
      return 'Bản nháp AI';
  }
}

function formatQuestionScoresSummary(sub: SubmissionRecord): string {
  if (!Array.isArray(sub.question_results) || sub.question_results.length === 0) {
    return '';
  }
  return sub.question_results
    .map((q) => `${q.question_id}: ${q.suggested_score}/${q.max_score}`)
    .join('; ');
}

function formatCommentSummary(sub: SubmissionRecord): string {
  if (sub.teacher_note && sub.teacher_note.trim().length > 0) {
    return sub.teacher_note.trim();
  }
  if (!Array.isArray(sub.question_results) || sub.question_results.length === 0) {
    return '';
  }
  return sub.question_results
    .map((q) =>
      q.teacher_summary_comment ? `${q.question_id}: ${q.teacher_summary_comment.trim()}` : ''
    )
    .filter((line) => line.length > 0)
    .join(' | ');
}

function formatDateVi(isoStr: string): string {
  if (!isoStr) {
    return '';
  }
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) {
    return isoStr;
  }
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(
    d.getHours()
  )}:${pad(d.getMinutes())}`;
}

function sanitizeFilenamePrefix(prefix?: string): string {
  const raw = (prefix ?? 'Bang_Diem_EduMark').trim();
  const normalized = raw
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/đ/g, 'd')
    .replace(/Đ/g, 'D')
    .replace(/[^A-Za-z0-9_-]+/g, '_')
    .replace(/^_+|_+$/g, '');
  return normalized || 'Bang_Diem_EduMark';
}

export interface SubmissionExcelRow {
  STT: number;
  'Họ và tên': string;
  'Mã đề': string;
  'Điểm AI': number;
  'Điểm chốt': number;
  'Thang điểm': number;
  'Điểm từng câu': string;
  'Trạng thái': string;
  'Nhận xét': string;
  'Ngày chấm': string;
}

export function buildSubmissionsWorkbookBase64(
  submissions: SubmissionRecord[],
  title?: string
): string {
  const xlsx = getXlsx();
  const list = Array.isArray(submissions) ? submissions : [];
  const reportTitle = (title ?? '').trim() || 'Bảng điểm EduMark AI';

  const headers: Array<keyof SubmissionExcelRow> = [
    'STT',
    'Họ và tên',
    'Mã đề',
    'Điểm AI',
    'Điểm chốt',
    'Thang điểm',
    'Điểm từng câu',
    'Trạng thái',
    'Nhận xét',
    'Ngày chấm',
  ];

  const rows: SubmissionExcelRow[] = list.map((sub, index) => ({
    STT: index + 1,
    'Họ và tên': sub.student_name || 'Học sinh chưa rõ tên',
    'Mã đề': sub.exam_id || 'AUTO',
    'Điểm AI': Number.isFinite(sub.ai_total_score) ? sub.ai_total_score : 0,
    'Điểm chốt': Number.isFinite(sub.final_score) ? sub.final_score : 0,
    'Thang điểm': Number.isFinite(sub.total_points) ? sub.total_points : 10,
    'Điểm từng câu': formatQuestionScoresSummary(sub),
    'Trạng thái': formatStatusVi(sub.status),
    'Nhận xét': formatCommentSummary(sub),
    'Ngày chấm': formatDateVi(sub.updated_at || sub.created_at),
  }));

  const worksheet = xlsx.utils.json_to_sheet(rows, { header: headers });
  worksheet['!cols'] = [
    { wch: 6 },
    { wch: 24 },
    { wch: 14 },
    { wch: 10 },
    { wch: 11 },
    { wch: 11 },
    { wch: 28 },
    { wch: 15 },
    { wch: 36 },
    { wch: 18 },
  ];

  const avgScore =
    list.length > 0
      ? Math.round(
          (list.reduce((acc, s) => acc + (Number.isFinite(s.final_score) ? s.final_score : 0), 0) /
            list.length) *
            100
        ) / 100
      : 0;

  const summarySheet = xlsx.utils.aoa_to_sheet([
    ['Tiêu đề bảng điểm', reportTitle],
    ['Tổng số bài chấm', list.length],
    ['Điểm trung bình', avgScore],
    ['Thời gian xuất', formatDateVi(new Date().toISOString())],
  ]);
  summarySheet['!cols'] = [{ wch: 22 }, { wch: 38 }];

  const workbook = xlsx.utils.book_new();
  workbook.Props = {
    Title: reportTitle,
    Author: 'EduMark AI',
    CreatedDate: new Date(),
  };

  xlsx.utils.book_append_sheet(workbook, worksheet, 'Bảng điểm');
  xlsx.utils.book_append_sheet(workbook, summarySheet, 'Tổng hợp');

  return xlsx.write(workbook, { type: 'base64', bookType: 'xlsx' });
}

export async function exportAndShareSubmissionsExcel(
  submissions: SubmissionRecord[],
  filenamePrefix?: string
): Promise<string> {
  const base64Data = buildSubmissionsWorkbookBase64(submissions, filenamePrefix);
  const FileSystemLegacy = await import('expo-file-system/legacy');
  const Sharing = await import('expo-sharing');

  const baseDir = FileSystemLegacy.cacheDirectory || FileSystemLegacy.documentDirectory;
  if (!baseDir) {
    throw new Error('Không truy cập được bộ nhớ tạm trên điện thoại để lưu file Excel.');
  }

  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(
    now.getHours()
  )}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const safePrefix = sanitizeFilenamePrefix(filenamePrefix);
  const normalizedDir = baseDir.endsWith('/') ? baseDir : `${baseDir}/`;
  const fileUri = `${normalizedDir}${safePrefix}_${stamp}.xlsx`;

  await FileSystemLegacy.writeAsStringAsync(fileUri, base64Data, {
    encoding: FileSystemLegacy.EncodingType.Base64,
  });

  const canShare = await Sharing.isAvailableAsync();
  if (!canShare) {
    throw new Error('Thiết bị hiện tại không hỗ trợ hộp thoại chia sẻ file trực tiếp.');
  }

  await Sharing.shareAsync(fileUri, {
    mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    UTI: 'org.openxmlformats.spreadsheetml.sheet',
    dialogTitle: 'Chia sẻ Bảng điểm Excel (Zalo / Email)',
  });

  return fileUri;
}
