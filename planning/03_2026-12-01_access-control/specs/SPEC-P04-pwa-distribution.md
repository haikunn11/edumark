# SPEC-P04 — Public HTTPS PWA Distribution

> Tier: 🟠 | Delivery meaning: install the hosted PWA from browser; no native installer.

## User journey
1. Owner deploys EduMark to one public HTTPS origin and creates teacher accounts.
2. Teacher opens the published URL from the invite/owner, signs in, then chooses browser “Install EduMark” / “Add to Home Screen”.
3. The installed PWA opens at `/app`, uses the same-origin API and requires network access for grading.
4. Desktop dashboard remains available at `/`; mobile capture remains at `/app`.

## Client contract
- Manifest has a stable app name, `id`, `start_url: "/app"`, `scope: "/"`, `display: "standalone"`, `orientation: "any"`, theme/background colors, and valid 192x192 + 512x512 PNG icons.
- App shell links manifest and registers service worker on HTTPS (localhost exception for development).
- Install CTA is feature-detected; unsupported browsers show concise instructions instead of a dead button.
- Cached unauthenticated shell must never cache `/api/*`, account pages, grade results, uploads, credentials, or user-specific responses. Service worker uses network-only for API/auth and never persists authenticated payloads.
- Offline behavior is explicitly “app shell may open; sign-in/grading require internet”. Do not queue sensitive image uploads offline in this scope.

## Hosting contract
- Provide one canonical public HTTPS URL, set canonical origin/CORS and trusted proxy configuration.
- Use a persistent disk for SQLite database, uploads and gradebook workbooks; Docker container filesystem alone is not durable on an ephemeral host.
- Public onboarding page/README identifies the URL, supported browsers, sign-in requirements, install steps for Chrome/Edge desktop and Android, and iOS Safari “Add to Home Screen”. No secret/config values appear in the page.
- `/api/v1/system/mobile-access` remains for local LAN/Tailscale convenience; public onboarding uses the canonical deployment URL, not an ephemeral LAN IP/Funnel URL.
- Staging deployment does not become production without a backup/restore test and approved cost/persistence configuration.

## MUST / MUST NOT
- MUST serve login and authenticated application over HTTPS only; set `Secure` cookies and redirect/deny plaintext access in deployed mode.
- MUST keep frontend and API same-origin unless a concrete CORS need is approved.
- MUST use hashed/static cache versions and verify update activation after release.
- MUST document browser-based installation as an installable web app, not claim that a binary was downloaded.
- MUST NOT bundle server API keys or admin bootstrap credentials in JavaScript, manifest, mobile QR URL or PWA cache.
- MUST NOT claim offline grading or native `.exe` support.
- MUST NOT use free ephemeral deployment storage for SQLite/uploads in production.

## Error handling
| Condition | Caller behavior |
|---|---|
| Non-HTTPS public URL | Show deployment error; do not offer installation or login. |
| Browser lacks install prompt | Display browser-specific manual install steps. |
| API unavailable/offline | Preserve unsent form state only in memory; show retry. Do not cache or enqueue exam images. |
| Persistent disk not attached | Staging acceptance fails; do not accept production teacher data. |
| Stale service worker shell | User can refresh/reopen; release process updates cache version and verifies new shell. |

## Acceptance evidence
- Public staging URL is HTTPS and installs from latest Chrome/Edge desktop and Android Chrome; iOS Safari installation steps are manually verified on a device.
- Manifest/icon checks succeed; app launches directly to `/app` in standalone display.
- Browser cache inspection confirms no auth, API, grade result or uploaded image response is stored by service worker.
- Restart/redeploy staging and verify users, exams, submissions, uploads and gradebook file remain available.
- Install guide lets a first-time teacher reach the login screen in under 3 minutes without developer tools; record device/browser/version and measured time.
