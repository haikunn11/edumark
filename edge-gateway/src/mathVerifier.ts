/**
 * Deterministic Algebraic & Arithmetic Verifier + Score Clamping (`fitResultToMax`)
 * - Pure TypeScript recursive-descent AST math parser (ZERO `eval()` / `new Function()`)
 * - Deterministic multi-point equivalence testing across `x ∈ {-3, -1.5, 0.5, 2, 3.5}`
 *   combined with univariate real-root cross-checking (handles denominator clearing & scaling)
 * - Arithmetic / currency / percentage / geometry degree verification
 * - Invariant B3 `fitResultToMax`: `suggested_score === round(sum(criteria.earned_points), 2)` in `[0, maxScore]`
 */

import type {
  ConfidenceBadge,
  CriterionEvaluation,
  ExtractedQuestion,
  MathVerificationSummary,
  QuestionGradingResult,
} from "./types.ts";

export const SAMPLE_POINTS: readonly number[] = [-3, -1.5, 0.5, 2, 3.5];
const SECONDARY_Y_POINTS: readonly number[] = [2, -1.5, 3.5, -3, 0.5];
const FALLBACK_POINTS: readonly number[] = [-2.25, -0.75, 1.25, 2.75, 4.25];
const ALLOWED_VARIABLES = new Set(["x", "y", "z", "t", "m", "k", "a", "b", "n"]);
const ALLOWED_FUNCTIONS = new Set(["sqrt", "abs", "sin", "cos", "tan"]);

export function round2(val: number): number {
  if (!Number.isFinite(val)) return 0;
  return Math.round((val + Number.EPSILON) * 100) / 100;
}

// ============================================================================
// Safe Recursive-Descent Algebraic AST Parser & Evaluator (No eval!)
// ============================================================================

type Token =
  | { kind: "num"; value: number }
  | { kind: "id"; name: string }
  | { kind: "op"; op: "+" | "-" | "*" | "/" | "^" }
  | { kind: "lparen" }
  | { kind: "rparen" };

export type AstNode =
  | { type: "num"; value: number }
  | { type: "var"; name: string }
  | { type: "unary"; op: "+" | "-"; arg: AstNode }
  | { type: "binary"; op: "+" | "-" | "*" | "/" | "^"; left: AstNode; right: AstNode }
  | { type: "call"; fn: string; arg: AstNode };

function tokenizeMath(expr: string): Token[] | null {
  const tokens: Token[] = [];
  let i = 0;
  const n = expr.length;

  while (i < n) {
    const ch = expr[i] ?? "";
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\n") {
      i++;
      continue;
    }
    if (ch === "(") {
      tokens.push({ kind: "lparen" });
      i++;
      continue;
    }
    if (ch === ")") {
      tokens.push({ kind: "rparen" });
      i++;
      continue;
    }
    if (ch === "+" || ch === "-" || ch === "*" || ch === "/" || ch === "^") {
      tokens.push({ kind: "op", op: ch });
      i++;
      continue;
    }
    if ((ch >= "0" && ch <= "9") || ch === ".") {
      let start = i;
      let dotCount = 0;
      while (i < n) {
        const c = expr[i] ?? "";
        if (c === ".") {
          dotCount++;
          if (dotCount > 1) return null;
          i++;
        } else if (c >= "0" && c <= "9") {
          i++;
        } else {
          break;
        }
      }
      const numStr = expr.slice(start, i);
      if (numStr === ".") return null;
      const numVal = Number(numStr);
      if (!Number.isFinite(numVal)) return null;
      tokens.push({ kind: "num", value: numVal });
      continue;
    }
    if ((ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z")) {
      let start = i;
      while (i < n) {
        const c = expr[i] ?? "";
        if ((c >= "a" && c <= "z") || (c >= "A" && c <= "Z")) {
          i++;
        } else {
          break;
        }
      }
      const rawId = expr.slice(start, i).toLowerCase();
      if (ALLOWED_FUNCTIONS.has(rawId)) {
        tokens.push({ kind: "id", name: rawId });
      } else {
        // Split multi-letter implicit product like `xy` -> `x`, `y`
        for (const letter of rawId) {
          if (!ALLOWED_VARIABLES.has(letter)) return null;
          tokens.push({ kind: "id", name: letter });
        }
      }
      continue;
    }
    return null;
  }

  // Insert explicit '*' for implicit multiplication:
  // e.g. 2x, 2(x+1), (x+1)(x-2), x(x+1), 2sqrt(x), (x)2
  const expanded: Token[] = [];
  for (let idx = 0; idx < tokens.length; idx++) {
    const curr = tokens[idx]!;
    expanded.push(curr);
    const next = tokens[idx + 1];
    if (!next) continue;

    const currEndsValue =
      curr.kind === "num" ||
      curr.kind === "rparen" ||
      (curr.kind === "id" && !ALLOWED_FUNCTIONS.has(curr.name));

    const nextStartsValue =
      next.kind === "lparen" || next.kind === "id" || next.kind === "num";

    if (currEndsValue && nextStartsValue) {
      // Avoid `num num` unless separated via parens; if `num num` occurred due to whitespace it is invalid syntax
      if (curr.kind === "num" && next.kind === "num") {
        return null;
      }
      expanded.push({ kind: "op", op: "*" });
    }
  }

  return expanded;
}

