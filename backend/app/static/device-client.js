/* EduMark AI v0.9.0 — Client Device Identity, Header Injection & Access Gate (E009/E010).
   Nạp sau theme.js trên index.html, mobile.html, install.html. */
(function () {
  'use strict';

  var LS_DEVICE_ID = 'edumark_device_id';
  var LS_ACCESS_KEY = 'edumark_access_key';
  var SS_ADMIN_TOKEN = 'edumark_admin_token';
  var DEVICE_ID_RE = /^[A-Za-z0-9._-]{6,80}$/;
  var memStore = {};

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
      nativeFetch('/api/v1/access/check?register=false', { headers: buildInjectedHeaders(null) })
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

  function buildInjectedHeaders(existingHeaders) {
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
    return headers;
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
        headers: buildInjectedHeaders(baseHeaders),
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
    decorateDownloadUrl: decorateDownloadUrl,
    registerCurrentDevice: registerCurrentDevice,
    openAccessGateModal: openAccessGateModal,
    closeAccessGateModal: closeAccessGateModal,
    getLastGateDetail: function () { return lastGateDetail; },
  };

  function autoRegisterOnReady() {
    // Trên cổng /install (chiếu mã QR / hướng dẫn cài đặt) không tự đăng ký chiếm slot thiết bị
    var p = (window.location && window.location.pathname) || '';
    if (p === '/install' || p.indexOf('/install/') === 0) return;
    registerCurrentDevice().catch(function () {});
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', autoRegisterOnReady);
  } else {
    setTimeout(autoRegisterOnReady, 0);
  }
})();
