import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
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
import { getSavedCaptureTipsHidden } from '../core/deviceIdentity';
import { listLocalExams, listLocalSubmissions } from '../core/localDb';
import {
  GUIDE_FAQ_CATEGORIES,
  GUIDE_FAQ_ITEMS,
  GUIDE_TOUR_STEPS,
  buildQuickStartChecklist,
  filterGuideFaqItems,
  type GuideFaqCategory,
  type GuideFaqItem,
  type GuideTargetTab,
  type GuideTourStep,
  type QuickStartChecklistItem,
} from '../services/userGuideData';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export type GuideSubTab = 'tour' | 'handbook' | 'checklist';

export interface UserGuideModalProps {
  visible: boolean;
  isFirstRun?: boolean;
  initialTab?: GuideSubTab;
  colors: ThemeColors;
  connectionConfigured: boolean;
  refreshTick: number;
  onClose: (markCompleted?: boolean) => void;
  onNavigateTab: (
    tab: GuideTargetTab,
    options?: { crudSubTab?: 'submissions' | 'exams' },
  ) => void;
  onLoadSampleSubmission: () => Promise<void>;
  onResetCaptureTips?: () => Promise<void>;
}

const SUB_TABS: ReadonlyArray<{ id: GuideSubTab; label: string }> = [
  { id: 'tour', label: '✨ Lộ trình' },
  { id: 'handbook', label: '📖 Cẩm nang A–Z' },
  { id: 'checklist', label: '🚀 Bắt đầu nhanh' },
];

