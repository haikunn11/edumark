/* EduMark AI v1.3.0 — Client Device Identity, Scoped Personal AI Header Injection & Access Gate (E009/E010).
   Nạp sau theme.js trên index.html, mobile.html, install.html. */
(function () {
  'use strict';

  var LS_DEVICE_ID = 'edumark_device_id';
  var LS_ACCESS_KEY = 'edumark_access_key';
  var LS_USER_AI_CONFIG = 'edumark_user_ai_config';
  var SS_ADMIN_TOKEN = 'edumark_admin_token';
  var DEVICE_ID_RE = /^[A-Za-z0-9._-]{6,80}$/;
  var memStore = {};
  var lastAccessCheck = null;

  function safeGetLocal(key) {
    try {
      var val = window.localStorage.getItem(key);
      return val !== null ? val : '';
    } catch (e) {
      return memStore[key] || '';
    }
  }

  function safeSetLocal(key, val) {
    memStore[key] = val || '';
    try {
      if (val) window.localStorage.setItem(key, val);
      else window.localStorage.removeItem(key);
    } catch (e) { /* Safari Private / WebView restricted */ }
  }

  function safeGetSession(key) {
    try {
      var val = window.sessionStorage.getItem(key);
      return val !== null ? val : '';
    } catch (e) {
      return memStore['ss_' + key] || '';
    }
  }

  function safeSetSession(key, val) {
    memStore['ss_' + key] = val || '';
    try {
      if (val) window.sessionStorage.setItem(key, val);
      else window.sessionStorage.removeItem(key);
    } catch (e) { /* ignore */ }
  }

  function cookieSecureSuffix() {
    try {
      return (typeof window !== 'undefined' && window.location && window.location.protocol === 'https:') ? '; Secure' : '';
    } catch (e) {
      return '';
    }
  }

  function setCookie(name, value, maxAgeSec) {
    try {
      var sec = cookieSecureSuffix();
      if (!value) {
        document.cookie = name + '=; path=/; max-age=0; SameSite=Lax' + sec;
      } else {
        document.cookie = name + '=' + encodeURIComponent(value) + '; path=/; max-age=' + String(maxAgeSec || 31536000) + '; SameSite=Lax' + sec;
      }
    } catch (e) { /* ignore */ }
  }

  function setSessionCookie(name, value) {
    try {
      var sec = cookieSecureSuffix();
      if (!value) {
        document.cookie = name + '=; path=/; max-age=0; SameSite=Lax' + sec;
      } else {
        document.cookie = name + '=' + encodeURIComponent(value) + '; path=/; SameSite=Lax' + sec;
      }
    } catch (e) { /* ignore */ }
  }

  function generateHex16() {
    var hex = '';
    var i;
    if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
      var bytes = new Uint8Array(8);
      window.crypto.getRandomValues(bytes);
      for (i = 0; i < bytes.length; i++) {
        hex += ('0' + bytes[i].toString(16)).slice(-2);
      }
      return hex;
    }
    for (i = 0; i < 16; i++) {
      hex += Math.floor(Math.random() * 16).toString(16);
    }
    return hex;
  }

  function shouldPreserveQueryCredentialsInUrl() {
    var ua = (typeof navigator !== 'undefined' && navigator.userAgent) ? navigator.userAgent : '';
    if (!ua) return false;
    if (/Zalo|Messenger|FBAN|FBAV|TikTok|BytedanceWebview|musical_ly|Instagram/i.test(ua)) {
      return true;
    }
    var touchPts = (typeof navigator !== 'undefined' && navigator.maxTouchPoints) ? navigator.maxTouchPoints : 0;
    var isIos = /iPhone|iPad|iPod/i.test(ua) || (/Macintosh/i.test(ua) && touchPts > 1);
    if (isIos && /CriOS|FxiOS|EdgiOS|GSA|CocCoc/i.test(ua)) {
      return true;
    }
    return false;
  }

  // 1) Đọc ?did=...&akey=/key=/access_key= (từ APK Launcher, Zalo link hoặc iOS WebClip)
  function absorbQueryCredentials() {
    try {
      if (!window.location || !window.location.search) return;
      var params = new URLSearchParams(window.location.search);
      var hasSensitive = false;
      var isIosProfile = (params.get('from') === 'ios_profile');
      var qDid = (params.get('did') || '').trim();
      var rawKey = params.get('akey') || params.get('key') || params.get('access_key') || '';
      var qKey = String(rawKey).trim();

      if (qDid) {
        hasSensitive = true;
        if (DEVICE_ID_RE.test(qDid)) {
          if (!isIosProfile || !safeGetLocal(LS_DEVICE_ID)) {
            safeSetLocal(LS_DEVICE_ID, qDid);
          }
        }
        params.delete('did');
      }
      if (params.has('akey') || params.has('key') || params.has('access_key')) {
        hasSensitive = true;
        if (qKey) {
          if (!isIosProfile || !safeGetLocal(LS_ACCESS_KEY)) {
            safeSetLocal(LS_ACCESS_KEY, qKey.toUpperCase());
          }
        }
        params.delete('akey');
        params.delete('key');
        params.delete('access_key');
      }

      if (hasSensitive && !shouldPreserveQueryCredentialsInUrl() && window.history && typeof window.history.replaceState === 'function') {
        var rest = params.toString();
        var cleanUrl = window.location.pathname + (rest ? '?' + rest : '') + (window.location.hash || '');
        window.history.replaceState(null, '', cleanUrl);
      }
    } catch (e) { /* ignore */ }
  }

  function getDeviceId() {
    var did = (safeGetLocal(LS_DEVICE_ID) || '').trim();
    if (!DEVICE_ID_RE.test(did)) {
      did = 'dev_' + generateHex16();
      safeSetLocal(LS_DEVICE_ID, did);
    }
    setCookie('em_did', did, 31536000);
    return did;
  }

  function detectDeviceProfile() {
    var ua = (typeof navigator !== 'undefined' && navigator.userAgent) ? navigator.userAgent : '';
    var touchPts = (typeof navigator !== 'undefined' && navigator.maxTouchPoints) ? navigator.maxTouchPoints : 0;

    if (/iPad/i.test(ua) || (/Macintosh/i.test(ua) && touchPts > 1)) {
      return { name: 'iPad (iOS)', platform: 'ios' };
    }
    if (/iPhone|iPod/i.test(ua)) {
      return { name: 'iPhone (iOS)', platform: 'ios' };
    }
    if (/Samsung|SM-[A-Z0-9]+|SC-[A-Z0-9]+|GT-[A-Z0-9]+|SCH-|SGH-|SPH-|SamsungBrowser/i.test(ua)) {
      return { name: 'Samsung Android', platform: 'android' };
    }
    if (/Android/i.test(ua)) {
      return { name: 'Android', platform: 'android' };
    }
    if (/Windows|Win64|Win32/i.test(ua)) {
      return { name: 'Windows PC', platform: 'desktop' };
    }
    if (/Macintosh|Mac OS X/i.test(ua)) {
      return { name: 'Mac', platform: 'desktop' };
    }
    if (/Linux/i.test(ua)) {
      return { name: 'Linux PC', platform: 'desktop' };
    }
    return { name: 'Web Browser', platform: 'unknown' };
  }

  function getDeviceName() {
    return detectDeviceProfile().name;
  }

  function getPlatformCode() {
    return detectDeviceProfile().platform;
  }

  function toHeaderSafeDeviceName(name) {
    var raw = String(name || 'Web Browser').slice(0, 80);
    if (/^[\x20-\x7E]*$/.test(raw)) return raw;
    return encodeURIComponent(raw).slice(0, 80);
  }

  function getAccessKey() {
    var code = (safeGetLocal(LS_ACCESS_KEY) || '').trim().toUpperCase();
    return code;
  }

  function setAccessKey(code) {
    var clean = String(code || '').trim().toUpperCase();
    safeSetLocal(LS_ACCESS_KEY, clean);
    setCookie('em_akey', clean, clean ? 31536000 : 0);
    return clean;
  }

  function getAdminToken() {
    return (safeGetSession(SS_ADMIN_TOKEN) || '').trim();
  }

  function setAdminToken(token) {
    var clean = String(token || '').trim();
    safeSetSession(SS_ADMIN_TOKEN, clean);
    setSessionCookie('em_adm', clean);
    return clean;
  }

  function dispatchCustomEvent(name, detail) {
    try {
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        if (typeof CustomEvent === 'function') {
          window.dispatchEvent(new CustomEvent(name, { detail: detail }));
        } else if (document && typeof document.createEvent === 'function') {
          var ev = document.createEvent('CustomEvent');
          ev.initCustomEvent(name, false, false, detail);
          window.dispatchEvent(ev);
        }
      }
    } catch (e) { /* ignore */ }
  }

  function defaultUserAIConfig() {
    return {
      mode: 'server',
      provider: 'openrouter',
      auth_type: 'api_key',
      api_key: '',
      access_token: '',
      refresh_token: '',
      expires_at: '',
      base_url: '',
      vision_model: '',
      reasoning_model: '',
      label: '',
      account_email: '',
    };
  }

  function normalizeUserAIConfig(raw) {
    var base = defaultUserAIConfig();
    if (!raw || typeof raw !== 'object') return base;
    base.mode = raw.mode === 'personal' ? 'personal' : 'server';
    base.provider = String(raw.provider || 'openrouter').trim().toLowerCase() || 'openrouter';
    base.auth_type = raw.auth_type === 'oauth' ? 'oauth' : 'api_key';
    base.api_key = String(raw.api_key || '').trim();
    base.access_token = String(raw.access_token || '').trim();
    base.refresh_token = String(raw.refresh_token || '').trim();
    base.expires_at = String(raw.expires_at || '').trim();
    base.base_url = String(raw.base_url || '').trim();
    base.vision_model = String(raw.vision_model || '').trim();
    base.reasoning_model = String(raw.reasoning_model || '').trim();
    base.label = String(raw.label || '').trim();
    base.account_email = String(raw.account_email || '').trim();
    return base;
  }

  function getUserAIConfig() {
    var rawStr = safeGetLocal(LS_USER_AI_CONFIG);
    if (!rawStr) return defaultUserAIConfig();
    try {
      return normalizeUserAIConfig(JSON.parse(rawStr));
    } catch (e) {
      return defaultUserAIConfig();
    }
  }

  function setUserAIConfig(nextCfg) {
    var merged = normalizeUserAIConfig(Object.assign({}, getUserAIConfig(), nextCfg || {}));
    try {
      safeSetLocal(LS_USER_AI_CONFIG, JSON.stringify(merged));
    } catch (e) { /* ignore */ }
    dispatchCustomEvent('edumark:ai-config-changed', merged);
    return merged;
  }

  function clearUserAIConfig() {
    safeSetLocal(LS_USER_AI_CONFIG, '');
    var fresh = defaultUserAIConfig();
    dispatchCustomEvent('edumark:ai-config-changed', fresh);
    return fresh;
  }

  function isTokenExpiringSoon(expiresAtIso, leewaySeconds) {
    if (!expiresAtIso) return false;
    var ts = Date.parse(expiresAtIso);
    if (!isFinite(ts)) return false;
    var leewayMs = (Number(leewaySeconds) || 120) * 1000;
    return (Date.now() + leewayMs) >= ts;
  }

  function ensureFreshUserAIToken() {
    var cfg = getUserAIConfig();
    if (cfg.mode !== 'personal' || cfg.auth_type !== 'oauth' || !cfg.refresh_token) {
      return Promise.resolve({ ok: true, refreshed: false, config: cfg });
    }
    if (cfg.access_token && !isTokenExpiringSoon(cfg.expires_at, 120)) {
      return Promise.resolve({ ok: true, refreshed: false, config: cfg });
    }
    if (!nativeFetch) {
      return Promise.resolve({ ok: false, refreshed: false, error: 'Fetch unavailable', config: cfg });
    }
    var refreshHeaders = buildInjectedHeaders({ 'Content-Type': 'application/json' }, '/api/v1/auth/mobile/refresh');
    return nativeFetch('/api/v1/auth/mobile/refresh', {
      method: 'POST',
      headers: refreshHeaders,
      body: JSON.stringify({
        provider: cfg.provider || 'gemini',
        refresh_token: cfg.refresh_token,
      }),
    })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (!res.ok) {
            var msg = (data && data.detail && data.detail.message) || (data && data.message) || 'Không thể làm mới phiên đăng nhập AI.';
            return { ok: false, refreshed: false, status: res.status, error: msg, config: cfg };
          }
          var next = setUserAIConfig({
            access_token: data.access_token || cfg.access_token,
            refresh_token: data.refresh_token || cfg.refresh_token,
            expires_at: data.expires_at || cfg.expires_at,
            account_email: data.account_email || cfg.account_email,
          });
          return { ok: true, refreshed: true, config: next };
        });
      })
      .catch(function (err) {
        return { ok: false, refreshed: false, error: (err && err.message) || 'Lỗi mạng khi làm mới token', config: cfg };
      });
  }

  function isHeaderAsciiSafe(val) {
    return /^[\x20-\x7E]+$/.test(String(val || ''));
  }

  function isPersonalAIRoute(apiPath) {
    if (!apiPath) return false;
    return apiPath.indexOf('/api/v1/submissions/grade') === 0 ||
      apiPath.indexOf('/api/v1/submissions/reconstruct-geometry') === 0 ||
      apiPath.indexOf('/api/v1/exams/generate-') === 0;
  }

  function decorateDownloadUrl(url) {
    var raw = String(url || '').trim();
    if (!raw || raw === '#') return raw;
    var hashIdx = raw.indexOf('#');
    var hash = hashIdx !== -1 ? raw.slice(hashIdx) : '';
    var base = hashIdx !== -1 ? raw.slice(0, hashIdx) : raw;
    var sep = base.indexOf('?') !== -1 ? '&' : '?';
    return base + sep + 'did=' + encodeURIComponent(getDeviceId()) + '&akey=' + encodeURIComponent(getAccessKey()) + hash;
  }

  function syncCookiesNow() {
    getDeviceId();
    var ak = getAccessKey();
    if (ak) setCookie('em_akey', ak, 31536000);
    else setCookie('em_akey', '', 0);
    var adm = getAdminToken();
    if (adm) setSessionCookie('em_adm', adm);
  }

  function setTextIfExists(id, text) {
    var el = document.getElementById(id);
    if (el) el.textContent = text;
  }

  function setValueIfEmptyOrForced(id, val, force) {
    var el = document.getElementById(id);
    if (!el) return;
    if (force || !el.value) el.value = val || '';
  }

  var lastGateDetail = null;

  function openAccessGateModal(detail) {
    var info = (detail && typeof detail === 'object') ? detail : {};
    lastGateDetail = info;
    var isManual = Boolean(info.manual);
    var errCode = String(info.error_code || 'E010');
    var isIpBlock = !isManual && errCode === 'E009';
    var msg = info.message || (isManual
      ? 'Xem Mã thiết bị của máy hoặc nhập Mã truy cập được cấp.'
      : (isIpBlock
        ? 'Địa chỉ IP hiện tại không được phép truy cập hệ thống.'
        : 'Thiết bị chưa được cấp quyền hoặc đã vượt quá giới hạn số thiết bị cho phép.'));
    var clientIp = info.client_ip || 'Đang xác định...';
    var devId = info.device_id || getDeviceId();
    var devName = getDeviceName();
    var slotText = (info.active_devices !== undefined && info.max_devices !== undefined && info.max_devices !== null)
      ? (String(info.active_devices) + ' / ' + String(info.max_devices) + ' thiết bị')
      : '';

    // Desktop modal (#access-gate-modal)
    var deskModal = document.getElementById('access-gate-modal');
    if (deskModal) {
      var deskCodeEl = document.getElementById('gate-error-code');
      if (deskCodeEl) {
        deskCodeEl.className = isManual
          ? 'em-chip em-chip-green !h-6 !text-[11px] font-mono'
          : 'em-chip em-chip-magenta !h-6 !text-[11px] font-mono';
      }
      setTextIfExists(
        'gate-error-code',
        isManual
          ? 'THIẾT BỊ & MÃ TRUY CẬP'
          : (isIpBlock ? 'E009 · CHẶN ĐỊA CHỈ IP' : 'E010 · GIỚI HẠN THIẾT BỊ / MÃ TRUY CẬP')
      );
      setTextIfExists(
        'gate-error-title',
        isManual
          ? 'Thông tin Thiết bị & Mã truy cập'
          : (isIpBlock ? 'Địa chỉ IP của bạn đang bị hạn chế' : 'Cần xác thực Mã truy cập hoặc cấp quyền thiết bị')
      );
      setTextIfExists('gate-error-message', msg);
      setTextIfExists('gate-client-ip', clientIp);
      setTextIfExists('gate-device-id', devId);
      setTextIfExists('gate-device-name', devName);
      var slotWrap = document.getElementById('gate-slot-pill');
      if (slotWrap) {
        slotWrap.textContent = slotText ? ('Slot: ' + slotText) : '';
        slotWrap.classList.toggle('hidden', !slotText);
      }
      setValueIfEmptyOrForced('gate-access-key-input', getAccessKey(), false);
      setValueIfEmptyOrForced('gate-admin-token-input', getAdminToken(), false);
      var feedback = document.getElementById('gate-feedback-msg');
      if (feedback) feedback.classList.add('hidden');
      deskModal.classList.remove('hidden');
    }

    // Mobile modal (#mob-access-gate-modal)
    var mobModal = document.getElementById('mob-access-gate-modal');
    if (mobModal) {
      var mobIcoEl = document.getElementById('mob-gate-ico');
      if (mobIcoEl) {
        mobIcoEl.className = isManual ? 'em-ico sm em-i-green' : 'em-ico sm em-i-magenta';
      }
      var mobCodeEl = document.getElementById('mob-gate-error-code');
      if (mobCodeEl) {
        mobCodeEl.className = isManual
          ? 'em-chip em-chip-green !h-5 !px-2 !text-[10px] font-mono'
          : 'em-chip em-chip-magenta !h-5 !px-2 !text-[10px] font-mono';
      }
      setTextIfExists(
        'mob-gate-error-code',
        isManual ? 'Thiết bị & Mã truy cập' : (isIpBlock ? 'E009 · Chặn IP' : 'E010 · Giới hạn thiết bị')
      );
      setTextIfExists(
        'mob-gate-title',
        isManual ? 'Thông tin Thiết bị & Mã truy cập' : 'Xác thực Thiết bị & Mã truy cập'
      );
      setTextIfExists('mob-gate-error-message', msg);
      setTextIfExists('mob-gate-client-ip', clientIp);
      setTextIfExists('mob-gate-device-id', devId);
      setTextIfExists('mob-gate-device-name', devName);
      var mobSlot = document.getElementById('mob-gate-slot-pill');
      if (mobSlot) {
        mobSlot.textContent = slotText ? ('Đang dùng: ' + slotText) : '';
        mobSlot.classList.toggle('hidden', !slotText);
      }
      setValueIfEmptyOrForced('mob-gate-access-key-input', getAccessKey(), false);
      setValueIfEmptyOrForced('mob-gate-admin-token-input', getAdminToken(), false);
      var mobFb = document.getElementById('mob-gate-feedback-msg');
      if (mobFb) mobFb.classList.add('hidden');
      mobModal.classList.remove('hidden');
    }

    // Nếu thiếu client_ip trong response 403, hỏi nhẹ /api/v1/access/check?register=false để điền IP thực
    if (!info.client_ip && nativeFetch) {
      nativeFetch('/api/v1/access/check?register=false', { headers: buildInjectedHeaders(null, '/api/v1/access/check') })
        .then(function (r) { return r.json(); })
        .then(function (chk) {
          if (chk && chk.client_ip) {
            setTextIfExists('gate-client-ip', chk.client_ip);
            setTextIfExists('mob-gate-client-ip', chk.client_ip);
          }
          if (chk && chk.active_devices !== undefined && chk.max_devices) {
            var sTxt = String(chk.active_devices) + ' / ' + String(chk.max_devices) + ' thiết bị';
            var sw = document.getElementById('gate-slot-pill');
            if (sw) { sw.textContent = 'Slot: ' + sTxt; sw.classList.remove('hidden'); }
            var msw = document.getElementById('mob-gate-slot-pill');
            if (msw) { msw.textContent = 'Đang dùng: ' + sTxt; msw.classList.remove('hidden'); }
          }
        })
        .catch(function () {});
    }
  }

  function closeAccessGateModal() {
    var deskModal = document.getElementById('access-gate-modal');
    if (deskModal) deskModal.classList.add('hidden');
    var mobModal = document.getElementById('mob-access-gate-modal');
    if (mobModal) mobModal.classList.add('hidden');
  }

  function resolveSameOriginApiPath(input) {
    try {
      var rawUrl = '';
      if (typeof input === 'string') {
        rawUrl = input;
      } else if (typeof URL !== 'undefined' && input instanceof URL) {
        rawUrl = input.href;
      } else if (input && typeof input.url === 'string') {
        rawUrl = input.url;
      }
      if (!rawUrl) return null;
      var parsed = new URL(rawUrl, window.location.origin);
      if (parsed.origin !== window.location.origin) return null;
      if (parsed.pathname.indexOf('/api/') !== 0) return null;
      return parsed.pathname;
    } catch (e) {
      return null;
    }
  }

  function buildInjectedHeaders(existingHeaders, apiPath) {
    var headers = new Headers(existingHeaders || undefined);
    if (!headers.has('X-Device-Id')) {
      headers.set('X-Device-Id', getDeviceId());
    }
    if (!headers.has('X-Device-Name')) {
      headers.set('X-Device-Name', toHeaderSafeDeviceName(getDeviceName()));
    }
    var akey = getAccessKey();
    if (akey && !headers.has('X-Access-Key')) {
      headers.set('X-Access-Key', akey);
    }
    var adminTok = getAdminToken();
    if (adminTok && !headers.has('X-Admin-Token')) {
      headers.set('X-Admin-Token', adminTok);
    }
    // Chỉ gắn header AI cá nhân đồng bộ cho đúng route chấm bài / sinh đề cùng origin
    if (isPersonalAIRoute(apiPath)) {
      var aiCfg = getUserAIConfig();
      if (aiCfg.mode === 'personal' && aiCfg.provider) {
        var userKey = aiCfg.auth_type === 'oauth'
          ? (aiCfg.access_token || aiCfg.api_key)
          : (aiCfg.api_key || aiCfg.access_token);
        if (userKey || aiCfg.provider === 'custom') {
          if (!headers.has('X-User-AI-Provider') && isHeaderAsciiSafe(aiCfg.provider)) {
            headers.set('X-User-AI-Provider', aiCfg.provider);
          }
          if (!headers.has('X-User-AI-Auth-Type')) {
            headers.set('X-User-AI-Auth-Type', aiCfg.auth_type === 'oauth' ? 'oauth' : 'api_key');
          }
          if (userKey && !headers.has('X-User-AI-Key') && isHeaderAsciiSafe(userKey)) {
            headers.set('X-User-AI-Key', userKey);
          }
          if (aiCfg.base_url && !headers.has('X-User-AI-Base-Url') && isHeaderAsciiSafe(aiCfg.base_url)) {
            headers.set('X-User-AI-Base-Url', aiCfg.base_url);
          }
          if (aiCfg.vision_model && !headers.has('X-User-AI-Vision-Model') && isHeaderAsciiSafe(aiCfg.vision_model)) {
            headers.set('X-User-AI-Vision-Model', aiCfg.vision_model);
          }
          if (aiCfg.reasoning_model && !headers.has('X-User-AI-Reasoning-Model') && isHeaderAsciiSafe(aiCfg.reasoning_model)) {
            headers.set('X-User-AI-Reasoning-Model', aiCfg.reasoning_model);
          }
        }
      }
    }
    return headers;
  }

  function getInjectedHeadersForPath(apiPath) {
    var resolved = resolveSameOriginApiPath(apiPath) || (typeof apiPath === 'string' ? apiPath : '');
    var headers = buildInjectedHeaders(null, resolved);
    var out = {};
    if (headers && typeof headers.forEach === 'function') {
      headers.forEach(function (val, key) {
        out[key] = val;
      });
    } else if (headers && headers._map && typeof headers._map.forEach === 'function') {
      headers._map.forEach(function (val, key) {
        out[key] = val;
      });
    }
    return out;
  }

  var nativeFetch = (typeof window !== 'undefined' && typeof window.fetch === 'function')
    ? window.fetch.bind(window)
    : null;

  if (nativeFetch) {
    window.fetch = function (input, init) {
      var apiPath = resolveSameOriginApiPath(input);
      if (!apiPath) {
        return nativeFetch(input, init);
      }

      var baseHeaders = (init && init.headers)
        ? init.headers
        : ((typeof Request !== 'undefined' && input instanceof Request) ? input.headers : undefined);
      var mergedInit = Object.assign({}, init || {}, {
        headers: buildInjectedHeaders(baseHeaders, apiPath),
      });

      return nativeFetch(input, mergedInit).then(function (res) {
        if (res && res.status === 403 && apiPath.indexOf('/api/v1/admin/') !== 0) {
          try {
            res.clone().json().then(function (body) {
              var detail = (body && body.detail && typeof body.detail === 'object') ? body.detail : body;
              if (detail && (detail.error_code === 'E009' || detail.error_code === 'E010')) {
                openAccessGateModal(detail);
              }
            }).catch(function () {});
          } catch (e) { /* ignore clone error */ }
        }
        return res;
      });
    };
  }

  function probeAccessStatus() {
    syncCookiesNow();
    if (!nativeFetch) {
      return Promise.resolve({ ok: false, status: 0, data: null });
    }
    return nativeFetch('/api/v1/access/check?register=false', {
      method: 'GET',
      cache: 'no-store',
      headers: buildInjectedHeaders(null, '/api/v1/access/check'),
    })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (raw) {
          var data = (raw && raw.detail && typeof raw.detail === 'object') ? raw.detail : raw;
          lastAccessCheck = data || null;
          dispatchCustomEvent('edumark:access-checked', data || {});
          return { ok: res.ok, status: res.status, data: data };
        });
      })
      .catch(function (err) {
        return { ok: false, status: 0, data: null, error: err && err.message ? err.message : 'Network error' };
      });
  }

  function registerCurrentDevice(optionalAccessKey) {
    if (typeof optionalAccessKey === 'string') {
      setAccessKey(optionalAccessKey);
    } else {
      syncCookiesNow();
    }
    if (!window.fetch) {
      return Promise.resolve({ ok: false, status: 0, data: null });
    }
    var payload = {
      device_id: getDeviceId(),
      device_name: getDeviceName(),
      platform: getPlatformCode(),
      access_key: getAccessKey(),
    };
    return window.fetch('/api/v1/access/register-device', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          var normalized = (data && data.detail && typeof data.detail === 'object') ? data.detail : data;
          if (normalized && typeof normalized === 'object') {
            lastAccessCheck = normalized;
            dispatchCustomEvent('edumark:access-checked', normalized);
          }
          return { ok: res.ok, status: res.status, data: data };
        });
      })
      .catch(function (err) {
        return { ok: false, status: 0, error: err && err.message ? err.message : 'Network error' };
      });
  }

  // Khởi tạo ngay khi nạp script
  absorbQueryCredentials();
  syncCookiesNow();

  window.EduMarkAccess = {
    getDeviceId: getDeviceId,
    getDeviceName: getDeviceName,
    getPlatform: getPlatformCode,
    getAccessKey: getAccessKey,
    setAccessKey: setAccessKey,
    getAdminToken: getAdminToken,
    setAdminToken: setAdminToken,
    getUserAIConfig: getUserAIConfig,
    setUserAIConfig: setUserAIConfig,
    clearUserAIConfig: clearUserAIConfig,
    ensureFreshUserAIToken: ensureFreshUserAIToken,
    getInjectedHeadersForPath: getInjectedHeadersForPath,
    decorateDownloadUrl: decorateDownloadUrl,
    probeAccessStatus: probeAccessStatus,
    registerCurrentDevice: registerCurrentDevice,
    openAccessGateModal: openAccessGateModal,
    closeAccessGateModal: closeAccessGateModal,
    getLastGateDetail: function () { return lastGateDetail; },
    getLastAccessCheck: function () { return lastAccessCheck; },
  };

  function autoRegisterOnReady() {
    // Trên cổng /install (chiếu mã QR / hướng dẫn cài đặt) không tự đăng ký chiếm slot thiết bị
    var p = (window.location && window.location.pathname) || '';
    if (p === '/install' || p.indexOf('/install/') === 0) return;
    // Thăm dò không ghi SQLite trước; chỉ gọi register-device khi server bật giới hạn hoặc máy đang có Access Key
    probeAccessStatus().then(function (res) {
      var chk = res && res.data;
      var shouldRegister = Boolean(chk && (chk.device_limit_enabled || chk.require_access_key)) || Boolean(getAccessKey());
      if (shouldRegister) {
        registerCurrentDevice().catch(function () {});
      }
    }).catch(function () {});
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', autoRegisterOnReady);
  } else {
    setTimeout(autoRegisterOnReady, 0);
  }
})();
