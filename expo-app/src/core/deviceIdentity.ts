import * as SecureStore from 'expo-secure-store';
import * as Crypto from 'expo-crypto';
import { Platform } from 'react-native';
import { DEFAULT_GATEWAY_URL } from './config';

const KEY_DEVICE_ID = 'edumark_device_id';
const KEY_ACCESS_KEY = 'edumark_access_key';
const KEY_ADMIN_TOKEN = 'edumark_admin_token';
const KEY_GATEWAY_URL = 'edumark_gateway_url';
const KEY_DIRECT_API_KEY = 'edumark_direct_api_key';
const KEY_THEME_MODE = 'edumark_theme_mode';
const KEY_DEMO_MODE = 'edumark_demo_mode';
const KEY_ONBOARDING_DONE = 'edumark_onboarding_v1_done';
const KEY_CAPTURE_TIPS_HIDDEN = 'edumark_capture_tips_hidden';

const memoryStore = new Map<string, string>();
let secureStoreSupportedPromise: Promise<boolean> | null = null;
let deviceIdInflight: Promise<string> | null = null;

interface WebStorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

function getWebLocalStorage(): WebStorageLike | null {
  try {
    const g = globalThis as unknown as { localStorage?: WebStorageLike };
    if (g.localStorage && typeof g.localStorage.getItem === 'function') {
      return g.localStorage;
    }
  } catch {
    // Ignore restricted browser storage environments
  }
  return null;
}

async function isSecureStoreSupported(): Promise<boolean> {
  if (!secureStoreSupportedPromise) {
    secureStoreSupportedPromise = (async () => {
      try {
        if (typeof SecureStore.isAvailableAsync !== 'function') {
          return false;
        }
        return await SecureStore.isAvailableAsync();
      } catch {
        return false;
      }
    })();
  }
  return secureStoreSupportedPromise;
}

async function readSecret(key: string): Promise<string> {
  const secureSupported = await isSecureStoreSupported();
  if (secureSupported) {
    try {
      const val = await SecureStore.getItemAsync(key);
      if (typeof val === 'string') {
        memoryStore.set(key, val);
        return val;
      }
      return '';
    } catch {
      // Fallback to in-memory store if keychain temporarily unavailable; never read web localStorage on native
      return memoryStore.get(key) ?? '';
    }
  }

  const webStorage = getWebLocalStorage();
  if (webStorage) {
    try {
      const val = webStorage.getItem(key);
      if (typeof val === 'string') {
        memoryStore.set(key, val);
        return val;
      }
    } catch {
      // Ignore web storage error
    }
  }

  return memoryStore.get(key) ?? '';
}

async function writeSecret(key: string, value: string): Promise<void> {
  const secureSupported = await isSecureStoreSupported();

  if (!value) {
    memoryStore.delete(key);
    if (secureSupported) {
      try {
        await SecureStore.deleteItemAsync(key);
      } catch {
        // Ignore
      }
    } else {
      const webStorage = getWebLocalStorage();
      if (webStorage) {
        try {
          webStorage.removeItem(key);
        } catch {
          // Ignore
        }
      }
    }
    return;
  }

  memoryStore.set(key, value);
  if (secureSupported) {
    try {
      await SecureStore.setItemAsync(key, value);
    } catch {
      // Keep in memoryStore if SecureStore write fails; never mirror secrets into web localStorage on native
    }
  } else {
    const webStorage = getWebLocalStorage();
    if (webStorage) {
      try {
        webStorage.setItem(key, value);
      } catch {
        // Ignore
      }
    }
  }
}

function generateRandomHex(byteLength: number): string {
  let bytes: Uint8Array | null = null;
  try {
    if (typeof Crypto.getRandomBytes === 'function') {
      bytes = Crypto.getRandomBytes(byteLength);
    }
  } catch {
    bytes = null;
  }

  if (!bytes || bytes.length !== byteLength) {
    const fallbackBytes = new Uint8Array(byteLength);
    if (typeof globalThis.crypto?.getRandomValues === 'function') {
      globalThis.crypto.getRandomValues(fallbackBytes);
    } else {
      for (let i = 0; i < byteLength; i += 1) {
        fallbackBytes[i] = Math.floor(Math.random() * 256);
      }
    }
    bytes = fallbackBytes;
  }

  let hex = '';
  for (let i = 0; i < bytes.length; i += 1) {
    hex += bytes[i].toString(16).padStart(2, '0');
  }
  return hex;
}

function isValidDeviceId(candidate: string): boolean {
  if (!candidate || candidate.includes('..')) {
    return false;
  }
  return /^[A-Za-z0-9._-]{6,80}$/.test(candidate);
}

