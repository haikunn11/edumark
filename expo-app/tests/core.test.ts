/// <reference types="node" />
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import * as nodeModule from 'node:module';
import * as XLSX from 'xlsx';

import type {
  ExtractedQuestion,
  QuestionGradingResult,
  SubmissionRecord,
} from '../src/core/types';
import type * as ConfigModule from '../src/core/config';
import type * as MathVerifierModule from '../src/services/mathVerifier';
import type * as ExcelExporterModule from '../src/services/excelExporter';
import type * as DeviceIdentityModule from '../src/core/deviceIdentity';
import type * as LocalDbModule from '../src/core/localDb';
import type * as ImagePrepModule from '../src/services/imagePrep';
import type * as GatewayClientModule from '../src/services/gatewayClient';

interface ModuleResolveContext {
  parentURL?: string;
  conditions?: string[];
}

type NextResolveFn = (
  specifier: string,
  context: ModuleResolveContext
) => { url: string; shortCircuit?: boolean };

const NATIVE_STUBS: Record<string, string> = {
  'react-native': `export const Platform = { OS: 'android', Version: 34, constants: { Brand: 'Samsung', Model: 'SM-S918B' } };`,
  'expo-secure-store': `export async function isAvailableAsync() { return false; } export async function getItemAsync() { return null; } export async function setItemAsync() {} export async function deleteItemAsync() {}`,
  'expo-crypto': `export function getRandomBytes(n) { const arr = new Uint8Array(n); crypto.getRandomValues(arr); return arr; }`,
  'expo-sqlite': `export async function openDatabaseAsync() { throw new Error('SQLite native unavailable in Node test'); }`,
  'expo-image-picker': `export async function requestCameraPermissionsAsync() { return { granted: true }; } export async function requestMediaLibraryPermissionsAsync() { return { granted: true }; } export async function launchCameraAsync() { return { canceled: true, assets: null }; } export async function launchImageLibraryAsync() { return { canceled: true, assets: null }; } export async function getPendingResultAsync() { return globalThis.__mockPendingPickerResult ?? []; }`,
  'expo-image-manipulator': `export const SaveFormat = { JPEG: 'jpeg', PNG: 'png', WEBP: 'webp' }; export const ImageManipulator = { manipulate: () => ({ resize() { return this; }, rotate() { return this; }, reset() { return this; }, release() {}, async renderAsync() { return { width: 800, height: 1000, release() {}, async saveAsync(opts) { return { uri: 'file:///cache/tmp.jpg', width: 800, height: 1000, base64: opts && opts.base64 ? 'YWJj' : undefined }; } }; } }) };`,
  'expo-file-system': `export class File { constructor(uri) { this.uri = uri; } async base64() { return 'YWJj'; } } export const Paths = {};`,
  'expo-file-system/legacy': `export const cacheDirectory = 'file:///cache/'; export const documentDirectory = 'file:///doc/'; export const EncodingType = { UTF8: 'utf8', Base64: 'base64' }; export async function readAsStringAsync() { return 'YWJj'; } export async function writeAsStringAsync() {} export async function makeDirectoryAsync(dir) { (globalThis.__mockFsMadeDirs ??= []).push(dir); } export async function copyAsync(opts) { (globalThis.__mockFsCopied ??= []).push(opts); } export async function deleteAsync(uri) { (globalThis.__mockFsDeleted ??= []).push(uri); }`,
  'expo-sharing': `export async function isAvailableAsync() { return true; } export async function shareAsync() {}`,
};

const modWithHooks = nodeModule as unknown as {
  registerHooks?: (hooks: {
    resolve: (
      specifier: string,
      context: ModuleResolveContext,
      nextResolve: NextResolveFn
    ) => { url: string; shortCircuit?: boolean };
  }) => void;
};

modWithHooks.registerHooks?.({
  resolve(specifier, context, nextResolve) {
    if (specifier in NATIVE_STUBS) {
      const encoded = encodeURIComponent(NATIVE_STUBS[specifier]);
      return {
        url: `data:text/javascript;charset=utf-8,${encoded}`,
        shortCircuit: true,
      };
    }

    if (
      (specifier.startsWith('./') || specifier.startsWith('../')) &&
      !/\.[a-z0-9]+$/i.test(specifier) &&
      context.parentURL
    ) {
      const candidateUrl = new URL(`${specifier}.ts`, context.parentURL).href;
      return nextResolve(candidateUrl, context);
    }

    return nextResolve(specifier, context);
  },
});

