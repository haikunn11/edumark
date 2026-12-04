/**
 * Edge IP Extraction & IPv4/IPv6/CIDR Matcher (Pure Web Standard, 0 Node deps)
 */

import { GatewayError } from "./types.ts";

export interface ParsedIp {
  version: 4 | 6;
  value: bigint;
  normalized: string;
}

export interface ParsedNetwork {
  version: 4 | 6;
  networkValue: bigint;
  prefixLen: number;
  mask: bigint;
  normalized: string;
}

const IPV4_MAX = 0xffffffffn;
const IPV6_MAX = (1n << 128n) - 1n;
const IPV4_MAPPED_PREFIX = 0xffffn; // ::ffff:0:0/96 => (ipv6 >> 32n) === 0xffffn

function parseIpv4Raw(raw: string): bigint | null {
  const parts = raw.split(".");
  if (parts.length !== 4) return null;
  let acc = 0n;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    if (part.length > 1 && part.startsWith("0")) return null;
    const n = Number(part);
    if (!Number.isInteger(n) || n < 0 || n > 255) return null;
    acc = (acc << 8n) | BigInt(n);
  }
  return acc;
}

export function formatIpv4(val: bigint): string {
  const v = val & IPV4_MAX;
  const a = Number((v >> 24n) & 0xffn);
  const b = Number((v >> 16n) & 0xffn);
  const c = Number((v >> 8n) & 0xffn);
  const d = Number(v & 0xffn);
  return `${a}.${b}.${c}.${d}`;
}

function parseIpv6Raw(raw: string): bigint | null {
  if (!raw || raw.includes("%")) return null;

  let working = raw;
  let ipv4TailGroups: [number, number] | null = null;

  // Support embedded IPv4 tail (e.g. ::ffff:203.113.20.55)
  if (working.includes(".")) {
    const lastColon = working.lastIndexOf(":");
    if (lastColon === -1) return null;
    const v4Part = working.slice(lastColon + 1);
    const v4Val = parseIpv4Raw(v4Part);
    if (v4Val === null) return null;
    const hi16 = Number((v4Val >> 16n) & 0xffffn);
    const lo16 = Number(v4Val & 0xffffn);
    ipv4TailGroups = [hi16, lo16];
    working = working.slice(0, lastColon);
    if (working.endsWith(":")) {
      if (working.endsWith("::")) return null;
      working = `${working}:`;
    }
  }

  const doubleColonParts = working.split("::");
  if (doubleColonParts.length > 2) return null;

  const parseHexList = (segment: string): number[] | null => {
    if (segment === "") return [];
    const tokens = segment.split(":");
    const nums: number[] = [];
    for (const tok of tokens) {
      if (!/^[0-9a-fA-F]{1,4}$/.test(tok)) return null;
      nums.push(Number.parseInt(tok, 16));
    }
    return nums;
  };

  const targetHextets = ipv4TailGroups ? 6 : 8;
  let groups: number[] = [];

  if (doubleColonParts.length === 2) {
    const left = parseHexList(doubleColonParts[0] ?? "");
    const right = parseHexList(doubleColonParts[1] ?? "");
    if (!left || !right) return null;
    const missing = targetHextets - (left.length + right.length);
    if (missing < 1) return null;
    groups = [...left, ...new Array<number>(missing).fill(0), ...right];
  } else {
    const only = parseHexList(working);
    if (!only || only.length !== targetHextets) return null;
    groups = only;
  }

  if (ipv4TailGroups) {
    groups.push(ipv4TailGroups[0], ipv4TailGroups[1]);
  }
  if (groups.length !== 8) return null;

  let acc = 0n;
  for (const g of groups) {
    acc = (acc << 16n) | BigInt(g & 0xffff);
  }
  return acc;
}

export function formatIpv6(val: bigint): string {
  const v = val & IPV6_MAX;
  const groups: number[] = [];
  for (let i = 7; i >= 0; i--) {
    groups.push(Number((v >> BigInt(i * 16)) & 0xffffn));
  }

  // RFC 5952 longest zero-run compression
  let bestStart = -1;
  let bestLen = 0;
  let curStart = -1;
  let curLen = 0;

  for (let i = 0; i < 8; i++) {
    if (groups[i] === 0) {
      if (curStart === -1) {
        curStart = i;
        curLen = 1;
      } else {
        curLen++;
      }
      if (curLen > bestLen && curLen >= 2) {
        bestStart = curStart;
        bestLen = curLen;
      }
    } else {
      curStart = -1;
      curLen = 0;
    }
  }

  if (bestStart === -1) {
    return groups.map((g) => g.toString(16)).join(":");
  }

  const left = groups
    .slice(0, bestStart)
    .map((g) => g.toString(16))
    .join(":");
  const right = groups
    .slice(bestStart + bestLen)
    .map((g) => g.toString(16))
    .join(":");
  if (!left && !right) return "::";
  if (!left) return `::${right}`;
  if (!right) return `${left}::`;
  return `${left}::${right}`;
}

