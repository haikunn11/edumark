import type {
  AttentionItem,
  CriterionEvaluation,
  ExtractedQuestion,
  MathVerificationSummary,
  QuestionGradingResult,
  SubmissionRecord,
} from '../core/types';

const SCORE_EPS = 0.01;

function round2(n: number): number {
  if (!Number.isFinite(n)) {
    return 0;
  }
  return Math.round((n + Number.EPSILON) * 100) / 100;
}

type Token =
  | { kind: 'num'; value: number }
  | { kind: 'id'; name: string }
  | { kind: 'op'; op: '+' | '-' | '*' | '/' | '^' }
  | { kind: 'lparen' }
  | { kind: 'rparen' };

type MathAst =
  | { type: 'num'; value: number }
  | { type: 'var'; name: string }
  | { type: 'unary'; op: '+' | '-'; arg: MathAst }
  | { type: 'binary'; op: '+' | '-' | '*' | '/' | '^'; left: MathAst; right: MathAst }
  | { type: 'call'; fn: 'sqrt' | 'abs'; arg: MathAst };

function latexFracToAscii(expr: string): string {
  const fracRe = /\\frac\{([^{}]+)\}\{([^{}]+)\}/g;
  let prev = '';
  let cur = expr;
  let guard = 0;
  while (prev !== cur && guard < 8) {
    prev = cur;
    cur = cur.replace(fracRe, '(($1)/($2))');
    guard += 1;
  }
  return cur;
}

function latexSqrtToAscii(expr: string): string {
  const sqrtRe = /\\sqrt\{([^{}]+)\}/g;
  let prev = '';
  let cur = expr;
  let guard = 0;
  while (prev !== cur && guard < 8) {
    prev = cur;
    cur = cur.replace(sqrtRe, 'sqrt($1)');
    guard += 1;
  }
  return cur;
}

function normalizeMathFragment(raw: string): string {
  let s = (raw ?? '').trim();
  if (!s) {
    return '';
  }

  s = s.replace(/\$/g, '');
  s = s.replace(/\\text\{[^}]*\}/g, ' ');
  s = s.replace(/\\(?:left|right|,|;|:|!|quad|qquad)/g, '');
  s = latexFracToAscii(s);
  s = latexSqrtToAscii(s);
  s = s
    .replace(/\\cdot|\\times|×/g, '*')
    .replace(/\\div|÷/g, '/')
    .replace(/[−–—]/g, '-');

  s = s.replace(
    /^(?:ta\s+có|suy\s+ra|vậy|tương\s+đương|khi\s+đó|do\s+đó|giải|đkxđ|điều\s+kiện|kết\s+luận|cách\s*\d+|bước\s*\d+|câu\s*\d+[a-z]?|bài\s*\d+[a-z]?|[a-d]\))\s*[:.]?\s*/iu,
    ''
  );

  s = s.replace(
    /\([^)]*[àáảãạăắằẳẵặâấầẩẫậèéẻẽẹêếềểễệìíỉĩịòóỏõọôốồổỗợơớờởỡợùúủũụưứừửữựỳýỷỹỵđ][^)]*\)/giu,
    ''
  );
  s = s.replace(/\((?:thoa\s*man|tinh\s*sai|tm|loai|nhan|dkxd)[^)]*\)/gi, '');
  s = s.replace(/^[.,;:\s]+|[.,;:\s]+$/g, '');
  return s;
}

function normalizeNumericExpr(raw: string): string {
  let s = (raw ?? '').trim();
  if (!s) {
    return '';
  }

  const lastColon = s.lastIndexOf(':');
  if (lastColon >= 0) {
    const leftC = s.slice(0, lastColon);
    const rightC = s.slice(lastColon + 1);
    if (/[a-zA-Zà-ỹÀ-Ỹ]/u.test(leftC) && /\d/.test(rightC)) {
      s = rightC.trim();
    }
  }

  s = s.replace(/\$/g, '');
  s = s.replace(/\\text\{[^}]*\}/g, ' ');
  s = s.replace(/\\(?:left|right|,|;|:|!)/g, '');
  s = latexFracToAscii(s);
  s = latexSqrtToAscii(s);
  s = s
    .replace(/\\cdot|\\times|×/g, '*')
    .replace(/\\div|÷/g, '/')
    .replace(/[−–—]/g, '-');
  s = s.replace(/\^\{?\s*\\circ\s*\}?|\\circ|°/g, '');
  s = s.replace(/\((?:đồng|đ|vnd|cm|mm|dm|m|km|g|kg)\)/giu, ' ');
  s = s.replace(/(?:^|[\s\d)])(?:đồng|vnd|cm|mm|dm|km|kg|đ)(?=$|[\s.,;:)])/giu, (m) => {
    const first = m[0];
    return /\d|\)/.test(first) ? `${first} ` : ' ';
  });
  s = s.replace(/(?<!\d)(\d{1,3}(?:\.\d{3})+)(?!\d)/g, (m) => m.replace(/\./g, ''));
  s = s.replace(/(?<!\d)(\d{1,3}(?:\s+\d{3})+)(?!\d)/g, (m) => m.replace(/\s+/g, ''));
  s = s.replace(/\)\s*\.\s*(?=\d|\()/g, ')*');
  s = s.replace(/(\d+(?:\.\d+)?)\s*%/g, '($1/100)');
  s = s.replace(/^[.,;:\s]+|[.,;:\s]+$/g, '');
  return s;
}