export function parseMathAst(expr: string): { ast: AstNode; vars: Set<string> } | null {
  const tokens = tokenizeMath(expr);
  if (!tokens || tokens.length === 0) return null;
  if (tokens.length > 256) return null; // Guard against pathological input

  let pos = 0;
  const vars = new Set<string>();

  const peek = (): Token | undefined => tokens[pos];
  const consume = (): Token | undefined => tokens[pos++];

  const parseExpr = (): AstNode | null => parseAddSub();

  const parseAddSub = (): AstNode | null => {
    let left = parseMulDiv();
    if (!left) return null;
    while (true) {
      const t = peek();
      if (t && t.kind === "op" && (t.op === "+" || t.op === "-")) {
        consume();
        const right = parseMulDiv();
        if (!right) return null;
        left = { type: "binary", op: t.op, left, right };
      } else {
        break;
      }
    }
    return left;
  };

  const parseMulDiv = (): AstNode | null => {
    let left = parseUnary();
    if (!left) return null;
    while (true) {
      const t = peek();
      if (t && t.kind === "op" && (t.op === "*" || t.op === "/")) {
        consume();
        const right = parseUnary();
        if (!right) return null;
        left = { type: "binary", op: t.op, left, right };
      } else {
        break;
      }
    }
    return left;
  };

  const parseUnary = (): AstNode | null => {
    const t = peek();
    if (t && t.kind === "op" && (t.op === "+" || t.op === "-")) {
      consume();
      const arg = parseUnary();
      if (!arg) return null;
      return { type: "unary", op: t.op, arg };
    }
    return parsePower();
  };

  const parsePower = (): AstNode | null => {
    const base = parsePrimary();
    if (!base) return null;
    const t = peek();
    if (t && t.kind === "op" && t.op === "^") {
      consume();
      // Right-associative exponent, supports unary sign in exponent (`x^-2`)
      const exp = parseUnary();
      if (!exp) return null;
      return { type: "binary", op: "^", left: base, right: exp };
    }
    return base;
  };

  const parsePrimary = (): AstNode | null => {
    const t = peek();
    if (!t) return null;

    if (t.kind === "num") {
      consume();
      return { type: "num", value: t.value };
    }

    if (t.kind === "id") {
      consume();
      if (ALLOWED_FUNCTIONS.has(t.name)) {
        const open = consume();
        if (!open || open.kind !== "lparen") return null;
        const inner = parseExpr();
        if (!inner) return null;
        const close = consume();
        if (!close || close.kind !== "rparen") return null;
        return { type: "call", fn: t.name, arg: inner };
      }
      if (!ALLOWED_VARIABLES.has(t.name)) return null;
      vars.add(t.name);
      return { type: "var", name: t.name };
    }

    if (t.kind === "lparen") {
      consume();
      const inner = parseExpr();
      if (!inner) return null;
      const close = consume();
      if (!close || close.kind !== "rparen") return null;
      return inner;
    }

    return null;
  };

  const ast = parseExpr();
  if (!ast || pos !== tokens.length) return null;
  return { ast, vars };
}

export function evalMathAst(node: AstNode, env: Record<string, number>): number {
  switch (node.type) {
    case "num":
      return node.value;
    case "var": {
      const v = env[node.name];
      return v === undefined ? Number.NaN : v;
    }
    case "unary": {
      const val = evalMathAst(node.arg, env);
      return node.op === "-" ? -val : val;
    }
    case "binary": {
      const l = evalMathAst(node.left, env);
      const r = evalMathAst(node.right, env);
      if (!Number.isFinite(l) || !Number.isFinite(r)) return Number.NaN;
      switch (node.op) {
        case "+":
          return l + r;
        case "-":
          return l - r;
        case "*":
          return l * r;
        case "/":
          return Math.abs(r) < 1e-12 ? Number.NaN : l / r;
        case "^": {
          const p = Math.pow(l, r);
          return Number.isFinite(p) ? p : Number.NaN;
        }
      }
      break;
    }
    case "call": {
      const a = evalMathAst(node.arg, env);
      if (!Number.isFinite(a)) return Number.NaN;
      switch (node.fn) {
        case "sqrt":
          return a < -1e-12 ? Number.NaN : Math.sqrt(Math.max(0, a));
        case "abs":
          return Math.abs(a);
        case "sin":
          return Math.sin(a);
        case "cos":
          return Math.cos(a);
        case "tan":
          return Math.tan(a);
        default:
          return Number.NaN;
      }
    }
  }
  return Number.NaN;
}