function isIpv4MappedIpv6(v6: bigint): boolean {
  return (v6 >> 32n) === IPV4_MAPPED_PREFIX;
}

function stripPortFromCandidate(raw: string): string | null {
  const token = raw.trim();
  if (!token) return null;

  // Bracketed IPv6: [2001:db8::1]:8080 or [::ffff:1.2.3.4]:54321
  if (token.startsWith("[")) {
    const closeIdx = token.indexOf("]");
    if (closeIdx === -1) return null;
    const host = token.slice(1, closeIdx);
    const rest = token.slice(closeIdx + 1);
    if (rest !== "") {
      if (!/^:\d{1,5}$/.test(rest)) return null;
      const port = Number(rest.slice(1));
      if (port < 0 || port > 65535) return null;
    }
    return host;
  }

  // Try direct IPv4 or pure IPv6 first
  if (parseIpv4Raw(token) !== null || parseIpv6Raw(token) !== null) {
    return token;
  }

  // Handle IPv4:port or unbracketed IPv4-mapped IPv6 with port (::ffff:203.113.20.55:54321)
  if (token.includes(".") && token.includes(":")) {
    const lastColon = token.lastIndexOf(":");
    const hostPart = token.slice(0, lastColon);
    const portPart = token.slice(lastColon + 1);
    if (/^\d{1,5}$/.test(portPart)) {
      const port = Number(portPart);
      if (port >= 0 && port <= 65535) {
        if (parseIpv4Raw(hostPart) !== null || parseIpv6Raw(hostPart) !== null) {
          return hostPart;
        }
      }
    }
  }

  return null;
}

export function tryParseIp(raw: string): ParsedIp | null {
  const host = stripPortFromCandidate(raw);
  if (!host) return null;

  const v4 = parseIpv4Raw(host);
  if (v4 !== null) {
    return { version: 4, value: v4, normalized: formatIpv4(v4) };
  }

  const v6 = parseIpv6Raw(host);
  if (v6 !== null) {
    if (isIpv4MappedIpv6(v6)) {
      const mappedV4 = v6 & IPV4_MAX;
      return { version: 4, value: mappedV4, normalized: formatIpv4(mappedV4) };
    }
    return { version: 6, value: v6, normalized: formatIpv6(v6) };
  }

  return null;
}

export function isLoopbackParsedIp(parsed: ParsedIp): boolean {
  if (parsed.version === 4) {
    // 127.0.0.0/8
    return ((parsed.value >> 24n) & 0xffn) === 127n;
  }
  // ::1
  return parsed.value === 1n;
}

export function isLoopbackToken(raw: string): boolean {
  const clean = raw.trim().toLowerCase();
  if (!clean) return false;
  if (clean === "localhost" || clean.startsWith("localhost:")) return true;
  const parsed = tryParseIp(clean);
  return parsed ? isLoopbackParsedIp(parsed) : false;
}

function makeBitMask(bits: number, prefixLen: number): bigint {
  if (prefixLen <= 0) return 0n;
  const total = BigInt(bits);
  const p = BigInt(prefixLen);
  if (p >= total) return (1n << total) - 1n;
  return (((1n << p) - 1n) << (total - p)) & ((1n << total) - 1n);
}

