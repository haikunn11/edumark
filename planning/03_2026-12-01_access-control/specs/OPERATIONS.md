# Operations — Secrets, Migration, Hosting & Rollback

> Tier: 🔴 | Applies to Docker/Render staging and the selected production host.

## Required configuration
| Variable | Required outside local | Contract |
|---|---:|---|
| `ENVIRONMENT` | Yes | Must be `staging` or `production`; invalid value fails startup. |
| `AUTH_DISABLED_LOCAL` | No | Defaults false; true is accepted only when `ENVIRONMENT=local`. |
| `BOOTSTRAP_ADMIN_EMAIL` | Initial provisioning | Secret-managed; used only when DB has no active admin. |
| `BOOTSTRAP_ADMIN_PASSWORD` | Initial provisioning | Secret-managed, one-time bootstrap; rotate/remove after setup. |
| `TRUSTED_PROXY_CIDRS` | If behind reverse proxy | Comma-separated CIDRs supplied from verified host documentation; blank trusts no forwarding headers. |
| `EDUMARK_DB_PATH` | Yes for persistent deployment | Must resolve to mounted persistent storage, not container layer. |
| `UPLOAD_DIR` | Yes for persistent deployment | Must resolve to persistent storage with DB backup coverage. |
| `CORS_ORIGINS` | Yes | Canonical HTTPS origin(s); wildcard forbidden in staging/prod with credential auth. |
| `SESSION_IDLE_MINUTES` | Optional | Defaults 720 (12 hours); accepted range 15..720. |
| `SESSION_ABSOLUTE_DAYS` | Optional | Defaults 7; accepted range 1..14. |

Never echo secrets at startup or expose them via health/config endpoints. Runtime key update endpoint remains admin-only; preserve existing API-key storage behavior for this plan unless security review requires a separate change. Do not return raw admin bootstrap token after setup.

## Operational MUST / MUST NOT
- MUST take and verify a pre-migration backup before every schema migration.
- MUST keep database and file backups from the same recovery point; verify restore before enabling public accounts.
- MUST fail deployment readiness if production has wildcard credentialed CORS, no persistent storage, or local auth bypass enabled.
- MUST remove bootstrap password from deployment variables after the first admin is established and document the resulting admin recovery procedure.
- MUST NOT deploy real student submissions to ephemeral container storage.
- MUST NOT trust forwarded IP headers until the immediate proxy source and provider configuration are verified.
- MUST NOT roll back application schema independently when the new release has written incompatible database state.
- MUST NOT put secrets or personal student data into deployment logs or acceptance evidence.

## Provision and deploy order
1. Create persistent disk and mount it; point `EDUMARK_DB_PATH` and `UPLOAD_DIR` into it.
2. Configure secrets, canonical HTTPS URL, CORS origin and verified trusted proxy CIDRs.
3. Run database migration command once before starting web instances. Migration must be idempotent and maintain a pre-migration backup.
4. Start one web instance, confirm `/health` reports `db_ok=true`, bootstrap first admin, remove bootstrap secret, then create teacher accounts.
5. Verify login, current source-IP resolution, IP denial, device enrollment cap, account disable and session revocation.
6. Install PWA from public HTTPS URL; verify uploaded image, gradebook workbook and DB survive process restart.
7. Take encrypted backup and perform a restore drill before accepting real student data.

## Backup and recovery targets
- Daily encrypted backup of SQLite database plus uploads/gradebook files, retention 14 days; before each migration take an additional snapshot.
- Target RPO ≤24 hours and RTO ≤4 hours for initial single-instance deployment.
- Restore procedure restores DB and corresponding files to the same snapshot time; verify row counts and sample referenced files without printing student data.
- Never copy a live WAL database by copying only the main `.db` file; use SQLite backup API or coordinated checkpoint/backup.

## Proxy and rate-limit operations
- Trusted proxy CIDRs must come from the selected host's current official configuration and be verified at deploy time. Do not copy unverified IP ranges from blog posts.
- If host proxy addresses change, update config before changing application trust. A proxy trust failure denies allowlisted logins; it must never trust arbitrary XFF.
- Login rate limit: 5 failures / 15 minutes / normalized account + resolved IP; records expire after 24 hours. Monitor aggregate counts, not credentials.
- Audit retention: 90 days; purge via scheduled bounded delete. Keep auth failure logs free of password/cookie/token content.

## Rollback
1. Disable new teacher logins using deployment maintenance mode; do not delete users or security tables.
2. Roll back application image only if migration is backward compatible. Otherwise restore the pre-migration DB snapshot and matching files as a coordinated unit.
3. Revoke sessions after rollback if cookie/session schema changed.
4. Re-run `/health`, admin login, teacher login and a synthetic grading submission.
5. Record exact image/tag, migration version, backup timestamp and verification results.

## Failure classification
| Failure | Action |
|---|---|
| Invalid/missing production secret | Fail startup; correct secret manager config. |
| Migration fails | Keep maintenance mode; restore backup or fix migration; never start against partially migrated schema. |
| DB/disk unavailable | Fail closed for protected APIs; do not switch silently to in-memory storage. |
| Proxy IP can't be verified | Do not enable IP allowlists in staging until resolution path is measured; authenticated access still requires session. |
| Backup restore fails | Block production sign-off; fix runbook/backup. |
| PWA cache serves stale version | bump cache version, deploy, verify fresh install/update on supported browsers. |

## Acceptance evidence
- Before first staging login, attach persistent disk and record actual resolved DB/upload paths; neither may be inside ephemeral container filesystem.
- Restart and redeploy staging once; 100% of sampled users, exams, submissions, gradebook metadata and referenced files remain readable.
- Restore an encrypted backup into an isolated instance; measure and record RPO ≤24h and RTO ≤4h.
- Verify logs contain no password, cookie, session secret, CSRF value, AI API key or student image bytes.
- Invalid production settings (wildcard CORS with credentials, local auth bypass, missing persistence) each fail readiness with a clear non-secret diagnostic.
