# SPEC-P01 — Client IP Resolution & Account Allowlist

> Tier: 🔴 | Owner area: `backend/app/core/` and auth dependencies.

## Contract
Implement `resolve_client_ip(request: Request, trusted_proxy_networks: list[IPv4Network | IPv6Network]) -> IPv4Address | IPv6Address | None` and `enforce_ip_policy(user_id: str, client_ip: IPAddress | None) -> None`.

1. Parse `request.client.host` as the direct peer. Invalid/missing peer returns `None`.
2. If direct peer is not inside a configured trusted proxy network, ignore all forwarding headers and return direct peer.
3. If direct peer is trusted, parse `X-Forwarded-For` as a comma-separated address chain; walk from right to left, removing trusted proxies, and select the first untrusted address. If malformed, return `None` (never fallback to an untrusted header).
4. `enforce_ip_policy` reads normalized CIDRs for the account. No rows means allow. Otherwise allow only if the resolved IP is in at least one configured network; no IP means deny.
5. Apply to login before creating/enrolling a session and to each protected request. Use the same resolved IP for rate limits and audit events.

## MUST / MUST NOT
- MUST use `ipaddress` parsing and canonical CIDR storage; accept IPv4 and IPv6.
- MUST configure trusted proxy networks explicitly through `TRUSTED_PROXY_CIDRS`; blank means no forwarded headers are trusted.
- MUST block IP-policy mutation that would lock out the last active administrator.
- MUST return `403 IP_NOT_ALLOWED` for an authenticated user's denied request and generic `LOGIN_FAILED` on denied login to avoid account discovery.
- MUST NOT trust `X-Real-IP`, `Forwarded`, query params, request JSON, or arbitrary XFF without the trusted-peer check.
- MUST NOT use IP addresses as user/device identity or silently allow requests on parser errors.
- MUST NOT hard-code a hosting provider's proxy CIDRs into application code.

## Caller error behavior
| Error | Caller behavior |
|---|---|
| CIDR invalid/too many | `400 AUTH_INVALID_INPUT`; preserve prior policy atomically. |
| Current IP disallowed | `403 IP_NOT_ALLOWED`; show admin/contact route, no retry loop. |
| Client IP unresolved with allowlist active | Deny closed; log sanitized event. |
| Trusted proxy config empty | Direct peer is authoritative; staging gate requires a verified public request path. |
| Attempt would lock out last admin | `409 IP_POLICY_WOULD_LOCKOUT`; leave old allowlist unchanged. |

## Acceptance evidence
- Unit matrix covers IPv4, IPv6, CIDR normalization, malformed chains, direct untrusted spoofing, trusted reverse-proxy chains and missing IP.
- A request from an untrusted peer with forged `X-Forwarded-For` cannot enter an allowed CIDR.
- For every protected request under a non-empty policy, allow/deny result matches the resolved network membership.
- No production code path accepts a client-supplied IP value outside trusted-proxy resolution.
