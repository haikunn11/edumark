import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Image,
  KeyboardAvoidingView,
  Modal,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import {
  getSavedCaptureTipsHidden,
  saveCaptureTipsHidden,
} from '../core/deviceIdentity';
import {
  getLocalExam,
  listLocalExams,
} from '../core/localDb';
import {
  GatewayApiError,
  type CapturedPageDraft,
  type ExamRubric,
  type ExtractedQuestion,
  type GradingTelemetry,
  type MathVerificationSummary,
  type QuestionGradingResult,
  type SubmissionRecord,
} from '../core/types';
import { gradeSubmissionSmart } from '../services/gatewayClient';
import {
  capturePageWithCamera,
  ensurePageBase64,
  pickPagesFromGallery,
  recoverPendingCameraPages,
  rotatePage90Cw,
} from '../services/imagePrep';
import { fitResultToMax } from '../services/mathVerifier';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

const MAX_PAGES = 10;

export interface CaptureScreenProps {
  colors: ThemeColors;
  refreshTick: number;
  onSubmissionCreated: (submission: SubmissionRecord) => void;
  onGatewayError: (err: GatewayApiError) => void;
  onOpenExamCrud: () => void;
  onOpenGuide?: (initialTab?: 'tour' | 'handbook' | 'checklist') => void;
  onLoadSampleSubmission?: () => Promise<void>;
  tipsResetTick?: number;
}

type PreparedGradePage = CapturedPageDraft & {
  base64: string;
  page_no: number;
  mime_type: string;
};

