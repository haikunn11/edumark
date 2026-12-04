import React, { useEffect, useState } from 'react';
import {
  ActivityIndicator,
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
import * as Clipboard from 'expo-clipboard';
import {
  getOrCreateDeviceId,
  getSavedAccessKey,
  saveAccessKey,
  saveDemoMode,
} from '../core/deviceIdentity';
import type { AccessStatusResponse, GatewayApiError } from '../core/types';
import { activateDeviceWithKey } from '../services/gatewayClient';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export interface AccessGateModalProps {
  visible: boolean;
  colors: ThemeColors;
  gateError: GatewayApiError | null;
  accessStatus: AccessStatusResponse | null;
  onClose: () => void;
  onActivated: (updatedStatus?: AccessStatusResponse) => void;
  onJumpToAdmin: () => void;
  onJumpToShareSettings: () => void;
}

export const AccessGateModal: React.FC<AccessGateModalProps> = ({
  visible,
  colors,
  gateError,
  accessStatus,
  onClose,
  onActivated,
  onJumpToAdmin,
  onJumpToShareSettings,
}) => {
  const [deviceId, setDeviceId] = useState<string>('');
  const [accessKeyInput, setAccessKeyInput] = useState<string>('');
  const [activating, setActivating] = useState<boolean>(false);
  const [enablingDemo, setEnablingDemo] = useState<boolean>(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [copiedField, setCopiedField] = useState<string>('');

  useEffect(() => {
    if (!visible) return;
    let mounted = true;
    setFeedback(null);
    (async () => {
      try {
        const [did, savedKey] = await Promise.all([
          getOrCreateDeviceId(),
          getSavedAccessKey(),
        ]);
        if (!mounted) return;
        setDeviceId(did || accessStatus?.device_id || '');
        setAccessKeyInput(savedKey || '');
      } catch {
        if (mounted && accessStatus?.device_id) {
          setDeviceId(accessStatus.device_id);
        }
      }
    })();
    return () => {
      mounted = false;
    };
  }, [visible, accessStatus?.device_id]);

  const errorCode = gateError?.errorCode || accessStatus?.error_code || 'E010';
  const isGatewayUnconfigured = errorCode === 'GATEWAY_UNCONFIGURED';
  const isIpBlocked =
    !isGatewayUnconfigured && (errorCode === 'E009' || accessStatus?.ip_allowed === false);
  const isAiMissing = !isGatewayUnconfigured && errorCode === 'E008';

  const clientIp =
    (typeof gateError?.detail?.client_ip === 'string' && gateError.detail.client_ip) ||
    accessStatus?.client_ip ||
    'Chưa xác định';

  const activeDevices =
    typeof gateError?.detail?.active_devices === 'number'
      ? gateError.detail.active_devices
      : accessStatus?.active_devices;
  const maxDevices =
    typeof gateError?.detail?.max_devices === 'number'
      ? gateError.detail.max_devices
      : accessStatus?.max_devices;

  const displayDeviceId =
    deviceId ||
    (typeof gateError?.detail?.device_id === 'string' ? gateError.detail.device_id : '') ||
    accessStatus?.device_id ||
    'Đang khởi tạo...';

  const handleCopy = async (label: string, value: string) => {
    if (!value) return;
    await Clipboard.setStringAsync(value);
    setCopiedField(label);
    setTimeout(() => setCopiedField(''), 2000);
  };

  const handleEnableDemoNow = async () => {
    setEnablingDemo(true);
    setFeedback(null);
    try {
      await saveDemoMode(true);
      setFeedback({
        type: 'ok',
        text: 'Đã bật Chế độ Chấm thử Offline! Hãy bấm "Chấm Bài AI" lại để xem kết quả ngay.',
      });
      setTimeout(() => {
        onActivated();
      }, 280);
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : 'Không thể bật chế độ Chấm thử Offline.';
      setFeedback({ type: 'err', text: msg });
    } finally {
      setEnablingDemo(false);
    }
  };

  const handleActivate = async () => {
    const normalized = accessKeyInput.trim().toUpperCase();
    if (!normalized) {
      setFeedback({
        type: 'err',
        text: 'Vui lòng nhập Mã truy cập (Access Key) do Quản trị viên cấp.',
      });
      return;
    }
    setActivating(true);
    setFeedback(null);
    try {
      // Do NOT saveAccessKey before server validation! activateDeviceWithKey saves ONLY on success.
      const res = await activateDeviceWithKey(normalized);
      setFeedback({
        type: 'ok',
        text: res?.message || 'Kích hoạt thiết bị thành công! Bạn có thể tiếp tục chấm bài.',
      });
      setTimeout(() => {
        onActivated(res);
      }, 450);
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : 'Không thể kích hoạt thiết bị. Vui lòng kiểm tra lại Mã truy cập.';
      setFeedback({ type: 'err', text: msg });
    } finally {
      setActivating(false);
    }
  };

  const handleClearSavedKey = async () => {
    try {
      await saveAccessKey('');
      setAccessKeyInput('');
      setFeedback({
        type: 'ok',
        text: 'Đã xóa Mã truy cập lưu trên máy.',
      });
    } catch {
      // Ignore storage error
    }
  };

  return (
    <Modal
      visible={visible}
      transparent
      animationType="fade"
      onRequestClose={onClose}
    >
      <KeyboardAvoidingView
        style={[styles.backdrop, { backgroundColor: colors.overlay }]}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <ScrollView
            showsVerticalScrollIndicator={false}
            keyboardShouldPersistTaps="handled"
          >
            {/* Header badge */}
            <View style={styles.topRow}>
              <View
                style={[
                  styles.badge,
                  {
                    backgroundColor: isGatewayUnconfigured
                      ? colors.primarySoft
                      : isIpBlocked
                      ? colors.roseSoft
                      : colors.accentSoft,
                  },
                ]}
              >
                <Text
                  style={[
                    styles.badgeText,
                    {
                      color: isGatewayUnconfigured
                        ? colors.primary
                        : isIpBlocked
                        ? colors.rose
                        : colors.mode === 'dark'
                        ? colors.accent
                        : colors.accentInk,
                    },
                  ]}
                >
                  {isGatewayUnconfigured
                    ? '🚀 BẮT ĐẦU MIỄN PHÍ 0Đ'
                    : isIpBlocked
                    ? '⛔ CỔNG KIỂM SOÁT IP (E009)'
                    : isAiMissing
                    ? '⚙️ CHƯA CẤU HÌNH AI KEY (E008)'
                    : '🔐 GIỚI HẠN THIẾT BỊ & ACCESS KEY (E010)'}
                </Text>
              </View>
              <TouchableOpacity onPress={onClose} style={styles.closeBtn}>
                <Text style={[styles.closeText, { color: colors.textSecondary }]}>✕</Text>
              </TouchableOpacity>
            </View>

            <Text style={[styles.title, { color: colors.text }]}>
              {isGatewayUnconfigured
                ? 'Chọn chế độ chấm bài AI ($0)'
                : isIpBlocked
                ? 'Địa chỉ IP hiện tại đang bị chặn'
                : isAiMissing
                ? 'Chưa có khóa Gemini API trên Gateway'
                : 'Thiết bị cần cấp quyền truy cập'}
            </Text>

            <Text style={[styles.subtitle, { color: colors.textSecondary }]}>
              {isGatewayUnconfigured
                ? 'Máy của bạn chưa cấu hình cổng AI. Hãy chọn 1 trong 3 cách hoàn toàn miễn phí dưới đây để chấm bài trên iPhone (Expo Go) hoặc Samsung (.apk):'
                : gateError?.message ||
                  accessStatus?.message ||
                  (isIpBlocked
                    ? 'Mạng hiện tại của bạn nằm trong danh sách chặn hoặc chưa được thêm vào Whitelist trên Edge Gateway.'
                    : 'Thiết bị đã chạm ngưỡng số lượng cho phép hoặc yêu cầu Mã truy cập (Access Key) hợp lệ.')}
            </Text>

            {isGatewayUnconfigured ? (
              <View style={styles.zeroConfigWrap}>
                {/* Option 1: 1-tap Offline Demo Mode */}
                <View
                  style={[
                    styles.optionCard,
                    {
                      backgroundColor: colors.greenSoft,
                      borderColor: colors.green,
                    },
                  ]}
                >
                  <Text style={[styles.optionTitle, { color: colors.green }]}>
                    1️⃣ Trải nghiệm ngay không cần cài đặt
                  </Text>
                  <Text style={[styles.optionDesc, { color: colors.textSecondary }]}>
                    Chấm thử tự luận Toán 2-Agent, kiểm toán biểu thức & xuất Excel gửi Zalo ngay lập tức mà không cần mạng hay API Key.
                  </Text>
                  <TouchableOpacity
                    activeOpacity={0.85}
                    disabled={enablingDemo}
                    onPress={handleEnableDemoNow}
                    style={[styles.demoOneTapBtn, { backgroundColor: colors.green }]}
                  >
                    {enablingDemo ? (
                      <ActivityIndicator size="small" color="#FFFFFF" />
                    ) : (
                      <Text style={styles.demoOneTapText}>
                        🧪 Bật Chế độ Chấm thử Offline ngay (1 chạm)
                      </Text>
                    )}
                  </TouchableOpacity>
                </View>

                {/* Option 2: Free Personal Gemini API Key */}
                <TouchableOpacity
                  activeOpacity={0.82}
                  onPress={() => {
                    onClose();
                    onJumpToShareSettings();
                  }}
                  style={[
                    styles.optionCard,
                    {
                      backgroundColor: colors.cardSoft,
                      borderColor: colors.borderStrong,
                    },
                  ]}
                >
                  <Text style={[styles.optionTitle, { color: colors.text }]}>
                    2️⃣ Dán Gemini API Key cá nhân miễn phí →
                  </Text>
                  <Text style={[styles.optionDesc, { color: colors.textSecondary }]}>
                    Lấy khóa miễn phí tại Google AI Studio và lưu bảo mật trong Keychain/Keystore trên máy để chấm thật không giới hạn.
                  </Text>
                </TouchableOpacity>

                {/* Option 3: School/Team Edge Gateway URL */}
                <TouchableOpacity
                  activeOpacity={0.82}
                  onPress={() => {
                    onClose();
                    onJumpToShareSettings();
                  }}
                  style={[
                    styles.optionCard,
                    {
                      backgroundColor: colors.cardSoft,
                      borderColor: colors.borderStrong,
                    },
                  ]}
                >
                  <Text style={[styles.optionTitle, { color: colors.primary }]}>
                    3️⃣ Nhập Edge Gateway URL của trường/nhóm →
                  </Text>
                  <Text style={[styles.optionDesc, { color: colors.textSecondary }]}>
                    Kết nối vào cổng Cloudflare Workers chung do Tổ trưởng / Chủ dự án cấp kèm Access Key.
                  </Text>
                </TouchableOpacity>
              </View>
            ) : (
              <>
                {/* Info Box: IP + Device ID */}
                <View
                  style={[
                    styles.infoBox,
                    { backgroundColor: colors.cardSoft, borderColor: colors.border },
                  ]}
                >
                  <View style={styles.infoRow}>
                    <View style={styles.infoCol}>
                      <Text style={[styles.infoLabel, { color: colors.textMuted }]}>
                        ĐỊA CHỈ IP HIỆN TẠI
                      </Text>
                      <Text
                        style={[
                          styles.infoValue,
                          { color: isIpBlocked ? colors.rose : colors.text },
                        ]}
                      >
                        {clientIp}
                      </Text>
                    </View>
                    <TouchableOpacity
                      onPress={() => handleCopy('ip', clientIp)}
                      style={[styles.copyChip, { backgroundColor: colors.primarySoft }]}
                    >
                      <Text style={[styles.copyChipText, { color: colors.primary }]}>
                        {copiedField === 'ip' ? 'Đã chép ✓' : 'Sao chép IP'}
                      </Text>
                    </TouchableOpacity>
                  </View>

                  <View style={[styles.divider, { backgroundColor: colors.border }]} />

                  <View style={styles.infoRow}>
                    <View style={styles.infoCol}>
                      <Text style={[styles.infoLabel, { color: colors.textMuted }]}>
                        MÃ ĐỊNH DANH MÁY (DEVICE ID)
                      </Text>
                      <Text
                        style={[styles.infoValueMono, { color: colors.text }]}
                        numberOfLines={1}
                      >
                        {displayDeviceId}
                      </Text>
                    </View>
                    <TouchableOpacity
                      onPress={() => handleCopy('did', displayDeviceId)}
                      style={[styles.copyChip, { backgroundColor: colors.primarySoft }]}
                    >
                      <Text style={[styles.copyChipText, { color: colors.primary }]}>
                        {copiedField === 'did' ? 'Đã chép ✓' : 'Copy ID'}
                      </Text>
                    </TouchableOpacity>
                  </View>

                  {typeof activeDevices === 'number' && typeof maxDevices === 'number' ? (
                    <Text style={[styles.slotHint, { color: colors.textSecondary }]}>
                      Hạn mức thiết bị hiện tại: {activeDevices}/{maxDevices} máy đang kích hoạt
                    </Text>
                  ) : null}
                </View>

                {/* Access Key Activation Section (shown prominently for E010) */}
                {!isIpBlocked && !isAiMissing ? (
                  <View style={styles.keySection}>
                    <View style={styles.keyLabelRow}>
                      <Text style={[styles.inputLabel, { color: colors.text, marginBottom: 0 }]}>
                        Nhập Mã truy cập (Access Key)
                      </Text>
                      <TouchableOpacity onPress={handleClearSavedKey}>
                        <Text style={[styles.clearSavedKeyText, { color: colors.rose }]}>
                          Xóa mã đã lưu
                        </Text>
                      </TouchableOpacity>
                    </View>
                    <View style={styles.inputRow}>
                      <TextInput
                        value={accessKeyInput}
                        onChangeText={setAccessKeyInput}
                        placeholder="VD: GV-TOAN-01"
                        placeholderTextColor={colors.textMuted}
                        autoCapitalize="characters"
                        autoCorrect={false}
                        style={[
                          styles.input,
                          {
                            backgroundColor: colors.inputBg,
                            color: colors.text,
                            borderColor: colors.borderStrong,
                          },
                        ]}
                      />
                      <TouchableOpacity
                        activeOpacity={0.82}
                        disabled={activating}
                        onPress={handleActivate}
                        style={[
                          styles.activateBtn,
                          { backgroundColor: colors.primary, opacity: activating ? 0.7 : 1 },
                        ]}
                      >
                        {activating ? (
                          <ActivityIndicator size="small" color="#FFFFFF" />
                        ) : (
                          <Text style={styles.activateBtnText}>Kích hoạt</Text>
                        )}
                      </TouchableOpacity>
                    </View>
                    <Text style={[styles.helperText, { color: colors.textMuted }]}>
                      Gửi mã Device ID ở trên cho Chủ dự án qua Zalo nếu thiết bị đang chờ duyệt hoặc đã hết slot.
                    </Text>
                  </View>
                ) : null}
              </>
            )}

            {feedback ? (
              <View
                style={[
                  styles.feedbackBanner,
                  {
                    backgroundColor:
                      feedback.type === 'ok' ? colors.greenSoft : colors.roseSoft,
                  },
                ]}
              >
                <Text
                  style={[
                    styles.feedbackText,
                    { color: feedback.type === 'ok' ? colors.green : colors.rose },
                  ]}
                >
                  {feedback.text}
                </Text>
              </View>
            ) : null}

            {/* Footer actions for Project Owner / Offline Personal Key */}
            {!isGatewayUnconfigured ? (
              <View style={styles.footerBtns}>
                <TouchableOpacity
                  activeOpacity={0.8}
                  onPress={() => {
                    onClose();
                    onJumpToAdmin();
                  }}
                  style={[
                    styles.secondaryBtn,
                    { backgroundColor: colors.cardSoft, borderColor: colors.border },
                  ]}
                >
                  <Text style={[styles.secondaryBtnText, { color: colors.text }]}>
                    🛡️ Tôi là Chủ dự án (Mở Quản trị)
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity
                  activeOpacity={0.8}
                  onPress={() => {
                    onClose();
                    onJumpToShareSettings();
                  }}
                  style={[
                    styles.secondaryBtn,
                    { backgroundColor: colors.cardSoft, borderColor: colors.border },
                  ]}
                >
                  <Text style={[styles.secondaryBtnText, { color: colors.textSecondary }]}>
                    🔑 Đổi Gateway / Dùng API Key cá nhân / Chấm thử
                  </Text>
                </TouchableOpacity>
              </View>
            ) : null}
          </ScrollView>
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
};

const styles = StyleSheet.create({
  backdrop: {
    flex: 1,
    justifyContent: 'center',
    paddingHorizontal: 16,
    paddingVertical: 24,
  },
  card: {
    borderRadius: 22,
    padding: 18,
    maxHeight: '90%',
  },
  topRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 10,
  },
  badge: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 999,
    flexShrink: 1,
  },
  badgeText: {
    fontSize: 11,
    fontWeight: '800',
  },
  closeBtn: {
    width: 30,
    height: 30,
    alignItems: 'center',
    justifyContent: 'center',
  },
  closeText: {
    fontSize: 17,
    fontWeight: '700',
  },
  title: {
    fontSize: 19,
    fontWeight: '800',
    marginBottom: 6,
  },
  subtitle: {
    fontSize: 13,
    lineHeight: 19,
    marginBottom: 14,
  },
  zeroConfigWrap: {
    gap: 10,
    marginBottom: 12,
  },
  optionCard: {
    borderRadius: 15,
    borderWidth: 1.5,
    padding: 13,
  },
  optionTitle: {
    fontSize: 14,
    fontWeight: '800',
    marginBottom: 4,
  },
  optionDesc: {
    fontSize: 12,
    lineHeight: 17,
  },
  demoOneTapBtn: {
    marginTop: 10,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 12,
  },
  demoOneTapText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '900',
  },
  infoBox: {
    borderRadius: 15,
    borderWidth: 1,
    padding: 12,
    marginBottom: 14,
  },
  infoRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  infoCol: {
    flex: 1,
  },
  infoLabel: {
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 0.4,
    marginBottom: 3,
  },
  infoValue: {
    fontSize: 14,
    fontWeight: '800',
  },
  infoValueMono: {
    fontSize: 12,
    fontWeight: '700',
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
  },
  copyChip: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 10,
  },
  copyChipText: {
    fontSize: 12,
    fontWeight: '700',
  },
  divider: {
    height: 1,
    marginVertical: 10,
  },
  slotHint: {
    fontSize: 11,
    marginTop: 8,
    fontWeight: '600',
  },
  keySection: {
    marginBottom: 12,
  },
  keyLabelRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 6,
  },
  clearSavedKeyText: {
    fontSize: 12,
    fontWeight: '700',
  },
  inputLabel: {
    fontSize: 13,
    fontWeight: '700',
    marginBottom: 6,
  },
  inputRow: {
    flexDirection: 'row',
    gap: 8,
  },
  input: {
    flex: 1,
    height: 44,
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 12,
    fontSize: 14,
    fontWeight: '700',
  },
  activateBtn: {
    height: 44,
    paddingHorizontal: 16,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  activateBtnText: {
    color: '#FFFFFF',
    fontSize: 14,
    fontWeight: '800',
  },
  helperText: {
    fontSize: 11,
    marginTop: 6,
    lineHeight: 16,
  },
  feedbackBanner: {
    padding: 10,
    borderRadius: 12,
    marginBottom: 12,
  },
  feedbackText: {
    fontSize: 12,
    fontWeight: '700',
    lineHeight: 17,
  },
  footerBtns: {
    gap: 8,
    marginTop: 2,
  },
  secondaryBtn: {
    paddingVertical: 11,
    paddingHorizontal: 12,
    borderRadius: 12,
    borderWidth: 1,
    alignItems: 'center',
  },
  secondaryBtnText: {
    fontSize: 13,
    fontWeight: '700',
  },
});
