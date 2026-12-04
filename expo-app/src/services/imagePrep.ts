import * as ImagePicker from 'expo-image-picker';
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator';
import { File } from 'expo-file-system';
import * as FileSystemLegacy from 'expo-file-system/legacy';
import { IMAGE_JPEG_QUALITY, MAX_CAPTURE_PAGES, MAX_IMAGE_DIMENSION } from '../core/config';
import type { CapturedPageDraft } from '../core/types';

const PERSIST_DIR_NAME = 'edumark_pages';

function createDraftId(): string {
  return `page_${Date.now().toString(36)}_${Math.random().toString(16).slice(2, 8)}`;
}

function stripDataUriPrefix(raw: string): string {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) {
    return '';
  }
  const commaIdx = trimmed.indexOf(',');
  if (trimmed.startsWith('data:') && commaIdx >= 0) {
    return trimmed.slice(commaIdx + 1).trim();
  }
  return trimmed;
}

function extractPersistedRelativePath(input: string): string | null {
  const trimmed = (input ?? '').trim();
  if (!trimmed) {
    return null;
  }
  if (trimmed.startsWith(`${PERSIST_DIR_NAME}/`)) {
    const suffix = trimmed.slice(PERSIST_DIR_NAME.length + 1).trim();
    if (suffix && !suffix.includes('..')) {
      return `${PERSIST_DIR_NAME}/${suffix}`;
    }
    return null;
  }
  const marker = `/${PERSIST_DIR_NAME}/`;
  const idx = trimmed.lastIndexOf(marker);
  if (idx >= 0) {
    const suffix = trimmed.slice(idx + marker.length).trim();
    if (suffix && !suffix.includes('..')) {
      return `${PERSIST_DIR_NAME}/${suffix}`;
    }
  }
  return null;
}

export function resolvePageUri(storedPathOrUri: string): string {
  const trimmed = (storedPathOrUri ?? '').trim();
  if (
    !trimmed ||
    trimmed.startsWith('data:') ||
    trimmed.startsWith('http://') ||
    trimmed.startsWith('https://') ||
    trimmed.startsWith('content://')
  ) {
    return trimmed;
  }

  const relPath = extractPersistedRelativePath(trimmed);
  const docDir = (FileSystemLegacy.documentDirectory ?? '').trim();
  if (relPath && docDir) {
    return `${docDir.replace(/\/+$/, '')}/${relPath}`;
  }

  return trimmed;
}

async function persistSavedJpeg(
  savedUri: string,
  filename: string
): Promise<{ uri: string; relativePath?: string }> {
  const docDir = (FileSystemLegacy.documentDirectory ?? '').trim();
  if (!docDir || typeof FileSystemLegacy.copyAsync !== 'function') {
    return { uri: savedUri };
  }

  const normalizedDocDir = docDir.replace(/\/+$/, '');
  const dirUri = `${normalizedDocDir}/${PERSIST_DIR_NAME}`;
  const relPath = `${PERSIST_DIR_NAME}/${filename}`;
  const targetUri = `${normalizedDocDir}/${relPath}`;

  try {
    if (typeof FileSystemLegacy.makeDirectoryAsync === 'function') {
      try {
        await FileSystemLegacy.makeDirectoryAsync(dirUri, { intermediates: true });
      } catch {
        // Directory may already exist or environment may ignore makeDirectoryAsync
      }
    }
    await FileSystemLegacy.copyAsync({ from: savedUri, to: targetUri });
    return { uri: targetUri, relativePath: relPath };
  } catch {
    return { uri: savedUri };
  }
}

