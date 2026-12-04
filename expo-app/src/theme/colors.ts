import type { ViewStyle } from 'react-native';

export type ThemeMode = 'light' | 'dark';

export interface ThemeColors {
  mode: ThemeMode;
  bg: string;
  card: string;
  cardSoft: string;
  cardElevated: string;
  border: string;
  borderStrong: string;
  text: string;
  textSecondary: string;
  textMuted: string;
  primary: string;
  primarySoft: string;
  primaryText: string;
  accent: string;
  accentSoft: string;
  accentInk: string;
  green: string;
  greenSoft: string;
  rose: string;
  roseSoft: string;
  cyan: string;
  cyanSoft: string;
  purple: string;
  purpleSoft: string;
  inputBg: string;
  tabBarBg: string;
  overlay: string;
}

export const LIGHT_COLORS: ThemeColors = {
  mode: 'light',
  bg: '#DCE4EC',
  card: '#FFFFFF',
  cardSoft: '#F1F5F9',
  cardElevated: '#F8FAFC',
  border: '#CBD5E1',
  borderStrong: '#94A3B8',
  text: '#0F172A',
  textSecondary: '#475569',
  textMuted: '#64748B',
  primary: '#3382BF',
  primarySoft: '#E2EEF8',
  primaryText: '#FFFFFF',
  accent: '#F6AF2F',
  accentSoft: '#FEF3C7',
  accentInk: '#3A2600',
  green: '#10B981',
  greenSoft: '#DCFCE7',
  rose: '#E11D48',
  roseSoft: '#FFE4E6',
  cyan: '#0891B2',
  cyanSoft: '#CFFAFE',
  purple: '#7C3AED',
  purpleSoft: '#EDE9FE',
  inputBg: '#F8FAFC',
  tabBarBg: '#FFFFFF',
  overlay: 'rgba(15, 23, 42, 0.58)',
};

export const DARK_COLORS: ThemeColors = {
  mode: 'dark',
  bg: '#020617',
  card: '#0F172A',
  cardSoft: '#1E293B',
  cardElevated: '#172554',
  border: '#1E293B',
  borderStrong: '#334155',
  text: '#F8FAFC',
  textSecondary: '#94A3B8',
  textMuted: '#64748B',
  primary: '#38BDF8',
  primarySoft: 'rgba(56, 189, 248, 0.16)',
  primaryText: '#082F49',
  accent: '#F6AF2F',
  accentSoft: 'rgba(246, 175, 47, 0.18)',
  accentInk: '#FEF3C7',
  green: '#10B981',
  greenSoft: 'rgba(16, 185, 129, 0.18)',
  rose: '#FB7185',
  roseSoft: 'rgba(225, 29, 72, 0.22)',
  cyan: '#22D3EE',
  cyanSoft: 'rgba(34, 211, 238, 0.16)',
  purple: '#A78BFA',
  purpleSoft: 'rgba(167, 139, 250, 0.18)',
  inputBg: '#090F20',
  tabBarBg: '#0B1120',
  overlay: 'rgba(2, 6, 23, 0.78)',
};

export const THEME_COLORS: Record<ThemeMode, ThemeColors> = {
  light: LIGHT_COLORS,
  dark: DARK_COLORS,
};

export function getThemeColors(mode: ThemeMode): ThemeColors {
  return mode === 'dark' ? DARK_COLORS : LIGHT_COLORS;
}

export function getFloatingCardShadow(mode: ThemeMode): ViewStyle {
  if (mode === 'dark') {
    return {
      shadowColor: '#000000',
      shadowOffset: { width: 0, height: 8 },
      shadowOpacity: 0.45,
      shadowRadius: 16,
      elevation: 4,
      borderWidth: 1,
      borderColor: 'rgba(148, 163, 184, 0.14)',
    };
  }
  return {
    shadowColor: '#1E293B',
    shadowOffset: { width: 0, height: 8 },
    shadowOpacity: 0.09,
    shadowRadius: 18,
    elevation: 3,
    borderWidth: 1,
    borderColor: 'rgba(203, 213, 225, 0.65)',
  };
}
