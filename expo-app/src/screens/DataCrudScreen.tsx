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
import {
  deleteLocalExam,
  deleteLocalSubmission,
  deleteLocalSubmissionsBulk,
  listLocalExams,
  listLocalSubmissions,
  saveLocalExam,
  saveLocalSubmission,
} from '../core/localDb';
import {
  GatewayApiError,
  type CapturedPageDraft,
  type ExamRubric,
  type QuestionRubric,
  type SubmissionRecord,
  type SubmissionStatus,
} from '../core/types';
import { exportAndShareSubmissionsExcel } from '../services/excelExporter';
import { extractRubricSmart } from '../services/gatewayClient';
import {
  capturePageWithCamera,
  ensurePageBase64,
  pickPagesFromGallery,
} from '../services/imagePrep';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export interface DataCrudScreenProps {
  colors: ThemeColors;
  initialSubTab?: 'submissions' | 'exams';
  refreshTick: number;
  onOpenSubmissionInReview: (submissionId: string) => void;
  onGatewayError: (err: GatewayApiError) => void;
  onDataChanged: () => void;
}

type PreparedRubricPage = CapturedPageDraft & {
  base64: string;
  page_no: number;
  mime_type: string;
};

export const DataCrudScreen: React.FC<DataCrudScreenProps> = ({
  colors,
  initialSubTab = 'submissions',
  refreshTick,
  onOpenSubmissionInReview,
  onGatewayError,
  onDataChanged,
}) => {
  const [subTab, setSubTab] = useState<'submissions' | 'exams'>(initialSubTab);

  useEffect(() => {
    setSubTab(initialSubTab);
  }, [initialSubTab]);

  // --- Submissions CRUD state ---
  const [submissions, setSubmissions] = useState<SubmissionRecord[]>([]);
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [statusFilter, setStatusFilter] = useState<'ALL' | SubmissionStatus>('ALL');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [exportingExcel, setExportingExcel] = useState<boolean>(false);

  // Quick Edit Submission modal
  const [editingSub, setEditingSub] = useState<SubmissionRecord | null>(null);
  const [editStudentName, setEditStudentName] = useState<string>('');
  const [editFinalScore, setEditFinalScore] = useState<string>('');
  const [editTeacherNote, setEditTeacherNote] = useState<string>('');
  const [editStatus, setEditStatus] = useState<SubmissionStatus>('GRADED_DRAFT');

  // --- Exams CRUD state ---
  const [exams, setExams] = useState<ExamRubric[]>([]);
  const [newTitle, setNewTitle] = useState<string>('');
  const [newGrade, setNewGrade] = useState<string>('9');
  const [newTotalPoints, setNewTotalPoints] = useState<string>('10');
  const [examTextInput, setExamTextInput] = useState<string>('');
  const [examPages, setExamPages] = useState<CapturedPageDraft[]>([]);
  const [extractingRubric, setExtractingRubric] = useState<boolean>(false);

  // Quick Edit Exam modal
  const [editingExam, setEditingExam] = useState<ExamRubric | null>(null);
  const [editExamTitle, setEditExamTitle] = useState<string>('');
  const [editExamGrade, setEditExamGrade] = useState<string>('9');
  const [editExamTotalPoints, setEditExamTotalPoints] = useState<string>('10');

  const reloadAll = useCallback(async () => {
    try {
      const [subs, exs] = await Promise.all([
        listLocalSubmissions(),
        listLocalExams(),
      ]);
      setSubmissions(Array.isArray(subs) ? subs : []);
      setExams(Array.isArray(exs) ? exs : []);
    } catch {
      // Ignore read errors
    }
  }, []);

  useEffect(() => {
    reloadAll();
  }, [reloadAll, refreshTick]);

  const filteredSubmissions = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return submissions.filter((s) => {
      if (statusFilter !== 'ALL' && s.status !== statusFilter) {
        return false;
      }
      if (!q) return true;
      const hay = `${s.student_name} ${s.exam_title} ${s.exam_id} ${s.teacher_note}`.toLowerCase();
      return hay.includes(q);
    });
  }, [submissions, searchQuery, statusFilter]);

  const toggleSelectId = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const handleSelectAllFiltered = () => {
    const allFilteredIds = filteredSubmissions.map((s) => s.submission_id);
    const allSelected =
      allFilteredIds.length > 0 &&
      allFilteredIds.every((id) => selectedIds.includes(id));
    if (allSelected) {
      setSelectedIds([]);
    } else {
      setSelectedIds(allFilteredIds);
    }
  };

  const handleBulkDelete = () => {
    if (selectedIds.length === 0) return;
    Alert.alert(
      'Xóa hàng loạt bài chấm?',
      `Bạn chắc chắn muốn xóa ${selectedIds.length} bài chấm đã chọn khỏi bộ nhớ máy?`,
      [
        { text: 'Hủy', style: 'cancel' },
        {
          text: `Xóa ${selectedIds.length} bài`,
          style: 'destructive',
          onPress: async () => {
            await deleteLocalSubmissionsBulk(selectedIds);
            setSelectedIds([]);
            await reloadAll();
            onDataChanged();
          },
        },
      ],
    );
  };

  const handleDeleteSingleSubmission = (sub: SubmissionRecord) => {
    Alert.alert(
      'Xóa bài chấm?',
      `Xóa bài chấm của "${sub.student_name}" (${sub.final_score}/${sub.total_points}đ)?`,
      [
        { text: 'Hủy', style: 'cancel' },
        {
          text: 'Xóa',
          style: 'destructive',
          onPress: async () => {
            await deleteLocalSubmission(sub.submission_id);
            setSelectedIds((prev) => prev.filter((id) => id !== sub.submission_id));
            await reloadAll();
            onDataChanged();
          },
        },
      ],
    );
  };

  const openQuickEditSubmission = (sub: SubmissionRecord) => {
    setEditingSub(sub);
    setEditStudentName(sub.student_name);
    setEditFinalScore(String(sub.final_score));
    setEditTeacherNote(sub.teacher_note || '');
    setEditStatus(sub.status);
  };

  const handleSaveQuickEditSubmission = async () => {
    if (!editingSub) return;
    const parsedScore = Number(editFinalScore.replace(',', '.'));
    if (
      !Number.isFinite(parsedScore) ||
      parsedScore < 0 ||
      parsedScore > editingSub.total_points
    ) {
      Alert.alert(
        'Điểm không hợp lệ',
        `Điểm phải nằm trong khoảng [0, ${editingSub.total_points}].`,
      );
      return;
    }

    const updated: SubmissionRecord = {
      ...editingSub,
      student_name: editStudentName.trim() || 'Học sinh chưa rõ tên',
      final_score: Number(parsedScore.toFixed(2)),
      teacher_note: editTeacherNote.trim(),
      status: editStatus,
      needs_teacher_review: editStatus === 'FLAGGED_REVIEW',
      updated_at: new Date().toISOString(),
    };

    await saveLocalSubmission(updated);
    setEditingSub(null);
    await reloadAll();
    onDataChanged();
  };

  const handleExportExcel = async () => {
    const targetList =
      selectedIds.length > 0
        ? filteredSubmissions.filter((s) => selectedIds.includes(s.submission_id))
        : filteredSubmissions;

    if (targetList.length === 0) {
      Alert.alert(
        'Chưa có dữ liệu xuất',
        'Không có bài chấm nào trong danh sách hiện tại để xuất file Excel.',
      );
      return;
    }

    setExportingExcel(true);
    try {
      await exportAndShareSubmissionsExcel(targetList);
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : 'Không thể xuất hoặc mở bảng chia sẻ file Excel (.xlsx).';
      Alert.alert('Lỗi xuất Excel', msg);
    } finally {
      setExportingExcel(false);
    }
  };

  // --- Exam & Rubric Handlers ---
  const handleCaptureExamPhoto = async () => {
    try {
      const page = await capturePageWithCamera();
      if (page) {
        setExamPages((prev) => [...prev, page].slice(0, 6));
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể mở Camera.';
      Alert.alert('Lỗi Camera', msg);
    }
  };

  const handlePickExamPhotos = async () => {
    const remain = Math.max(0, 6 - examPages.length);
    if (remain <= 0) {
      Alert.alert('Giới hạn ảnh đề', 'Tối đa 6 trang ảnh cho 1 đề thi.');
      return;
    }
    try {
      const picked = await pickPagesFromGallery(remain);
      if (Array.isArray(picked) && picked.length > 0) {
        setExamPages((prev) => [...prev, ...picked].slice(0, 6));
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể mở Thư viện ảnh.';
      Alert.alert('Lỗi Thư viện', msg);
    }
  };

  const handleExtractRubricAi = async () => {
    if (!examTextInput.trim() && examPages.length === 0) {
      Alert.alert(
        'Thiếu nội dung đề thi',
        'Vui lòng chụp ảnh tờ đề thi hoặc dán văn bản đề bài để AI trích xuất Barem.',
      );
      return;
    }

    const gradeNum = Math.min(12, Math.max(1, Number(newGrade) || 9));
    const totalNum = Math.max(1, Number(newTotalPoints.replace(',', '.')) || 10);

    setExtractingRubric(true);
    try {
      const preparedPages: PreparedRubricPage[] = [];
      for (let i = 0; i < examPages.length; i += 1) {
        const p = examPages[i];
        const ensured: unknown = await ensurePageBase64(p);
        const base64Str =
          typeof ensured === 'string'
            ? ensured
            : (ensured as { base64?: string } | null)?.base64 ?? p.base64 ?? '';
        if (base64Str) {
          preparedPages.push({
            ...p,
            base64: base64Str,
            page_no: i + 1,
            mime_type: p.mimeType || 'image/jpeg',
          });
        }
      }

      const payload = {
        exam_text: examTextInput.trim(),
        examText: examTextInput.trim(),
        pages: preparedPages.length > 0 ? preparedPages : undefined,
        title: newTitle.trim() || `Đề Toán Khối ${gradeNum}`,
        grade: gradeNum,
        total_points: totalNum,
        totalPoints: totalNum,
      };

      const rawRubric: unknown = await extractRubricSmart(payload);
      const rObj = (
        rawRubric && typeof rawRubric === 'object' ? rawRubric : {}
      ) as Partial<ExamRubric>;

      const generatedExam: ExamRubric = {
        exam_id:
          rObj.exam_id && rObj.exam_id.toUpperCase() !== 'AUTO'
            ? rObj.exam_id
            : `DE_${Date.now().toString(36).toUpperCase()}`,
        title: newTitle.trim() || rObj.title || `Đề kiểm tra Toán ${gradeNum}`,
        grade: Number(rObj.grade) || gradeNum,
        total_points: Number(rObj.total_points) || totalNum,
        questions: Array.isArray(rObj.questions)
          ? (rObj.questions as QuestionRubric[])
          : [],
        updated_at: new Date().toISOString(),
      };

      await saveLocalExam(generatedExam);
      setNewTitle('');
      setExamTextInput('');
      setExamPages([]);
      await reloadAll();
      onDataChanged();
      Alert.alert(
        'Đã tạo Đề & Barem thành công',
        `Đã lưu "${generatedExam.title}" (${generatedExam.questions.length} câu • ${generatedExam.total_points}đ) vào máy.`,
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
        const msg =
          err instanceof Error
            ? err.message
            : 'Không thể trích xuất Barem bằng AI. Bạn cũng có thể bấm "Lưu Đề Nhanh" để tạo thủ công.';
        Alert.alert('Lỗi trích xuất Barem', msg);
      }
    } finally {
      setExtractingRubric(false);
    }
  };

  const handleCreateManualExam = async () => {
    const titleClean = newTitle.trim();
    if (!titleClean) {
      Alert.alert('Thiếu tiêu đề', 'Vui lòng nhập tiêu đề Đề kiểm tra.');
      return;
    }
    const gradeNum = Math.min(12, Math.max(1, Number(newGrade) || 9));
    const totalNum = Math.max(1, Number(newTotalPoints.replace(',', '.')) || 10);

    const manualExam: ExamRubric = {
      exam_id: `DE_${Date.now().toString(36).toUpperCase()}`,
      title: titleClean,
      grade: gradeNum,
      total_points: totalNum,
      questions: examTextInput.trim()
        ? [
            {
              question_id: 'Câu 1',
              question_text: examTextInput.trim(),
              max_score: totalNum,
              allow_error_propagation: true,
              criteria: [
                {
                  criterion_id: 'C1',
                  name: 'Trình bày lời giải và kết quả đúng',
                  description: examTextInput.trim(),
                  max_points: totalNum,
                },
              ],
            },
          ]
        : [],
      updated_at: new Date().toISOString(),
    };

    await saveLocalExam(manualExam);
    setNewTitle('');
    setExamTextInput('');
    setExamPages([]);
    await reloadAll();
    onDataChanged();
  };

  const openEditExamModal = (ex: ExamRubric) => {
    setEditingExam(ex);
    setEditExamTitle(ex.title);
    setEditExamGrade(String(ex.grade));
    setEditExamTotalPoints(String(ex.total_points));
  };

  const handleSaveEditedExam = async () => {
    if (!editingExam) return;
    const updated: ExamRubric = {
      ...editingExam,
      title: editExamTitle.trim() || editingExam.title,
      grade: Math.min(12, Math.max(1, Number(editExamGrade) || editingExam.grade)),
      total_points: Math.max(
        0.5,
        Number(editExamTotalPoints.replace(',', '.')) || editingExam.total_points,
      ),
      updated_at: new Date().toISOString(),
    };
    await saveLocalExam(updated);
    setEditingExam(null);
    await reloadAll();
    onDataChanged();
  };

  const handleDeleteExam = (ex: ExamRubric) => {
    if (ex.exam_id.toUpperCase() === 'AUTO') {
      Alert.alert('Đề mặc định hệ thống', 'Không thể xóa chế độ chấm tự động AUTO.');
      return;
    }
    Alert.alert('Xóa đề thi & barem?', `Bạn muốn xóa đề "${ex.title}" khỏi máy?`, [
      { text: 'Hủy', style: 'cancel' },
      {
        text: 'Xóa đề',
        style: 'destructive',
        onPress: async () => {
          await deleteLocalExam(ex.exam_id);
          await reloadAll();
          onDataChanged();
        },
      },
    ]);
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      {/* Segmented Sub-Tab Switcher */}
      <View
        style={[
          styles.segmentedWrap,
          { backgroundColor: colors.card },
          getFloatingCardShadow(colors.mode),
        ]}
      >
        <TouchableOpacity
          onPress={() => setSubTab('submissions')}
          style={[
            styles.segmentBtn,
            subTab === 'submissions' ? { backgroundColor: colors.primary } : null,
          ]}
        >
          <Text
            style={[
              styles.segmentText,
              { color: subTab === 'submissions' ? '#FFFFFF' : colors.textSecondary },
            ]}
          >
            📄 Bài chấm ({submissions.length})
          </Text>
        </TouchableOpacity>

        <TouchableOpacity
          onPress={() => setSubTab('exams')}
          style={[
            styles.segmentBtn,
            subTab === 'exams' ? { backgroundColor: colors.primary } : null,
          ]}
        >
          <Text
            style={[
              styles.segmentText,
              { color: subTab === 'exams' ? '#FFFFFF' : colors.textSecondary },
            ]}
          >
            📚 Đề & Barem ({exams.length})
          </Text>
        </TouchableOpacity>
      </View>

      <ScrollView
        style={styles.scroll}
        contentContainerStyle={styles.scrollContent}
        keyboardShouldPersistTaps="handled"
        showsVerticalScrollIndicator={false}
      >
        {subTab === 'submissions' ? (
          <>
            {/* Nút nổi bật Xuất Excel gửi Zalo */}
            <TouchableOpacity
              activeOpacity={0.85}
              disabled={exportingExcel}
              onPress={handleExportExcel}
              style={[
                styles.excelHeroBtn,
                { backgroundColor: colors.green },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              {exportingExcel ? (
                <ActivityIndicator size="small" color="#FFFFFF" />
              ) : (
                <Text style={styles.excelHeroIcon}>📊</Text>
              )}
              <View style={styles.excelHeroBody}>
                <Text style={styles.excelHeroTitle}>
                  Xuất Excel (.xlsx) gửi Zalo
                </Text>
                <Text style={styles.excelHeroSub}>
                  {selectedIds.length > 0
                    ? `Đang chọn ${selectedIds.length} bài chấm để xuất bảng điểm`
                    : `Xuất toàn bộ ${filteredSubmissions.length} bài đang lọc ra bảng điểm chuẩn`}
                </Text>
              </View>
            </TouchableOpacity>

            {/* Bộ tìm kiếm & lọc trạng thái */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <TextInput
                value={searchQuery}
                onChangeText={setSearchQuery}
                placeholder="🔍 Tìm tên học sinh, mã đề, lời phê..."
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

              <ScrollView
                horizontal
                showsHorizontalScrollIndicator={false}
                contentContainerStyle={styles.filterPillsRow}
              >
                {(
                  [
                    { key: 'ALL', label: 'Tất cả' },
                    { key: 'FLAGGED_REVIEW', label: 'Cần xem lại' },
                    { key: 'APPROVED', label: 'Đã duyệt' },
                    { key: 'GRADED_DRAFT', label: 'Bản nháp AI' },
                  ] as const
                ).map((f) => {
                  const active = statusFilter === f.key;
                  return (
                    <TouchableOpacity
                      key={f.key}
                      onPress={() => setStatusFilter(f.key)}
                      style={[
                        styles.filterPill,
                        {
                          backgroundColor: active ? colors.primarySoft : colors.cardSoft,
                          borderColor: active ? colors.primary : colors.border,
                        },
                      ]}
                    >
                      <Text
                        style={[
                          styles.filterPillText,
                          { color: active ? colors.primary : colors.textSecondary },
                        ]}
                      >
                        {f.label}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </ScrollView>

              {/* Thanh công cụ chọn nhiều & xóa hàng loạt */}
              {filteredSubmissions.length > 0 ? (
                <View style={[styles.bulkBar, { borderTopColor: colors.border }]}>
                  <TouchableOpacity onPress={handleSelectAllFiltered}>
                    <Text style={[styles.bulkSelectText, { color: colors.primary }]}>
                      {selectedIds.length === filteredSubmissions.length
                        ? '☑ Bỏ chọn tất cả'
                        : `☐ Chọn tất cả (${filteredSubmissions.length})`}
                    </Text>
                  </TouchableOpacity>

                  {selectedIds.length > 0 ? (
                    <TouchableOpacity
                      onPress={handleBulkDelete}
                      style={[styles.bulkDeleteBtn, { backgroundColor: colors.rose }]}
                    >
                      <Text style={styles.bulkDeleteText}>
                        🗑️ Xóa hàng loạt ({selectedIds.length})
                      </Text>
                    </TouchableOpacity>
                  ) : null}
                </View>
              ) : null}
            </View>

            {/* Danh sách bài chấm */}
            {filteredSubmissions.length === 0 ? (
              <View
                style={[
                  styles.emptyBox,
                  { backgroundColor: colors.card },
                  getFloatingCardShadow(colors.mode),
                ]}
              >
                <Text style={[styles.emptyTitle, { color: colors.text }]}>
                  Chưa có bài chấm phù hợp
                </Text>
                <Text style={[styles.emptySub, { color: colors.textSecondary }]}>
                  Mọi bài tự luận sau khi chấm sẽ tự động lưu bền vững trên máy tại đây.
                </Text>
              </View>
            ) : (
              filteredSubmissions.map((sub) => {
                const checked = selectedIds.includes(sub.submission_id);
                const stColor =
                  sub.status === 'APPROVED'
                    ? colors.green
                    : sub.status === 'FLAGGED_REVIEW'
                    ? colors.rose
                    : colors.primary;
                const stText =
                  sub.status === 'APPROVED'
                    ? 'Đã duyệt'
                    : sub.status === 'FLAGGED_REVIEW'
                    ? 'Cần đối soát'
                    : 'Nháp AI';

                return (
                  <View
                    key={sub.submission_id}
                    style={[
                      styles.card,
                      { backgroundColor: colors.card },
                      getFloatingCardShadow(colors.mode),
                      checked ? { borderColor: colors.primary, borderWidth: 1.5 } : null,
                    ]}
                  >
                    <View style={styles.subTopRow}>
                      <TouchableOpacity
                        onPress={() => toggleSelectId(sub.submission_id)}
                        style={[
                          styles.checkbox,
                          {
                            backgroundColor: checked ? colors.primary : colors.inputBg,
                            borderColor: checked ? colors.primary : colors.borderStrong,
                          },
                        ]}
                      >
                        {checked ? <Text style={styles.checkMark}>✓</Text> : null}
                      </TouchableOpacity>

                      <TouchableOpacity
                        style={styles.subInfoCol}
                        onPress={() => onOpenSubmissionInReview(sub.submission_id)}
                      >
                        <Text style={[styles.subStudent, { color: colors.text }]}>
                          {sub.student_name}
                        </Text>
                        <Text
                          style={[styles.subExam, { color: colors.textSecondary }]}
                          numberOfLines={1}
                        >
                          {sub.exam_title}
                        </Text>
                      </TouchableOpacity>

                      <View style={styles.subScoreCol}>
                        <Text style={[styles.subScoreVal, { color: stColor }]}>
                          {sub.final_score}/{sub.total_points}đ
                        </Text>
                        <Text style={[styles.subStatusTag, { color: stColor }]}>
                          {stText}
                        </Text>
                      </View>
                    </View>

                    {sub.teacher_note ? (
                      <Text
                        style={[styles.subNote, { color: colors.textMuted }]}
                        numberOfLines={2}
                      >
                        💬 {sub.teacher_note}
                      </Text>
                    ) : null}

                    <View style={[styles.cardActions, { borderTopColor: colors.border }]}>
                      <TouchableOpacity
                        onPress={() => onOpenSubmissionInReview(sub.submission_id)}
                        style={[styles.actionChip, { backgroundColor: colors.primarySoft }]}
                      >
                        <Text style={[styles.actionChipText, { color: colors.primary }]}>
                          📝 Đối soát
                        </Text>
                      </TouchableOpacity>

                      <TouchableOpacity
                        onPress={() => openQuickEditSubmission(sub)}
                        style={[styles.actionChip, { backgroundColor: colors.cardSoft }]}
                      >
                        <Text style={[styles.actionChipText, { color: colors.text }]}>
                          ✏️ Sửa nhanh
                        </Text>
                      </TouchableOpacity>

                      <TouchableOpacity
                        onPress={() => handleDeleteSingleSubmission(sub)}
                        style={[styles.actionChip, { backgroundColor: colors.roseSoft }]}
                      >
                        <Text style={[styles.actionChipText, { color: colors.rose }]}>
                          🗑️ Xóa
                        </Text>
                      </TouchableOpacity>
                    </View>
                  </View>
                );
              })
            )}
          </>
        ) : (
          <>
            {/* Phân mục Đề & Barem: Tạo mới từ Ảnh đề hoặc Văn bản đề */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <Text style={[styles.sectionTitle, { color: colors.text }]}>
                ➕ Tạo Đề thi & Barem chấm mới
              </Text>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                Tiêu đề đề kiểm tra
              </Text>
              <TextInput
                value={newTitle}
                onChangeText={setNewTitle}
                placeholder="VD: Kiểm tra Giữa kỳ 1 Toán 9 — Đề A"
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

              <View style={styles.twoColRow}>
                <View style={styles.halfCol}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    Khối lớp (1–12)
                  </Text>
                  <TextInput
                    value={newGrade}
                    onChangeText={setNewGrade}
                    keyboardType="number-pad"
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

                <View style={styles.halfCol}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    Tổng điểm Barem
                  </Text>
                  <TextInput
                    value={newTotalPoints}
                    onChangeText={setNewTotalPoints}
                    keyboardType="decimal-pad"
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
              </View>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Cách 1: Chụp ảnh tờ đề thi / đáp án ({examPages.length} trang)
              </Text>
              <View style={styles.twoColRow}>
                <TouchableOpacity
                  onPress={handleCaptureExamPhoto}
                  style={[
                    styles.photoBtn,
                    { backgroundColor: colors.primarySoft, borderColor: colors.primary },
                  ]}
                >
                  <Text style={[styles.photoBtnText, { color: colors.primary }]}>
                    📸 Chụp ảnh đề thi
                  </Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handlePickExamPhotos}
                  style={[
                    styles.photoBtn,
                    { backgroundColor: colors.cardSoft, borderColor: colors.borderStrong },
                  ]}
                >
                  <Text style={[styles.photoBtnText, { color: colors.text }]}>
                    🖼️ Chọn ảnh đề
                  </Text>
                </TouchableOpacity>
              </View>

              {examPages.length > 0 ? (
                <ScrollView
                  horizontal
                  showsHorizontalScrollIndicator={false}
                  contentContainerStyle={styles.examPagesRow}
                >
                  {examPages.map((ep, idx) => (
                    <View key={ep.id} style={styles.examThumbBox}>
                      <Image source={{ uri: ep.uri }} style={styles.examThumbImg} />
                      <TouchableOpacity
                        onPress={() =>
                          setExamPages((prev) => prev.filter((item) => item.id !== ep.id))
                        }
                        style={[styles.examThumbRemove, { backgroundColor: colors.rose }]}
                      >
                        <Text style={styles.examThumbRemoveText}>✕</Text>
                      </TouchableOpacity>
                      <Text style={[styles.examThumbCaption, { color: colors.textMuted }]}>
                        Tr.{idx + 1}
                      </Text>
                    </View>
                  ))}
                </ScrollView>
              ) : null}

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Cách 2: Dán văn bản đề bài / hướng dẫn chấm
              </Text>
              <TextInput
                value={examTextInput}
                onChangeText={setExamTextInput}
                placeholder="Dán nội dung câu hỏi và thang điểm từng ý vào đây..."
                placeholderTextColor={colors.textMuted}
                multiline
                style={[
                  styles.textarea,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <View style={styles.examSubmitRow}>
                <TouchableOpacity
                  disabled={extractingRubric}
                  onPress={handleExtractRubricAi}
                  style={[
                    styles.extractAiBtn,
                    { backgroundColor: colors.accent, opacity: extractingRubric ? 0.75 : 1 },
                  ]}
                >
                  {extractingRubric ? (
                    <ActivityIndicator size="small" color="#3A2600" />
                  ) : (
                    <Text style={styles.extractAiText}>✨ AI Tạo Barem Chuẩn</Text>
                  )}
                </TouchableOpacity>

                <TouchableOpacity
                  disabled={extractingRubric}
                  onPress={handleCreateManualExam}
                  style={[
                    styles.manualExamBtn,
                    { backgroundColor: colors.cardSoft, borderColor: colors.borderStrong },
                  ]}
                >
                  <Text style={[styles.manualExamText, { color: colors.text }]}>
                    Lưu Đề Nhanh
                  </Text>
                </TouchableOpacity>
              </View>
            </View>

            {/* Danh sách Đề & Barem trên máy */}
            {exams.map((ex) => {
              const isAuto = ex.exam_id.toUpperCase() === 'AUTO';
              return (
                <View
                  key={ex.exam_id}
                  style={[
                    styles.card,
                    { backgroundColor: colors.card },
                    getFloatingCardShadow(colors.mode),
                  ]}
                >
                  <View style={styles.examHeaderRow}>
                    <View style={styles.examInfoCol}>
                      <Text style={[styles.examCardTitle, { color: colors.text }]}>
                        {ex.title}
                      </Text>
                      <Text style={[styles.examCardMeta, { color: colors.textSecondary }]}>
                        Mã: {ex.exam_id} • Khối {ex.grade} • Tổng {ex.total_points}đ •{' '}
                        {isAuto ? 'Tự động chia ý' : `${ex.questions.length} câu`}
                      </Text>
                    </View>
                    {isAuto ? (
                      <View style={[styles.lockedPill, { backgroundColor: colors.primarySoft }]}>
                        <Text style={[styles.lockedPillText, { color: colors.primary }]}>
                          🔒 Hệ thống
                        </Text>
                      </View>
                    ) : null}
                  </View>

                  {!isAuto ? (
                    <View style={[styles.cardActions, { borderTopColor: colors.border }]}>
                      <TouchableOpacity
                        onPress={() => openEditExamModal(ex)}
                        style={[styles.actionChip, { backgroundColor: colors.cardSoft }]}
                      >
                        <Text style={[styles.actionChipText, { color: colors.text }]}>
                          ✏️ Sửa tiêu đề / khối
                        </Text>
                      </TouchableOpacity>
                      <TouchableOpacity
                        onPress={() => handleDeleteExam(ex)}
                        style={[styles.actionChip, { backgroundColor: colors.roseSoft }]}
                      >
                        <Text style={[styles.actionChipText, { color: colors.rose }]}>
                          🗑️ Xóa đề
                        </Text>
                      </TouchableOpacity>
                    </View>
                  ) : null}
                </View>
              );
            })}
          </>
        )}
      </ScrollView>

      {/* Modal Sửa nhanh Bài chấm */}
      <Modal
        visible={Boolean(editingSub)}
        transparent
        animationType="fade"
        onRequestClose={() => setEditingSub(null)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View
            style={[
              styles.modalCard,
              { backgroundColor: colors.card },
              getFloatingCardShadow(colors.mode),
            ]}
          >
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <View style={styles.modalHeaderRow}>
                <Text style={[styles.modalTitle, { color: colors.text, marginBottom: 0 }]}>
                  Sửa nhanh bài chấm
                </Text>
                <TouchableOpacity
                  onPress={() => Keyboard.dismiss()}
                  style={[styles.kbDismissPill, { backgroundColor: colors.primarySoft }]}
                >
                  <Text style={[styles.kbDismissText, { color: colors.primary }]}>
                    Xong / Ẩn phím
                  </Text>
                </TouchableOpacity>
              </View>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 12 }]}>
                Họ và tên học sinh
              </Text>
              <TextInput
                value={editStudentName}
                onChangeText={setEditStudentName}
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Điểm chốt (Tối đa {editingSub?.total_points ?? 10}đ)
              </Text>
              <TextInput
                value={editFinalScore}
                onChangeText={setEditFinalScore}
                keyboardType="decimal-pad"
                returnKeyType="done"
                onSubmitEditing={() => Keyboard.dismiss()}
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Trạng thái
              </Text>
              <View style={styles.statusSelectRow}>
                {(
                  [
                    { k: 'APPROVED', l: 'Đã duyệt' },
                    { k: 'GRADED_DRAFT', l: 'Nháp AI' },
                    { k: 'FLAGGED_REVIEW', l: 'Cần xem' },
                  ] as const
                ).map((opt) => (
                  <TouchableOpacity
                    key={opt.k}
                    onPress={() => setEditStatus(opt.k)}
                    style={[
                      styles.statusOptBtn,
                      {
                        backgroundColor:
                          editStatus === opt.k ? colors.primarySoft : colors.cardSoft,
                        borderColor:
                          editStatus === opt.k ? colors.primary : colors.border,
                      },
                    ]}
                  >
                    <Text
                      style={{
                        fontSize: 12,
                        fontWeight: '700',
                        color: editStatus === opt.k ? colors.primary : colors.textSecondary,
                      }}
                    >
                      {opt.l}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Lời phê / Ghi chú
              </Text>
              <TextInput
                value={editTeacherNote}
                onChangeText={setEditTeacherNote}
                multiline
                style={[
                  styles.textareaSmall,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <View style={styles.modalBtnRow}>
                <TouchableOpacity
                  onPress={() => setEditingSub(null)}
                  style={[styles.modalCancelBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleSaveQuickEditSubmission}
                  style={[styles.modalSaveBtn, { backgroundColor: colors.primary }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Lưu thay đổi</Text>
                </TouchableOpacity>
              </View>
            </ScrollView>
          </View>
        </KeyboardAvoidingView>
      </Modal>

      {/* Modal Sửa Đề thi */}
      <Modal
        visible={Boolean(editingExam)}
        transparent
        animationType="fade"
        onRequestClose={() => setEditingExam(null)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View
            style={[
              styles.modalCard,
              { backgroundColor: colors.card },
              getFloatingCardShadow(colors.mode),
            ]}
          >
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <View style={styles.modalHeaderRow}>
                <Text style={[styles.modalTitle, { color: colors.text, marginBottom: 0 }]}>
                  Cập nhật thông tin Đề thi
                </Text>
                <TouchableOpacity
                  onPress={() => Keyboard.dismiss()}
                  style={[styles.kbDismissPill, { backgroundColor: colors.primarySoft }]}
                >
                  <Text style={[styles.kbDismissText, { color: colors.primary }]}>
                    Xong / Ẩn phím
                  </Text>
                </TouchableOpacity>
              </View>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 12 }]}>
                Tiêu đề đề thi
              </Text>
              <TextInput
                value={editExamTitle}
                onChangeText={setEditExamTitle}
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <View style={[styles.twoColRow, { marginTop: 10 }]}>
                <View style={styles.halfCol}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    Khối lớp
                  </Text>
                  <TextInput
                    value={editExamGrade}
                    onChangeText={setEditExamGrade}
                    keyboardType="number-pad"
                    returnKeyType="done"
                    onSubmitEditing={() => Keyboard.dismiss()}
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
                <View style={styles.halfCol}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    Tổng điểm
                  </Text>
                  <TextInput
                    value={editExamTotalPoints}
                    onChangeText={setEditExamTotalPoints}
                    keyboardType="decimal-pad"
                    returnKeyType="done"
                    onSubmitEditing={() => Keyboard.dismiss()}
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
              </View>

              <View style={styles.modalBtnRow}>
                <TouchableOpacity
                  onPress={() => setEditingExam(null)}
                  style={[styles.modalCancelBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleSaveEditedExam}
                  style={[styles.modalSaveBtn, { backgroundColor: colors.primary }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Lưu đề thi</Text>
                </TouchableOpacity>
              </View>
            </ScrollView>
          </View>
        </KeyboardAvoidingView>
      </Modal>
    </KeyboardAvoidingView>
  );
};

const styles = StyleSheet.create({
  container: {
    flex: 1,
  },
  segmentedWrap: {
    marginHorizontal: 12,
    marginBottom: 10,
    padding: 4,
    borderRadius: 14,
    flexDirection: 'row',
    gap: 4,
  },
  segmentBtn: {
    flex: 1,
    paddingVertical: 9,
    borderRadius: 11,
    alignItems: 'center',
  },
  segmentText: {
    fontSize: 13,
    fontWeight: '800',
  },
  scroll: {
    flex: 1,
  },
  scrollContent: {
    paddingHorizontal: 12,
    paddingBottom: 30,
    gap: 11,
  },
  excelHeroBtn: {
    borderRadius: 18,
    padding: 14,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  excelHeroIcon: {
    fontSize: 26,
  },
  excelHeroBody: {
    flex: 1,
  },
  excelHeroTitle: {
    color: '#FFFFFF',
    fontSize: 15,
    fontWeight: '900',
  },
  excelHeroSub: {
    color: 'rgba(255, 255, 255, 0.9)',
    fontSize: 11,
    marginTop: 2,
    fontWeight: '600',
  },
  card: {
    borderRadius: 18,
    padding: 14,
  },
  input: {
    height: 42,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 12,
    fontSize: 13,
  },
  filterPillsRow: {
    gap: 7,
    marginTop: 10,
  },
  filterPill: {
    paddingHorizontal: 11,
    paddingVertical: 6,
    borderRadius: 999,
    borderWidth: 1,
  },
  filterPillText: {
    fontSize: 12,
    fontWeight: '700',
  },
  bulkBar: {
    marginTop: 10,
    paddingTop: 10,
    borderTopWidth: StyleSheet.hairlineWidth,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  bulkSelectText: {
    fontSize: 12,
    fontWeight: '800',
  },
  bulkDeleteBtn: {
    paddingHorizontal: 11,
    paddingVertical: 6,
    borderRadius: 9,
  },
  bulkDeleteText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  emptyBox: {
    borderRadius: 18,
    padding: 22,
    alignItems: 'center',
  },
  emptyTitle: {
    fontSize: 15,
    fontWeight: '800',
    marginBottom: 4,
  },
  emptySub: {
    fontSize: 12,
    textAlign: 'center',
    lineHeight: 18,
  },
  subTopRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
  },
  checkbox: {
    width: 22,
    height: 22,
    borderRadius: 6,
    borderWidth: 1.5,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checkMark: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '900',
  },
  subInfoCol: {
    flex: 1,
  },
  subStudent: {
    fontSize: 15,
    fontWeight: '800',
  },
  subExam: {
    fontSize: 12,
    marginTop: 2,
  },
  subScoreCol: {
    alignItems: 'flex-end',
  },
  subScoreVal: {
    fontSize: 16,
    fontWeight: '900',
  },
  subStatusTag: {
    fontSize: 10,
    fontWeight: '800',
    marginTop: 2,
  },
  subNote: {
    fontSize: 12,
    marginTop: 8,
    fontStyle: 'italic',
  },
  cardActions: {
    marginTop: 10,
    paddingTop: 9,
    borderTopWidth: StyleSheet.hairlineWidth,
    flexDirection: 'row',
    gap: 8,
  },
  actionChip: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 9,
  },
  actionChipText: {
    fontSize: 12,
    fontWeight: '700',
  },
  sectionTitle: {
    fontSize: 15,
    fontWeight: '800',
    marginBottom: 10,
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 5,
  },
  twoColRow: {
    flexDirection: 'row',
    gap: 10,
    marginTop: 8,
  },
  halfCol: {
    flex: 1,
  },
  photoBtn: {
    flex: 1,
    paddingVertical: 10,
    borderRadius: 11,
    borderWidth: 1,
    alignItems: 'center',
  },
  photoBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  examPagesRow: {
    gap: 8,
    marginTop: 10,
  },
  examThumbBox: {
    width: 72,
    alignItems: 'center',
    position: 'relative',
  },
  examThumbImg: {
    width: 68,
    height: 84,
    borderRadius: 8,
  },
  examThumbRemove: {
    position: 'absolute',
    top: -4,
    right: 0,
    width: 20,
    height: 20,
    borderRadius: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  examThumbRemoveText: {
    color: '#FFFFFF',
    fontSize: 10,
    fontWeight: '900',
  },
  examThumbCaption: {
    fontSize: 10,
    marginTop: 2,
  },
  textarea: {
    minHeight: 84,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 11,
    paddingVertical: 8,
    fontSize: 13,
    textAlignVertical: 'top',
  },
  textareaSmall: {
    minHeight: 62,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 11,
    paddingVertical: 8,
    fontSize: 13,
    textAlignVertical: 'top',
  },
  examSubmitRow: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 12,
  },
  extractAiBtn: {
    flex: 1,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  extractAiText: {
    color: '#3A2600',
    fontSize: 13,
    fontWeight: '900',
  },
  manualExamBtn: {
    paddingHorizontal: 14,
    height: 44,
    borderRadius: 12,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  manualExamText: {
    fontSize: 12,
    fontWeight: '700',
  },
  examHeaderRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    gap: 8,
  },
  examInfoCol: {
    flex: 1,
  },
  examCardTitle: {
    fontSize: 14,
    fontWeight: '800',
  },
  examCardMeta: {
    fontSize: 12,
    marginTop: 3,
  },
  lockedPill: {
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 999,
  },
  lockedPillText: {
    fontSize: 10,
    fontWeight: '800',
  },
  modalBackdrop: {
    flex: 1,
    justifyContent: 'center',
    padding: 16,
  },
  modalCard: {
    borderRadius: 20,
    padding: 18,
    maxHeight: '88%',
  },
  modalHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  kbDismissPill: {
    paddingHorizontal: 9,
    paddingVertical: 4,
    borderRadius: 8,
  },
  kbDismissText: {
    fontSize: 11,
    fontWeight: '800',
  },
  modalTitle: {
    fontSize: 16,
    fontWeight: '800',
    marginBottom: 12,
  },
  statusSelectRow: {
    flexDirection: 'row',
    gap: 6,
  },
  statusOptBtn: {
    flex: 1,
    paddingVertical: 8,
    borderRadius: 9,
    borderWidth: 1,
    alignItems: 'center',
  },
  modalBtnRow: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    gap: 8,
    marginTop: 16,
  },
  modalCancelBtn: {
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderRadius: 11,
  },
  modalSaveBtn: {
    paddingHorizontal: 18,
    paddingVertical: 10,
    borderRadius: 11,
  },
});