function tokenizeMath(expr: string): Token[] | null {
  const rawTokens: Token[] = [];
  let i = 0;
  const n = expr.length;

  while (i < n) {
    const ch = expr[i];
    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }

    if ((ch >= '0' && ch <= '9') || (ch === '.' && i + 1 < n && expr[i + 1] >= '0' && expr[i + 1] <= '9')) {
      let start = i;
      let dotCount = 0;
      while (i < n && ((expr[i] >= '0' && expr[i] <= '9') || expr[i] === '.')) {
        if (expr[i] === '.') {
          dotCount += 1;
          if (dotCount > 1) {
            return null;
          }
        }
        i += 1;
      }
      const val = Number(expr.slice(start, i));
      if (!Number.isFinite(val)) {
        return null;
      }
      rawTokens.push({ kind: 'num', value: val });
      continue;
    }

    if ((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z')) {
      let start = i;
      while (i < n && ((expr[i] >= 'a' && expr[i] <= 'z') || (expr[i] >= 'A' && expr[i] <= 'Z'))) {
        i += 1;
      }
      const word = expr.slice(start, i).toLowerCase();
      if (word === 'sqrt' || word === 'abs') {
        rawTokens.push({ kind: 'id', name: word });
      } else {
        // Split implicit multi-letter product like "xy" -> "x" * "y"
        for (const letter of word) {
          rawTokens.push({ kind: 'id', name: letter });
        }
      }
      continue;
    }

    if (ch === '+' || ch === '-' || ch === '*' || ch === '/' || ch === '^') {
      rawTokens.push({ kind: 'op', op: ch });
      i += 1;
      continue;
    }

    if (ch === '(') {
      rawTokens.push({ kind: 'lparen' });
      i += 1;
      continue;
    }

    if (ch === ')') {
      rawTokens.push({ kind: 'rparen' });
      i += 1;
      continue;
    }

    return null;
  }

  if (rawTokens.length === 0) {
    return null;
  }

  // Insert implicit multiplication '*' where standard math notation omits it
  const withImplicitMul: Token[] = [];
  for (let idx = 0; idx < rawTokens.length; idx += 1) {
    const curr = rawTokens[idx];
    const prev = idx > 0 ? rawTokens[idx - 1] : null;

    if (prev) {
      const prevEndsTerm =
        prev.kind === 'num' ||
        prev.kind === 'rparen' ||
        (prev.kind === 'id' && prev.name !== 'sqrt' && prev.name !== 'abs');
      const currStartsTerm =
        curr.kind === 'lparen' || curr.kind === 'id' || curr.kind === 'num';
      const bothNums = prev.kind === 'num' && curr.kind === 'num';

      if (prevEndsTerm && currStartsTerm && !bothNums) {
        withImplicitMul.push({ kind: 'op', op: '*' });
      }
    }

    withImplicitMul.push(curr);
  }

  return withImplicitMul;
}

