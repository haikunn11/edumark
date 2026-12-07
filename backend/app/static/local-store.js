/* EduMark AI v1.3.0 — 100% On-Device Storage (IndexedDB: edumark_device_db).
   Stores: submissions, page_thumbs (ArrayBuffer + mime, NEVER Blob for iOS Safari/WKWebView),
           exams (seeded AUTO + TOAN9_01), gradebooks.
   Includes: navigator.storage.persist(), 50MB / 200-item LRU image pruning, JSON backup/restore. */
(function () {
  'use strict';

  const DB_NAME = 'edumark_device_db';
  const DB_VERSION = 1;
  const MAX_THUMB_BYTES = 50 * 1024 * 1024; // 50 MB soft cap for cached page images
  const MAX_SUBMISSIONS_WITH_THUMBS = 200;  // 200 items soft cap before pruning oldest images
  const MAX_BACKUP_THUMB_BYTES = 12 * 1024 * 1024; // Avoid Safari OOM during JSON export

  const DEFAULT_EXAMS = [
    {
      exam_id: 'AUTO',
      title: 'Tự động nhận diện Đề bài (AI Auto)',
      exam_title: 'Tự động nhận diện Đề bài (AI Auto)',
      total_points: 10.0,
      rubric_version: 1,
      is_builtin: true,
      questions: [
        {
          question_id: 'AUTO',
          question_text: 'AUTO',
          max_score: 10.0,
          total_points: 10.0,
          allow_error_propagation: true,
          criteria: [],
        },
      ],
    },
    {
      exam_id: 'TOAN9_01',
      title: 'Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu',
      exam_title: 'Kiểm tra 15p: Giải phương trình chứa ẩn ở mẫu',
      total_points: 2.0,
      rubric_version: 1,
      is_builtin: true,
      questions: [
        {
          question_id: 'Q1',
          question_text: 'Giải phương trình: x/(x-2) + 1 = 4/(x-2)',
          max_score: 2.0,
          total_points: 2.0,
          allow_error_propagation: true,
          criteria: [
            {
              criterion_id: 'Q1_C1_DKXD',
              name: 'Tìm điều kiện xác định',
              description: 'Đặt điều kiện mẫu thức khác 0: x != 2',
              max_score: 0.5,
              max_points: 0.5,
              required_logic: 'x \\neq 2',
            },
            {
              criterion_id: 'Q1_C2_BIEN_DOI',
              name: 'Quy đồng và giải phương trình',
              description: 'Quy đồng khử mẫu ra 2x = 6 <=> x = 3',
              max_score: 1.0,
              max_points: 1.0,
              required_logic: 'x + (x - 2) = 4 \\Leftrightarrow 2x = 6 \\Leftrightarrow x = 3',
              depends_on: ['Q1_C1_DKXD'],
            },
            {
              criterion_id: 'Q1_C3_KET_LUAN',
              name: 'Đối chiếu điều kiện và kết luận tập nghiệm',
              description: 'Đối chiếu x = 3 thỏa mãn ĐKXĐ, S = {3}',
              max_score: 0.5,
              max_points: 0.5,
              required_logic: 'x = 3 thỏa mãn ĐKXĐ, S = {3}',
              depends_on: ['Q1_C2_BIEN_DOI'],
            },
          ],
        },
      ],
    },
  ];

  // Fallback in-memory stores if IndexedDB is blocked (e.g. restricted private WebView)
  const memFallback = {
    active: false,
    submissions: new Map(),
    page_thumbs: new Map(),
    exams: new Map(),
    gradebooks: new Map(),
  };

  let dbPromise = null;
  let persistedFlag = null;

  function nowIso() {
    return new Date().toISOString();
  }

  function cloneData(obj) {
    try {
      return JSON.parse(JSON.stringify(obj));
    } catch (_) {
      return obj;
    }
  }

  function colIndexToLetter(idx) {
    let n = Math.max(1, Number(idx) || 1);
    let out = '';
    while (n > 0) {
      const rem = (n - 1) % 26;
      out = String.fromCharCode(65 + rem) + out;
      n = Math.floor((n - 1) / 26);
    }
    return out;
  }

  function normalizeStudentNameKey(name) {
    return String(name || '')
      .normalize('NFC')
      .toLowerCase()
      .replace(/\s+/g, ' ')
      .trim();
  }

  function isUnknownStudentName(name) {
    const clean = normalizeStudentNameKey(name);
    if (!clean) return true;
    if (clean === 'học sinh ẩn danh' || clean === 'chưa rõ tên' || clean === 'hoc sinh an danh') {
      return true;
    }
    if (
      clean.includes('chưa rõ tên') ||
      clean.includes('chua ro ten') ||
      /^học sinh \d+\s*\(/i.test(clean) ||
      /^hoc sinh \d+\s*\(/i.test(clean)
    ) {
      return true;
    }
    return false;
  }

  function generateId(prefix) {
    const rand = Math.random().toString(16).slice(2, 10);
    return `${prefix}_${Date.now().toString(36)}_${rand}`;
  }

  function ensureArrayBuffer(input) {
    if (!input) return null;
    if (input instanceof ArrayBuffer) return input;
    if (ArrayBuffer.isView(input)) {
      return input.buffer.slice(input.byteOffset, input.byteOffset + input.byteLength);
    }
    return null;
  }

  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const chunkSize = 0x8000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
    }
    return btoa(binary);
  }

  function base64ToArrayBuffer(b64) {
    const binary = atob(b64);
    const len = binary.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes.buffer;
  }

  function reqToPromise(req) {
    return new Promise((resolve, reject) => {
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error || new Error('IndexedDB request failed'));
    });
  }

  function txDone(tx) {
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
      tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
    });
  }

  function openDb() {
    if (memFallback.active) {
      return Promise.resolve(null);
    }
    if (dbPromise) return dbPromise;

    if (typeof indexedDB === 'undefined') {
      memFallback.active = true;
      seedMemoryDefaults();
      return Promise.resolve(null);
    }

    dbPromise = new Promise((resolve) => {
      try {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = (event) => {
          const db = event.target.result;
          if (!db.objectStoreNames.contains('submissions')) {
            const subStore = db.createObjectStore('submissions', { keyPath: 'submission_id' });
            subStore.createIndex('created_at', 'created_at', { unique: false });
          }
          if (!db.objectStoreNames.contains('page_thumbs')) {
            const thumbStore = db.createObjectStore('page_thumbs', { keyPath: 'key' });
            thumbStore.createIndex('submission_id', 'submission_id', { unique: false });
            thumbStore.createIndex('created_at', 'created_at', { unique: false });
          }
          if (!db.objectStoreNames.contains('exams')) {
            db.createObjectStore('exams', { keyPath: 'exam_id' });
          }
          if (!db.objectStoreNames.contains('gradebooks')) {
            const gbStore = db.createObjectStore('gradebooks', { keyPath: 'gradebook_id' });
            gbStore.createIndex('updated_at', 'updated_at', { unique: false });
          }
        };
        req.onsuccess = () => {
          const db = req.result;
          db.onversionchange = () => {
            try { db.close(); } catch (_) {}
            dbPromise = null;
          };
          resolve(db);
        };
        req.onerror = () => {
          memFallback.active = true;
          seedMemoryDefaults();
          resolve(null);
        };
      } catch (_) {
        memFallback.active = true;
        seedMemoryDefaults();
        resolve(null);
      }
    });

    return dbPromise;
  }

  function seedMemoryDefaults() {
    DEFAULT_EXAMS.forEach((ex) => {
      if (!memFallback.exams.has(ex.exam_id)) {
        memFallback.exams.set(ex.exam_id, cloneData(ex));
      }
    });
  }

  async function requestPersistentStorage() {
    try {
      if (navigator.storage && typeof navigator.storage.persisted === 'function') {
        const already = await navigator.storage.persisted();
        if (already) {
          persistedFlag = true;
          return true;
        }
      }
      if (navigator.storage && typeof navigator.storage.persist === 'function') {
        persistedFlag = Boolean(await navigator.storage.persist());
        return persistedFlag;
      }
    } catch (_) {}
    persistedFlag = false;
    return false;
  }

  async function seedDefaultExams() {
    const db = await openDb();
    if (!db) {
      seedMemoryDefaults();
      return;
    }
    const tx = db.transaction('exams', 'readwrite');
    const store = tx.objectStore('exams');
    for (const ex of DEFAULT_EXAMS) {
      const existing = await reqToPromise(store.get(ex.exam_id));
      if (!existing) {
        store.put(cloneData(ex));
      }
    }
    await txDone(tx);
  }

  const PENDING_PREFIX = '__pending__';
  const DEFAULT_PENDING_SWEEP_MS = 15 * 60 * 1000; // 15 min orphan sweep for abandoned async jobs

  async function init() {
    await openDb();
    await seedDefaultExams();
    requestPersistentStorage().catch(() => {});
    sweepOrphanPendingThumbs(DEFAULT_PENDING_SWEEP_MS).catch(() => {});
    return true;
  }

  // ===================== EXAMS =====================
  async function listExams() {
    await seedDefaultExams();
    const db = await openDb();
    let items;
    if (!db) {
      items = Array.from(memFallback.exams.values()).map(cloneData);
    } else {
      const tx = db.transaction('exams', 'readonly');
      items = await reqToPromise(tx.objectStore('exams').getAll());
    }
    const order = { AUTO: 0, TOAN9_01: 1 };
    items.sort((a, b) => {
      const oa = Object.prototype.hasOwnProperty.call(order, a.exam_id) ? order[a.exam_id] : 2;
      const ob = Object.prototype.hasOwnProperty.call(order, b.exam_id) ? order[b.exam_id] : 2;
      if (oa !== ob) return oa - ob;
      return String(a.exam_id || '').localeCompare(String(b.exam_id || ''));
    });
    return items;
  }

  async function getExam(examId) {
    if (!examId) return null;
    await seedDefaultExams();
    const db = await openDb();
    if (!db) {
      return cloneData(memFallback.exams.get(examId) || null);
    }
    const tx = db.transaction('exams', 'readonly');
    return (await reqToPromise(tx.objectStore('exams').get(examId))) || null;
  }

  async function getSubmissionThumbBlob(submissionId, pageNo) {
    const rows = await getSubmissionThumbRows(submissionId);
    if (!rows.length) return null;
    const targetNo = Number(pageNo) || 1;
    const matched = rows.find((r) => Number(r.page_no) === targetNo) || rows[0];
    const buf = ensureArrayBuffer(matched && matched.buffer);
    if (!buf || !buf.byteLength) return null;
    return {
      blob: new Blob([buf], { type: (matched && matched.mime) || 'image/jpeg' }),
      page_no: Number(matched.page_no) || 1,
      source_file: (matched && matched.source_file) || `p${String(targetNo).padStart(2, '0')}.jpg`,
      mime: (matched && matched.mime) || 'image/jpeg',
    };
  }

  async function saveExam(examObj) {
    if (!examObj || !examObj.exam_id) throw new Error('exam_id is required');
    const copy = cloneData(examObj);
    copy.exam_title = copy.exam_title || copy.title || copy.exam_id;
    copy.title = copy.title || copy.exam_title || copy.exam_id;
    copy.source_mode = copy.source_mode || 'manual';
    if (Array.isArray(copy.questions)) {
      copy.questions = copy.questions.map((q) => Object.assign({
        difficulty_level: 'basic',
        reference_solution: '',
        hint_steps: [],
      }, q || {}));
    }
    copy.updated_at = nowIso();
    const db = await openDb();
    if (!db) {
      memFallback.exams.set(copy.exam_id, copy);
      return cloneData(copy);
    }
    const tx = db.transaction('exams', 'readwrite');
    tx.objectStore('exams').put(copy);
    await txDone(tx);
    return copy;
  }

  async function deleteExam(examId) {
    if (!examId || examId === 'AUTO') return false;
    const db = await openDb();
    if (!db) {
      return memFallback.exams.delete(examId);
    }
    const tx = db.transaction('exams', 'readwrite');
    tx.objectStore('exams').delete(examId);
    await txDone(tx);
    return true;
  }

  // ===================== SUBMISSIONS & THUMBS =====================
  async function listSubmissions(limit = 300) {
    const db = await openDb();
    let rows;
    if (!db) {
      rows = Array.from(memFallback.submissions.values()).map(cloneData);
    } else {
      const tx = db.transaction('submissions', 'readonly');
      rows = await reqToPromise(tx.objectStore('submissions').getAll());
    }
    rows.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
    return limit > 0 ? rows.slice(0, limit) : rows;
  }

  async function getSubmission(submissionId) {
    if (!submissionId) return null;
    const db = await openDb();
    if (!db) {
      return cloneData(memFallback.submissions.get(submissionId) || null);
    }
    const tx = db.transaction('submissions', 'readonly');
    return (await reqToPromise(tx.objectStore('submissions').get(submissionId))) || null;
  }

  async function saveSubmissionWithThumbs(record, thumbItems) {
    if (!record) throw new Error('record is required');
    const rec = cloneData(record);
    if (!rec.submission_id) {
      rec.submission_id = generateId('sub_local');
    }
    const ts = rec.created_at || nowIso();
    rec.created_at = ts;
    rec.updated_at = nowIso();

    const cleanThumbs = [];
    const localPages = [];
    (Array.isArray(thumbItems) ? thumbItems : []).forEach((item, idx) => {
      const pNo = Number(item && item.page_no) || (idx + 1);
      const key = `${rec.submission_id}_p${pNo}`;
      const buf = ensureArrayBuffer(item && item.buffer);
      const mime = (item && item.mime) || 'image/jpeg';
      const sourceFile = (item && item.source_file) || `p${String(pNo).padStart(2, '0')}.jpg`;
      const questions = Array.isArray(item && item.questions) ? item.questions : [];
      if (buf && buf.byteLength > 0) {
        cleanThumbs.push({
          key,
          submission_id: rec.submission_id,
          page_no: pNo,
          source_file: sourceFile,
          questions,
          mime,
          buffer: buf, // ArrayBuffer ONLY — never Blob (iOS Safari/WKWebView safe)
          byte_size: buf.byteLength,
          created_at: ts,
        });
        localPages.push({
          page_no: pNo,
          key,
          source_file: sourceFile,
          questions,
          byte_size: buf.byteLength,
        });
      }
    });

    if (localPages.length > 0) {
      rec.local_pages = localPages;
      rec.thumbs_pruned = false;
    }

    const db = await openDb();
    if (!db) {
      memFallback.submissions.set(rec.submission_id, cloneData(rec));
      cleanThumbs.forEach((t) => memFallback.page_thumbs.set(t.key, t));
    } else {
      const tx = db.transaction(['submissions', 'page_thumbs'], 'readwrite');
      tx.objectStore('submissions').put(rec);
      const thumbStore = tx.objectStore('page_thumbs');
      cleanThumbs.forEach((t) => thumbStore.put(t));
      await txDone(tx);
    }

    await enforceStorageBudget();
    return rec;
  }

  async function updateSubmission(submissionId, patch) {
    const existing = await getSubmission(submissionId);
    if (!existing) return null;
    const updated = Object.assign({}, existing, patch || {}, {
      submission_id: existing.submission_id,
      updated_at: nowIso(),
    });
    const db = await openDb();
    if (!db) {
      memFallback.submissions.set(submissionId, cloneData(updated));
      return updated;
    }
    const tx = db.transaction('submissions', 'readwrite');
    tx.objectStore('submissions').put(updated);
    await txDone(tx);
    return updated;
  }

  async function deleteSubmission(submissionId) {
    if (!submissionId) return false;
    const db = await openDb();
    if (!db) {
      memFallback.submissions.delete(submissionId);
      Array.from(memFallback.page_thumbs.keys()).forEach((k) => {
        const row = memFallback.page_thumbs.get(k);
        if (row && row.submission_id === submissionId) {
          memFallback.page_thumbs.delete(k);
        }
      });
      return true;
    }
    const tx = db.transaction(['submissions', 'page_thumbs'], 'readwrite');
    tx.objectStore('submissions').delete(submissionId);
    const idx = tx.objectStore('page_thumbs').index('submission_id');
    const thumbKeys = await reqToPromise(idx.getAllKeys(submissionId));
    thumbKeys.forEach((k) => tx.objectStore('page_thumbs').delete(k));
    await txDone(tx);
    return true;
  }

  async function getSubmissionThumbRows(submissionId) {
    if (!submissionId) return [];
    const db = await openDb();
    let rows;
    if (!db) {
      rows = Array.from(memFallback.page_thumbs.values()).filter((r) => r.submission_id === submissionId);
    } else {
      const tx = db.transaction('page_thumbs', 'readonly');
      const idx = tx.objectStore('page_thumbs').index('submission_id');
      rows = await reqToPromise(idx.getAll(submissionId));
    }
    rows.sort((a, b) => (Number(a.page_no) || 0) - (Number(b.page_no) || 0));
    return rows;
  }

  async function getSubmissionThumbUrls(submissionId, recordMeta) {
    const rows = await getSubmissionThumbRows(submissionId);
    const metaPages = (recordMeta && Array.isArray(recordMeta.pages)) ? recordMeta.pages : [];
    const metaByPageNo = new Map();
    const metaByFile = new Map();
    metaPages.forEach((p, idx) => {
      const pNo = Number(p && p.page_no) || (idx + 1);
      metaByPageNo.set(pNo, p);
      if (p && p.source_file) metaByFile.set(String(p.source_file), p);
    });

    return rows.map((row, idx) => {
      const pNo = Number(row.page_no) || (idx + 1);
      const buf = ensureArrayBuffer(row.buffer);
      let url = '';
      if (buf && buf.byteLength > 0) {
        const blob = new Blob([buf], { type: row.mime || 'image/jpeg' });
        url = URL.createObjectURL(blob);
      }
      const matchedMeta = (row.source_file && metaByFile.get(String(row.source_file))) || metaByPageNo.get(pNo) || null;
      const questions = (matchedMeta && Array.isArray(matchedMeta.questions) && matchedMeta.questions.length)
        ? matchedMeta.questions
        : (Array.isArray(row.questions) ? row.questions : []);
      return {
        key: row.key,
        page_no: pNo,
        source_file: row.source_file || (matchedMeta && matchedMeta.source_file) || `Trang ${pNo}`,
        url,
        questions,
        byte_size: row.byte_size || (buf ? buf.byteLength : 0),
      };
    });
  }

  function revokeThumbUrls(items) {
    (Array.isArray(items) ? items : []).forEach((item) => {
      if (item && typeof item.url === 'string' && item.url.indexOf('blob:') === 0) {
        try { URL.revokeObjectURL(item.url); } catch (_) {}
      }
    });
  }

  // ===================== STAGED PENDING JOB THUMBS (REUSE page_thumbs, DB_VERSION=1) =====================
  async function stagePendingJobThumbs(jobId, thumbs) {
    if (!jobId) return [];
    const pendingSid = `${PENDING_PREFIX}${jobId}`;
    const ts = nowIso();
    const stagedRows = [];
    const manifest = [];

    (Array.isArray(thumbs) ? thumbs : []).forEach((item, idx) => {
      const pNo = Number(item && item.page_no) || (idx + 1);
      const sourceFile = (item && (item.source_file || item.detName)) || `p${String(pNo).padStart(2, '0')}.jpg`;
      const buf = ensureArrayBuffer(item && (item.buffer || item.thumbBuffer));
      const mime = (item && (item.mime || item.thumbMime)) || 'image/jpeg';
      const key = `${pendingSid}_p${pNo}`;
      if (buf && buf.byteLength > 0) {
        stagedRows.push({
          key,
          submission_id: pendingSid,
          page_no: pNo,
          source_file: sourceFile,
          questions: [],
          mime,
          buffer: buf, // ArrayBuffer ONLY — never Blob
          byte_size: buf.byteLength,
          created_at: ts,
        });
        manifest.push({
          page_no: pNo,
          source_file: sourceFile,
          key,
          mime,
          byte_size: buf.byteLength,
        });
      }
    });

    if (!stagedRows.length) return manifest;
    const db = await openDb();
    if (!db) {
      stagedRows.forEach((row) => memFallback.page_thumbs.set(row.key, row));
    } else {
      const tx = db.transaction('page_thumbs', 'readwrite');
      const store = tx.objectStore('page_thumbs');
      stagedRows.forEach((row) => store.put(row));
      await txDone(tx);
    }
    return manifest;
  }

  async function getPendingJobThumbs(jobId) {
    if (!jobId) return [];
    return getSubmissionThumbRows(`${PENDING_PREFIX}${jobId}`);
  }

  async function clearPendingJobThumbs(jobId) {
    if (!jobId) return 0;
    const pendingSid = `${PENDING_PREFIX}${jobId}`;
    const db = await openDb();
    if (!db) {
      let removed = 0;
      Array.from(memFallback.page_thumbs.keys()).forEach((k) => {
        const row = memFallback.page_thumbs.get(k);
        if (row && row.submission_id === pendingSid) {
          memFallback.page_thumbs.delete(k);
          removed++;
        }
      });
      return removed;
    }
    const tx = db.transaction('page_thumbs', 'readwrite');
    const idx = tx.objectStore('page_thumbs').index('submission_id');
    const keys = await reqToPromise(idx.getAllKeys(pendingSid));
    keys.forEach((k) => tx.objectStore('page_thumbs').delete(k));
    await txDone(tx);
    return keys.length;
  }

  async function promotePendingJobThumbs(jobId, submissionId, thumbsManifest, opts) {
    if (!jobId || !submissionId) return [];
    const stagedRows = await getPendingJobThumbs(jobId);
    if (!stagedRows.length) return [];

    const bySource = new Map();
    const byPageNo = new Map();
    stagedRows.forEach((row) => {
      if (row.source_file) bySource.set(String(row.source_file), row);
      byPageNo.set(Number(row.page_no) || 0, row);
    });

    const ts = nowIso();
    const targets = (Array.isArray(thumbsManifest) && thumbsManifest.length)
      ? thumbsManifest
      : stagedRows.map((r) => ({ page_no: r.page_no, source_file: r.source_file, questions: r.questions || [] }));

    const promotedRows = [];
    const localPages = [];
    targets.forEach((entry, idx) => {
      const pNo = Number(entry && entry.page_no) || (idx + 1);
      const src = String((entry && entry.source_file) || '').trim();
      const matched = (src && bySource.get(src)) || byPageNo.get(pNo) || stagedRows[idx] || null;
      const buf = ensureArrayBuffer(matched && matched.buffer);
      if (!buf || !buf.byteLength) return;
      const key = `${submissionId}_p${pNo}`;
      const questions = Array.isArray(entry && entry.questions) ? entry.questions : [];
      const mime = (matched && matched.mime) || 'image/jpeg';
      const sourceFile = src || (matched && matched.source_file) || `p${String(pNo).padStart(2, '0')}.jpg`;
      promotedRows.push({
        key,
        submission_id: submissionId,
        page_no: pNo,
        source_file: sourceFile,
        questions,
        mime,
        buffer: buf,
        byte_size: buf.byteLength,
        created_at: ts,
      });
      localPages.push({
        page_no: pNo,
        key,
        source_file: sourceFile,
        questions,
        byte_size: buf.byteLength,
      });
    });

    const db = await openDb();
    if (!db) {
      promotedRows.forEach((r) => memFallback.page_thumbs.set(r.key, r));
    } else if (promotedRows.length) {
      const tx = db.transaction('page_thumbs', 'readwrite');
      const store = tx.objectStore('page_thumbs');
      promotedRows.forEach((r) => store.put(r));
      await txDone(tx);
    }

    if (!(opts && opts.keepPending)) {
      await clearPendingJobThumbs(jobId);
    }
    return localPages;
  }

  async function sweepOrphanPendingThumbs(maxAgeMs) {
    const cutoffMs = Date.now() - (Number(maxAgeMs) || DEFAULT_PENDING_SWEEP_MS);
    const db = await openDb();
    let allThumbs;
    if (!db) {
      allThumbs = Array.from(memFallback.page_thumbs.values());
    } else {
      const tx = db.transaction('page_thumbs', 'readonly');
      allThumbs = await reqToPromise(tx.objectStore('page_thumbs').getAll());
    }
    const staleKeys = [];
    allThumbs.forEach((t) => {
      if (!t || typeof t.submission_id !== 'string' || t.submission_id.indexOf(PENDING_PREFIX) !== 0) return;
      const ts = Date.parse(t.created_at || '');
      if (!isFinite(ts) || ts < cutoffMs) {
        staleKeys.push(t.key);
      }
    });
    if (!staleKeys.length) return 0;
    if (!db) {
      staleKeys.forEach((k) => memFallback.page_thumbs.delete(k));
    } else {
      const tx = db.transaction('page_thumbs', 'readwrite');
      const store = tx.objectStore('page_thumbs');
      staleKeys.forEach((k) => store.delete(k));
      await txDone(tx);
    }
    return staleKeys.length;
  }

  // LRU Soft Cap: prune oldest page_thumbs first while preserving OCR/score JSON in submissions
  async function enforceStorageBudget() {
    const db = await openDb();
    let allThumbs;
    if (!db) {
      allThumbs = Array.from(memFallback.page_thumbs.values());
    } else {
      const tx = db.transaction('page_thumbs', 'readonly');
      allThumbs = await reqToPromise(tx.objectStore('page_thumbs').getAll());
    }
    // Never prune active staged __pending__* thumbnails
    allThumbs = allThumbs.filter((t) => t && String(t.submission_id || '').indexOf(PENDING_PREFIX) !== 0);
    if (!allThumbs.length) return { prunedThumbs: 0, prunedSubmissions: 0 };

    // Group thumbs by submission_id ordered oldest -> newest
    const bySub = new Map();
    let totalBytes = 0;
    allThumbs.forEach((t) => {
      const sz = Number(t.byte_size) || (t.buffer ? t.buffer.byteLength : 0);
      totalBytes += sz;
      const sid = t.submission_id || '';
      if (!bySub.has(sid)) {
        bySub.set(sid, { submission_id: sid, created_at: t.created_at || '', bytes: 0, keys: [] });
      }
      const g = bySub.get(sid);
      g.bytes += sz;
      g.keys.push(t.key);
      if (t.created_at && (!g.created_at || t.created_at < g.created_at)) {
        g.created_at = t.created_at;
      }
    });

    const groups = Array.from(bySub.values()).sort((a, b) =>
      String(a.created_at || '').localeCompare(String(b.created_at || ''))
    );

    const keysToDelete = [];
    const prunedSubIds = [];
    let remainingBytes = totalBytes;
    let remainingGroups = groups.length;

    for (const g of groups) {
      if (remainingBytes <= MAX_THUMB_BYTES && remainingGroups <= MAX_SUBMISSIONS_WITH_THUMBS) {
        break;
      }
      // Keep at least the newest submission's thumbs intact
      if (remainingGroups <= 1) break;
      g.keys.forEach((k) => keysToDelete.push(k));
      prunedSubIds.push(g.submission_id);
      remainingBytes -= g.bytes;
      remainingGroups -= 1;
    }

    if (!keysToDelete.length) {
      return { prunedThumbs: 0, prunedSubmissions: 0 };
    }

    if (!db) {
      keysToDelete.forEach((k) => memFallback.page_thumbs.delete(k));
      prunedSubIds.forEach((sid) => {
        const sub = memFallback.submissions.get(sid);
        if (sub) {
          sub.thumbs_pruned = true;
          sub.local_pages = [];
        }
      });
    } else {
      const tx = db.transaction(['page_thumbs', 'submissions'], 'readwrite');
      const thumbStore = tx.objectStore('page_thumbs');
      const subStore = tx.objectStore('submissions');
      keysToDelete.forEach((k) => thumbStore.delete(k));
      for (const sid of prunedSubIds) {
        const sub = await reqToPromise(subStore.get(sid));
        if (sub) {
          sub.thumbs_pruned = true;
          sub.local_pages = [];
          subStore.put(sub);
        }
      }
      await txDone(tx);
    }

    return { prunedThumbs: keysToDelete.length, prunedSubmissions: prunedSubIds.length };
  }

  // ===================== GRADEBOOKS (100% LOCAL) =====================
  function normalizeGradebookMeta(gb) {
    const rows = Array.isArray(gb.rows) ? gb.rows : [];
    const scoreColKey = String(gb.score_col || 3);
    const filledCount = rows.filter((r) => {
      const val = r && r.cells ? r.cells[scoreColKey] : null;
      return val !== null && val !== undefined && String(val).trim() !== '';
    }).length;
    return Object.assign({}, gb, {
      filled_count: filledCount,
      total_rows: rows.length,
    });
  }

  async function listGradebooks() {
    const db = await openDb();
    let list;
    if (!db) {
      list = Array.from(memFallback.gradebooks.values()).map(cloneData);
    } else {
      const tx = db.transaction('gradebooks', 'readonly');
      list = await reqToPromise(tx.objectStore('gradebooks').getAll());
    }
    list.sort((a, b) => String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || '')));
    return list.map(normalizeGradebookMeta);
  }

  async function getGradebook(gradebookId) {
    if (!gradebookId) return null;
    const db = await openDb();
    let gb;
    if (!db) {
      gb = cloneData(memFallback.gradebooks.get(gradebookId) || null);
    } else {
      const tx = db.transaction('gradebooks', 'readonly');
      gb = (await reqToPromise(tx.objectStore('gradebooks').get(gradebookId))) || null;
    }
    return gb ? normalizeGradebookMeta(gb) : null;
  }

  async function createGradebook(opts) {
    const cfg = opts || {};
    const name = String(cfg.name || 'Bảng điểm EduMark').trim() || 'Bảng điểm EduMark';
    const examId = String(cfg.exam_id || 'AUTO').trim() || 'AUTO';
    const colNames = (Array.isArray(cfg.columns) && cfg.columns.length)
      ? cfg.columns
      : ['STT', 'Họ và tên', 'Điểm', 'Nhận xét'];
    const columns = colNames.map((colName, idx) => ({
      col_index: idx + 1,
      col_letter: colIndexToLetter(idx + 1),
      name: String(colName || `Cột ${idx + 1}`),
    }));

    const rows = [];
    const initStudents = Array.isArray(cfg.student_names) ? cfg.student_names : [];
    initStudents.forEach((stName, idx) => {
      const clean = String(stName || '').trim();
      if (!clean) return;
      rows.push({
        row_index: idx + 2,
        student_name: clean,
        cells: { '1': idx + 1, '2': clean, '3': '', '4': '' },
      });
    });

    const ts = nowIso();
    const gb = {
      gradebook_id: generateId('gb_local'),
      name,
      exam_id: examId,
      columns,
      name_col: 2,
      score_col: Math.min(3, columns.length),
      note_col: columns.length >= 4 ? 4 : null,
      rows,
      created_at: ts,
      updated_at: ts,
    };

    const db = await openDb();
    if (!db) {
      memFallback.gradebooks.set(gb.gradebook_id, cloneData(gb));
    } else {
      const tx = db.transaction('gradebooks', 'readwrite');
      tx.objectStore('gradebooks').put(gb);
      await txDone(tx);
    }
    return normalizeGradebookMeta(gb);
  }

  async function saveGradebook(gb) {
    const copy = cloneData(gb);
    copy.updated_at = nowIso();
    const db = await openDb();
    if (!db) {
      memFallback.gradebooks.set(copy.gradebook_id, cloneData(copy));
    } else {
      const tx = db.transaction('gradebooks', 'readwrite');
      tx.objectStore('gradebooks').put(copy);
      await txDone(tx);
    }
    return normalizeGradebookMeta(copy);
  }

  async function deleteGradebook(gradebookId) {
    if (!gradebookId) return false;
    const db = await openDb();
    if (!db) {
      return memFallback.gradebooks.delete(gradebookId);
    }
    const tx = db.transaction('gradebooks', 'readwrite');
    tx.objectStore('gradebooks').delete(gradebookId);
    await txDone(tx);
    return true;
  }

  function applyRecordToGradebookInPlace(gb, record, opts) {
    const options = opts || {};
    const nameCol = Number(gb.name_col) || 2;
    const scoreCol = Number(options.score_col || gb.score_col) || 3;
    const noteCol = options.note_col !== undefined ? options.note_col : (gb.note_col || 4);
    const studentName = String(
      options.student_name_override || (record && record.student_name) || 'Chưa rõ tên'
    ).trim();
    const scoreVal = record && record.final_score !== null && record.final_score !== undefined
      ? Number(record.final_score)
      : Number((record && record.ai_total_score) || 0);
    const noteVal = String(
      (record && record.teacher_note) ||
      ((record && Array.isArray(record.question_results) && record.question_results[0] && record.question_results[0].teacher_summary_comment) || '')
    ).trim();

    if (!Array.isArray(gb.rows)) gb.rows = [];

    let targetRowObj = null;
    if (options.target_row) {
      const reqRowIdx = Number(options.target_row);
      targetRowObj = gb.rows.find((r) => Number(r.row_index) === reqRowIdx) || null;
    }
    if (!targetRowObj && !isUnknownStudentName(studentName)) {
      const key = normalizeStudentNameKey(studentName);
      // Exact normalized name match (token-safe: 'An' never overwrites 'Trần Minh Quân')
      targetRowObj = gb.rows.find((r) => normalizeStudentNameKey(r.student_name || (r.cells && r.cells[String(nameCol)])) === key) || null;
    }

    if (!targetRowObj) {
      const nextRowIndex = gb.rows.reduce((mx, r) => Math.max(mx, Number(r.row_index) || 1), 1) + 1;
      const stt = gb.rows.length + 1;
      targetRowObj = {
        row_index: nextRowIndex,
        student_name: studentName,
        cells: { '1': stt },
      };
      targetRowObj.cells[String(nameCol)] = studentName;
      gb.rows.push(targetRowObj);
    }

    if (!targetRowObj.cells) targetRowObj.cells = {};
    if (!targetRowObj.student_name) targetRowObj.student_name = studentName;
    if (!targetRowObj.cells[String(nameCol)]) targetRowObj.cells[String(nameCol)] = studentName;
    targetRowObj.cells[String(scoreCol)] = Number.isFinite(scoreVal) ? Math.round(scoreVal * 100) / 100 : 0;
    if (noteCol && noteVal) {
      targetRowObj.cells[String(noteCol)] = noteVal.slice(0, 300);
    }
    targetRowObj.submission_id = record && record.submission_id ? record.submission_id : '';

    return {
      filled_student: targetRowObj.student_name || studentName,
      filled_score: targetRowObj.cells[String(scoreCol)],
      filled_row_index: targetRowObj.row_index,
    };
  }

  async function fillSubmissionIntoGradebook(gradebookId, record, opts) {
    const gb = await getGradebook(gradebookId);
    if (!gb) throw new Error('Không tìm thấy bảng điểm cục bộ.');
    const res = applyRecordToGradebookInPlace(gb, record, opts);
    const saved = await saveGradebook(gb);
    return Object.assign({ name: saved.name, gradebook: saved }, res);
  }

  async function fillBatchIntoGradebook(gradebookId, records, opts) {
    const gb = await getGradebook(gradebookId);
    if (!gb) throw new Error('Không tìm thấy bảng điểm cục bộ.');
    const filledBatch = [];
    (Array.isArray(records) ? records : []).forEach((rec) => {
      filledBatch.push(applyRecordToGradebookInPlace(gb, rec, opts));
    });
    const saved = await saveGradebook(gb);
    return {
      name: saved.name,
      gradebook: saved,
      filled_batch: filledBatch,
    };
  }

  function gradebookToExportPayload(gb) {
    const cols = Array.isArray(gb && gb.columns) ? gb.columns : [];
    const colNames = cols.map((c) => String(c.name || c.col_letter || ''));
    const rows = (Array.isArray(gb && gb.rows) ? gb.rows : []).map((r, rIdx) => {
      const cells = (r && r.cells) || {};
      return cols.map((c) => {
        const key = String(c.col_index);
        if (Object.prototype.hasOwnProperty.call(cells, key)) {
          return cells[key];
        }
        if (c.col_index === 1) return rIdx + 1;
        if (c.col_index === (gb.name_col || 2)) return r.student_name || '';
        return '';
      });
    });
    return {
      title: (gb && gb.name) || 'Bang_diem_EduMark',
      columns: colNames,
      rows,
    };
  }

  // ===================== STORAGE STATS & JSON BACKUP / RESTORE =====================
  async function getStorageStats() {
    const db = await openDb();
    let subs = [];
    let thumbs = [];
    let gbs = [];
    if (!db) {
      subs = Array.from(memFallback.submissions.values());
      thumbs = Array.from(memFallback.page_thumbs.values());
      gbs = Array.from(memFallback.gradebooks.values());
    } else {
      const tx = db.transaction(['submissions', 'page_thumbs', 'gradebooks'], 'readonly');
      [subs, thumbs, gbs] = await Promise.all([
        reqToPromise(tx.objectStore('submissions').getAll()),
        reqToPromise(tx.objectStore('page_thumbs').getAll()),
        reqToPromise(tx.objectStore('gradebooks').getAll()),
      ]);
    }

    let thumbBytes = 0;
    thumbs = thumbs.filter((t) => t && String(t.submission_id || '').indexOf(PENDING_PREFIX) !== 0);
    thumbs.forEach((t) => {
      thumbBytes += Number(t.byte_size) || (t.buffer ? t.buffer.byteLength : 0);
    });
    let jsonBytes = 0;
    try {
      jsonBytes = (JSON.stringify(subs).length + JSON.stringify(gbs).length) * 2;
    } catch (_) {}

    const totalBytes = thumbBytes + jsonBytes;
    const totalMB = totalBytes / (1024 * 1024);
    let quotaBytes = null;
    let usageBytes = null;
    try {
      if (navigator.storage && typeof navigator.storage.estimate === 'function') {
        const est = await navigator.storage.estimate();
        quotaBytes = est && est.quota ? est.quota : null;
        usageBytes = est && est.usage ? est.usage : null;
      }
    } catch (_) {}

    return {
      submissionCount: subs.length,
      thumbCount: thumbs.length,
      gradebookCount: gbs.length,
      thumbBytes,
      jsonBytes,
      totalBytes,
      totalMB,
      maxThumbBytes: MAX_THUMB_BYTES,
      maxSubmissionsWithThumbs: MAX_SUBMISSIONS_WITH_THUMBS,
      persisted: persistedFlag,
      quotaBytes,
      usageBytes,
      summaryText: `${subs.length} bài · ~${totalMB.toFixed(1)} MB trên máy`,
    };
  }

  async function exportBackupJson(opts) {
    const includeImagesOpt = opts && typeof opts.includeImages === 'boolean' ? opts.includeImages : null;
    const [submissions, exams, gradebooks] = await Promise.all([
      listSubmissions(0),
      listExams(),
      listGradebooks(),
    ]);

    const db = await openDb();
    let rawThumbs = [];
    if (!db) {
      rawThumbs = Array.from(memFallback.page_thumbs.values());
    } else {
      const tx = db.transaction('page_thumbs', 'readonly');
      rawThumbs = await reqToPromise(tx.objectStore('page_thumbs').getAll());
    }
    rawThumbs = rawThumbs.filter((t) => t && String(t.submission_id || '').indexOf(PENDING_PREFIX) !== 0);

    let thumbBytes = 0;
    rawThumbs.forEach((t) => {
      thumbBytes += Number(t.byte_size) || (t.buffer ? t.buffer.byteLength : 0);
    });

    const shouldIncludeImages = includeImagesOpt !== null
      ? includeImagesOpt
      : (thumbBytes <= MAX_BACKUP_THUMB_BYTES);

    const serializedThumbs = [];
    if (shouldIncludeImages) {
      rawThumbs.forEach((t) => {
        const buf = ensureArrayBuffer(t.buffer);
        if (!buf || !buf.byteLength) return;
        serializedThumbs.push({
          key: t.key,
          submission_id: t.submission_id,
          page_no: t.page_no,
          source_file: t.source_file || '',
          questions: t.questions || [],
          mime: t.mime || 'image/jpeg',
          byte_size: buf.byteLength,
          created_at: t.created_at || nowIso(),
          base64: arrayBufferToBase64(buf),
        });
      });
    }

    return {
      format: 'edumark_device_backup',
      version: '1.3.0',
      exported_at: nowIso(),
      images_included: shouldIncludeImages,
      submissions,
      exams,
      gradebooks,
      page_thumbs: serializedThumbs,
    };
  }

  async function importBackupJson(payload) {
    if (!payload || typeof payload !== 'object') {
      throw new Error('File sao lưu JSON không hợp lệ.');
    }
    const submissions = Array.isArray(payload.submissions) ? payload.submissions : [];
    const exams = Array.isArray(payload.exams) ? payload.exams : [];
    const gradebooks = Array.isArray(payload.gradebooks) ? payload.gradebooks : [];
    const thumbs = Array.isArray(payload.page_thumbs) ? payload.page_thumbs : [];

    if (!submissions.length && !exams.length && !gradebooks.length && payload.format !== 'edumark_device_backup') {
      throw new Error('Không tìm thấy dữ liệu EduMark hợp lệ trong file sao lưu.');
    }

    const db = await openDb();
    let countSub = 0;
    let countExam = 0;
    let countGb = 0;
    let countThumb = 0;

    if (!db) {
      exams.forEach((ex) => {
        if (ex && ex.exam_id) { memFallback.exams.set(ex.exam_id, cloneData(ex)); countExam++; }
      });
      submissions.forEach((s) => {
        if (s && s.submission_id) { memFallback.submissions.set(s.submission_id, cloneData(s)); countSub++; }
      });
      gradebooks.forEach((g) => {
        if (g && g.gradebook_id) { memFallback.gradebooks.set(g.gradebook_id, cloneData(g)); countGb++; }
      });
      thumbs.forEach((t) => {
        if (t && t.key && t.base64) {
          try {
            const buf = base64ToArrayBuffer(t.base64);
            memFallback.page_thumbs.set(t.key, {
              key: t.key,
              submission_id: t.submission_id || '',
              page_no: Number(t.page_no) || 1,
              source_file: t.source_file || '',
              questions: Array.isArray(t.questions) ? t.questions : [],
              mime: t.mime || 'image/jpeg',
              buffer: buf,
              byte_size: buf.byteLength,
              created_at: t.created_at || nowIso(),
            });
            countThumb++;
          } catch (_) {}
        }
      });
    } else {
      const tx = db.transaction(['exams', 'submissions', 'gradebooks', 'page_thumbs'], 'readwrite');
      const exStore = tx.objectStore('exams');
      const subStore = tx.objectStore('submissions');
      const gbStore = tx.objectStore('gradebooks');
      const thStore = tx.objectStore('page_thumbs');

      exams.forEach((ex) => {
        if (ex && ex.exam_id) { exStore.put(cloneData(ex)); countExam++; }
      });
      submissions.forEach((s) => {
        if (s && s.submission_id) { subStore.put(cloneData(s)); countSub++; }
      });
      gradebooks.forEach((g) => {
        if (g && g.gradebook_id) { gbStore.put(cloneData(g)); countGb++; }
      });
      thumbs.forEach((t) => {
        if (t && t.key && t.base64) {
          try {
            const buf = base64ToArrayBuffer(t.base64);
            thStore.put({
              key: t.key,
              submission_id: t.submission_id || '',
              page_no: Number(t.page_no) || 1,
              source_file: t.source_file || '',
              questions: Array.isArray(t.questions) ? t.questions : [],
              mime: t.mime || 'image/jpeg',
              buffer: buf,
              byte_size: buf.byteLength,
              created_at: t.created_at || nowIso(),
            });
            countThumb++;
          } catch (_) {}
        }
      });
      await txDone(tx);
    }

    await enforceStorageBudget();
    return {
      submissions: countSub,
      exams: countExam,
      gradebooks: countGb,
      thumbs: countThumb,
    };
  }

  window.EduMarkLocalStore = {
    DB_NAME,
    DB_VERSION,
    MAX_THUMB_BYTES,
    MAX_SUBMISSIONS_WITH_THUMBS,
    init,
    requestPersistentStorage,
    listExams,
    getExam,
    saveExam,
    deleteExam,
    listSubmissions,
    getSubmission,
    saveSubmissionWithThumbs,
    updateSubmission,
    deleteSubmission,
    getSubmissionThumbUrls,
    getSubmissionThumbBlob,
    revokeThumbUrls,
    stagePendingJobThumbs,
    getPendingJobThumbs,
    promotePendingJobThumbs,
    clearPendingJobThumbs,
    sweepOrphanPendingThumbs,
    enforceStorageBudget,
    listGradebooks,
    getGradebook,
    createGradebook,
    saveGradebook,
    deleteGradebook,
    fillSubmissionIntoGradebook,
    fillBatchIntoGradebook,
    gradebookToExportPayload,
    getStorageStats,
    exportBackupJson,
    importBackupJson,
    isUnknownStudentName,
  };
})();