export function parseNetworkOrIp(raw: string): ParsedNetwork | null {
  const s = (raw || "").trim();
  if (!s) return null;

  if (!s.includes("/")) {
    const ip = tryParseIp(s);
    if (!ip) return null;
    const bits = ip.version === 4 ? 32 : 128;
    const mask = makeBitMask(bits, bits);
    return {
      version: ip.version,
      networkValue: ip.value,
      prefixLen: bits,
      mask,
      normalized: ip.normalized,
    };
  }

  const slashParts = s.split("/");
  if (slashParts.length !== 2) return null;
  const addrPart = (slashParts[0] ?? "").trim();
  const prefixPart = (slashParts[1] ?? "").trim();
  if (!addrPart || !/^\d{1,3}$/.test(prefixPart)) return null;
  if (prefixPart.length > 1 && prefixPart.startsWith("0")) return null;
  const prefixNum = Number(prefixPart);

  const v4 = parseIpv4Raw(addrPart);
  if (v4 !== null) {
    if (prefixNum < 0 || prefixNum > 32) return null;
    const mask = makeBitMask(32, prefixNum);
    const netVal = v4 & mask;
    return {
      version: 4,
      networkValue: netVal,
      prefixLen: prefixNum,
      mask,
      normalized: `${formatIpv4(netVal)}/${prefixNum}`,
    };
  }

  const v6 = parseIpv6Raw(addrPart);
  if (v6 !== null) {
    if (prefixNum < 0 || prefixNum > 128) return null;
    // Normalize IPv4-mapped IPv6 CIDR ::ffff:a.b.c.d/96..128 into IPv4 network for unified matching,
    // while keeping standard CIDR representation.
    if (isIpv4MappedIpv6(v6) && prefixNum >= 96) {
      const v4Prefix = prefixNum - 96;
      const mask4 = makeBitMask(32, v4Prefix);
      const netVal4 = (v6 & IPV4_MAX) & mask4;
      return {
        version: 4,
        networkValue: netVal4,
        prefixLen: v4Prefix,
        mask: mask4,
        normalized: `${formatIpv4(netVal4)}/${v4Prefix}`,
      };
    }
    const mask6 = makeBitMask(128, prefixNum);
    const netVal6 = v6 & mask6;
    return {
      version: 6,
      networkValue: netVal6,
      prefixLen: prefixNum,
      mask: mask6,
      normalized: `${formatIpv6(netVal6)}/${prefixNum}`,
    };
  }

  return null;
}

/**
 * Validate and normalize single IP or CIDR (IPv4, IPv6, /0..128, IPv4-mapped IPv6).
 * Throws GatewayError(400, "E001") on invalid syntax.
 */
export function validateIpOrCidr(raw: string): string {
  const parsed = parseNetworkOrIp(raw);
  if (!parsed) {
    throw new GatewayError(400, "E001", `Địa chỉ IP hoặc dải CIDR không hợp lệ: '${raw}'`);
  }
  return parsed.normalized;
}

/**
 * Match client IP against single IP or CIDR (supports IPv4, IPv6, /0..128, ::ffff:a.b.c.d).
 */
export function matchIpOrCidr(clientIp: string, ruleIpOrCidr: string): boolean {
  const cipRaw = (clientIp || "").trim();
  const ripRaw = (ruleIpOrCidr || "").trim();
  if (!cipRaw || !ripRaw) return false;

  const clientParsed = tryParseIp(cipRaw);
  const netParsed = parseNetworkOrIp(ripRaw);
  if (!clientParsed || !netParsed) return false;

  // Special case: ::/0 only matches IPv6, 0.0.0.0/0 only matches IPv4
  if (clientParsed.version !== netParsed.version) {
    return false;
  }

  return (clientParsed.value & netParsed.mask) === netParsed.networkValue;
}

/**
 * Extract authentic client IP at network edge:
 * 1. Prioritize Cloudflare's immutable `CF-Connecting-IP` header.
 * 2. Fallback to right-to-left scan of `X-Forwarded-For` choosing the first valid non-loopback IP
 *    (blocks loopback spoofing via XFF: `127.0.0.1`, `::1`, `localhost`).
 * 3. Fallback to `127.0.0.1` only when no proxy header was sent (local direct test).
 */
export function extractClientIp(req: Request): string {
  const cfIpRaw = (req.headers.get("cf-connecting-ip") || "").trim();
  if (cfIpRaw) {
    const parsedCf = tryParseIp(cfIpRaw);
    if (parsedCf) {
      return parsedCf.normalized;
    }
  }

  const xffRaw = req.headers.get("x-forwarded-for");
  if (xffRaw !== null && xffRaw.trim() !== "") {
    const parts = xffRaw
      .split(",")
      .map((p) => p.trim())
      .filter((p) => p.length > 0);

    for (let i = parts.length - 1; i >= 0; i--) {
      const candidate = parts[i] ?? "";
      if (isLoopbackToken(candidate)) {
        // Reject spoofed loopback hops inside X-Forwarded-For
        continue;
      }
      const parsed = tryParseIp(candidate);
      if (parsed && !isLoopbackParsedIp(parsed)) {
        return parsed.normalized;
      }
    }

    // X-Forwarded-For was present, but contained only spoofed loopback or malformed tokens
    return "0.0.0.0";
  }

  const xRealIp = req.headers.get("x-real-ip");
  if (xRealIp !== null && xRealIp.trim() !== "") {
    if (isLoopbackToken(xRealIp)) {
      return "0.0.0.0";
    }
    const parsedReal = tryParseIp(xRealIp);
    if (parsedReal && !isLoopbackParsedIp(parsedReal)) {
      return parsedReal.normalized;
    }
    return "0.0.0.0";
  }

  return "127.0.0.1";
}