function parseMathAst(expr: string): { ast: MathAst; vars: Set<string> } | null {
  const tokens = tokenizeMath(expr);
  if (!tokens) {
    return null;
  }

  let pos = 0;
  const vars = new Set<string>();

  function peek(): Token | undefined {
    return tokens?.[pos];
  }

  function consume(): Token {
    const tok = tokens![pos];
    pos += 1;
    return tok;
  }

  function parseAddSub(): MathAst | null {
    let left = parseMulDiv();
    if (!left) {
      return null;
    }
    while (true) {
      const next = peek();
      if (next && next.kind === 'op' && (next.op === '+' || next.op === '-')) {
        consume();
        const right = parseMulDiv();
        if (!right) {
          return null;
        }
        left = { type: 'binary', op: next.op, left, right };
      } else {
        break;
      }
    }
    return left;
  }

  function parseMulDiv(): MathAst | null {
    let left = parseUnary();
    if (!left) {
      return null;
    }
    while (true) {
      const next = peek();
      if (next && next.kind === 'op' && (next.op === '*' || next.op === '/')) {
        consume();
        const right = parseUnary();
        if (!right) {
          return null;
        }
        left = { type: 'binary', op: next.op, left, right };
      } else {
        break;
      }
    }
    return left;
  }

  function parseUnary(): MathAst | null {
    const next = peek();
    if (next && next.kind === 'op' && (next.op === '+' || next.op === '-')) {
      consume();
      const arg = parseUnary();
      if (!arg) {
        return null;
      }
      return { type: 'unary', op: next.op, arg };
    }
    return parsePower();
  }

  function parsePower(): MathAst | null {
    const base = parsePrimary();
    if (!base) {
      return null;
    }
    const next = peek();
    if (next && next.kind === 'op' && next.op === '^') {
      consume();
      const exp = parseUnary();
      if (!exp) {
        return null;
      }
      return { type: 'binary', op: '^', left: base, right: exp };
    }
    return base;
  }

  function parsePrimary(): MathAst | null {
    const tok = peek();
    if (!tok) {
      return null;
    }

    if (tok.kind === 'num') {
      consume();
      return { type: 'num', value: tok.value };
    }

    if (tok.kind === 'id') {
      consume();
      if (tok.name === 'sqrt' || tok.name === 'abs') {
        const open = peek();
        if (!open || open.kind !== 'lparen') {
          return null;
        }
        consume();
        const inner = parseAddSub();
        if (!inner) {
          return null;
        }
        const close = peek();
        if (!close || close.kind !== 'rparen') {
          return null;
        }
        consume();
        return { type: 'call', fn: tok.name, arg: inner };
      }
      vars.add(tok.name);
      return { type: 'var', name: tok.name };
    }

    if (tok.kind === 'lparen') {
      consume();
      const inner = parseAddSub();
      if (!inner) {
        return null;
      }
      const close = peek();
      if (!close || close.kind !== 'rparen') {
        return null;
      }
      consume();
      return inner;
    }

    return null;
  }

  const ast = parseAddSub();
  if (!ast || pos !== tokens.length) {
    return null;
  }
  return { ast, vars };
}

function evalAst(ast: MathAst, env: Record<string, number>): number {
  switch (ast.type) {
    case 'num':
      return ast.value;
    case 'var':
      return env[ast.name] ?? NaN;
    case 'unary': {
      const v = evalAst(ast.arg, env);
      return ast.op === '-' ? -v : v;
    }
    case 'call': {
      const v = evalAst(ast.arg, env);
      if (!Number.isFinite(v)) {
        return NaN;
      }
      if (ast.fn === 'sqrt') {
        if (v < -1e-12) {
          return NaN;
        }
        return Math.sqrt(Math.max(0, v));
      }
      return Math.abs(v);
    }
    case 'binary': {
      const l = evalAst(ast.left, env);
      const r = evalAst(ast.right, env);
      if (!Number.isFinite(l) || !Number.isFinite(r)) {
        return NaN;
      }
      switch (ast.op) {
        case '+':
          return l + r;
        case '-':
          return l - r;
        case '*':
          return l * r;
        case '/':
          if (Math.abs(r) < 1e-11) {
            return NaN;
          }
          return l / r;
        case '^': {
          const p = Math.pow(l, r);
          return Number.isFinite(p) ? p : NaN;
        }
      }
    }
  }
}

interface ParsedEquation {
  rawChunk: string;
  lhs: MathAst;
  rhs: MathAst;
  vars: Set<string>;
}

function parseSingleEquation(chunk: string): ParsedEquation | null {
  const cleaned = normalizeMathFragment(chunk);
  if (!cleaned || !cleaned.includes('=')) {
    return null;
  }
  if (
    cleaned.includes('!=') ||
    cleaned.includes('\\neq') ||
    cleaned.includes('≠') ||
    cleaned.includes('<=') ||
    cleaned.includes('>=') ||
    cleaned.includes('\\le') ||
    cleaned.includes('\\ge') ||
    cleaned.includes('<') ||
    cleaned.includes('>') ||
    cleaned.includes('{') ||
    cleaned.includes('}')
  ) {
    return null;
  }

  const parts = cleaned.split('=');
  if (parts.length !== 2) {
    return null;
  }
  const lhsStr = parts[0].trim();
  const rhsStr = parts[1].trim();
  if (!lhsStr || !rhsStr) {
    return null;
  }

  const allowedRe = /^[0-9a-zA-Z\s+\-*/^().]+$/;
  if (!allowedRe.test(lhsStr) || !allowedRe.test(rhsStr)) {
    return null;
  }

  const lhsParsed = parseMathAst(lhsStr);
  const rhsParsed = parseMathAst(rhsStr);
  if (!lhsParsed || !rhsParsed) {
    return null;
  }

  const vars = new Set<string>([...lhsParsed.vars, ...rhsParsed.vars]);
  if (vars.size === 0 || vars.size > 2) {
    return null;
  }

  return {
    rawChunk: chunk.trim(),
    lhs: lhsParsed.ast,
    rhs: rhsParsed.ast,
    vars,
  };
}

