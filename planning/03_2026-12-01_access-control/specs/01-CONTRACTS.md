# 01 — Data & API Contracts

> Tier: 🔴 | Applies to the public/staging deployment of the existing FastAPI app.

## 1. SQLite schema
Add versioned, idempotent migrations (do not mutate tables ad hoc at import time):

```sql
CREATE TABLE users (
  user_id TEXT PRIMARY KEY,
  email_normalized TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','teacher')),
  status TEXT NOT NULL CHECK(status IN ('active','disabled')),
  must_change_password INTEGER NOT NULL DEFAULT 1,
  max_devices INTEGER NOT NULL DEFAULT 3 CHECK(max_devices BETWEEN 1 AND 20),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE user_sessions (
  session_id TEXT PRIMARY KEY,
  secret_hash TEXT NOT NULL UNIQUE,
  user_id TEXT NOT NULL REFERENCES users(user_id),
  device_id TEXT NOT NULL,
  csrf_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked_at TEXT
);
CREATE INDEX idx_user_sessions_user ON user_sessions(user_id, revoked_at);
CREATE TABLE user_devices (
  device_id TEXT NOT NULL,
  user_id TEXT NOT NULL REFERENCES users(user_id),
  label TEXT NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  revoked_at TEXT,
  PRIMARY KEY(user_id, device_id)
);
CREATE TABLE user_ip_allow_rules (
  rule_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
  cidr TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(user_id, cidr)
);
CREATE TABLE auth_rate_limits (
  key_hash TEXT PRIMARY KEY,
  window_started_at TEXT NOT NULL,
  failure_count INTEGER NOT NULL,
  blocked_until TEXT
);
CREATE TABLE security_audit_events (
  event_id TEXT PRIMARY KEY,
  actor_user_id TEXT,
  subject_user_id TEXT,
  action TEXT NOT NULL,
  outcome TEXT NOT NULL,
  client_ip TEXT,
  created_at TEXT NOT NULL,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);
```

Session cookie raw secret is random with at least 256 bits; only its SHA-256 digest is stored in `secret_hash`. Device UUID is not an authentication credential. Audit details must not contain passwords, cookies, CSRF values, API keys or full request bodies.

## 2. Common response/error contract
All new auth/admin errors use FastAPI-compatible shape:

```json
{"detail":{"error_code":"AUTH001","message":"Thông tin đăng nhập không hợp lệ."}}
```

Codes:
| HTTP | Code | Meaning / caller action |
|---:|---|---|
| 400 | `AUTH_INVALID_INPUT` | Invalid email/CIDR/password fields; correct request. |
| 401 | `AUTH_REQUIRED` | No session; login. |
| 401 | `SESSION_INVALID` | Expired/revoked/disabled session; clear cookie and login again. |
| 401 | `LOGIN_FAILED` | Generic invalid credentials/disabled user; do not reveal which. |
| 403 | `ROLE_FORBIDDEN` | Authenticated teacher attempted admin action; show access denied. |
| 403 | `IP_NOT_ALLOWED` | Source address is outside account allowlist; do not retry automatically. |
| 403 | `CSRF_INVALID` | Missing/invalid origin or CSRF proof; refresh session and retry only after user action. |
| 409 | `DEVICE_LIMIT_REACHED` | No free device slot; revoke one device or ask admin to raise limit. |
| 409 | `USER_EXISTS` | Normalized email already exists; choose the intended existing account or another email. |
| 409 | `DEVICE_LIMIT_IN_USE` | Requested cap is below active device count; revoke devices first. |
| 409 | `IP_POLICY_WOULD_LOCKOUT` | Policy would lock out last active admin; retain prior policy and choose a safe range. |
| 404 | `USER_NOT_FOUND` | Account/device not found or not visible to caller. |
| 429 | `LOGIN_RATE_LIMITED` | Backoff until `Retry-After`; do not keep retrying. |
| 503 | `AUTH_STORE_UNAVAILABLE` | Auth database unavailable; retry later, fail closed. |

Unauthenticated, disabled and nonexistent users receive the same `LOGIN_FAILED` status/message and comparable processing path. Login failures return `Retry-After` when rate limited.

## 3. Session endpoints
Base path `/api/v1/auth`.

### `POST /login`
Request. Email is max 254 characters, trimmed/lowercased before lookup; device label max 80 characters. Device ID must be UUIDv4. Password is never trimmed or logged:
```json
{"email":"teacher@example.edu","password":"...","device_id":"<UUIDv4>","device_label":"Windows laptop · Edge"}
```
Response `200`:
```json
{"user":{"user_id":"usr_<uuid>","email":"teacher@example.edu","display_name":"Teacher","role":"teacher","must_change_password":true},"csrf_token":"<random>","session_expires_at":"<RFC3339>"}
```
Sets `edumark_session` HttpOnly cookie. Do not return session secret in JSON. Device label is trimmed, max 80 chars, control characters removed. Login transaction checks account status, rate limit, source IP, and device slot before session creation.