async function normalizeImageUri(
  sourceUri: string,
  knownWidth?: number,
  knownHeight?: number,
  existingId?: string
): Promise<CapturedPageDraft> {
  const draftId = existingId || createDraftId();
  const context = ImageManipulator.manipulate(sourceUri, {
    maxWidth: MAX_IMAGE_DIMENSION,
    maxHeight: MAX_IMAGE_DIMENSION,
  });

  try {
    const w = knownWidth && knownWidth > 0 ? knownWidth : 0;
    const h = knownHeight && knownHeight > 0 ? knownHeight : 0;
    if (Math.max(w, h) > MAX_IMAGE_DIMENSION) {
      if (w >= h) {
        context.resize({ width: MAX_IMAGE_DIMENSION });
      } else {
        context.resize({ height: MAX_IMAGE_DIMENSION });
      }
    }

    const firstRender = await context.renderAsync();
    try {
      if (Math.max(firstRender.width, firstRender.height) > MAX_IMAGE_DIMENSION) {
        const resizeTarget =
          firstRender.width >= firstRender.height
            ? { width: MAX_IMAGE_DIMENSION }
            : { height: MAX_IMAGE_DIMENSION };
        context.reset();
        context.resize(resizeTarget);
        const resizedRef = await context.renderAsync();
        try {
          const saved = await resizedRef.saveAsync({
            format: SaveFormat.JPEG,
            compress: IMAGE_JPEG_QUALITY,
            base64: false,
          });
          const persisted = await persistSavedJpeg(saved.uri, `${draftId}.jpg`);
          return {
            id: draftId,
            uri: persisted.uri,
            relativePath: persisted.relativePath,
            width: saved.width,
            height: saved.height,
            mimeType: 'image/jpeg',
            base64: undefined,
          };
        } finally {
          resizedRef.release();
        }
      }

      const saved = await firstRender.saveAsync({
        format: SaveFormat.JPEG,
        compress: IMAGE_JPEG_QUALITY,
        base64: false,
      });
      const persisted = await persistSavedJpeg(saved.uri, `${draftId}.jpg`);

      return {
        id: draftId,
        uri: persisted.uri,
        relativePath: persisted.relativePath,
        width: saved.width,
        height: saved.height,
        mimeType: 'image/jpeg',
        base64: undefined,
      };
    } finally {
      firstRender.release();
    }
  } finally {
    context.release();
  }
}

export async function capturePageWithCamera(): Promise<CapturedPageDraft | null> {
  const permission = await ImagePicker.requestCameraPermissionsAsync();
  if (!permission.granted) {
    throw new Error(
      'Ứng dụng chưa được cấp quyền Camera. Vui lòng cho phép quyền Camera trong phần Cài đặt điện thoại.'
    );
  }

  const result = await ImagePicker.launchCameraAsync({
    mediaTypes: ['images'],
    quality: 0.85,
    allowsEditing: false,
    exif: false,
  });

  if (result.canceled || !result.assets || result.assets.length === 0) {
    return null;
  }

  const asset = result.assets[0];
  return normalizeImageUri(asset.uri, asset.width, asset.height);
}

export async function recoverPendingCameraPages(): Promise<CapturedPageDraft[]> {
  if (typeof ImagePicker.getPendingResultAsync !== 'function') {
    return [];
  }

  try {
    const pending: unknown = await ImagePicker.getPendingResultAsync();
    if (!pending) {
      return [];
    }

    const resultList = Array.isArray(pending) ? pending : [pending];
    const drafts: CapturedPageDraft[] = [];

    for (const entry of resultList) {
      if (!entry || typeof entry !== 'object') {
        continue;
      }
      const resObj = entry as {
        canceled?: boolean;
        assets?: Array<{ uri?: string; width?: number; height?: number }> | null;
      };
      if (resObj.canceled || !Array.isArray(resObj.assets)) {
        continue;
      }
      for (const asset of resObj.assets) {
        if (asset && typeof asset.uri === 'string' && asset.uri.trim().length > 0) {
          if (drafts.length >= MAX_CAPTURE_PAGES) {
            break;
          }
          const draft = await normalizeImageUri(asset.uri, asset.width, asset.height);
          drafts.push(draft);
        }
      }
      if (drafts.length >= MAX_CAPTURE_PAGES) {
        break;
      }
    }

    return drafts;
  } catch {
    return [];
  }
}

