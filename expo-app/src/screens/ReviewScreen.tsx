import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  Image,
  Keyboard,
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
  getLocalExam,
  getLocalSubmission,
  listLocalSubmissions,
  saveLocalSubmission,
} from '../core/localDb';
import {
  GatewayApiError,
  type AttentionItem,
  type ExamRubric,
  type ExtractedLine,
  type ExtractedQuestion,
  type SubmissionRecord,
} from '../core/types';
import { regradeSingleQuestionSmart } from '../services/gatewayClient';
import {
  computeAttention,
  fitResultToMax,
  verifyQuestionsMathAggregate,
} from '../services/mathVerifier';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export interface ReviewScreenProps {
  colors: ThemeColors;
  activeSubmissionId: string | null;
  refreshTick: number;
  onSelectSubmissionId: (submissionId: string) => void;
  onSubmissionUpdated: (submission: SubmissionRecord) => void;
  onGatewayError: (err: GatewayApiError) => void;
  onGoToCapture: () => void;
  onGoToCrud: () => void;
}

const LINE_TYPE_LABELS: Record<ExtractedLine['line_type'], string> = {
  equation: 'Phương trình',
  condition: 'ĐKXĐ / Giả thiết',
  conclusion: 'Kết luận',
  text: 'Lời dẫn',
  scratch: 'Nháp',
  unknown: 'Dòng viết',
};