// ============================================================================
// LaTeX Normalization & Equation / Arithmetic Extraction
// ============================================================================

function latexFracToAscii(expr: string): string {
  const fracRe = /\\frac\{([^{}]+)\}\{([^{}]+)\}/g;
  let prev = "";
  let cur = expr;
  let guard = 0;
  while (prev !== cur && guard < 10) {
    prev = cur;
    cur = cur.replace(fracRe, "(($1)/($2))");
    guard++;
  }
  return cur;
}

function normalizeMathFragment(raw: string): string {
  let s = (raw || "").trim();
  if (!s) return "";
  s = s.replace(/\$/g, "");
  s = s.replace(/\\text\{[^}]*\}/g, " ");
  s = s.replace(/\\left|\\right|\\,|\\;|\\:|\\!/g, "");
  s = latexFracToAscii(s);
  s = s.replace(/\\sqrt\{([^{}]+)\}/g, "sqrt($1)");
  s = s.replace(/\\cdot|\\times|×/g, "*");
  s = s.replace(/\\div|÷/g, "/");
  s = s.replace(/−|–/g, "-");
  // Strip common Vietnamese prefixes
  s = s.replace(
    /^(?:ta có|suy ra|vậy|tương đương|khi đó|do đó|giải|đkxđ|điều kiện|kết luận|cách\s*\d+|c\d+)\s*[:.]?\s*/i,
    "",
  );
  // Strip Vietnamese parenthetical annotations at end of line e.g. (thỏa mãn), (tm), (loại)
  s = s.replace(
    /\([^)]*[àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗộơớờởỡợùúủũụưứừửữựỳýỷỹỵđ][^)]*\)/gi,
    "",
  );
  s = s.replace(/\((?:thoa man|tinh sai|tm|loai|nhan|dkxd)[^)]*\)/gi, "");
  s = s.replace(/^[.,;:\s]+|[.,;:\s]+$/g, "");
  return s;
}

interface ParsedEquation {
  rawChunk: string;
  lhs: AstNode;
  rhs: AstNode;
  diffAst: AstNode;
  vars: string[];
  explicitRootValue: number | null;
}

function parseSingleEquation(eqText: string): ParsedEquation | null {
  const cleaned = normalizeMathFragment(eqText);
  if (!cleaned.includes("=")) return null;
  if (
    cleaned.includes("!=") ||
    cleaned.includes("\\neq") ||
    cleaned.includes("≠") ||
    cleaned.includes("<=") ||
    cleaned.includes(">=") ||
    cleaned.includes("{") ||
    cleaned.includes("}")
  ) {
    return null;
  }

  const parts = cleaned.split("=");
  if (parts.length !== 2) return null;
  const lhsStr = (parts[0] || "").trim();
  const rhsStr = (parts[1] || "").trim();
  if (!lhsStr || !rhsStr) return null;
  if (!/^[0-9a-zA-Z\s+\-*/^().]+$/.test(lhsStr) || !/^[0-9a-zA-Z\s+\-*/^().]+$/.test(rhsStr)) {
    return null;
  }

  const parsedLhs = parseMathAst(lhsStr);
  const parsedRhs = parseMathAst(rhsStr);
  if (!parsedLhs || !parsedRhs) return null;

  const unionVars = new Set<string>([...parsedLhs.vars, ...parsedRhs.vars]);
  if (unionVars.size === 0 || unionVars.size > 2) return null;

  let explicitRootValue: number | null = null;
  if (unionVars.size === 1) {
    if (parsedLhs.ast.type === "var" && parsedRhs.vars.size === 0) {
      const v = evalMathAst(parsedRhs.ast, {});
      if (Number.isFinite(v)) explicitRootValue = v;
    } else if (parsedRhs.ast.type === "var" && parsedLhs.vars.size === 0) {
      const v = evalMathAst(parsedLhs.ast, {});
      if (Number.isFinite(v)) explicitRootValue = v;
    }
  }

  return {
    rawChunk: eqText.trim(),
    lhs: parsedLhs.ast,
    rhs: parsedRhs.ast,
    diffAst: { type: "binary", op: "-", left: parsedLhs.ast, right: parsedRhs.ast },
    vars: [...unionVars].sort(),
    explicitRootValue,
  };
}

function extractEquationsFromLine(text: string): ParsedEquation[] {
  const chunks = text.split(/\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒/);
  const out: ParsedEquation[] = [];
  for (const chunk of chunks) {
    const parsed = parseSingleEquation(chunk);
    if (parsed) out.push(parsed);
  }
  return out;
}