function normalizeGradingPayloadToSubmission(
  raw: unknown,
  exam: ExamRubric | null,
  studentNameHint: string,
  pageUris: string[],
): SubmissionRecord {
  const now = new Date().toISOString();
  const obj = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;

  const extractedQuestions = Array.isArray(obj.extracted_questions)
    ? (obj.extracted_questions as ExtractedQuestion[])
    : [];

  const rawResults = Array.isArray(obj.question_results)
    ? (obj.question_results as QuestionGradingResult[])
    : [];

  const questionResults = rawResults.map((qr) =>
    fitResultToMax(qr, Number(qr.max_score) > 0 ? Number(qr.max_score) : 0),
  );

  const computedSum = Number(
    questionResults
      .reduce((acc, item) => acc + (Number(item.suggested_score) || 0), 0)
      .toFixed(2),
  );
  const computedMax = Number(
    questionResults
      .reduce((acc, item) => acc + (Number(item.max_score) || 0), 0)
      .toFixed(2),
  );

  const totalPoints =
    Number(obj.total_points) > 0
      ? Number(obj.total_points)
      : exam && exam.exam_id !== 'AUTO' && exam.total_points > 0
      ? exam.total_points
      : computedMax > 0
      ? computedMax
      : 10;

  const aiTotalScore =
    typeof obj.ai_total_score === 'number'
      ? Math.min(totalPoints, Math.max(0, Number(obj.ai_total_score.toFixed(2))))
      : Math.min(totalPoints, Math.max(0, computedSum));

  const finalScore =
    typeof obj.final_score === 'number'
      ? Math.min(totalPoints, Math.max(0, Number(obj.final_score.toFixed(2))))
      : aiTotalScore;

  const needsReview =
    Boolean(obj.needs_teacher_review) ||
    questionResults.some((q) => q.needs_review || q.confidence_badge === 'red');

  const detectedName =
    (typeof obj.student_name === 'string' && obj.student_name.trim()) ||
    (typeof obj.detected_student_name === 'string' && obj.detected_student_name.trim()) ||
    studentNameHint.trim() ||
    'Học sinh chưa rõ tên';

  const mathVerification: MathVerificationSummary =
    obj.math_verification && typeof obj.math_verification === 'object'
      ? (obj.math_verification as MathVerificationSummary)
      : {
          equations_checked: 0,
          valid_transitions: 0,
          invalid_transitions: 0,
          issues: [],
          summary: 'Đã kiểm tra biểu thức toán học.',
        };

  const telemetry =
    obj.telemetry && typeof obj.telemetry === 'object'
      ? (obj.telemetry as GradingTelemetry)
      : undefined;

  const existingId =
    typeof obj.submission_id === 'string' && obj.submission_id.trim()
      ? obj.submission_id.trim()
      : `sub_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

  return {
    submission_id: existingId,
    exam_id: exam?.exam_id || 'AUTO',
    exam_title: exam?.title || 'Chấm tự động đa câu (Auto-Rubric)',
    student_name: detectedName,
    status: needsReview ? 'FLAGGED_REVIEW' : 'GRADED_DRAFT',
    ai_total_score: aiTotalScore,
    final_score: finalScore,
    total_points: totalPoints,
    needs_teacher_review: needsReview,
    teacher_note: typeof obj.teacher_note === 'string' ? obj.teacher_note : '',
    page_uris: pageUris,
    extracted_questions: extractedQuestions,
    math_verification: mathVerification,
    question_results: questionResults,
    telemetry,
    created_at: typeof obj.created_at === 'string' ? obj.created_at : now,
    updated_at: now,
  };
}

export const CaptureScreen: React.FC<CaptureScreenProps> = ({
  colors,
  refreshTick,
  onSubmissionCreated,
  onGatewayError,
  onOpenExamCrud,
  onOpenGuide,
  onLoadSampleSubmission,
  tipsResetTick = 0,
}) => {
  const insets = useSafeAreaInsets();
  const abortControllerRef = useRef<AbortController | null>(null);

  const [exams, setExams] = useState<ExamRubric[]>([]);
  const [selectedExamId, setSelectedExamId] = useState<string>('AUTO');
  const [examPickerVisible, setExamPickerVisible] = useState<boolean>(false);
  const [studentName, setStudentName] = useState<string>('');
  const [pages, setPages] = useState<CapturedPageDraft[]>([]);
  const [busyPageId, setBusyPageId] = useState<string>('');
  const [grading, setGrading] = useState<boolean>(false);
  const [gradingStepText, setGradingStepText] = useState<string>('');
  const [cancelNotice, setCancelNotice] = useState<string>('');
  const [previewUri, setPreviewUri] = useState<string | null>(null);
  const [tipsHidden, setTipsHidden] = useState<boolean>(false);
  const [loadingSample, setLoadingSample] = useState<boolean>(false);

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const hidden = await getSavedCaptureTipsHidden();
        if (mounted) {
          setTipsHidden(Boolean(hidden));
        }
      } catch {
        if (mounted) {
          setTipsHidden(false);
        }
      }
    })();
    return () => {
      mounted = false;
    };
  }, [tipsResetTick]);

  const handleHideTips = async () => {
    setTipsHidden(true);
    try {
      await saveCaptureTipsHidden(true);
    } catch {
      // Ignore storage error
    }
  };

  const handleLoadSamplePress = async () => {
    if (!onLoadSampleSubmission || loadingSample || grading) return;
    setLoadingSample(true);
    try {
      await onLoadSampleSubmission();
    } finally {
      setLoadingSample(false);
    }
  };

  // Recover pending camera photo if Samsung OneUI / Android killed MainActivity during capture
  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const recovered = await recoverPendingCameraPages();
        if (mounted && Array.isArray(recovered) && recovered.length > 0) {
          setPages((prev) => {
            const seenUris = new Set(prev.map((p) => p.uri));
            const fresh = recovered.filter((p) => p && p.uri && !seenUris.has(p.uri));
            if (fresh.length === 0) return prev;
            return [...prev, ...fresh].slice(0, MAX_PAGES);
          });
        }
      } catch {
        // Ignore recovery error
      }
    })();
    return () => {
      mounted = false;
      abortControllerRef.current?.abort();
    };
  }, []);

  const loadExams = useCallback(async () => {
    try {
      const list = await listLocalExams();
      const safeList = Array.isArray(list) ? list : [];
      setExams(safeList);
      if (safeList.length > 0 && !safeList.some((e) => e.exam_id === selectedExamId)) {
        setSelectedExamId(safeList[0].exam_id);
      }
    } catch {
      // Fallback AUTO option rendered in UI
    }
  }, [selectedExamId]);

  useEffect(() => {
    loadExams();
  }, [loadExams, refreshTick]);

  const currentExam =
    exams.find((e) => e.exam_id === selectedExamId) || {
      exam_id: 'AUTO',
      title: 'Tự động nhận diện đề & thang điểm (AUTO)',
      grade: 9,
      total_points: 10,
      questions: [],
    };

  const handleCaptureCamera = async () => {
    if (pages.length >= MAX_PAGES) {
      Alert.alert('Giới hạn trang', `Mỗi bài làm tối đa ${MAX_PAGES} trang ảnh.`);
      return;
    }
    try {
      const captured = await capturePageWithCamera();
      if (captured) {
        setPages((prev) => [...prev, captured].slice(0, MAX_PAGES));
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể mở Camera trên thiết bị.';
      Alert.alert('Lỗi Camera', msg);
    }
  };

  const handlePickGallery = async () => {
    const remaining = MAX_PAGES - pages.length;
    if (remaining <= 0) {
      Alert.alert('Giới hạn trang', `Bạn đã chọn đủ tối đa ${MAX_PAGES} trang ảnh.`);
      return;
    }
    try {
      const picked = await pickPagesFromGallery(remaining);
      if (Array.isArray(picked) && picked.length > 0) {
        setPages((prev) => {
          const merged = [...prev, ...picked];
          if (merged.length > MAX_PAGES) {
            Alert.alert(
              'Đã cắt bớt trang',
              `Hệ thống giữ lại ${MAX_PAGES} trang đầu tiên cho 1 bài chấm.`,
            );
          }
          return merged.slice(0, MAX_PAGES);
        });
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể mở Thư viện ảnh.';
      Alert.alert('Lỗi Thư viện ảnh', msg);
    }
  };

  const handleRotatePage = async (target: CapturedPageDraft) => {
    if (busyPageId || grading) return;
    setBusyPageId(target.id);
    try {
      const rotated = await rotatePage90Cw(target);
      setPages((prev) => prev.map((p) => (p.id === target.id ? rotated : p)));
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể xoay ảnh.';
      Alert.alert('Lỗi xử lý ảnh', msg);
    } finally {
      setBusyPageId('');
    }
  };

  const handleRemovePage = (pageId: string) => {
    setPages((prev) => prev.filter((p) => p.id !== pageId));
  };

  const handleClearAllPages = () => {
    if (pages.length === 0) return;
    Alert.alert('Xóa toàn bộ trang?', 'Bạn muốn xóa hết các trang ảnh đang chọn?', [
      { text: 'Hủy', style: 'cancel' },
      {
        text: 'Xóa hết',
        style: 'destructive',
        onPress: () => setPages([]),
      },
    ]);
  };

  const handleCancelGrading = () => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    setGrading(false);
    setGradingStepText('');
    setCancelNotice('Đã hủy lượt chấm bài. Ảnh bài làm vẫn được giữ nguyên để chấm lại.');
  };

  const handleGradeNow = async () => {
    if (pages.length === 0) {
      Alert.alert('Chưa có ảnh bài làm', 'Vui lòng chụp hoặc chọn ít nhất 1 trang ảnh bài thi.');
      return;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;

    setCancelNotice('');
    setGrading(true);
    setGradingStepText(`Đang nén & chuẩn hóa ${pages.length} trang ảnh...`);
    try {
      const preparedPages: PreparedGradePage[] = [];
      for (let i = 0; i < pages.length; i += 1) {
        if (controller.signal.aborted) {
          return;
        }
        const p = pages[i];
        const ensured: unknown = await ensurePageBase64(p);
        const base64Str =
          typeof ensured === 'string'
            ? ensured
            : (ensured as { base64?: string } | null)?.base64 ?? p.base64 ?? '';
        const updatedUri =
          typeof ensured === 'object' &&
          ensured !== null &&
          typeof (ensured as { uri?: string }).uri === 'string'
            ? (ensured as { uri: string }).uri
            : p.uri;

        if (!base64Str) {
          throw new Error(`Không đọc được dữ liệu ảnh ở trang ${i + 1}.`);
        }

        preparedPages.push({
          ...p,
          uri: updatedUri,
          base64: base64Str,
          page_no: i + 1,
          mime_type: p.mimeType || 'image/jpeg',
        });
      }

      if (controller.signal.aborted) {
        return;
      }

      let fullExam: ExamRubric | null = null;
      if (selectedExamId && selectedExamId !== 'AUTO') {
        const loaded = await getLocalExam(selectedExamId);
        fullExam = loaded || currentExam;
      }

      setGradingStepText('Swarm 2-Agent: Đang đọc chữ viết tay & kiểm toán Toán học...');

      // gradeSubmissionSmart already validates, clamps, and writes the record to SQLite once.
      const savedRecord = await gradeSubmissionSmart(
        preparedPages,
        fullExam,
        studentName.trim(),
        controller.signal,
      );

      if (controller.signal.aborted) {
        return;
      }

      const record =
        savedRecord && typeof savedRecord.submission_id === 'string'
          ? savedRecord
          : normalizeGradingPayloadToSubmission(
              savedRecord,
              fullExam || currentExam,
              studentName,
              preparedPages.map((p) => p.uri),
            );

      // Reset khay cho học sinh tiếp theo
      setPages([]);
      setStudentName('');
      onSubmissionCreated(record);
    } catch (err: unknown) {
      if (
        controller.signal.aborted ||
        (err instanceof GatewayApiError && err.errorCode === 'ABORTED') ||
        (err instanceof Error && err.name === 'AbortError')
      ) {
        setCancelNotice('Đã hủy lượt chấm bài. Ảnh bài làm vẫn được giữ nguyên để chấm lại.');
        return;
      }

      if (
        err instanceof GatewayApiError &&
        (err.errorCode === 'GATEWAY_UNCONFIGURED' ||
          err.errorCode === 'E009' ||
          err.errorCode === 'E010' ||
          err.errorCode === 'E008')
      ) {
        onGatewayError(err);
      } else {
        const msg =
          err instanceof Error
            ? err.message
            : 'Có lỗi xảy ra trong quá trình chấm bài AI. Vui lòng thử lại.';
        Alert.alert('Không thể chấm bài', msg);
      }
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
      setGrading(false);
      setGradingStepText('');
    }
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
    <ScrollView
      style={styles.container}
      contentContainerStyle={styles.content}
      keyboardShouldPersistTaps="handled"
      showsVerticalScrollIndicator={false}
    >
      {/* Floating Quick-Start & Photo Tips Card */}
      {pages.length === 0 && !tipsHidden ? (
        <View
          style={[
            styles.tipsCard,
            {
              backgroundColor: colors.card,
              borderColor: colors.primary,
            },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.tipsHeaderRow}>
            <Text style={[styles.tipsTitle, { color: colors.text }]} numberOfLines={1}>
              💡 Khởi động nhanh & Mẹo chụp chuẩn
            </Text>
            <TouchableOpacity
              activeOpacity={0.75}
              onPress={handleHideTips}
              accessibilityLabel="Ẩn thẻ mẹo chụp"
              style={[styles.hideTipsBtn, { backgroundColor: colors.cardSoft }]}
            >
              <Text style={[styles.hideTipsBtnText, { color: colors.textSecondary }]}>
                Ẩn
              </Text>
            </TouchableOpacity>
          </View>

          <View style={styles.tipsBulletsCol}>
            <View style={[styles.tipChipRow, { backgroundColor: colors.cardSoft }]}>
              <Text style={[styles.tipChipText, { color: colors.text }]}>
                📐 Đặt thẳng góc, đủ sáng, không che mép chữ
              </Text>
            </View>
            <View style={[styles.tipChipRow, { backgroundColor: colors.cardSoft }]}>
              <Text style={[styles.tipChipText, { color: colors.text }]}>
                ✏️ Chỗ học sinh gạch ngang rõ AI sẽ tự bỏ qua
              </Text>
            </View>
            <View style={[styles.tipChipRow, { backgroundColor: colors.cardSoft }]}>
              <Text style={[styles.tipChipText, { color: colors.text }]}>
                📑 Bài nhiều tờ chụp nối tiếp theo thứ tự Tr.1 → Tr.N
              </Text>
            </View>
          </View>

          <View style={styles.tipsQuickActionsRow}>
            <TouchableOpacity
              activeOpacity={0.82}
              onPress={() => onOpenGuide?.('tour')}
              style={[
                styles.tipsGuideBtn,
                {
                  backgroundColor: colors.primarySoft,
                  borderColor: colors.primary,
                },
              ]}
            >
              <Text
                style={[styles.tipsGuideBtnText, { color: colors.primary }]}
                numberOfLines={1}
              >
                📖 Hướng dẫn 5 bước
              </Text>
            </TouchableOpacity>

            <TouchableOpacity
              activeOpacity={0.85}
              disabled={loadingSample || grading}
              onPress={handleLoadSamplePress}
              style={[
                styles.tipsSampleBtn,
                { backgroundColor: colors.accent },
              ]}
            >
              {loadingSample ? (
                <ActivityIndicator size="small" color="#3A2600" />
              ) : (
                <Text style={styles.tipsSampleBtnText} numberOfLines={1}>
                  🧪 Xem bài chấm mẫu
                </Text>
              )}
            </TouchableOpacity>
          </View>
        </View>
      ) : null}

      {/* Card 1: Chọn Đề / Barem & Tên Học Sinh */}
      <View
        style={[
          styles.card,
          { backgroundColor: colors.card },
          getFloatingCardShadow(colors.mode),
        ]}
      >
        <View style={styles.sectionHeaderRow}>
          <Text style={[styles.sectionTitle, { color: colors.text }]}>
            1. Cấu hình Đề thi & Học sinh
          </Text>
          <TouchableOpacity
            onPress={onOpenExamCrud}
            style={[styles.linkPill, { backgroundColor: colors.primarySoft }]}
          >
            <Text style={[styles.linkPillText, { color: colors.primary }]}>
              + Tạo Barem mới
            </Text>
          </TouchableOpacity>
        </View>

        <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
          Đề thi / Barem chấm điểm
        </Text>
        <TouchableOpacity
          activeOpacity={0.8}
          onPress={() => setExamPickerVisible(true)}
          style={[
            styles.selectorBox,
            {
              backgroundColor: colors.inputBg,
              borderColor: colors.borderStrong,
            },
          ]}
        >
          <View style={styles.selectorTextCol}>
            <Text style={[styles.selectorTitle, { color: colors.text }]} numberOfLines={1}>
              {currentExam.title}
            </Text>
            <Text style={[styles.selectorMeta, { color: colors.textMuted }]}>
              Mã: {currentExam.exam_id} • Khối {currentExam.grade} • Thang {currentExam.total_points}đ
              {currentExam.questions.length > 0
                ? ` • ${currentExam.questions.length} câu`
                : ' • AI tự chia câu'}
            </Text>
          </View>
          <Text style={[styles.selectorArrow, { color: colors.primary }]}>Đổi ▾</Text>
        </TouchableOpacity>

        <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 12 }]}>
          Họ tên học sinh (để trống AI tự đọc trên đầu trang giấy)
        </Text>
        <TextInput
          value={studentName}
          onChangeText={setStudentName}
          placeholder="VD: Nguyễn Minh Khôi — Lớp 9A1"
          placeholderTextColor={colors.textMuted}
          style={[
            styles.input,
            {
              backgroundColor: colors.inputBg,
              color: colors.text,
              borderColor: colors.border,
            },
          ]}
        />
      </View>

      {/* Card 2: Nút Chụp & Chọn Ảnh Liên Tiếp */}
      <View
        style={[
          styles.card,
          { backgroundColor: colors.card },
          getFloatingCardShadow(colors.mode),
        ]}
      >
        <View style={styles.sectionHeaderRow}>
          <Text style={[styles.sectionTitle, { color: colors.text }]}>
            2. Ảnh bài làm tự luận ({pages.length}/{MAX_PAGES} trang)
          </Text>
          {pages.length > 0 ? (
            <TouchableOpacity onPress={handleClearAllPages}>
              <Text style={[styles.clearText, { color: colors.rose }]}>Xóa hết</Text>
            </TouchableOpacity>
          ) : null}
        </View>

        <View style={styles.captureButtonsRow}>
          <TouchableOpacity
            activeOpacity={0.85}
            disabled={grading}
            onPress={handleCaptureCamera}
            style={[
              styles.bigActionBtn,
              {
                backgroundColor: colors.primary,
                opacity: grading ? 0.6 : 1,
              },
            ]}
          >
            <Text style={styles.bigActionIcon}>📸</Text>
            <Text style={styles.bigActionTitle}>Chụp bài ngay</Text>
            <Text style={styles.bigActionSub}>Chụp nối tiếp từng tờ</Text>
          </TouchableOpacity>

          <TouchableOpacity
            activeOpacity={0.85}
            disabled={grading}
            onPress={handlePickGallery}
            style={[
              styles.bigActionBtn,
              {
                backgroundColor: colors.cardSoft,
                borderWidth: 1.5,
                borderColor: colors.primary,
                opacity: grading ? 0.6 : 1,
              },
            ]}
          >
            <Text style={styles.bigActionIcon}>🖼️</Text>
            <Text style={[styles.bigActionTitle, { color: colors.text }]}>
              Chọn nhiều ảnh
            </Text>
            <Text style={[styles.bigActionSub, { color: colors.textSecondary }]}>
              Từ máy (1–10 trang)
            </Text>
          </TouchableOpacity>
        </View>

        {/* Khay ảnh thu nhỏ */}
        {pages.length === 0 ? (
          <View
            style={[
              styles.emptyTray,
              { backgroundColor: colors.cardSoft, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.emptyTrayText, { color: colors.textSecondary }]}>
              Chưa có trang bài làm nào. Hãy bấm Chụp bài ngay hoặc Chọn nhiều ảnh rõ nét từ trên xuống.
            </Text>
            {tipsHidden && onLoadSampleSubmission ? (
              <TouchableOpacity
                activeOpacity={0.78}
                disabled={loadingSample || grading}
                onPress={handleLoadSamplePress}
                style={styles.emptyTrayInlineSampleBtn}
              >
                <Text style={[styles.emptyTrayInlineSampleText, { color: colors.primary }]}>
                  {loadingSample
                    ? 'Đang nạp bài mẫu đã chấm...'
                    : 'Chưa có bài giấy trên tay? Bấm xem thử Bài mẫu đã chấm →'}
                </Text>
              </TouchableOpacity>
            ) : null}
          </View>
        ) : (
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.trayScroll}
          >
            {pages.map((page, idx) => {
              const isRotating = busyPageId === page.id;
              return (
                <View
                  key={page.id}
                  style={[
                    styles.thumbCard,
                    {
                      backgroundColor: colors.cardSoft,
                      borderColor: colors.border,
                    },
                  ]}
                >
                  <TouchableOpacity
                    activeOpacity={0.85}
                    onPress={() => setPreviewUri(page.uri)}
                    style={styles.thumbImageWrap}
                  >
                    <Image
                      source={{ uri: page.uri }}
                      style={styles.thumbImage}
                      resizeMode="cover"
                    />
                    <View style={styles.pageOrderBadge}>
                      <Text style={styles.pageOrderText}>Tr. {idx + 1}</Text>
                    </View>
                    {isRotating ? (
                      <View style={styles.thumbBusyOverlay}>
                        <ActivityIndicator size="small" color="#FFFFFF" />
                      </View>
                    ) : null}
                  </TouchableOpacity>

                  <View style={styles.thumbControls}>
                    <TouchableOpacity
                      disabled={isRotating || grading}
                      onPress={() => handleRotatePage(page)}
                      style={[styles.thumbBtn, { backgroundColor: colors.primarySoft }]}
                    >
                      <Text style={[styles.thumbBtnText, { color: colors.primary }]}>
                        ↻ Xoay 90°
                      </Text>
                    </TouchableOpacity>

                    <TouchableOpacity
                      disabled={grading}
                      onPress={() => handleRemovePage(page.id)}
                      style={[styles.thumbDeleteBtn, { backgroundColor: colors.roseSoft }]}
                    >
                      <Text style={[styles.thumbDeleteText, { color: colors.rose }]}>✕</Text>
                    </TouchableOpacity>
                  </View>
                </View>
              );
            })}
          </ScrollView>
        )}
      </View>

      {/* Card 3: Nút Chấm Bài AI + Trạng thái Swarm */}
      <View
        style={[
          styles.card,
          { backgroundColor: colors.card },
          getFloatingCardShadow(colors.mode),
        ]}
      >
        <TouchableOpacity
          activeOpacity={0.86}
          disabled={grading || pages.length === 0}
          onPress={handleGradeNow}
          style={[
            styles.gradeBtn,
            {
              backgroundColor: pages.length === 0 ? colors.borderStrong : colors.accent,
              opacity: grading ? 0.9 : 1,
            },
          ]}
        >
          {grading ? (
            <View style={styles.gradingRow}>
              <ActivityIndicator size="small" color="#3A2600" />
              <Text style={styles.gradeBtnText}>Đang chấm bài AI...</Text>
            </View>
          ) : (
            <Text style={styles.gradeBtnText}>
              ✨ Chấm Bài AI ({pages.length} trang)
            </Text>
          )}
        </TouchableOpacity>

        {grading && gradingStepText ? (
          <View style={[styles.progressBanner, { backgroundColor: colors.primarySoft }]}>
            <ActivityIndicator size="small" color={colors.primary} />
            <Text style={[styles.progressText, { color: colors.primary }]}>
              {gradingStepText}
            </Text>
            <TouchableOpacity
              activeOpacity={0.8}
              onPress={handleCancelGrading}
              style={[styles.cancelGradeBtn, { backgroundColor: colors.rose }]}
            >
              <Text style={styles.cancelGradeBtnText}>Hủy chấm</Text>
            </TouchableOpacity>
          </View>
        ) : cancelNotice ? (
          <View style={[styles.progressBanner, { backgroundColor: colors.accentSoft }]}>
            <Text
              style={[
                styles.progressText,
                { color: colors.mode === 'dark' ? colors.accent : colors.accentInk },
              ]}
            >
              ℹ️ {cancelNotice}
            </Text>
          </View>
        ) : (
          <Text style={[styles.gradeFootnote, { color: colors.textMuted }]}>
            Quy trình chuẩn 3 lớp: Agent 1 đọc trung thực chữ viết tay (phát hiện chữ gạch xóa) → Kiểm toán biểu thức đại số → Agent 2 chấm từng ý & kẹp trần điểm Barem.
          </Text>
        )}
      </View>

      {/* Modal chọn Đề thi / Barem */}
      <Modal
        visible={examPickerVisible}
        transparent
        animationType="slide"
        onRequestClose={() => setExamPickerVisible(false)}
      >
        <View style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}>
          <View
            style={[
              styles.modalSheet,
              { backgroundColor: colors.card },
              getFloatingCardShadow(colors.mode),
            ]}
          >
            <View style={styles.modalHeader}>
              <Text style={[styles.modalTitle, { color: colors.text }]}>
                Chọn Đề thi / Barem chấm
              </Text>
              <TouchableOpacity onPress={() => setExamPickerVisible(false)}>
                <Text style={[styles.modalClose, { color: colors.textSecondary }]}>Đóng</Text>
              </TouchableOpacity>
            </View>

            <ScrollView style={styles.examListScroll}>
              {(exams.length > 0 ? exams : [currentExam]).map((ex) => {
                const active = ex.exam_id === selectedExamId;
                return (
                  <TouchableOpacity
                    key={ex.exam_id}
                    onPress={() => {
                      setSelectedExamId(ex.exam_id);
                      setExamPickerVisible(false);
                    }}
                    style={[
                      styles.examOption,
                      {
                        backgroundColor: active ? colors.primarySoft : colors.cardSoft,
                        borderColor: active ? colors.primary : colors.border,
                      },
                    ]}
                  >
                    <View style={styles.examOptionBody}>
                      <Text
                        style={[
                          styles.examOptionTitle,
                          { color: active ? colors.primary : colors.text },
                        ]}
                      >
                        {ex.title}
                      </Text>
                      <Text style={[styles.examOptionMeta, { color: colors.textSecondary }]}>
                        Mã: {ex.exam_id} • Khối {ex.grade} • {ex.total_points} điểm
                        {ex.questions?.length ? ` • ${ex.questions.length} câu` : ''}
                      </Text>
                    </View>
                    {active ? (
                      <Text style={[styles.examCheck, { color: colors.primary }]}>✓</Text>
                    ) : null}
                  </TouchableOpacity>
                );
              })}
            </ScrollView>
          </View>
        </View>
      </Modal>

      {/* Modal xem trước ảnh vừa chụp (Safe Area cho iPhone Dynamic Island & Camera Cutout) */}
      <Modal
        visible={Boolean(previewUri)}
        transparent
        statusBarTranslucent
        animationType="fade"
        onRequestClose={() => setPreviewUri(null)}
      >
        <View
          style={[
            styles.previewBackdrop,
            {
              paddingTop: Math.max(insets.top, 16),
              paddingBottom: Math.max(insets.bottom, 12),
            },
          ]}
        >
          <View style={styles.previewHeaderRow}>
            <Text style={styles.previewTitleText}>Xem chi tiết trang bài làm</Text>
            <TouchableOpacity
              onPress={() => setPreviewUri(null)}
              style={styles.previewCloseBtn}
            >
              <Text style={styles.previewCloseText}>✕ Đóng</Text>
            </TouchableOpacity>
          </View>
          {previewUri ? (
            <Image
              source={{ uri: previewUri }}
              style={styles.previewFullImage}
              resizeMode="contain"
            />
          ) : null}
        </View>
      </Modal>
    </ScrollView>
    </KeyboardAvoidingView>
  );
};

const styles = StyleSheet.create({
  container: {
    flex: 1,
  },
  content: {
    paddingHorizontal: 12,
    paddingBottom: 28,
    gap: 12,
  },
  card: {
    borderRadius: 20,
    padding: 15,
  },
  tipsCard: {
    borderRadius: 20,
    padding: 13,
    borderWidth: 1,
  },
  tipsHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
    marginBottom: 9,
  },
  tipsTitle: {
    flex: 1,
    fontSize: 14,
    fontWeight: '800',
  },
  hideTipsBtn: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 999,
  },
  hideTipsBtnText: {
    fontSize: 11,
    fontWeight: '700',
  },
  tipsBulletsCol: {
    gap: 5,
    marginBottom: 10,
  },
  tipChipRow: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 10,
  },
  tipChipText: {
    fontSize: 12,
    fontWeight: '600',
    lineHeight: 17,
  },
  tipsQuickActionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  tipsGuideBtn: {
    flex: 1,
    height: 38,
    borderRadius: 11,
    borderWidth: 1,
    paddingHorizontal: 8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  tipsGuideBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  tipsSampleBtn: {
    flex: 1,
    height: 38,
    borderRadius: 11,
    paddingHorizontal: 8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  tipsSampleBtnText: {
    color: '#3A2600',
    fontSize: 12,
    fontWeight: '900',
  },
  sectionHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 10,
  },
  sectionTitle: {
    fontSize: 15,
    fontWeight: '800',
  },
  linkPill: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 999,
  },
  linkPillText: {
    fontSize: 12,
    fontWeight: '700',
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 6,
  },
  selectorBox: {
    borderRadius: 13,
    borderWidth: 1,
    paddingHorizontal: 12,
    paddingVertical: 10,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  selectorTextCol: {
    flex: 1,
  },
  selectorTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
  selectorMeta: {
    fontSize: 11,
    marginTop: 2,
  },
  selectorArrow: {
    fontSize: 13,
    fontWeight: '800',
  },
  input: {
    height: 44,
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 12,
    fontSize: 14,
  },
  clearText: {
    fontSize: 12,
    fontWeight: '700',
  },
  captureButtonsRow: {
    flexDirection: 'row',
    gap: 10,
    marginBottom: 12,
  },
  bigActionBtn: {
    flex: 1,
    borderRadius: 16,
    paddingVertical: 15,
    paddingHorizontal: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  bigActionIcon: {
    fontSize: 26,
    marginBottom: 4,
  },
  bigActionTitle: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '800',
  },
  bigActionSub: {
    color: 'rgba(255, 255, 255, 0.86)',
    fontSize: 11,
    marginTop: 2,
    fontWeight: '600',
  },
  emptyTray: {
    borderRadius: 14,
    borderWidth: 1,
    borderStyle: 'dashed',
    padding: 16,
    alignItems: 'center',
  },
  emptyTrayText: {
    fontSize: 12,
    lineHeight: 18,
    textAlign: 'center',
  },
  emptyTrayInlineSampleBtn: {
    marginTop: 9,
    paddingVertical: 4,
    paddingHorizontal: 8,
  },
  emptyTrayInlineSampleText: {
    fontSize: 12,
    fontWeight: '800',
    textAlign: 'center',
  },
  trayScroll: {
    gap: 10,
    paddingVertical: 2,
  },
  thumbCard: {
    width: 126,
    borderRadius: 14,
    borderWidth: 1,
    padding: 6,
  },
  thumbImageWrap: {
    width: '100%',
    height: 142,
    borderRadius: 10,
    overflow: 'hidden',
    position: 'relative',
  },
  thumbImage: {
    width: '100%',
    height: '100%',
  },
  pageOrderBadge: {
    position: 'absolute',
    top: 6,
    left: 6,
    backgroundColor: 'rgba(15, 23, 42, 0.78)',
    paddingHorizontal: 7,
    paddingVertical: 3,
    borderRadius: 8,
  },
  pageOrderText: {
    color: '#FFFFFF',
    fontSize: 10,
    fontWeight: '800',
  },
  thumbBusyOverlay: {
    position: 'absolute',
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
    backgroundColor: 'rgba(15, 23, 42, 0.45)',
    alignItems: 'center',
    justifyContent: 'center',
  },
  thumbControls: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    marginTop: 6,
  },
  thumbBtn: {
    flex: 1,
    paddingVertical: 6,
    borderRadius: 8,
    alignItems: 'center',
  },
  thumbBtnText: {
    fontSize: 11,
    fontWeight: '700',
  },
  thumbDeleteBtn: {
    width: 28,
    paddingVertical: 6,
    borderRadius: 8,
    alignItems: 'center',
  },
  thumbDeleteText: {
    fontSize: 11,
    fontWeight: '800',
  },
  gradeBtn: {
    height: 52,
    borderRadius: 15,
    alignItems: 'center',
    justifyContent: 'center',
  },
  gradingRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
  },
  gradeBtnText: {
    color: '#3A2600',
    fontSize: 16,
    fontWeight: '900',
  },
  progressBanner: {
    marginTop: 10,
    borderRadius: 12,
    padding: 10,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  progressText: {
    flex: 1,
    fontSize: 12,
    fontWeight: '700',
  },
  cancelGradeBtn: {
    paddingHorizontal: 11,
    paddingVertical: 6,
    borderRadius: 9,
  },
  cancelGradeBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  gradeFootnote: {
    fontSize: 11,
    lineHeight: 16,
    marginTop: 10,
  },
  modalBackdrop: {
    flex: 1,
    justifyContent: 'flex-end',
  },
  modalSheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    padding: 18,
    maxHeight: '75%',
  },
  modalHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 12,
  },
  modalTitle: {
    fontSize: 16,
    fontWeight: '800',
  },
  modalClose: {
    fontSize: 14,
    fontWeight: '700',
  },
  examListScroll: {
    marginBottom: 8,
  },
  examOption: {
    borderWidth: 1,
    borderRadius: 14,
    padding: 12,
    marginBottom: 8,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  examOptionBody: {
    flex: 1,
  },
  examOptionTitle: {
    fontSize: 14,
    fontWeight: '700',
  },
  examOptionMeta: {
    fontSize: 12,
    marginTop: 3,
  },
  examCheck: {
    fontSize: 16,
    fontWeight: '900',
  },
  previewBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(2, 6, 23, 0.96)',
  },
  previewHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingBottom: 10,
  },
  previewTitleText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '700',
  },
  previewCloseBtn: {
    backgroundColor: 'rgba(225, 29, 72, 0.88)',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
  },
  previewCloseText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  previewFullImage: {
    flex: 1,
    width: '100%',
  },
});