export const ReviewScreen: React.FC<ReviewScreenProps> = ({
  colors,
  activeSubmissionId,
  refreshTick,
  onSelectSubmissionId,
  onSubmissionUpdated,
  onGatewayError,
  onGoToCapture,
  onGoToCrud,
}) => {
  const insets = useSafeAreaInsets();
  const [submission, setSubmission] = useState<SubmissionRecord | null>(null);
  const [recentList, setRecentList] = useState<SubmissionRecord[]>([]);
  const [examRubric, setExamRubric] = useState<ExamRubric | null>(null);
  const [loading, setLoading] = useState<boolean>(false);

  // Editable summary fields
  const [studentNameDraft, setStudentNameDraft] = useState<string>('');
  const [finalScoreDraft, setFinalScoreDraft] = useState<string>('0');
  const [teacherNoteDraft, setTeacherNoteDraft] = useState<string>('');

  // Image modal zoom
  const [zoomPageIndex, setZoomPageIndex] = useState<number | null>(null);

  // OCR inline editing & single-question regrade
  const [editingQuestionId, setEditingQuestionId] = useState<string | null>(null);
  const [draftLines, setDraftLines] = useState<ExtractedLine[]>([]);
  const [regradingQuestionId, setRegradingQuestionId] = useState<string | null>(null);
  const [highlightedQuestionId, setHighlightedQuestionId] = useState<string | null>(null);
  const [savingApprove, setSavingApprove] = useState<boolean>(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const allSubs = await listLocalSubmissions();
      const safeSubs = Array.isArray(allSubs) ? allSubs : [];
      setRecentList(safeSubs.slice(0, 12));

      let target: SubmissionRecord | null = null;
      if (activeSubmissionId) {
        target = (await getLocalSubmission(activeSubmissionId)) || null;
      }
      if (!target && safeSubs.length > 0) {
        target = safeSubs[0];
        onSelectSubmissionId(target.submission_id);
      }

      setSubmission(target);
      if (target) {
        setStudentNameDraft(target.student_name);
        setFinalScoreDraft(String(target.final_score));
        setTeacherNoteDraft(target.teacher_note || '');
        if (target.exam_id && target.exam_id !== 'AUTO') {
          const loadedExam = await getLocalExam(target.exam_id);
          setExamRubric(loadedExam || null);
        } else {
          setExamRubric(null);
        }
      }
    } catch {
      // Ignore transient db read error
    } finally {
      setLoading(false);
    }
  }, [activeSubmissionId, onSelectSubmissionId]);

  useEffect(() => {
    loadData();
  }, [loadData, refreshTick]);

  const attentionItems: AttentionItem[] = useMemo(() => {
    if (!submission) return [];
    try {
      const res = computeAttention(submission);
      return Array.isArray(res) ? res : [];
    } catch {
      return [];
    }
  }, [submission]);

  const persistUpdatedSubmission = async (
    next: SubmissionRecord,
    toastTitle?: string,
    toastMsg?: string,
  ) => {
    setSavingApprove(true);
    try {
      const stamped: SubmissionRecord = {
        ...next,
        updated_at: new Date().toISOString(),
      };
      await saveLocalSubmission(stamped);
      setSubmission(stamped);
      setStudentNameDraft(stamped.student_name);
      setFinalScoreDraft(String(stamped.final_score));
      setTeacherNoteDraft(stamped.teacher_note || '');
      onSubmissionUpdated(stamped);
      if (toastTitle && toastMsg) {
        Alert.alert(toastTitle, toastMsg);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể lưu dữ liệu vào bộ nhớ máy.';
      Alert.alert('Lỗi lưu bài', msg);
    } finally {
      setSavingApprove(false);
    }
  };

  const handleSaveOrApprove = async (approve: boolean) => {
    if (!submission) return;
    const parsedScore = Number(finalScoreDraft.replace(',', '.'));
    if (!Number.isFinite(parsedScore) || parsedScore < 0 || parsedScore > submission.total_points) {
      Alert.alert(
        'Điểm chốt không hợp lệ',
        `Vui lòng nhập điểm chốt nằm trong khoảng [0, ${submission.total_points}].`,
      );
      return;
    }

    const roundedScore = Number(parsedScore.toFixed(2));
    const nextRecord: SubmissionRecord = {
      ...submission,
      student_name: studentNameDraft.trim() || 'Học sinh chưa rõ tên',
      final_score: roundedScore,
      teacher_note: teacherNoteDraft.trim(),
      status: approve ? 'APPROVED' : submission.status,
      needs_teacher_review: approve ? false : submission.needs_teacher_review,
    };

    await persistUpdatedSubmission(
      nextRecord,
      approve ? 'Đã duyệt bài chấm' : 'Đã lưu cập nhật',
      approve
        ? `Bài của "${nextRecord.student_name}" đã chốt ${roundedScore}/${nextRecord.total_points}đ và lưu vào máy.`
        : 'Đã lưu tên học sinh, điểm và lời phê vào bộ nhớ máy.',
    );
  };

  const startEditingOcr = (q: ExtractedQuestion) => {
    setEditingQuestionId(q.question_id);
    setDraftLines(q.lines.map((ln) => ({ ...ln })));
  };

  const cancelEditingOcr = () => {
    setEditingQuestionId(null);
    setDraftLines([]);
  };

  const updateDraftLineText = (idx: number, text: string) => {
    setDraftLines((prev) =>
      prev.map((ln, i) => (i === idx ? { ...ln, raw_text: text, latex: text } : ln)),
    );
  };

  const toggleDraftLineStrike = (idx: number) => {
    setDraftLines((prev) =>
      prev.map((ln, i) =>
        i === idx ? { ...ln, is_strikethrough: !ln.is_strikethrough } : ln,
      ),
    );
  };

  const addDraftLine = () => {
    setDraftLines((prev) => [
      ...prev,
      {
        line_no: prev.length + 1,
        page_no: 1,
        raw_text: '',
        latex: '',
        line_type: 'equation',
        is_strikethrough: false,
        confidence: 1,
      },
    ]);
  };

  const handleSaveOcrAndRegrade = async (questionId: string, runAiRegrade: boolean) => {
    if (!submission) return;
    const cleanedLines = draftLines
      .filter((ln) => ln.raw_text.trim().length > 0)
      .map((ln, idx) => ({
        ...ln,
        line_no: idx + 1,
        raw_text: ln.raw_text.trim(),
        latex: (ln.latex || ln.raw_text).trim(),
      }));

    const targetQuestion = submission.extracted_questions.find(
      (q) => q.question_id === questionId,
    );
    const updatedQuestion: ExtractedQuestion = targetQuestion
      ? { ...targetQuestion, lines: cleanedLines }
      : {
          question_id: questionId,
          question_text: questionId,
          confidence: 1,
          lines: cleanedLines,
        };

    const updatedExtractedQuestions = submission.extracted_questions.some(
      (q) => q.question_id === questionId,
    )
      ? submission.extracted_questions.map((q) =>
          q.question_id === questionId ? updatedQuestion : q,
        )
      : [...submission.extracted_questions, updatedQuestion];

    // Kiểm chứng toán học tổng hợp trên TOÀN BỘ các câu của bài nộp (tránh ghi đè bằng 1 câu lẻ)
    const aggregateMathCheck = verifyQuestionsMathAggregate(updatedExtractedQuestions);

    if (!runAiRegrade) {
      const nextSub: SubmissionRecord = {
        ...submission,
        extracted_questions: updatedExtractedQuestions,
        math_verification: aggregateMathCheck,
      };
      setEditingQuestionId(null);
      await persistUpdatedSubmission(
        nextSub,
        'Đã lưu chữ OCR',
        aggregateMathCheck.summary || 'Đã cập nhật dòng chữ viết tay và kiểm tra lại toàn bộ biểu thức.',
      );
      return;
    }

    // Chấm lại riêng câu này bằng AI
    setRegradingQuestionId(questionId);
    try {
      const regradedSub = await regradeSingleQuestionSmart(
        submission,
        questionId,
        cleanedLines,
        examRubric,
      );

      const clampedQuestionResults = regradedSub.question_results.map((qr) =>
        fitResultToMax(qr, qr.max_score),
      );
      const nextSub: SubmissionRecord = {
        ...regradedSub,
        question_results: clampedQuestionResults,
      };
      const updatedQr = clampedQuestionResults.find((qr) => qr.question_id === questionId);

      setEditingQuestionId(null);
      await persistUpdatedSubmission(
        nextSub,
        `Đã chấm lại ${questionId}`,
        updatedQr
          ? `Điểm mới của ${questionId}: ${updatedQr.suggested_score}/${updatedQr.max_score}đ • Tổng điểm: ${nextSub.final_score}/${nextSub.total_points}đ.`
          : `Tổng điểm mới: ${nextSub.final_score}/${nextSub.total_points}đ.`,
      );
    } catch (err: unknown) {
      if (
        err instanceof GatewayApiError &&
        (err.errorCode === 'GATEWAY_UNCONFIGURED' ||
          err.errorCode === 'E009' ||
          err.errorCode === 'E010' ||
          err.errorCode === 'E008')
      ) {
        onGatewayError(err);
      } else {
        const msg = err instanceof Error ? err.message : 'Không thể chấm lại câu này.';
        Alert.alert('Lỗi chấm lại câu', msg);
      }
    } finally {
      setRegradingQuestionId(null);
    }
  };

  if (loading && !submission) {
    return (
      <View style={styles.centeredBox}>
        <ActivityIndicator size="large" color={colors.primary} />
        <Text style={[styles.emptySubtitle, { color: colors.textSecondary, marginTop: 10 }]}>
          Đang tải dữ liệu bài chấm...
        </Text>
      </View>
    );
  }

  if (!submission) {
    return (
      <View style={styles.centeredBox}>
        <View
          style={[
            styles.emptyCard,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <Text style={styles.emptyIcon}>📝</Text>
          <Text style={[styles.emptyTitle, { color: colors.text }]}>
            Chưa có bài chấm nào để đối soát
          </Text>
          <Text style={[styles.emptySubtitle, { color: colors.textSecondary }]}>
            Hãy chụp bài làm tự luận mới ở tab Chụp & Chấm hoặc chọn từ Kho dữ liệu.
          </Text>
          <View style={styles.emptyBtnsRow}>
            <TouchableOpacity
              onPress={onGoToCapture}
              style={[styles.primaryBtn, { backgroundColor: colors.primary }]}
            >
              <Text style={styles.primaryBtnText}>📸 Chụp bài ngay</Text>
            </TouchableOpacity>
            <TouchableOpacity
              onPress={onGoToCrud}
              style={[
                styles.outlineBtn,
                { backgroundColor: colors.cardSoft, borderColor: colors.border },
              ]}
            >
              <Text style={[styles.outlineBtnText, { color: colors.text }]}>📚 Kho bài chấm</Text>
            </TouchableOpacity>
          </View>
        </View>
      </View>
    );
  }

  // Merge question IDs from both extracted_questions and question_results
  const allQuestionIds = Array.from(
    new Set([
      ...submission.extracted_questions.map((q) => q.question_id),
      ...submission.question_results.map((r) => r.question_id),
    ]),
  );

  const topAttention = attentionItems[0] || null;
  const statusColor =
    submission.status === 'APPROVED'
      ? colors.green
      : submission.status === 'FLAGGED_REVIEW'
      ? colors.rose
      : colors.primary;
  const statusLabel =
    submission.status === 'APPROVED'
      ? 'ĐÃ DUYỆT CHỐT ĐIỂM'
      : submission.status === 'FLAGGED_REVIEW'
      ? 'CẦN GIÁO VIÊN KIỂM TRA'
      : 'BẢN NHÁP AI';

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
      {/* Bộ chuyển nhanh giữa các bài chấm gần đây */}
      {recentList.length > 1 ? (
        <ScrollView
          horizontal
          showsHorizontalScrollIndicator={false}
          contentContainerStyle={styles.switcherScroll}
        >
          {recentList.map((item) => {
            const active = item.submission_id === submission.submission_id;
            return (
              <TouchableOpacity
                key={item.submission_id}
                onPress={() => onSelectSubmissionId(item.submission_id)}
                style={[
                  styles.switcherChip,
                  {
                    backgroundColor: active ? colors.primary : colors.card,
                    borderColor: active ? colors.primary : colors.border,
                  },
                ]}
              >
                <Text
                  style={[
                    styles.switcherChipText,
                    { color: active ? '#FFFFFF' : colors.text },
                  ]}
                  numberOfLines={1}
                >
                  {item.student_name} ({item.final_score}đ)
                </Text>
              </TouchableOpacity>
            );
          })}
        </ScrollView>
      ) : null}

      {/* Thanh Chú Ý (computeAttention) */}
      {topAttention ? (
        <View
          style={[
            styles.attentionBanner,
            {
              backgroundColor:
                topAttention.level === 'error' ? colors.roseSoft : colors.accentSoft,
              borderColor: topAttention.level === 'error' ? colors.rose : colors.accent,
            },
          ]}
        >
          <View style={styles.attentionBody}>
            <Text
              style={[
                styles.attentionTitle,
                {
                  color:
                    topAttention.level === 'error'
                      ? colors.rose
                      : colors.mode === 'dark'
                      ? colors.accent
                      : colors.accentInk,
                },
              ]}
            >
              ⚠️ {topAttention.title}
              {attentionItems.length > 1 ? ` (+${attentionItems.length - 1} mục)` : ''}
            </Text>
            <Text style={[styles.attentionDetail, { color: colors.textSecondary }]}>
              {topAttention.detail}
            </Text>
          </View>
          {topAttention.qid ? (
            <TouchableOpacity
              onPress={() => setHighlightedQuestionId(topAttention.qid)}
              style={[styles.attentionJumpBtn, { backgroundColor: colors.card }]}
            >
              <Text style={[styles.attentionJumpText, { color: colors.text }]}>
                Xem {topAttention.qid}
              </Text>
            </TouchableOpacity>
          ) : null}
        </View>
      ) : null}

      {/* Filmstrip ảnh bài thi (bấm phóng to toàn màn hình) */}
      {submission.page_uris && submission.page_uris.length > 0 ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.rowBetween}>
            <Text style={[styles.cardTitle, { color: colors.text }]}>
              Ảnh bài thi gốc ({submission.page_uris.length} trang)
            </Text>
            <Text style={[styles.hintSmall, { color: colors.primary }]}>
              Chạm vào ảnh để phóng to 🔍
            </Text>
          </View>

          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.filmstripRow}
          >
            {submission.page_uris.map((uri, idx) => (
              <TouchableOpacity
                key={`${uri}_${idx}`}
                activeOpacity={0.85}
                onPress={() => setZoomPageIndex(idx)}
                style={[styles.filmThumbWrap, { borderColor: colors.border }]}
              >
                <Image source={{ uri }} style={styles.filmThumb} resizeMode="cover" />
                <View style={styles.filmBadge}>
                  <Text style={styles.filmBadgeText}>Trang {idx + 1}</Text>
                </View>
              </TouchableOpacity>
            ))}
          </ScrollView>
        </View>
      ) : null}

      {/* Thẻ Vòng Điểm Tổng + Chỉnh Sửa Chốt Điểm & Duyệt Bài */}
      <View
        style={[
          styles.card,
          { backgroundColor: colors.card },
          getFloatingCardShadow(colors.mode),
        ]}
      >
        <View style={styles.scoreHeaderRow}>
          <View
            style={[
              styles.scoreCircle,
              {
                borderColor: statusColor,
                backgroundColor: colors.cardSoft,
              },
            ]}
          >
            <Text style={[styles.scoreBig, { color: statusColor }]}>
              {submission.final_score}
            </Text>
            <Text style={[styles.scoreMax, { color: colors.textMuted }]}>
              /{submission.total_points}đ
            </Text>
          </View>

          <View style={styles.scoreMetaCol}>
            <View
              style={[
                styles.statusPill,
                {
                  backgroundColor:
                    submission.status === 'APPROVED'
                      ? colors.greenSoft
                      : submission.status === 'FLAGGED_REVIEW'
                      ? colors.roseSoft
                      : colors.primarySoft,
                },
              ]}
            >
              <Text style={[styles.statusPillText, { color: statusColor }]}>
                {statusLabel}
              </Text>
            </View>
            <Text style={[styles.examTitleText, { color: colors.text }]} numberOfLines={2}>
              {submission.exam_title}
            </Text>
            <Text style={[styles.aiScoreSub, { color: colors.textSecondary }]}>
              Điểm AI đề xuất: {submission.ai_total_score}/{submission.total_points}đ
              {submission.telemetry?.model ? ` • ${submission.telemetry.model}` : ''}
            </Text>
          </View>
        </View>

        <View style={styles.formGrid}>
          <View style={styles.formColWide}>
            <Text style={[styles.inputLabel, { color: colors.textSecondary }]}>
              Họ và tên học sinh
            </Text>
            <TextInput
              value={studentNameDraft}
              onChangeText={setStudentNameDraft}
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

          <View style={styles.formColScore}>
            <View style={styles.scoreLabelRow}>
              <Text style={[styles.inputLabel, { color: colors.textSecondary, marginBottom: 0 }]}>
                Điểm chốt
              </Text>
              <TouchableOpacity
                onPress={() => Keyboard.dismiss()}
                style={[styles.dismissKbChip, { backgroundColor: colors.primarySoft }]}
              >
                <Text style={[styles.dismissKbText, { color: colors.primary }]}>
                  Xong / Ẩn phím
                </Text>
              </TouchableOpacity>
            </View>
            <TextInput
              value={finalScoreDraft}
              onChangeText={setFinalScoreDraft}
              keyboardType="decimal-pad"
              returnKeyType="done"
              onSubmitEditing={() => Keyboard.dismiss()}
              style={[
                styles.input,
                styles.scoreInput,
                {
                  backgroundColor: colors.inputBg,
                  color: colors.primary,
                  borderColor: colors.primary,
                },
              ]}
            />
          </View>
        </View>

        <Text style={[styles.inputLabel, { color: colors.textSecondary, marginTop: 10 }]}>
          Lời phê của giáo viên
        </Text>
        <TextInput
          value={teacherNoteDraft}
          onChangeText={setTeacherNoteDraft}
          placeholder="Nhập nhận xét hoặc dặn dò cho học sinh..."
          placeholderTextColor={colors.textMuted}
          multiline
          style={[
            styles.noteInput,
            {
              backgroundColor: colors.inputBg,
              color: colors.text,
              borderColor: colors.border,
            },
          ]}
        />

        <View style={styles.approveRow}>
          <TouchableOpacity
            activeOpacity={0.85}
            disabled={savingApprove}
            onPress={() => handleSaveOrApprove(true)}
            style={[styles.approveBtn, { backgroundColor: colors.green }]}
          >
            <Text style={styles.approveBtnText}>
              ✅ Duyệt bài (Approve)
            </Text>
          </TouchableOpacity>

          <TouchableOpacity
            activeOpacity={0.85}
            disabled={savingApprove}
            onPress={() => handleSaveOrApprove(false)}
            style={[
              styles.saveDraftBtn,
              { backgroundColor: colors.cardSoft, borderColor: colors.border },
            ]}
          >
            <Text style={[styles.saveDraftText, { color: colors.text }]}>Lưu nháp</Text>
          </TouchableOpacity>
        </View>
      </View>

      {/* Thẻ Kiểm Toán Toán Học (Math Verifier) */}
      {submission.math_verification ? (
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.text }]}>
            🧮 Kiểm toán Biểu thức Toán học
          </Text>
          <Text style={[styles.mathSummary, { color: colors.textSecondary }]}>
            {submission.math_verification.summary ||
              `Đã kiểm tra ${submission.math_verification.equations_checked} biểu thức (${submission.math_verification.valid_transitions} bước hợp lệ).`}
          </Text>
          {Array.isArray(submission.math_verification.issues) &&
          submission.math_verification.issues.length > 0 ? (
            <View style={styles.mathIssuesWrap}>
              {submission.math_verification.issues.map((iss, idx) => (
                <View
                  key={`iss_${idx}`}
                  style={[styles.mathIssueItem, { backgroundColor: colors.roseSoft }]}
                >
                  <Text style={[styles.mathIssueText, { color: colors.rose }]}>
                    • {iss}
                  </Text>
                </View>
              ))}
            </View>
          ) : null}
        </View>
      ) : null}

      {/* Danh sách chi tiết từng câu: 100% dòng chữ viết tay + Sửa OCR & Chấm lại + Tiêu chí */}
      {allQuestionIds.map((qid) => {
        const extracted = submission.extracted_questions.find(
          (q) => q.question_id === qid,
        ) || {
          question_id: qid,
          question_text: '',
          confidence: 1,
          lines: [],
        };
        const result = submission.question_results.find((r) => r.question_id === qid);
        const isEditing = editingQuestionId === qid;
        const isRegrading = regradingQuestionId === qid;
        const isHighlighted = highlightedQuestionId === qid;

        const badgeColor =
          result?.confidence_badge === 'red'
            ? colors.rose
            : result?.confidence_badge === 'yellow'
            ? colors.accent
            : colors.green;

        return (
          <View
            key={qid}
            style={[
              styles.card,
              { backgroundColor: colors.card },
              getFloatingCardShadow(colors.mode),
              isHighlighted
                ? { borderWidth: 2, borderColor: colors.accent }
                : null,
            ]}
          >
            {/* Header câu */}
            <View style={styles.questionHeader}>
              <View style={styles.questionTitleWrap}>
                <View style={[styles.confDot, { backgroundColor: badgeColor }]} />
                <Text style={[styles.questionTitle, { color: colors.text }]}>{qid}</Text>
                {result?.needs_review ? (
                  <View style={[styles.flagChip, { backgroundColor: colors.roseSoft }]}>
                    <Text style={[styles.flagChipText, { color: colors.rose }]}>
                      Cần xem lại
                    </Text>
                  </View>
                ) : null}
              </View>

              {result ? (
                <View style={[styles.qScoreBadge, { backgroundColor: colors.primarySoft }]}>
                  <Text style={[styles.qScoreText, { color: colors.primary }]}>
                    {result.suggested_score} / {result.max_score}đ
                  </Text>
                </View>
              ) : null}
            </View>

            {extracted.question_text ? (
              <Text style={[styles.questionPrompt, { color: colors.textSecondary }]}>
                Đề: {extracted.question_text}
              </Text>
            ) : null}

            {/* Khối dòng chữ viết tay OCR */}
            <View
              style={[
                styles.ocrSection,
                { backgroundColor: colors.cardSoft, borderColor: colors.border },
              ]}
            >
              <View style={styles.rowBetween}>
                <Text style={[styles.subHeading, { color: colors.text }]}>
                  ✍️ Chữ viết tay học sinh ({extracted.lines.length} dòng)
                </Text>
                {!isEditing ? (
                  <TouchableOpacity
                    onPress={() => startEditingOcr(extracted)}
                    style={[styles.editOcrBtn, { backgroundColor: colors.primarySoft }]}
                  >
                    <Text style={[styles.editOcrBtnText, { color: colors.primary }]}>
                      ✏️ Sửa chữ OCR
                    </Text>
                  </TouchableOpacity>
                ) : (
                  <TouchableOpacity onPress={cancelEditingOcr}>
                    <Text style={[styles.cancelText, { color: colors.textMuted }]}>Hủy</Text>
                  </TouchableOpacity>
                )}
              </View>

              {!isEditing ? (
                extracted.lines.length === 0 ? (
                  <Text style={[styles.emptyOcrText, { color: colors.textMuted }]}>
                    Không phát hiện dòng bài làm nào cho câu này.
                  </Text>
                ) : (
                  extracted.lines.map((ln, lIdx) => (
                    <View
                      key={`${qid}_ln_${lIdx}`}
                      style={[
                        styles.ocrLineRow,
                        {
                          borderBottomColor: colors.border,
                          backgroundColor: ln.is_strikethrough
                            ? colors.roseSoft
                            : 'transparent',
                        },
                      ]}
                    >
                      <View style={styles.ocrLineMeta}>
                        <Text style={[styles.ocrLineNo, { color: colors.textMuted }]}>
                          #{ln.line_no || lIdx + 1} (Tr.{ln.page_no || 1})
                        </Text>
                        <Text style={[styles.ocrTypeTag, { color: colors.textSecondary }]}>
                          {LINE_TYPE_LABELS[ln.line_type] || 'Dòng viết'}
                        </Text>
                        {ln.is_strikethrough ? (
                          <View style={[styles.strikeBadge, { backgroundColor: colors.rose }]}>
                            <Text style={styles.strikeBadgeText}>HS gạch bỏ</Text>
                          </View>
                        ) : null}
                      </View>
                      <Text
                        style={[
                          styles.ocrLineContent,
                          {
                            color: ln.is_strikethrough ? colors.rose : colors.text,
                            textDecorationLine: ln.is_strikethrough
                              ? 'line-through'
                              : 'none',
                          },
                        ]}
                      >
                        {ln.raw_text || ln.latex}
                      </Text>
                    </View>
                  ))
                )
              ) : (
                <View style={styles.editLinesWrap}>
                  {draftLines.map((ln, idx) => (
                    <View key={`edit_${idx}`} style={styles.editLineRow}>
                      <TextInput
                        value={ln.raw_text}
                        onChangeText={(txt) => updateDraftLineText(idx, txt)}
                        placeholder={`Dòng ${idx + 1}...`}
                        placeholderTextColor={colors.textMuted}
                        style={[
                          styles.editLineInput,
                          {
                            backgroundColor: colors.inputBg,
                            color: ln.is_strikethrough ? colors.rose : colors.text,
                            borderColor: colors.borderStrong,
                            textDecorationLine: ln.is_strikethrough
                              ? 'line-through'
                              : 'none',
                          },
                        ]}
                      />
                      <TouchableOpacity
                        onPress={() => toggleDraftLineStrike(idx)}
                        style={[
                          styles.strikeToggleBtn,
                          {
                            backgroundColor: ln.is_strikethrough
                              ? colors.rose
                              : colors.card,
                            borderColor: colors.borderStrong,
                          },
                        ]}
                      >
                        <Text
                          style={{
                            fontSize: 11,
                            fontWeight: '700',
                            color: ln.is_strikethrough ? '#FFFFFF' : colors.textSecondary,
                          }}
                        >
                          {ln.is_strikethrough ? 'Đã gạch' : 'Gạch'}
                        </Text>
                      </TouchableOpacity>
                    </View>
                  ))}

                  <TouchableOpacity
                    onPress={addDraftLine}
                    style={[styles.addLineBtn, { borderColor: colors.primary }]}
                  >
                    <Text style={[styles.addLineText, { color: colors.primary }]}>
                      + Thêm dòng lời giải
                    </Text>
                  </TouchableOpacity>

                  <View style={styles.regradeActionsRow}>
                    <TouchableOpacity
                      disabled={isRegrading}
                      onPress={() => handleSaveOcrAndRegrade(qid, true)}
                      style={[
                        styles.regradeAiBtn,
                        { backgroundColor: colors.primary, opacity: isRegrading ? 0.7 : 1 },
                      ]}
                    >
                      {isRegrading ? (
                        <ActivityIndicator size="small" color="#FFFFFF" />
                      ) : (
                        <Text style={styles.regradeAiBtnText}>
                          🔄 Chấm lại câu bằng AI
                        </Text>
                      )}
                    </TouchableOpacity>

                    <TouchableOpacity
                      disabled={isRegrading}
                      onPress={() => handleSaveOcrAndRegrade(qid, false)}
                      style={[
                        styles.saveOcrOnlyBtn,
                        { backgroundColor: colors.card, borderColor: colors.borderStrong },
                      ]}
                    >
                      <Text style={[styles.saveOcrOnlyText, { color: colors.text }]}>
                        Chỉ lưu chữ
                      </Text>
                    </TouchableOpacity>
                  </View>
                </View>
              )}
            </View>

            {/* Khối Tiêu chí chấm & Nhận xét AI */}
            {result ? (
              <View style={styles.criteriaSection}>
                {result.review_reasons && result.review_reasons.length > 0 ? (
                  <View style={[styles.reasonsBox, { backgroundColor: colors.accentSoft }]}>
                    {result.review_reasons.map((reason, rIdx) => (
                      <Text
                        key={`rs_${rIdx}`}
                        style={[
                          styles.reasonText,
                          {
                            color:
                              colors.mode === 'dark' ? colors.accent : colors.accentInk,
                          },
                        ]}
                      >
                        • {reason}
                      </Text>
                    ))}
                  </View>
                ) : null}

                {result.criteria_evaluations && result.criteria_evaluations.length > 0 ? (
                  result.criteria_evaluations.map((crit, cIdx) => {
                    const cColor =
                      crit.status === 'passed'
                        ? colors.green
                        : crit.status === 'partial'
                        ? colors.accent
                        : colors.rose;
                    const cIcon =
                      crit.status === 'passed'
                        ? '✓'
                        : crit.status === 'partial'
                        ? '◐'
                        : '✕';
                    return (
                      <View
                        key={`${qid}_crit_${cIdx}`}
                        style={[styles.critRow, { borderColor: colors.border }]}
                      >
                        <View style={styles.critTop}>
                          <Text style={[styles.critName, { color: colors.text }]}>
                            <Text style={{ color: cColor, fontWeight: '900' }}>
                              {cIcon}{' '}
                            </Text>
                            {crit.name}
                          </Text>
                          <Text style={[styles.critPoints, { color: cColor }]}>
                            {crit.earned_points}/{crit.max_points}đ
                          </Text>
                        </View>
                        {crit.feedback ? (
                          <Text
                            style={[styles.critFeedback, { color: colors.textSecondary }]}
                          >
                            {crit.feedback}
                          </Text>
                        ) : null}
                      </View>
                    );
                  })
                ) : null}

                {result.teacher_summary_comment ? (
                  <Text style={[styles.summaryComment, { color: colors.textSecondary }]}>
                    💡 Nhận xét câu: {result.teacher_summary_comment}
                  </Text>
                ) : null}
              </View>
            ) : null}
          </View>
        );
      })}

      {/* Modal phóng to toàn màn hình ảnh bài thi (Safe Area cho iPhone Dynamic Island & Camera Cutout) */}
      <Modal
        visible={zoomPageIndex !== null}
        transparent
        statusBarTranslucent
        animationType="fade"
        onRequestClose={() => setZoomPageIndex(null)}
      >
        <View
          style={[
            styles.zoomBackdrop,
            {
              paddingTop: Math.max(insets.top, 16),
              paddingBottom: Math.max(insets.bottom, 12),
            },
          ]}
        >
          <View style={styles.zoomHeader}>
            <View style={styles.zoomPager}>
              <TouchableOpacity
                disabled={!zoomPageIndex || zoomPageIndex <= 0}
                onPress={() =>
                  setZoomPageIndex((prev) => (prev !== null && prev > 0 ? prev - 1 : 0))
                }
                style={styles.zoomNavBtn}
              >
                <Text style={styles.zoomNavText}>◀ Trước</Text>
              </TouchableOpacity>
              <Text style={styles.zoomTitle}>
                Trang {(zoomPageIndex ?? 0) + 1} / {submission.page_uris.length}
              </Text>
              <TouchableOpacity
                disabled={
                  zoomPageIndex === null ||
                  zoomPageIndex >= submission.page_uris.length - 1
                }
                onPress={() =>
                  setZoomPageIndex((prev) =>
                    prev !== null && prev < submission.page_uris.length - 1
                      ? prev + 1
                      : prev,
                  )
                }
                style={styles.zoomNavBtn}
              >
                <Text style={styles.zoomNavText}>Sau ▶</Text>
              </TouchableOpacity>
            </View>

            <TouchableOpacity
              onPress={() => setZoomPageIndex(null)}
              style={styles.zoomCloseBtn}
            >
              <Text style={styles.zoomCloseText}>✕ Đóng</Text>
            </TouchableOpacity>
          </View>

          {zoomPageIndex !== null && submission.page_uris[zoomPageIndex] ? (
            <Image
              source={{ uri: submission.page_uris[zoomPageIndex] }}
              style={styles.zoomFullImg}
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
    paddingBottom: 32,
    gap: 12,
  },
  centeredBox: {
    flex: 1,
    justifyContent: 'center',
    padding: 18,
  },
  emptyCard: {
    borderRadius: 22,
    padding: 22,
    alignItems: 'center',
  },
  emptyIcon: {
    fontSize: 40,
    marginBottom: 8,
  },
  emptyTitle: {
    fontSize: 17,
    fontWeight: '800',
    textAlign: 'center',
    marginBottom: 6,
  },
  emptySubtitle: {
    fontSize: 13,
    lineHeight: 19,
    textAlign: 'center',
    marginBottom: 16,
  },
  emptyBtnsRow: {
    flexDirection: 'row',
    gap: 10,
  },
  primaryBtn: {
    paddingHorizontal: 16,
    paddingVertical: 11,
    borderRadius: 12,
  },
  primaryBtnText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  outlineBtn: {
    paddingHorizontal: 16,
    paddingVertical: 11,
    borderRadius: 12,
    borderWidth: 1,
  },
  outlineBtnText: {
    fontSize: 13,
    fontWeight: '700',
  },
  switcherScroll: {
    gap: 8,
    paddingVertical: 2,
  },
  switcherChip: {
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 999,
    borderWidth: 1,
    maxWidth: 190,
  },
  switcherChipText: {
    fontSize: 12,
    fontWeight: '700',
  },
  attentionBanner: {
    borderRadius: 16,
    borderWidth: 1.5,
    padding: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  attentionBody: {
    flex: 1,
  },
  attentionTitle: {
    fontSize: 13,
    fontWeight: '800',
    marginBottom: 2,
  },
  attentionDetail: {
    fontSize: 12,
    lineHeight: 17,
  },
  attentionJumpBtn: {
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 10,
  },
  attentionJumpText: {
    fontSize: 12,
    fontWeight: '800',
  },
  card: {
    borderRadius: 20,
    padding: 15,
  },
  rowBetween: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  cardTitle: {
    fontSize: 15,
    fontWeight: '800',
  },
  hintSmall: {
    fontSize: 11,
    fontWeight: '700',
  },
  filmstripRow: {
    gap: 10,
    marginTop: 10,
  },
  filmThumbWrap: {
    width: 100,
    height: 128,
    borderRadius: 12,
    borderWidth: 1,
    overflow: 'hidden',
    position: 'relative',
  },
  filmThumb: {
    width: '100%',
    height: '100%',
  },
  filmBadge: {
    position: 'absolute',
    bottom: 5,
    left: 5,
    backgroundColor: 'rgba(15, 23, 42, 0.78)',
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  filmBadgeText: {
    color: '#FFFFFF',
    fontSize: 10,
    fontWeight: '700',
  },
  scoreHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 14,
    marginBottom: 14,
  },
  scoreCircle: {
    width: 78,
    height: 78,
    borderRadius: 39,
    borderWidth: 4,
    alignItems: 'center',
    justifyContent: 'center',
  },
  scoreBig: {
    fontSize: 22,
    fontWeight: '900',
  },
  scoreMax: {
    fontSize: 11,
    fontWeight: '700',
  },
  scoreMetaCol: {
    flex: 1,
    alignItems: 'flex-start',
  },
  statusPill: {
    paddingHorizontal: 9,
    paddingVertical: 4,
    borderRadius: 999,
    marginBottom: 5,
  },
  statusPillText: {
    fontSize: 10,
    fontWeight: '800',
  },
  examTitleText: {
    fontSize: 14,
    fontWeight: '800',
  },
  aiScoreSub: {
    fontSize: 12,
    marginTop: 3,
  },
  formGrid: {
    flexDirection: 'row',
    gap: 10,
  },
  formColWide: {
    flex: 1,
  },
  formColScore: {
    width: 132,
  },
  scoreLabelRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 4,
    marginBottom: 5,
  },
  dismissKbChip: {
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  dismissKbText: {
    fontSize: 10,
    fontWeight: '800',
  },
  inputLabel: {
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 5,
  },
  input: {
    height: 42,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 11,
    fontSize: 14,
    fontWeight: '600',
  },
  scoreInput: {
    textAlign: 'center',
    fontWeight: '800',
    fontSize: 16,
  },
  noteInput: {
    minHeight: 62,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 11,
    paddingVertical: 8,
    fontSize: 13,
    textAlignVertical: 'top',
  },
  approveRow: {
    flexDirection: 'row',
    gap: 10,
    marginTop: 12,
  },
  approveBtn: {
    flex: 1,
    height: 46,
    borderRadius: 13,
    alignItems: 'center',
    justifyContent: 'center',
  },
  approveBtnText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '800',
  },
  saveDraftBtn: {
    paddingHorizontal: 16,
    height: 46,
    borderRadius: 13,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  saveDraftText: {
    fontSize: 13,
    fontWeight: '700',
  },
  mathSummary: {
    fontSize: 12,
    lineHeight: 18,
    marginTop: 6,
  },
  mathIssuesWrap: {
    marginTop: 8,
    gap: 6,
  },
  mathIssueItem: {
    padding: 8,
    borderRadius: 10,
  },
  mathIssueText: {
    fontSize: 12,
    fontWeight: '600',
    lineHeight: 17,
  },
  questionHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 8,
  },
  questionTitleWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
    flexShrink: 1,
  },
  confDot: {
    width: 9,
    height: 9,
    borderRadius: 999,
  },
  questionTitle: {
    fontSize: 16,
    fontWeight: '800',
  },
  flagChip: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 999,
  },
  flagChipText: {
    fontSize: 10,
    fontWeight: '800',
  },
  qScoreBadge: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 10,
  },
  qScoreText: {
    fontSize: 13,
    fontWeight: '800',
  },
  questionPrompt: {
    fontSize: 12,
    lineHeight: 18,
    marginBottom: 10,
  },
  ocrSection: {
    borderRadius: 14,
    borderWidth: 1,
    padding: 11,
  },
  subHeading: {
    fontSize: 13,
    fontWeight: '800',
  },
  editOcrBtn: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 9,
  },
  editOcrBtnText: {
    fontSize: 11,
    fontWeight: '800',
  },
  cancelText: {
    fontSize: 12,
    fontWeight: '700',
  },
  emptyOcrText: {
    fontSize: 12,
    fontStyle: 'italic',
    marginTop: 8,
  },
  ocrLineRow: {
    paddingVertical: 8,
    paddingHorizontal: 6,
    borderBottomWidth: StyleSheet.hairlineWidth,
    borderRadius: 8,
    marginTop: 4,
  },
  ocrLineMeta: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginBottom: 3,
  },
  ocrLineNo: {
    fontSize: 10,
    fontWeight: '700',
  },
  ocrTypeTag: {
    fontSize: 10,
    fontWeight: '600',
  },
  strikeBadge: {
    paddingHorizontal: 6,
    paddingVertical: 1,
    borderRadius: 6,
  },
  strikeBadgeText: {
    color: '#FFFFFF',
    fontSize: 9,
    fontWeight: '800',
  },
  ocrLineContent: {
    fontSize: 14,
    fontWeight: '600',
    lineHeight: 20,
  },
  editLinesWrap: {
    marginTop: 10,
    gap: 8,
  },
  editLineRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  editLineInput: {
    flex: 1,
    minHeight: 38,
    borderWidth: 1,
    borderRadius: 9,
    paddingHorizontal: 10,
    paddingVertical: 6,
    fontSize: 13,
    fontWeight: '600',
  },
  strikeToggleBtn: {
    paddingHorizontal: 9,
    height: 38,
    borderRadius: 9,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  addLineBtn: {
    borderWidth: 1,
    borderStyle: 'dashed',
    borderRadius: 9,
    paddingVertical: 8,
    alignItems: 'center',
  },
  addLineText: {
    fontSize: 12,
    fontWeight: '700',
  },
  regradeActionsRow: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 4,
  },
  regradeAiBtn: {
    flex: 1,
    height: 40,
    borderRadius: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  regradeAiBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  saveOcrOnlyBtn: {
    paddingHorizontal: 12,
    height: 40,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  saveOcrOnlyText: {
    fontSize: 12,
    fontWeight: '700',
  },
  criteriaSection: {
    marginTop: 12,
    gap: 8,
  },
  reasonsBox: {
    padding: 9,
    borderRadius: 10,
    gap: 3,
  },
  reasonText: {
    fontSize: 12,
    fontWeight: '700',
  },
  critRow: {
    borderWidth: 1,
    borderRadius: 11,
    padding: 10,
  },
  critTop: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  critName: {
    flex: 1,
    fontSize: 13,
    fontWeight: '700',
  },
  critPoints: {
    fontSize: 13,
    fontWeight: '800',
  },
  critFeedback: {
    fontSize: 12,
    lineHeight: 17,
    marginTop: 4,
  },
  summaryComment: {
    fontSize: 12,
    lineHeight: 18,
    fontStyle: 'italic',
    marginTop: 2,
  },
  zoomBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(2, 6, 23, 0.96)',
  },
  zoomHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingBottom: 10,
  },
  zoomPager: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
  },
  zoomNavBtn: {
    backgroundColor: 'rgba(255, 255, 255, 0.16)',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
  },
  zoomNavText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '700',
  },
  zoomTitle: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  zoomCloseBtn: {
    backgroundColor: 'rgba(225, 29, 72, 0.85)',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
  },
  zoomCloseText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  zoomFullImg: {
    flex: 1,
    width: '100%',
  },
});