export const UserGuideModal: React.FC<UserGuideModalProps> = ({
  visible,
  isFirstRun = false,
  initialTab = 'tour',
  colors,
  connectionConfigured,
  refreshTick,
  onClose,
  onNavigateTab,
  onLoadSampleSubmission,
  onResetCaptureTips,
}) => {
  const insets = useSafeAreaInsets();

  const [activeSubTab, setActiveSubTab] = useState<GuideSubTab>(initialTab);
  const [stepIdx, setStepIdx] = useState<number>(0);
  const [loadingSample, setLoadingSample] = useState<boolean>(false);

  // Tab 2: Handbook search & category filter
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [selectedCategory, setSelectedCategory] = useState<GuideFaqCategory | 'all'>('all');
  const [searchFocused, setSearchFocused] = useState<boolean>(false);
  const [expandedIds, setExpandedIds] = useState<string[]>(
    GUIDE_FAQ_ITEMS[0] ? [GUIDE_FAQ_ITEMS[0].id] : [],
  );
  const [tipsHiddenOnCapture, setTipsHiddenOnCapture] = useState<boolean>(false);
  const [tipsResetNotice, setTipsResetNotice] = useState<string>('');

  // Tab 3: Quick-start checklist
  const [totalSubmissions, setTotalSubmissions] = useState<number>(0);
  const [checklistState, setChecklistState] = useState<{
    items: QuickStartChecklistItem[];
    completedCount: number;
    totalCount: number;
    percent: number;
  }>(() =>
    buildQuickStartChecklist({
      connectionConfigured,
      totalExams: 0,
      totalSubmissions: 0,
      approvedSubmissions: 0,
    }),
  );

  useEffect(() => {
    if (visible) {
      setActiveSubTab(initialTab || 'tour');
      setStepIdx(0);
      setTipsResetNotice('');
    }
  }, [visible, initialTab]);

  const refreshChecklistAndTips = useCallback(async () => {
    try {
      const [exams, submissions, tipsHidden] = await Promise.all([
        listLocalExams(),
        listLocalSubmissions(),
        getSavedCaptureTipsHidden(),
      ]);
      const safeExams = Array.isArray(exams) ? exams : [];
      const safeSubs = Array.isArray(submissions) ? submissions : [];
      const approvedCount = safeSubs.filter((s) => s.status === 'APPROVED').length;

      setTotalSubmissions(safeSubs.length);
      setTipsHiddenOnCapture(Boolean(tipsHidden));
      setChecklistState(
        buildQuickStartChecklist({
          connectionConfigured,
          totalExams: safeExams.length,
          totalSubmissions: safeSubs.length,
          approvedSubmissions: approvedCount,
        }),
      );
    } catch {
      setChecklistState(
        buildQuickStartChecklist({
          connectionConfigured,
          totalExams: 0,
          totalSubmissions: 0,
          approvedSubmissions: 0,
        }),
      );
    }
  }, [connectionConfigured]);

  useEffect(() => {
    if (visible) {
      refreshChecklistAndTips();
    }
  }, [visible, refreshTick, refreshChecklistAndTips]);

  const filteredFaqItems = filterGuideFaqItems(searchQuery, selectedCategory);

  useEffect(() => {
    const matches = filterGuideFaqItems(searchQuery, selectedCategory);
    if (searchQuery.trim().length > 0) {
      setExpandedIds(matches[0] ? [matches[0].id] : []);
    } else if (matches.length > 0 && expandedIds.length === 0) {
      setExpandedIds([matches[0].id]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchQuery, selectedCategory]);

  const toggleAccordion = (id: string) => {
    setExpandedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const handleTriggerSample = async () => {
    if (loadingSample) return;
    setLoadingSample(true);
    try {
      await onLoadSampleSubmission();
      onClose(true);
    } finally {
      setLoadingSample(false);
    }
  };

  const handleJumpToTab = (
    tab: GuideTargetTab,
    options?: { crudSubTab?: 'submissions' | 'exams' },
  ) => {
    onNavigateTab(tab, options);
    onClose(true);
  };

  const handleResetTipsPress = async () => {
    if (!onResetCaptureTips) return;
    await onResetCaptureTips();
    setTipsHiddenOnCapture(false);
    setTipsResetNotice('Đã bật lại thẻ Khởi động nhanh & Mẹo chụp trên màn Chấm bài.');
  };

  const totalSteps = GUIDE_TOUR_STEPS.length || 5;
  const safeStepIdx = Math.min(Math.max(0, stepIdx), Math.max(0, totalSteps - 1));
  const currentStep = GUIDE_TOUR_STEPS[safeStepIdx];
  const isLastStep = safeStepIdx >= totalSteps - 1;
  const accentTextOnSoft = colors.mode === 'dark' ? colors.accent : colors.accentInk;

  return (
    <Modal
      visible={visible}
      animationType="slide"
      transparent
      statusBarTranslucent
      onRequestClose={() => onClose(true)}
    >
      <KeyboardAvoidingView
        style={[
          styles.modalRoot,
          {
            backgroundColor: colors.bg,
            paddingTop: Math.max(insets.top, 10),
            paddingBottom: Math.max(insets.bottom, 10),
          },
        ]}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        {/* Top Floating Header */}
        <View
          style={[
            styles.headerCard,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.headerTextCol}>
            <Text style={[styles.headerTitle, { color: colors.text }]} numberOfLines={1}>
              {isFirstRun ? '👋 Chào mừng tới EduMark AI!' : '🎓 Cẩm nang EduMark AI'}
            </Text>
            <Text style={[styles.headerSubtitle, { color: colors.textSecondary }]} numberOfLines={1}>
              Nắm trọn toàn bộ tính năng chỉ trong 1 phút
            </Text>
          </View>

          <TouchableOpacity
            activeOpacity={0.78}
            onPress={() => onClose(true)}
            accessibilityLabel={isFirstRun ? 'Bỏ qua hướng dẫn' : 'Đóng cẩm nang'}
            style={[
              styles.closeBtn,
              {
                backgroundColor: colors.cardSoft,
                borderColor: colors.border,
              },
            ]}
          >
            <Text style={[styles.closeBtnText, { color: colors.textSecondary }]}>
              {isFirstRun ? 'Bỏ qua' : 'Đóng ✕'}
            </Text>
          </TouchableOpacity>
        </View>

        {/* 3 Segmented Sub-Tabs */}
        <View
          style={[
            styles.segmentedBar,
            {
              backgroundColor: colors.card,
              borderColor: colors.border,
            },
          ]}
        >
          {SUB_TABS.map((tab) => {
            const active = activeSubTab === tab.id;
            return (
              <TouchableOpacity
                key={tab.id}
                activeOpacity={0.82}
                onPress={() => {
                  Keyboard.dismiss();
                  setActiveSubTab(tab.id);
                }}
                style={[
                  styles.segmentBtn,
                  active ? { backgroundColor: colors.primary } : null,
                ]}
              >
                <Text
                  style={[
                    styles.segmentBtnText,
                    {
                      color: active ? '#FFFFFF' : colors.textSecondary,
                      fontWeight: active ? '800' : '600',
                    },
                  ]}
                  numberOfLines={1}
                >
                  {tab.label}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>

        {/* TAB 1: LỘ TRÌNH 5 BƯỚC */}
        {activeSubTab === 'tour' && currentStep ? (
          <View style={styles.tabViewport}>
            {/* Step Progress Row */}
            <View style={styles.stepProgressRow}>
              <Text style={[styles.stepCounterText, { color: colors.textSecondary }]}>
                Bước {currentStep.stepNumber} / {totalSteps}
              </Text>
              <View style={styles.stepDotsRow}>
                {GUIDE_TOUR_STEPS.map((step: GuideTourStep, idx: number) => {
                  const isCurrent = idx === safeStepIdx;
                  const isPassed = idx < safeStepIdx;
                  return (
                    <TouchableOpacity
                      key={step.id}
                      activeOpacity={0.8}
                      onPress={() => setStepIdx(idx)}
                      accessibilityLabel={`Chuyển tới bước ${step.stepNumber}`}
                      style={[
                        styles.stepPillDot,
                        {
                          width: isCurrent ? 34 : 24,
                          backgroundColor: isCurrent
                            ? colors.primary
                            : isPassed
                            ? colors.primarySoft
                            : colors.card,
                          borderColor: isCurrent ? colors.primary : colors.border,
                        },
                      ]}
                    >
                      <Text
                        style={[
                          styles.stepPillDotText,
                          {
                            color: isCurrent
                              ? '#FFFFFF'
                              : isPassed
                              ? colors.primary
                              : colors.textMuted,
                          },
                        ]}
                      >
                        {step.stepNumber}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </View>
            </View>

            <ScrollView
              style={styles.scrollBody}
              contentContainerStyle={styles.scrollContent}
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <View
                style={[
                  styles.heroCard,
                  { backgroundColor: colors.card },
                  getFloatingCardShadow(colors.mode),
                ]}
              >
                {/* Icon & Badge Row */}
                <View style={styles.heroBadgeRow}>
                  <View
                    style={[
                      styles.heroIconWrap,
                      { backgroundColor: colors.primarySoft },
                    ]}
                  >
                    <Text style={styles.heroIconEmoji}>{currentStep.icon}</Text>
                  </View>
                  <View
                    style={[
                      styles.heroBadgePill,
                      { backgroundColor: colors.primarySoft },
                    ]}
                  >
                    <Text style={[styles.heroBadgeText, { color: colors.primary }]}>
                      {currentStep.badge}
                    </Text>
                  </View>
                </View>

                <Text style={[styles.heroTitle, { color: colors.text }]}>
                  {currentStep.title}
                </Text>
                <Text style={[styles.heroSubtitle, { color: colors.textSecondary }]}>
                  {currentStep.subtitle}
                </Text>

                {/* Highlights Checklist */}
                <View style={styles.highlightsWrap}>
                  {currentStep.highlights.map((hl: string, idx: number) => (
                    <View
                      key={`${currentStep.id}_hl_${idx}`}
                      style={[
                        styles.highlightItem,
                        {
                          backgroundColor: colors.cardSoft,
                          borderColor: colors.border,
                        },
                      ]}
                    >
                      <View
                        style={[
                          styles.highlightIndexCircle,
                          { backgroundColor: colors.primarySoft },
                        ]}
                      >
                        <Text style={[styles.highlightIndexText, { color: colors.primary }]}>
                          {idx + 1}
                        </Text>
                      </View>
                      <Text style={[styles.highlightText, { color: colors.text }]}>
                        {hl}
                      </Text>
                    </View>
                  ))}
                </View>

                {/* Pro-Tip Callout */}
                <View
                  style={[
                    styles.proTipBox,
                    {
                      backgroundColor: colors.accentSoft,
                      borderColor: colors.accent,
                    },
                  ]}
                >
                  <Text style={[styles.proTipLabel, { color: accentTextOnSoft }]}>
                    💡 Mẹo thực chiến:
                  </Text>
                  <Text style={[styles.proTipBody, { color: accentTextOnSoft }]}>
                    {currentStep.proTip}
                  </Text>
                </View>

                {/* Interactive Action Strip */}
                <View style={styles.actionStrip}>
                  {safeStepIdx === 0 ? (
                    <TouchableOpacity
                      activeOpacity={0.85}
                      disabled={loadingSample}
                      onPress={handleTriggerSample}
                      style={[
                        styles.samplePrimaryCta,
                        { backgroundColor: colors.accent },
                      ]}
                    >
                      {loadingSample ? (
                        <View style={styles.inlineRowCenter}>
                          <ActivityIndicator size="small" color="#3A2600" />
                          <Text style={styles.samplePrimaryCtaText}>
                            Đang nạp bài mẫu Toán 9...
                          </Text>
                        </View>
                      ) : (
                        <Text style={styles.samplePrimaryCtaText}>
                          🧪 Nạp Bài Mẫu & Xem Đối Soát Ngay (1 chạm)
                        </Text>
                      )}
                    </TouchableOpacity>
                  ) : null}

                  {safeStepIdx === 1 || safeStepIdx === 2 ? (
                    <TouchableOpacity
                      activeOpacity={0.82}
                      disabled={loadingSample}
                      onPress={handleTriggerSample}
                      style={[
                        styles.sampleSecondaryPill,
                        {
                          backgroundColor: colors.accentSoft,
                          borderColor: colors.accent,
                        },
                      ]}
                    >
                      {loadingSample ? (
                        <View style={styles.inlineRowCenter}>
                          <ActivityIndicator size="small" color={accentTextOnSoft} />
                          <Text style={[styles.sampleSecondaryPillText, { color: accentTextOnSoft }]}>
                            Đang mở bài mẫu...
                          </Text>
                        </View>
                      ) : (
                        <Text style={[styles.sampleSecondaryPillText, { color: accentTextOnSoft }]}>
                          🧪 Nạp Bài Mẫu & Xem Đối Soát Ngay (1 chạm)
                        </Text>
                      )}
                    </TouchableOpacity>
                  ) : null}

                  <TouchableOpacity
                    activeOpacity={0.82}
                    onPress={() =>
                      handleJumpToTab(
                        currentStep.targetTab,
                        currentStep.targetTab === 'crud'
                          ? { crudSubTab: 'submissions' }
                          : undefined,
                      )
                    }
                    style={[
                      styles.secondaryJumpBtn,
                      {
                        backgroundColor: colors.cardSoft,
                        borderColor: colors.primary,
                      },
                    ]}
                  >
                    <Text style={[styles.secondaryJumpBtnText, { color: colors.primary }]}>
                      {currentStep.ctaLabel}
                    </Text>
                  </TouchableOpacity>
                </View>
              </View>
            </ScrollView>

            {/* Bottom Navigation Footer */}
            <View
              style={[
                styles.tourFooterBar,
                {
                  backgroundColor: colors.card,
                  borderColor: colors.border,
                },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <TouchableOpacity
                activeOpacity={0.8}
                disabled={safeStepIdx === 0}
                onPress={() => setStepIdx((prev) => Math.max(0, prev - 1))}
                style={[
                  styles.navPrevBtn,
                  {
                    backgroundColor: colors.cardSoft,
                    borderColor: colors.border,
                    opacity: safeStepIdx === 0 ? 0.45 : 1,
                  },
                ]}
              >
                <Text style={[styles.navPrevBtnText, { color: colors.text }]}>
                  ← Trước
                </Text>
              </TouchableOpacity>

              <TouchableOpacity
                activeOpacity={0.85}
                onPress={() => {
                  if (isLastStep) {
                    onClose(true);
                  } else {
                    setStepIdx((prev) => Math.min(totalSteps - 1, prev + 1));
                  }
                }}
                style={[
                  styles.navNextBtn,
                  {
                    backgroundColor: isLastStep ? colors.green : colors.primary,
                  },
                ]}
              >
                <Text style={styles.navNextBtnText}>
                  {isLastStep ? 'Hoàn tất & Bắt đầu ✨' : 'Tiếp theo →'}
                </Text>
              </TouchableOpacity>
            </View>
          </View>
        ) : null}

        {/* TAB 2: CẨM NANG A-Z */}
        {activeSubTab === 'handbook' ? (
          <View style={styles.tabViewport}>
            {/* Search Input Card */}
            <View
              style={[
                styles.searchCard,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <View
                style={[
                  styles.searchInputWrap,
                  {
                    backgroundColor: colors.inputBg,
                    borderColor: searchFocused ? colors.primary : colors.border,
                  },
                ]}
              >
                <TextInput
                  value={searchQuery}
                  onChangeText={setSearchQuery}
                  onFocus={() => setSearchFocused(true)}
                  onBlur={() => setSearchFocused(false)}
                  placeholder="🔍 Tìm nhanh: gạch xóa, xuất excel, mã key, e009..."
                  placeholderTextColor={colors.textMuted}
                  returnKeyType="search"
                  onSubmitEditing={() => Keyboard.dismiss()}
                  style={[styles.searchInput, { color: colors.text }]}
                />
                {searchQuery.length > 0 ? (
                  <TouchableOpacity
                    onPress={() => setSearchQuery('')}
                    accessibilityLabel="Xóa từ khóa tìm kiếm"
                    style={[styles.clearQueryBtn, { backgroundColor: colors.cardSoft }]}
                  >
                    <Text style={[styles.clearQueryText, { color: colors.textSecondary }]}>
                      ✕
                    </Text>
                  </TouchableOpacity>
                ) : null}
                {searchFocused || searchQuery.length > 0 ? (
                  <TouchableOpacity
                    onPress={() => {
                      Keyboard.dismiss();
                      setSearchFocused(false);
                    }}
                    style={[styles.hideKeyboardBtn, { backgroundColor: colors.primarySoft }]}
                  >
                    <Text style={[styles.hideKeyboardText, { color: colors.primary }]}>
                      Ẩn phím
                    </Text>
                  </TouchableOpacity>
                ) : null}
              </View>

              {/* Category Filter Chips */}
              <ScrollView
                horizontal
                showsHorizontalScrollIndicator={false}
                keyboardShouldPersistTaps="handled"
                contentContainerStyle={styles.categoryScroll}
              >
                {GUIDE_FAQ_CATEGORIES.map(
                  (cat: { id: GuideFaqCategory | 'all'; label: string; icon: string }) => {
                  const active = selectedCategory === cat.id;
                  return (
                    <TouchableOpacity
                      key={cat.id}
                      activeOpacity={0.8}
                      onPress={() => setSelectedCategory(cat.id)}
                      style={[
                        styles.categoryChip,
                        {
                          backgroundColor: active ? colors.primary : colors.cardSoft,
                          borderColor: active ? colors.primary : colors.border,
                        },
                      ]}
                    >
                      <Text
                        style={[
                          styles.categoryChipText,
                          { color: active ? '#FFFFFF' : colors.textSecondary },
                        ]}
                      >
                        {cat.icon} {cat.label}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </ScrollView>
            </View>

            <ScrollView
              style={styles.scrollBody}
              contentContainerStyle={styles.scrollContent}
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              {filteredFaqItems.length === 0 ? (
                <View
                  style={[
                    styles.emptySearchCard,
                    { backgroundColor: colors.card },
                    getFloatingCardShadow(colors.mode),
                  ]}
                >
                  <Text style={styles.emptySearchEmoji}>🔎</Text>
                  <Text style={[styles.emptySearchTitle, { color: colors.text }]}>
                    Không tìm thấy mục hướng dẫn phù hợp
                  </Text>
                  <Text style={[styles.emptySearchSub, { color: colors.textSecondary }]}>
                    Thử tìm không dấu hoặc từ khóa ngắn như: "gach xoa", "excel", "ip", "e009", "apk".
                  </Text>
                  <TouchableOpacity
                    activeOpacity={0.82}
                    onPress={() => {
                      setSearchQuery('');
                      setSelectedCategory('all');
                    }}
                    style={[styles.resetFilterBtn, { backgroundColor: colors.primary }]}
                  >
                    <Text style={styles.resetFilterBtnText}>Xóa bộ lọc</Text>
                  </TouchableOpacity>
                </View>
              ) : (
                filteredFaqItems.map((item: GuideFaqItem) => {
                  const expanded = expandedIds.includes(item.id);
                  return (
                    <View
                      key={item.id}
                      style={[
                        styles.faqCard,
                        {
                          backgroundColor: colors.card,
                          borderColor: expanded ? colors.primary : colors.border,
                        },
                        getFloatingCardShadow(colors.mode),
                      ]}
                    >
                      <TouchableOpacity
                        activeOpacity={0.8}
                        onPress={() => toggleAccordion(item.id)}
                        style={styles.faqHeaderTouch}
                      >
                        <View
                          style={[
                            styles.faqIconCircle,
                            { backgroundColor: colors.primarySoft },
                          ]}
                        >
                          <Text style={styles.faqIconText}>{item.icon}</Text>
                        </View>
                        <View style={styles.faqTitleCol}>
                          <Text
                            style={[styles.faqCategoryTag, { color: colors.primary }]}
                            numberOfLines={1}
                          >
                            {item.categoryLabel}
                          </Text>
                          <Text style={[styles.faqQuestion, { color: colors.text }]}>
                            {item.question}
                          </Text>
                        </View>
                        <Text style={[styles.faqChevron, { color: colors.textMuted }]}>
                          {expanded ? '▴' : '▾'}
                        </Text>
                      </TouchableOpacity>

                      {expanded ? (
                        <View
                          style={[
                            styles.faqExpandedBody,
                            { borderTopColor: colors.border },
                          ]}
                        >
                          <Text style={[styles.faqAnswer, { color: colors.textSecondary }]}>
                            {item.answer}
                          </Text>

                          {item.steps && item.steps.length > 0 ? (
                            <View style={styles.faqStepsList}>
                              {item.steps.map((st: string, idx: number) => (
                                <View
                                  key={`${item.id}_step_${idx}`}
                                  style={[
                                    styles.faqStepRow,
                                    { backgroundColor: colors.cardSoft },
                                  ]}
                                >
                                  <View
                                    style={[
                                      styles.faqStepNumBadge,
                                      { backgroundColor: colors.primarySoft },
                                    ]}
                                  >
                                    <Text
                                      style={[
                                        styles.faqStepNumText,
                                        { color: colors.primary },
                                      ]}
                                    >
                                      {idx + 1}
                                    </Text>
                                  </View>
                                  <Text style={[styles.faqStepText, { color: colors.text }]}>
                                    {st}
                                  </Text>
                                </View>
                              ))}
                            </View>
                          ) : null}

                          <TouchableOpacity
                            activeOpacity={0.82}
                            onPress={() =>
                              handleJumpToTab(
                                item.targetTab,
                                item.category === 'crud_excel'
                                  ? { crudSubTab: 'submissions' }
                                  : undefined,
                              )
                            }
                            style={[
                              styles.faqActionBtn,
                              { backgroundColor: colors.primarySoft },
                            ]}
                          >
                            <Text style={[styles.faqActionBtnText, { color: colors.primary }]}>
                              {item.actionLabel}
                            </Text>
                          </TouchableOpacity>
                        </View>
                      ) : null}
                    </View>
                  );
                })
              )}

              {/* Footer: Restore hidden capture tips */}
              {tipsHiddenOnCapture && onResetCaptureTips ? (
                <TouchableOpacity
                  activeOpacity={0.82}
                  onPress={handleResetTipsPress}
                  style={[
                    styles.restoreTipsBtn,
                    {
                      backgroundColor: colors.card,
                      borderColor: colors.borderStrong,
                    },
                  ]}
                >
                  <Text style={[styles.restoreTipsBtnText, { color: colors.primary }]}>
                    🔄 Hiện lại thẻ mẹo trên màn Chấm bài
                  </Text>
                </TouchableOpacity>
              ) : null}

              {tipsResetNotice ? (
                <View
                  style={[
                    styles.resetNoticeBox,
                    { backgroundColor: colors.greenSoft },
                  ]}
                >
                  <Text style={[styles.resetNoticeText, { color: colors.green }]}>
                    ✅ {tipsResetNotice}
                  </Text>
                </View>
              ) : null}
            </ScrollView>
          </View>
        ) : null}

        {/* TAB 3: CHECKLIST BẮT ĐẦU NHANH */}
        {activeSubTab === 'checklist' ? (
          <ScrollView
            style={styles.scrollBody}
            contentContainerStyle={styles.scrollContent}
            keyboardShouldPersistTaps="handled"
            showsVerticalScrollIndicator={false}
          >
            {/* Progress Overview Card */}
            <View
              style={[
                styles.progressSummaryCard,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <View style={styles.progressHeaderRow}>
                <Text style={[styles.progressTitle, { color: colors.text }]}>
                  Hoàn thành {checklistState.completedCount}/{checklistState.totalCount} mốc khởi động •{' '}
                  {checklistState.percent}%
                </Text>
              </View>

              <View
                style={[
                  styles.progressBarTrack,
                  { backgroundColor: colors.cardSoft },
                ]}
              >
                <View
                  style={[
                    styles.progressBarFill,
                    {
                      width: `${Math.min(100, Math.max(0, checklistState.percent))}%`,
                      backgroundColor:
                        checklistState.percent >= 100 ? colors.green : colors.primary,
                    },
                  ]}
                />
              </View>

              <Text style={[styles.progressHint, { color: colors.textSecondary }]}>
                {checklistState.percent >= 100
                  ? '🎉 Xuất sắc! Thầy/cô đã hoàn tất trọn vẹn quy trình chấm bài EduMark AI.'
                  : 'Tiến độ tự động cập nhật theo dữ liệu thực tế trên máy của thầy/cô.'}
              </Text>

              {totalSubmissions === 0 ? (
                <TouchableOpacity
                  activeOpacity={0.85}
                  disabled={loadingSample}
                  onPress={handleTriggerSample}
                  style={[
                    styles.checklistSampleQuickBtn,
                    { backgroundColor: colors.accent },
                  ]}
                >
                  {loadingSample ? (
                    <View style={styles.inlineRowCenter}>
                      <ActivityIndicator size="small" color="#3A2600" />
                      <Text style={styles.checklistSampleQuickBtnText}>
                        Đang nạp bài mẫu chấm sẵn...
                      </Text>
                    </View>
                  ) : (
                    <Text style={styles.checklistSampleQuickBtnText}>
                      🧪 Chưa có ảnh bài giấy? Nạp Bài Mẫu Chấm Sẵn ngay
                    </Text>
                  )}
                </TouchableOpacity>
              ) : null}
            </View>

            {/* 4 Checklist Milestone Cards */}
            {checklistState.items.map((item, idx) => (
              <View
                key={item.id}
                style={[
                  styles.checklistCard,
                  {
                    backgroundColor: colors.card,
                    borderColor: item.done ? colors.green : colors.border,
                  },
                  getFloatingCardShadow(colors.mode),
                ]}
              >
                <View style={styles.checklistTopRow}>
                  <View
                    style={[
                      styles.checklistBadgeCircle,
                      {
                        backgroundColor: item.done
                          ? colors.greenSoft
                          : colors.primarySoft,
                      },
                    ]}
                  >
                    <Text
                      style={[
                        styles.checklistBadgeText,
                        { color: item.done ? colors.green : colors.primary },
                      ]}
                    >
                      {item.done ? '✅' : `${idx + 1}`}
                    </Text>
                  </View>

                  <View style={styles.checklistInfoCol}>
                    <Text style={[styles.checklistItemTitle, { color: colors.text }]}>
                      {item.title}
                    </Text>
                    <Text
                      style={[
                        styles.checklistItemDesc,
                        { color: colors.textSecondary },
                      ]}
                    >
                      {item.description}
                    </Text>
                  </View>
                </View>

                <View style={styles.checklistActionsRow}>
                  {!item.done && item.targetTab === 'capture' && totalSubmissions === 0 ? (
                    <TouchableOpacity
                      activeOpacity={0.82}
                      disabled={loadingSample}
                      onPress={handleTriggerSample}
                      style={[
                        styles.checklistHelperBtn,
                        {
                          backgroundColor: colors.accentSoft,
                          borderColor: colors.accent,
                        },
                      ]}
                    >
                      <Text
                        style={[
                          styles.checklistHelperBtnText,
                          { color: accentTextOnSoft },
                        ]}
                      >
                        🧪 Nạp bài mẫu
                      </Text>
                    </TouchableOpacity>
                  ) : null}

                  <TouchableOpacity
                    activeOpacity={0.82}
                    onPress={() =>
                      handleJumpToTab(
                        item.targetTab,
                        item.targetTab === 'crud'
                          ? { crudSubTab: 'exams' }
                          : undefined,
                      )
                    }
                    style={[
                      styles.checklistGoBtn,
                      {
                        backgroundColor: item.done
                          ? colors.cardSoft
                          : colors.primarySoft,
                        borderColor: item.done ? colors.border : colors.primary,
                      },
                    ]}
                  >
                    <Text
                      style={[
                        styles.checklistGoBtnText,
                        {
                          color: item.done ? colors.textSecondary : colors.primary,
                        },
                      ]}
                    >
                      {item.done ? 'Xem lại' : item.actionLabel || 'Thực hiện →'}
                    </Text>
                  </TouchableOpacity>
                </View>
              </View>
            ))}
          </ScrollView>
        ) : null}
      </KeyboardAvoidingView>
    </Modal>
  );
};

const styles = StyleSheet.create({
  modalRoot: {
    flex: 1,
  },
  headerCard: {
    marginHorizontal: 12,
    marginTop: 4,
    marginBottom: 8,
    paddingHorizontal: 14,
    paddingVertical: 11,
    borderRadius: 18,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  headerTextCol: {
    flex: 1,
  },
  headerTitle: {
    fontSize: 16,
    fontWeight: '800',
    letterSpacing: -0.2,
  },
  headerSubtitle: {
    fontSize: 11,
    marginTop: 2,
  },
  closeBtn: {
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 999,
    borderWidth: 1,
  },
  closeBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  segmentedBar: {
    marginHorizontal: 12,
    marginBottom: 8,
    padding: 4,
    borderRadius: 15,
    borderWidth: 1,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  segmentBtn: {
    flex: 1,
    paddingVertical: 8,
    paddingHorizontal: 4,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  segmentBtnText: {
    fontSize: 12,
  },
  tabViewport: {
    flex: 1,
  },
  stepProgressRow: {
    marginHorizontal: 14,
    marginBottom: 8,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  stepCounterText: {
    fontSize: 12,
    fontWeight: '800',
  },
  stepDotsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  stepPillDot: {
    height: 24,
    borderRadius: 999,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  stepPillDotText: {
    fontSize: 11,
    fontWeight: '800',
  },
  scrollBody: {
    flex: 1,
  },
  scrollContent: {
    paddingHorizontal: 12,
    paddingBottom: 20,
    gap: 10,
  },
  heroCard: {
    borderRadius: 20,
    padding: 16,
  },
  heroBadgeRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    marginBottom: 10,
  },
  heroIconWrap: {
    width: 46,
    height: 46,
    borderRadius: 14,
    alignItems: 'center',
    justifyContent: 'center',
  },
  heroIconEmoji: {
    fontSize: 24,
  },
  heroBadgePill: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 999,
  },
  heroBadgeText: {
    fontSize: 11,
    fontWeight: '800',
  },
  heroTitle: {
    fontSize: 18,
    fontWeight: '900',
    lineHeight: 24,
    letterSpacing: -0.2,
  },
  heroSubtitle: {
    fontSize: 13,
    lineHeight: 19,
    marginTop: 5,
    marginBottom: 12,
  },
  highlightsWrap: {
    gap: 8,
    marginBottom: 12,
  },
  highlightItem: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 9,
    padding: 10,
    borderRadius: 13,
    borderWidth: 1,
  },
  highlightIndexCircle: {
    width: 22,
    height: 22,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 1,
  },
  highlightIndexText: {
    fontSize: 11,
    fontWeight: '800',
  },
  highlightText: {
    flex: 1,
    fontSize: 13,
    lineHeight: 19,
    fontWeight: '600',
  },
  proTipBox: {
    borderRadius: 14,
    borderWidth: 1,
    padding: 12,
    marginBottom: 14,
  },
  proTipLabel: {
    fontSize: 12,
    fontWeight: '900',
    marginBottom: 3,
  },
  proTipBody: {
    fontSize: 12,
    lineHeight: 18,
    fontWeight: '600',
  },
  actionStrip: {
    gap: 9,
  },
  samplePrimaryCta: {
    minHeight: 48,
    borderRadius: 14,
    paddingHorizontal: 12,
    paddingVertical: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  samplePrimaryCtaText: {
    color: '#3A2600',
    fontSize: 13,
    fontWeight: '900',
    textAlign: 'center',
  },
  sampleSecondaryPill: {
    borderRadius: 13,
    borderWidth: 1,
    paddingHorizontal: 12,
    paddingVertical: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  sampleSecondaryPillText: {
    fontSize: 12,
    fontWeight: '800',
    textAlign: 'center',
  },
  secondaryJumpBtn: {
    borderRadius: 13,
    borderWidth: 1,
    paddingHorizontal: 12,
    paddingVertical: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  secondaryJumpBtnText: {
    fontSize: 13,
    fontWeight: '800',
  },
  inlineRowCenter: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  tourFooterBar: {
    marginHorizontal: 12,
    marginTop: 4,
    padding: 10,
    borderRadius: 18,
    borderWidth: 1,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
  },
  navPrevBtn: {
    paddingHorizontal: 16,
    height: 44,
    borderRadius: 13,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
  },
  navPrevBtnText: {
    fontSize: 13,
    fontWeight: '800',
  },
  navNextBtn: {
    flex: 1,
    height: 44,
    borderRadius: 13,
    alignItems: 'center',
    justifyContent: 'center',
  },
  navNextBtnText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '900',
  },
  searchCard: {
    marginHorizontal: 12,
    marginBottom: 8,
    padding: 11,
    borderRadius: 18,
  },
  searchInputWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    borderWidth: 1,
    borderRadius: 12,
    paddingLeft: 10,
    paddingRight: 6,
    height: 42,
    gap: 6,
  },
  searchInput: {
    flex: 1,
    fontSize: 13,
    paddingVertical: 0,
  },
  clearQueryBtn: {
    width: 24,
    height: 24,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  clearQueryText: {
    fontSize: 11,
    fontWeight: '800',
  },
  hideKeyboardBtn: {
    paddingHorizontal: 8,
    paddingVertical: 5,
    borderRadius: 8,
  },
  hideKeyboardText: {
    fontSize: 11,
    fontWeight: '800',
  },
  categoryScroll: {
    gap: 6,
    paddingTop: 9,
    paddingRight: 4,
  },
  categoryChip: {
    paddingHorizontal: 11,
    paddingVertical: 6,
    borderRadius: 999,
    borderWidth: 1,
  },
  categoryChipText: {
    fontSize: 11,
    fontWeight: '700',
  },
  emptySearchCard: {
    borderRadius: 18,
    padding: 22,
    alignItems: 'center',
  },
  emptySearchEmoji: {
    fontSize: 32,
    marginBottom: 8,
  },
  emptySearchTitle: {
    fontSize: 15,
    fontWeight: '800',
    textAlign: 'center',
  },
  emptySearchSub: {
    fontSize: 12,
    lineHeight: 18,
    textAlign: 'center',
    marginTop: 6,
    marginBottom: 14,
  },
  resetFilterBtn: {
    paddingHorizontal: 16,
    paddingVertical: 9,
    borderRadius: 999,
  },
  resetFilterBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  faqCard: {
    borderRadius: 18,
    borderWidth: 1,
    overflow: 'hidden',
  },
  faqHeaderTouch: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 13,
    gap: 10,
  },
  faqIconCircle: {
    width: 36,
    height: 36,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  faqIconText: {
    fontSize: 17,
  },
  faqTitleCol: {
    flex: 1,
  },
  faqCategoryTag: {
    fontSize: 10,
    fontWeight: '800',
    marginBottom: 2,
  },
  faqQuestion: {
    fontSize: 14,
    fontWeight: '800',
    lineHeight: 19,
  },
  faqChevron: {
    fontSize: 15,
    fontWeight: '800',
    paddingHorizontal: 4,
  },
  faqExpandedBody: {
    borderTopWidth: 1,
    paddingHorizontal: 13,
    paddingTop: 11,
    paddingBottom: 13,
  },
  faqAnswer: {
    fontSize: 13,
    lineHeight: 19,
  },
  faqStepsList: {
    marginTop: 10,
    gap: 6,
  },
  faqStepRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 8,
    padding: 9,
    borderRadius: 11,
  },
  faqStepNumBadge: {
    width: 20,
    height: 20,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 1,
  },
  faqStepNumText: {
    fontSize: 11,
    fontWeight: '800',
  },
  faqStepText: {
    flex: 1,
    fontSize: 12,
    lineHeight: 18,
    fontWeight: '600',
  },
  faqActionBtn: {
    marginTop: 11,
    paddingVertical: 9,
    paddingHorizontal: 12,
    borderRadius: 11,
    alignItems: 'center',
  },
  faqActionBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  restoreTipsBtn: {
    borderRadius: 14,
    borderWidth: 1,
    paddingVertical: 11,
    paddingHorizontal: 14,
    alignItems: 'center',
    marginTop: 2,
  },
  restoreTipsBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  resetNoticeBox: {
    borderRadius: 12,
    padding: 10,
    alignItems: 'center',
  },
  resetNoticeText: {
    fontSize: 12,
    fontWeight: '700',
  },
  progressSummaryCard: {
    borderRadius: 20,
    padding: 15,
  },
  progressHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 9,
  },
  progressTitle: {
    fontSize: 14,
    fontWeight: '900',
  },
  progressBarTrack: {
    height: 10,
    borderRadius: 999,
    overflow: 'hidden',
  },
  progressBarFill: {
    height: '100%',
    borderRadius: 999,
  },
  progressHint: {
    fontSize: 12,
    lineHeight: 17,
    marginTop: 8,
  },
  checklistSampleQuickBtn: {
    marginTop: 11,
    borderRadius: 13,
    paddingVertical: 11,
    paddingHorizontal: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checklistSampleQuickBtnText: {
    color: '#3A2600',
    fontSize: 12,
    fontWeight: '900',
    textAlign: 'center',
  },
  checklistCard: {
    borderRadius: 18,
    borderWidth: 1,
    padding: 14,
  },
  checklistTopRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 11,
  },
  checklistBadgeCircle: {
    width: 32,
    height: 32,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  checklistBadgeText: {
    fontSize: 13,
    fontWeight: '900',
  },
  checklistInfoCol: {
    flex: 1,
  },
  checklistItemTitle: {
    fontSize: 14,
    fontWeight: '800',
  },
  checklistItemDesc: {
    fontSize: 12,
    lineHeight: 18,
    marginTop: 3,
  },
  checklistActionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'flex-end',
    gap: 8,
    marginTop: 11,
  },
  checklistHelperBtn: {
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 10,
    borderWidth: 1,
  },
  checklistHelperBtnText: {
    fontSize: 11,
    fontWeight: '800',
  },
  checklistGoBtn: {
    paddingHorizontal: 13,
    paddingVertical: 7,
    borderRadius: 10,
    borderWidth: 1,
  },
  checklistGoBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
});