const configPromise = import('../src/core/config') as Promise<typeof ConfigModule>;
const mathVerifierPromise = import('../src/services/mathVerifier') as Promise<
  typeof MathVerifierModule
>;
const excelExporterPromise = import('../src/services/excelExporter') as Promise<
  typeof ExcelExporterModule
>;
const deviceIdentityPromise = import('../src/core/deviceIdentity') as Promise<
  typeof DeviceIdentityModule
>;
const localDbPromise = import('../src/core/localDb') as Promise<typeof LocalDbModule>;
const imagePrepPromise = import('../src/services/imagePrep') as Promise<typeof ImagePrepModule>;
const gatewayClientPromise = import('../src/services/gatewayClient') as Promise<
  typeof GatewayClientModule
>;

function getXlsx() {
  const c = XLSX as typeof XLSX & { default?: typeof XLSX };
  return c.utils ? c : (c.default ?? c);
}

describe('WP2 — EduMark AI Expo Core Suite', () => {
  it('1. fitResultToMax: kẹp cứng điểm ảo giác vượt barem (12/3đ -> 3/3đ) khi không có tiêu chí', async () => {
    const { fitResultToMax } = await mathVerifierPromise;
    const raw: QuestionGradingResult = {
      question_id: 'Câu 1',
      suggested_score: 12,
      max_score: 3,
      confidence_badge: 'green',
      needs_review: false,
      review_reasons: [],
      teacher_summary_comment: 'Làm tốt',
      criteria_evaluations: [],
    };

    const fitted = fitResultToMax(raw, 3);
    assert.equal(fitted.max_score, 3);
    assert.equal(fitted.suggested_score, 3);
  });

  it('2. fitResultToMax: quy đổi tỉ lệ khi LLM chấm nhầm thang 10 cho câu 3 điểm và khớp tổng tiêu chí', async () => {
    const { fitResultToMax } = await mathVerifierPromise;
    const raw: QuestionGradingResult = {
      question_id: 'Câu 2',
      suggested_score: 12,
      max_score: 10,
      confidence_badge: 'yellow',
      needs_review: false,
      review_reasons: [],
      teacher_summary_comment: 'Đúng hướng',
      criteria_evaluations: [
        {
          criterion_id: 'C1',
          name: 'Biến đổi phương trình',
          earned_points: 5,
          max_points: 5,
          status: 'passed',
          feedback: 'Đúng',
        },
        {
          criterion_id: 'C2',
          name: 'Kết luận nghiệm',
          earned_points: 4,
          max_points: 5,
          status: 'partial',
          feedback: 'Thiếu đối chiếu nhẹ',
        },
      ],
    };

    const fitted = fitResultToMax(raw, 3);
    assert.equal(fitted.max_score, 3);
    assert.equal(fitted.suggested_score, 2.7);
    const critSum =
      Math.round(
        fitted.criteria_evaluations.reduce((s, c) => s + c.earned_points, 0) * 100
      ) / 100;
    assert.equal(fitted.suggested_score, critSum);
    assert.ok(fitted.suggested_score <= 3);
  });

  it('3. verifyQuestionMath: xác nhận biến đổi phương trình tương đương hợp lệ & bỏ qua dòng gạch xóa', async () => {
    const { verifyQuestionMath } = await mathVerifierPromise;
    const q: ExtractedQuestion = {
      question_id: 'Câu 1',
      question_text: 'Giải phương trình 2x + 4 = 10',
      confidence: 0.96,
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
          raw_text: '2x = 14',
          latex: '2x = 14',
          line_type: 'scratch',
          is_strikethrough: true,
          confidence: 0.9,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: '2x = 6 <=> x = 3 (thỏa mãn)',
          latex: '2x = 6 \\Leftrightarrow x = 3 \\text{ (thỏa mãn)}',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.97,
        },
      ],
    };

    const res = verifyQuestionMath(q);
    assert.equal(res.equations_checked, 3);
    assert.equal(res.valid_transitions, 2);
    assert.equal(res.invalid_transitions, 0);
    assert.equal(res.issues.length, 0);
  });

  it('4. verifyQuestionMath: bắt chính xác lỗi chuyển vế sai dấu đại số & phép tính tiền tệ sai', async () => {
    const { verifyQuestionMath } = await mathVerifierPromise;
    const wrongAlgebra: ExtractedQuestion = {
      question_id: 'Câu 1a',
      question_text: 'Giải phương trình',
      confidence: 0.95,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: '2x + 4 = 10',
          latex: '2x + 4 = 10',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.95,
        },
        {
          line_no: 2,
          page_no: 1,
          raw_text: '2x = 14',
          latex: '2x = 14',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.95,
        },
        {
          line_no: 3,
          page_no: 1,
          raw_text: 'x = 7',
          latex: 'x = 7',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.95,
        },
      ],
    };

    const resAlg = verifyQuestionMath(wrongAlgebra);
    assert.equal(resAlg.equations_checked, 3);
    assert.equal(resAlg.invalid_transitions, 1);
    assert.equal(resAlg.valid_transitions, 1);
    assert.ok(resAlg.issues[0].includes('Dòng 2'));

    const wrongArith: ExtractedQuestion = {
      question_id: 'Câu 2',
      question_text: 'Tính tiền',
      confidence: 0.94,
      lines: [
        {
          line_no: 1,
          page_no: 1,
          raw_text: 'Số tiền mua 2 áo: 250.000 * 2 = 600.000 đ',
          latex: 'Số tiền mua 2 áo: 250.000 \\times 2 = 600.000 đ',
          line_type: 'equation',
          is_strikethrough: false,
          confidence: 0.94,
        },
      ],
    };
    const resArith = verifyQuestionMath(wrongArith);
    assert.equal(resArith.invalid_transitions, 1);
    assert.ok(resArith.issues[0].includes('500000'));
  });

  it('5. computeAttention: xếp đúng thứ tự ưu tiên error trước warn (vượt barem, lệch tiêu chí, needs_review)', async () => {
    const { computeAttention } = await mathVerifierPromise;
    const items = computeAttention({
      ai_total_score: 9.5,
      final_score: 10.5,
      total_points: 10,
      question_results: [
        {
          question_id: 'Câu 1',
          suggested_score: 2.5,
          max_score: 2.0,
          confidence_badge: 'yellow',
          needs_review: true,
          review_reasons: ['Chữ viết dòng cuối hơi mờ'],
          teacher_summary_comment: '',
          criteria_evaluations: [
            {
              criterion_id: 'C1',
              name: 'Bước 1',
              earned_points: 1.5,
              max_points: 2.0,
              status: 'partial',
              feedback: '',
            },
          ],
        },
      ],
    });

    assert.equal(items.length, 4);
    assert.equal(items[0].level, 'error');
    assert.equal(items[0].qid, null);
    assert.equal(items[0].title, 'Tổng điểm vượt barem');
    assert.equal(items[1].level, 'error');
    assert.equal(items[1].qid, 'Câu 1');
    assert.equal(items[2].level, 'warn');
    assert.equal(items[3].level, 'warn');
    assert.equal(items[3].detail, 'Chữ viết dòng cuối hơi mờ');
  });

  it('6. buildSubmissionsWorkbookBase64: xuất file .xlsx chuẩn tiếng Việt và đọc ngược bằng XLSX.read()', async () => {
    const { buildSubmissionsWorkbookBase64 } = await excelExporterPromise;
    const nowIso = '2026-12-03T09:30:00.000Z';
    const submissions: SubmissionRecord[] = [
      {
        submission_id: 'sub_01',
        exam_id: 'TOAN9_01',
        exam_title: 'Kiểm tra 15p Toán 9',
        student_name: 'Nguyễn Văn An',
        status: 'APPROVED',
        ai_total_score: 1.75,
        final_score: 2.0,
        total_points: 2.0,
        needs_teacher_review: false,
        teacher_note: 'Trình bày sạch đẹp',
        page_uris: ['file:///p1.jpg'],
        extracted_questions: [],
        math_verification: {
          equations_checked: 2,
          valid_transitions: 2,
          invalid_transitions: 0,
          issues: [],
          summary: 'OK',
        },
        question_results: [
          {
            question_id: 'Câu 1',
            suggested_score: 2.0,
            max_score: 2.0,
            confidence_badge: 'green',
            needs_review: false,
            review_reasons: [],
            teacher_summary_comment: 'Đúng hoàn toàn',
            criteria_evaluations: [],
          },
        ],
        created_at: nowIso,
        updated_at: nowIso,
      },
      {
        submission_id: 'sub_02',
        exam_id: 'TOAN9_01',
        exam_title: 'Kiểm tra 15p Toán 9',
        student_name: 'Trần Thị Bình',
        status: 'FLAGGED_REVIEW',
        ai_total_score: 1.0,
        final_score: 1.0,
        total_points: 2.0,
        needs_teacher_review: true,
        teacher_note: '',
        page_uris: ['file:///p2.jpg'],
        extracted_questions: [],
        math_verification: {
          equations_checked: 2,
          valid_transitions: 1,
          invalid_transitions: 1,
          issues: ['Sai dấu'],
          summary: 'Sai 1 bước',
        },
        question_results: [
          {
            question_id: 'Câu 1',
            suggested_score: 1.0,
            max_score: 2.0,
            confidence_badge: 'yellow',
            needs_review: true,
            review_reasons: ['Sai kết luận'],
            teacher_summary_comment: 'Thiếu ĐKXĐ',
            criteria_evaluations: [],
          },
        ],
        created_at: nowIso,
        updated_at: nowIso,
      },
    ];

    const b64 = buildSubmissionsWorkbookBase64(submissions, 'Bảng điểm Lớp 9A1');
    assert.ok(b64.length > 100);

    const xlsx = getXlsx();
    const wb = xlsx.read(b64, { type: 'base64' });
    assert.ok(wb.SheetNames.includes('Bảng điểm'));
    assert.ok(wb.SheetNames.includes('Tổng hợp'));

    const rows = xlsx.utils.sheet_to_json<Record<string, unknown>>(wb.Sheets['Bảng điểm']);
    assert.equal(rows.length, 2);
    assert.equal(rows[0]['STT'], 1);
    assert.equal(rows[0]['Họ và tên'], 'Nguyễn Văn An');
    assert.equal(rows[0]['Mã đề'], 'TOAN9_01');
    assert.equal(rows[0]['Điểm AI'], 1.75);
    assert.equal(rows[0]['Điểm chốt'], 2.0);
    assert.equal(rows[0]['Thang điểm'], 2.0);
    assert.equal(rows[0]['Điểm từng câu'], 'Câu 1: 2/2');
    assert.equal(rows[0]['Trạng thái'], 'Đã duyệt');
    assert.equal(rows[0]['Nhận xét'], 'Trình bày sạch đẹp');

    assert.equal(rows[1]['STT'], 2);
    assert.equal(rows[1]['Họ và tên'], 'Trần Thị Bình');
    assert.equal(rows[1]['Trạng thái'], 'Cần kiểm tra');
  });

  it('7. deviceIdentity & localDb: sinh dev_<24-hex> bền vững, seed AUTO + TOAN9_01 và cấm xóa AUTO', async () => {
    const identity = await deviceIdentityPromise;
    const localDb = await localDbPromise;

    const devId1 = await identity.getOrCreateDeviceId();
    const devId2 = await identity.getOrCreateDeviceId();
    assert.equal(devId1, devId2);
    assert.match(devId1, /^dev_[0-9a-f]{24}$/);

    await identity.saveAccessKey('  gv-toan-09 ');
    assert.equal(await identity.getSavedAccessKey(), 'GV-TOAN-09');

    await localDb.initLocalDb();
    const exams = await localDb.listLocalExams();
    assert.ok(exams.some((e) => e.exam_id === 'AUTO'));
    assert.ok(exams.some((e) => e.exam_id === 'TOAN9_01'));
    assert.equal(exams[0].exam_id, 'AUTO');

    const deletedAuto = await localDb.deleteLocalExam('AUTO');
    assert.equal(deletedAuto, false);
    assert.ok(await localDb.getLocalExam('AUTO'));
  });

  it('8. gatewayClient: đính kèm chuẩn Header xác thực và ném GatewayApiError đúng mã E009 / E010 / E007', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveGatewayUrl('https://mock-gateway.edumark.workers.dev');
    await identity.saveAccessKey('GV-VIP-01');
    await identity.saveDirectApiKey('');

    const origFetch = globalThis.fetch;
    const seenHeaders: Array<Record<string, string>> = [];

    try {
      // Test E009 (IP Blocked 403)
      globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
        seenHeaders.push((init?.headers ?? {}) as Record<string, string>);
        return new Response(
          JSON.stringify({
            allowed: false,
            client_ip: '203.113.10.99',
            error_code: 'E009',
            message: 'IP của bạn nằm trong Blacklist.',
          }),
          { status: 403, headers: { 'Content-Type': 'application/json' } }
        );
      }) as typeof fetch;

      await assert.rejects(
        () =>
          gateway.gradeSubmissionSmart([
            { id: 'p1', uri: 'file:///p1.jpg', mimeType: 'image/jpeg', base64: 'YWJj' },
          ]),
        (err: unknown) => {
          if (!(err instanceof gateway.GatewayApiError)) {
            return false;
          }
          assert.equal(err.status, 403);
          assert.equal(err.errorCode, 'E009');
          assert.equal(err.detail.client_ip, '203.113.10.99');
          return true;
        }
      );

      assert.match(seenHeaders[0]['X-Device-Id'], /^dev_[0-9a-f]{24}$/);
      assert.equal(seenHeaders[0]['X-Access-Key'], 'GV-VIP-01');
      assert.ok(seenHeaders[0]['X-Device-Platform']);

      // Test E010 (Device limit / rate limit 429)
      globalThis.fetch = (async () =>
        new Response(
          JSON.stringify({
            error_code: 'E010',
            max_devices: 2,
            active_devices: 2,
            message: 'Mã truy cập đã đủ 2/2 thiết bị.',
          }),
          { status: 403, headers: { 'Content-Type': 'application/json' } }
        )) as typeof fetch;

      await assert.rejects(
        () => gateway.activateDeviceWithKey('GV-VIP-01'),
        (err: unknown) => {
          if (!(err instanceof gateway.GatewayApiError)) {
            return false;
          }
          assert.equal(err.errorCode, 'E010');
          return true;
        }
      );

      // Test E007 (Missing or invalid Admin Token)
      await identity.saveAdminToken('');
      await assert.rejects(
        () => gateway.adminGetOverview(),
        (err: unknown) => {
          if (!(err instanceof gateway.GatewayApiError)) {
            return false;
          }
          assert.equal(err.errorCode, 'E007');
          return true;
        }
      );
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  it('9. gatewayClient: chế độ Direct Personal Gemini Key chạy Swarm 2-Agent + verifyQuestionMath + fitResultToMax độc lập', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveDirectApiKey('AIzaSyMockPersonalKeyForUnitTest');
    const origFetch = globalThis.fetch;
    let geminiCalls = 0;

    try {
      globalThis.fetch = (async () => {
        geminiCalls += 1;
        if (geminiCalls === 1) {
          // Agent 1 OCR mock response
          return new Response(
            JSON.stringify({
              candidates: [
                {
                  content: {
                    parts: [
                      {
                        text: JSON.stringify({
                          detected_student_name: 'Lê Minh Khôi',
                          questions: [
                            {
                              question_id: 'Câu 1',
                              question_text: 'Giải 2x + 4 = 10',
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
                              ],
                            },
                          ],
                        }),
                      },
                    ],
                  },
                },
              ],
              usageMetadata: { totalTokenCount: 450 },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        // Agent 2 Grader mock response (intentionally over-scoring 9/2 to verify fitResultToMax clamp!)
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
                            question_id: 'Câu 1',
                            suggested_score: 9.0,
                            max_score: 10.0,
                            confidence_badge: 'green',
                            needs_review: false,
                            review_reasons: [],
                            teacher_summary_comment: 'Giải đúng hoàn toàn',
                            criteria_evaluations: [
                              {
                                criterion_id: 'C1',
                                name: 'Biến đổi và kết luận',
                                earned_points: 10.0,
                                max_points: 10.0,
                                status: 'passed',
                                feedback: 'Chính xác',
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
            usageMetadata: { totalTokenCount: 350 },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }) as typeof fetch;

      const sub = await gateway.gradeSubmissionSmart(
        [{ id: 'p1', uri: 'file:///p1.jpg', mimeType: 'image/jpeg', base64: 'YWJj' }],
        {
          exam_id: 'TOAN9_01',
          title: 'Kiểm tra 15p Toán 9',
          grade: 9,
          total_points: 2.0,
          questions: [
            {
              question_id: 'Câu 1',
              question_text: 'Giải 2x + 4 = 10',
              max_score: 2.0,
              criteria: [],
            },
          ],
        }
      );

      assert.equal(geminiCalls, 2);
      assert.equal(sub.student_name, 'Lê Minh Khôi');
      assert.equal(sub.math_verification.valid_transitions, 2);
      assert.equal(sub.math_verification.invalid_transitions, 0);
      assert.equal(sub.question_results[0].max_score, 2.0);
      assert.equal(sub.question_results[0].suggested_score, 2.0);
      assert.equal(sub.ai_total_score, 2.0);
      assert.equal(sub.final_score, 2.0);
      assert.equal(sub.telemetry?.total_tokens, 800);
    } finally {
      globalThis.fetch = origFetch;
      await identity.saveDirectApiKey('');
    }
  });

  it('10. config: DEFAULT_GATEWAY_URL rỗng chống subdomain takeover và cấu hình ảnh tối ưu RAM 1280px / 0.75', async () => {
    const config = await configPromise;
    assert.equal(config.DEFAULT_GATEWAY_URL, '');
    assert.equal(config.MAX_IMAGE_DIMENSION, 1280);
    assert.equal(config.IMAGE_JPEG_QUALITY, 0.75);
  });

  it('11. imagePrep & localDb: resolvePageUri rebase container UUID cũ trên iOS, lazy Base64 và xóa file khi xóa bài', async () => {
    const imagePrep = await imagePrepPromise;
    const localDb = await localDbPromise;

    const oldIosPath =
      '/var/mobile/Containers/Data/Application/OLD-UUID/Documents/edumark_pages/p1.jpg';
    const oldIosFileUri =
      'file:///var/mobile/Containers/Data/Application/OLD-UUID/Documents/edumark_pages/p2.jpg';

    assert.equal(imagePrep.resolvePageUri(oldIosPath), 'file:///doc/edumark_pages/p1.jpg');
    assert.equal(imagePrep.resolvePageUri(oldIosFileUri), 'file:///doc/edumark_pages/p2.jpg');
    assert.equal(
      imagePrep.resolvePageUri('edumark_pages/p3.jpg'),
      'file:///doc/edumark_pages/p3.jpg'
    );
    assert.equal(
      imagePrep.resolvePageUri('https://example.com/img.jpg'),
      'https://example.com/img.jpg'
    );

    // Verify recoverPendingCameraPages copies to edumark_pages/<id>.jpg and leaves base64 undefined
    const g = globalThis as Record<string, unknown>;
    g.__mockPendingPickerResult = [
      {
        canceled: false,
        assets: [{ uri: 'file:///cache/cam_1.jpg', width: 1600, height: 2000 }],
      },
    ];
    g.__mockFsDeleted = [];

    try {
      const recovered = await imagePrep.recoverPendingCameraPages();
      assert.equal(recovered.length, 1);
      assert.equal(recovered[0].base64, undefined);
      assert.match(recovered[0].relativePath ?? '', /^edumark_pages\/page_/);
      assert.equal(recovered[0].uri, `file:///doc/${recovered[0].relativePath}`);

      const savedSub = await localDb.saveLocalSubmission({
        submission_id: 'sub_rebase_test',
        exam_id: 'AUTO',
        exam_title: 'Test Rebase',
        student_name: 'Học sinh iOS',
        status: 'GRADED_DRAFT',
        ai_total_score: 8,
        final_score: 8,
        total_points: 10,
        needs_teacher_review: false,
        teacher_note: '',
        page_uris: [oldIosFileUri],
        extracted_questions: [],
        math_verification: {
          equations_checked: 0,
          valid_transitions: 0,
          invalid_transitions: 0,
          issues: [],
          summary: '',
        },
        question_results: [],
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      });

      assert.deepEqual(savedSub.page_uris, ['file:///doc/edumark_pages/p2.jpg']);
      const loaded = await localDb.getLocalSubmission('sub_rebase_test');
      assert.deepEqual(loaded?.page_uris, ['file:///doc/edumark_pages/p2.jpg']);

      const deleted = await localDb.deleteLocalSubmission('sub_rebase_test');
      assert.equal(deleted, true);
      assert.ok((g.__mockFsDeleted as string[]).includes('file:///doc/edumark_pages/p2.jpg'));
    } finally {
      g.__mockPendingPickerResult = [];
    }
  });

  it('12. gatewayClient: chế độ Offline mock_demo chấm bài, chấm lại 1 câu và trích xuất barem với 0 cuộc gọi mạng', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveDirectApiKey('');
    await identity.saveGatewayUrl('');
    await identity.saveDemoMode(true);
    assert.equal(await identity.getSavedDemoMode(), true);

    const origFetch = globalThis.fetch;
    let networkCalls = 0;

    try {
      globalThis.fetch = (async () => {
        networkCalls += 1;
        throw new Error('Không được phép gọi mạng trong chế độ Offline Demo!');
      }) as typeof fetch;

      const sub = await gateway.gradeSubmissionSmart(
        [{ id: 'demo_p1', uri: 'file:///doc/edumark_pages/demo_p1.jpg', relativePath: 'edumark_pages/demo_p1.jpg', mimeType: 'image/jpeg' }],
        null,
        'Phạm Gia Huy'
      );

      assert.equal(networkCalls, 0);
      assert.equal(sub.student_name, 'Phạm Gia Huy');
      assert.equal(sub.telemetry?.model, 'offline-demo-v1');
      assert.equal(sub.question_results.length, 2);
      assert.equal(sub.question_results[0].confidence_badge, 'green');
      assert.equal(sub.question_results[1].confidence_badge, 'yellow');
      assert.equal(sub.needs_teacher_review, true);
      assert.deepEqual(sub.page_uris, ['file:///doc/edumark_pages/demo_p1.jpg']);

      const regraded = await gateway.regradeSingleQuestionSmart({
        question_id: 'Câu 2',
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
            confidence: 0.98,
          },
        ],
      });
      assert.equal(networkCalls, 0);
      assert.equal(regraded.confidence_badge, 'green');
      assert.ok(regraded.suggested_score >= regraded.max_score * 0.85);

      const rubric = await gateway.extractRubricSmart({
        examText: 'Câu 1: Giải phương trình 2x + 4 = 10\nCâu 2: Giải hệ phương trình\nCâu 3: Hình học đường tròn',
        title: 'Đề thi thử Lớp 9',
        grade: 9,
        totalPoints: 10,
      });
      assert.equal(networkCalls, 0);
      assert.equal(rubric.total_points, 10);
      assert.equal(rubric.questions.length, 3);
    } finally {
      globalThis.fetch = origFetch;
      await identity.saveDemoMode(false);
    }
  });

  it('13. gatewayClient: ném GATEWAY_UNCONFIGURED khi chưa cấu hình Gateway URL, Direct Key và tắt Demo Mode', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveDirectApiKey('');
    await identity.saveGatewayUrl('');
    await identity.saveDemoMode(false);

    await assert.rejects(
      () =>
        gateway.gradeSubmissionSmart([
          { id: 'p1', uri: 'file:///p1.jpg', mimeType: 'image/jpeg', base64: 'YWJj' },
        ]),
      (err: unknown) => {
        if (!(err instanceof gateway.GatewayApiError)) {
          return false;
        }
        assert.equal(err.status, 503);
        assert.equal(err.errorCode, 'GATEWAY_UNCONFIGURED');
        return true;
      }
    );

    await assert.rejects(
      () => gateway.extractRubricSmart({ examText: 'Câu 1: Giải phương trình x + 1 = 0' }),
      (err: unknown) => {
        if (!(err instanceof gateway.GatewayApiError)) {
          return false;
        }
        assert.equal(err.errorCode, 'GATEWAY_UNCONFIGURED');
        return true;
      }
    );
  });

  it('14. gatewayClient: callDirectGeminiJson lọc bỏ part { thought: true } của Gemini 3 và hỗ trợ AbortSignal hủy chấm', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveDirectApiKey('AIzaSyMockGemini3ThinkingKey');
    await identity.saveGatewayUrl('');
    await identity.saveDemoMode(false);

    const origFetch = globalThis.fetch;
    let callIdx = 0;

    try {
      globalThis.fetch = (async () => {
        callIdx += 1;
        if (callIdx === 1) {
          return new Response(
            JSON.stringify({
              candidates: [
                {
                  content: {
                    parts: [
                      {
                        thought: true,
                        text: 'Internal reasoning with { broken braces: not valid json',
                      },
                      {
                        text: JSON.stringify({
                          detected_student_name: 'Đỗ Hoàng Nam',
                          questions: [
                            {
                              question_id: 'Câu 1',
                              question_text: '2x = 6',
                              confidence: 0.96,
                              lines: [
                                {
                                  line_no: 1,
                                  page_no: 1,
                                  raw_text: '2x = 6 <=> x = 3',
                                  latex: '2x = 6 \\Leftrightarrow x = 3',
                                  line_type: 'equation',
                                  is_strikethrough: false,
                                  confidence: 0.98,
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
              usageMetadata: { totalTokenCount: 210 },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        return new Response(
          JSON.stringify({
            candidates: [
              {
                content: {
                  parts: [
                    { thought: true, text: 'Let us think step by step {x}' },
                    {
                      text: JSON.stringify({
                        question_results: [
                          {
                            question_id: 'Câu 1',
                            suggested_score: 5,
                            max_score: 5,
                            confidence_badge: 'green',
                            needs_review: false,
                            review_reasons: [],
                            teacher_summary_comment: 'Chính xác',
                            criteria_evaluations: [],
                          },
                        ],
                      }),
                    },
                  ],
                },
              },
            ],
            usageMetadata: { totalTokenCount: 190 },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }) as typeof fetch;

      const sub = await gateway.gradeSubmissionSmart([
        { id: 'p1', uri: 'file:///p1.jpg', mimeType: 'image/jpeg', base64: 'YWJj' },
      ]);
      assert.equal(sub.student_name, 'Đỗ Hoàng Nam');
      assert.equal(sub.ai_total_score, 5);

      const abortCtrl = new AbortController();
      abortCtrl.abort();
      await assert.rejects(
        () =>
          gateway.gradeSubmissionSmart(
            [{ id: 'p1', uri: 'file:///p1.jpg', mimeType: 'image/jpeg', base64: 'YWJj' }],
            null,
            undefined,
            abortCtrl.signal
          ),
        (err: unknown) =>
          err instanceof gateway.GatewayApiError &&
          err.status === 499 &&
          err.errorCode === 'ABORTED'
      );
    } finally {
      globalThis.fetch = origFetch;
      await identity.saveDirectApiKey('');
    }
  });

  it('15. gatewayClient: adminRevokeAllDevices đọc revoked_count, adminClearAuditLogs đọc cleared_count & activateDeviceWithKey chặn lưu key khi allowed=false', async () => {
    const identity = await deviceIdentityPromise;
    const gateway = await gatewayClientPromise;

    await identity.saveGatewayUrl('https://mock-gateway.edumark.workers.dev');
    await identity.saveAdminToken('ADM-SECRET-TOKEN');
    await identity.saveAccessKey('EXISTING-VALID-KEY');

    const origFetch = globalThis.fetch;

    try {
      globalThis.fetch = (async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/v1/admin/devices/revoke-all')) {
          return new Response(JSON.stringify({ ok: true, revoked_count: 7 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/v1/admin/audit-logs')) {
          return new Response(JSON.stringify({ ok: true, cleared_count: 42 }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.endsWith('/v1/access/activate')) {
          return new Response(
            JSON.stringify({
              allowed: false,
              error_code: 'E010',
              message: 'Mã truy cập không tồn tại.',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response('{}', { status: 200 });
      }) as typeof fetch;

      const revoked = await gateway.adminRevokeAllDevices();
      assert.equal(revoked, 7);

      const cleared = await gateway.adminClearAuditLogs();
      assert.equal(cleared, 42);

      await assert.rejects(
        () => gateway.activateDeviceWithKey('BAD-KEY-999'),
        (err: unknown) =>
          err instanceof gateway.GatewayApiError &&
          err.status === 403 &&
          err.errorCode === 'E010'
      );
      assert.equal(await identity.getSavedAccessKey(), 'EXISTING-VALID-KEY');
    } finally {
      globalThis.fetch = origFetch;
      await identity.saveGatewayUrl('');
      await identity.saveAdminToken('');
    }
  });
});