/**
 * Deterministic univariate real-root finder on [-50, 50] combining grid scan + bisection/secant.
 */
function findUnivariateRealRoots(eq: ParsedEquation, varName: string): number[] {
  if (eq.explicitRootValue !== null) {
    return [roundRoot(eq.explicitRootValue)];
  }

  const fn = (x: number): number => evalMathAst(eq.diffAst, { [varName]: x });
  const roots: number[] = [];
  const addRoot = (r: number) => {
    if (!Number.isFinite(r)) return;
    const val = fn(r);
    if (!Number.isFinite(val) || Math.abs(val) > 1e-4) return;
    const rounded = roundRoot(r);
    if (!roots.some((existing) => Math.abs(existing - rounded) <= 1e-4)) {
      roots.push(rounded);
    }
  };

  // Scan fine grid across [-50, 50] including common fractions
  const step = 0.25;
  let prevX = -50;
  let prevY = fn(prevX);

  for (let x = -50 + step; x <= 50 + 1e-9; x += step) {
    const currY = fn(x);
    if (Number.isFinite(prevY) && Math.abs(prevY) <= 1e-9) {
      addRoot(prevX);
    }
    if (Number.isFinite(currY) && Math.abs(currY) <= 1e-9) {
      addRoot(x);
    } else if (Number.isFinite(prevY) && Number.isFinite(currY) && prevY * currY < 0) {
      // Bisection refinement (guarding against vertical asymptote jump)
      let lo = prevX;
      let hi = x;
      let yLo = prevY;
      let validBracket = true;
      for (let iter = 0; iter < 45; iter++) {
        const mid = 0.5 * (lo + hi);
        const yMid = fn(mid);
        if (!Number.isFinite(yMid)) {
          validBracket = false;
          break;
        }
        if (Math.abs(yMid) <= 1e-11) {
          lo = hi = mid;
          break;
        }
        if (yLo * yMid <= 0) {
          hi = mid;
        } else {
          lo = mid;
          yLo = yMid;
        }
      }
      if (validBracket) {
        const candidate = 0.5 * (lo + hi);
        const yc = fn(candidate);
        if (Number.isFinite(yc) && Math.abs(yc) <= 1e-5) {
          addRoot(candidate);
        }
      }
    } else if (
      // Detect even-multiplicity tangent roots (e.g. (x - 1/3)^2 = 0) via local minimum near 0
      Number.isFinite(prevY) &&
      Number.isFinite(currY) &&
      Math.min(Math.abs(prevY), Math.abs(currY)) < 0.25
    ) {
      // Golden-section / ternary search for |fn(x)| minimum on [prevX, x]
      let a = prevX;
      let b = x;
      for (let iter = 0; iter < 32; iter++) {
        const m1 = a + (b - a) / 3;
        const m2 = b - (b - a) / 3;
        const v1 = Math.abs(fn(m1));
        const v2 = Math.abs(fn(m2));
        if (!Number.isFinite(v1) || !Number.isFinite(v2)) break;
        if (v1 < v2) b = m2;
        else a = m1;
      }
      const mid = 0.5 * (a + b);
      const ym = fn(mid);
      if (Number.isFinite(ym) && Math.abs(ym) <= 1e-6) {
        addRoot(mid);
      }
    }

    prevX = x;
    prevY = currY;
  }

  return roots.sort((a, b) => a - b);
}

function roundRoot(x: number): number {
  const nearestInt = Math.round(x);
  if (Math.abs(x - nearestInt) < 1e-6) return nearestInt;
  return Math.round(x * 1e6) / 1e6;
}

function formatRootNum(x: number): string {
  const nearestInt = Math.round(x);
  if (Math.abs(x - nearestInt) < 1e-6) return String(nearestInt);
  return String(Math.round(x * 10000) / 10000);
}

/**
 * Multi-point equivalence check across deterministic `SAMPLE_POINTS = [-3, -1.5, 0.5, 2, 3.5]`
 * plus real-root equivalence for rational/radical equations.
 */
