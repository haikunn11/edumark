#!/usr/bin/env node
/**
 * EduMark AI — Expo Go Compatibility & TypeScript Gate (WP4 / G10-03)
 *
 * Verifies:
 * 1. All runtime `dependencies` in `expo-app/package.json` belong strictly to
 *    the official Expo Go SDK & pure-JS allowlist.
 * 2. No `.ts`/`.tsx` file in `expo-app/src/` imports or requires Node.js builtin
 *    modules unsupported on Hermes (`fs`, `path`, `crypto`, `node:*`, etc.).
 * 3. `expo-app/app.json` declares a valid `expo.android.package`
 *    (`vn.edumark.ai` or `vn.edumark.app`) and `CAMERA` permission, and
 *    `expo-app/eas.json` is valid JSON.
 * 4. `npx tsc --noEmit` inside `expo-app/` passes with 0 errors (unless `--skip-tsc`).
 */

import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, '..');

const ALLOWED_DEPENDENCIES = new Set([
  'expo',
  'expo-status-bar',
  'react',
  'react-native',
  'expo-camera',
  'expo-image-picker',
  'expo-image-manipulator',
  'expo-sqlite',
  'expo-secure-store',
  'expo-crypto',
  'expo-file-system',
  'expo-sharing',
  'expo-clipboard',
  'expo-constants',
  'expo-asset',
  'expo-font',
  '@expo/vector-icons',
  'react-native-safe-area-context',
  'react-native-screens',
  'xlsx',
]);

const FORBIDDEN_NODE_MODULES = new Set([
  'fs',
  'node:fs',
  'path',
  'node:path',
  'child_process',
  'node:child_process',
  'net',
  'node:net',
  'tls',
  'node:tls',
  'http',
  'node:http',
  'https',
  'node:https',
  'os',
  'node:os',
  'crypto',
  'node:crypto',
  'node:sqlite',
]);

const VALID_ANDROID_PACKAGES = new Set(['vn.edumark.ai', 'vn.edumark.app']);

function parseArgs(argv) {
  let skipTsc = false;
  let appDir = path.join(REPO_ROOT, 'expo-app');

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--skip-tsc') {
      skipTsc = true;
    } else if (arg === '--app-dir' && argv[i + 1]) {
      appDir = path.resolve(argv[i + 1]);
      i += 1;
    }
  }

  return { skipTsc, appDir };
}

function readJsonFile(filePath, label, errors) {
  if (!fs.existsSync(filePath)) {
    errors.push(`Missing required file: ${label} (${filePath})`);
    return null;
  }
  try {
    const raw = fs.readFileSync(filePath, 'utf8');
    const parsed = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      errors.push(`Invalid JSON root object in ${label}`);
      return null;
    }
    return parsed;
  } catch (err) {
    errors.push(`Failed to parse JSON in ${label}: ${err instanceof Error ? err.message : String(err)}`);
    return null;
  }
}

/**
 * Replaces JS/TS single-line and multi-line comments with spaces while
 * preserving all newline characters so 1-based line numbers stay exact.
 */
function stripCommentsPreservingLines(source) {
  const out = [];
  let state = 'code';
  let preserveTemplateContent = false;
  let lastNonSpaceChar = '';
  const len = source.length;

  for (let i = 0; i < len; i += 1) {
    const ch = source[i];
    const next = i + 1 < len ? source[i + 1] : '';

    if (state === 'code') {
      if (ch === '/' && next === '/') {
        out.push(' ', ' ');
        i += 1;
        state = 'line_comment';
      } else if (ch === '/' && next === '*') {
        out.push(' ', ' ');
        i += 1;
        state = 'block_comment';
      } else if (ch === "'") {
        out.push(ch);
        state = 'single_quote';
      } else if (ch === '"') {
        out.push(ch);
        state = 'double_quote';
      } else if (ch === '`') {
        out.push(ch);
        preserveTemplateContent = lastNonSpaceChar === '(';
        state = 'template';
      } else {
        out.push(ch);
        if (ch !== ' ' && ch !== '\t' && ch !== '\r' && ch !== '\n') {
          lastNonSpaceChar = ch;
        }
      }
    } else if (state === 'line_comment') {
      if (ch === '\n') {
        out.push('\n');
        state = 'code';
      } else if (ch === '\r') {
        out.push('\r');
      } else {
        out.push(' ');
      }
    } else if (state === 'block_comment') {
      if (ch === '*' && next === '/') {
        out.push(' ', ' ');
        i += 1;
        state = 'code';
      } else if (ch === '\n' || ch === '\r') {
        out.push(ch);
      } else {
        out.push(' ');
      }
    } else if (state === 'single_quote') {
      out.push(ch);
      if (ch === '\\' && next !== '') {
        out.push(next);
        i += 1;
      } else if (ch === "'" || ch === '\n') {
        lastNonSpaceChar = "'";
        state = 'code';
      }
    } else if (state === 'double_quote') {
      out.push(ch);
      if (ch === '\\' && next !== '') {
        out.push(next);
        i += 1;
      } else if (ch === '"' || ch === '\n') {
        lastNonSpaceChar = '"';
        state = 'code';
      }
    } else if (state === 'template') {
      if (ch === '\\' && next !== '') {
        if (preserveTemplateContent) {
          out.push(ch, next);
        } else {
          out.push(' ', next === '\n' || next === '\r' ? next : ' ');
        }
        i += 1;
      } else if (ch === '`') {
        out.push('`');
        lastNonSpaceChar = '`';
        state = 'code';
      } else if (preserveTemplateContent || ch === '\n' || ch === '\r') {
        out.push(ch);
      } else {
        out.push(' ');
      }
    }
  }

  return out.join('');
}