function extractEquationsFromLine(text: string): ParsedEquation[] {
  const chunks = text.split(/\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒/);
  const parsed: ParsedEquation[] = [];
  for (const chunk of chunks) {
    const eq = parseSingleEquation(chunk);
    if (eq) {
      parsed.push(eq);
    }
  }
  return parsed;
}

function evalEqDiff(eq: ParsedEquation, varName: string, x: number): number {
  const env = { [varName]: x };
  const l = evalAst(eq.lhs, env);
  const r = evalAst(eq.rhs, env);
  if (!Number.isFinite(l) || !Number.isFinite(r)) {
    return NaN;
  }
  return l - r;
}

function refineRootBisect(
  fn: (x: number) => number,
  aInit: number,
  bInit: number
): number | null {
  let a = aInit;
  let b = bInit;
  let fa = fn(a);
  let fb = fn(b);
  if (!Number.isFinite(fa) || !Number.isFinite(fb)) {
    return null;
  }
  if (Math.abs(fa) <= 1e-9) {
    return a;
  }
  if (Math.abs(fb) <= 1e-9) {
    return b;
  }
  if (fa * fb > 0) {
    return null;
  }

  for (let iter = 0; iter < 56; iter += 1) {
    const mid = 0.5 * (a + b);
    const fm = fn(mid);
    if (!Number.isFinite(fm)) {
      return null;
    }
    if (Math.abs(fm) <= 1e-11 || Math.abs(b - a) <= 1e-11) {
      return Math.abs(fm) <= 1e-4 ? mid : null;
    }
    if (fa * fm <= 0) {
      b = mid;
      fb = fm;
    } else {
      a = mid;
      fa = fm;
    }
  }

  const mid = 0.5 * (a + b);
  const fm = fn(mid);
  // Reject vertical asymptotes (e.g. 1/(x - 2) jumping from -Inf to +Inf)
  if (!Number.isFinite(fm) || Math.abs(fm) > 1e-3) {
    return null;
  }
  return mid;
}

function refineLocalMinRoot(
  fn: (x: number) => number,
  leftInit: number,
  rightInit: number
): number | null {
  let a = leftInit;
  let b = rightInit;
  const invPhi = (Math.sqrt(5) - 1) / 2;

  for (let iter = 0; iter < 48; iter += 1) {
    const c = b - (b - a) * invPhi;
    const d = a + (b - a) * invPhi;
    const fc = Math.abs(fn(c));
    const fd = Math.abs(fn(d));
    if (!Number.isFinite(fc) || !Number.isFinite(fd)) {
      return null;
    }
    if (fc < fd) {
      b = d;
    } else {
      a = c;
    }
  }

  const mid = 0.5 * (a + b);
  const fm = fn(mid);
  if (Number.isFinite(fm) && Math.abs(fm) <= 1e-6) {
    return mid;
  }
  return null;
}