function areEquationsEquivalent(
  prevEq: ParsedEquation,
  currEq: ParsedEquation,
): { equivalent: boolean; prevRootsStr: string; currRootsStr: string } {
  // 1. Multi-point constant non-zero ratio test on SAMPLE_POINTS `[-3, -1.5, 0.5, 2, 3.5]`
  const allPoints = [...SAMPLE_POINTS, ...FALLBACK_POINTS];
  const primaryVar = currEq.vars[0] || "x";
  const secondaryVar = currEq.vars[1] || "y";

  const ratios: number[] = [];
  let zeroMismatch = false;
  let validSampleCount = 0;

  for (let idx = 0; idx < allPoints.length; idx++) {
    const px = allPoints[idx]!;
    const py = SECONDARY_Y_POINTS[idx % SECONDARY_Y_POINTS.length]!;
    const env: Record<string, number> = {
      [primaryVar]: px,
      [secondaryVar]: py,
    };
    const v1 = evalMathAst(prevEq.diffAst, env);
    const v2 = evalMathAst(currEq.diffAst, env);
    if (!Number.isFinite(v1) || !Number.isFinite(v2)) continue;

    validSampleCount++;
    const z1 = Math.abs(v1) <= 1e-7;
    const z2 = Math.abs(v2) <= 1e-7;
    if (z1 && z2) continue;
    if (z1 !== z2) {
      zeroMismatch = true;
      break;
    }
    ratios.push(v1 / v2);
    if (validSampleCount >= 5 && idx >= SAMPLE_POINTS.length - 1) {
      break;
    }
  }

  if (!zeroMismatch && ratios.length >= 2) {
    const refRatio = ratios[0]!;
    if (
      Math.abs(refRatio) > 1e-8 &&
      ratios.every((r) => Math.abs(r - refRatio) <= Math.max(1e-5, Math.abs(refRatio) * 1e-5))
    ) {
      return { equivalent: true, prevRootsStr: "", currRootsStr: "" };
    }
  }

  // 2. Univariate solution-set equivalence (handles clearing denominators like x/(x-2) + 1 = 4/(x-2) <=> x + x - 2 = 4)
  if (prevEq.vars.length === 1 && currEq.vars.length === 1 && prevEq.vars[0] === currEq.vars[0]) {
    const vName = prevEq.vars[0]!;
    const prevRoots = findUnivariateRealRoots(prevEq, vName);
    const currRoots = findUnivariateRealRoots(currEq, vName);
    const prevStr = prevRoots.length ? prevRoots.map(formatRootNum).join(", ") : "∅";
    const currStr = currRoots.length ? currRoots.map(formatRootNum).join(", ") : "∅";

    if (currRoots.length > 0 && prevRoots.length > 0) {
      // Every root in currRoots must either be a root of prevEq (or currRoots is a subset of prevRoots, e.g. concluding 1 branch)
      const currSatisfiesPrev = currRoots.every((cr) => {
        const valPrev = evalMathAst(prevEq.diffAst, { [vName]: cr });
        return (
          (Number.isFinite(valPrev) && Math.abs(valPrev) <= 1e-4) ||
          prevRoots.some((pr) => Math.abs(pr - cr) <= 1e-3)
        );
      });
      if (currSatisfiesPrev) {
        return { equivalent: true, prevRootsStr: prevStr, currRootsStr: currStr };
      }
    }

    return { equivalent: false, prevRootsStr: prevStr, currRootsStr: currStr };
  }

  return { equivalent: false, prevRootsStr: "?", currRootsStr: "?" };
}

// ============================================================================
// Pure Arithmetic / Currency / Percentage / Degree Verification
// ============================================================================

function normalizeNumericExpr(raw: string): string {
  let s = (raw || "").trim();
  if (!s) return "";

  if (s.includes(":")) {
    const lastColon = s.lastIndexOf(":");
    const left = s.slice(0, lastColon);
    const right = s.slice(lastColon + 1);
    if (/[a-zA-Zà-ỹÀ-Ỹ]/.test(left) && /\d/.test(right)) {
      s = right.trim();
    }
  }

  s = s.replace(/\$/g, "");
  s = s.replace(/\\text\{[^}]*\}/g, " ");
  s = s.replace(/\\left|\\right|\\,|\\;|\\:|\\!/g, "");
  s = latexFracToAscii(s);
  s = s.replace(/\\sqrt\{([^{}]+)\}/g, "sqrt($1)");
  s = s.replace(/\\cdot|\\times|×/g, "*");
  s = s.replace(/\\div|÷/g, "/");
  s = s.replace(/−|–/g, "-");
  // Degrees (180^\circ, 70°)
  s = s.replace(/\^\{?\s*\\circ\s*\}?|\\circ|°/g, "");
  // Common Vietnamese units
  s = s.replace(/\((?:đồng|đ|vnd|cm|mm|dm|m|km|g|kg)\)/gi, " ");
  s = s.replace(/\b(?:đồng|vnd|cm|mm|dm|km|kg)\b/gi, " ");
  s = s.replace(/(?<=\d)\s*đ(?=$|\s|[.,;)])/gi, "");
  // Vietnamese thousand separators: 250.000 -> 250000
  s = s.replace(/(?<!\d)(\d{1,3}(?:\.\d{3})+)(?!\d)/g, (m) => m.replace(/\./g, ""));
  s = s.replace(/(?<!\d)(\d{1,3}(?:\s+\d{3})+)(?!\d)/g, (m) => m.replace(/\s+/g, ""));
  // Dot multiplication after closing paren: (800000).20%
  s = s.replace(/\)\s*\.\s*(?=\d|\()/g, ")*");
  // Percentage: 20% -> (20/100)
  s = s.replace(/(\d+(?:\.\d+)?)\s*%/g, "($1/100)");
  s = s.replace(/^[.,;:\s]+|[.,;:\s]+$/g, "");
  return s;
}