function lineNumberAt(text, index) {
  let line = 1;
  for (let i = 0; i < index && i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) {
      line += 1;
    }
  }
  return line;
}

function isForbiddenNodeSpecifier(specifier) {
  const trimmed = specifier.trim();
  if (!trimmed || trimmed.startsWith('.') || trimmed.startsWith('/')) {
    return false;
  }
  if (FORBIDDEN_NODE_MODULES.has(trimmed)) {
    return true;
  }
  if (trimmed.startsWith('node:')) {
    const withoutProtocol = trimmed.slice('node:'.length).split('/')[0];
    if (FORBIDDEN_NODE_MODULES.has(`node:${withoutProtocol}`) || FORBIDDEN_NODE_MODULES.has(withoutProtocol)) {
      return true;
    }
    return true;
  }
  const baseModule = trimmed.split('/')[0];
  return FORBIDDEN_NODE_MODULES.has(baseModule);
}

function collectSourceFiles(dirPath, acc = []) {
  const entries = fs.readdirSync(dirPath, { withFileTypes: true });
  for (const entry of entries) {
    if (entry.name === 'node_modules' || entry.name.startsWith('.')) {
      continue;
    }
    const fullPath = path.join(dirPath, entry.name);
    if (entry.isDirectory()) {
      collectSourceFiles(fullPath, acc);
    } else if (entry.isFile() && (entry.name.endsWith('.ts') || entry.name.endsWith('.tsx'))) {
      acc.push(fullPath);
    }
  }
  return acc;
}

