import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Modal,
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
import { DEFAULT_APK_DOWNLOAD_URL } from '../core/config';
import {
  getSavedAdminToken,
  getSavedGatewayUrl,
  saveAdminToken,
} from '../core/deviceIdentity';
import {
  GatewayApiError,
  type AccessAuditLogDto,
  type AccessKeyDto,
  type AdminOverviewDto,
  type IpCheckMode,
  type IpRuleDto,
  type RegisteredDeviceDto,
  type SecuritySettingsDto,
} from '../core/types';
import {
  adminClearAuditLogs,
  adminCreateAccessKey,
  adminCreateDevice,
  adminCreateIpRule,
  adminDeleteAccessKey,
  adminDeleteDevice,
  adminDeleteIpRule,
  adminGetOverview,
  adminListAccessKeys,
  adminListAuditLogs,
  adminListDevices,
  adminListIpRules,
  adminRevokeAllDevices,
  adminUpdateAccessKey,
  adminUpdateDevice,
  adminUpdateIpRule,
  adminUpdateSettings,
} from '../services/gatewayClient';
import { getFloatingCardShadow, type ThemeColors } from '../theme/colors';

export interface AdminHubScreenProps {
  colors: ThemeColors;
  refreshTick: number;
  onPolicyChanged: () => void;
  onOpenShareSettings?: () => void;
}

type AdminSubTab = 'policy' | 'ip' | 'devices';

function unwrapList<T>(raw: unknown): T[] {
  if (Array.isArray(raw)) {
    return raw as T[];
  }
  if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>;
    for (const key of ['items', 'rules', 'keys', 'devices', 'logs', 'data']) {
      if (Array.isArray(obj[key])) {
        return obj[key] as T[];
      }
    }
  }
  return [];
}

function generateRandomCode(): string {
  const chars = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
  let part = '';
  for (let i = 0; i < 6; i += 1) {
    part += chars[Math.floor(Math.random() * chars.length)];
  }
  return `GV-${part}`;
}

