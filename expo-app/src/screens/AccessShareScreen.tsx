import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import * as Clipboard from 'expo-clipboard';
import {
  APP_VERSION,
  DEFAULT_APK_DOWNLOAD_URL,
  DEFAULT_GATEWAY_URL,
} from '../core/config';
import {
  getDeviceDisplayName,
  getDevicePlatform,
  getOrCreateDeviceId,
  getSavedAccessKey,
  getSavedDemoMode,
  getSavedDirectApiKey,
  getSavedGatewayUrl,
  saveAccessKey,
  saveDemoMode,
  saveDirectApiKey,
  saveGatewayUrl,
} from '../core/deviceIdentity';
import type { AccessStatusResponse } from '../core/types';
import {
  activateDeviceWithKey,
  checkAccessStatus,
} from '../services/gatewayClient';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export interface AccessShareScreenProps {
  colors: ThemeColors;
  accessStatus: AccessStatusResponse | null;
  refreshTick: number;
  onConfigSaved: () => void;
}

export const AccessShareScreen: React.FC<AccessShareScreenProps> = ({
  colors,
  accessStatus,
  refreshTick,
  onConfigSaved,
}) => {
  const [deviceId, setDeviceId] = useState<string>('');
  const [deviceName, setDeviceName] = useState<string>('');
  const [devicePlatform, setDevicePlatform] = useState<string>('');
  const [accessKey, setAccessKey] = useState<string>('');
  const [gatewayUrl, setGatewayUrl] = useState<string>(DEFAULT_GATEWAY_URL);
  const [directApiKey, setDirectApiKey] = useState<string>('');
  const [demoMode, setDemoMode] = useState<boolean>(false);
  const [localStatus, setLocalStatus] = useState<AccessStatusResponse | null>(accessStatus);

  const [checking, setChecking] = useState<boolean>(false);
  const [activating, setActivating] = useState<boolean>(false);
  const [savingConfig, setSavingConfig] = useState<boolean>(false);
  const [copiedTag, setCopiedTag] = useState<string>('');

  useEffect(() => {
    setLocalStatus(accessStatus);
  }, [accessStatus]);

  const loadIdentityAndConfig = useCallback(async () => {
    try {
      const [did, aKey, gwUrl, directKey, savedDemo] = await Promise.all([
        getOrCreateDeviceId(),
        getSavedAccessKey(),
        getSavedGatewayUrl(),
        getSavedDirectApiKey(),
        getSavedDemoMode(),
      ]);
      setDeviceId(did);
      setDeviceName(getDeviceDisplayName());
      setDevicePlatform(getDevicePlatform());
      setAccessKey(aKey);
      setGatewayUrl(gwUrl || DEFAULT_GATEWAY_URL);
      setDirectApiKey(directKey);
      setDemoMode(Boolean(savedDemo));
    } catch {
      // Ignore storage read error
    }
  }, []);

  useEffect(() => {
    loadIdentityAndConfig();
  }, [loadIdentityAndConfig, refreshTick]);

  const copyWithFeedback = async (tag: string, content: string) => {
    if (!content) return;
    await Clipboard.setStringAsync(content);
    setCopiedTag(tag);
    setTimeout(() => setCopiedTag(''), 2200);
  };

  const handleCheckStatusNow = async () => {
    if (!gatewayUrl.trim()) {
      Alert.alert(
        'Chưa cấu hình Edge Gateway',
        'Vui lòng nhập và lưu địa chỉ Edge Gateway URL ở thẻ bên dưới trước khi kiểm tra IP & slot thiết bị (hoặc bật Chế độ Chấm thử Offline / Key cá nhân).',
      );
      return;
    }
    setChecking(true);
    try {
      const status = await checkAccessStatus(false);
      setLocalStatus(status);
      onConfigSaved();
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : 'Không thể kết nối tới Edge Gateway. Hãy kiểm tra URL hoặc mạng Internet.';
      Alert.alert('Kiểm tra kết nối', msg);
    } finally {
      setChecking(false);
    }
  };

  const handleActivateAccessKey = async () => {
    const cleanKey = accessKey.trim().toUpperCase();
    if (!cleanKey) {
      Alert.alert(
        'Chưa nhập Mã truy cập',
        'Vui lòng nhập Mã truy cập (Access Key) được cấp để kích hoạt, hoặc bấm "Xóa mã đã lưu" nếu muốn gỡ mã cũ.',
      );
      return;
    }
    if (!gatewayUrl.trim()) {
      Alert.alert(
        'Chưa nhập Edge Gateway URL',
        'Hãy nhập và lưu địa chỉ Serverless Edge Gateway URL của trường/nhóm ở bên dưới trước khi kích hoạt Access Key.',
      );
      return;
    }
    setActivating(true);
    try {
      // Do NOT saveAccessKey before server validates! activateDeviceWithKey saves ONLY on success.
      const res = await activateDeviceWithKey(cleanKey);
      setLocalStatus(res);
      onConfigSaved();
      Alert.alert(
        'Kích hoạt thành công',
        res.message || `Thiết bị đã gắn với mã ${cleanKey}.`,
      );
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : 'Mã truy cập không hợp lệ hoặc đã chạm giới hạn thiết bị.';
      Alert.alert('Không thể kích hoạt', msg);
    } finally {
      setActivating(false);
    }
  };

  const handleClearSavedAccessKey = async () => {
    try {
      await saveAccessKey('');
      setAccessKey('');
      onConfigSaved();
      Alert.alert('Đã xóa Mã truy cập', 'Đã xóa Mã truy cập lưu trên máy.');
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể xóa mã đã lưu.';
      Alert.alert('Lỗi', msg);
    }
  };

  const handleToggleDemoMode = async (nextVal: boolean) => {
    setDemoMode(nextVal);
    try {
      await saveDemoMode(nextVal);
      onConfigSaved();
    } catch (err: unknown) {
      setDemoMode(!nextVal);
      const msg = err instanceof Error ? err.message : 'Không thể lưu chế độ Chấm thử.';
      Alert.alert('Lỗi lưu chế độ', msg);
    }
  };

  const handleSaveConnectionSettings = async () => {
    setSavingConfig(true);
    try {
      const cleanGateway = (gatewayUrl.trim() || DEFAULT_GATEWAY_URL).replace(/\/+$/, '');
      const cleanDirectKey = directApiKey.trim();
      await Promise.all([
        saveGatewayUrl(cleanGateway),
        saveDirectApiKey(cleanDirectKey),
        saveDemoMode(demoMode),
      ]);
      setGatewayUrl(cleanGateway);
      setDirectApiKey(cleanDirectKey);
      onConfigSaved();
      Alert.alert(
        'Đã lưu cấu hình kết nối',
        cleanDirectKey
          ? 'Đã bật chế độ tự chấm trực tiếp trên máy bằng Gemini API Key cá nhân.'
          : cleanGateway
          ? `Đã cập nhật địa chỉ Edge Gateway: ${cleanGateway}`
          : demoMode
          ? 'Đang bật Chế độ Chấm thử Offline — bạn có thể chụp ảnh và chấm thử ngay lập tức!'
          : 'Đã lưu cấu hình. Hãy bật Chế độ Chấm thử Offline hoặc dán Gemini API Key / Gateway URL khi muốn chấm bài.',
      );
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Không thể lưu cấu hình.';
      Alert.alert('Lỗi lưu cấu hình', msg);
    } finally {
      setSavingConfig(false);
    }
  };

  const apkUrl = localStatus?.apk_download_url || DEFAULT_APK_DOWNLOAD_URL;
  const expoUrl = localStatus?.expo_project_url || '';

  const samsungShareMessage = [
    `📱 Mời thầy/cô cài ứng dụng chấm bài tự luận EduMark AI v${APP_VERSION} cho máy Samsung / Android (miễn phí 100%):`,
    `1️⃣ Bấm tải file cài đặt độc lập (.apk): ${apkUrl}`,
    `2️⃣ Mở file vừa tải → chọn "Cài đặt" (cho phép nguồn cài đặt nếu máy hỏi lần đầu).`,
    `3️⃣ Mở App EduMark AI → bật "Chấm thử Offline" để trải nghiệm ngay, hoặc vào mục "Thiết bị" nhập Gateway / Mã truy cập được cấp!`,
    gatewayUrl.trim() ? `🌐 Địa chỉ Gateway: ${gatewayUrl.trim()}` : '',
  ]
    .filter(Boolean)
    .join('\n');

  const iphoneShareMessage = [
    `🍎 Hướng dẫn mở ứng dụng EduMark AI v${APP_VERSION} Native trên iPhone / iPad ($0, không hết hạn):`,
    `1️⃣ Lên App Store tải ứng dụng miễn phí "Expo Go".`,
    expoUrl
      ? `2️⃣ Mở đường dẫn dự án trên Safari/Expo Go: ${expoUrl}`
      : `2️⃣ Đăng nhập tài khoản thành viên hoặc quét mã dự án EduMark AI trong ứng dụng Expo Go.`,
    `3️⃣ Bật "Chấm thử Offline" để trải nghiệm ngay 1 chạm, hoặc nhập Gateway / Mã truy cập trong tab "Thiết bị"!`,
    gatewayUrl.trim() ? `🌐 Địa chỉ Gateway: ${gatewayUrl.trim()}` : '',
  ]
    .filter(Boolean)
    .join('\n');

  const ipText = localStatus?.client_ip || 'Chưa kết nối Gateway';
  const slotText = localStatus?.device_limit_enabled
    ? `${localStatus.active_devices} / ${localStatus.max_devices} thiết bị`
    : localStatus
    ? `${localStatus.active_devices} thiết bị (Không giới hạn)`
    : 'Chưa đồng bộ';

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
        {/* Thẻ 0: Chế độ Chấm thử Offline 1 chạm (Zero-Config cho iPhone Expo Go & Samsung APK) */}
        <View
          style={[
            styles.card,
            {
              backgroundColor: colors.card,
              borderWidth: demoMode ? 1.5 : 0,
              borderColor: demoMode ? colors.green : 'transparent',
            },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.demoRow}>
            <View style={styles.demoTextCol}>
              <Text style={[styles.cardTitle, { color: colors.text }]}>
                🧪 Chế độ Chấm thử Offline (Không cần mạng / Không cần API Key)
              </Text>
              <Text style={[styles.demoDesc, { color: colors.textSecondary }]}>
                Trải nghiệm trọn vẹn chụp ảnh → chấm thử tự luận Toán 2-Agent → đối soát OCR → xuất Excel gửi Zalo ngay trên iPhone (Expo Go) và Samsung (.apk) với 0 cấu hình.
                {directApiKey.trim() || gatewayUrl.trim()
                  ? ' (Lưu ý: Khi đã nhập Key cá nhân hoặc Gateway URL, ứng dụng sẽ ưu tiên chấm AI thật).'
                  : ''}
              </Text>
            </View>
            <Switch
              value={demoMode}
              onValueChange={handleToggleDemoMode}
              trackColor={{ false: colors.borderStrong, true: colors.green }}
            />
          </View>
        </View>

        {/* Thẻ 1: Thông tin Máy & IP hiện tại */}
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.headerRow}>
            <Text style={[styles.cardTitle, { color: colors.text }]}>
              📱 Thông tin Máy & IP hiện tại
            </Text>
            <TouchableOpacity
              disabled={checking}
              onPress={handleCheckStatusNow}
              style={[styles.refreshBtn, { backgroundColor: colors.primarySoft }]}
            >
              {checking ? (
                <ActivityIndicator size="small" color={colors.primary} />
              ) : (
                <Text style={[styles.refreshBtnText, { color: colors.primary }]}>
                  ↻ Kiểm tra lại
                </Text>
              )}
            </TouchableOpacity>
          </View>

          <View
            style={[
              styles.identityBox,
              { backgroundColor: colors.cardSoft, borderColor: colors.border },
            ]}
          >
            <View style={styles.kvRow}>
              <View style={styles.kvCol}>
                <Text style={[styles.kvLabel, { color: colors.textMuted }]}>
                  MÃ THIẾT BỊ (KEYCHAIN / KEYSTORE)
                </Text>
                <Text
                  style={[styles.kvMono, { color: colors.text }]}
                  numberOfLines={1}
                >
                  {deviceId || 'Đang khởi tạo...'}
                </Text>
              </View>
              <TouchableOpacity
                onPress={() => copyWithFeedback('did', deviceId)}
                style={[styles.copyBtn, { backgroundColor: colors.primary }]}
              >
                <Text style={styles.copyBtnText}>
                  {copiedTag === 'did' ? 'Đã Copy ✓' : 'Copy ID'}
                </Text>
              </TouchableOpacity>
            </View>

            <View style={[styles.divider, { backgroundColor: colors.border }]} />

            <View style={styles.metricsGrid}>
              <View style={styles.metricCell}>
                <Text style={[styles.kvLabel, { color: colors.textMuted }]}>
                  IP HIỆN TẠI
                </Text>
                <Text
                  style={[
                    styles.kvValue,
                    {
                      color:
                        localStatus && !localStatus.ip_allowed
                          ? colors.rose
                          : colors.text,
                    },
                  ]}
                >
                  {ipText}
                </Text>
              </View>

              <View style={styles.metricCell}>
                <Text style={[styles.kvLabel, { color: colors.textMuted }]}>
                  HẠN MỨC THIẾT BỊ
                </Text>
                <Text style={[styles.kvValue, { color: colors.primary }]}>
                  {slotText}
                </Text>
              </View>
            </View>

            <Text style={[styles.deviceSubInfo, { color: colors.textSecondary }]}>
              Tên máy: {deviceName || 'Thiết bị di động'} • Nền tảng:{' '}
              {devicePlatform.toUpperCase() || 'MOBILE'} • Trạng thái:{' '}
              {directApiKey.trim()
                ? '⚡ Đang dùng Khóa AI Cá nhân'
                : localStatus?.allowed
                ? '✅ Được phép chấm bài qua Gateway'
                : demoMode && !gatewayUrl.trim()
                ? '🧪 Chấm thử Offline sẵn sàng'
                : localStatus?.message || 'Chưa kết nối Gateway'}
            </Text>
          </View>

          {/* Ô nhập Mã truy cập (Access Key) */}
          <View style={styles.keyHeaderRow}>
            <Text style={[styles.fieldLabel, { color: colors.text, marginBottom: 0 }]}>
              🔑 Mã truy cập được cấp (Access Key)
            </Text>
            <TouchableOpacity onPress={handleClearSavedAccessKey}>
              <Text style={[styles.clearSavedAccessText, { color: colors.rose }]}>
                Xóa mã đã lưu
              </Text>
            </TouchableOpacity>
          </View>
          <View style={styles.inlineInputRow}>
            <TextInput
              value={accessKey}
              onChangeText={setAccessKey}
              placeholder="Nhập mã (VD: GV-TOAN-01)"
              placeholderTextColor={colors.textMuted}
              autoCapitalize="characters"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  flex: 1,
                  backgroundColor: colors.inputBg,
                  color: colors.text,
                  borderColor: colors.borderStrong,
                },
              ]}
            />
            <TouchableOpacity
              disabled={activating}
              onPress={handleActivateAccessKey}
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
        </View>

        {/* Thẻ 2: Cấu hình Edge Gateway URL & Chế độ API Key Gemini cá nhân */}
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.text, marginBottom: 10 }]}>
            ⚙️ Cấu hình Cổng AI (Edge Gateway / Key Cá Nhân)
          </Text>

          <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
            Địa chỉ Serverless Edge Gateway URL (của trường / nhóm)
          </Text>
          <TextInput
            value={gatewayUrl}
            onChangeText={setGatewayUrl}
            placeholder={
              DEFAULT_GATEWAY_URL || 'VD: https://edumark-gateway.<ten-truong>.workers.dev'
            }
            placeholderTextColor={colors.textMuted}
            autoCapitalize="none"
            autoCorrect={false}
            keyboardType="url"
            style={[
              styles.input,
              {
                backgroundColor: colors.inputBg,
                color: colors.text,
                borderColor: colors.border,
              },
            ]}
          />

          <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 12 }]}>
            API Key Gemini cá nhân (tùy chọn — tự chấm thẳng trên máy không qua Gateway)
          </Text>
          <TextInput
            value={directApiKey}
            onChangeText={setDirectApiKey}
            placeholder="Dán AIza... (hoặc để trống nếu dùng Gateway / Chấm thử)"
            placeholderTextColor={colors.textMuted}
            autoCapitalize="none"
            autoCorrect={false}
            secureTextEntry
            style={[
              styles.input,
              {
                backgroundColor: colors.inputBg,
                color: colors.text,
                borderColor: colors.border,
              },
            ]}
          />
          <Text style={[styles.helperHint, { color: colors.textMuted }]}>
            {directApiKey.trim()
              ? '⚡ Đang bật Chế độ Key cá nhân: App gọi trực tiếp Gemini API từ máy bạn, lưu an toàn trong Keychain/Keystore.'
              : gatewayUrl.trim()
              ? '🛡️ Đang dùng Edge Gateway: Mọi lượt chấm đi qua cổng Check IP + Limit Device của trường/nhóm (không lộ API Key trong APK).'
              : demoMode
              ? '🧪 Đang dùng Chế độ Chấm thử Offline: Hoạt động ngay không cần cấu hình mạng hay khóa AI.'
              : '💡 Chưa chọn cổng AI: Hãy bật Chấm thử Offline ở trên, hoặc nhập Gateway URL / Gemini API Key cá nhân rồi bấm Lưu.'}
          </Text>

          <View style={styles.configActionsRow}>
            <TouchableOpacity
              disabled={savingConfig}
              onPress={handleSaveConnectionSettings}
              style={[styles.saveConfigBtn, { backgroundColor: colors.green }]}
            >
              <Text style={styles.saveConfigText}>💾 Lưu cấu hình kết nối</Text>
            </TouchableOpacity>

            {directApiKey ? (
              <TouchableOpacity
                onPress={async () => {
                  setDirectApiKey('');
                  await saveDirectApiKey('');
                  onConfigSaved();
                }}
                style={[styles.clearKeyBtn, { backgroundColor: colors.roseSoft }]}
              >
                <Text style={[styles.clearKeyText, { color: colors.rose }]}>
                  Xóa Key riêng
                </Text>
              </TouchableOpacity>
            ) : null}
          </View>
        </View>

        {/* Thẻ 3: Hướng dẫn gửi App $0 cho người khác (Samsung APK & iPhone Expo Go) */}
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <Text style={[styles.cardTitle, { color: colors.text }]}>
            🚀 Hướng dẫn gửi App $0 cho giáo viên khác
          </Text>
          <Text style={[styles.shareIntro, { color: colors.textSecondary }]}>
            Sao chép sẵn tin nhắn hướng dẫn chi tiết để dán thẳng qua Zalo / Messenger cho đồng nghiệp:
          </Text>

          {/* Khối Samsung / Android */}
          <View
            style={[
              styles.platformCard,
              { backgroundColor: colors.cardSoft, borderColor: colors.border },
            ]}
          >
            <View style={styles.platformHeader}>
              <Text style={[styles.platformTitle, { color: colors.text }]}>
                🤖 Máy Samsung / Android (.apk độc lập)
              </Text>
              <View style={[styles.zeroCostBadge, { backgroundColor: colors.greenSoft }]}>
                <Text style={[styles.zeroCostText, { color: colors.green }]}>$0 Vĩnh viễn</Text>
              </View>
            </View>
            <Text style={[styles.platformDesc, { color: colors.textSecondary }]}>
              Tải trực tiếp file EduMarkAI-Standalone.apk cài thành ứng dụng độc lập trên máy, không cần CH Play.
            </Text>
            <TouchableOpacity
              onPress={() => copyWithFeedback('samsung', samsungShareMessage)}
              style={[styles.copyShareBtn, { backgroundColor: colors.primary }]}
            >
              <Text style={styles.copyShareBtnText}>
                {copiedTag === 'samsung'
                  ? '✅ Đã chép hướng dẫn Samsung (Dán vào Zalo)'
                  : '📋 Copy hướng dẫn cài .APK cho Samsung'}
              </Text>
            </TouchableOpacity>
          </View>

          {/* Khối iPhone / iOS */}
          <View
            style={[
              styles.platformCard,
              { backgroundColor: colors.cardSoft, borderColor: colors.border, marginTop: 10 },
            ]}
          >
            <View style={styles.platformHeader}>
              <Text style={[styles.platformTitle, { color: colors.text }]}>
                🍎 Máy iPhone / iPad (Expo Go Native)
              </Text>
              <View style={[styles.zeroCostBadge, { backgroundColor: colors.accentSoft }]}>
                <Text
                  style={[
                    styles.zeroCostText,
                    { color: colors.mode === 'dark' ? colors.accent : colors.accentInk },
                  ]}
                >
                  Không hết hạn 7 ngày
                </Text>
              </View>
            </View>
            <Text style={[styles.platformDesc, { color: colors.textSecondary }]}>
              Tải ứng dụng chính hãng Expo Go trên App Store rồi mở dự án EduMark AI chạy mượt 60fps, không cần cắm máy tính.
            </Text>
            <TouchableOpacity
              onPress={() => copyWithFeedback('iphone', iphoneShareMessage)}
              style={[
                styles.copyShareBtn,
                { backgroundColor: colors.accent },
              ]}
            >
              <Text style={[styles.copyShareBtnText, { color: '#3A2600' }]}>
                {copiedTag === 'iphone'
                  ? '✅ Đã chép hướng dẫn iPhone (Dán vào Zalo)'
                  : '📋 Copy hướng dẫn mở Expo Go cho iPhone'}
              </Text>
            </TouchableOpacity>
          </View>
        </View>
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
  card: {
    borderRadius: 20,
    padding: 15,
  },
  demoRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
  },
  demoTextCol: {
    flex: 1,
  },
  demoDesc: {
    fontSize: 12,
    lineHeight: 17,
    marginTop: 5,
  },
  headerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 12,
    gap: 8,
  },
  cardTitle: {
    fontSize: 15,
    fontWeight: '800',
    flexShrink: 1,
  },
  refreshBtn: {
    paddingHorizontal: 11,
    paddingVertical: 6,
    borderRadius: 999,
  },
  refreshBtnText: {
    fontSize: 12,
    fontWeight: '700',
  },
  identityBox: {
    borderRadius: 15,
    borderWidth: 1,
    padding: 12,
    marginBottom: 14,
  },
  kvRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  kvCol: {
    flex: 1,
  },
  kvLabel: {
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 0.4,
    marginBottom: 3,
  },
  kvMono: {
    fontSize: 13,
    fontWeight: '800',
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
  },
  kvValue: {
    fontSize: 14,
    fontWeight: '800',
  },
  copyBtn: {
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 10,
  },
  copyBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  divider: {
    height: 1,
    marginVertical: 10,
  },
  metricsGrid: {
    flexDirection: 'row',
    gap: 12,
  },
  metricCell: {
    flex: 1,
  },
  deviceSubInfo: {
    fontSize: 11,
    lineHeight: 16,
    marginTop: 8,
  },
  keyHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 6,
  },
  clearSavedAccessText: {
    fontSize: 12,
    fontWeight: '700',
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '700',
    marginBottom: 6,
  },
  inlineInputRow: {
    flexDirection: 'row',
    gap: 8,
  },
  input: {
    height: 43,
    borderWidth: 1,
    borderRadius: 12,
    paddingHorizontal: 12,
    fontSize: 13,
    fontWeight: '600',
  },
  activateBtn: {
    paddingHorizontal: 14,
    height: 43,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  activateBtnText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  helperHint: {
    fontSize: 11,
    lineHeight: 16,
    marginTop: 7,
  },
  configActionsRow: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 12,
  },
  saveConfigBtn: {
    flex: 1,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  saveConfigText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  clearKeyBtn: {
    paddingHorizontal: 12,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  clearKeyText: {
    fontSize: 12,
    fontWeight: '800',
  },
  shareIntro: {
    fontSize: 12,
    lineHeight: 18,
    marginTop: 4,
    marginBottom: 12,
  },
  platformCard: {
    borderRadius: 15,
    borderWidth: 1,
    padding: 13,
  },
  platformHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 6,
    marginBottom: 5,
  },
  platformTitle: {
    fontSize: 14,
    fontWeight: '800',
    flexShrink: 1,
  },
  zeroCostBadge: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 999,
  },
  zeroCostText: {
    fontSize: 10,
    fontWeight: '800',
  },
  platformDesc: {
    fontSize: 12,
    lineHeight: 17,
    marginBottom: 10,
  },
  copyShareBtn: {
    height: 41,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  copyShareBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
});