function scanSourceForForbiddenImports(srcDir, baseRoot, errors) {
  const files = collectSourceFiles(srcDir);
  const patterns = [
    /(?:^|[;\r\n])\s*(?:import|export)\s+(?:[\w*{}\s,$]+\s+from\s+)?['"]([^'"]+)['"]/g,
    /\bimport\s*\(\s*['"`]([^'"`$]+)['"`]\s*\)/g,
    /(?<!\.)\brequire\s*\(\s*['"`]([^'"`$]+)['"`]\s*\)/g,
  ];

  for (const filePath of files) {
    const raw = fs.readFileSync(filePath, 'utf8');
    const stripped = stripCommentsPreservingLines(raw);
    const relPath = path.relative(baseRoot, filePath).split(path.sep).join('/');
    const seenAtLine = new Set();

    for (const regex of patterns) {
      regex.lastIndex = 0;
      let match = regex.exec(stripped);
      while (match !== null) {
        const specifier = match[1];
        if (isForbiddenNodeSpecifier(specifier)) {
          const specOffset = match.index + match[0].lastIndexOf(specifier);
          const line = lineNumberAt(stripped, specOffset);
          const key = `${line}:${specifier}`;
          if (!seenAtLine.has(key)) {
            seenAtLine.add(key);
            errors.push(`Forbidden Node.js module "${specifier}" at ${relPath}:${line}`);
          }
        }
        match = regex.exec(stripped);
      }
    }
  }

  return files.length;
}

function verifyDependencies(pkgJson, errors) {
  const deps = pkgJson?.dependencies;
  if (!deps || typeof deps !== 'object' || Array.isArray(deps)) {
    errors.push('expo-app/package.json is missing a valid "dependencies" object');
    return 0;
  }

  const names = Object.keys(deps);
  for (const pkgName of names) {
    if (!ALLOWED_DEPENDENCIES.has(pkgName)) {
      errors.push(
        `Disallowed package in expo-app/package.json dependencies: "${pkgName}" (not supported in standard Expo Go allowlist)`
      );
    }
  }
  return names.length;
}

function verifyAppJson(appJson, errors) {
  const expoConfig = appJson?.expo;
  if (!expoConfig || typeof expoConfig !== 'object') {
    errors.push('expo-app/app.json is missing root "expo" configuration object');
    return;
  }

  const androidPkg = expoConfig?.android?.package;
  if (!VALID_ANDROID_PACKAGES.has(androidPkg)) {
    errors.push(
      `Invalid expo.android.package in expo-app/app.json: ${JSON.stringify(androidPkg)} (expected "vn.edumark.ai" or "vn.edumark.app")`
    );
  }

  const androidPermissions = expoConfig?.android?.permissions;
  const hasCameraInAndroid =
    Array.isArray(androidPermissions) &&
    androidPermissions.some((p) => p === 'CAMERA' || p === 'android.permission.CAMERA');

  if (!hasCameraInAndroid) {
    errors.push(
      'Missing CAMERA permission in expo-app/app.json (expected "CAMERA" or "android.permission.CAMERA" in expo.android.permissions)'
    );
  }
}

function runTypeScriptCheck(appDir, errors) {
  const localTscBin = path.join(appDir, 'node_modules', 'typescript', 'bin', 'tsc');
  let result;

  if (fs.existsSync(localTscBin)) {
    result = spawnSync(process.execPath, [localTscBin, '--noEmit'], {
      cwd: appDir,
      stdio: 'inherit',
    });
  } else {
    const npxCmd = process.platform === 'win32' ? 'npx.cmd' : 'npx';
    result = spawnSync(npxCmd, ['tsc', '--noEmit'], {
      cwd: appDir,
      stdio: 'inherit',
      shell: process.platform === 'win32',
    });
  }

  if (result.error) {
    errors.push(`Failed to execute TypeScript compiler: ${result.error.message}`);
  } else if (result.status !== 0) {
    errors.push(`TypeScript check (tsc --noEmit) failed with exit code ${result.status}`);
  }
}

function main() {
  const { skipTsc, appDir } = parseArgs(process.argv.slice(2));
  const errors = [];

  const pkgPath = path.join(appDir, 'package.json');
  const appJsonPath = path.join(appDir, 'app.json');
  const easJsonPath = path.join(appDir, 'eas.json');
  const srcDir = path.join(appDir, 'src');

  const pkgJson = readJsonFile(pkgPath, 'expo-app/package.json', errors);
  const appJson = readJsonFile(appJsonPath, 'expo-app/app.json', errors);
  const easJson = readJsonFile(easJsonPath, 'expo-app/eas.json', errors);

  let depCount = 0;
  if (pkgJson) {
    depCount = verifyDependencies(pkgJson, errors);
  }

  if (appJson) {
    verifyAppJson(appJson, errors);
  }

  if (easJson && Object.keys(easJson).length === 0) {
    errors.push('expo-app/eas.json must not be empty');
  }

  let scannedFiles = 0;
  if (fs.existsSync(srcDir) && fs.statSync(srcDir).isDirectory()) {
    const baseRoot = fs.existsSync(path.join(REPO_ROOT, 'expo-app')) && path.resolve(appDir) === path.join(REPO_ROOT, 'expo-app')
      ? REPO_ROOT
      : appDir;
    scannedFiles = scanSourceForForbiddenImports(srcDir, baseRoot, errors);
  }

  if (errors.length === 0 && !skipTsc) {
    runTypeScriptCheck(appDir, errors);
  }

  if (errors.length > 0) {
    console.error('❌ [Expo Go Compatibility Gate] FAILED:');
    for (const err of errors) {
      console.error(`  - ${err}`);
    }
    process.exit(1);
  }

  console.log(
    `✅ [Expo Go Compatibility Gate] PASSED (${depCount} dependencies verified, ${scannedFiles} source files scanned${skipTsc ? ', tsc skipped' : ', tsc 0 errors'}).`
  );
}

main();