### `POST /logout`
Requires session + CSRF. Revokes current session, clears cookie, returns `204`.

### `GET /me`
Returns the authenticated user and `must_change_password`; no password or session secret fields.

### `POST /password`
Requires session + CSRF. Request `{"current_password":"...","new_password":"..."}`. New password length is 12–128 Unicode code points and must include at least one lowercase letter, uppercase letter, decimal digit and non-alphanumeric character; reject if it contains the normalized email local-part. Password is never trimmed or logged. Success updates Argon2id hash, clears `must_change_password`, revokes every other session, returns `204`.

### `GET /devices`
Returns caller's enrolled devices `{devices:[{device_id,label,first_seen_at,last_seen_at,current}], max_devices, active_count}`.

### `DELETE /devices/{device_id}`
Caller may revoke only their own device. Revokes all sessions for that device. Returns `204`; missing/other-user device returns `404`.

## 4. Administrator endpoints
Base path `/api/v1/admin`. All require active admin session + CSRF on mutations.

### `GET /users?limit=50&cursor=<opaque>`
Returns `{users:[UserSummary], next_cursor}`. `UserSummary` is exactly `{user_id,email,display_name,role,status,must_change_password,max_devices,active_devices,created_at,updated_at}`. Default limit 50; max 100.

### `POST /users`
Request `{email,display_name,role,temporary_password,max_devices}`. Role is `teacher` or `admin`; only bootstrap admin may create another admin. Email is normalized lowercase/trimmed; initial password meets password policy. Response `201` is `UserSummary`; stored account has `must_change_password=true`. Duplicate email returns `409 USER_EXISTS`.

### `GET /users/{user_id}`
Returns `UserSummary` plus `allowed_cidrs` and device summaries.

### `PATCH /users/{user_id}`
Request accepts only `{display_name?,role?,status?,max_devices?}`. Empty patch is invalid. Cannot disable/delete the last active admin. Lowering `max_devices` below active count returns `409 DEVICE_LIMIT_IN_USE`; admin must revoke devices first. Role/status changes revoke the target's sessions. Returns updated summary.

### `DELETE /users/{user_id}`
Soft-deactivates the account (sets `status=disabled`), revokes every session, preserves grading records/audit history, returns `204`. Cannot deactivate the caller or last active admin; use `PATCH` to re-enable.

### `PUT /users/{user_id}/ip-policy`
Request `{"allowed_cidrs":["203.0.113.0/24","2001:db8::/48"]}`. Maximum 32 CIDRs. Parse with Python `ipaddress.ip_network(..., strict=False)`, normalize and deduplicate. `[]` means unrestricted. Invalid CIDR returns `400 AUTH_INVALID_INPUT`. Returns `{user_id,allowed_cidrs}`. If the new policy excludes the admin's current source, reject with `409 IP_POLICY_WOULD_LOCKOUT` unless a second active admin remains able to manage access.

### `GET /users/{user_id}/devices` and `DELETE /users/{user_id}/devices/{device_id}`
Admin may list/revoke target devices. Revocation invalidates sessions immediately. Deleting an unknown target/device returns `404`.

## 5. Route authorization matrix
| Route group | Local dev | Staging/public |
|---|---|---|
| `/health`, login, static assets/manifest/SW | Public | Public; health returns only status/version/db health |
| `/auth/logout`, `/auth/me`, `/auth/password`, `/auth/devices` | Session required unless explicit local bypass | Session required |
| Existing exams/submissions/batch/export/gradebooks/config key | Local bypass only if `ENVIRONMENT=local` and explicit `AUTH_DISABLED_LOCAL=true` | Authenticated teacher/admin; runtime key update admin only |
| `/admin/*` | Admin session (or disabled only for isolated tests) | Admin session |

All route groups not explicitly public require authentication in staging/prod. Existing `ADMIN_API_TOKEN` remains for controlled bootstrap/operations only; it is not a user session and cannot authorize teacher APIs.

## Acceptance evidence
- Migration creates exactly the declared auth tables/indexes and records one schema version per migration; the second run is idempotent.
- OpenAPI/route inventory contains every endpoint in this contract with the stated method, path, request fields and success status.
- Contract tests assert exact status and `detail.error_code` for each error row, plus duplicate email, cap conflict and last-admin conflict.
- Response snapshots prove `UserSummary` contains only declared fields; no password hash, session secret, CSRF secret or API key appears.
- Cookie tests assert `HttpOnly`, `SameSite=Lax`, path `/`, and `Secure` on HTTPS deployment; authenticated mutations reject absent/wrong CSRF and wrong Origin.