function solveUnivariateRoots(eq: ParsedEquation, varName: string): number[] | null {
  const fn = (x: number) => evalEqDiff(eq, varName, x);

  // Quick check that equation is not identically 0 = 0 everywhere or completely undefined
  const probePoints = [-11.3, -4.7, -1.9, -0.6, 0.4, 1.7, 3.8, 7.9, 13.1];
  let finiteCount = 0;
  let allZero = true;
  for (const p of probePoints) {
    const v = fn(p);
    if (Number.isFinite(v)) {
      finiteCount += 1;
      if (Math.abs(v) > 1e-8) {
        allZero = false;
      }
    }
  }
  if (finiteCount === 0) {
    return null;
  }
  if (allZero && finiteCount >= 5) {
    // Identity like 2(x+1) = 2x + 2
    return [Number.POSITIVE_INFINITY];
  }

  const candidates: number[] = [];
  const pushRoot = (r: number | null) => {
    if (r === null || !Number.isFinite(r)) {
      return;
    }
    const snapped = Math.abs(r - Math.round(r)) < 1e-6 ? Math.round(r) : Math.round(r * 1e6) / 1e6;
    if (!candidates.some((existing) => Math.abs(existing - snapped) <= 1e-3)) {
      candidates.push(snapped);
    }
  };

  // Build sorted sample grid: fine in [-40, 40], medium in [-300, 300], coarse in [-2000, 2000]
  const grid: number[] = [];
  for (let x = -2000; x < -300; x += 25) {
    grid.push(x);
  }
  for (let x = -300; x < -40; x += 1) {
    grid.push(x);
  }
  for (let k = -800; k <= 800; k += 1) {
    grid.push(k * 0.05);
  }
  for (let x = 41; x <= 300; x += 1) {
    grid.push(x);
  }
  for (let x = 325; x <= 2000; x += 25) {
    grid.push(x);
  }

  const vals = grid.map((x) => fn(x));

  for (let i = 0; i < grid.length; i += 1) {
    const y = vals[i];
    if (!Number.isFinite(y)) {
      continue;
    }
    if (Math.abs(y) <= 1e-8) {
      // Verify it's not an artifact of floating underflow
      pushRoot(grid[i]);
      continue;
    }
    if (i + 1 < grid.length && Number.isFinite(vals[i + 1]) && y * vals[i + 1] < 0) {
      pushRoot(refineRootBisect(fn, grid[i], grid[i + 1]));
    }
    // Check even-multiplicity tangent root (e.g. (x - 3)^2 = 0)
    if (
      i > 0 &&
      i + 1 < grid.length &&
      Number.isFinite(vals[i - 1]) &&
      Number.isFinite(vals[i + 1])
    ) {
      const aPrev = Math.abs(vals[i - 1]);
      const aCurr = Math.abs(y);
      const aNext = Math.abs(vals[i + 1]);
      if (aCurr <= aPrev && aCurr <= aNext && aCurr < 0.25) {
        pushRoot(refineLocalMinRoot(fn, grid[i - 1], grid[i + 1]));
      }
    }
  }

  candidates.sort((a, b) => a - b);
  return candidates;
}

function areEquationsProportionallyEquivalent(
  eq1: ParsedEquation,
  eq2: ParsedEquation,
  varName: string
): boolean {
  const samples = [-5.3, -2.7, -1.3, -0.4, 0.7, 1.9, 3.1, 6.3];
  let ratioRef: number | null = null;
  let validPairs = 0;

  for (const x of samples) {
    const v1 = evalEqDiff(eq1, varName, x);
    const v2 = evalEqDiff(eq2, varName, x);
    if (!Number.isFinite(v1) || !Number.isFinite(v2)) {
      continue;
    }
    if (Math.abs(v1) < 1e-9 && Math.abs(v2) < 1e-9) {
      validPairs += 1;
      continue;
    }
    if (Math.abs(v2) < 1e-9 || Math.abs(v1) < 1e-9) {
      return false;
    }
    const ratio = v1 / v2;
    if (ratioRef === null) {
      ratioRef = ratio;
      validPairs += 1;
    } else if (Math.abs(ratio - ratioRef) <= 1e-3 * Math.max(1, Math.abs(ratioRef))) {
      validPairs += 1;
    } else {
      return false;
    }
  }

  return validPairs >= 4;
}

function formatRootSet(roots: number[]): string {
  if (roots.length === 0) {
    return '∅';
  }
  if (roots.length === 1 && roots[0] === Number.POSITIVE_INFINITY) {
    return 'ℝ';
  }
  return roots
    .map((r) => (Math.abs(r - Math.round(r)) < 1e-5 ? String(Math.round(r)) : String(round2(r))))
    .join(', ');
}

