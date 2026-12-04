import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { StatusBar } from 'expo-status-bar';
import {
  SafeAreaProvider,
  useSafeAreaInsets,
} from 'react-native-safe-area-context';
import { AccessGateModal } from './src/components/AccessGateModal';
import { AppHeader } from './src/components/AppHeader';
import { UserGuideModal } from './src/components/UserGuideModal';
import {
  getOrCreateDeviceId,
  getSavedDemoMode,
  getSavedDirectApiKey,
  getSavedGatewayUrl,
  getSavedOnboardingCompleted,
  getSavedThemeMode,
  saveCaptureTipsHidden,
  saveDemoMode,
  saveOnboardingCompleted,
  saveThemeMode,
} from './src/core/deviceIdentity';
import { initLocalDb, saveLocalSubmission } from './src/core/localDb';
import {
  GatewayApiError,
  type AccessStatusResponse,
  type SubmissionRecord,
} from './src/core/types';
import { AccessShareScreen } from './src/screens/AccessShareScreen';
import { AdminHubScreen } from './src/screens/AdminHubScreen';
import { CaptureScreen } from './src/screens/CaptureScreen';
import { DataCrudScreen } from './src/screens/DataCrudScreen';
import { ReviewScreen } from './src/screens/ReviewScreen';
import { checkAccessStatus } from './src/services/gatewayClient';
import {
  buildSampleGuidedSubmission,
  type GuideTargetTab,
} from './src/services/userGuideData';
import {
  getFloatingCardShadow,
  getThemeColors,
  type ThemeMode,
} from './src/theme/colors';

type MainTab = 'capture' | 'review' | 'crud' | 'admin' | 'share';
type ConnectionMode = 'direct' | 'gateway' | 'demo' | 'unconfigured';

interface TabItem {
  id: MainTab;
  icon: string;
  label: string;
}

const TAB_ITEMS: TabItem[] = [
  { id: 'capture', icon: '📸', label: 'Chấm bài' },
  { id: 'review', icon: '📝', label: 'Đối soát' },
  { id: 'crud', icon: '📚', label: 'Kho bài' },
  { id: 'admin', icon: '🛡️', label: 'Quản trị' },
  { id: 'share', icon: '🔑', label: 'Thiết bị' },
];

