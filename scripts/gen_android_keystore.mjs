#!/usr/bin/env node
/**
 * EduMark AI — Standalone Android Release Keystore Generator
 *
 * Usage:
 *   node scripts/gen_android_keystore.mjs
 *   node scripts/gen_android_keystore.mjs --out ./edumark-release.keystore --alias edumark --force
 *
 * Generates a 10,000-day RSA-2048 release signing keystore via Java `keytool`
 * and prints the Base64-encoded keystore + GitHub Secrets instructions so
 * Samsung / Android APK updates keep a permanent, non-debug certificate.
 */

import { execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

function parseArgs(argv) {
  const opts = {
    out: process.env.ANDROID_KEYSTORE_PATH || 'edumark-release.keystore',
    alias: process.env.ANDROID_KEY_ALIAS || 'edumark',
    storePass: process.env.ANDROID_KEYSTORE_PASSWORD || '',
    keyPass: process.env.ANDROID_KEY_PASSWORD || '',
    dname:
      process.env.ANDROID_KEY_DNAME ||
      'CN=EduMark AI Release,OU=Mobile,O=EduMark,C=VN',
    force: false,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--force' || arg === '-f') {
      opts.force = true;
    } else if (arg === '--out' && argv[i + 1]) {
      opts.out = argv[++i];
    } else if (arg === '--alias' && argv[i + 1]) {
      opts.alias = argv[++i];
    } else if (arg === '--password' && argv[i + 1]) {
      opts.storePass = argv[++i];
    } else if (arg === '--key-password' && argv[i + 1]) {
      opts.keyPass = argv[++i];
    } else if (arg === '--dname' && argv[i + 1]) {
      opts.dname = argv[++i];
    }
  }

  if (!opts.storePass) {
    opts.storePass = crypto.randomBytes(18).toString('base64url');
  }
  if (!opts.keyPass) {
    opts.keyPass = opts.storePass;
  }

  return opts;
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const keystorePath = path.resolve(process.cwd(), opts.out);

  if (fs.existsSync(keystorePath) && !opts.force) {
    console.log(`\nℹ️  Keystore already exists at: ${keystorePath}`);
    console.log('   (Pass --force to overwrite and generate a brand-new keypair)\n');
  } else {
    if (fs.existsSync(keystorePath) && opts.force) {
      fs.unlinkSync(keystorePath);
    }
    fs.mkdirSync(path.dirname(keystorePath), { recursive: true });

    console.log(`\n🔐 Generating Android release keystore at: ${keystorePath} ...`);
    try {
      execFileSync(
        'keytool',
        [
          '-genkeypair',
          '-v',
          '-storetype',
          'PKCS12',
          '-keystore',
          keystorePath,
          '-alias',
          opts.alias,
          '-keyalg',
          'RSA',
          '-keysize',
          '2048',
          '-validity',
          '10000',
          '-storepass',
          opts.storePass,
          '-keypass',
          opts.keyPass,
          '-dname',
          opts.dname,
        ],
        { stdio: 'inherit' },
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      console.error(
        '\n❌ Failed to invoke `keytool`. Ensure Java JDK 17+ (Temurin/OpenJDK) is installed and on your PATH.',
      );
      console.error(`   Detail: ${msg}`);
      process.exit(1);
    }
  }

  const rawBytes = fs.readFileSync(keystorePath);
  const base64Keystore = rawBytes.toString('base64');

  console.log('\n================================================================');
  console.log('✅ ANDROID RELEASE KEYSTORE READY — GITHUB ACTIONS SECRETS');
  console.log('================================================================');
  console.log('Add the following 4 Repository Secrets in GitHub:');
  console.log('Settings -> Secrets and variables -> Actions -> New repository secret\n');
  console.log(`ANDROID_KEY_ALIAS=${opts.alias}`);
  console.log(`ANDROID_KEYSTORE_PASSWORD=${opts.storePass}`);
  console.log(`ANDROID_KEY_PASSWORD=${opts.keyPass}`);
  console.log('\nANDROID_KEYSTORE_BASE64=');
  console.log(base64Keystore);
  console.log('\n================================================================');
  console.log('⚠️  IMPORTANT SECURITY REMINDER:');
  console.log(`   1. Back up "${path.basename(keystorePath)}" and the password in your password manager.`);
  console.log('   2. NEVER commit .keystore files or passwords to Git!');
  console.log('================================================================\n');
}

main();