function checkArithmeticLine(
  text: string
): Array<{ desc: string; ok: boolean; issueMsg: string }> {
  const results: Array<{ desc: string; ok: boolean; issueMsg: string }> = [];
  const pureNumRe = /^[0-9a-z\s+\-*/^().]+$/i;
  const chunks = (text ?? '').split(/\\Leftrightarrow|\\Rightarrow|<=>|=>|⇔|⇒/);

  for (const chunk of chunks) {
    if (!chunk.includes('=')) {
      continue;
    }
    if (
      chunk.includes('!=') ||
      chunk.includes('\\neq') ||
      chunk.includes('≠') ||
      chunk.includes('<=') ||
      chunk.includes('>=') ||
      chunk.includes('{') ||
      chunk.includes('}') ||
      /s\s*=\s*\{/i.test(chunk)
    ) {
      continue;
    }

    const segs = chunk.split('=');
    const normSegs: Array<{ raw: string; val: number; hasOp: boolean }> = [];

    for (const seg of segs) {
      const ns = normalizeNumericExpr(seg);
      if (!ns || !pureNumRe.test(ns) || !/\d/.test(ns)) {
        continue;
      }
      const parsed = parseMathAst(ns);
      if (!parsed || parsed.vars.size > 0) {
        continue;
      }
      const val = evalAst(parsed.ast, {});
      if (!Number.isFinite(val)) {
        continue;
      }
      const hasOp = /[+\-*/^]/.test(ns.replace(/^\s*[+-]/, '')) || ns.includes('sqrt');
      normSegs.push({ raw: seg.trim(), val, hasOp });
    }

    for (let i = 0; i + 1 < normSegs.length; i += 1) {
      const a = normSegs[i];
      const b = normSegs[i + 1];
      if (!a.hasOp && !b.hasOp && Math.abs(a.val - b.val) <= 1e-9) {
        continue;
      }
      if (Math.abs(a.val - b.val) <= 1e-4) {
        results.push({ desc: `${a.raw} = ${b.raw}`, ok: true, issueMsg: '' });
      } else {
        const expFmt =
          Math.abs(a.val - Math.round(a.val)) < 1e-6
            ? String(Math.round(a.val))
            : String(Math.round(a.val * 10000) / 10000);
        const gotFmt =
          Math.abs(b.val - Math.round(b.val)) < 1e-6
            ? String(Math.round(b.val))
            : String(Math.round(b.val * 10000) / 10000);
        results.push({
          desc: `${a.raw} = ${b.raw}`,
          ok: false,
          issueMsg: `Tính toán sai ('${a.raw} = ${b.raw}'): giá trị đúng là ${expFmt}, nhưng bài viết ra ${gotFmt}.`,
        });
      }
    }
  }

  return results;
}

export function verifyQuestionMath(q: ExtractedQuestion): MathVerificationSummary {
  const lines = Array.isArray(q?.lines) ? q.lines : [];
  const activeLines = lines.filter(
    (line) => !line.is_strikethrough && line.line_type !== 'scratch'
  );

  const steps: Array<{ lineNo: number; eq: ParsedEquation }> = [];
  const arithChecks: Array<{ lineNo: number; desc: string; ok: boolean; issueMsg: string }> = [];

  for (let idx = 0; idx < activeLines.length; idx += 1) {
    const line = activeLines[idx];
    const candidate = (line.latex || line.raw_text || '').trim();
    if (!candidate) {
      continue;
    }
    const lineNo = line.line_no || idx + 1;
    const eqHits = extractEquationsFromLine(candidate);
    if (eqHits.length > 0) {
      for (const eq of eqHits) {
        steps.push({ lineNo, eq });
      }
    } else {
      for (const ar of checkArithmeticLine(candidate)) {
        arithChecks.push({ lineNo, ...ar });
      }
    }
  }

  if (steps.length === 0 && arithChecks.length === 0) {
    return {
      equations_checked: 0,
      valid_transitions: 0,
      invalid_transitions: 0,
      issues: [],
      summary: 'Chưa trích xuất được phương trình đại số hoặc phép tính để kiểm chứng tự động.',
    };
  }

  let validTransitions = 0;
  let invalidTransitions = 0;
  const issues: string[] = [];

  let prevRoots: number[] | null = null;
  let prevVar: string | null = null;
  let prevLineNo: number | null = null;
  let prevEq: ParsedEquation | null = null;

  for (const step of steps) {
    if (step.eq.vars.size !== 1) {
      continue;
    }
    const varName = Array.from(step.eq.vars)[0];
    const roots = solveUnivariateRoots(step.eq, varName);
    if (roots === null) {
      continue;
    }

    if (prevRoots !== null && prevVar === varName && prevEq !== null) {
      let isEquivalent = false;

      if (roots.length > 0 && prevRoots.length > 0) {
        if (
          roots[0] === Number.POSITIVE_INFINITY &&
          prevRoots[0] === Number.POSITIVE_INFINITY
        ) {
          isEquivalent = true;
        } else if (
          roots[0] !== Number.POSITIVE_INFINITY &&
          prevRoots[0] !== Number.POSITIVE_INFINITY
        ) {
          // Allow equal solution set or valid subset narrowing (e.g. applying domain condition)
          isEquivalent = roots.every((r) =>
            prevRoots!.some((pr) => Math.abs(r - pr) <= 1.5e-3)
          );
        }
      } else if (roots.length === 0 && prevRoots.length === 0) {
        isEquivalent = areEquationsProportionallyEquivalent(prevEq, step.eq, varName);
      }

      if (isEquivalent) {
        validTransitions += 1;
      } else {
        invalidTransitions += 1;
        const prevStr = formatRootSet(prevRoots);
        const currStr = formatRootSet(roots);
        issues.push(
          `Dòng ${step.lineNo} ('${step.eq.rawChunk}'): Tập nghiệm đổi từ {${prevStr}} (dòng ${prevLineNo}) sang {${currStr}} — nghi ngờ sai biến đổi/tính toán.`
        );
      }
    }

    prevRoots = roots;
    prevVar = varName;
    prevLineNo = step.lineNo;
    prevEq = step.eq;
  }

  for (const ar of arithChecks) {
    if (ar.ok) {
      validTransitions += 1;
    } else {
      invalidTransitions += 1;
      issues.push(`Dòng ${ar.lineNo}: ${ar.issueMsg}`);
    }
  }

  const totalChecked = steps.length + arithChecks.length;
  let summary: string;
  if (invalidTransitions > 0) {
    summary = `Kiểm tra ${totalChecked} biểu thức: phát hiện ${invalidTransitions} bước biến đổi/tính toán sai. ${issues
      .slice(0, 2)
      .join(' ')}`;
  } else if (validTransitions > 0) {
    summary = `Xác nhận ${validTransitions}/${validTransitions} bước biến đổi & tính toán chính xác.`;
  } else {
    summary = `Đã đọc ${totalChecked} phương trình toán học hợp lệ.`;
  }

  return {
    equations_checked: totalChecked,
    valid_transitions: validTransitions,
    invalid_transitions: invalidTransitions,
    issues,
    summary,
  };
}

export function verifyQuestionsMathAggregate(
  questions: ExtractedQuestion[]
): MathVerificationSummary {
  if (!Array.isArray(questions) || questions.length === 0) {
    return {
      equations_checked: 0,
      valid_transitions: 0,
      invalid_transitions: 0,
      issues: [],
      summary: 'Chưa có câu hỏi nào để kiểm chứng toán học.',
    };
  }

  let equationsChecked = 0;
  let validTransitions = 0;
  let invalidTransitions = 0;
  const issues: string[] = [];

  for (const q of questions) {
    const sub = verifyQuestionMath(q);
    equationsChecked += sub.equations_checked;
    validTransitions += sub.valid_transitions;
    invalidTransitions += sub.invalid_transitions;
    for (const iss of sub.issues) {
      issues.push(`[${q.question_id}] ${iss}`);
    }
  }

  let summary: string;
  if (equationsChecked === 0) {
    summary = 'Chưa trích xuất được phương trình đại số hoặc phép tính để kiểm chứng tự động.';
  } else if (invalidTransitions > 0) {
    summary = `Kiểm tra ${equationsChecked} biểu thức: phát hiện ${invalidTransitions} bước biến đổi/tính toán sai. ${issues
      .slice(0, 2)
      .join(' ')}`;
  } else if (validTransitions > 0) {
    summary = `Xác nhận ${validTransitions}/${validTransitions} bước biến đổi & tính toán chính xác.`;
  } else {
    summary = `Đã đọc ${equationsChecked} phương trình toán học hợp lệ.`;
  }

  return {
    equations_checked: equationsChecked,
    valid_transitions: validTransitions,
    invalid_transitions: invalidTransitions,
    issues,
    summary,
  };
}

function normalizeCriterionStatus(
  earned: number,
  maxPoints: number
): CriterionEvaluation['status'] {
  if (maxPoints <= 0) {
    return earned > 0 ? 'passed' : 'failed';
  }
  if (earned >= maxPoints - SCORE_EPS) {
    return 'passed';
  }
  if (earned <= SCORE_EPS) {
    return 'failed';
  }
  return 'partial';
}

export function fitResultToMax(
  res: QuestionGradingResult,
  maxScore: number
): QuestionGradingResult {
  const oldTotal = Number.isFinite(res.max_score) && res.max_score > 0 ? res.max_score : 0;
  const target = round2(
    Math.max(0, Number.isFinite(maxScore) ? maxScore : oldTotal)
  );

  const rawEvals = Array.isArray(res.criteria_evaluations) ? res.criteria_evaluations : [];
  const evals: CriterionEvaluation[] = rawEvals.map((e, idx) => {
    const cMax = Number.isFinite(e.max_points) && e.max_points > 0 ? e.max_points : 0;
    const rawEarned = Number.isFinite(e.earned_points) ? Math.max(0, e.earned_points) : 0;
    const clampedEarned = cMax > 0 ? Math.min(cMax, rawEarned) : rawEarned;
    return {
      criterion_id: e.criterion_id || `C${idx + 1}`,
      name: e.name || `Tiêu chí ${idx + 1}`,
      max_points: round2(cMax),
      earned_points: round2(clampedEarned),
      status: e.status || normalizeCriterionStatus(clampedEarned, cMax),
      feedback: e.feedback ?? '',
    };
  });

  let earnedTotal = 0;

  if (evals.length > 0) {
    if (target === 0) {
      for (const e of evals) {
        e.max_points = 0;
        e.earned_points = 0;
        e.status = 'failed';
      }
      earnedTotal = 0;
    } else {
      const critMaxSum = evals.reduce((acc, e) => acc + e.max_points, 0);
      const scaleFrom = critMaxSum > 0 ? critMaxSum : oldTotal;

      if (scaleFrom > target + SCORE_EPS) {
        const k = target / scaleFrom;
        for (const e of evals) {
          const m = round2(e.max_points * k);
          const s = round2(Math.min(m, Math.max(0, e.earned_points * k)));
          e.max_points = m;
          e.earned_points = s;
        }
      }

      // Ensure sum(earned_points) never exceeds target due to rounding or malformed criteria
      let sumEarned = round2(evals.reduce((acc, e) => acc + e.earned_points, 0));
      if (sumEarned > target) {
        let excess = round2(sumEarned - target);
        for (let i = evals.length - 1; i >= 0 && excess > 0; i -= 1) {
          const deduct = Math.min(evals[i].earned_points, excess);
          evals[i].earned_points = round2(evals[i].earned_points - deduct);
          excess = round2(excess - deduct);
        }
        sumEarned = round2(evals.reduce((acc, e) => acc + e.earned_points, 0));
      }

      for (const e of evals) {
        e.status = normalizeCriterionStatus(e.earned_points, e.max_points);
      }

      earnedTotal = round2(Math.max(0, Math.min(target, sumEarned)));
    }
  } else {
    let rawScore = Number.isFinite(res.suggested_score) ? res.suggested_score : 0;
    if (target > 0 && oldTotal > target + SCORE_EPS) {
      rawScore *= target / oldTotal;
    }
    earnedTotal = round2(Math.max(0, Math.min(target, rawScore)));
  }

  return {
    ...res,
    max_score: target,
    suggested_score: earnedTotal,
    review_reasons: Array.isArray(res.review_reasons) ? [...res.review_reasons] : [],
    criteria_evaluations: evals,
  };
}

export function computeAttention(
  sub: Pick<
    SubmissionRecord,
    'ai_total_score' | 'final_score' | 'total_points' | 'question_results'
  >
): AttentionItem[] {
  const errors: AttentionItem[] = [];
  const warnings: AttentionItem[] = [];

  const totalPoints = Number.isFinite(sub.total_points) ? sub.total_points : 0;
  const effectiveTotal = Number.isFinite(sub.final_score)
    ? sub.final_score
    : Number.isFinite(sub.ai_total_score)
      ? sub.ai_total_score
      : 0;

  if (totalPoints > 0 && effectiveTotal > totalPoints + SCORE_EPS) {
    errors.push({
      level: 'error',
      qid: null,
      title: 'Tổng điểm vượt barem',
      detail: `Tổng điểm hiện tại (${round2(effectiveTotal)} đ) vượt thang điểm tối đa (${round2(totalPoints)} đ).`,
    });
  }

  const questionResults = Array.isArray(sub.question_results) ? sub.question_results : [];

  for (const q of questionResults) {
    const qMax = Number.isFinite(q.max_score) ? q.max_score : 0;
    const qScore = Number.isFinite(q.suggested_score) ? q.suggested_score : 0;

    if (qScore > qMax + SCORE_EPS || qScore < -SCORE_EPS) {
      errors.push({
        level: 'error',
        qid: q.question_id,
        title: `${q.question_id} vượt điểm tối đa`,
        detail: `Điểm câu (${round2(qScore)} đ) nằm ngoài khoảng hợp lệ [0, ${round2(qMax)} đ].`,
      });
    }

    if (Array.isArray(q.criteria_evaluations) && q.criteria_evaluations.length > 0) {
      const critSum = round2(
        q.criteria_evaluations.reduce(
          (acc, c) => acc + (Number.isFinite(c.earned_points) ? c.earned_points : 0),
          0
        )
      );
      if (Math.abs(qScore - critSum) > SCORE_EPS) {
        warnings.push({
          level: 'warn',
          qid: q.question_id,
          title: `${q.question_id}: tiêu chí ${critSum} đ nhưng câu ghi ${round2(qScore)} đ`,
          detail: `Tổng điểm các tiêu chí (${critSum} đ) chưa khớp với điểm câu (${round2(qScore)} đ).`,
        });
      }
    }

    if (q.needs_review === true || q.confidence_badge === 'red') {
      const reason =
        (Array.isArray(q.review_reasons) && q.review_reasons[0]) ||
        q.teacher_summary_comment ||
        'AI đánh dấu độ tự tin thấp, cần thầy cô đối soát lại.';
      warnings.push({
        level: 'warn',
        qid: q.question_id,
        title: `${q.question_id} cần thầy cô xem`,
        detail: reason,
      });
    }
  }

  return [...errors, ...warnings];
}