function checkArithmeticLine(
  text: string,
): Array<{ desc: string; ok: boolean; message: string }> {
  const results: Array<{ desc: string; ok: boolean; message: string }> = [];
  const pureNumRe = /^[0-9a-z\s+\-*/^().]+$/;
  const chunks = (text || "").split(/\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒/);

  for (const chunk of chunks) {
    if (!chunk.includes("=")) continue;
    if (
      chunk.includes("!=") ||
      chunk.includes("\\neq") ||
      chunk.includes("≠") ||
      chunk.includes("<=") ||
      chunk.includes(">=") ||
      chunk.includes("\\{") ||
      /s\s*=\s*\{/i.test(chunk)
    ) {
      continue;
    }

    const segs = chunk.split("=");
    const normSegs: Array<{ raw: string; parsed: AstNode }> = [];
    for (const seg of segs) {
      const ns = normalizeNumericExpr(seg);
      if (!ns || !/\d/.test(ns) || !pureNumRe.test(ns)) continue;
      const astRes = parseMathAst(ns);
      if (astRes && astRes.vars.size === 0) {
        normSegs.push({ raw: seg.trim(), parsed: astRes.ast });
      }
    }

    for (let i = 0; i < normSegs.length - 1; i++) {
      const segA = normSegs[i]!;
      const segB = normSegs[i + 1]!;
      if (segA.raw === segB.raw) continue;
      const va = evalMathAst(segA.parsed, {});
      const vb = evalMathAst(segB.parsed, {});
      if (!Number.isFinite(va) || !Number.isFinite(vb)) continue;

      if (Math.abs(va - vb) <= 1e-4) {
        results.push({ desc: `${segA.raw} = ${segB.raw}`, ok: true, message: "" });
      } else {
        const expFmt = formatRootNum(va);
        const gotFmt = formatRootNum(vb);
        results.push({
          desc: `${segA.raw} = ${segB.raw}`,
          ok: false,
          message: `Tính toán sai ('${segA.raw} = ${segB.raw}'): giá trị đúng là ${expFmt}, nhưng bài viết ra ${gotFmt}.`,
        });
      }
    }
  }

  return results;
}

/**
 * Deterministically verify algebraic transitions and arithmetic expressions in an ExtractedQuestion.
 * Automatically ignores strikethrough (`is_strikethrough === true` or `line_type === 'scratch'`) lines.
 */
export function verifyQuestionMath(question: ExtractedQuestion): MathVerificationSummary {
  const activeLines = (question.lines || []).filter(
    (line) => !line.is_strikethrough && line.line_type !== "scratch",
  );

  const steps: Array<{ lineNo: number; eq: ParsedEquation }> = [];
  const arithChecks: Array<{ lineNo: number; desc: string; ok: boolean; message: string }> = [];

  for (let idx = 0; idx < activeLines.length; idx++) {
    const line = activeLines[idx]!;
    const candidate = (line.latex || line.raw_text || "").trim();
    if (!candidate) continue;
    const lineNo = line.line_no || (line.line_index !== undefined ? line.line_index + 1 : idx + 1);
    const eqHits = extractEquationsFromLine(candidate);
    if (eqHits.length > 0) {
      for (const eq of eqHits) {
        steps.push({ lineNo, eq });
      }
    } else {
      for (const chk of checkArithmeticLine(candidate)) {
        arithChecks.push({ lineNo, ...chk });
      }
    }
  }

  if (steps.length === 0 && arithChecks.length === 0) {
    return {
      equations_checked: 0,
      valid_transitions: 0,
      invalid_transitions: 0,
      detected_roots: [],
      issues: [],
      summary: "Chưa trích xuất được phương trình đại số đơn giản để kiểm chứng tự động.",
    };
  }

  let validTransitions = 0;
  let invalidTransitions = 0;
  const issues: string[] = [];
  const detectedRoots: string[] = [];

  let prevStep: { lineNo: number; eq: ParsedEquation } | null = null;

  for (const curr of steps) {
    if (curr.eq.explicitRootValue !== null && curr.eq.vars.length === 1) {
      detectedRoots.push(`${curr.eq.vars[0]} = ${formatRootNum(curr.eq.explicitRootValue)}`);
    }

    if (
      prevStep &&
      prevStep.eq.vars.length === curr.eq.vars.length &&
      prevStep.eq.vars.every((v, i) => v === curr.eq.vars[i])
    ) {
      const cmp = areEquationsEquivalent(prevStep.eq, curr.eq);
      if (cmp.equivalent) {
        validTransitions++;
      } else {
        invalidTransitions++;
        if (cmp.prevRootsStr && cmp.currRootsStr) {
          issues.push(
            `Dòng ${curr.lineNo} ('${curr.eq.rawChunk}'): Tập nghiệm đổi từ {${cmp.prevRootsStr}} (dòng ${prevStep.lineNo}) sang {${cmp.currRootsStr}} — nghi ngờ sai biến đổi/tính toán.`,
          );
        } else {
          issues.push(
            `Dòng ${curr.lineNo} ('${curr.eq.rawChunk}'): Biểu thức không tương đương đại số với dòng ${prevStep.lineNo} trên tập điểm thử.`,
          );
        }
      }
    }

    prevStep = curr;
  }

  for (const chk of arithChecks) {
    if (chk.ok) {
      validTransitions++;
    } else {
      invalidTransitions++;
      issues.push(`Dòng ${chk.lineNo}: ${chk.message}`);
    }
  }

  const totalChecked = steps.length + arithChecks.length;
  let summary: string;
  if (invalidTransitions > 0) {
    summary =
      `Kiểm chứng toán học ${totalChecked} biểu thức: phát hiện ${invalidTransitions} bước biến đổi/tính toán sai. ` +
      issues.slice(0, 2).join(" ");
  } else if (validTransitions > 0) {
    summary = `Kiểm chứng toán học xác nhận ${validTransitions}/${validTransitions} bước biến đổi & tính toán chính xác.`;
  } else {
    summary = `Đã đọc ${totalChecked} phương trình toán học hợp lệ.`;
  }

  return {
    equations_checked: totalChecked,
    valid_transitions: validTransitions,
    invalid_transitions: invalidTransitions,
    detected_roots: detectedRoots,
    issues,
    summary,
  };
}

export function mergeMathVerifications(
  list: MathVerificationSummary[],
): MathVerificationSummary {
  if (list.length === 0) {
    return {
      equations_checked: 0,
      valid_transitions: 0,
      invalid_transitions: 0,
      detected_roots: [],
      issues: [],
      summary: "Chưa có biểu thức toán học để kiểm chứng.",
    };
  }
  if (list.length === 1) return list[0]!;

  let equationsChecked = 0;
  let validTransitions = 0;
  let invalidTransitions = 0;
  const detectedRoots: string[] = [];
  const issues: string[] = [];

  for (const mv of list) {
    equationsChecked += mv.equations_checked;
    validTransitions += mv.valid_transitions;
    invalidTransitions += mv.invalid_transitions;
    if (mv.detected_roots) detectedRoots.push(...mv.detected_roots);
    issues.push(...mv.issues);
  }

  let summary: string;
  if (invalidTransitions > 0) {
    summary =
      `Kiểm chứng ${equationsChecked} biểu thức toàn bài: phát hiện ${invalidTransitions} bước sai. ` +
      issues.slice(0, 2).join(" ");
  } else if (validTransitions > 0) {
    summary = `Kiểm chứng toán học xác nhận ${validTransitions}/${validTransitions} bước biến đổi chính xác.`;
  } else {
    summary = `Đã kiểm tra ${equationsChecked} biểu thức toán học.`;
  }

  return {
    equations_checked: equationsChecked,
    valid_transitions: validTransitions,
    invalid_transitions: invalidTransitions,
    detected_roots: detectedRoots,
    issues,
    summary,
  };
}

// ============================================================================
// Score Clamping & Proportional Rescaling (`fitResultToMax` — Invariant B3)
// ============================================================================

const SCORE_EPS = 0.01;

/**
 * Clamp each criterion to `[0, max_points]`, rescale proportionally if criteria sum exceeds `maxScore`
 * (e.g. LLM graded on a 10-point scale for a 2.0-point question), and guarantee:
 * - `suggested_score === round2(sum(criteria.earned_points))`
 * - `0 <= suggested_score <= maxScore`
 */
export function fitResultToMax(
  result: QuestionGradingResult,
  maxScore?: number,
): QuestionGradingResult {
  const oldTotal = Number(result.total_points ?? result.max_score ?? 0) || 0;
  const targetMax = round2(Math.max(0, maxScore !== undefined ? Number(maxScore) : oldTotal));

  const rawEvals = Array.isArray(result.criteria_evaluations)
    ? result.criteria_evaluations
    : [];

  const normalizedEvals: CriterionEvaluation[] = rawEvals.map((c, idx) => {
    const mp = Math.max(0, Number(c.max_points ?? c.max_score ?? 0) || 0);
    const ep = Math.max(0, Number(c.earned_points ?? c.score ?? 0) || 0);
    const clampedEp = Math.min(mp, ep);
    const status =
      c.status === "passed" || c.status === "partial" || c.status === "failed"
        ? c.status
        : clampedEp >= mp && mp > 0
          ? "passed"
          : clampedEp > 0
            ? "partial"
            : "failed";
    return {
      criterion_id: String(c.criterion_id || `C${idx + 1}`),
      name: String(c.name || `Tiêu chí ${idx + 1}`),
      earned_points: round2(clampedEp),
      max_points: round2(mp),
      score: round2(clampedEp),
      max_score: round2(mp),
      status,
      error_type: c.error_type || "none",
      feedback: String(c.feedback ?? ""),
    };
  });

  let finalEarned = 0;

  if (normalizedEvals.length > 0 && targetMax > 0) {
    const critMaxSum = normalizedEvals.reduce((acc, c) => acc + c.max_points, 0);
    const scaleFrom = critMaxSum > 0 ? critMaxSum : oldTotal;

    if (scaleFrom > targetMax + SCORE_EPS) {
      const k = targetMax / scaleFrom;
      for (const c of normalizedEvals) {
        const m = round2(c.max_points * k);
        const s = round2(Math.min(m, Math.max(0, c.earned_points * k)));
        c.max_points = m;
        c.max_score = m;
        c.earned_points = s;
        c.score = s;
      }
    }

    // Reconcile any 0.01 rounding overshoot on max_points so sum(max_points) <= targetMax
    let roundedMaxSum = round2(normalizedEvals.reduce((acc, c) => acc + c.max_points, 0));
    if (roundedMaxSum > targetMax) {
      let excessMax = round2(roundedMaxSum - targetMax);
      for (let i = normalizedEvals.length - 1; i >= 0 && excessMax > 0; i--) {
        const item = normalizedEvals[i]!;
        const take = Math.min(item.max_points, excessMax);
        if (take > 0) {
          item.max_points = round2(item.max_points - take);
          item.max_score = item.max_points;
          if (item.earned_points > item.max_points) {
            item.earned_points = item.max_points;
            item.score = item.earned_points;
          }
          excessMax = round2(excessMax - take);
        }
      }
    }

    // Reconcile any 0.01 rounding overshoot on earned_points so sum(earned_points) <= targetMax
    let sumEarned = round2(normalizedEvals.reduce((acc, c) => acc + c.earned_points, 0));
    if (sumEarned > targetMax) {
      let excess = round2(sumEarned - targetMax);
      for (let i = normalizedEvals.length - 1; i >= 0 && excess > 0; i--) {
        const item = normalizedEvals[i]!;
        const take = Math.min(item.earned_points, excess);
        if (take > 0) {
          item.earned_points = round2(item.earned_points - take);
          item.score = item.earned_points;
          excess = round2(excess - take);
        }
      }
      sumEarned = round2(normalizedEvals.reduce((acc, c) => acc + c.earned_points, 0));
    }

    finalEarned = round2(Math.max(0, Math.min(targetMax, sumEarned)));
  } else if (normalizedEvals.length > 0 && targetMax === 0) {
    for (const c of normalizedEvals) {
      c.max_points = 0;
      c.max_score = 0;
      c.earned_points = 0;
      c.score = 0;
    }
    finalEarned = 0;
  } else {
    let rawSuggested = Number(result.suggested_score ?? result.earned_points ?? 0) || 0;
    if (targetMax > 0 && oldTotal > targetMax + SCORE_EPS) {
      rawSuggested = rawSuggested * (targetMax / oldTotal);
    }
    if (targetMax > 0) {
      rawSuggested = Math.min(rawSuggested, targetMax);
    } else {
      rawSuggested = 0;
    }
    finalEarned = round2(Math.max(0, rawSuggested));
  }

  const badge: ConfidenceBadge =
    result.confidence_badge === "green" ||
    result.confidence_badge === "yellow" ||
    result.confidence_badge === "red"
      ? result.confidence_badge
      : result.confidence_level === "green" ||
          result.confidence_level === "yellow" ||
          result.confidence_level === "red"
        ? result.confidence_level
        : "green";

  const out: QuestionGradingResult = {
    ...result,
    question_id: String(result.question_id || "Câu 1"),
    suggested_score: finalEarned,
    earned_points: finalEarned,
    max_score: targetMax,
    total_points: targetMax,
    confidence_badge: badge,
    confidence_level: badge,
    needs_review: Boolean(result.needs_review),
    review_reasons: Array.isArray(result.review_reasons) ? result.review_reasons : [],
    teacher_summary_comment: String(result.teacher_summary_comment || ""),
    criteria_evaluations: normalizedEvals,
  };

  return out;
}