export async function getOrCreateDeviceId(): Promise<string> {
  if (deviceIdInflight) {
    return deviceIdInflight;
  }

  deviceIdInflight = (async () => {
    const existing = (await readSecret(KEY_DEVICE_ID)).trim();
    if (isValidDeviceId(existing)) {
      return existing;
    }
    const created = `dev_${generateRandomHex(12)}`;
    await writeSecret(KEY_DEVICE_ID, created);
    return created;
  })();

  try {
    return await deviceIdInflight;
  } finally {
    deviceIdInflight = null;
  }
}

export function getDevicePlatform(): 'ios' | 'android' | 'unknown' {
  const os = Platform?.OS;
  if (os === 'ios') {
    return 'ios';
  }
  if (os === 'android') {
    return 'android';
  }
  return 'unknown';
}

export function getDeviceDisplayName(): string {
  const platform = getDevicePlatform();
  const constants = (Platform?.constants ?? {}) as Record<string, unknown>;
  const rawBrand = typeof constants.Brand === 'string' ? constants.Brand.trim() : '';
  const rawModel = typeof constants.Model === 'string' ? constants.Model.trim() : '';
  const osVersion = Platform?.Version !== undefined ? String(Platform.Version).trim() : '';

  if (platform === 'android') {
    const label = [rawBrand, rawModel].filter(Boolean).join(' ').trim() || 'Samsung / Android';
    return osVersion ? `${label} (Android ${osVersion})` : `${label} (Android)`;
  }

  if (platform === 'ios') {
    const label = rawModel || 'iPhone / iPad';
    return osVersion ? `${label} (iOS ${osVersion})` : `${label} (iOS)`;
  }

  return 'Thiết bị EduMark AI (Unknown)';
}

export async function getSavedAccessKey(): Promise<string> {
  const raw = await readSecret(KEY_ACCESS_KEY);
  return raw.trim().toUpperCase();
}

export async function saveAccessKey(code: string): Promise<void> {
  const normalized = (code ?? '').trim().toUpperCase();
  await writeSecret(KEY_ACCESS_KEY, normalized);
}

export async function getSavedAdminToken(): Promise<string> {
  const raw = await readSecret(KEY_ADMIN_TOKEN);
  return raw.trim();
}

export async function saveAdminToken(token: string): Promise<void> {
  const normalized = (token ?? '').trim();
  await writeSecret(KEY_ADMIN_TOKEN, normalized);
}

export async function getSavedGatewayUrl(): Promise<string> {
  const raw = (await readSecret(KEY_GATEWAY_URL)).trim().replace(/\/+$/, '');
  return raw || DEFAULT_GATEWAY_URL;
}

export async function saveGatewayUrl(url: string): Promise<void> {
  const cleaned = (url ?? '').trim().replace(/\/+$/, '');
  if (!cleaned || cleaned === DEFAULT_GATEWAY_URL) {
    await writeSecret(KEY_GATEWAY_URL, cleaned);
    return;
  }
  await writeSecret(KEY_GATEWAY_URL, cleaned);
}

export async function getSavedDirectApiKey(): Promise<string> {
  const raw = await readSecret(KEY_DIRECT_API_KEY);
  return raw.trim();
}

export async function saveDirectApiKey(key: string): Promise<void> {
  const normalized = (key ?? '').trim();
  await writeSecret(KEY_DIRECT_API_KEY, normalized);
}

export async function getSavedThemeMode(): Promise<'light' | 'dark'> {
  const raw = (await readSecret(KEY_THEME_MODE)).trim().toLowerCase();
  return raw === 'dark' ? 'dark' : 'light';
}

export async function saveThemeMode(mode: 'light' | 'dark'): Promise<void> {
  const normalized = mode === 'dark' ? 'dark' : 'light';
  await writeSecret(KEY_THEME_MODE, normalized);
}

export async function getSavedDemoMode(): Promise<boolean> {
  const raw = (await readSecret(KEY_DEMO_MODE)).trim().toLowerCase();
  return raw === '1' || raw === 'true';
}

export async function saveDemoMode(enabled: boolean): Promise<void> {
  await writeSecret(KEY_DEMO_MODE, enabled ? '1' : '');
}

export async function getSavedOnboardingCompleted(): Promise<boolean> {
  const raw = (await readSecret(KEY_ONBOARDING_DONE)).trim().toLowerCase();
  return raw === '1' || raw === 'true';
}

export async function saveOnboardingCompleted(completed: boolean): Promise<void> {
  await writeSecret(KEY_ONBOARDING_DONE, completed ? '1' : '');
}

export async function getSavedCaptureTipsHidden(): Promise<boolean> {
  const raw = (await readSecret(KEY_CAPTURE_TIPS_HIDDEN)).trim().toLowerCase();
  return raw === '1' || raw === 'true';
}

export async function saveCaptureTipsHidden(hidden: boolean): Promise<void> {
  await writeSecret(KEY_CAPTURE_TIPS_HIDDEN, hidden ? '1' : '');
}
