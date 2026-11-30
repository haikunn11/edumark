(function () {
  if (window.__edumarkAuthLoaded) return;
  window.__edumarkAuthLoaded = true;

  const IDB_NAME = 'edumark_auth_db';
  const IDB_STORE = 'kv';
  const DEVICE_KEY = 'edumark.device_id';
  const CSRF_SS_KEY = 'edumark_csrf_token';

  let currentUser = null;
  let csrfToken = sessionStorage.getItem(CSRF_SS_KEY) || '';
  let deferredInstallPrompt = null;

  function uuidv4() {
    if (crypto && crypto.randomUUID) return crypto.randomUUID();
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
      const r = (Math.random() * 16) | 0;
      const v = c === 'x' ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  }

  function openIdb() {
    return new Promise((resolve, reject) => {
      if (!window.indexedDB) return reject(new Error('No IndexedDB'));
      const req = indexedDB.open(IDB_NAME, 1);
      req.onupgradeneeded = () => {
        if (!req.result.objectStoreNames.contains(IDB_STORE)) {
          req.result.createObjectStore(IDB_STORE);
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  async function getOrCreateDeviceId() {
    try {
      const idb = await openIdb();
      const existing = await new Promise((resolve) => {
        const tx = idb.transaction(IDB_STORE, 'readonly');
        const g = tx.objectStore(IDB_STORE).get(DEVICE_KEY);
        g.onsuccess = () => resolve(g.result || null);
        g.onerror = () => resolve(null);
      });
      if (existing) return existing;
      const fresh = uuidv4();
      await new Promise((resolve) => {
        const tx = idb.transaction(IDB_STORE, 'readwrite');
        tx.objectStore(IDB_STORE).put(fresh, DEVICE_KEY);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
      });
      return fresh;
    } catch {
      if (!window.__memDeviceId) window.__memDeviceId = uuidv4();
      return window.__memDeviceId;
    }
  }

  function detectDeviceLabel() {
    const ua = navigator.userAgent || '';
    const os = /Android/i.test(ua) ? 'Android' : /iPhone|iPad/i.test(ua) ? 'iOS' : /Windows/i.test(ua) ? 'Windows' : /Mac/i.test(ua) ? 'macOS' : 'Linux';
    const br = /Edg\//i.test(ua) ? 'Edge' : /Chrome\//i.test(ua) ? 'Chrome' : /Safari\//i.test(ua) ? 'Safari' : /Firefox\//i.test(ua) ? 'Firefox' : 'Browser';
    return `${os} · ${br}`;
  }

  // Patch fetch để tự gắn X-CSRF-Token và bắt 401
  const origFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const opts = Object.assign({}, init || {});
    const urlStr = typeof input === 'string' ? input : (input && input.url) || '';
    const method = (opts.method || 'GET').toUpperCase();
    const isApi = urlStr.startsWith('/api/') || urlStr.includes('/api/v1/');

    if (isApi && ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method) && csrfToken) {
      const headers = new Headers(opts.headers || {});
      if (!headers.has('X-CSRF-Token')) headers.set('X-CSRF-Token', csrfToken);
      opts.headers = headers;
    }

    const resp = await origFetch(input, opts);
    if (resp.status === 401 && isApi && !urlStr.includes('/api/v1/auth/login')) {
      currentUser = null;
      renderAuthBar();
      showAuthModal('login');
    }
    return resp;
  };

  function el(id) {
    return document.getElementById(id);
  }

  function ensureStylesAndShell() {
    if (el('em-auth-root')) return;
    const wrap = document.createElement('div');
    wrap.id = 'em-auth-root';
    wrap.innerHTML = `
      <div id="em-auth-bar" style="position:fixed;bottom:14px;right:14px;z-index:9990;display:flex;align-items:center;gap:6px;background:rgba(15,23,42,0.92);color:#e2e8f0;border:1px solid rgba(99,102,241,0.4);border-radius:999px;padding:6px 12px;font-size:12px;backdrop-filter:blur(8px);box-shadow:0 8px 24px rgba(0,0,0,0.35);">
        <span id="em-auth-user-label">Chưa đăng nhập</span>
        <button type="button" id="em-btn-login" style="background:#4f46e5;color:#fff;border:none;border-radius:999px;padding:4px 10px;cursor:pointer;font-weight:600;">Đăng nhập</button>
        <button type="button" id="em-btn-devices" style="display:none;background:#1e293b;color:#cbd5e1;border:1px solid #334155;border-radius:999px;padding:4px 9px;cursor:pointer;">Thiết bị</button>
        <button type="button" id="em-btn-pwd" style="display:none;background:#1e293b;color:#cbd5e1;border:1px solid #334155;border-radius:999px;padding:4px 9px;cursor:pointer;">Đổi MK</button>
        <button type="button" id="em-btn-admin" style="display:none;background:#0f766e;color:#fff;border:none;border-radius:999px;padding:4px 9px;cursor:pointer;font-weight:600;">Quản trị</button>
        <button type="button" id="em-btn-pwa" style="background:#334155;color:#f8fafc;border:none;border-radius:999px;padding:4px 9px;cursor:pointer;">Cài App</button>
        <button type="button" id="em-btn-logout" style="display:none;background:#991b1b;color:#fff;border:none;border-radius:999px;padding:4px 9px;cursor:pointer;">Thoát</button>
      </div>

      <div id="em-auth-modal" style="display:none;position:fixed;inset:0;z-index:9999;background:rgba(2,6,23,0.75);backdrop-filter:blur(4px);align-items:center;justify-content:center;padding:16px;">
        <div style="background:#0f172a;color:#f1f5f9;border:1px solid #334155;border-radius:16px;max-width:680px;width:100%;max-height:90vh;overflow:auto;padding:20px;box-shadow:0 20px 50px rgba(0,0,0,0.6);">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
            <h3 id="em-modal-title" style="margin:0;font-size:17px;font-weight:700;">EduMark AI</h3>
            <button type="button" id="em-modal-close" style="background:transparent;color:#94a3b8;border:none;font-size:20px;cursor:pointer;">&times;</button>
          </div>
          <div id="em-modal-body"></div>
        </div>
      </div>
    `;
    document.body.appendChild(wrap);

    el('em-modal-close').onclick = () => {
      if (currentUser && currentUser.must_change_password) return;
      el('em-auth-modal').style.display = 'none';
    };
    el('em-btn-login').onclick = () => showAuthModal('login');
    el('em-btn-pwd').onclick = () => showAuthModal('password');
    el('em-btn-devices').onclick = () => showAuthModal('devices');
    el('em-btn-admin').onclick = () => showAuthModal('admin');
    el('em-btn-pwa').onclick = () => showAuthModal('pwa');
    el('em-btn-logout').onclick = async () => {
      await fetch('/api/v1/auth/logout', { method: 'POST' });
      csrfToken = '';
      sessionStorage.removeItem(CSRF_SS_KEY);
      currentUser = null;
      renderAuthBar();
      showAuthModal('login');
    };
  }

  function renderAuthBar() {
    ensureStylesAndShell();
    const lbl = el('em-auth-user-label');
    const bLogin = el('em-btn-login');
    const bDev = el('em-btn-devices');
    const bPwd = el('em-btn-pwd');
    const bAdmin = el('em-btn-admin');
    const bLogout = el('em-btn-logout');

    if (currentUser) {
      lbl.textContent = `${currentUser.display_name} (${currentUser.role})`;
      bLogin.style.display = 'none';
      bDev.style.display = 'inline-block';
      bPwd.style.display = 'inline-block';
      bLogout.style.display = 'inline-block';
      bAdmin.style.display = currentUser.role === 'admin' ? 'inline-block' : 'none';
    } else {
      lbl.textContent = 'Chưa đăng nhập';
      bLogin.style.display = 'inline-block';
      bDev.style.display = 'none';
      bPwd.style.display = 'none';
      bAdmin.style.display = 'none';
      bLogout.style.display = 'none';
    }
  }

  function msgText(errPayload, fallback) {
    if (errPayload && errPayload.detail && errPayload.detail.message) return errPayload.detail.message;
    if (errPayload && typeof errPayload.detail === 'string') return errPayload.detail;
    return fallback;
  }

  async function showAuthModal(tab) {
    ensureStylesAndShell();
    const modal = el('em-auth-modal');
    const title = el('em-modal-title');
    const body = el('em-modal-body');
    modal.style.display = 'flex';

    if (tab === 'login') {
      title.textContent = 'Đăng nhập EduMark AI';
      body.innerHTML = `
        <form id="em-login-form" style="display:flex;flex-direction:column;gap:10px;">
          <label style="font-size:13px;">Email<input id="em-login-email" type="email" required style="width:100%;margin-top:4px;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#fff;"/></label>
          <label style="font-size:13px;">Mật khẩu<input id="em-login-pass" type="password" required style="width:100%;margin-top:4px;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#fff;"/></label>
          <div id="em-login-err" style="color:#fca5a5;font-size:13px;min-height:18px;"></div>
          <button type="submit" style="background:#4f46e5;color:#fff;border:none;border-radius:8px;padding:10px;font-weight:600;cursor:pointer;">Đăng nhập</button>
        </form>
      `;
      el('em-login-form').onsubmit = async (e) => {
        e.preventDefault();
        el('em-login-err').textContent = '';
        const device_id = await getOrCreateDeviceId();
        const resp = await origFetch('/api/v1/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            email: el('em-login-email').value,
            password: el('em-login-pass').value,
            device_id,
            device_label: detectDeviceLabel(),
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          el('em-login-err').textContent = msgText(data, 'Đăng nhập thất bại.');
          return;
        }
        csrfToken = data.csrf_token || '';
        sessionStorage.setItem(CSRF_SS_KEY, csrfToken);
        currentUser = data.user;
        renderAuthBar();
        if (currentUser.must_change_password) {
          showAuthModal('password');
        } else {
          modal.style.display = 'none';
        }
      };
      return;
    }

    if (tab === 'password') {
      title.textContent = currentUser && currentUser.must_change_password ? 'Bắt buộc đổi mật khẩu lần đầu' : 'Đổi mật khẩu';
      body.innerHTML = `
        <form id="em-pwd-form" style="display:flex;flex-direction:column;gap:10px;">
          <p style="margin:0;font-size:12px;color:#94a3b8;">Mật khẩu mới dài 12–128 ký tự, gồm chữ hoa, chữ thường, chữ số và ký tự đặc biệt.</p>
          <label style="font-size:13px;">Mật khẩu hiện tại<input id="em-pwd-old" type="password" required style="width:100%;margin-top:4px;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#fff;"/></label>
          <label style="font-size:13px;">Mật khẩu mới<input id="em-pwd-new" type="password" required style="width:100%;margin-top:4px;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#fff;"/></label>
          <div id="em-pwd-err" style="color:#fca5a5;font-size:13px;min-height:18px;"></div>
          <button type="submit" style="background:#4f46e5;color:#fff;border:none;border-radius:8px;padding:10px;font-weight:600;cursor:pointer;">Cập nhật mật khẩu</button>
        </form>
      `;
      el('em-pwd-form').onsubmit = async (e) => {
        e.preventDefault();
        el('em-pwd-err').textContent = '';
        const resp = await fetch('/api/v1/auth/password', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            current_password: el('em-pwd-old').value,
            new_password: el('em-pwd-new').value,
          }),
        });
        if (!resp.ok) {
          const data = await resp.json().catch(() => ({}));
          el('em-pwd-err').textContent = msgText(data, 'Không thể đổi mật khẩu.');
          return;
        }
        if (currentUser) currentUser.must_change_password = false;
        modal.style.display = 'none';
      };
      return;
    }

    if (tab === 'devices') {
      title.textContent = 'Thiết bị đã đăng nhập';
      body.innerHTML = '<div style="font-size:13px;color:#94a3b8;">Đang tải...</div>';
      const resp = await fetch('/api/v1/auth/devices');
      const data = await resp.json().catch(() => ({ devices: [], max_devices: 3, active_count: 0 }));
      if (!resp.ok) {
        body.innerHTML = `<div style="color:#fca5a5;">${msgText(data, 'Không tải được danh sách thiết bị.')}</div>`;
        return;
      }
      const rows = data.devices.map((d) => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 10px;background:#1e293b;border-radius:8px;margin-bottom:6px;">
          <div>
            <div style="font-size:13px;font-weight:600;">${d.label} ${d.current ? '<span style="color:#34d399;font-size:11px;">(Thiết bị này)</span>' : ''}</div>
            <div style="font-size:11px;color:#94a3b8;">ID: ${d.device_id} · Hoạt động: ${d.last_seen_at}</div>
          </div>
          <button type="button" data-dev="${d.device_id}" class="em-revoke-own" style="background:#991b1b;color:#fff;border:none;border-radius:6px;padding:5px 9px;font-size:12px;cursor:pointer;">Thu hồi</button>
        </div>
      `).join('');
      body.innerHTML = `
        <p style="margin-top:0;font-size:13px;color:#cbd5e1;">Đang dùng ${data.active_count} / ${data.max_devices} thiết bị.</p>
        ${rows || '<div style="color:#94a3b8;">Chưa có thiết bị nào.</div>'}
      `;
      body.querySelectorAll('.em-revoke-own').forEach((btn) => {
        btn.onclick = async () => {
          const did = btn.getAttribute('data-dev');
          if (!confirm(`Thu hồi quyền truy cập của thiết bị ${did}?`)) return;
          const r = await fetch(`/api/v1/auth/devices/${did}`, { method: 'DELETE' });
          if (r.ok) showAuthModal('devices');
        };
      });
      return;
    }

    if (tab === 'admin') {
      title.textContent = 'Quản trị tài khoản & Truy cập';
      body.innerHTML = '<div style="font-size:13px;color:#94a3b8;">Đang tải danh sách tài khoản...</div>';
      const resp = await fetch('/api/v1/admin/users?limit=50');
      const data = await resp.json().catch(() => ({ users: [] }));
      if (!resp.ok) {
        body.innerHTML = `<div style="color:#fca5a5;">${msgText(data, 'Không có quyền quản trị.')}</div>`;
        return;
      }
      const listHtml = data.users.map((u) => `
        <div style="padding:10px;background:#1e293b;border:1px solid #334155;border-radius:10px;margin-bottom:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div>
              <strong style="font-size:13px;">${u.display_name}</strong> <span style="font-size:12px;color:#94a3b8;">(${u.email})</span>
              <div style="font-size:11px;color:#cbd5e1;">Role: ${u.role} · Trạng thái: ${u.status} · Thiết bị: ${u.active_devices}/${u.max_devices}</div>
            </div>
            <div style="display:flex;gap:6px;">
              <button type="button" data-uid="${u.user_id}" class="em-adm-ip" style="background:#334155;color:#fff;border:none;border-radius:6px;padding:4px 8px;font-size:12px;cursor:pointer;">IP Allowlist</button>
              <button type="button" data-uid="${u.user_id}" class="em-adm-dev" style="background:#334155;color:#fff;border:none;border-radius:6px;padding:4px 8px;font-size:12px;cursor:pointer;">Thiết bị</button>
              <button type="button" data-uid="${u.user_id}" class="em-adm-disable" style="background:#991b1b;color:#fff;border:none;border-radius:6px;padding:4px 8px;font-size:12px;cursor:pointer;">Khóa</button>
            </div>
          </div>
        </div>
      `).join('');
      body.innerHTML = `
        <form id="em-adm-create" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px;padding:10px;background:#1e293b;border-radius:10px;">
          <input id="em-cu-email" type="email" placeholder="Email giáo viên" required style="padding:7px;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fff;"/>
          <input id="em-cu-name" type="text" placeholder="Họ tên" required style="padding:7px;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fff;"/>
          <input id="em-cu-pass" type="password" placeholder="Mật khẩu tạm (>=12 ký tự)" required style="padding:7px;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fff;"/>
          <input id="em-cu-max" type="number" min="1" max="20" value="3" placeholder="Max thiết bị" style="padding:7px;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#fff;"/>
          <div id="em-adm-msg" style="grid-column:span 2;font-size:12px;color:#fca5a5;"></div>
          <button type="submit" style="grid-column:span 2;background:#0f766e;color:#fff;border:none;border-radius:8px;padding:8px;font-weight:600;cursor:pointer;">+ Tạo tài khoản giáo viên</button>
        </form>
        <div>${listHtml}</div>
      `;
      el('em-adm-create').onsubmit = async (e) => {
        e.preventDefault();
        const r = await fetch('/api/v1/admin/users', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            email: el('em-cu-email').value,
            display_name: el('em-cu-name').value,
            role: 'teacher',
            temporary_password: el('em-cu-pass').value,
            max_devices: Number(el('em-cu-max').value || 3),
          }),
        });
        if (!r.ok) {
          const d = await r.json().catch(() => ({}));
          el('em-adm-msg').textContent = msgText(d, 'Tạo tài khoản thất bại.');
          return;
        }
        showAuthModal('admin');
      };
      body.querySelectorAll('.em-adm-disable').forEach((btn) => {
        btn.onclick = async () => {
          const uid = btn.getAttribute('data-uid');
          if (!confirm('Vô hiệu hóa tài khoản này và thu hồi mọi phiên?')) return;
          const r = await fetch(`/api/v1/admin/users/${uid}`, { method: 'DELETE' });
          if (r.ok) showAuthModal('admin');
          else {
            const d = await r.json().catch(() => ({}));
            alert(msgText(d, 'Không thể khóa tài khoản.'));
          }
        };
      });
      body.querySelectorAll('.em-adm-ip').forEach((btn) => {
        btn.onclick = async () => {
          const uid = btn.getAttribute('data-uid');
          const cur = await (await fetch(`/api/v1/admin/users/${uid}`)).json();
          const raw = prompt('Nhập các dải CIDR cách nhau bởi dấu phẩy (để trống = không giới hạn IP):', (cur.allowed_cidrs || []).join(', '));
          if (raw === null) return;
          const cidrs = raw.split(',').map((s) => s.trim()).filter(Boolean);
          const r = await fetch(`/api/v1/admin/users/${uid}/ip-policy`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ allowed_cidrs: cidrs }),
          });
          if (!r.ok) alert(msgText(await r.json().catch(() => ({})), 'Lỗi cập nhật IP allowlist.'));
          else showAuthModal('admin');
        };
      });
      body.querySelectorAll('.em-adm-dev').forEach((btn) => {
        btn.onclick = async () => {
          const uid = btn.getAttribute('data-uid');
          const d = await (await fetch(`/api/v1/admin/users/${uid}/devices`)).json();
          const lines = (d.devices || []).map((x) => `${x.label} (${x.device_id})`).join('\n');
          const did = prompt(`Thiết bị đang hoạt động (${d.active_count}/${d.max_devices}):\n${lines || '(Trống)'}\n\nNhập device_id để thu hồi (hoặc Cancel):`);
          if (!did) return;
          const r = await fetch(`/api/v1/admin/users/${uid}/devices/${did.trim()}`, { method: 'DELETE' });
          if (!r.ok) alert('Không thu hồi được thiết bị.');
          else showAuthModal('admin');
        };
      });
      return;
    }

    if (tab === 'pwa') {
      title.textContent = 'Cài đặt ứng dụng EduMark AI (PWA)';
      const isHttps = location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1';
      body.innerHTML = `
        <div style="font-size:13px;line-height:1.6;color:#cbd5e1;">
          ${!isHttps ? '<div style="padding:10px;background:#7f1d1d;color:#fecaca;border-radius:8px;margin-bottom:10px;">Cảnh báo: Kết nối hiện tại chưa dùng HTTPS. Trình duyệt yêu cầu HTTPS để cài đặt PWA và mở camera.</div>' : ''}
          ${deferredInstallPrompt ? '<button type="button" id="em-pwa-install-now" style="width:100%;background:#4f46e5;color:#fff;border:none;border-radius:8px;padding:10px;font-weight:700;cursor:pointer;margin-bottom:12px;">Cài đặt EduMark AI ngay</button>' : ''}
          <p><strong>Chrome / Edge (Windows/macOS/Android):</strong> Mở menu trình duyệt (⋮ hoặc ⋯) &rarr; chọn <em>Cài đặt EduMark AI</em> (Install app).</p>
          <p><strong>iPhone / iPad (Safari):</strong> Nhấn nút <em>Chia sẻ (Share)</em> &rarr; chọn <em>Thêm vào MH chính (Add to Home Screen)</em>.</p>
          <p style="font-size:12px;color:#94a3b8;">Lưu ý: Ứng dụng mở trực tiếp ở giao diện chụp bài <code>/app</code> và cần kết nối mạng để đăng nhập và chấm bài.</p>
        </div>
      `;
      const btnNow = el('em-pwa-install-now');
      if (btnNow && deferredInstallPrompt) {
        btnNow.onclick = async () => {
          deferredInstallPrompt.prompt();
          await deferredInstallPrompt.userChoice;
          deferredInstallPrompt = null;
          modal.style.display = 'none';
        };
      }
    }
  }

  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
  });

  async function init() {
    ensureStylesAndShell();
    try {
      const resp = await origFetch('/api/v1/auth/me');
      if (resp.ok) {
        const data = await resp.json();
        currentUser = data.user;
        renderAuthBar();
        if (currentUser && currentUser.must_change_password) {
          showAuthModal('password');
        }
        return;
      }
    } catch {
      // ignore
    }
    renderAuthBar();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
