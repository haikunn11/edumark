# Testing & Acceptance — Access Control / PWA Distribution

> Tier: 🔴 | No gate is considered passed without a recorded command, exit code, and environment evidence.

## Test matrix
| ID | Area | Required cases | Measurable pass condition |
|---|---|---|---|
| A01 | Migration | Empty DB, existing v0.6 DB with sample exams/submissions/gradebooks, rerun migration | 100% preserve sampled data; migration idempotent; no duplicate schema version. |
| A02 | Password/auth | Valid, invalid, disabled, forced-change, expired and revoked session | Correct HTTP/code; invalid and unknown user responses identical; no plaintext password stored. |
| A03 | Session/CSRF | Cookie flags, idle/absolute expiry, origin mismatch, missing/wrong CSRF, logout | 100% deny invalid requests; session secret absent from JSON/localStorage/logs. |
| A04 | IP resolver | IPv4/IPv6, trusted/untrusted peer, XFF spoof, malformed chain, empty policy, allow/deny CIDRs | No bypass in adversarial cases; allowlist request decisions match expected address membership. |
| A05 | Device cap | Same-device re-login, new device, cap reached, parallel enrollment, revoke, cap reduction | Active device count never exceeds cap; revoked sessions fail on next request. |
| A06 | Admin CRUD/RBAC | Create/list/get/patch/disable; teacher direct API calls; last-admin protection; duplicate email | Admin flows succeed; all teacher admin mutations return 403; protected invariants remain intact. |
| A07 | Audit/rate limit | Login outcomes, account/IP/device changes; password/token redaction; 5/15m threshold | Every required event stored; zero credential material in logs/audit; sixth failure returns 429 with Retry-After. |
| A08 | Existing grading regressions | Authenticated teacher uses single/multipage, folder, batch, review, exports, gradebook | All existing workflows return same response/data after authentication; no cross-account isolation is claimed. |
| A09 | PWA install/security | Manifest, icons, HTTPS, service worker API/auth cache exclusion, desktop/mobile install | Install launches `/app`; no API/auth/image data in Cache Storage. |
| A10 | Persistence/recovery | Restart, redeploy, backup, restore DB and file set | All referenced users/exams/submissions/workbooks/files remain available; measured RPO ≤24h, RTO ≤4h. |
| A11 | Abuse/performance | Login bursts, repeated device creation, admin pagination, normal 10 concurrent grading sessions | No unbounded auth table growth; admin list p95 ≤1s at 1,000 users; protected auth dependency p95 overhead ≤50ms excluding DB/network variance. |

## Adversarial red tests (must fail when protection is deliberately removed)
1. Remove trusted-proxy peer validation: forged `X-Forwarded-For` must make A04 fail.
2. Remove transactional device cap: synchronized fourth device enrollment must make A05 fail.
3. Remove server-side role dependency: direct teacher request to create/disable admin must make A06 fail.
4. Remove CSRF validation: cross-origin cookie mutation must make A03 fail.
Each security guard must have at least one measured red run against a deliberately disabled guard before the final green run. Keep the failing output in generated CI evidence; do not hand-edit result files.

## Exit gates
| Gate | Requirement | Local | Staging |
|---|---|:---:|:---:|
| G01 | Migration and existing data compatibility (A01) | ✅ | ⬜ |
| G02 | Authentication, sessions, CSRF, RBAC and admin CRUD (A02/A03/A06) | ✅ | ⬜ |
| G03 | IP policy and spoof-resistance red/green evidence (A04) | ✅ | ⬜ |
| G04 | Device cap concurrency and revocation (A05) | ✅ | ⬜ |
| G05 | Existing grading workflows regressions (A08) | ✅ | ⬜ |
| G06 | Audit/rate-limit redaction and threshold (A07) | ✅ | ⬜ |
| G07 | HTTPS PWA install and cache isolation on named devices/browsers (A09) | ✅ | ⬜ |
| G08 | Persistent storage, backup/restore drill, measured RPO/RTO (A10) | ⬜ | ⬜ |
| G09 | Performance bounds and complete test suite (A11 + project checks) | ✅ | ⬜ |
| G10 | Release version files synchronized to approved SemVer; no unresolved P0/P1 findings | ✅ | ⬜ |

The plan cannot be marked complete or released while any required local or staging gate remains unchecked. Record browser/device versions, deploy revision, commands + exact exit codes, test totals (pass/fail/skip), and relevant logs with secrets/student information redacted.

## Error behavior to assert
- DB unavailable/migration failed: protected routes return 503/fail closed; no mock auth or in-memory substitute.
- Missing session: 401 `AUTH_REQUIRED`; revoked/expired/disabled session: 401 `SESSION_INVALID` and clear cookie.
- Denied IP: 403 `IP_NOT_ALLOWED`; denied login uses generic 401 `LOGIN_FAILED`.
- Role mismatch: 403 `ROLE_FORBIDDEN`; cap reached: 409 `DEVICE_LIMIT_REACHED`; login abuse: 429 `LOGIN_RATE_LIMITED`.
- Install/API offline: shell may display; grading request fails clearly and does not save student image/result into browser cache.