function AppShell() {
  const insets = useSafeAreaInsets();
  const [themeMode, setThemeMode] = useState<ThemeMode>('light');
  const [activeTab, setActiveTab] = useState<MainTab>('capture');
  const [crudInitialSubTab, setCrudInitialSubTab] = useState<'submissions' | 'exams'>('submissions');
  const [activeSubmissionId, setActiveSubmissionId] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState<number>(0);

  const [accessStatus, setAccessStatus] = useState<AccessStatusResponse | null>(null);
  const [connectionMode, setConnectionMode] = useState<ConnectionMode>('unconfigured');
  const [gateModalVisible, setGateModalVisible] = useState<boolean>(false);
  const [gateError, setGateError] = useState<GatewayApiError | null>(null);

  const [guideVisible, setGuideVisible] = useState<boolean>(false);
  const [guideInitialTab, setGuideInitialTab] = useState<'tour' | 'handbook' | 'checklist'>('tour');
  const [isFirstRunGuide, setIsFirstRunGuide] = useState<boolean>(false);
  const [onboardingDone, setOnboardingDone] = useState<boolean>(true);
  const [tipsResetTick, setTipsResetTick] = useState<number>(0);

  const colors = getThemeColors(themeMode);
  const usingDirectApiKey = connectionMode === 'direct';
  const usingDemoMode = connectionMode === 'demo';
  const gatewayUnconfigured = connectionMode === 'unconfigured';

  const refreshAccessAndMode = useCallback(async () => {
    try {
      const [, directKey, gatewayUrl, demoMode] = await Promise.all([
        getOrCreateDeviceId(),
        getSavedDirectApiKey(),
        getSavedGatewayUrl(),
        getSavedDemoMode(),
      ]);
      const hasDirect = Boolean(directKey && directKey.trim().length > 0);
      const hasGateway = Boolean(gatewayUrl && gatewayUrl.trim().length > 0);
      const isDemo = Boolean(demoMode);

      if (hasDirect) {
        setConnectionMode('direct');
        setAccessStatus(null);
        return;
      }

      if (hasGateway) {
        setConnectionMode('gateway');
        const status = await checkAccessStatus(false);
        setAccessStatus(status);
        return;
      }

      if (isDemo) {
        setConnectionMode('demo');
        setAccessStatus(null);
        return;
      }

      setConnectionMode('unconfigured');
      setAccessStatus(null);
    } catch (err: unknown) {
      if (
        err instanceof GatewayApiError &&
        (err.errorCode === 'E009' || err.errorCode === 'E010')
      ) {
        setGateError(err);
        if (err.detail && typeof err.detail === 'object') {
          setAccessStatus((prev) => ({
            allowed: false,
            ip_allowed: err.errorCode !== 'E009',
            device_allowed: false,
            client_ip:
              typeof err.detail.client_ip === 'string'
                ? err.detail.client_ip
                : prev?.client_ip || '',
            ip_check_mode: prev?.ip_check_mode || 'blacklist',
            device_id:
              typeof err.detail.device_id === 'string'
                ? err.detail.device_id
                : prev?.device_id || '',
            device_status: prev?.device_status || 'unregistered',
            active_devices:
              typeof err.detail.active_devices === 'number'
                ? err.detail.active_devices
                : prev?.active_devices || 0,
            max_devices:
              typeof err.detail.max_devices === 'number'
                ? err.detail.max_devices
                : prev?.max_devices || 10,
            device_limit_enabled: true,
            require_access_key: Boolean(err.detail.require_access_key),
            access_key_valid: false,
            error_code: err.errorCode,
            message: err.message,
          }));
        }
      }
    }
  }, []);

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const [, savedTheme] = await Promise.all([
          initLocalDb(),
          getSavedThemeMode(),
        ]);
        if (mounted && (savedTheme === 'dark' || savedTheme === 'light')) {
          setThemeMode(savedTheme);
        }
      } catch {
        // Fallback to default light mode
      }

      try {
        const done = await getSavedOnboardingCompleted();
        if (mounted) {
          setOnboardingDone(done);
          if (!done) {
            setIsFirstRunGuide(true);
            setGuideInitialTab('tour');
            setGuideVisible(true);
          }
        }
      } catch {
        if (mounted) {
          setOnboardingDone(false);
          setIsFirstRunGuide(true);
          setGuideInitialTab('tour');
          setGuideVisible(true);
        }
      }

      if (mounted) {
        await refreshAccessAndMode();
      }
    })();
    return () => {
      mounted = false;
    };
  }, [refreshAccessAndMode]);

  const handleToggleTheme = async () => {
    const next: ThemeMode = themeMode === 'dark' ? 'light' : 'dark';
    setThemeMode(next);
    try {
      await saveThemeMode(next);
    } catch {
      // Ignore storage error
    }
  };

  const handleGatewayError = (err: GatewayApiError) => {
    setGateError(err);
    setGateModalVisible(true);
  };

  const handleSubmissionCreated = (sub: SubmissionRecord) => {
    setActiveSubmissionId(sub.submission_id);
    setRefreshTick((t) => t + 1);
    setActiveTab('review');
  };

  const handleBumpRefresh = () => {
    setRefreshTick((t) => t + 1);
  };

  const handleCloseGuide = useCallback(async (markCompleted = true) => {
    setGuideVisible(false);
    setIsFirstRunGuide(false);
    if (markCompleted) {
      setOnboardingDone(true);
      try {
        await saveOnboardingCompleted(true);
      } catch {
        // Soft storage fallback
      }
    }
  }, []);

  const handleGuideNavigateTab = useCallback(
    async (
      tab: GuideTargetTab,
      options?: { crudSubTab?: 'submissions' | 'exams' },
    ) => {
      if (tab === 'crud') {
        setCrudInitialSubTab(options?.crudSubTab || 'submissions');
      }
      setActiveTab(tab);
      setGuideVisible(false);
      setIsFirstRunGuide(false);
      setOnboardingDone(true);
      try {
        await saveOnboardingCompleted(true);
      } catch {
        // Ignore storage error
      }
    },
    [],
  );

  const handleLoadSampleSubmission = useCallback(async () => {
    try {
      if (connectionMode === 'unconfigured') {
        await saveDemoMode(true);
      }
      const sample = buildSampleGuidedSubmission();
      const saved = await saveLocalSubmission(sample);
      try {
        await saveOnboardingCompleted(true);
      } catch {
        // Soft storage fallback
      }
      setOnboardingDone(true);
      setGuideVisible(false);
      setIsFirstRunGuide(false);
      await refreshAccessAndMode();
      setRefreshTick((t) => t + 1);
      setActiveSubmissionId(saved.submission_id);
      setActiveTab('review');
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : 'Không thể nạp bài chấm mẫu vào kho cục bộ.';
      Alert.alert('Lỗi nạp bài mẫu', msg);
    }
  }, [connectionMode, refreshAccessAndMode]);

  const handleResetCaptureTips = useCallback(async () => {
    try {
      await saveCaptureTipsHidden(false);
    } catch {
      // Ignore storage error
    }
    setTipsResetTick((t) => t + 1);
  }, []);

  return (
    <View
      style={[
        styles.safeRoot,
        {
          backgroundColor: colors.bg,
          paddingTop: Math.max(insets.top, 8),
        },
      ]}
    >
      <StatusBar style={themeMode === 'dark' ? 'light' : 'dark'} />

      <AppHeader
        colors={colors}
        themeMode={themeMode}
        onToggleTheme={handleToggleTheme}
        accessStatus={accessStatus}
        usingDirectApiKey={usingDirectApiKey}
        usingDemoMode={usingDemoMode}
        gatewayUnconfigured={gatewayUnconfigured}
        onPressStatus={() => {
          if (
            connectionMode === 'gateway' &&
            accessStatus &&
            !accessStatus.allowed &&
            (accessStatus.error_code === 'E009' || accessStatus.error_code === 'E010')
          ) {
            setGateModalVisible(true);
          } else {
            setActiveTab('share');
          }
        }}
        onPressHelp={() => {
          setIsFirstRunGuide(false);
          setGuideInitialTab('tour');
          setGuideVisible(true);
        }}
        showHelpDot={!onboardingDone}
      />

      <View style={styles.screenViewport}>
        {activeTab === 'capture' ? (
          <CaptureScreen
            colors={colors}
            refreshTick={refreshTick}
            onSubmissionCreated={handleSubmissionCreated}
            onGatewayError={handleGatewayError}
            onOpenExamCrud={() => {
              setCrudInitialSubTab('exams');
              setActiveTab('crud');
            }}
            onOpenGuide={(initialTab = 'tour') => {
              setIsFirstRunGuide(false);
              setGuideInitialTab(initialTab);
              setGuideVisible(true);
            }}
            onLoadSampleSubmission={handleLoadSampleSubmission}
            tipsResetTick={tipsResetTick}
          />
        ) : null}

        {activeTab === 'review' ? (
          <ReviewScreen
            colors={colors}
            activeSubmissionId={activeSubmissionId}
            refreshTick={refreshTick}
            onSelectSubmissionId={(id) => setActiveSubmissionId(id)}
            onSubmissionUpdated={handleBumpRefresh}
            onGatewayError={handleGatewayError}
            onGoToCapture={() => setActiveTab('capture')}
            onGoToCrud={() => {
              setCrudInitialSubTab('submissions');
              setActiveTab('crud');
            }}
          />
        ) : null}

        {activeTab === 'crud' ? (
          <DataCrudScreen
            colors={colors}
            initialSubTab={crudInitialSubTab}
            refreshTick={refreshTick}
            onOpenSubmissionInReview={(subId) => {
              setActiveSubmissionId(subId);
              setActiveTab('review');
            }}
            onGatewayError={handleGatewayError}
            onDataChanged={handleBumpRefresh}
          />
        ) : null}

        {activeTab === 'admin' ? (
          <AdminHubScreen
            colors={colors}
            refreshTick={refreshTick}
            onPolicyChanged={() => {
              handleBumpRefresh();
              refreshAccessAndMode();
            }}
            onOpenShareSettings={() => setActiveTab('share')}
          />
        ) : null}

        {activeTab === 'share' ? (
          <AccessShareScreen
            colors={colors}
            accessStatus={accessStatus}
            refreshTick={refreshTick}
            onConfigSaved={() => {
              handleBumpRefresh();
              refreshAccessAndMode();
            }}
          />
        ) : null}
      </View>

      {/* Bottom Tab Bar chuẩn Android 16 Edge-to-Edge & iPhone Dynamic Island / Home Indicator */}
      <View
        style={[
          styles.tabBarWrap,
          {
            backgroundColor: colors.tabBarBg,
            marginBottom: Math.max(insets.bottom, 8),
          },
          getFloatingCardShadow(themeMode),
        ]}
      >
        {TAB_ITEMS.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <TouchableOpacity
              key={tab.id}
              activeOpacity={0.78}
              onPress={() => {
                if (tab.id === 'crud') {
                  setCrudInitialSubTab('submissions');
                }
                setActiveTab(tab.id);
              }}
              style={[
                styles.tabItem,
                active ? { backgroundColor: colors.primarySoft } : null,
              ]}
            >
              <Text style={styles.tabIcon}>{tab.icon}</Text>
              <Text
                style={[
                  styles.tabLabel,
                  {
                    color: active ? colors.primary : colors.textSecondary,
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

      <AccessGateModal
        visible={gateModalVisible}
        colors={colors}
        gateError={gateError}
        accessStatus={accessStatus}
        onClose={() => setGateModalVisible(false)}
        onActivated={(updatedStatus) => {
          if (updatedStatus) {
            setAccessStatus(updatedStatus);
          }
          setGateError(null);
          setGateModalVisible(false);
          handleBumpRefresh();
          refreshAccessAndMode();
        }}
        onJumpToAdmin={() => setActiveTab('admin')}
        onJumpToShareSettings={() => setActiveTab('share')}
      />

      <UserGuideModal
        visible={guideVisible}
        isFirstRun={isFirstRunGuide}
        initialTab={guideInitialTab}
        colors={colors}
        connectionConfigured={connectionMode !== 'unconfigured'}
        refreshTick={refreshTick}
        onClose={handleCloseGuide}
        onNavigateTab={handleGuideNavigateTab}
        onLoadSampleSubmission={handleLoadSampleSubmission}
        onResetCaptureTips={handleResetCaptureTips}
      />
    </View>
  );
}

export default function App() {
  return (
    <SafeAreaProvider>
      <AppShell />
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  safeRoot: {
    flex: 1,
  },
  screenViewport: {
    flex: 1,
  },
  tabBarWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-around',
    marginHorizontal: 10,
    paddingVertical: 6,
    paddingHorizontal: 6,
    borderRadius: 20,
  },
  tabItem: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingVertical: 6,
    paddingHorizontal: 2,
    borderRadius: 14,
  },
  tabIcon: {
    fontSize: 17,
    marginBottom: 2,
  },
  tabLabel: {
    fontSize: 10,
  },
});
