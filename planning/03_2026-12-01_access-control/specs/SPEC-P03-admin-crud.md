# SPEC-P03 — User & Access Administration

> Tier: 🔴 | Owner area: admin API and desktop dashboard.

## Contract
Roles are exactly `admin` and `teacher`; account states are `active` and `disabled`.

- Bootstrap: on first deployment only, `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` create one active admin if no admin exists. If an admin already exists, bootstrap values are ignored and not logged. Production startup fails if no active admin exists and bootstrap credentials are absent.
- Admin UI route/panel: accessible only to admins; list, create, view, edit, disable accounts; view/revoke devices; replace an account IP allowlist; set device cap.
- Teacher UI: own account, password change, own device list and revoke actions. No access to user management or other accounts' IP/device data.
- Creating an admin is permitted only to the bootstrap admin account; ordinary admins may create teachers but cannot promote users to admin.
- User deletion is soft disable (`DELETE` API); permanent deletion is forbidden because submissions/audit events may reference account identity.
- Every account create/update/disable, IP policy change, device revocation, password change and login outcome writes a security audit event with actor, subject, action/outcome, resolved IP and timestamp; never log credential material.

## MUST / MUST NOT
- MUST enforce role and resource ownership on server for every request, including API calls that bypass UI.
- MUST prevent self-disable and disabling/demoting the last active admin.
- MUST revoke sessions on account disable, role change, password change, or admin-triggered device revoke.
- MUST update existing records transactionally and preserve prior values if validation fails.
- MUST require CSRF token + same-origin `Origin` on cookie-authenticated mutations.
- MUST return generic user-not-found behavior for cross-account resource probes.
- MUST NOT include password hash, temporary password, cookie/session secret, CSRF token or full IP policy secrets in user list responses.
- MUST NOT permit public signup, teacher admin APIs, permanent user deletion or multi-tenant claims in this release.
- MUST NOT let `ADMIN_API_TOKEN` act as an all-purpose browser session; it only remains for explicitly documented machine administration.

## Admin UI behavior
- Admin dashboard shows paginated users, active/disabled state, active devices/cap and allowlisted CIDRs.
- Create/edit dialogs validate before submission. Disable, revoke-device and policy replacement require a clear confirmation step.
- Show audit-relevant success/failure feedback from API; never pretend a change succeeded on a network error.
- If `must_change_password=true`, teacher can reach only password change/logout until password is updated.

## Error mapping
Use `01-CONTRACTS.md` codes. Add `409 USER_EXISTS`, `409 DEVICE_LIMIT_IN_USE`, `409 IP_POLICY_WOULD_LOCKOUT`. On validation/conflict, caller retains existing values and sees the server message; retry only after correcting the conflict.

## Acceptance evidence
- Direct teacher HTTP calls to every `/admin/*` endpoint return `403 ROLE_FORBIDDEN`; UI hiding alone does not count.
- Test self-disable, last-admin disable/demotion, admin promotion, duplicate email, disabled-account login, forced password change, session revocation and audit redaction.
- Admin creates a teacher; teacher changes temporary password and can use existing grading workflow; teacher cannot list or mutate other users.
- `security_audit_events` contains each required action with no credentials/session values in serialized details.
