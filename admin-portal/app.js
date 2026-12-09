/* EduMark AI — Standalone Admin Portal (Zero-Build, Zero-CDN, DOM-Only Safe Rendering) */
(function () {
  'use strict';

  const SESSION_TOKEN_KEY = 'edumark_admin_portal_token';
  const THEME_PREF_KEY = 'edumark_admin_theme';
  const TEACHER_ORIGIN_PREF_KEY = 'edumark_admin_teacher_origin';
  const FALLBACK_TEACHER_ORIGIN = 'http://127.0.0.1:8008';
  const MAX_APK_BYTES = 150 * 1024 * 1024;

  const MODULE_META = {
    overview: {
      title: 'Tổng quan & Bảo mật PostgreSQL',
      subtitle: 'Giám sát cơ sở dữ liệu, mã hóa tại chỗ, AI Server và hoạt động truy cập',
    },
    security: {
      title: 'Chính sách & Tường lửa IP',
      subtitle: 'Cấu hình kiểm soát IP/CIDR, giới hạn thiết bị và chế độ duyệt truy cập',
    },
    keys: {
      title: 'Access Keys Giáo viên',
      subtitle: 'Cấp mã truy cập và tạo liên kết mời giáo viên 1-chạm (/app & /install)',
    },
    devices: {
      title: 'Quản lý Thiết bị (Devices)',
      subtitle: 'Phê duyệt, khóa, thu hồi thiết bị giáo viên đã đăng ký',
    },
    audit: {
      title: 'Nhật ký Truy cập (Audit Logs)',
      subtitle: 'Theo dõi các yêu cầu được phép, bị chặn và giới hạn tần suất',
    },
    data: {
      title: 'Dữ liệu, APK & AI Server',
      subtitle: 'Quản trị bài nộp, đề thi, sổ điểm, gói EduMarkAI.apk và tài khoản AI mã hóa',
    },
  };

  const state = {
    authenticated: false,
    localDevMode: false,
    activeModule: 'overview',
    activeSubtab: 'submissions',
    callerIp: '',
    overview: null,
    keyStatus: null,
    ipRules: [],
    accessKeys: [],
    devices: [],
    auditLogs: [],
    submissions: [],
    selectedSubmissionIds: new Set(),
    exams: [],
    gradebooks: [],
    installInfo: null,
    providerCatalog: [],
    providerAccounts: [],
    providerLogs: [],
    cooldownUntil: 0,
    cooldownTimer: null,
  };

  /* --------------------------------------------------------------------------
   * Safe DOM Helpers (Pure createElement + textContent, zero raw HTML parsing)
   * -------------------------------------------------------------------------- */
  function $(id) {
    return document.getElementById(id);
  }

  function clearNode(node) {
    if (!node) return;
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        if (val === null || val === undefined || val === false) continue;
        if (key === 'className') {
          node.className = String(val);
        } else if (key === 'text') {
          node.textContent = String(val);
        } else if (key === 'dataset' && typeof val === 'object') {
          for (const [dk, dv] of Object.entries(val)) {
            node.dataset[dk] = String(dv);
          }
        } else if (key === 'on' && typeof val === 'object') {
          for (const [ev, handler] of Object.entries(val)) {
            if (typeof handler === 'function') {
              node.addEventListener(ev, handler);
            }
          }
        } else if (key === 'checked' || key === 'disabled' || key === 'selected' || key === 'required') {
          node[key] = Boolean(val);
        } else if (key === 'value') {
          node.value = String(val);
        } else {
          node.setAttribute(key, String(val));
        }
      }
    }
    if (children !== undefined && children !== null) {
      const list = Array.isArray(children) ? children : [children];
      for (const child of list) {
        if (child === null || child === undefined || child === false) continue;
        if (child instanceof Node) {
          node.appendChild(child);
        } else {
          node.appendChild(document.createTextNode(String(child)));
        }
      }
    }
    return node;
  }

  function makeBadge(text, variant) {
    return el('span', { className: 'badge badge-' + (variant || 'neutral'), text: text });
  }

  function makeButton(label, variant, onClick, extra) {
    const attrs = Object.assign(
      {
        type: 'button',
        className: 'btn ' + (variant || 'btn-secondary btn-xs'),
        text: label,
        on: { click: onClick },
      },
      extra || {}
    );
    return el('button', attrs);
  }

  function renderEmptyRow(tbody, colspan, text) {
    clearNode(tbody);
    tbody.appendChild(
      el('tr', null, el('td', { colSpan: colspan, className: 'empty-cell', text: text }))
    );
  }

  function showToast(message, type) {
    const root = $('toast-root');
    if (!root) return;
    const item = el('div', {
      className: 'toast toast-' + (type || 'info'),
      text: String(message || ''),
    });
    root.appendChild(item);
    window.setTimeout(function () {
      if (item.parentNode === root) {
        root.removeChild(item);
      }
    }, 3800);
  }

  function formatDateTime(isoStr) {
    if (!isoStr) return '—';
    try {
      const d = new Date(isoStr);
      if (Number.isNaN(d.getTime())) return String(isoStr);
      return d.toLocaleString('vi-VN', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
      });
    } catch (_err) {
      return String(isoStr);
    }
  }

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (!Number.isFinite(n) || n <= 0) return '0 B';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / (1024 * 1024)).toFixed(2) + ' MB';
  }

  async function copyText(text, successMsg) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = el('textarea', { value: text });
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      showToast(successMsg || 'Đã sao chép vào bộ nhớ tạm.', 'success');
    } catch (_err) {
      showToast('Không thể tự động sao chép. Vui lòng chọn thủ công.', 'warning');
    }
  }

  /* --------------------------------------------------------------------------
   * Theme (Non-secret UI Preference)
   * -------------------------------------------------------------------------- */
  function applyTheme(theme) {
    const resolved = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', resolved);
    try {
      localStorage.setItem(THEME_PREF_KEY, resolved);
    } catch (_err) {}
    const label = resolved === 'dark' ? 'Chế độ Sáng' : 'Chế độ Tối';
    const b1 = $('theme-toggle-btn');
    const b2 = $('login-theme-btn');
    if (b1) b1.textContent = label;
    if (b2) b2.textContent = label;
  }

  function initTheme() {
    let saved = '';
    try {
      saved = localStorage.getItem(THEME_PREF_KEY) || '';
    } catch (_err) {}
    if (!saved && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
      saved = 'dark';
    }
    applyTheme(saved || 'light');
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute('data-theme');
    applyTheme(cur === 'dark' ? 'light' : 'dark');
  }

  /* --------------------------------------------------------------------------
   * Session Token Storage (STRICTLY sessionStorage ONLY)
   * -------------------------------------------------------------------------- */
  function getSessionToken() {
    try {
      return (sessionStorage.getItem(SESSION_TOKEN_KEY) || '').trim();
    } catch (_err) {
      return '';
    }
  }

  function setSessionToken(token) {
    try {
      const clean = String(token || '').trim();
      if (clean) {
        sessionStorage.setItem(SESSION_TOKEN_KEY, clean);
      } else {
        sessionStorage.removeItem(SESSION_TOKEN_KEY);
      }
    } catch (_err) {}
  }

  function clearSessionToken() {
    try {
      sessionStorage.removeItem(SESSION_TOKEN_KEY);
    } catch (_err) {}
  }

  /* --------------------------------------------------------------------------
   * Teacher Origin Helpers (Never defaults to Admin Portal origin!)
   * -------------------------------------------------------------------------- */
  function normalizeHttpOrigin(rawUrl) {
    const raw = String(rawUrl || '').trim();
    if (!raw) return '';
    try {
      const parsed = new URL(raw);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
      return parsed.origin;
    } catch (_err) {
      return '';
    }
  }

  function getSavedTeacherOrigin() {
    try {
      const saved = normalizeHttpOrigin(localStorage.getItem(TEACHER_ORIGIN_PREF_KEY) || '');
      if (saved && saved !== window.location.origin) {
        return saved;
      }
    } catch (_err) {}
    return '';
  }

  function saveTeacherOrigin(origin) {
    const clean = normalizeHttpOrigin(origin);
    if (!clean) return '';
    try {
      localStorage.setItem(TEACHER_ORIGIN_PREF_KEY, clean);
    } catch (_err) {}
    const input = $('teacher-origin-input');
    if (input) input.value = clean;
    return clean;
  }

  function resolveTeacherOrigin(installInfo) {
    const saved = getSavedTeacherOrigin();
    if (saved) return saved;
    if (installInfo) {
      const candidate =
        normalizeHttpOrigin(installInfo.app_url) ||
        normalizeHttpOrigin(installInfo.install_url);
      if (candidate && candidate !== window.location.origin) {
        return candidate;
      }
    }
    return FALLBACK_TEACHER_ORIGIN;
  }

  function buildTeacherInviteUrl(code, pathSuffix) {
    const inputVal = normalizeHttpOrigin(($('teacher-origin-input') || {}).value || '');
    const origin = inputVal || resolveTeacherOrigin(state.installInfo);
    return origin.replace(/\/+$/, '') + pathSuffix + '?akey=' + encodeURIComponent(String(code || ''));
  }

  /* --------------------------------------------------------------------------
   * Rate Limit Cooldown (429) & Auth Lockout Handling (403)
   * -------------------------------------------------------------------------- */
  function startRateLimitCooldown(seconds, customMessage) {
    const waitSec = Math.max(5, Number(seconds || 60));
    state.cooldownUntil = Date.now() + waitSec * 1000;
    const banner = $('rate-limit-banner');
    const textNode = $('rate-limit-text');
    const loginBtn = $('login-submit-btn');

    function tick() {
      const remain = Math.ceil((state.cooldownUntil - Date.now()) / 1000);
      if (remain <= 0) {
        if (state.cooldownTimer) {
          window.clearInterval(state.cooldownTimer);
          state.cooldownTimer = null;
        }
        if (banner) banner.classList.add('hidden');
        if (loginBtn) loginBtn.disabled = false;
        return;
      }
      if (banner) banner.classList.remove('hidden');
      if (textNode) {
        textNode.textContent =
          (customMessage || 'Quá nhiều lần xác thực thất bại (429).') +
          ' Vui lòng chờ ' +
          remain +
          ' giây trước khi thử lại.';
      }
      if (loginBtn) loginBtn.disabled = true;
    }

    if (state.cooldownTimer) {
      window.clearInterval(state.cooldownTimer);
    }
    tick();
    state.cooldownTimer = window.setInterval(tick, 1000);
  }

  function setLoginStatus(message, variant) {
    const box = $('login-status-box');
    if (!box) return;
    if (!message) {
      box.classList.add('hidden');
      box.textContent = '';
      return;
    }
    box.className = 'alert-box alert-' + (variant || 'info');
    box.textContent = message;
    box.classList.remove('hidden');
  }

  function clearAuthenticatedDom() {
    const ids = [
      'overview-security-cards',
      'overview-kpi-grid',
      'overview-policy-summary',
      'overview-ai-summary',
      'overview-recent-logs-tbody',
      'ip-rules-tbody',
      'access-keys-tbody',
      'devices-tbody',
      'audit-logs-tbody',
      'submissions-tbody',
      'exams-tbody',
      'gradebooks-tbody',
      'apk-status-box',
      'ai-active-status',
      'ai-accounts-tbody',
      'ai-logs-tbody',
    ];
    for (const id of ids) {
      clearNode($(id));
    }
    const callerEl = $('sidebar-caller-ip');
    if (callerEl) callerEl.textContent = '—';
  }

  function lockToLoginGate(message, variant) {
    clearSessionToken();
    state.authenticated = false;
    state.localDevMode = false;
    state.overview = null;
    state.keyStatus = null;
    state.ipRules = [];
    state.accessKeys = [];
    state.devices = [];
    state.auditLogs = [];
    state.submissions = [];
    state.selectedSubmissionIds.clear();
    state.exams = [];
    state.gradebooks = [];
    state.installInfo = null;
    state.providerAccounts = [];
    state.providerLogs = [];
    clearAuthenticatedDom();
    closeModal();
    closeMobileSidebar();

    const appShell = $('app-shell');
    const loginView = $('login-view');
    const localBanner = $('local-dev-banner');
    if (appShell) appShell.classList.add('hidden');
    if (localBanner) localBanner.classList.add('hidden');
    if (loginView) loginView.classList.remove('hidden');
    setLoginStatus(message || '', variant || 'info');
  }

  /* --------------------------------------------------------------------------
   * Centralized API Client (Always attaches X-Admin-Token on EVERY /api/v1/*)
   * -------------------------------------------------------------------------- */
  function extractErrorInfo(payload, status) {
    let errorCode = '';
    let message = 'Yêu cầu thất bại (HTTP ' + status + ').';
    if (payload && typeof payload === 'object') {
      const detail = payload.detail !== undefined ? payload.detail : payload;
      if (typeof detail === 'string' && detail.trim()) {
        message = detail.trim();
      } else if (detail && typeof detail === 'object') {
        if (detail.error_code) errorCode = String(detail.error_code);
        if (detail.message) message = String(detail.message);
        else if (detail.reason) message = String(detail.reason);
      }
    }
    return { errorCode: errorCode, message: message };
  }

  async function apiRequest(path, options) {
    const opts = options || {};
    const method = opts.method || 'GET';
    const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    const token = opts.tokenOverride !== undefined ? opts.tokenOverride : getSessionToken();

    if (token && path.indexOf('/api/v1/') === 0) {
      headers['X-Admin-Token'] = token;
    }

    const fetchOpts = {
      method: method,
      headers: headers,
      credentials: 'same-origin',
      cache: 'no-store',
    };

    if (opts.body !== undefined) {
      if (opts.body instanceof FormData) {
        fetchOpts.body = opts.body;
      } else {
        headers['Content-Type'] = 'application/json';
        fetchOpts.body = JSON.stringify(opts.body);
      }
    }

    const response = await fetch(path, fetchOpts);
    const contentType = response.headers.get('content-type') || '';
    let payload = null;
    if (contentType.indexOf('application/json') !== -1) {
      try {
        payload = await response.json();
      } catch (_err) {
        payload = null;
      }
    } else {
      try {
        const txt = await response.text();
        payload = txt ? { message: txt } : null;
      } catch (_err) {
        payload = null;
      }
    }

    if (!response.ok) {
      const info = extractErrorInfo(payload, response.status);
      const err = new Error(info.message);
      err.status = response.status;
      err.errorCode = info.errorCode;
      err.payload = payload;

      if (response.status === 429) {
        const retryHeader = Number(response.headers.get('Retry-After') || 60);
        startRateLimitCooldown(retryHeader, info.message);
      } else if (
        !opts.skipAuthLock &&
        response.status === 403 &&
        (info.errorCode === 'E007' || path.indexOf('/api/v1/admin/') === 0)
      ) {
        lockToLoginGate(
          info.message || 'Phiên quản trị không hợp lệ hoặc đã hết hạn (403 E007). Vui lòng đăng nhập lại.',
          'danger'
        );
      }
      throw err;
    }

    return payload;
  }

  /* --------------------------------------------------------------------------
   * Modal Helpers
   * -------------------------------------------------------------------------- */
  function openModal(title, bodyNodes, footerNodes) {
    const overlay = $('modal-overlay');
    const titleEl = $('modal-title');
    const bodyEl = $('modal-body');
    const footerEl = $('modal-footer');
    if (!overlay || !titleEl || !bodyEl || !footerEl) return;

    titleEl.textContent = title;
    clearNode(bodyEl);
    clearNode(footerEl);

    const bodies = Array.isArray(bodyNodes) ? bodyNodes : [bodyNodes];
    for (const n of bodies) {
      if (n instanceof Node) bodyEl.appendChild(n);
    }

    const footers = Array.isArray(footerNodes) ? footerNodes : [footerNodes];
    for (const n of footers) {
      if (n instanceof Node) footerEl.appendChild(n);
    }

    overlay.classList.remove('hidden');
  }

  function closeModal() {
    const overlay = $('modal-overlay');
    if (overlay) overlay.classList.add('hidden');
  }

  function openConfirmModal(title, description, confirmLabel, variant, onConfirm) {
    const descNode = el('p', { className: 'muted-text', text: description });
    const cancelBtn = makeButton('Hủy', 'btn-secondary', closeModal);
    const okBtn = makeButton(confirmLabel || 'Xác nhận', variant || 'btn-danger', async function () {
      okBtn.disabled = true;
      try {
        await onConfirm();
        closeModal();
      } catch (err) {
        showToast(err.message || 'Thao tác thất bại.', 'error');
      } finally {
        okBtn.disabled = false;
      }
    });
    openModal(title, [descNode], [cancelBtn, okBtn]);
  }

  /* --------------------------------------------------------------------------
   * Navigation & Responsive Sidebar
   * -------------------------------------------------------------------------- */
  function openMobileSidebar() {
    const sb = $('sidebar');
    const bd = $('sidebar-backdrop');
    if (sb) sb.classList.add('open');
    if (bd) bd.classList.remove('hidden');
  }

  function closeMobileSidebar() {
    const sb = $('sidebar');
    const bd = $('sidebar-backdrop');
    if (sb) sb.classList.remove('open');
    if (bd) bd.classList.add('hidden');
  }

  function switchModule(moduleName) {
    const target = MODULE_META[moduleName] ? moduleName : 'overview';
    state.activeModule = target;

    const navBtns = document.querySelectorAll('#sidebar-nav .nav-item');
    navBtns.forEach(function (btn) {
      btn.classList.toggle('active', btn.dataset.module === target);
    });

    for (const modKey of Object.keys(MODULE_META)) {
      const panel = $('module-' + modKey);
      if (panel) panel.classList.toggle('hidden', modKey !== target);
    }

    const titleEl = $('page-title');
    const subEl = $('page-subtitle');
    if (titleEl) titleEl.textContent = MODULE_META[target].title;
    if (subEl) subEl.textContent = MODULE_META[target].subtitle;

    closeMobileSidebar();
    loadActiveModule();
  }

  function switchDataSubtab(subtabName) {
    const valid = ['submissions', 'exams', 'gradebooks', 'apk', 'ai'];
    const target = valid.indexOf(subtabName) !== -1 ? subtabName : 'submissions';
    state.activeSubtab = target;

    const btns = document.querySelectorAll('#data-subtabs .subtab');
    btns.forEach(function (btn) {
      btn.classList.toggle('active', btn.dataset.subtab === target);
    });

    for (const key of valid) {
      const panel = $('subtab-' + key);
      if (panel) panel.classList.toggle('hidden', key !== target);
    }

    loadActiveSubtab();
  }

  function loadActiveModule() {
    if (!state.authenticated) return;
    if (state.activeModule === 'overview') return loadOverviewModule();
    if (state.activeModule === 'security') return loadSecurityModule();
    if (state.activeModule === 'keys') return loadKeysModule();
    if (state.activeModule === 'devices') return loadDevicesModule();
    if (state.activeModule === 'audit') return loadAuditModule();
    if (state.activeModule === 'data') return loadActiveSubtab();
  }

  function loadActiveSubtab() {
    if (!state.authenticated) return;
    if (state.activeSubtab === 'submissions') return loadSubmissionsSubtab();
    if (state.activeSubtab === 'exams') return loadExamsSubtab();
    if (state.activeSubtab === 'gradebooks') return loadGradebooksSubtab();
    if (state.activeSubtab === 'apk') return loadApkSubtab();
    if (state.activeSubtab === 'ai') return loadAiSubtab();
  }

  /* --------------------------------------------------------------------------
   * Boot & Authentication Flow (Probes /api/v1/config/key-status first!)
   * -------------------------------------------------------------------------- */
  function enterAuthenticatedApp(isLocalDev) {
    state.authenticated = true;
    state.localDevMode = Boolean(isLocalDev);

    const loginView = $('login-view');
    const appShell = $('app-shell');
    const localBanner = $('local-dev-banner');
    if (loginView) loginView.classList.add('hidden');
    if (appShell) appShell.classList.remove('hidden');
    if (localBanner) localBanner.classList.toggle('hidden', !state.localDevMode);

    switchModule(state.activeModule || 'overview');
  }

  async function initAuthFlow() {
    const existingToken = getSessionToken();
    if (existingToken) {
      try {
        const ov = await apiRequest('/api/v1/admin/overview', { skipAuthLock: true });
        state.overview = ov;
        enterAuthenticatedApp(false);
        return;
      } catch (err) {
        if (err.status === 429) {
          lockToLoginGate(err.message, 'danger');
          return;
        }
        clearSessionToken();
      }
    }

    // Boot probe: GET /api/v1/config/key-status (0 wasted /admin/* auth failures!)
    // If non-200 (e.g. IP whitelist / access-key gate active), cleanly show Login Gate.
    try {
      const resp = await fetch('/api/v1/config/key-status', {
        method: 'GET',
        headers: { Accept: 'application/json' },
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (resp.ok) {
        const keyStatus = await resp.json();
        state.keyStatus = keyStatus;
        if (keyStatus && keyStatus.requires_admin_token === false) {
          enterAuthenticatedApp(true);
          return;
        }
      }
    } catch (_err) {
      // Network or blocked by access gate -> show Login Gate
    }

    lockToLoginGate('Nhập ADMIN_API_TOKEN để xác thực phiên quản trị.', 'info');
  }

  async function handleLoginSubmit(ev) {
    ev.preventDefault();
    if (Date.now() < state.cooldownUntil) {
      showToast('Đang trong thời gian chờ giới hạn tần suất (429).', 'warning');
      return;
    }

    const input = $('admin-token-input');
    const submitBtn = $('login-submit-btn');
    const rawToken = input ? input.value.trim() : '';
    if (!rawToken) {
      setLoginStatus('Vui lòng nhập ADMIN_API_TOKEN.', 'warning');
      return;
    }

    if (submitBtn) submitBtn.disabled = true;
    setLoginStatus('Đang xác thực với máy chủ...', 'info');

    try {
      const ov = await apiRequest('/api/v1/admin/overview', {
        tokenOverride: rawToken,
        skipAuthLock: true,
      });
      setSessionToken(rawToken);
      if (input) input.value = '';
      state.overview = ov;
      enterAuthenticatedApp(false);
      showToast('Đăng nhập cổng Quản trị thành công.', 'success');
    } catch (err) {
      if (input) input.value = '';
      setLoginStatus(err.message || 'Token quản trị không chính xác.', 'danger');
    } finally {
      if (submitBtn && Date.now() >= state.cooldownUntil) {
        submitBtn.disabled = false;
      }
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 1: OVERVIEW & POSTGRESQL SECURITY
   * -------------------------------------------------------------------------- */
  async function loadHealthBadge() {
    const pill = $('topbar-health-pill');
    if (!pill) return;
    try {
      const resp = await fetch('/health', { cache: 'no-store' });
      const data = await resp.json().catch(function () {
        return {};
      });
      if (resp.ok && data.db_ok !== false) {
        pill.className = 'pill pill-success';
        pill.textContent = 'API Online · v' + (data.version || '1.4');
      } else {
        pill.className = 'pill pill-danger';
        pill.textContent = 'API Degraded';
      }
    } catch (_err) {
      pill.className = 'pill pill-danger';
      pill.textContent = 'Mất kết nối API';
    }
  }

  function renderKvList(container, items) {
    clearNode(container);
    for (const item of items) {
      const valNode =
        item.node instanceof Node
          ? item.node
          : el('span', { className: 'kv-value', text: String(item.value !== undefined ? item.value : '—') });
      container.appendChild(
        el('div', { className: 'kv-item' }, [
          el('span', { className: 'kv-label', text: item.label }),
          valNode,
        ])
      );
    }
  }

  function actionBadgeVariant(action) {
    if (action === 'allowed') return 'success';
    if (action === 'device_limit' || action === 'rate_limited') return 'warning';
    return 'danger';
  }

  function renderOverview() {
    const ov = state.overview;
    if (!ov) return;

    state.callerIp = String(ov.caller_ip || '');
    const callerEl = $('sidebar-caller-ip');
    if (callerEl) callerEl.textContent = state.callerIp || '—';

    const secCards = $('overview-security-cards');
    clearNode(secCards);

    const dbBackend = String(ov.db_backend || 'unknown').toLowerCase();
    const isPg = dbBackend === 'postgresql' || dbBackend === 'postgres';
    const encOn = Boolean(ov.secrets_encrypted_at_rest);
    const ks = state.keyStatus || {};

    const topCards = [
      {
        label: 'Cơ sở dữ liệu (DB Engine)',
        badge: makeBadge(isPg ? 'PostgreSQL' : dbBackend.toUpperCase(), isPg ? 'success' : 'warning'),
        sub: isPg ? 'Sẵn sàng vận hành VPS 24/7' : 'SQLite nội bộ (Local/Dev)',
      },
      {
        label: 'Mã hóa tại chỗ (At-Rest)',
        badge: makeBadge(encOn ? 'Đang bật (Fernet)' : 'Chưa bật mã hóa', encOn ? 'success' : 'danger'),
        sub: encOn ? 'Khóa AI & OAuth đã mã hóa' : 'Cần cấu hình EDUMARK_DB_ENCRYPTION_KEY',
      },
      {
        label: 'AI Server mặc định',
        badge: makeBadge(
          ks.configured ? (ks.provider_display_name || ks.provider || 'Live') : 'Chưa cấu hình',
          ks.configured ? 'primary' : 'warning'
        ),
        sub: ks.vision_model || ks.model || 'Chưa chọn model',
      },
      {
        label: 'IP Quản trị hiện tại',
        badge: el('span', { className: 'stat-value-sm mono', text: state.callerIp || '—' }),
        sub: 'Chế độ lọc IP: ' + String((ov.settings || {}).ip_check_mode || 'off'),
      },
    ];

    for (const c of topCards) {
      secCards.appendChild(
        el('div', { className: 'stat-card' }, [
          el('span', { className: 'stat-label', text: c.label }),
          el('div', null, c.badge),
          el('span', { className: 'stat-sub', text: c.sub }),
        ])
      );
    }

    const counts = ov.counts || {};
    const kpiGrid = $('overview-kpi-grid');
    clearNode(kpiGrid);
    const kpis = [
      { label: 'Thiết bị hoạt động', value: (counts.active_devices || 0) + ' / ' + (counts.total_devices || 0) },
      { label: 'Access Keys', value: counts.access_keys || 0 },
      { label: 'Quy tắc IP', value: counts.ip_rules || 0 },
      { label: 'Bài nộp (Server)', value: counts.submissions || 0 },
      { label: 'Đề thi (Server)', value: counts.exams || 0 },
      { label: 'Sổ điểm (Server)', value: counts.gradebooks || 0 },
    ];
    for (const k of kpis) {
      kpiGrid.appendChild(
        el('div', { className: 'stat-card' }, [
          el('span', { className: 'stat-label', text: k.label }),
          el('span', { className: 'stat-value', text: String(k.value) }),
        ])
      );
    }

    const sec = ov.settings || {};
    renderKvList($('overview-policy-summary'), [
      { label: 'Chế độ IP Firewall', value: sec.ip_check_mode || 'off' },
      { label: 'Giới hạn thiết bị', value: sec.device_limit_enabled ? 'Bật (tối đa ' + (sec.global_max_devices || 0) + ')' : 'Tắt' },
      { label: 'Bắt buộc Access Key', value: sec.require_access_key ? 'Có' : 'Không (Mở tự do)' },
      { label: 'Duyệt thiết bị mới', value: sec.require_device_approval ? 'Duyệt thủ công' : 'Tự động kích hoạt' },
    ]);

    renderKvList($('overview-ai-summary'), [
      { label: 'Nhà cung cấp hoạt động', value: ks.provider_display_name || ks.provider || 'Mock Offline' },
      { label: 'Model OCR (Vision)', value: ks.vision_model || ks.model || '—' },
      { label: 'Model chấm bài (Reasoning)', value: ks.reasoning_model || '—' },
      { label: 'Tổng tài khoản đã kết nối', value: String(ks.connected_count || 0) },
    ]);

    const tbody = $('overview-recent-logs-tbody');
    const logs = Array.isArray(ov.recent_logs) ? ov.recent_logs : [];
    if (!logs.length) {
      renderEmptyRow(tbody, 6, 'Chưa có nhật ký truy cập gần đây.');
      return;
    }
    clearNode(tbody);
    for (const lg of logs) {
      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'mono', text: formatDateTime(lg.created_at) }),
          el('td', null, makeBadge(lg.action || 'unknown', actionBadgeVariant(lg.action))),
          el('td', { className: 'mono', text: lg.client_ip || '—' }),
          el('td', { className: 'mono', text: lg.device_id || '—' }),
          el('td', { className: 'mono', text: lg.path || '—' }),
          el('td', { text: lg.reason || '—' }),
        ])
      );
    }
  }

  async function loadOverviewModule() {
    loadHealthBadge();
    try {
      const results = await Promise.all([
        apiRequest('/api/v1/admin/overview'),
        apiRequest('/api/v1/config/key-status').catch(function () {
          return state.keyStatus || {};
        }),
      ]);
      state.overview = results[0];
      state.keyStatus = results[1];
      renderOverview();
    } catch (err) {
      if (state.authenticated) showToast(err.message || 'Không thể tải trang tổng quan.', 'error');
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 2: SECURITY POLICY & IP FIREWALL
   * -------------------------------------------------------------------------- */
  function fillSecuritySettingsForm(sec) {
    if (!sec) return;
    $('sec-ip-mode').value = sec.ip_check_mode || 'off';
    $('sec-global-max-devices').value = String(sec.global_max_devices || 50);
    $('sec-public-apk-url').value = sec.public_apk_url || '';
    $('sec-allow-loopback').checked = Boolean(sec.allow_loopback_bypass);
    $('sec-device-limit-enabled').checked = Boolean(sec.device_limit_enabled);
    $('sec-require-access-key').checked = Boolean(sec.require_access_key);
    $('sec-require-device-approval').checked = Boolean(sec.require_device_approval);
    $('sec-auto-whitelist-caller').checked = true;
  }

  function renderIpRulesTable() {
    const tbody = $('ip-rules-tbody');
    const rules = state.ipRules || [];
    if (!rules.length) {
      renderEmptyRow(tbody, 7, 'Chưa có quy tắc IP / CIDR nào.');
      return;
    }
    clearNode(tbody);
    for (const r of rules) {
      const isAllow = r.rule_type === 'allow';
      const isActive = Boolean(r.is_active);
      const actions = el('div', { className: 'cell-actions' }, [
        makeButton(isActive ? 'Tạm tắt' : 'Bật lại', 'btn-secondary btn-xs', async function () {
          try {
            await apiRequest('/api/v1/admin/ip-rules/' + encodeURIComponent(r.rule_id), {
              method: 'PATCH',
              body: { is_active: !isActive },
            });
            showToast('Đã cập nhật trạng thái quy tắc IP.', 'success');
            loadIpRules();
          } catch (err) {
            showToast(err.message, 'error');
          }
        }),
        makeButton('Sửa', 'btn-ghost btn-xs', function () {
          openEditIpRuleModal(r);
        }),
        makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
          openConfirmModal(
            'Xóa quy tắc IP',
            'Xác nhận xóa quy tắc ' + r.ip_or_cidr + ' (' + r.rule_type + ')?',
            'Xóa quy tắc',
            'btn-danger',
            async function () {
              await apiRequest('/api/v1/admin/ip-rules/' + encodeURIComponent(r.rule_id), {
                method: 'DELETE',
              });
              showToast('Đã xóa quy tắc IP.', 'success');
              loadIpRules();
            }
          );
        }),
      ]);

      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'mono', text: r.ip_or_cidr || '' }),
          el('td', null, makeBadge(isAllow ? 'ALLOW' : 'BLOCK', isAllow ? 'success' : 'danger')),
          el('td', { text: r.label || '—' }),
          el('td', null, makeBadge(isActive ? 'Đang bật' : 'Đã tắt', isActive ? 'primary' : 'neutral')),
          el('td', { className: 'mono', text: String(r.hit_count || 0) }),
          el('td', { className: 'mono', text: r.expires_at ? formatDateTime(r.expires_at) : 'Không giới hạn' }),
          el('td', null, actions),
        ])
      );
    }
  }

  function openEditIpRuleModal(rule) {
    const labelIn = el('input', { type: 'text', className: 'input', value: rule.label || '' });
    const expIn = el('input', { type: 'text', className: 'input', value: rule.expires_at || '', placeholder: 'ISO timestamp hoặc để trống' });
    const typeSel = el('select', { className: 'input' }, [
      el('option', { value: 'allow', text: 'Allow (Cho phép)', selected: rule.rule_type === 'allow' }),
      el('option', { value: 'block', text: 'Block (Chặn)', selected: rule.rule_type !== 'allow' }),
    ]);

    const body = [
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Loại quy tắc' }), typeSel]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Ghi chú' }), labelIn]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Hết hạn (ISO)' }), expIn]),
    ];

    const saveBtn = makeButton('Lưu thay đổi', 'btn-primary', async function () {
      saveBtn.disabled = true;
      try {
        await apiRequest('/api/v1/admin/ip-rules/' + encodeURIComponent(rule.rule_id), {
          method: 'PATCH',
          body: {
            rule_type: typeSel.value,
            label: labelIn.value.trim(),
            expires_at: expIn.value.trim(),
          },
        });
        showToast('Đã cập nhật quy tắc IP.', 'success');
        closeModal();
        loadIpRules();
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });

    openModal('Sửa quy tắc IP: ' + rule.ip_or_cidr, body, [
      makeButton('Hủy', 'btn-secondary', closeModal),
      saveBtn,
    ]);
  }

  async function loadIpRules() {
    const filterType = ($('ip-filter-type') || {}).value || '';
    const qs = filterType ? '?rule_type=' + encodeURIComponent(filterType) : '';
    try {
      state.ipRules = await apiRequest('/api/v1/admin/ip-rules' + qs);
      renderIpRulesTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function loadSecurityModule() {
    try {
      const results = await Promise.all([
        apiRequest('/api/v1/admin/security/settings'),
        apiRequest('/api/v1/admin/ip-rules' + (($('ip-filter-type') || {}).value ? '?rule_type=' + encodeURIComponent($('ip-filter-type').value) : '')),
      ]);
      fillSecuritySettingsForm(results[0]);
      state.ipRules = results[1] || [];
      renderIpRulesTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function handleSaveSecuritySettings(ev) {
    ev.preventDefault();
    const btn = $('sec-save-btn');
    if (btn) btn.disabled = true;
    try {
      const resp = await apiRequest('/api/v1/admin/security/settings', {
        method: 'PUT',
        body: {
          ip_check_mode: $('sec-ip-mode').value,
          allow_loopback_bypass: $('sec-allow-loopback').checked,
          device_limit_enabled: $('sec-device-limit-enabled').checked,
          global_max_devices: Number($('sec-global-max-devices').value || 50),
          require_access_key: $('sec-require-access-key').checked,
          require_device_approval: $('sec-require-device-approval').checked,
          public_apk_url: $('sec-public-apk-url').value.trim(),
          auto_whitelist_caller: $('sec-auto-whitelist-caller').checked,
        },
      });
      showToast(resp.message || 'Đã lưu chính sách bảo mật.', 'success');
      if (resp.auto_whitelisted_ip) {
        loadIpRules();
      }
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function handleCreateIpRule(ev) {
    ev.preventDefault();
    const cidrIn = $('ip-new-cidr');
    const typeIn = $('ip-new-type');
    const labelIn = $('ip-new-label');
    const expIn = $('ip-new-expires');
    try {
      await apiRequest('/api/v1/admin/ip-rules', {
        method: 'POST',
        body: {
          ip_or_cidr: cidrIn.value.trim(),
          rule_type: typeIn.value,
          label: labelIn.value.trim(),
          expires_at: expIn.value.trim(),
          is_active: true,
        },
      });
      cidrIn.value = '';
      labelIn.value = '';
      expIn.value = '';
      showToast('Đã thêm quy tắc IP mới.', 'success');
      loadIpRules();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 3: TEACHER ACCESS KEYS & INVITE LINKS
   * -------------------------------------------------------------------------- */
  function renderAccessKeysTable() {
    const tbody = $('access-keys-tbody');
    const keys = state.accessKeys || [];
    if (!keys.length) {
      renderEmptyRow(tbody, 6, 'Chưa có Access Key nào được tạo.');
      return;
    }
    clearNode(tbody);
    for (const k of keys) {
      const isActive = Boolean(k.is_active);
      const inviteCell = el('div', { className: 'cell-actions' }, [
        makeButton('Copy Mã', 'btn-secondary btn-xs', function () {
          copyText(k.code, 'Đã sao chép mã ' + k.code);
        }),
        makeButton('Link /app', 'btn-primary btn-xs', function () {
          const url = buildTeacherInviteUrl(k.code, '/app');
          copyText(url, 'Đã sao chép link App Giáo viên.');
        }),
        makeButton('Link /install', 'btn-ghost btn-xs', function () {
          const url = buildTeacherInviteUrl(k.code, '/install');
          copyText(url, 'Đã sao chép link Cài App Giáo viên.');
        }),
      ]);

      const actionsCell = el('div', { className: 'cell-actions' }, [
        makeButton(isActive ? 'Tạm khóa' : 'Kích hoạt', 'btn-secondary btn-xs', async function () {
          try {
            await apiRequest('/api/v1/admin/access-keys/' + encodeURIComponent(k.key_id), {
              method: 'PATCH',
              body: { is_active: !isActive },
            });
            showToast('Đã cập nhật trạng thái Access Key.', 'success');
            loadKeysModule();
          } catch (err) {
            showToast(err.message, 'error');
          }
        }),
        makeButton('Sửa', 'btn-ghost btn-xs', function () {
          openEditAccessKeyModal(k);
        }),
        makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
          const revokeDev = Boolean(($('key-delete-revoke-toggle') || {}).checked);
          openConfirmModal(
            'Xóa Access Key',
            'Xóa mã ' +
              k.code +
              ' (' +
              (k.owner_name || 'Không rõ') +
              ')?' +
              (revokeDev ? ' Tất cả thiết bị gắn mã này cũng sẽ bị thu hồi.' : ''),
            'Xóa Key',
            'btn-danger',
            async function () {
              await apiRequest(
                '/api/v1/admin/access-keys/' +
                  encodeURIComponent(k.key_id) +
                  '?revoke_devices=' +
                  (revokeDev ? 'true' : 'false'),
                { method: 'DELETE' }
              );
              showToast('Đã xóa Access Key.', 'success');
              loadKeysModule();
            }
          );
        }),
      ]);

      const ownerWrap = el('div', null, [
        el('strong', { text: k.owner_name || '—' }),
        k.note ? el('span', { className: 'cell-sub', text: k.note }) : null,
        k.allowed_cidr ? el('span', { className: 'cell-sub mono', text: 'CIDR: ' + k.allowed_cidr }) : null,
      ]);

      tbody.appendChild(
        el('tr', null, [
          el('td', null, [
            el('code', { text: k.code || '' }),
            k.expires_at ? el('span', { className: 'cell-sub', text: 'HH: ' + formatDateTime(k.expires_at) }) : null,
          ]),
          el('td', null, ownerWrap),
          el('td', { className: 'mono', text: String(k.max_devices || 0) }),
          el('td', null, makeBadge(isActive ? 'Hoạt động' : 'Đã khóa', isActive ? 'success' : 'danger')),
          el('td', null, inviteCell),
          el('td', null, actionsCell),
        ])
      );
    }
  }

  function openEditAccessKeyModal(keyRow) {
    const ownerIn = el('input', { type: 'text', className: 'input', value: keyRow.owner_name || '' });
    const maxIn = el('input', { type: 'number', min: '1', max: '500', className: 'input', value: String(keyRow.max_devices || 2) });
    const cidrIn = el('input', { type: 'text', className: 'input', value: keyRow.allowed_cidr || '' });
    const expIn = el('input', { type: 'text', className: 'input', value: keyRow.expires_at || '' });
    const noteIn = el('input', { type: 'text', className: 'input', value: keyRow.note || '' });

    const body = [
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Tên giáo viên / chủ sở hữu' }), ownerIn]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Giới hạn thiết bị' }), maxIn]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Dải IP được phép (CIDR)' }), cidrIn]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Hết hạn (ISO)' }), expIn]),
      el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Ghi chú' }), noteIn]),
    ];

    const saveBtn = makeButton('Lưu thay đổi', 'btn-primary', async function () {
      saveBtn.disabled = true;
      try {
        await apiRequest('/api/v1/admin/access-keys/' + encodeURIComponent(keyRow.key_id), {
          method: 'PATCH',
          body: {
            owner_name: ownerIn.value.trim(),
            max_devices: Number(maxIn.value || 2),
            allowed_cidr: cidrIn.value.trim(),
            expires_at: expIn.value.trim(),
            note: noteIn.value.trim(),
          },
        });
        showToast('Đã cập nhật Access Key.', 'success');
        closeModal();
        loadKeysModule();
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });

    openModal('Chỉnh sửa Access Key: ' + keyRow.code, body, [
      makeButton('Hủy', 'btn-secondary', closeModal),
      saveBtn,
    ]);
  }

  async function detectTeacherOrigin(forceNotify) {
    try {
      const info = await apiRequest('/api/v1/app/install-info');
      state.installInfo = info;
      const candidate =
        normalizeHttpOrigin(info && info.app_url) ||
        normalizeHttpOrigin(info && info.install_url);
      if (candidate && candidate !== window.location.origin) {
        saveTeacherOrigin(candidate);
        if (forceNotify) showToast('Đã nhận diện tên miền Giáo viên: ' + candidate, 'success');
        return;
      }
      const fallback = getSavedTeacherOrigin() || FALLBACK_TEACHER_ORIGIN;
      const input = $('teacher-origin-input');
      if (input) input.value = fallback;
      if (forceNotify) {
        showToast('Không thể lấy từ tên miền Admin — giữ giá trị: ' + fallback, 'warning');
      }
    } catch (_err) {
      const fallback = getSavedTeacherOrigin() || FALLBACK_TEACHER_ORIGIN;
      const input = $('teacher-origin-input');
      if (input && !input.value) input.value = fallback;
    }
  }

  async function loadKeysModule() {
    try {
      const results = await Promise.all([
        apiRequest('/api/v1/admin/access-keys'),
        apiRequest('/api/v1/app/install-info').catch(function () {
          return state.installInfo;
        }),
      ]);
      state.accessKeys = results[0] || [];
      state.installInfo = results[1] || null;
      const input = $('teacher-origin-input');
      if (input) input.value = resolveTeacherOrigin(state.installInfo);
      renderAccessKeysTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function handleCreateAccessKey(ev) {
    ev.preventDefault();
    const ownerIn = $('key-new-owner');
    const codeIn = $('key-new-code');
    const maxIn = $('key-new-max-devices');
    const cidrIn = $('key-new-cidr');
    const expIn = $('key-new-expires');
    const noteIn = $('key-new-note');
    try {
      const created = await apiRequest('/api/v1/admin/access-keys', {
        method: 'POST',
        body: {
          owner_name: ownerIn.value.trim(),
          code: codeIn.value.trim(),
          max_devices: Number(maxIn.value || 2),
          allowed_cidr: cidrIn.value.trim(),
          expires_at: expIn.value.trim(),
          note: noteIn.value.trim(),
          is_active: true,
        },
      });
      ownerIn.value = '';
      codeIn.value = '';
      cidrIn.value = '';
      expIn.value = '';
      noteIn.value = '';
      showToast('Đã tạo Access Key: ' + (created.code || ''), 'success');
      loadKeysModule();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 4: DEVICES
   * -------------------------------------------------------------------------- */
  function populateDeviceKeySelects() {
    const keys = state.accessKeys || [];
    const selects = [$('dev-new-key'), $('dev-filter-key')];
    for (const sel of selects) {
      if (!sel) continue;
      const prev = sel.value;
      clearNode(sel);
      sel.appendChild(
        el('option', {
          value: '',
          text: sel.id === 'dev-new-key' ? 'Không gắn Key' : 'Tất cả Access Key',
        })
      );
      for (const k of keys) {
        sel.appendChild(
          el('option', {
            value: k.key_id,
            text: (k.code || k.key_id) + ' — ' + (k.owner_name || ''),
          })
        );
      }
      sel.value = prev;
    }
  }

  function renderDevicesTable() {
    const tbody = $('devices-tbody');
    const list = state.devices || [];
    if (!list.length) {
      renderEmptyRow(tbody, 7, 'Không có thiết bị nào khớp bộ lọc.');
      return;
    }
    clearNode(tbody);
    for (const d of list) {
      const st = String(d.status || 'active').toLowerCase();
      const badgeVariant = st === 'active' ? 'success' : st === 'pending' ? 'warning' : 'danger';
      const statusLabel = st === 'active' ? 'Hoạt động' : st === 'pending' ? 'Chờ duyệt' : 'Đã khóa';

      const actionBtns = [];
      if (st === 'pending') {
        actionBtns.push(
          makeButton('Duyệt', 'btn-primary btn-xs', async function () {
            await updateDeviceStatus(d.device_id, 'active', 'Đã duyệt thiết bị.');
          })
        );
      }
      if (st === 'blocked') {
        actionBtns.push(
          makeButton('Mở khóa', 'btn-secondary btn-xs', async function () {
            await updateDeviceStatus(d.device_id, 'active', 'Đã mở khóa thiết bị.');
          })
        );
      } else {
        actionBtns.push(
          makeButton('Khóa', 'btn-danger-outline btn-xs', async function () {
            await updateDeviceStatus(d.device_id, 'blocked', 'Đã khóa thiết bị.');
          })
        );
      }

      actionBtns.push(
        makeButton('Đổi tên', 'btn-ghost btn-xs', function () {
          openRenameDeviceModal(d);
        })
      );

      actionBtns.push(
        makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
          openConfirmModal(
            'Xóa thiết bị',
            'Thu hồi và xóa thiết bị ' + (d.device_name || d.device_id) + '?',
            'Xóa thiết bị',
            'btn-danger',
            async function () {
              await apiRequest('/api/v1/admin/devices/' + encodeURIComponent(d.device_id), {
                method: 'DELETE',
              });
              showToast('Đã xóa thiết bị.', 'success');
              loadDevicesList();
            }
          );
        })
      );

      const devInfo = el('div', null, [
        el('strong', { text: d.device_name || 'Thiết bị chưa đặt tên' }),
        el('span', { className: 'cell-sub mono', text: d.device_id || '' }),
        d.user_agent ? el('span', { className: 'cell-sub', text: String(d.user_agent).slice(0, 72) }) : null,
      ]);

      tbody.appendChild(
        el('tr', null, [
          el('td', null, devInfo),
          el('td', { text: d.platform || 'unknown' }),
          el('td', null, makeBadge(statusLabel, badgeVariant)),
          el('td', { className: 'mono', text: d.last_ip || d.first_ip || '—' }),
          el('td', { className: 'mono', text: String(d.request_count || 0) }),
          el('td', { className: 'mono', text: formatDateTime(d.last_seen_at || d.created_at) }),
          el('td', null, el('div', { className: 'cell-actions' }, actionBtns)),
        ])
      );
    }
  }

  async function updateDeviceStatus(deviceId, status, okMsg) {
    try {
      await apiRequest('/api/v1/admin/devices/' + encodeURIComponent(deviceId), {
        method: 'PATCH',
        body: { status: status },
      });
      showToast(okMsg, 'success');
      loadDevicesList();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function openRenameDeviceModal(device) {
    const nameIn = el('input', { type: 'text', className: 'input', value: device.device_name || '' });
    const saveBtn = makeButton('Lưu tên', 'btn-primary', async function () {
      saveBtn.disabled = true;
      try {
        await apiRequest('/api/v1/admin/devices/' + encodeURIComponent(device.device_id), {
          method: 'PATCH',
          body: { device_name: nameIn.value.trim() },
        });
        showToast('Đã cập nhật tên thiết bị.', 'success');
        closeModal();
        loadDevicesList();
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });
    openModal(
      'Đổi tên thiết bị',
      [el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Tên mới' }), nameIn])],
      [makeButton('Hủy', 'btn-secondary', closeModal), saveBtn]
    );
  }

  async function loadDevicesList() {
    const st = ($('dev-filter-status') || {}).value || '';
    const kid = ($('dev-filter-key') || {}).value || '';
    const params = new URLSearchParams();
    if (st) params.set('status', st);
    if (kid) params.set('access_key_id', kid);
    const qs = params.toString() ? '?' + params.toString() : '';
    try {
      state.devices = await apiRequest('/api/v1/admin/devices' + qs);
      renderDevicesTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function loadDevicesModule() {
    try {
      const keys = await apiRequest('/api/v1/admin/access-keys');
      state.accessKeys = keys || [];
      populateDeviceKeySelects();
      await loadDevicesList();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function handleCreateDevice(ev) {
    ev.preventDefault();
    const idIn = $('dev-new-id');
    const nameIn = $('dev-new-name');
    const platIn = $('dev-new-platform');
    const stIn = $('dev-new-status');
    const keyIn = $('dev-new-key');
    try {
      await apiRequest('/api/v1/admin/devices', {
        method: 'POST',
        body: {
          device_id: idIn.value.trim(),
          device_name: nameIn.value.trim() || 'Thiết bị chưa đặt tên',
          platform: platIn.value,
          status: stIn.value,
          access_key_id: keyIn.value,
        },
      });
      idIn.value = '';
      nameIn.value = '';
      showToast('Đã đăng ký thiết bị mới.', 'success');
      loadDevicesList();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function handleRevokeAllDevices() {
    const filterKeyId = ($('dev-filter-key') || {}).value || '';
    const scopeText = filterKeyId
      ? 'Thu hồi TẤT CẢ thiết bị thuộc Access Key đang chọn?'
      : 'Thu hồi TẤT CẢ thiết bị đã đăng ký trên toàn hệ thống?';
    openConfirmModal('Thu hồi toàn bộ thiết bị', scopeText, 'Thu hồi ngay', 'btn-danger', async function () {
      const resp = await apiRequest('/api/v1/admin/devices/revoke-all', {
        method: 'POST',
        body: { access_key_id: filterKeyId },
      });
      showToast('Đã thu hồi ' + (resp.revoked_count || 0) + ' thiết bị.', 'success');
      loadDevicesList();
    });
  }

  /* --------------------------------------------------------------------------
   * MODULE 5: AUDIT LOGS
   * -------------------------------------------------------------------------- */
  function renderAuditLogsTable() {
    const tbody = $('audit-logs-tbody');
    const logs = state.auditLogs || [];
    if (!logs.length) {
      renderEmptyRow(tbody, 7, 'Không có bản ghi nhật ký nào.');
      return;
    }
    clearNode(tbody);
    for (const lg of logs) {
      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'mono', text: formatDateTime(lg.created_at) }),
          el('td', null, makeBadge(lg.action || 'unknown', actionBadgeVariant(lg.action))),
          el('td', { className: 'mono', text: lg.client_ip || '—' }),
          el('td', { className: 'mono', text: lg.device_id || '—' }),
          el('td', { className: 'mono', text: lg.access_key_code || '—' }),
          el('td', { className: 'mono', text: lg.path || '—' }),
          el('td', { text: lg.reason || '—' }),
        ])
      );
    }
  }

  async function loadAuditModule() {
    const action = ($('audit-filter-action') || {}).value || '';
    const limit = ($('audit-filter-limit') || {}).value || '200';
    const params = new URLSearchParams();
    params.set('limit', limit);
    if (action) params.set('action', action);
    try {
      state.auditLogs = await apiRequest('/api/v1/admin/audit-logs?' + params.toString());
      renderAuditLogsTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  function handleClearAuditLogs() {
    openConfirmModal(
      'Xóa toàn bộ Audit Logs',
      'Thao tác này sẽ xóa sạch lịch sử kiểm soát truy cập trong cơ sở dữ liệu. Không thể hoàn tác.',
      'Xóa sạch nhật ký',
      'btn-danger',
      async function () {
        const resp = await apiRequest('/api/v1/admin/audit-logs', { method: 'DELETE' });
        showToast('Đã xóa ' + (resp.deleted_count || 0) + ' dòng nhật ký.', 'success');
        loadAuditModule();
      }
    );
  }

  /* --------------------------------------------------------------------------
   * MODULE 6.1: SUBMISSIONS CRUD
   * -------------------------------------------------------------------------- */
  function updateBulkDeleteButton() {
    const btn = $('sub-bulk-delete-btn');
    const count = state.selectedSubmissionIds.size;
    if (btn) {
      btn.textContent = 'Xóa đã chọn (' + count + ')';
      btn.disabled = count === 0;
    }
  }

  function renderSubmissionsTable() {
    const tbody = $('submissions-tbody');
    const q = (($('sub-search-input') || {}).value || '').trim().toLowerCase();
    const list = (state.submissions || []).filter(function (s) {
      if (!q) return true;
      return (
        String(s.submission_id || '').toLowerCase().indexOf(q) !== -1 ||
        String(s.student_name || '').toLowerCase().indexOf(q) !== -1 ||
        String(s.exam_id || '').toLowerCase().indexOf(q) !== -1
      );
    });

    if (!list.length) {
      renderEmptyRow(tbody, 8, 'Không có bài nộp nào trên máy chủ.');
      updateBulkDeleteButton();
      return;
    }

    clearNode(tbody);
    for (const s of list) {
      const sid = String(s.submission_id || '');
      const cb = el('input', {
        type: 'checkbox',
        checked: state.selectedSubmissionIds.has(sid),
        on: {
          change: function () {
            if (cb.checked) state.selectedSubmissionIds.add(sid);
            else state.selectedSubmissionIds.delete(sid);
            updateBulkDeleteButton();
          },
        },
      });

      const scoreText =
        (s.final_score !== null && s.final_score !== undefined ? s.final_score : s.ai_total_score || 0) +
        ' / ' +
        (s.total_points || 10);

      const actions = el('div', { className: 'cell-actions' }, [
        makeButton('Sửa', 'btn-ghost btn-xs', function () {
          openEditSubmissionModal(s);
        }),
        makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
          const delFiles = Boolean(($('sub-delete-files-toggle') || {}).checked);
          openConfirmModal(
            'Xóa bài nộp',
            'Xóa bài nộp ' + sid + ' (' + (s.student_name || 'Ẩn danh') + ')?',
            'Xóa bài nộp',
            'btn-danger',
            async function () {
              await apiRequest(
                '/api/v1/submissions/' + encodeURIComponent(sid) + '?delete_files=' + (delFiles ? 'true' : 'false'),
                { method: 'DELETE' }
              );
              state.selectedSubmissionIds.delete(sid);
              showToast('Đã xóa bài nộp.', 'success');
              loadSubmissionsSubtab();
            }
          );
        }),
      ]);

      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'col-check' }, cb),
          el('td', { className: 'mono', text: sid }),
          el('td', { text: s.student_name || '—' }),
          el('td', { className: 'mono', text: s.exam_id || 'AUTO' }),
          el('td', { className: 'mono', text: scoreText }),
          el('td', null, makeBadge(String(s.status || 'GRADED_DRAFT'), s.status === 'APPROVED' ? 'success' : 'primary')),
          el('td', { className: 'mono', text: formatDateTime(s.created_at) }),
          el('td', null, actions),
        ])
      );
    }
    updateBulkDeleteButton();
  }

  function openEditSubmissionModal(sub) {
    const nameIn = el('input', { type: 'text', className: 'input', value: sub.student_name || '' });
    const scoreVal = sub.final_score !== null && sub.final_score !== undefined ? sub.final_score : sub.ai_total_score || 0;
    const scoreIn = el('input', { type: 'number', step: '0.25', min: '0', max: String(sub.total_points || 10), className: 'input', value: String(scoreVal) });
    const statusSel = el('select', { className: 'input' }, [
      el('option', { value: 'GRADED_DRAFT', text: 'GRADED_DRAFT', selected: sub.status === 'GRADED_DRAFT' }),
      el('option', { value: 'FLAGGED_REVIEW', text: 'FLAGGED_REVIEW', selected: sub.status === 'FLAGGED_REVIEW' }),
      el('option', { value: 'APPROVED', text: 'APPROVED', selected: sub.status === 'APPROVED' }),
    ]);
    const noteIn = el('textarea', { className: 'input', rows: '3', value: sub.teacher_note || '' });

    const saveBtn = makeButton('Lưu bài nộp', 'btn-primary', async function () {
      saveBtn.disabled = true;
      try {
        await apiRequest('/api/v1/submissions/' + encodeURIComponent(sub.submission_id), {
          method: 'PATCH',
          body: {
            student_name: nameIn.value.trim(),
            final_score: Number(scoreIn.value),
            status: statusSel.value,
            teacher_note: noteIn.value,
          },
        });
        showToast('Đã cập nhật bài nộp.', 'success');
        closeModal();
        loadSubmissionsSubtab();
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });

    openModal(
      'Chỉnh sửa bài nộp: ' + sub.submission_id,
      [
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Tên học sinh' }), nameIn]),
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Điểm chốt' }), scoreIn]),
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Trạng thái' }), statusSel]),
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Ghi chú giáo viên' }), noteIn]),
      ],
      [makeButton('Hủy', 'btn-secondary', closeModal), saveBtn]
    );
  }

  async function loadSubmissionsSubtab() {
    try {
      state.submissions = (await apiRequest('/api/v1/submissions?limit=200')) || [];
      state.selectedSubmissionIds.clear();
      const allCb = $('sub-select-all');
      if (allCb) allCb.checked = false;
      renderSubmissionsTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  function handleBulkDeleteSubmissions() {
    const ids = Array.from(state.selectedSubmissionIds);
    if (!ids.length) return;
    const delFiles = Boolean(($('sub-delete-files-toggle') || {}).checked);
    openConfirmModal(
      'Xóa hàng loạt bài nộp',
      'Xác nhận xóa ' + ids.length + ' bài nộp đã chọn?' + (delFiles ? ' Ảnh trang trên đĩa cũng sẽ bị xóa.' : ''),
      'Xóa ' + ids.length + ' bài nộp',
      'btn-danger',
      async function () {
        const resp = await apiRequest('/api/v1/submissions/bulk-delete', {
          method: 'POST',
          body: { submission_ids: ids, delete_files: delFiles },
        });
        showToast('Đã xóa ' + (resp.deleted_count || 0) + ' bài nộp.', 'success');
        loadSubmissionsSubtab();
      }
    );
  }

  /* --------------------------------------------------------------------------
   * MODULE 6.2: EXAMS CRUD (Protects AUTO)
   * -------------------------------------------------------------------------- */
  function renderExamsTable() {
    const tbody = $('exams-tbody');
    const exams = state.exams || [];
    if (!exams.length) {
      renderEmptyRow(tbody, 7, 'Chưa có đề thi nào trên máy chủ.');
      return;
    }
    clearNode(tbody);
    for (const ex of exams) {
      const isAuto = ex.exam_id === 'AUTO';
      const delBtn = isAuto
        ? makeBadge('Hệ thống (Bảo vệ)', 'neutral')
        : makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
            openConfirmModal(
              'Xóa đề thi',
              'Xác nhận xóa đề thi ' + ex.exam_id + ' (' + (ex.title || ex.exam_title || '') + ')?',
              'Xóa đề thi',
              'btn-danger',
              async function () {
                await apiRequest('/api/v1/exams/' + encodeURIComponent(ex.exam_id), { method: 'DELETE' });
                showToast('Đã xóa đề thi ' + ex.exam_id + '.', 'success');
                loadExamsSubtab();
              }
            );
          });

      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'mono', text: ex.exam_id || '' }),
          el('td', { text: ex.title || ex.exam_title || '—' }),
          el('td', { text: 'Lớp ' + (ex.grade || 9) }),
          el('td', { className: 'mono', text: String((ex.questions || []).length) }),
          el('td', { className: 'mono', text: String(ex.total_points || 10) }),
          el('td', { text: ex.source_mode || 'manual' }),
          el('td', null, delBtn),
        ])
      );
    }
  }

  async function loadExamsSubtab() {
    try {
      state.exams = (await apiRequest('/api/v1/exams')) || [];
      renderExamsTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 6.3: GRADEBOOKS CRUD
   * -------------------------------------------------------------------------- */
  function renderGradebooksTable() {
    const tbody = $('gradebooks-tbody');
    const gbs = state.gradebooks || [];
    if (!gbs.length) {
      renderEmptyRow(tbody, 5, 'Chưa có sổ điểm nào trên máy chủ.');
      return;
    }
    clearNode(tbody);
    for (const gb of gbs) {
      const actions = el('div', { className: 'cell-actions' }, [
        makeButton('Sửa', 'btn-ghost btn-xs', function () {
          openEditGradebookModal(gb);
        }),
        makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
          openConfirmModal(
            'Xóa sổ điểm',
            'Xóa sổ điểm ' + (gb.name || gb.gradebook_id) + ' và tệp Excel liên quan?',
            'Xóa sổ điểm',
            'btn-danger',
            async function () {
              await apiRequest('/api/v1/gradebooks/' + encodeURIComponent(gb.gradebook_id), { method: 'DELETE' });
              showToast('Đã xóa sổ điểm.', 'success');
              loadGradebooksSubtab();
            }
          );
        }),
      ]);

      tbody.appendChild(
        el('tr', null, [
          el('td', { className: 'mono', text: gb.gradebook_id || '' }),
          el('td', { text: gb.name || '—' }),
          el('td', { className: 'mono', text: gb.exam_id || 'AUTO' }),
          el('td', { className: 'mono', text: formatDateTime(gb.updated_at || gb.created_at) }),
          el('td', null, actions),
        ])
      );
    }
  }

  function openEditGradebookModal(gb) {
    const nameIn = el('input', { type: 'text', className: 'input', value: gb.name || '' });
    const examIn = el('input', { type: 'text', className: 'input', value: gb.exam_id || 'AUTO' });
    const saveBtn = makeButton('Lưu sổ điểm', 'btn-primary', async function () {
      saveBtn.disabled = true;
      try {
        await apiRequest('/api/v1/gradebooks/' + encodeURIComponent(gb.gradebook_id), {
          method: 'PATCH',
          body: { name: nameIn.value.trim(), exam_id: examIn.value.trim() },
        });
        showToast('Đã cập nhật sổ điểm.', 'success');
        closeModal();
        loadGradebooksSubtab();
      } catch (err) {
        showToast(err.message, 'error');
      } finally {
        saveBtn.disabled = false;
      }
    });

    openModal(
      'Chỉnh sửa sổ điểm: ' + gb.gradebook_id,
      [
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Tên sổ điểm' }), nameIn]),
        el('label', { className: 'field-group' }, [el('span', { className: 'field-label', text: 'Mã đề thi' }), examIn]),
      ],
      [makeButton('Hủy', 'btn-secondary', closeModal), saveBtn]
    );
  }

  async function loadGradebooksSubtab() {
    try {
      state.gradebooks = (await apiRequest('/api/v1/gradebooks')) || [];
      renderGradebooksTable();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  /* --------------------------------------------------------------------------
   * MODULE 6.4: APK UPLOAD (XHR Progress + X-Admin-Token)
   * -------------------------------------------------------------------------- */
  function renderApkStatus() {
    const info = state.installInfo || {};
    renderKvList($('apk-status-box'), [
      { label: 'Phiên bản ứng dụng', value: 'v' + (info.version || '1.4.0') },
      {
        label: 'File EduMarkAI.apk trên máy chủ',
        node: makeBadge(info.local_apk_ready ? 'Đã sẵn sàng' : 'Chưa tải lên', info.local_apk_ready ? 'success' : 'warning'),
      },
      { label: 'Dung lượng APK', value: info.local_apk_ready ? formatBytes(info.local_apk_size_bytes) : '—' },
      { label: 'Link tải dự phòng (External)', value: info.external_apk_url || 'Chưa cấu hình' },
    ]);
  }

  async function loadApkSubtab() {
    try {
      state.installInfo = await apiRequest('/api/v1/app/install-info');
      renderApkStatus();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  function handleApkUploadSubmit(ev) {
    ev.preventDefault();
    const fileInput = $('apk-file-input');
    const file = fileInput && fileInput.files ? fileInput.files[0] : null;
    if (!file) {
      showToast('Vui lòng chọn file .apk trước khi tải lên.', 'warning');
      return;
    }
    if (!file.name.toLowerCase().endsWith('.apk')) {
      showToast('Chỉ chấp nhận tệp cài đặt định dạng .apk.', 'error');
      return;
    }
    if (file.size > MAX_APK_BYTES) {
      showToast('Dung lượng file APK vượt quá giới hạn 150MB.', 'error');
      return;
    }

    const wrap = $('apk-progress-wrap');
    const bar = $('apk-progress-bar');
    const txt = $('apk-progress-text');
    const btn = $('apk-upload-btn');
    if (wrap) wrap.classList.remove('hidden');
    if (bar) bar.style.width = '0%';
    if (txt) txt.textContent = '0%';
    if (btn) btn.disabled = true;

    const fd = new FormData();
    fd.append('file', file, file.name);

    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/v1/admin/app/upload-apk', true);
    const token = getSessionToken();
    if (token) {
      xhr.setRequestHeader('X-Admin-Token', token);
    }

    xhr.upload.addEventListener('progress', function (e) {
      if (e.lengthComputable && e.total > 0) {
        const pct = Math.min(100, Math.round((e.loaded / e.total) * 100));
        if (bar) bar.style.width = pct + '%';
        if (txt) txt.textContent = pct + '%';
      }
    });

    xhr.addEventListener('load', function () {
      if (btn) btn.disabled = false;
      let payload = null;
      try {
        payload = JSON.parse(xhr.responseText || '{}');
      } catch (_err) {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (bar) bar.style.width = '100%';
        if (txt) txt.textContent = '100%';
        if (fileInput) fileInput.value = '';
        showToast((payload && payload.message) || 'Đã tải lên EduMarkAI.apk thành công.', 'success');
        loadApkSubtab();
      } else {
        const info = extractErrorInfo(payload, xhr.status);
        if (xhr.status === 429) {
          startRateLimitCooldown(60, info.message);
        } else if (xhr.status === 403 && info.errorCode === 'E007') {
          lockToLoginGate(info.message, 'danger');
          return;
        }
        showToast(info.message, 'error');
      }
    });

    xhr.addEventListener('error', function () {
      if (btn) btn.disabled = false;
      showToast('Lỗi kết nối khi tải lên file APK.', 'error');
    });

    xhr.send(fd);
  }

  /* --------------------------------------------------------------------------
   * MODULE 6.5: AI SERVER ACCOUNTS (Fernet-Encrypted, NEVER calls POST /config/key)
   * -------------------------------------------------------------------------- */
  function renderAiStatusAndTables() {
    const ks = state.keyStatus || {};
    renderKvList($('ai-active-status'), [
      {
        label: 'Trạng thái AI Server',
        node: makeBadge(ks.configured ? 'Đang hoạt động' : 'Chế độ Mock Offline', ks.configured ? 'success' : 'warning'),
      },
      { label: 'Provider hiện tại', value: ks.provider_display_name || ks.provider || '—' },
      { label: 'Model OCR / Chấm bài', value: (ks.vision_model || '—') + ' / ' + (ks.reasoning_model || '—') },
      { label: 'Nhãn tài khoản', value: ks.account_label || 'Mặc định môi trường' },
    ]);

    const accTbody = $('ai-accounts-tbody');
    const accounts = state.providerAccounts || [];
    if (!accounts.length) {
      renderEmptyRow(accTbody, 6, 'Chưa có tài khoản AI nào được lưu trong cơ sở dữ liệu.');
    } else {
      clearNode(accTbody);
      for (const a of accounts) {
        const isActive = Boolean(a.is_active);
        const actions = el('div', { className: 'cell-actions' }, [
          !isActive
            ? makeButton('Kích hoạt', 'btn-primary btn-xs', async function () {
                try {
                  await apiRequest('/api/v1/auth/providers/accounts/' + encodeURIComponent(a.account_id) + '/activate', {
                    method: 'POST',
                  });
                  showToast('Đã kích hoạt tài khoản AI ' + (a.label || a.provider) + '.', 'success');
                  loadAiSubtab();
                } catch (err) {
                  showToast(err.message, 'error');
                }
              })
            : null,
          makeButton('Kiểm tra', 'btn-secondary btn-xs', async function () {
            try {
              const res = await apiRequest('/api/v1/auth/providers/accounts/' + encodeURIComponent(a.account_id) + '/test', {
                method: 'POST',
              });
              const ok = Boolean(res && (res.ok || res.status === 'ok'));
              showToast((res && res.message) || (ok ? 'Kết nối AI thành công!' : 'Kiểm tra kết nối thất bại.'), ok ? 'success' : 'warning');
              loadAiSubtab();
            } catch (err) {
              showToast(err.message, 'error');
            }
          }),
          makeButton('Xóa', 'btn-danger-outline btn-xs', function () {
            openConfirmModal(
              'Xóa tài khoản AI',
              'Xóa tài khoản ' + (a.label || a.provider) + ' khỏi cơ sở dữ liệu?',
              'Xóa tài khoản',
              'btn-danger',
              async function () {
                await apiRequest('/api/v1/auth/providers/accounts/' + encodeURIComponent(a.account_id), {
                  method: 'DELETE',
                });
                showToast('Đã xóa tài khoản AI.', 'success');
                loadAiSubtab();
              }
            );
          }),
        ]);

        accTbody.appendChild(
          el('tr', null, [
            el('td', { text: a.provider_display_name || a.provider || '' }),
            el('td', null, [
              el('strong', { text: a.label || '—' }),
              a.last_error ? el('span', { className: 'cell-sub', text: 'Lỗi: ' + a.last_error }) : null,
            ]),
            el('td', { className: 'mono', text: a.secret_masked || '••••' }),
            el('td', { className: 'mono', text: (a.vision_model || '—') + ' / ' + (a.reasoning_model || '—') }),
            el('td', null, makeBadge(isActive ? 'Đang kích hoạt' : (a.status || 'connected'), isActive ? 'success' : 'neutral')),
            el('td', null, actions),
          ])
        );
      }
    }

    const logTbody = $('ai-logs-tbody');
    const logs = state.providerLogs || [];
    if (!logs.length) {
      renderEmptyRow(logTbody, 6, 'Chưa có nhật ký xác thực AI Provider.');
    } else {
      clearNode(logTbody);
      for (const lg of logs) {
        const ok = String(lg.status || '').toLowerCase() === 'ok' || String(lg.status || '').toLowerCase() === 'success';
        logTbody.appendChild(
          el('tr', null, [
            el('td', { className: 'mono', text: formatDateTime(lg.created_at) }),
            el('td', { text: lg.provider || '—' }),
            el('td', { className: 'mono', text: lg.event_type || '—' }),
            el('td', null, makeBadge(lg.status || 'info', ok ? 'success' : 'warning')),
            el('td', { className: 'mono', text: lg.client_ip || '—' }),
            el('td', { text: lg.detail || '—' }),
          ])
        );
      }
    }
  }

  function syncAiProviderDefaults() {
    const prov = ($('ai-new-provider') || {}).value || '';
    const match = (state.providerCatalog || []).find(function (p) {
      return p.provider === prov;
    });
    if (!match) return;
    const baseIn = $('ai-new-base-url');
    const visIn = $('ai-new-vision-model');
    const reaIn = $('ai-new-reasoning-model');
    if (baseIn) baseIn.placeholder = match.default_base_url || 'Mặc định theo nhà cung cấp';
    if (visIn) visIn.placeholder = match.default_vision_model || 'Vision model';
    if (reaIn) reaIn.placeholder = match.default_reasoning_model || 'Reasoning model';
  }

  async function loadAiSubtab() {
    try {
      const results = await Promise.all([
        apiRequest('/api/v1/config/key-status'),
        apiRequest('/api/v1/auth/providers/accounts'),
        apiRequest('/api/v1/auth/providers/logs?limit=50'),
        apiRequest('/api/v1/auth/providers/catalog').catch(function () {
          return { providers: [] };
        }),
      ]);
      state.keyStatus = results[0] || {};
      state.providerAccounts = (results[1] && results[1].accounts) || [];
      state.providerLogs = (results[2] && results[2].logs) || [];
      state.providerCatalog = (results[3] && results[3].providers) || [];

      if (state.providerCatalog.length) {
        const sel = $('ai-new-provider');
        const cur = sel ? sel.value : 'gemini';
        if (sel) {
          clearNode(sel);
          for (const p of state.providerCatalog) {
            sel.appendChild(el('option', { value: p.provider, text: p.display_name || p.provider }));
          }
          sel.value = cur;
        }
        syncAiProviderDefaults();
      }

      renderAiStatusAndTables();
    } catch (err) {
      if (state.authenticated) showToast(err.message, 'error');
    }
  }

  async function handleCreateAiAccount(ev) {
    ev.preventDefault();
    const provIn = $('ai-new-provider');
    const labelIn = $('ai-new-label');
    const keyIn = $('ai-new-api-key');
    const baseIn = $('ai-new-base-url');
    const visIn = $('ai-new-vision-model');
    const reaIn = $('ai-new-reasoning-model');
    const actIn = $('ai-new-activate');
    const verIn = $('ai-new-verify');
    const btn = $('ai-create-btn');

    const rawApiKey = keyIn.value.trim();
    if (!rawApiKey) {
      showToast('Vui lòng nhập API Key.', 'warning');
      return;
    }

    if (btn) btn.disabled = true;
    try {
      await apiRequest('/api/v1/auth/providers/accounts', {
        method: 'POST',
        body: {
          provider: provIn.value,
          api_key: rawApiKey,
          label: labelIn.value.trim(),
          base_url: baseIn.value.trim(),
          vision_model: visIn.value.trim(),
          reasoning_model: reaIn.value.trim(),
          activate: actIn.checked,
          verify_live: verIn.checked,
        },
      });
      keyIn.value = '';
      labelIn.value = '';
      baseIn.value = '';
      visIn.value = '';
      reaIn.value = '';
      showToast('Đã lưu & mã hóa tài khoản AI thành công.', 'success');
      loadAiSubtab();
    } catch (err) {
      keyIn.value = '';
      showToast(err.message, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* --------------------------------------------------------------------------
   * Event Wiring & Bootstrap
   * -------------------------------------------------------------------------- */
  function bindEvents() {
    const loginForm = $('login-form');
    if (loginForm) loginForm.addEventListener('submit', handleLoginSubmit);

    const visBtn = $('toggle-token-vis-btn');
    if (visBtn) {
      visBtn.addEventListener('click', function () {
        const inp = $('admin-token-input');
        if (!inp) return;
        const showing = inp.type === 'text';
        inp.type = showing ? 'password' : 'text';
        visBtn.textContent = showing ? 'Hiện' : 'Ẩn';
      });
    }

    const themeBtn = $('theme-toggle-btn');
    if (themeBtn) themeBtn.addEventListener('click', toggleTheme);
    const loginThemeBtn = $('login-theme-btn');
    if (loginThemeBtn) loginThemeBtn.addEventListener('click', toggleTheme);

    const logoutBtn = $('logout-btn');
    if (logoutBtn) {
      logoutBtn.addEventListener('click', function () {
        lockToLoginGate('Bạn đã đăng xuất phiên quản trị.', 'info');
      });
    }

    const refreshBtn = $('refresh-current-btn');
    if (refreshBtn) refreshBtn.addEventListener('click', loadActiveModule);

    const openSb = $('sidebar-open-btn');
    const closeSb = $('sidebar-close-btn');
    const backdrop = $('sidebar-backdrop');
    if (openSb) openSb.addEventListener('click', openMobileSidebar);
    if (closeSb) closeSb.addEventListener('click', closeMobileSidebar);
    if (backdrop) backdrop.addEventListener('click', closeMobileSidebar);

    document.querySelectorAll('#sidebar-nav .nav-item').forEach(function (btn) {
      btn.addEventListener('click', function () {
        switchModule(btn.dataset.module);
      });
    });

    document.querySelectorAll('#data-subtabs .subtab').forEach(function (btn) {
      btn.addEventListener('click', function () {
        switchDataSubtab(btn.dataset.subtab);
      });
    });

    const ovSecBtn = $('ov-goto-security-btn');
    if (ovSecBtn) ovSecBtn.addEventListener('click', function () { switchModule('security'); });
    const ovAuditBtn = $('ov-goto-audit-btn');
    if (ovAuditBtn) ovAuditBtn.addEventListener('click', function () { switchModule('audit'); });
    const ovAiBtn = $('ov-goto-ai-btn');
    if (ovAiBtn) {
      ovAiBtn.addEventListener('click', function () {
        state.activeSubtab = 'ai';
        switchModule('data');
        switchDataSubtab('ai');
      });
    }

    const secForm = $('security-settings-form');
    if (secForm) secForm.addEventListener('submit', handleSaveSecuritySettings);

    const ipCreateForm = $('ip-rule-create-form');
    if (ipCreateForm) ipCreateForm.addEventListener('submit', handleCreateIpRule);

    const ipFilter = $('ip-filter-type');
    if (ipFilter) ipFilter.addEventListener('change', loadIpRules);

    const ipFillBtn = $('ip-fill-caller-btn');
    if (ipFillBtn) {
      ipFillBtn.addEventListener('click', function () {
        if (!state.callerIp) {
          showToast('Chưa xác định được IP quản trị hiện tại.', 'warning');
          return;
        }
        $('ip-new-cidr').value = state.callerIp;
        $('ip-new-type').value = 'allow';
        $('ip-new-label').value = 'IP Quản trị viên';
      });
    }

    const originForm = $('teacher-origin-form');
    if (originForm) {
      originForm.addEventListener('submit', function (ev) {
        ev.preventDefault();
        const raw = ($('teacher-origin-input') || {}).value || '';
        const norm = normalizeHttpOrigin(raw);
        if (!norm) {
          showToast('Vui lòng nhập URL hợp lệ (http:// hoặc https://).', 'error');
          return;
        }
        if (norm === window.location.origin) {
          showToast('Tên miền Giáo viên không nên trùng với tên miền Admin Portal.', 'warning');
          return;
        }
        saveTeacherOrigin(norm);
        showToast('Đã lưu tên miền Giáo viên: ' + norm, 'success');
      });
    }

    const detectOriginBtn = $('teacher-origin-detect-btn');
    if (detectOriginBtn) {
      detectOriginBtn.addEventListener('click', function () {
        detectTeacherOrigin(true);
      });
    }

    const keyCreateForm = $('key-create-form');
    if (keyCreateForm) keyCreateForm.addEventListener('submit', handleCreateAccessKey);

    const devCreateForm = $('device-create-form');
    if (devCreateForm) devCreateForm.addEventListener('submit', handleCreateDevice);

    const devFilterStatus = $('dev-filter-status');
    if (devFilterStatus) devFilterStatus.addEventListener('change', loadDevicesList);
    const devFilterKey = $('dev-filter-key');
    if (devFilterKey) devFilterKey.addEventListener('change', loadDevicesList);
    const devRevokeBtn = $('dev-revoke-all-btn');
    if (devRevokeBtn) devRevokeBtn.addEventListener('click', handleRevokeAllDevices);

    const auditAction = $('audit-filter-action');
    if (auditAction) auditAction.addEventListener('change', loadAuditModule);
    const auditLimit = $('audit-filter-limit');
    if (auditLimit) auditLimit.addEventListener('change', loadAuditModule);
    const auditRefresh = $('audit-refresh-btn');
    if (auditRefresh) auditRefresh.addEventListener('click', loadAuditModule);
    const auditClear = $('audit-clear-btn');
    if (auditClear) auditClear.addEventListener('click', handleClearAuditLogs);

    const subSearch = $('sub-search-input');
    if (subSearch) subSearch.addEventListener('input', renderSubmissionsTable);

    const subSelectAll = $('sub-select-all');
    if (subSelectAll) {
      subSelectAll.addEventListener('change', function () {
        state.selectedSubmissionIds.clear();
        if (subSelectAll.checked) {
          for (const s of state.submissions || []) {
            if (s.submission_id) state.selectedSubmissionIds.add(String(s.submission_id));
          }
        }
        renderSubmissionsTable();
      });
    }

    const subBulkBtn = $('sub-bulk-delete-btn');
    if (subBulkBtn) subBulkBtn.addEventListener('click', handleBulkDeleteSubmissions);

    const apkForm = $('apk-upload-form');
    if (apkForm) apkForm.addEventListener('submit', handleApkUploadSubmit);

    const aiProvSel = $('ai-new-provider');
    if (aiProvSel) aiProvSel.addEventListener('change', syncAiProviderDefaults);

    const aiForm = $('ai-account-create-form');
    if (aiForm) aiForm.addEventListener('submit', handleCreateAiAccount);

    const modalClose = $('modal-close-btn');
    if (modalClose) modalClose.addEventListener('click', closeModal);
    const modalOverlay = $('modal-overlay');
    if (modalOverlay) {
      modalOverlay.addEventListener('click', function (ev) {
        if (ev.target === modalOverlay) closeModal();
      });
    }
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') closeModal();
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    initTheme();
    bindEvents();
    initAuthFlow();
  });
})();