export const AdminHubScreen: React.FC<AdminHubScreenProps> = ({
  colors,
  refreshTick,
  onPolicyChanged,
  onOpenShareSettings,
}) => {
  const [currentGatewayUrl, setCurrentGatewayUrl] = useState<string>('');
  const [adminToken, setAdminToken] = useState<string>('');
  const [showToken, setShowToken] = useState<boolean>(false);
  const [subTab, setSubTab] = useState<AdminSubTab>('policy');
  const [loading, setLoading] = useState<boolean>(false);
  const [authError, setAuthError] = useState<string>('');

  // Remote state
  const [overview, setOverview] = useState<AdminOverviewDto | null>(null);
  const [ipRules, setIpRules] = useState<IpRuleDto[]>([]);
  const [accessKeys, setAccessKeys] = useState<AccessKeyDto[]>([]);
  const [devices, setDevices] = useState<RegisteredDeviceDto[]>([]);
  const [auditLogs, setAuditLogs] = useState<AccessAuditLogDto[]>([]);

  // Sub-tab 1: Policy & AI Key form
  const [ipMode, setIpMode] = useState<IpCheckMode>('blacklist');
  const [deviceLimitEnabled, setDeviceLimitEnabled] = useState<boolean>(true);
  const [globalMaxDevices, setGlobalMaxDevices] = useState<string>('10');
  const [requireAccessKey, setRequireAccessKey] = useState<boolean>(false);
  const [requireApproval, setRequireApproval] = useState<boolean>(false);
  const [aiApiKeyOverride, setAiApiKeyOverride] = useState<string>('');
  const [clearAiKeyOverride, setClearAiKeyOverride] = useState<boolean>(false);
  const [visionModel, setVisionModel] = useState<string>('gemini-3-flash-preview');
  const [apkUrlDraft, setApkUrlDraft] = useState<string>(DEFAULT_APK_DOWNLOAD_URL);
  const [expoUrlDraft, setExpoUrlDraft] = useState<string>('');
  const [savingPolicy, setSavingPolicy] = useState<boolean>(false);

  // Sub-tab 2: IP Rules form & Edit modal
  const [newIpOrCidr, setNewIpOrCidr] = useState<string>('');
  const [newRuleType, setNewRuleType] = useState<'allow' | 'block'>('allow');
  const [newRuleLabel, setNewRuleLabel] = useState<string>('');
  const [editingRule, setEditingRule] = useState<IpRuleDto | null>(null);
  const [editRuleCidr, setEditRuleCidr] = useState<string>('');
  const [editRuleType, setEditRuleType] = useState<'allow' | 'block'>('allow');
  const [editRuleLabel, setEditRuleLabel] = useState<string>('');

  // Sub-tab 3: Access Keys & Devices forms + modals
  const [newKeyOwner, setNewKeyOwner] = useState<string>('');
  const [newKeyCode, setNewKeyCode] = useState<string>('');
  const [newKeyMaxDevices, setNewKeyMaxDevices] = useState<string>('2');
  const [newKeyAllowedCidr, setNewKeyAllowedCidr] = useState<string>('');
  const [copiedKeyId, setCopiedKeyId] = useState<string>('');

  const [editingKey, setEditingKey] = useState<AccessKeyDto | null>(null);
  const [editKeyOwner, setEditKeyOwner] = useState<string>('');
  const [editKeyMaxDevices, setEditKeyMaxDevices] = useState<string>('2');
  const [editKeyCidr, setEditKeyCidr] = useState<string>('');

  const [manualDeviceModal, setManualDeviceModal] = useState<boolean>(false);
  const [manualDeviceId, setManualDeviceId] = useState<string>('');
  const [manualDeviceName, setManualDeviceName] = useState<string>('');
  const [manualDevicePlatform, setManualDevicePlatform] = useState<'ios' | 'android'>('android');

  const [renamingDevice, setRenamingDevice] = useState<RegisteredDeviceDto | null>(null);
  const [renameDeviceText, setRenameDeviceText] = useState<string>('');

  const syncFormFromSettings = (s: SecuritySettingsDto) => {
    setIpMode(s.ip_check_mode || 'blacklist');
    setDeviceLimitEnabled(Boolean(s.device_limit_enabled));
    setGlobalMaxDevices(String(s.global_max_devices ?? 10));
    setRequireAccessKey(Boolean(s.require_access_key));
    setRequireApproval(Boolean(s.require_device_approval));
    setVisionModel(s.vision_model || 'gemini-3-flash-preview');
    setApkUrlDraft(s.apk_download_url || DEFAULT_APK_DOWNLOAD_URL);
    setExpoUrlDraft(s.expo_project_url || '');
  };

  const handleAdminError = useCallback((err: unknown) => {
    if (err instanceof GatewayApiError) {
      if (err.errorCode === 'E007' || err.status === 401 || err.status === 403) {
        setAuthError(
          err.message || 'Admin Token chưa đúng hoặc chưa được cấp quyền trên Edge Gateway.',
        );
        return;
      }
    }
    const msg = err instanceof Error ? err.message : 'Lỗi kết nối tới Edge Gateway.';
    Alert.alert('Thông báo Quản trị', msg);
  }, []);

  const fetchAllAdminData = useCallback(async () => {
    setLoading(true);
    setAuthError('');
    try {
      const [ov, rulesRaw, keysRaw, devsRaw, logsRaw] = await Promise.all([
        adminGetOverview(),
        adminListIpRules(),
        adminListAccessKeys(),
        adminListDevices(),
        adminListAuditLogs(),
      ]);
      setOverview(ov);
      if (ov?.settings) {
        syncFormFromSettings(ov.settings);
      }
      setIpRules(unwrapList<IpRuleDto>(rulesRaw));
      setAccessKeys(unwrapList<AccessKeyDto>(keysRaw));
      setDevices(unwrapList<RegisteredDeviceDto>(devsRaw));
      setAuditLogs(unwrapList<AccessAuditLogDto>(logsRaw));
    } catch (err: unknown) {
      handleAdminError(err);
    } finally {
      setLoading(false);
    }
  }, [handleAdminError]);

  useEffect(() => {
    (async () => {
      const [saved, gwUrl] = await Promise.all([
        getSavedAdminToken(),
        getSavedGatewayUrl(),
      ]);
      const cleanGw = (gwUrl || '').trim();
      setCurrentGatewayUrl(cleanGw);
      setAdminToken(saved);
      if (saved && cleanGw) {
        await fetchAllAdminData();
      } else if (!cleanGw) {
        setOverview(null);
      }
    })();
  }, [fetchAllAdminData, refreshTick]);

  const handleSaveTokenAndConnect = async () => {
    const cleaned = adminToken.trim();
    await saveAdminToken(cleaned);
    if (!cleaned) {
      setOverview(null);
      setAuthError('Đã xóa Admin Token lưu trên máy.');
      return;
    }
    const latestGw = ((await getSavedGatewayUrl()) || '').trim();
    setCurrentGatewayUrl(latestGw);
    if (!latestGw) {
      setOverview(null);
      setAuthError(
        'Chưa cấu hình địa chỉ Edge Gateway URL. Vui lòng sang tab "Thiết bị" để nhập URL trước.',
      );
      return;
    }
    await fetchAllAdminData();
  };

  // --- Sub-tab 1 Actions ---
  const handleWhitelistMyIp = async () => {
    const callerIp = overview?.caller_ip?.trim();
    if (!callerIp) {
      Alert.alert('Chưa có IP', 'Hãy kết nối Admin Token trước để lấy IP hiện tại.');
      return;
    }
    try {
      await adminCreateIpRule({
        ip_or_cidr: callerIp,
        rule_type: 'allow',
        label: 'IP máy Chủ dự án',
        is_active: true,
        expires_at: '',
      });
      await fetchAllAdminData();
      onPolicyChanged();
      Alert.alert('Đã thêm Whitelist', `Đã cho phép địa chỉ IP ${callerIp}.`);
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleSavePolicySettings = async () => {
    const maxDev = Math.max(1, Math.round(Number(globalMaxDevices) || 10));
    setSavingPolicy(true);
    try {
      const patch: Partial<SecuritySettingsDto> & Record<string, unknown> = {
        ip_check_mode: ipMode,
        device_limit_enabled: deviceLimitEnabled,
        global_max_devices: maxDev,
        require_access_key: requireAccessKey,
        require_device_approval: requireApproval,
        vision_model: visionModel.trim() || 'gemini-3-flash-preview',
        reasoning_model: visionModel.trim() || 'gemini-3-flash-preview',
        apk_download_url: apkUrlDraft.trim() || DEFAULT_APK_DOWNLOAD_URL,
        expo_project_url: expoUrlDraft.trim(),
      };
      if (clearAiKeyOverride) {
        patch.ai_api_key_override = '';
      } else if (aiApiKeyOverride.trim()) {
        patch.ai_api_key_override = aiApiKeyOverride.trim();
      }

      await adminUpdateSettings(patch);
      setAiApiKeyOverride('');
      setClearAiKeyOverride(false);
      await fetchAllAdminData();
      onPolicyChanged();
      Alert.alert(
        'Đã lưu chính sách Gateway',
        clearAiKeyOverride
          ? 'Đã xóa khóa AI ghi đè trong D1 (chuyển về dùng khóa mặc định của Worker) và cập nhật chính sách.'
          : 'Cấu hình Check IP, Limit Device và Khóa AI đã được cập nhật lên Edge Gateway.',
      );
    } catch (err: unknown) {
      handleAdminError(err);
    } finally {
      setSavingPolicy(false);
    }
  };

  // --- Sub-tab 2 Actions (IP Rules & Audit Logs) ---
  const handleAddIpRule = async () => {
    const cleanCidr = newIpOrCidr.trim();
    if (!cleanCidr) {
      Alert.alert('Thiếu IP / CIDR', 'Vui lòng nhập địa chỉ IP hoặc dải mạng CIDR.');
      return;
    }
    try {
      await adminCreateIpRule({
        ip_or_cidr: cleanCidr,
        rule_type: newRuleType,
        label: newRuleLabel.trim() || (newRuleType === 'allow' ? 'IP cho phép' : 'IP chặn'),
        is_active: true,
        expires_at: '',
      });
      setNewIpOrCidr('');
      setNewRuleLabel('');
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleToggleIpRule = async (rule: IpRuleDto) => {
    try {
      await adminUpdateIpRule(rule.rule_id, { is_active: !rule.is_active });
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleSaveEditedRule = async () => {
    if (!editingRule) return;
    try {
      await adminUpdateIpRule(editingRule.rule_id, {
        ip_or_cidr: editRuleCidr.trim() || editingRule.ip_or_cidr,
        rule_type: editRuleType,
        label: editRuleLabel.trim(),
      });
      setEditingRule(null);
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleDeleteIpRule = (rule: IpRuleDto) => {
    Alert.alert('Xóa quy tắc IP?', `Xóa quy tắc "${rule.ip_or_cidr}"?`, [
      { text: 'Hủy', style: 'cancel' },
      {
        text: 'Xóa',
        style: 'destructive',
        onPress: async () => {
          try {
            await adminDeleteIpRule(rule.rule_id);
            await fetchAllAdminData();
            onPolicyChanged();
          } catch (err: unknown) {
            handleAdminError(err);
          }
        },
      },
    ]);
  };

  const handleClearLogs = () => {
    Alert.alert('Xóa toàn bộ Nhật ký chặn?', 'Hành động này sẽ làm sạch bảng Audit Logs.', [
      { text: 'Hủy', style: 'cancel' },
      {
        text: 'Xóa nhật ký',
        style: 'destructive',
        onPress: async () => {
          try {
            await adminClearAuditLogs();
            await fetchAllAdminData();
          } catch (err: unknown) {
            handleAdminError(err);
          }
        },
      },
    ]);
  };

  // --- Sub-tab 3 Actions (Access Keys & Devices) ---
  const handleCreateKey = async () => {
    if (!newKeyOwner.trim()) {
      Alert.alert('Thiếu tên người nhận', 'Vui lòng nhập tên giáo viên hoặc đơn vị sử dụng.');
      return;
    }
    const finalCode = newKeyCode.trim().toUpperCase() || generateRandomCode();
    const maxDev = Math.max(1, Math.round(Number(newKeyMaxDevices) || 2));

    try {
      await adminCreateAccessKey({
        code: finalCode,
        owner_name: newKeyOwner.trim(),
        max_devices: maxDev,
        allowed_cidr: newKeyAllowedCidr.trim(),
        is_active: true,
        expires_at: '',
        note: '',
      });
      setNewKeyOwner('');
      setNewKeyCode('');
      setNewKeyMaxDevices('2');
      setNewKeyAllowedCidr('');
      await fetchAllAdminData();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleCopyInviteWithKey = async (k: AccessKeyDto) => {
    const apkLink = overview?.settings?.apk_download_url || DEFAULT_APK_DOWNLOAD_URL;
    const expoLink = overview?.settings?.expo_project_url || '';
    const msg = [
      `🎁 Cấp quyền sử dụng ứng dụng chấm Toán AI EduMark cho ${k.owner_name}:`,
      `🔑 Mã truy cập (Access Key): ${k.code} (Tối đa ${k.max_devices} máy)`,
      `🤖 Máy Samsung/Android: Tải & cài đặt file APK tại ${apkLink}`,
      expoLink
        ? `🍎 Máy iPhone: Tải ứng dụng "Expo Go" trên App Store → mở ${expoLink}`
        : `🍎 Máy iPhone: Tải ứng dụng "Expo Go" trên App Store → mở dự án EduMark AI`,
      `👉 Sau khi mở App, vào mục "Thiết bị" nhập mã ${k.code} để kích hoạt ngay!`,
    ].join('\n');

    await Clipboard.setStringAsync(msg);
    setCopiedKeyId(k.key_id);
    setTimeout(() => setCopiedKeyId(''), 2200);
  };

  const handleToggleKeyActive = async (k: AccessKeyDto) => {
    try {
      await adminUpdateAccessKey(k.key_id, { is_active: !k.is_active });
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleSaveEditedKey = async () => {
    if (!editingKey) return;
    try {
      await adminUpdateAccessKey(editingKey.key_id, {
        owner_name: editKeyOwner.trim() || editingKey.owner_name,
        max_devices: Math.max(1, Math.round(Number(editKeyMaxDevices) || editingKey.max_devices)),
        allowed_cidr: editKeyCidr.trim(),
      });
      setEditingKey(null);
      await fetchAllAdminData();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleDeleteKey = (k: AccessKeyDto) => {
    Alert.alert('Xóa Mã truy cập?', `Xóa mã "${k.code}" của ${k.owner_name}?`, [
      { text: 'Hủy', style: 'cancel' },
      {
        text: 'Xóa mã',
        style: 'destructive',
        onPress: async () => {
          try {
            await adminDeleteAccessKey(k.key_id);
            await fetchAllAdminData();
            onPolicyChanged();
          } catch (err: unknown) {
            handleAdminError(err);
          }
        },
      },
    ]);
  };

  const handleManualCreateDevice = async () => {
    const cleanDid = manualDeviceId.trim();
    if (!cleanDid) {
      Alert.alert('Thiếu Device ID', 'Vui lòng nhập mã Device ID của máy cần cấp quyền.');
      return;
    }
    try {
      await adminCreateDevice({
        device_id: cleanDid,
        device_name: manualDeviceName.trim() || 'Thiết bị cấp thủ công',
        platform: manualDevicePlatform,
        status: 'active',
        access_key_id: '',
      });
      setManualDeviceModal(false);
      setManualDeviceId('');
      setManualDeviceName('');
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleSetDeviceStatus = async (
    dev: RegisteredDeviceDto,
    nextStatus: 'active' | 'blocked' | 'pending',
  ) => {
    try {
      await adminUpdateDevice(dev.device_id, { status: nextStatus });
      await fetchAllAdminData();
      onPolicyChanged();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleSaveRenameDevice = async () => {
    if (!renamingDevice) return;
    try {
      await adminUpdateDevice(renamingDevice.device_id, {
        device_name: renameDeviceText.trim() || renamingDevice.device_name,
      });
      setRenamingDevice(null);
      await fetchAllAdminData();
    } catch (err: unknown) {
      handleAdminError(err);
    }
  };

  const handleRevokeSingleDevice = (dev: RegisteredDeviceDto) => {
    Alert.alert(
      'Thu hồi slot thiết bị?',
      `Xóa thiết bị "${dev.device_name}" (${dev.device_id}) để giải phóng slot?`,
      [
        { text: 'Hủy', style: 'cancel' },
        {
          text: 'Thu hồi',
          style: 'destructive',
          onPress: async () => {
            try {
              await adminDeleteDevice(dev.device_id);
              await fetchAllAdminData();
              onPolicyChanged();
            } catch (err: unknown) {
              handleAdminError(err);
            }
          },
        },
      ],
    );
  };

  const handleRevokeAll = () => {
    Alert.alert(
      'Thu hồi TẤT CẢ thiết bị?',
      'Toàn bộ máy iPhone/Samsung đã đăng ký sẽ bị gỡ khỏi danh sách và phải kích hoạt lại.',
      [
        { text: 'Hủy', style: 'cancel' },
        {
          text: 'Thu hồi tất cả',
          style: 'destructive',
          onPress: async () => {
            try {
              await adminRevokeAllDevices();
              await fetchAllAdminData();
              onPolicyChanged();
            } catch (err: unknown) {
              handleAdminError(err);
            }
          },
        },
      ],
    );
  };

  const isAiConfiguredOnGateway = Boolean(
    (overview?.settings as { ai_configured?: boolean } | undefined)?.ai_configured ||
      (overview?.ai_key_masked && overview.ai_key_masked !== 'Chưa cấu hình'),
  );
  const showOpenGatewayWarning = Boolean(
    overview?.settings &&
      isAiConfiguredOnGateway &&
      overview.settings.require_access_key === false &&
      overview.settings.ip_check_mode !== 'whitelist',
  );

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <ScrollView
        style={styles.scroll}
        contentContainerStyle={styles.content}
        keyboardShouldPersistTaps="handled"
        showsVerticalScrollIndicator={false}
      >
        {/* Trạng thái địa chỉ Edge Gateway hiện hành */}
        {currentGatewayUrl ? (
          <View
            style={[
              styles.gatewayBar,
              { backgroundColor: colors.primarySoft, borderColor: colors.primary },
            ]}
          >
            <View style={styles.flexOne}>
              <Text style={[styles.gatewayBarLabel, { color: colors.primary }]}>
                🌐 EDGE GATEWAY ĐANG QUẢN TRỊ
              </Text>
              <Text
                style={[styles.gatewayBarUrl, { color: colors.text }]}
                numberOfLines={1}
              >
                {currentGatewayUrl}
              </Text>
            </View>
            {onOpenShareSettings ? (
              <TouchableOpacity
                onPress={onOpenShareSettings}
                style={[styles.gatewaySwitchBtn, { backgroundColor: colors.card }]}
              >
                <Text style={[styles.gatewaySwitchBtnText, { color: colors.primary }]}>
                  Đổi URL
                </Text>
              </TouchableOpacity>
            ) : null}
          </View>
        ) : (
          <View
            style={[
              styles.gatewayEmptyBanner,
              { backgroundColor: colors.accentSoft, borderColor: colors.accent },
            ]}
          >
            <Text
              style={[
                styles.gatewayEmptyTitle,
                { color: colors.mode === 'dark' ? colors.accent : colors.accentInk },
              ]}
            >
              ⚙️ Chưa thiết lập địa chỉ Edge Gateway URL
            </Text>
            <Text style={[styles.gatewayEmptySub, { color: colors.textSecondary }]}>
              Hãy nhập địa chỉ Serverless Edge Gateway của bạn tại tab "Thiết bị" trước khi kết nối Admin Token.
            </Text>
            {onOpenShareSettings ? (
              <TouchableOpacity
                onPress={onOpenShareSettings}
                style={[styles.gatewayGoBtn, { backgroundColor: colors.primary }]}
              >
                <Text style={styles.gatewayGoBtnText}>
                  🔑 Mở tab Thiết bị để nhập Edge Gateway URL
                </Text>
              </TouchableOpacity>
            ) : null}
          </View>
        )}

        {/* Cảnh báo khi cổng AI đang mở không yêu cầu Access Key & không bật Whitelist */}
        {showOpenGatewayWarning ? (
          <View
            style={[
              styles.openAiWarnBanner,
              { backgroundColor: colors.accentSoft, borderColor: colors.accent },
            ]}
          >
            <Text
              style={[
                styles.openAiWarnText,
                { color: colors.mode === 'dark' ? colors.accent : colors.accentInk },
              ]}
            >
              ⚠️ Lưu ý: Cổng AI đang mở cho thiết bị mới chưa cần Access Key (tối đa{' '}
              {overview?.settings?.global_max_devices ?? 10} máy). Hãy bật 'Bắt buộc Access Key' nếu chia sẻ công khai.
            </Text>
          </View>
        ) : null}

        {/* Ô nhập & lưu Admin Token (SecureStore) */}
        <View
          style={[
            styles.card,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          <View style={styles.rowBetween}>
            <Text style={[styles.cardTitle, { color: colors.text }]}>
              🛡️ Xác thực Chủ dự án (Admin Token)
            </Text>
            <TouchableOpacity onPress={() => setShowToken((v) => !v)}>
              <Text style={[styles.toggleShowText, { color: colors.primary }]}>
                {showToken ? 'Ẩn mã' : 'Hiện mã'}
              </Text>
            </TouchableOpacity>
          </View>

          <View style={styles.tokenInputRow}>
            <TextInput
              value={adminToken}
              onChangeText={setAdminToken}
              placeholder="Nhập X-Admin-Token của Edge Gateway..."
              placeholderTextColor={colors.textMuted}
              secureTextEntry={!showToken}
              autoCapitalize="none"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  flex: 1,
                  backgroundColor: colors.inputBg,
                  color: colors.text,
                  borderColor: authError ? colors.rose : colors.borderStrong,
                },
              ]}
            />
            <TouchableOpacity
              disabled={loading}
              onPress={handleSaveTokenAndConnect}
              style={[styles.connectBtn, { backgroundColor: colors.primary }]}
            >
              {loading ? (
                <ActivityIndicator size="small" color="#FFFFFF" />
              ) : (
                <Text style={styles.connectBtnText}>Kết nối</Text>
              )}
            </TouchableOpacity>
          </View>

          {authError ? (
            <View style={[styles.errorBanner, { backgroundColor: colors.roseSoft }]}>
              <Text style={[styles.errorText, { color: colors.rose }]}>
                ⚠️ {authError}
              </Text>
            </View>
          ) : overview ? (
            <Text style={[styles.connectedHint, { color: colors.green }]}>
              ✅ Đã kết nối quyền Quản trị • IP máy bạn: {overview.caller_ip}
            </Text>
          ) : (
            <Text style={[styles.helperText, { color: colors.textMuted }]}>
              Lưu an toàn trong Keychain/Keystore. Admin hợp lệ luôn được bảo vệ Anti-Lockout.
            </Text>
          )}
        </View>

        {/* Thanh chuyển 3 Sub-tab Quản trị */}
        <View
          style={[
            styles.subTabBar,
            { backgroundColor: colors.card },
            getFloatingCardShadow(colors.mode),
          ]}
        >
          {(
            [
              { id: 'policy', label: 'Chính sách & AI' },
              { id: 'ip', label: `Check IP (${ipRules.length})` },
              { id: 'devices', label: `Key & Máy (${devices.length})` },
            ] as const
          ).map((tab) => {
            const active = subTab === tab.id;
            return (
              <TouchableOpacity
                key={tab.id}
                onPress={() => setSubTab(tab.id)}
                style={[
                  styles.subTabBtn,
                  active ? { backgroundColor: colors.primary } : null,
                ]}
              >
                <Text
                  style={[
                    styles.subTabText,
                    { color: active ? '#FFFFFF' : colors.textSecondary },
                  ]}
                  numberOfLines={1}
                >
                  {tab.label}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>

        {/* ================= SUB-TAB 1: CHÍNH SÁCH & KHÓA AI ================= */}
        {subTab === 'policy' ? (
          <>
            {/* Thống kê nhanh */}
            {overview?.counts ? (
              <View style={styles.statsRow}>
                {[
                  { label: 'Quy tắc IP', val: overview.counts.ip_rules, color: colors.primary },
                  { label: 'Mã Access Key', val: overview.counts.access_keys, color: colors.accent },
                  { label: 'Máy Active', val: overview.counts.active_devices, color: colors.green },
                  { label: 'Tổng thiết bị', val: overview.counts.total_devices, color: colors.text },
                ].map((st) => (
                  <View
                    key={st.label}
                    style={[
                      styles.statBox,
                      { backgroundColor: colors.card },
                      getFloatingCardShadow(colors.mode),
                    ]}
                  >
                    <Text style={[styles.statVal, { color: st.color }]}>{st.val}</Text>
                    <Text style={[styles.statLabel, { color: colors.textSecondary }]}>
                      {st.label}
                    </Text>
                  </View>
                ))}
              </View>
            ) : null}

            {/* Cổng Check IP & Limit Device */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <View style={styles.rowBetween}>
                <Text style={[styles.cardTitle, { color: colors.text }]}>
                  🌐 Chế độ Check IP tại Biên
                </Text>
                {overview?.caller_ip ? (
                  <TouchableOpacity
                    onPress={handleWhitelistMyIp}
                    style={[styles.whitelistMeBtn, { backgroundColor: colors.greenSoft }]}
                  >
                    <Text style={[styles.whitelistMeText, { color: colors.green }]}>
                      + Whitelist IP máy tôi
                    </Text>
                  </TouchableOpacity>
                ) : null}
              </View>

              <View style={styles.modeRow}>
                {(
                  [
                    { id: 'off', label: 'Off (Tắt)' },
                    { id: 'blacklist', label: 'Blacklist' },
                    { id: 'whitelist', label: 'Whitelist' },
                  ] as const
                ).map((m) => {
                  const active = ipMode === m.id;
                  return (
                    <TouchableOpacity
                      key={m.id}
                      onPress={() => setIpMode(m.id)}
                      style={[
                        styles.modeChip,
                        {
                          backgroundColor: active ? colors.primarySoft : colors.cardSoft,
                          borderColor: active ? colors.primary : colors.border,
                        },
                      ]}
                    >
                      <Text
                        style={{
                          fontSize: 12,
                          fontWeight: '800',
                          color: active ? colors.primary : colors.textSecondary,
                        }}
                      >
                        {m.label}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              <View style={[styles.switchRow, { borderTopColor: colors.border }]}>
                <View style={styles.switchTextCol}>
                  <Text style={[styles.switchTitle, { color: colors.text }]}>
                    Bật giới hạn số thiết bị (Limit Device)
                  </Text>
                  <Text style={[styles.switchSub, { color: colors.textMuted }]}>
                    Khóa cứng số máy đăng ký bền vững trên Cloudflare D1
                  </Text>
                </View>
                <Switch
                  value={deviceLimitEnabled}
                  onValueChange={setDeviceLimitEnabled}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                />
              </View>

              <View style={styles.inlineNumberRow}>
                <Text style={[styles.fieldLabelInline, { color: colors.textSecondary }]}>
                  Số thiết bị tối đa toàn hệ thống (global_max_devices):
                </Text>
                <TextInput
                  value={globalMaxDevices}
                  onChangeText={setGlobalMaxDevices}
                  keyboardType="number-pad"
                  style={[
                    styles.smallNumInput,
                    {
                      backgroundColor: colors.inputBg,
                      color: colors.primary,
                      borderColor: colors.primary,
                    },
                  ]}
                />
              </View>

              <View style={[styles.switchRow, { borderTopColor: colors.border }]}>
                <View style={styles.switchTextCol}>
                  <Text style={[styles.switchTitle, { color: colors.text }]}>
                    Bắt buộc có Mã truy cập (Require Access Key)
                  </Text>
                  <Text style={[styles.switchSub, { color: colors.textMuted }]}>
                    Mọi máy mới phải nhập Access Key hợp lệ mới được chấm
                  </Text>
                </View>
                <Switch
                  value={requireAccessKey}
                  onValueChange={setRequireAccessKey}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                />
              </View>

              <View style={[styles.switchRow, { borderTopColor: colors.border }]}>
                <View style={styles.switchTextCol}>
                  <Text style={[styles.switchTitle, { color: colors.text }]}>
                    Yêu cầu Admin duyệt máy mới (Require Approval)
                  </Text>
                  <Text style={[styles.switchSub, { color: colors.textMuted }]}>
                    Thiết bị mới vào trạng thái Pending chờ bạn bấm Duyệt
                  </Text>
                </View>
                <Switch
                  value={requireApproval}
                  onValueChange={setRequireApproval}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                />
              </View>
            </View>

            {/* Khóa AI Gemini & Link phân phối trên Gateway */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <Text style={[styles.cardTitle, { color: colors.text, marginBottom: 6 }]}>
                🤖 Khóa GEMINI_API_KEY bảo mật trên Edge Gateway
              </Text>
              <Text style={[styles.helperText, { color: colors.textSecondary, marginBottom: 8 }]}>
                Khóa đang dùng trên Gateway:{' '}
                <Text style={{ fontWeight: '800', color: colors.primary }}>
                  {overview?.ai_key_masked || 'Chưa cấu hình'}
                </Text>
              </Text>

              <TextInput
                value={aiApiKeyOverride}
                onChangeText={(txt) => {
                  setAiApiKeyOverride(txt);
                  if (txt.trim().length > 0 && clearAiKeyOverride) {
                    setClearAiKeyOverride(false);
                  }
                }}
                placeholder="Nhập GEMINI_API_KEY mới (để trống nếu giữ nguyên)..."
                placeholderTextColor={colors.textMuted}
                secureTextEntry
                autoCapitalize="none"
                autoCorrect={false}
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <TouchableOpacity
                activeOpacity={0.8}
                onPress={() => {
                  const next = !clearAiKeyOverride;
                  setClearAiKeyOverride(next);
                  if (next) {
                    setAiApiKeyOverride('');
                  }
                }}
                style={[
                  styles.clearOverrideRow,
                  {
                    backgroundColor: clearAiKeyOverride ? colors.roseSoft : colors.cardSoft,
                    borderColor: clearAiKeyOverride ? colors.rose : colors.border,
                  },
                ]}
              >
                <View
                  style={[
                    styles.clearOverrideCheckbox,
                    {
                      backgroundColor: clearAiKeyOverride ? colors.rose : colors.inputBg,
                      borderColor: clearAiKeyOverride ? colors.rose : colors.borderStrong,
                    },
                  ]}
                >
                  {clearAiKeyOverride ? (
                    <Text style={styles.clearOverrideCheckMark}>✓</Text>
                  ) : null}
                </View>
                <Text
                  style={[
                    styles.clearOverrideText,
                    { color: clearAiKeyOverride ? colors.rose : colors.textSecondary },
                  ]}
                >
                  Xóa khóa AI ghi đè (Dùng khóa mặc định Worker)
                </Text>
              </TouchableOpacity>

              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 10 }]}>
                Model AI mặc định
              </Text>
              <TextInput
                value={visionModel}
                onChangeText={setVisionModel}
                placeholder="gemini-3-flash-preview"
                placeholderTextColor={colors.textMuted}
                autoCapitalize="none"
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
                Link tải APK Samsung (hiển thị khi chia sẻ)
              </Text>
              <TextInput
                value={apkUrlDraft}
                onChangeText={setApkUrlDraft}
                autoCapitalize="none"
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
                Link mở dự án iPhone Expo Go (tùy chọn)
              </Text>
              <TextInput
                value={expoUrlDraft}
                onChangeText={setExpoUrlDraft}
                placeholder="exp://u.expo.dev/... hoặc https://expo.dev/..."
                placeholderTextColor={colors.textMuted}
                autoCapitalize="none"
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <TouchableOpacity
                disabled={savingPolicy}
                onPress={handleSavePolicySettings}
                style={[styles.primaryFullBtn, { backgroundColor: colors.green }]}
              >
                {savingPolicy ? (
                  <ActivityIndicator size="small" color="#FFFFFF" />
                ) : (
                  <Text style={styles.primaryFullBtnText}>
                    💾 Lưu Chính sách & Khóa AI lên Gateway
                  </Text>
                )}
              </TouchableOpacity>
            </View>
          </>
        ) : null}

        {/* ================= SUB-TAB 2: CHECK IP CRUD & AUDIT LOGS ================= */}
        {subTab === 'ip' ? (
          <>
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <Text style={[styles.cardTitle, { color: colors.text, marginBottom: 10 }]}>
                ➕ Thêm quy tắc IP hoặc dải mạng CIDR
              </Text>

              <TextInput
                value={newIpOrCidr}
                onChangeText={setNewIpOrCidr}
                placeholder="VD: 203.113.148.10 hoặc 113.160.0.0/16"
                placeholderTextColor={colors.textMuted}
                autoCapitalize="none"
                style={[
                  styles.input,
                  {
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <View style={[styles.modeRow, { marginTop: 8 }]}>
                <TouchableOpacity
                  onPress={() => setNewRuleType('allow')}
                  style={[
                    styles.modeChip,
                    {
                      backgroundColor:
                        newRuleType === 'allow' ? colors.greenSoft : colors.cardSoft,
                      borderColor:
                        newRuleType === 'allow' ? colors.green : colors.border,
                    },
                  ]}
                >
                  <Text
                    style={{
                      fontSize: 12,
                      fontWeight: '800',
                      color: newRuleType === 'allow' ? colors.green : colors.textSecondary,
                    }}
                  >
                    ✅ Allow (Cho phép)
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity
                  onPress={() => setNewRuleType('block')}
                  style={[
                    styles.modeChip,
                    {
                      backgroundColor:
                        newRuleType === 'block' ? colors.roseSoft : colors.cardSoft,
                      borderColor:
                        newRuleType === 'block' ? colors.rose : colors.border,
                    },
                  ]}
                >
                  <Text
                    style={{
                      fontSize: 12,
                      fontWeight: '800',
                      color: newRuleType === 'block' ? colors.rose : colors.textSecondary,
                    }}
                  >
                    ⛔ Block (Chặn)
                  </Text>
                </TouchableOpacity>
              </View>

              <TextInput
                value={newRuleLabel}
                onChangeText={setNewRuleLabel}
                placeholder="Nhãn ghi chú (VD: Wi-Fi Phòng Giáo vụ)"
                placeholderTextColor={colors.textMuted}
                style={[
                  styles.input,
                  {
                    marginTop: 8,
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />

              <TouchableOpacity
                onPress={handleAddIpRule}
                style={[styles.primaryFullBtn, { backgroundColor: colors.primary }]}
              >
                <Text style={styles.primaryFullBtnText}>+ Thêm quy tắc IP</Text>
              </TouchableOpacity>
            </View>

            {/* Danh sách IP Rules */}
            {ipRules.map((rule) => {
              const isAllow = rule.rule_type === 'allow';
              return (
                <View
                  key={rule.rule_id}
                  style={[
                    styles.card,
                    { backgroundColor: colors.card, opacity: rule.is_active ? 1 : 0.65 },
                    getFloatingCardShadow(colors.mode),
                  ]}
                >
                  <View style={styles.rowBetween}>
                    <View style={styles.flexOne}>
                      <Text style={[styles.monoBold, { color: colors.text }]}>
                        {rule.ip_or_cidr}
                      </Text>
                      <Text style={[styles.metaSmall, { color: colors.textSecondary }]}>
                        {rule.label || 'Không nhãn'} • Khớp: {rule.hit_count ?? 0} lượt
                      </Text>
                    </View>
                    <View
                      style={[
                        styles.typeBadge,
                        { backgroundColor: isAllow ? colors.greenSoft : colors.roseSoft },
                      ]}
                    >
                      <Text
                        style={{
                          fontSize: 10,
                          fontWeight: '800',
                          color: isAllow ? colors.green : colors.rose,
                        }}
                      >
                        {isAllow ? 'ALLOW' : 'BLOCK'}
                      </Text>
                    </View>
                  </View>

                  <View style={[styles.cardActions, { borderTopColor: colors.border }]}>
                    <TouchableOpacity
                      onPress={() => handleToggleIpRule(rule)}
                      style={[styles.actionChip, { backgroundColor: colors.cardSoft }]}
                    >
                      <Text style={{ fontSize: 12, fontWeight: '700', color: colors.text }}>
                        {rule.is_active ? '⏸ Tắt' : '▶ Bật'}
                      </Text>
                    </TouchableOpacity>

                    <TouchableOpacity
                      onPress={() => {
                        setEditingRule(rule);
                        setEditRuleCidr(rule.ip_or_cidr);
                        setEditRuleType(rule.rule_type);
                        setEditRuleLabel(rule.label || '');
                      }}
                      style={[styles.actionChip, { backgroundColor: colors.primarySoft }]}
                    >
                      <Text style={{ fontSize: 12, fontWeight: '700', color: colors.primary }}>
                        ✏️ Sửa
                      </Text>
                    </TouchableOpacity>

                    <TouchableOpacity
                      onPress={() => handleDeleteIpRule(rule)}
                      style={[styles.actionChip, { backgroundColor: colors.roseSoft }]}
                    >
                      <Text style={{ fontSize: 12, fontWeight: '700', color: colors.rose }}>
                        🗑️ Xóa
                      </Text>
                    </TouchableOpacity>
                  </View>
                </View>
              );
            })}

            {/* Nhật ký Audit Logs */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <View style={styles.rowBetween}>
                <Text style={[styles.cardTitle, { color: colors.text }]}>
                  📜 Nhật ký chặn & truy cập ({auditLogs.length})
                </Text>
                {auditLogs.length > 0 ? (
                  <TouchableOpacity onPress={handleClearLogs}>
                    <Text style={{ fontSize: 12, fontWeight: '800', color: colors.rose }}>
                      Xóa nhật ký
                    </Text>
                  </TouchableOpacity>
                ) : null}
              </View>

              {auditLogs.length === 0 ? (
                <Text style={[styles.helperText, { color: colors.textMuted, marginTop: 8 }]}>
                  Chưa có sự kiện chặn IP hoặc sai khóa nào được ghi nhận.
                </Text>
              ) : (
                auditLogs.slice(0, 20).map((lg) => (
                  <View
                    key={String(lg.log_id)}
                    style={[styles.logItem, { borderBottomColor: colors.border }]}
                  >
                    <Text style={[styles.logTitle, { color: colors.text }]}>
                      [{lg.action}] {lg.client_ip}
                    </Text>
                    <Text style={[styles.logMeta, { color: colors.textSecondary }]}>
                      {lg.reason || lg.path} • Máy: {lg.device_id || '—'}
                    </Text>
                  </View>
                ))
              )}
            </View>
          </>
        ) : null}

        {/* ================= SUB-TAB 3: ACCESS KEYS & DEVICES CRUD ================= */}
        {subTab === 'devices' ? (
          <>
            {/* Tạo Mã truy cập mới */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <Text style={[styles.cardTitle, { color: colors.text, marginBottom: 10 }]}>
                🔑 Cấp Mã truy cập (Access Key) mới
              </Text>

              <TextInput
                value={newKeyOwner}
                onChangeText={setNewKeyOwner}
                placeholder="Tên người nhận (VD: Cô Lan — Tổ Toán 9)"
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

              <View style={[styles.tokenInputRow, { marginTop: 8 }]}>
                <TextInput
                  value={newKeyCode}
                  onChangeText={setNewKeyCode}
                  placeholder="Mã code (để trống tự sinh)"
                  placeholderTextColor={colors.textMuted}
                  autoCapitalize="characters"
                  style={[
                    styles.input,
                    {
                      flex: 1,
                      backgroundColor: colors.inputBg,
                      color: colors.text,
                      borderColor: colors.border,
                    },
                  ]}
                />
                <TouchableOpacity
                  onPress={() => setNewKeyCode(generateRandomCode())}
                  style={[styles.genCodeBtn, { backgroundColor: colors.primarySoft }]}
                >
                  <Text style={{ fontSize: 12, fontWeight: '800', color: colors.primary }}>
                    🎲 Tự sinh
                  </Text>
                </TouchableOpacity>
              </View>

              <View style={[styles.tokenInputRow, { marginTop: 8 }]}>
                <View style={{ width: 110 }}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    Số máy tối đa
                  </Text>
                  <TextInput
                    value={newKeyMaxDevices}
                    onChangeText={setNewKeyMaxDevices}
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

                <View style={styles.flexOne}>
                  <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                    IP / CIDR cố định (tùy chọn)
                  </Text>
                  <TextInput
                    value={newKeyAllowedCidr}
                    onChangeText={setNewKeyAllowedCidr}
                    placeholder="Để trống = mọi IP"
                    placeholderTextColor={colors.textMuted}
                    autoCapitalize="none"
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

              <TouchableOpacity
                onPress={handleCreateKey}
                style={[styles.primaryFullBtn, { backgroundColor: colors.accent }]}
              >
                <Text style={[styles.primaryFullBtnText, { color: '#3A2600' }]}>
                  + Tạo Mã truy cập
                </Text>
              </TouchableOpacity>
            </View>

            {/* Danh sách Access Keys */}
            {accessKeys.map((k) => (
              <View
                key={k.key_id}
                style={[
                  styles.card,
                  { backgroundColor: colors.card, opacity: k.is_active ? 1 : 0.65 },
                  getFloatingCardShadow(colors.mode),
                ]}
              >
                <View style={styles.rowBetween}>
                  <View style={styles.flexOne}>
                    <Text style={[styles.monoBold, { color: colors.primary }]}>
                      {k.code}
                    </Text>
                    <Text style={[styles.keyOwnerText, { color: colors.text }]}>
                      {k.owner_name}
                    </Text>
                    <Text style={[styles.metaSmall, { color: colors.textSecondary }]}>
                      Đang dùng: {k.active_device_count ?? 0}/{k.max_devices} máy
                      {k.allowed_cidr ? ` • Khóa IP: ${k.allowed_cidr}` : ''}
                    </Text>
                  </View>

                  <TouchableOpacity
                    onPress={() => handleCopyInviteWithKey(k)}
                    style={[styles.zaloInviteBtn, { backgroundColor: colors.green }]}
                  >
                    <Text style={styles.zaloInviteText}>
                      {copiedKeyId === k.key_id ? 'Đã Copy ✓' : '📋 Copy gửi Zalo'}
                    </Text>
                  </TouchableOpacity>
                </View>

                <View style={[styles.cardActions, { borderTopColor: colors.border }]}>
                  <TouchableOpacity
                    onPress={() => {
                      setEditingKey(k);
                      setEditKeyOwner(k.owner_name);
                      setEditKeyMaxDevices(String(k.max_devices));
                      setEditKeyCidr(k.allowed_cidr || '');
                    }}
                    style={[styles.actionChip, { backgroundColor: colors.primarySoft }]}
                  >
                    <Text style={{ fontSize: 12, fontWeight: '700', color: colors.primary }}>
                      ✏️ Sửa hạn mức
                    </Text>
                  </TouchableOpacity>

                  <TouchableOpacity
                    onPress={() => handleToggleKeyActive(k)}
                    style={[styles.actionChip, { backgroundColor: colors.cardSoft }]}
                  >
                    <Text style={{ fontSize: 12, fontWeight: '700', color: colors.text }}>
                      {k.is_active ? '🔒 Khóa mã' : '🔓 Mở mã'}
                    </Text>
                  </TouchableOpacity>

                  <TouchableOpacity
                    onPress={() => handleDeleteKey(k)}
                    style={[styles.actionChip, { backgroundColor: colors.roseSoft }]}
                  >
                    <Text style={{ fontSize: 12, fontWeight: '700', color: colors.rose }}>
                      🗑️ Xóa
                    </Text>
                  </TouchableOpacity>
                </View>
              </View>
            ))}

            {/* Danh sách Thiết bị đã đăng ký */}
            <View
              style={[
                styles.card,
                { backgroundColor: colors.card },
                getFloatingCardShadow(colors.mode),
              ]}
            >
              <View style={styles.rowBetween}>
                <Text style={[styles.cardTitle, { color: colors.text }]}>
                  📱 Thiết bị ({devices.length})
                </Text>
                <View style={styles.deviceTopBtns}>
                  <TouchableOpacity
                    onPress={() => setManualDeviceModal(true)}
                    style={[styles.smallTopBtn, { backgroundColor: colors.primarySoft }]}
                  >
                    <Text style={{ fontSize: 11, fontWeight: '800', color: colors.primary }}>
                      + Thêm máy
                    </Text>
                  </TouchableOpacity>
                  {devices.length > 0 ? (
                    <TouchableOpacity
                      onPress={handleRevokeAll}
                      style={[styles.smallTopBtn, { backgroundColor: colors.roseSoft }]}
                    >
                      <Text style={{ fontSize: 11, fontWeight: '800', color: colors.rose }}>
                        Thu hồi tất cả
                      </Text>
                    </TouchableOpacity>
                  ) : null}
                </View>
              </View>

              {devices.length === 0 ? (
                <Text style={[styles.helperText, { color: colors.textMuted, marginTop: 8 }]}>
                  Chưa có thiết bị nào đăng ký trên Edge Gateway.
                </Text>
              ) : (
                devices.map((dev) => {
                  const stColor =
                    dev.status === 'active'
                      ? colors.green
                      : dev.status === 'pending'
                      ? colors.accent
                      : colors.rose;
                  const icon =
                    dev.platform === 'ios' ? '🍎' : dev.platform === 'android' ? '🤖' : '📱';
                  return (
                    <View
                      key={dev.device_id}
                      style={[styles.deviceItem, { borderTopColor: colors.border }]}
                    >
                      <View style={styles.rowBetween}>
                        <View style={styles.flexOne}>
                          <Text style={[styles.deviceNameText, { color: colors.text }]}>
                            {icon} {dev.device_name}
                          </Text>
                          <Text style={[styles.metaSmall, { color: colors.textMuted }]}>
                            ID: {dev.device_id}
                          </Text>
                          <Text style={[styles.metaSmall, { color: colors.textSecondary }]}>
                            IP cuối: {dev.last_ip || dev.first_ip || '—'} •{' '}
                            {dev.request_count ?? 0} lượt gọi
                            {dev.access_key_code ? ` • Key: ${dev.access_key_code}` : ''}
                          </Text>
                        </View>
                        <Text style={{ fontSize: 11, fontWeight: '900', color: stColor }}>
                          {dev.status.toUpperCase()}
                        </Text>
                      </View>

                      <View style={styles.deviceActionsWrap}>
                        {dev.status !== 'active' ? (
                          <TouchableOpacity
                            onPress={() => handleSetDeviceStatus(dev, 'active')}
                            style={[styles.actionChip, { backgroundColor: colors.greenSoft }]}
                          >
                            <Text
                              style={{ fontSize: 11, fontWeight: '800', color: colors.green }}
                            >
                              ✅ Duyệt
                            </Text>
                          </TouchableOpacity>
                        ) : null}

                        <TouchableOpacity
                          onPress={() => {
                            setRenamingDevice(dev);
                            setRenameDeviceText(dev.device_name);
                          }}
                          style={[styles.actionChip, { backgroundColor: colors.cardSoft }]}
                        >
                          <Text
                            style={{ fontSize: 11, fontWeight: '700', color: colors.text }}
                          >
                            ✏️ Đổi tên
                          </Text>
                        </TouchableOpacity>

                        {dev.status !== 'blocked' ? (
                          <TouchableOpacity
                            onPress={() => handleSetDeviceStatus(dev, 'blocked')}
                            style={[styles.actionChip, { backgroundColor: colors.accentSoft }]}
                          >
                            <Text
                              style={{
                                fontSize: 11,
                                fontWeight: '800',
                                color:
                                  colors.mode === 'dark' ? colors.accent : colors.accentInk,
                              }}
                            >
                              🚫 Khóa
                            </Text>
                          </TouchableOpacity>
                        ) : null}

                        <TouchableOpacity
                          onPress={() => handleRevokeSingleDevice(dev)}
                          style={[styles.actionChip, { backgroundColor: colors.roseSoft }]}
                        >
                          <Text
                            style={{ fontSize: 11, fontWeight: '800', color: colors.rose }}
                          >
                            🗑️ Thu hồi slot
                          </Text>
                        </TouchableOpacity>
                      </View>
                    </View>
                  );
                })
              )}
            </View>
          </>
        ) : null}
      </ScrollView>

      {/* Modal Sửa quy tắc IP */}
      <Modal
        visible={Boolean(editingRule)}
        transparent
        animationType="fade"
        onRequestClose={() => setEditingRule(null)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View style={[styles.modalCard, { backgroundColor: colors.card }]}>
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <Text style={[styles.modalTitle, { color: colors.text }]}>Sửa quy tắc IP</Text>
              <TextInput
                value={editRuleCidr}
                onChangeText={setEditRuleCidr}
                autoCapitalize="none"
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <View style={[styles.modeRow, { marginVertical: 8 }]}>
                {(['allow', 'block'] as const).map((rt) => (
                  <TouchableOpacity
                    key={rt}
                    onPress={() => setEditRuleType(rt)}
                    style={[
                      styles.modeChip,
                      {
                        backgroundColor:
                          editRuleType === rt ? colors.primarySoft : colors.cardSoft,
                        borderColor: editRuleType === rt ? colors.primary : colors.border,
                      },
                    ]}
                  >
                    <Text
                      style={{
                        fontSize: 12,
                        fontWeight: '800',
                        color: editRuleType === rt ? colors.primary : colors.textSecondary,
                      }}
                    >
                      {rt.toUpperCase()}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>
              <TextInput
                value={editRuleLabel}
                onChangeText={setEditRuleLabel}
                placeholder="Nhãn ghi chú"
                placeholderTextColor={colors.textMuted}
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <View style={styles.modalBtns}>
                <TouchableOpacity
                  onPress={() => setEditingRule(null)}
                  style={[styles.modalBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleSaveEditedRule}
                  style={[styles.modalBtn, { backgroundColor: colors.primary }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Lưu</Text>
                </TouchableOpacity>
              </View>
            </ScrollView>
          </View>
        </KeyboardAvoidingView>
      </Modal>

      {/* Modal Sửa hạn mức Access Key */}
      <Modal
        visible={Boolean(editingKey)}
        transparent
        animationType="fade"
        onRequestClose={() => setEditingKey(null)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View style={[styles.modalCard, { backgroundColor: colors.card }]}>
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <Text style={[styles.modalTitle, { color: colors.text }]}>
                Sửa Mã truy cập {editingKey?.code}
              </Text>
              <Text style={[styles.fieldLabel, { color: colors.textSecondary }]}>
                Tên người nhận
              </Text>
              <TextInput
                value={editKeyOwner}
                onChangeText={setEditKeyOwner}
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 8 }]}>
                Số thiết bị tối đa
              </Text>
              <TextInput
                value={editKeyMaxDevices}
                onChangeText={setEditKeyMaxDevices}
                keyboardType="number-pad"
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <Text style={[styles.fieldLabel, { color: colors.textSecondary, marginTop: 8 }]}>
                IP / CIDR cố định
              </Text>
              <TextInput
                value={editKeyCidr}
                onChangeText={setEditKeyCidr}
                placeholder="Để trống nếu không khóa IP"
                placeholderTextColor={colors.textMuted}
                autoCapitalize="none"
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <View style={styles.modalBtns}>
                <TouchableOpacity
                  onPress={() => setEditingKey(null)}
                  style={[styles.modalBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleSaveEditedKey}
                  style={[styles.modalBtn, { backgroundColor: colors.primary }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Cập nhật</Text>
                </TouchableOpacity>
              </View>
            </ScrollView>
          </View>
        </KeyboardAvoidingView>
      </Modal>

      {/* Modal Thêm thiết bị thủ công */}
      <Modal
        visible={manualDeviceModal}
        transparent
        animationType="fade"
        onRequestClose={() => setManualDeviceModal(false)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View style={[styles.modalCard, { backgroundColor: colors.card }]}>
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <Text style={[styles.modalTitle, { color: colors.text }]}>
                Cấp quyền trực tiếp theo Device ID
              </Text>
              <TextInput
                value={manualDeviceId}
                onChangeText={setManualDeviceId}
                placeholder="Mã Device ID (VD: dev_a1b2c3...)"
                placeholderTextColor={colors.textMuted}
                autoCapitalize="none"
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <TextInput
                value={manualDeviceName}
                onChangeText={setManualDeviceName}
                placeholder="Tên gợi nhớ (VD: iPhone Cô Mai)"
                placeholderTextColor={colors.textMuted}
                style={[
                  styles.input,
                  {
                    marginTop: 8,
                    backgroundColor: colors.inputBg,
                    color: colors.text,
                    borderColor: colors.border,
                  },
                ]}
              />
              <View style={[styles.modeRow, { marginTop: 8 }]}>
                {(['android', 'ios'] as const).map((pf) => (
                  <TouchableOpacity
                    key={pf}
                    onPress={() => setManualDevicePlatform(pf)}
                    style={[
                      styles.modeChip,
                      {
                        backgroundColor:
                          manualDevicePlatform === pf ? colors.primarySoft : colors.cardSoft,
                        borderColor:
                          manualDevicePlatform === pf ? colors.primary : colors.border,
                      },
                    ]}
                  >
                    <Text
                      style={{
                        fontSize: 12,
                        fontWeight: '800',
                        color:
                          manualDevicePlatform === pf ? colors.primary : colors.textSecondary,
                      }}
                    >
                      {pf === 'android' ? '🤖 Samsung / Android' : '🍎 iPhone / iOS'}
                    </Text>
                  </TouchableOpacity>
                ))}
              </View>
              <View style={styles.modalBtns}>
                <TouchableOpacity
                  onPress={() => setManualDeviceModal(false)}
                  style={[styles.modalBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleManualCreateDevice}
                  style={[styles.modalBtn, { backgroundColor: colors.green }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Cấp quyền Active</Text>
                </TouchableOpacity>
              </View>
            </ScrollView>
          </View>
        </KeyboardAvoidingView>
      </Modal>

      {/* Modal Đổi tên thiết bị */}
      <Modal
        visible={Boolean(renamingDevice)}
        transparent
        animationType="fade"
        onRequestClose={() => setRenamingDevice(null)}
      >
        <KeyboardAvoidingView
          style={[styles.modalBackdrop, { backgroundColor: colors.overlay }]}
          behavior={Platform.OS === 'ios' ? 'padding' : undefined}
        >
          <View style={[styles.modalCard, { backgroundColor: colors.card }]}>
            <ScrollView
              keyboardShouldPersistTaps="handled"
              showsVerticalScrollIndicator={false}
            >
              <Text style={[styles.modalTitle, { color: colors.text }]}>Đổi tên thiết bị</Text>
              <TextInput
                value={renameDeviceText}
                onChangeText={setRenameDeviceText}
                style={[
                  styles.input,
                  { backgroundColor: colors.inputBg, color: colors.text, borderColor: colors.border },
                ]}
              />
              <View style={styles.modalBtns}>
                <TouchableOpacity
                  onPress={() => setRenamingDevice(null)}
                  style={[styles.modalBtn, { backgroundColor: colors.cardSoft }]}
                >
                  <Text style={{ color: colors.textSecondary, fontWeight: '700' }}>Hủy</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  onPress={handleSaveRenameDevice}
                  style={[styles.modalBtn, { backgroundColor: colors.primary }]}
                >
                  <Text style={{ color: '#FFFFFF', fontWeight: '800' }}>Lưu tên</Text>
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
  scroll: {
    flex: 1,
  },
  content: {
    paddingHorizontal: 12,
    paddingBottom: 32,
    gap: 11,
  },
  gatewayBar: {
    borderRadius: 15,
    borderWidth: 1,
    paddingHorizontal: 13,
    paddingVertical: 10,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  gatewayBarLabel: {
    fontSize: 10,
    fontWeight: '800',
    letterSpacing: 0.4,
  },
  gatewayBarUrl: {
    fontSize: 12,
    fontWeight: '700',
    marginTop: 2,
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
  },
  gatewaySwitchBtn: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 9,
  },
  gatewaySwitchBtnText: {
    fontSize: 12,
    fontWeight: '800',
  },
  gatewayEmptyBanner: {
    borderRadius: 16,
    borderWidth: 1.5,
    padding: 13,
  },
  gatewayEmptyTitle: {
    fontSize: 13,
    fontWeight: '800',
    marginBottom: 4,
  },
  gatewayEmptySub: {
    fontSize: 12,
    lineHeight: 17,
  },
  gatewayGoBtn: {
    marginTop: 10,
    height: 40,
    borderRadius: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  gatewayGoBtnText: {
    color: '#FFFFFF',
    fontSize: 12,
    fontWeight: '800',
  },
  openAiWarnBanner: {
    borderRadius: 15,
    borderWidth: 1.5,
    padding: 12,
  },
  openAiWarnText: {
    fontSize: 12,
    fontWeight: '700',
    lineHeight: 18,
  },
  clearOverrideRow: {
    marginTop: 9,
    borderRadius: 10,
    borderWidth: 1,
    paddingHorizontal: 10,
    paddingVertical: 9,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  clearOverrideCheckbox: {
    width: 19,
    height: 19,
    borderRadius: 5,
    borderWidth: 1.5,
    alignItems: 'center',
    justifyContent: 'center',
  },
  clearOverrideCheckMark: {
    color: '#FFFFFF',
    fontSize: 11,
    fontWeight: '900',
  },
  clearOverrideText: {
    flex: 1,
    fontSize: 12,
    fontWeight: '700',
  },
  card: {
    borderRadius: 19,
    padding: 14,
  },
  rowBetween: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  flexOne: {
    flex: 1,
  },
  cardTitle: {
    fontSize: 14,
    fontWeight: '800',
    flexShrink: 1,
  },
  toggleShowText: {
    fontSize: 12,
    fontWeight: '700',
  },
  tokenInputRow: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 8,
  },
  input: {
    height: 42,
    borderWidth: 1,
    borderRadius: 11,
    paddingHorizontal: 11,
    fontSize: 13,
    fontWeight: '600',
  },
  connectBtn: {
    paddingHorizontal: 15,
    height: 42,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  connectBtnText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '800',
  },
  errorBanner: {
    marginTop: 8,
    padding: 9,
    borderRadius: 10,
  },
  errorText: {
    fontSize: 12,
    fontWeight: '700',
  },
  connectedHint: {
    fontSize: 12,
    fontWeight: '700',
    marginTop: 7,
  },
  helperText: {
    fontSize: 11,
    lineHeight: 16,
    marginTop: 6,
  },
  subTabBar: {
    padding: 4,
    borderRadius: 14,
    flexDirection: 'row',
    gap: 4,
  },
  subTabBtn: {
    flex: 1,
    paddingVertical: 9,
    paddingHorizontal: 4,
    borderRadius: 10,
    alignItems: 'center',
  },
  subTabText: {
    fontSize: 12,
    fontWeight: '800',
  },
  statsRow: {
    flexDirection: 'row',
    gap: 8,
  },
  statBox: {
    flex: 1,
    borderRadius: 14,
    paddingVertical: 10,
    paddingHorizontal: 6,
    alignItems: 'center',
  },
  statVal: {
    fontSize: 18,
    fontWeight: '900',
  },
  statLabel: {
    fontSize: 10,
    fontWeight: '700',
    marginTop: 2,
    textAlign: 'center',
  },
  whitelistMeBtn: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 999,
  },
  whitelistMeText: {
    fontSize: 11,
    fontWeight: '800',
  },
  modeRow: {
    flexDirection: 'row',
    gap: 7,
    marginTop: 10,
  },
  modeChip: {
    flex: 1,
    paddingVertical: 9,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: 'center',
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
    marginTop: 12,
    paddingTop: 11,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  switchTextCol: {
    flex: 1,
  },
  switchTitle: {
    fontSize: 13,
    fontWeight: '700',
  },
  switchSub: {
    fontSize: 11,
    marginTop: 2,
  },
  inlineNumberRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginTop: 10,
    gap: 8,
  },
  fieldLabelInline: {
    flex: 1,
    fontSize: 12,
    fontWeight: '600',
  },
  smallNumInput: {
    width: 72,
    height: 38,
    borderWidth: 1.5,
    borderRadius: 10,
    textAlign: 'center',
    fontSize: 14,
    fontWeight: '800',
  },
  fieldLabel: {
    fontSize: 11,
    fontWeight: '700',
    marginBottom: 4,
  },
  primaryFullBtn: {
    marginTop: 12,
    height: 44,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  primaryFullBtnText: {
    color: '#FFFFFF',
    fontSize: 13,
    fontWeight: '900',
  },
  monoBold: {
    fontSize: 14,
    fontWeight: '800',
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
  },
  metaSmall: {
    fontSize: 11,
    marginTop: 2,
  },
  typeBadge: {
    paddingHorizontal: 9,
    paddingVertical: 4,
    borderRadius: 999,
  },
  cardActions: {
    marginTop: 10,
    paddingTop: 9,
    borderTopWidth: StyleSheet.hairlineWidth,
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 7,
  },
  actionChip: {
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 9,
  },
  logItem: {
    paddingVertical: 8,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  logTitle: {
    fontSize: 12,
    fontWeight: '800',
  },
  logMeta: {
    fontSize: 11,
    marginTop: 2,
  },
  genCodeBtn: {
    paddingHorizontal: 12,
    height: 42,
    borderRadius: 11,
    alignItems: 'center',
    justifyContent: 'center',
  },
  keyOwnerText: {
    fontSize: 13,
    fontWeight: '700',
    marginTop: 2,
  },
  zaloInviteBtn: {
    paddingHorizontal: 11,
    paddingVertical: 8,
    borderRadius: 10,
  },
  zaloInviteText: {
    color: '#FFFFFF',
    fontSize: 11,
    fontWeight: '800',
  },
  deviceTopBtns: {
    flexDirection: 'row',
    gap: 6,
  },
  smallTopBtn: {
    paddingHorizontal: 9,
    paddingVertical: 5,
    borderRadius: 8,
  },
  deviceItem: {
    marginTop: 11,
    paddingTop: 11,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  deviceNameText: {
    fontSize: 13,
    fontWeight: '800',
  },
  deviceActionsWrap: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
    marginTop: 8,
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
  modalTitle: {
    fontSize: 16,
    fontWeight: '800',
    marginBottom: 10,
  },
  modalBtns: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    gap: 8,
    marginTop: 14,
  },
  modalBtn: {
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderRadius: 10,
  },
});