export async function pickPagesFromGallery(maxRemain: number): Promise<CapturedPageDraft[]> {
  const limit = Math.max(0, Math.min(MAX_CAPTURE_PAGES, Math.floor(maxRemain)));
  if (limit <= 0) {
    return [];
  }

  const permission = await ImagePicker.requestMediaLibraryPermissionsAsync();
  if (!permission.granted) {
    throw new Error(
      'Ứng dụng chưa được cấp quyền Thư viện ảnh. Vui lòng cho phép quyền truy cập Ảnh trong Cài đặt điện thoại.'
    );
  }

  const result = await ImagePicker.launchImageLibraryAsync({
    mediaTypes: ['images'],
    allowsMultipleSelection: true,
    selectionLimit: limit,
    orderedSelection: true,
    quality: 0.85,
    exif: false,
  });

  if (result.canceled || !result.assets || result.assets.length === 0) {
    return [];
  }

  const drafts: CapturedPageDraft[] = [];
  for (const asset of result.assets.slice(0, limit)) {
    const draft = await normalizeImageUri(asset.uri, asset.width, asset.height);
    drafts.push(draft);
  }
  return drafts;
}

export async function rotatePage90Cw(page: CapturedPageDraft): Promise<CapturedPageDraft> {
  const sourceUri = resolvePageUri(page.relativePath || page.uri);
  const context = ImageManipulator.manipulate(sourceUri, {
    maxWidth: MAX_IMAGE_DIMENSION,
    maxHeight: MAX_IMAGE_DIMENSION,
  });

  try {
    context.rotate(90);
    const rendered = await context.renderAsync();
    try {
      const saved = await rendered.saveAsync({
        format: SaveFormat.JPEG,
        compress: IMAGE_JPEG_QUALITY,
        base64: false,
      });
      const filename = `${page.id}_${Date.now().toString(36)}.jpg`;
      const persisted = await persistSavedJpeg(saved.uri, filename);
      return {
        id: page.id,
        uri: persisted.uri,
        relativePath: persisted.relativePath,
        width: saved.width,
        height: saved.height,
        mimeType: 'image/jpeg',
        base64: undefined,
      };
    } finally {
      rendered.release();
    }
  } finally {
    context.release();
  }
}

export async function deletePersistedPageFiles(urisOrPaths: string[]): Promise<void> {
  if (!Array.isArray(urisOrPaths) || urisOrPaths.length === 0) {
    return;
  }
  if (typeof FileSystemLegacy.deleteAsync !== 'function') {
    return;
  }

  const deletedTargets = new Set<string>();
  for (const item of urisOrPaths) {
    const rel = extractPersistedRelativePath(item);
    if (!rel) {
      continue;
    }
    const targetUri = resolvePageUri(item);
    if (!targetUri || deletedTargets.has(targetUri)) {
      continue;
    }
    deletedTargets.add(targetUri);
    try {
      await FileSystemLegacy.deleteAsync(targetUri, { idempotent: true });
    } catch {
      // Best-effort file cleanup
    }
  }
}

export async function ensurePageBase64(page: CapturedPageDraft): Promise<string> {
  if (page.base64 && page.base64.trim().length > 0) {
    return stripDataUriPrefix(page.base64);
  }

  const resolvedUri = resolvePageUri(page.relativePath || page.uri);

  if (resolvedUri && resolvedUri.startsWith('data:')) {
    const extracted = stripDataUriPrefix(resolvedUri);
    if (extracted) {
      return extracted;
    }
  }

  if (!resolvedUri) {
    throw new Error('Trang ảnh không hợp lệ (thiếu đường dẫn URI và dữ liệu Base64).');
  }

  try {
    const file = new File(resolvedUri);
    const b64 = await file.base64();
    if (b64 && b64.trim().length > 0) {
      return stripDataUriPrefix(b64);
    }
  } catch {
    // Fallback to legacy FileSystem for content:// SAF URIs or older runtimes
  }

  const fallbackB64 = await FileSystemLegacy.readAsStringAsync(resolvedUri, {
    encoding: FileSystemLegacy.EncodingType.Base64,
  });

  if (!fallbackB64 || fallbackB64.trim().length === 0) {
    throw new Error('Không thể đọc dữ liệu Base64 của trang ảnh.');
  }

  return stripDataUriPrefix(fallbackB64);
}
