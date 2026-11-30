# 00 — Architecture & Security Invariants

> Tier: 🔴 | Plan: `03_2026-12-01_access-control`

## Objective
Expose the current single-workspace EduMark PWA to invited teachers under server-enforced identity, optional IP allowlists, bounded device enrollment, administrator-managed accounts, and persistent HTTPS hosting.

## Non-goals
- Native Windows/macOS/Linux installer (`.exe`, `.msi`, `.dmg`, AppImage) or bundling the backend on each teacher's computer.
- Self-service public registration, payment/subscription, multi-school/multi-tenant isolation, SSO/OAuth, email invitation delivery, and cross-school sharing.
- Treating an IP address or browser fingerprint as proof of identity.
- Offline OCR/grading; the PWA requires the hosted API and internet connection.
- Replacing existing exam, submission, gradebook, OCR, or grading behavior.

## Architecture
```text
Teacher Browser / Installed PWA (same HTTPS origin)
     │ login cookie + CSRF token
     ▼
FastAPI auth middleware/dependencies ── trusted proxy IP resolver
     │ role + account status + IP policy + device/session checks
     ├── Admin routes: accounts, IP CIDRs, device inventory/revocation
     └── Existing `/api/v1/*` grading routes
              │
       SQLite WAL + persistent local disk
```

The PWA remains a static client served by FastAPI. Authentication, authorization, IP enforcement, device caps and session revocation are server-side. Browser UI only improves usability and never grants access by itself.

## Mandatory invariants
1. In deployed non-local environments, every non-public API route requires a valid active server session; no header or query-string token bypass.
2. Only explicit public routes are exempt: `/health`, login/logout endpoints as contractually specified, static shell/assets, manifest and service worker. Health must not expose secrets or user data.
3. Session cookie is `HttpOnly`, `Secure` on HTTPS, `SameSite=Lax`, host-only, path `/`; opaque random session secret is stored hashed in SQLite. Never place session secrets in localStorage, URL, logs or analytics.
4. State-changing cookie-authenticated requests validate `Origin` and a session-bound CSRF token. CORS is same-origin by default; no wildcard credentialed CORS.
5. IP policy is a supplemental condition evaluated on login and each protected request. An empty policy means unrestricted IP for that account. A non-empty policy is allow-only.
6. Resolve client IP from the direct peer unless it is in configured trusted proxy CIDRs. Only then may the rightmost trusted hop be removed from `X-Forwarded-For`; ignore `Forwarded`/XFF from untrusted peers. Never trust a browser-supplied “client IP” header.
7. Device identity is an app-issued browser installation UUID stored in IndexedDB and rotated only by reset/reinstall. It is an enrollment slot identifier, not hardware attestation; users can spoof or copy it.
8. Device cap is checked and enrolled atomically in one database transaction; concurrent requests cannot exceed the cap.
9. Admin access is role-checked on every API call. A teacher cannot create/administer users or edit another user's access policy.
10. Existing teacher data remains shared within this one deployment. Do not claim per-school/per-user data isolation.
11. Passwords use Argon2id via a maintained password-hashing library; plaintext and reversible password storage are forbidden.
12. On migration, all existing data remains readable. Existing API routes become authenticated only in staging/prod; local development may use an explicit local-only bypass that cannot be enabled by default in deployed config.

## Authentication/bootstrap decisions
- Bootstrap exactly one initial admin from an out-of-band environment secret. Do not expose a public first-user endpoint.
- Admin creates teacher accounts and supplies a one-time temporary password through the existing private channel; user must change it at first login. No email sender is included.
- Password reset is admin-assisted in this release; user can change their own password after login.
- Session idle timeout: 12 hours; absolute lifetime: 7 days. Expired sessions are rejected even if browser retains cookie.
- Login rate limit: 5 failures per normalized account + client IP per 15 minutes; generic error response avoids account enumeration.

## Failure handling
| Condition | Required behavior |
|---|---|
| DB unavailable / migration incomplete | Fail closed for auth and protected APIs; health reports database unhealthy. |
| Missing trusted-proxy config behind a proxy | Ignore forwarding headers; log configuration warning and use direct peer. Staging must prove correct source IP before approval. |
| IP unavailable while account has allowlist | Deny with `403 IP_NOT_ALLOWED`; do not permit through on parse failure. |
| Session revoked/expired/account disabled | Return `401 SESSION_INVALID`; clear session cookie. |
| Device cap reached | Return `409 DEVICE_LIMIT_REACHED`; do not evict an existing device automatically. |
| Local development bypass requested in deployed environment | Configuration validation fails startup. |

## Structural boundary
No new top-level language/framework is approved. Keep Python/FastAPI/SQLite/static JS. If implementation selects Tauri/Electron/native packaging, stop and create a new architecture decision/spec before proceeding.

## Acceptance evidence
- Route audit lists every path as public, authenticated teacher/admin, or explicit local-only; every undeclared route is denied by default in staging.
- Security dependency unit tests prove 100% of protected routes reject missing, expired, revoked and disabled-user sessions.
- Migration against a copy of v0.6.0 DB retains all sampled records and referenced files; migration rerun changes no row counts.
- No session/csrf secret appears in browser localStorage, API JSON other than the CSRF token, logs, or service-worker cache.
- A teacher account can use existing grading in the same single workspace while direct admin operations remain denied.
