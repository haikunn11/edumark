import React from 'react';
import {
  Image,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { APP_VERSION } from '../core/config';
import type { AccessStatusResponse } from '../core/types';
import {
  getFloatingCardShadow,
  type ThemeColors,
  type ThemeMode,
} from '../theme/colors';

export interface AppHeaderProps {
  colors: ThemeColors;
  themeMode: ThemeMode;
  onToggleTheme: () => void;
  accessStatus: AccessStatusResponse | null;
  usingDirectApiKey: boolean;
  usingDemoMode?: boolean;
  gatewayUnconfigured?: boolean;
  onPressStatus: () => void;
  onPressHelp?: () => void;
  showHelpDot?: boolean;
}

export const AppHeader: React.FC<AppHeaderProps> = ({
  colors,
  themeMode,
  onToggleTheme,
  accessStatus,
  usingDirectApiKey,
  usingDemoMode = false,
  gatewayUnconfigured = false,
  onPressStatus,
  onPressHelp,
  showHelpDot = false,
}) => {
  const shortVersion = APP_VERSION ? `v${APP_VERSION.split('.').slice(0, 2).join('.')}` : 'v1.0';

  let dotColor = colors.textMuted;
  let statusBg = colors.cardSoft;
  let statusTextColor = colors.textSecondary;
  let statusLabel = 'Đang kiểm tra';
  let showStatusDot = true;

  if (usingDirectApiKey) {
    dotColor = colors.accent;
    statusBg = colors.accentSoft;
    statusTextColor = themeMode === 'dark' ? colors.accent : colors.accentInk;
    statusLabel = '⚡ Khóa AI Cá nhân';
    showStatusDot = false;
  } else if (usingDemoMode) {
    dotColor = colors.green;
    statusBg = colors.greenSoft;
    statusTextColor = colors.green;
    statusLabel = '🧪 Chấm thử Offline';
    showStatusDot = false;
  } else if (gatewayUnconfigured) {
    dotColor = colors.primary;
    statusBg = colors.primarySoft;
    statusTextColor = colors.primary;
    statusLabel = '⚙️ Chọn Cổng AI';
    showStatusDot = false;
  } else if (accessStatus) {
    if (accessStatus.allowed) {
      dotColor = colors.green;
      statusBg = colors.greenSoft;
      statusTextColor = colors.green;
      const slotInfo = accessStatus.device_limit_enabled
        ? `${accessStatus.active_devices}/${accessStatus.max_devices}`
        : 'Mở';
      statusLabel = `IP OK • ${slotInfo}`;
    } else if (!accessStatus.ip_allowed || accessStatus.error_code === 'E009') {
      dotColor = colors.rose;
      statusBg = colors.roseSoft;
      statusTextColor = colors.rose;
      statusLabel = 'IP bị chặn';
    } else {
      dotColor = colors.accent;
      statusBg = colors.accentSoft;
      statusTextColor = themeMode === 'dark' ? colors.accent : colors.accentInk;
      statusLabel = accessStatus.device_status === 'pending' ? 'Chờ duyệt' : 'Cần Mã Key';
    }
  }

  return (
    <View
      style={[
        styles.headerWrap,
        { backgroundColor: colors.card },
        getFloatingCardShadow(themeMode),
      ]}
    >
      <View style={styles.brandRow}>
        <Image
          source={require('../../assets/icon.png')}
          style={styles.logoIcon}
          resizeMode="cover"
        />
        <View style={styles.brandTextWrap}>
          <View style={styles.titleRow}>
            <Text style={[styles.brandTitle, { color: colors.text }]} numberOfLines={1}>
              EduMark AI
            </Text>
            <View style={[styles.versionBadge, { backgroundColor: colors.primarySoft }]}>
              <Text style={[styles.versionText, { color: colors.primary }]}>
                {shortVersion}
              </Text>
            </View>
          </View>
          <Text style={[styles.brandSub, { color: colors.textSecondary }]} numberOfLines={1}>
            {accessStatus?.client_ip
              ? `IP: ${accessStatus.client_ip}`
              : 'Chấm tự luận Toán AI độc lập'}
          </Text>
        </View>
      </View>

      <View style={styles.actionsRow}>
        <TouchableOpacity
          activeOpacity={0.78}
          onPress={onPressStatus}
          style={[styles.statusPill, { backgroundColor: statusBg }]}
        >
          {showStatusDot ? (
            <View style={[styles.statusDot, { backgroundColor: dotColor }]} />
          ) : null}
          <Text
            style={[styles.statusText, { color: statusTextColor }]}
            numberOfLines={1}
          >
            {statusLabel}
          </Text>
        </TouchableOpacity>

        <TouchableOpacity
          activeOpacity={0.78}
          onPress={onPressHelp}
          accessibilityLabel="Mở hướng dẫn sử dụng"
          style={[
            styles.themeBtn,
            {
              backgroundColor: showHelpDot ? colors.accentSoft : colors.cardSoft,
              borderColor: showHelpDot ? colors.accent : colors.border,
            },
          ]}
        >
          <Text style={styles.helpEmoji}>❓</Text>
          {showHelpDot ? (
            <View
              style={[
                styles.helpBadgeDot,
                { backgroundColor: colors.accent },
              ]}
            />
          ) : null}
        </TouchableOpacity>

        <TouchableOpacity
          activeOpacity={0.78}
          onPress={onToggleTheme}
          accessibilityLabel="Đổi giao diện Sáng hoặc Tối"
          style={[
            styles.themeBtn,
            {
              backgroundColor: colors.cardSoft,
              borderColor: colors.border,
            },
          ]}
        >
          <Text style={styles.themeEmoji}>{themeMode === 'dark' ? '☀️' : '🌙'}</Text>
        </TouchableOpacity>
      </View>
    </View>
  );
};

const styles = StyleSheet.create({
  headerWrap: {
    marginHorizontal: 12,
    marginTop: 6,
    marginBottom: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    borderRadius: 18,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  brandRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    flexShrink: 1,
  },
  logoIcon: {
    width: 36,
    height: 36,
    borderRadius: 10,
  },
  brandTextWrap: {
    flexShrink: 1,
  },
  titleRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  brandTitle: {
    fontSize: 16,
    fontWeight: '800',
    letterSpacing: -0.3,
  },
  versionBadge: {
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 999,
  },
  versionText: {
    fontSize: 10,
    fontWeight: '700',
  },
  brandSub: {
    fontSize: 11,
    marginTop: 1,
  },
  actionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
  },
  statusPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    paddingHorizontal: 8,
    paddingVertical: 6,
    borderRadius: 999,
    maxWidth: 138,
  },
  statusDot: {
    width: 7,
    height: 7,
    borderRadius: 999,
  },
  statusText: {
    fontSize: 11,
    fontWeight: '700',
  },
  themeBtn: {
    width: 34,
    height: 34,
    borderRadius: 11,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    position: 'relative',
  },
  helpEmoji: {
    fontSize: 14,
  },
  helpBadgeDot: {
    position: 'absolute',
    top: 3,
    right: 3,
    width: 8,
    height: 8,
    borderRadius: 999,
  },
  themeEmoji: {
    fontSize: 15,
  },
});
