# Plan: EduMark AI — Access Control & PWA Distribution

| Metadata | Value |
|---|---|
| Plan ID | `03_2026-12-01_access-control` |
| Proposed SemVer | `0.6.0` → `1.0.0` (MAJOR; gated on version-source reconciliation) |
| Class | `MAJOR` — authenticated access changes public API behavior |
| Created | `2026-12-01` |
| Status | 🚀 IMPLEMENTED LOCAL — waiting for staging deploy & sign-off |
| Scope | IP allow rules, device enrollment limits, admin CRUD, public HTTPS PWA installation |

## Goal
Make EduMark safe to expose to invited teachers over the internet: identify users, optionally restrict their login/use by IP range, limit registered browser/device slots, let an administrator manage access, and provide a clear install path for the existing PWA on phones and desktop browsers.

## Decision log
| Date | Decision / assumption | Reason |
|---|---|---|
| 2026-12-01 | Interpret “limit devide” as maximum active devices per account. | Fits the adjacent IP and access-management requests. |
| 2026-12-01 | Interpret “CRUD manage” as admin CRUD for teacher accounts, per-account IP policies, and enrolled devices. Existing exam and gradebook CRUD stays as-is. | The existing application already has exam and gradebook CRUD. |
| 2026-12-01 | First public delivery is the existing PWA hosted at one public HTTPS URL; desktop users install it from Edge/Chrome. A native `.exe` is out of scope. | Fits the current FastAPI + static PWA stack with the smallest deployment change. |
| 2026-12-01 | Single-workspace/single-school data model: authenticated teachers share existing exams/submissions. No self-registration or multi-tenant isolation. | Avoids introducing an unrequested tenant model and migrating all existing rows. |
| 2026-12-01 | Use server-managed opaque sessions in secure cookies. Bootstrap the first admin from deployment configuration. | Same-origin PWA and API; avoids storing bearer credentials in browser JavaScript. |

## Replaced decisions
None recorded. These assumptions are draft decisions and must be confirmed before implementation begins.

## SPEC package
| File | Contract area | Tier |
|---|---|---:|
| `specs/00-ARCHITECTURE.md` | Security boundaries, identity/session architecture, invariants and exclusions | 🔴 |
| `specs/01-CONTRACTS.md` | SQLite schema, cookie/session, admin and policy API contracts, error behavior | 🔴 |
| `specs/SPEC-P01-ip-check.md` | Trusted client IP resolution, allowlists and enforcement | 🔴 |
| `specs/SPEC-P02-device-limit.md` | Enrollment, slot limits, revocation and session binding | 🔴 |
| `specs/SPEC-P03-admin-crud.md` | Bootstrap, role checks, user/IP/device management UI and API | 🔴 |
| `specs/SPEC-P04-pwa-distribution.md` | Public HTTPS deployment and install instructions for desktop/mobile PWA | 🟠 |
| `specs/OPERATIONS.md` | Secrets, persistent disk, backups, proxy trust, deployment and rollback | 🔴 |
| `specs/TESTING-ACCEPTANCE.md` | Security test matrix, measurements and local/staging release gates | 🔴 |

## Work packages
| WP | Work | Tier | Done when |
|---|---|---:|---|
| WP-01 | Reconcile version authority and freeze schema/API contracts | 🔴 | `Settings.VERSION`, README, UI, service worker and release metadata agree before a `1.0.0` tag. |
| WP-02 | Add account, session and device persistence; migration/bootstrap | 🔴 | SQLite migration runs idempotently and preserves existing exams/submissions/gradebooks. |
| WP-03 | Implement login/logout/current-session and protected API dependencies | 🔴 | Unauthenticated protected API requests return the contract-defined 401; authorized same-origin PWA requests work. |
| WP-04 | Implement trusted IP extraction, per-user CIDR policies and admin CRUD | 🔴 | Spoofed forwarding headers cannot bypass checks; all CRUD routes enforce role and CSRF rules. |
| WP-05 | Implement device enrollment, per-user caps, revoke and session invalidation | 🔴 | Concurrent enrollment cannot exceed the configured device cap. |
| WP-06 | Add account/login/admin UI and browser device management | 🟠 | Invited teacher can log in; admin can manage accounts and access policies; teacher can revoke their devices. |
| WP-07 | Make PWA installable and document public download/install flow | 🟠 | HTTPS deployment passes PWA install criteria on supported desktop/mobile browsers with exact tested instructions. |
| WP-08 | Harden deploy, persistent storage, backup and restore | 🔴 | Staging restart/redeploy retains DB and files; restore drill meets documented RPO/RTO. |
| WP-09 | Adversarial test, acceptance evidence, docs, version and release checklist | 🔴 | All local gates pass; staging gates measured; no unresolved P0/P1 security finding. |

## Execution checklist
- [x] Owner confirms assumptions in the decision log, especially PWA vs native installer and shared teacher data.
- [x] Resolve existing `0.2.0` / `0.6.0` version mismatch and approve target release number (`1.0.0`).
- [x] Approve schema/API contracts in `specs/01-CONTRACTS.md` before coding.
- [x] Complete WP-02 through WP-08 in dependency order (local implementation & WAL backup script).
- [x] Update module docs, `brain4agent/`, requirements and deployment settings as implementation lands.
- [x] Run test/type/static checks listed in acceptance spec and capture actual exit codes (`86 passed`).
- [x] Complete adversarial IP, device-cap, session and role tests (`tests/test_access_control.py`).
- [ ] Complete staging deploy, HTTPS install verification, persistence/restore drill.
- [ ] Mark each environment-specific exit gate; only then sign off and release.

## Exit status
No work package is started. This plan remains a draft until the owner approves scope and assumptions. Exit gates are defined in `specs/TESTING-ACCEPTANCE.md`.
