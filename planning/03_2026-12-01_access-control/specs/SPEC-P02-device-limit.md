# SPEC-P02 — Device Enrollment Limit

> Tier: 🔴 | Owner area: auth/session service, client PWA storage.

## Contract
`enroll_device(user_id: str, device_id: UUID, label: str, now: datetime) -> DeviceEnrollment`

- Browser generates UUIDv4 once and stores it in IndexedDB under key `edumark.device_id`.
- Login submits device UUID + label. Server begins an SQLite write transaction, confirms active user and device record, then counts non-revoked devices.
- If this UUID is already active for this user, update `last_seen_at`/label and permit login without consuming a new slot.
- If new and active count is below `users.max_devices`, insert and permit login.
- If new and cap is reached, rollback and return `409 DEVICE_LIMIT_REACHED`; never evict another device automatically.
- Admin default cap is 3; account cap range is 1–20. Lowering cap below active count is rejected until devices are revoked.
- A successful login creates a session bound to `(user_id, device_id)`. Revoke device or disable account revokes all bound sessions.

## MUST / MUST NOT
- MUST enforce cap in one transaction safe under concurrent logins, using `BEGIN IMMEDIATE` or equivalent SQLite serialization.
- MUST let user list and revoke their own devices and let admins list/revoke any user's devices.
- MUST identify current device in `/auth/devices` response.
- MUST update `last_seen_at` at most once per 5 minutes per session to avoid a write on every API call.
- MUST explain that device ID represents an app installation/browser profile, not a hardware-backed identity.
- MUST NOT silently revoke the oldest/least-recently-used device to make room.
- MUST NOT use fingerprinting, MAC address, IP address, or user-agent string as device identity.
- MUST NOT allow one user's device UUID record to consume another user's slots; primary key is `(user_id, device_id)`.

## Caller errors
| Error | Behavior |
|---|---|
| Invalid UUID | `400 AUTH_INVALID_INPUT`; prompt app to regenerate a UUID and retry once. |
| Slot cap reached | `409 DEVICE_LIMIT_REACHED`; show device list and explicit revoke action. |
| Device revoked while session active | Next authenticated request returns `401 SESSION_INVALID` and clears cookie. |
| Device missing/owned by another user | `404 USER_NOT_FOUND`; do not disclose ownership. |
| SQLite unavailable | `503 AUTH_STORE_UNAVAILABLE`; fail closed, preserve no partial enrollment. |

## Acceptance evidence
- With cap 3, three unique concurrent device enrollments succeed and a fourth is rejected; active row count remains exactly 3.
- Re-login from the same UUID does not consume another slot.
- Revocation invalidates all sessions for that account/device within one subsequent API request.
- Changing UUID creates a new slot; documentation describes reinstall/profile-reset behavior and spoofing limits.
