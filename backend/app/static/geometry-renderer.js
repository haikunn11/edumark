/* EduMark AI v1.4.0 — Deterministic Zero-XSS Vector SVG Geometry Renderer.
   Pure createElementNS('http://www.w3.org/2000/svg', ...) + .textContent ONLY (DOM-only, no raw HTML strings).
   Live theme adapts to Dark/Light; PNG & SVG exports ALWAYS use hardcoded high-contrast print colors. */
(function () {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const STYLE_ALLOWLIST = { solid: true, dashed: true, dotted: true };
  const POINT_ID_RE = /^[A-Za-z0-9_'′]{1,6}$/;
  const MAX_POINTS = 24;
  const MAX_SEGMENTS = 40;
  const MAX_CIRCLES = 8;
  const MAX_RIGHT_ANGLES = 12;
  const MAX_ANGLE_ARCS = 12;
  const MAX_PARALLEL_MARKS = 12;

  function cleanText(val, maxLen) {
    const s = String(val ?? '')
      .replace(/[<>]/g, '')
      .replace(/[\x00-\x1F\x7F]/g, '')
      .trim();
    return maxLen ? s.slice(0, maxLen) : s;
  }

  function clamp(n, lo, hi) {
    const v = Number(n);
    if (!Number.isFinite(v)) return (lo + hi) / 2;
    return Math.max(lo, Math.min(hi, v));
  }

  function coerceStyle(style) {
    const key = String(style || 'solid').trim().toLowerCase();
    return STYLE_ALLOWLIST[key] ? key : 'solid';
  }

  function sanitizePointId(rawId) {
    const s = cleanText(rawId, 6);
    return POINT_ID_RE.test(s) ? s : '';
  }

  function isDarkThemeActive() {
    try {
      if (typeof window !== 'undefined' && typeof window.emIsDark === 'function') {
        return Boolean(window.emIsDark());
      }
      if (typeof document !== 'undefined' && document.documentElement) {
        return document.documentElement.classList.contains('dark');
      }
    } catch (_) {}
    return false;
  }

  function getPalette(mode) {
    if (mode === 'print') {
      return {
        bg: '#FFFFFF',
        border: '#CBD5E1',
        grid: '#E2E8F0',
        stroke: '#0F172A',
        accent: '#2563EB',
        mark: '#D97706',
        rightAngleFill: 'rgba(37, 99, 235, 0.14)',
        label: '#0F172A',
        subLabel: '#334155',
        halo: '#FFFFFF',
        pointFill: '#2563EB',
        pointStroke: '#FFFFFF',
      };
    }
    if (isDarkThemeActive()) {
      return {
        bg: '#0F172A',
        border: '#334155',
        grid: 'rgba(148, 163, 184, 0.12)',
        stroke: '#F1F5F9',
        accent: '#38BDF8',
        mark: '#FBBF24',
        rightAngleFill: 'rgba(56, 189, 248, 0.18)',
        label: '#F8FAFC',
        subLabel: '#CBD5E1',
        halo: '#0F172A',
        pointFill: '#38BDF8',
        pointStroke: '#0F172A',
      };
    }
    return {
      bg: '#FFFFFF',
      border: '#CBD5E1',
      grid: 'rgba(15, 23, 42, 0.06)',
      stroke: '#0F172A',
      accent: '#2563EB',
      mark: '#D97706',
      rightAngleFill: 'rgba(37, 99, 235, 0.14)',
      label: '#0F172A',
      subLabel: '#334155',
      halo: '#FFFFFF',
      pointFill: '#2563EB',
      pointStroke: '#FFFFFF',
    };
  }

  function svgEl(doc, tag, attrs) {
    const el = doc.createElementNS(SVG_NS, tag);
    if (attrs) {
      const keys = Object.keys(attrs);
      for (let i = 0; i < keys.length; i++) {
        const k = keys[i];
        const v = attrs[k];
        if (v !== undefined && v !== null && v !== '') {
          el.setAttribute(k, String(v));
        }
      }
    }
    return el;
  }

  function unitVec(ax, ay, bx, by) {
    const dx = bx - ax;
    const dy = by - ay;
    const len = Math.hypot(dx, dy);
    if (len < 1e-6) return { ux: 1, uy: 0, len: 0 };
    return { ux: dx / len, uy: dy / len, len };
  }

  function fmt(n) {
    return (Math.round(Number(n) * 100) / 100).toString();
  }

  function normalizeSpec(rawSpec) {
    const spec = (rawSpec && typeof rawSpec === 'object') ? rawSpec : {};
    const points = [];
    const pointMap = new Map();

    const rawPoints = Array.isArray(spec.points) ? spec.points.slice(0, MAX_POINTS) : [];
    for (let i = 0; i < rawPoints.length; i++) {
      const rp = rawPoints[i];
      if (!rp || typeof rp !== 'object') continue;
      const id = sanitizePointId(rp.id);
      if (!id || pointMap.has(id)) continue;
      const p = {
        id,
        x: clamp(rp.x, 4, 96),
        y: clamp(rp.y, 4, 96),
        label_dx: Number.isFinite(Number(rp.label_dx)) ? clamp(rp.label_dx, -14, 14) : 0,
        label_dy: Number.isFinite(Number(rp.label_dy)) ? clamp(rp.label_dy, -14, 14) : 0,
      };
      points.push(p);
      pointMap.set(id, p);
    }

    const segments = [];
    const segTickLookup = new Map();
    const rawSegs = Array.isArray(spec.segments) ? spec.segments.slice(0, MAX_SEGMENTS) : [];
    for (let i = 0; i < rawSegs.length; i++) {
      const rs = rawSegs[i];
      if (!rs || typeof rs !== 'object') continue;
      const p1 = sanitizePointId(rs.p1);
      const p2 = sanitizePointId(rs.p2);
      if (!p1 || !p2 || p1 === p2 || !pointMap.has(p1) || !pointMap.has(p2)) continue;
      const tickMarks = Math.max(0, Math.min(3, Math.round(Number(rs.tick_marks) || 0)));
      const seg = {
        p1,
        p2,
        style: coerceStyle(rs.style),
        tick_marks: tickMarks,
        label: cleanText(rs.label, 24),
      };
      segments.push(seg);
      if (tickMarks > 0) {
        segTickLookup.set(`${p1}::${p2}`, tickMarks);
        segTickLookup.set(`${p2}::${p1}`, tickMarks);
      }
    }

    const circles = [];
    const rawCircles = Array.isArray(spec.circles) ? spec.circles.slice(0, MAX_CIRCLES) : [];
    for (let i = 0; i < rawCircles.length; i++) {
      const rc = rawCircles[i];
      if (!rc || typeof rc !== 'object') continue;
      const center = sanitizePointId(rc.center);
      const radius = Number(rc.radius);
      if (!center || !pointMap.has(center) || !Number.isFinite(radius) || radius <= 0.5) continue;
      circles.push({
        center,
        radius: clamp(radius, 1, 46),
        label: cleanText(rc.label, 24),
      });
    }

    const right_angles = [];
    const rawRAs = Array.isArray(spec.right_angles) ? spec.right_angles.slice(0, MAX_RIGHT_ANGLES) : [];
    for (let i = 0; i < rawRAs.length; i++) {
      const ra = rawRAs[i];
      if (!ra || typeof ra !== 'object') continue;
      const v = sanitizePointId(ra.vertex);
      const p1 = sanitizePointId(ra.p1);
      const p2 = sanitizePointId(ra.p2);
      if (!v || !p1 || !p2 || !pointMap.has(v) || !pointMap.has(p1) || !pointMap.has(p2)) continue;
      if (v === p1 || v === p2 || p1 === p2) continue;
      right_angles.push({ vertex: v, p1, p2 });
    }

    const angle_arcs = [];
    const rawArcs = Array.isArray(spec.angle_arcs) ? spec.angle_arcs.slice(0, MAX_ANGLE_ARCS) : [];
    for (let i = 0; i < rawArcs.length; i++) {
      const aa = rawArcs[i];
      if (!aa || typeof aa !== 'object') continue;
      const v = sanitizePointId(aa.vertex);
      const p1 = sanitizePointId(aa.p1);
      const p2 = sanitizePointId(aa.p2);
      if (!v || !p1 || !p2 || !pointMap.has(v) || !pointMap.has(p1) || !pointMap.has(p2)) continue;
      if (v === p1 || v === p2 || p1 === p2) continue;
      angle_arcs.push({
        vertex: v,
        p1,
        p2,
        label: cleanText(aa.label, 20),
        arcs: Math.max(1, Math.min(3, Math.round(Number(aa.arcs) || 1))),
      });
    }

    const parallel_marks = [];
    const rawPar = Array.isArray(spec.parallel_marks) ? spec.parallel_marks.slice(0, MAX_PARALLEL_MARKS) : [];
    for (let i = 0; i < rawPar.length; i++) {
      const pm = rawPar[i];
      if (!pm || typeof pm !== 'object') continue;
      const p1 = sanitizePointId(pm.p1);
      const p2 = sanitizePointId(pm.p2);
      if (!p1 || !p2 || p1 === p2 || !pointMap.has(p1) || !pointMap.has(p2)) continue;
      parallel_marks.push({
        p1,
        p2,
        count: Math.max(1, Math.min(3, Math.round(Number(pm.count) || 1))),
      });
    }

    return {
      title: cleanText(spec.title, 120),
      view_box: '0 0 100 100',
      points,
      pointMap,
      segments,
      segTickLookup,
      circles,
      right_angles,
      angle_arcs,
      parallel_marks,
      notes: cleanText(spec.notes, 240),
    };
  }

  function addHaloText(doc, parent, x, y, textValue, opts) {
    const o = opts || {};
    const t = svgEl(doc, 'text', {
      x: fmt(clamp(x, 3.5, 96.5)),
      y: fmt(clamp(y, 4.5, 96.5)),
      'text-anchor': o.anchor || 'middle',
      'dominant-baseline': 'central',
      fill: o.fill,
      stroke: o.halo,
      'stroke-width': fmt(o.haloWidth || 1.9),
      'stroke-linejoin': 'round',
      'paint-order': 'stroke',
      'font-size': fmt(o.fontSize || 4.1),
      'font-weight': o.fontWeight || '700',
      'font-family': 'Be Vietnam Pro, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif',
    });
    t.textContent = textValue;
    parent.appendChild(t);
    return t;
  }

  function renderGeometrySvg(rawSpec, options) {
    const opts = options || {};
    const doc = opts.document || document;
    const mode = opts.mode === 'print' ? 'print' : 'theme';
    const exportSize = Number(opts.exportSize) || 800;
    const palette = getPalette(mode);
    const norm = normalizeSpec(rawSpec);

    const svgAttrs = {
      xmlns: SVG_NS,
      viewBox: '0 0 100 100',
      role: 'img',
      'aria-label': norm.title || 'Hình vẽ hình học phẳng',
    };
    if (mode === 'print') {
      svgAttrs.width = String(exportSize);
      svgAttrs.height = String(exportSize);
    } else {
      svgAttrs.width = '100%';
      svgAttrs.height = '100%';
      svgAttrs.style = 'display:block;max-height:18rem;width:100%;height:auto;';
    }

    const svg = svgEl(doc, 'svg', svgAttrs);

    // 1) Crisp background rect
    svg.appendChild(svgEl(doc, 'rect', {
      x: '0',
      y: '0',
      width: '100',
      height: '100',
      rx: mode === 'print' ? '0' : '4',
      fill: palette.bg,
    }));

    // Subtle geometric drafting grid
    const gridGroup = svgEl(doc, 'g', {
      stroke: palette.grid,
      'stroke-width': '0.25',
    });
    for (let g = 20; g <= 80; g += 20) {
      gridGroup.appendChild(svgEl(doc, 'line', { x1: g, y1: 4, x2: g, y2: 96 }));
      gridGroup.appendChild(svgEl(doc, 'line', { x1: 4, y1: g, x2: 96, y2: g }));
    }
    svg.appendChild(gridGroup);

    // 2) Right-angle square markers (drawn under segments)
    const raGroup = svgEl(doc, 'g', { 'data-layer': 'right-angles' });
    norm.right_angles.forEach((ra) => {
      const v = norm.pointMap.get(ra.vertex);
      const a = norm.pointMap.get(ra.p1);
      const b = norm.pointMap.get(ra.p2);
      const u1 = unitVec(v.x, v.y, a.x, a.y);
      const u2 = unitVec(v.x, v.y, b.x, b.y);
      if (u1.len < 2 || u2.len < 2) return;
      const sz = Math.min(4.2, Math.max(2.2, 0.22 * Math.min(u1.len, u2.len)));
      const q1x = v.x + sz * u1.ux;
      const q1y = v.y + sz * u1.uy;
      const q2x = q1x + sz * u2.ux;
      const q2y = q1y + sz * u2.uy;
      const q3x = v.x + sz * u2.ux;
      const q3y = v.y + sz * u2.uy;
      raGroup.appendChild(svgEl(doc, 'polygon', {
        points: `${fmt(v.x)},${fmt(v.y)} ${fmt(q1x)},${fmt(q1y)} ${fmt(q2x)},${fmt(q2y)} ${fmt(q3x)},${fmt(q3y)}`,
        fill: palette.rightAngleFill,
      }));
      raGroup.appendChild(svgEl(doc, 'polyline', {
        points: `${fmt(q1x)},${fmt(q1y)} ${fmt(q2x)},${fmt(q2y)} ${fmt(q3x)},${fmt(q3y)}`,
        fill: 'none',
        stroke: palette.accent,
        'stroke-width': '0.7',
        'stroke-linejoin': 'miter',
      }));
    });
    svg.appendChild(raGroup);

    // 3) Interior angle arcs
    const arcGroup = svgEl(doc, 'g', { 'data-layer': 'angle-arcs' });
    norm.angle_arcs.forEach((aa) => {
      const v = norm.pointMap.get(aa.vertex);
      const a = norm.pointMap.get(aa.p1);
      const b = norm.pointMap.get(aa.p2);
      const u1 = unitVec(v.x, v.y, a.x, a.y);
      const u2 = unitVec(v.x, v.y, b.x, b.y);
      if (u1.len < 2 || u2.len < 2) return;

      const ang1 = Math.atan2(u1.uy, u1.ux);
      const ang2 = Math.atan2(u2.uy, u2.ux);
      let delta = ang2 - ang1;
      while (delta <= -Math.PI) delta += 2 * Math.PI;
      while (delta > Math.PI) delta -= 2 * Math.PI;
      const sweep = delta >= 0 ? 1 : 0;
      const baseR = Math.min(6.2, Math.max(3.2, 0.28 * Math.min(u1.len, u2.len)));

      for (let k = 0; k < aa.arcs; k++) {
        const r = baseR + k * 1.45;
        const sx = v.x + r * Math.cos(ang1);
        const sy = v.y + r * Math.sin(ang1);
        const ex = v.x + r * Math.cos(ang2);
        const ey = v.y + r * Math.sin(ang2);
        arcGroup.appendChild(svgEl(doc, 'path', {
          d: `M ${fmt(sx)} ${fmt(sy)} A ${fmt(r)} ${fmt(r)} 0 0 ${sweep} ${fmt(ex)} ${fmt(ey)}`,
          fill: 'none',
          stroke: palette.mark,
          'stroke-width': '0.68',
        }));
      }

      if (aa.label) {
        const midAng = ang1 + delta / 2;
        const labelR = baseR + (aa.arcs - 1) * 1.45 + 3.4;
        addHaloText(doc, arcGroup, v.x + labelR * Math.cos(midAng), v.y + labelR * Math.sin(midAng), aa.label, {
          fill: palette.mark,
          halo: palette.halo,
          fontSize: 3.2,
          fontWeight: '600',
        });
      }
    });
    svg.appendChild(arcGroup);

    // 4) Circles
    const circleGroup = svgEl(doc, 'g', { 'data-layer': 'circles' });
    norm.circles.forEach((c) => {
      const center = norm.pointMap.get(c.center);
      circleGroup.appendChild(svgEl(doc, 'circle', {
        cx: fmt(center.x),
        cy: fmt(center.y),
        r: fmt(c.radius),
        fill: 'none',
        stroke: palette.stroke,
        'stroke-width': '0.92',
      }));
      if (c.label) {
        addHaloText(doc, circleGroup, center.x + c.radius * 0.72, center.y - c.radius * 0.72 - 2.2, c.label, {
          fill: palette.subLabel,
          halo: palette.halo,
          fontSize: 3.2,
          fontWeight: '600',
        });
      }
    });
    svg.appendChild(circleGroup);

    // 5) Segments + midpoint tick marks + segment labels
    const segGroup = svgEl(doc, 'g', { 'data-layer': 'segments' });
    norm.segments.forEach((seg) => {
      const a = norm.pointMap.get(seg.p1);
      const b = norm.pointMap.get(seg.p2);
      const u = unitVec(a.x, a.y, b.x, b.y);
      if (u.len < 0.5) return;

      const dash = seg.style === 'dashed'
        ? '2.6 1.8'
        : seg.style === 'dotted'
        ? '0.9 1.6'
        : '';

      segGroup.appendChild(svgEl(doc, 'line', {
        x1: fmt(a.x),
        y1: fmt(a.y),
        x2: fmt(b.x),
        y2: fmt(b.y),
        stroke: palette.stroke,
        'stroke-width': seg.style === 'solid' ? '0.95' : '0.82',
        'stroke-linecap': 'round',
        'stroke-dasharray': dash,
      }));

      const mx = (a.x + b.x) / 2;
      const my = (a.y + b.y) / 2;
      const nx = -u.uy;
      const ny = u.ux;

      if (seg.tick_marks > 0) {
        const spacing = 1.45;
        const halfLen = 1.75;
        const startOff = -((seg.tick_marks - 1) * spacing) / 2;
        for (let t = 0; t < seg.tick_marks; t++) {
          const off = startOff + t * spacing;
          const cx = mx + off * u.ux;
          const cy = my + off * u.uy;
          segGroup.appendChild(svgEl(doc, 'line', {
            x1: fmt(cx - halfLen * nx),
            y1: fmt(cy - halfLen * ny),
            x2: fmt(cx + halfLen * nx),
            y2: fmt(cy + halfLen * ny),
            stroke: palette.mark,
            'stroke-width': '0.72',
            'stroke-linecap': 'round',
          }));
        }
      }

      if (seg.label) {
        addHaloText(doc, segGroup, mx + 3.4 * nx, my + 3.4 * ny, seg.label, {
          fill: palette.subLabel,
          halo: palette.halo,
          fontSize: 3.1,
          fontWeight: '600',
        });
      }
    });
    svg.appendChild(segGroup);

    // 6) Parallel marks (chevrons)
    const parGroup = svgEl(doc, 'g', { 'data-layer': 'parallel-marks' });
    norm.parallel_marks.forEach((pm) => {
      const a = norm.pointMap.get(pm.p1);
      const b = norm.pointMap.get(pm.p2);
      const u = unitVec(a.x, a.y, b.x, b.y);
      if (u.len < 4) return;
      const nx = -u.uy;
      const ny = u.ux;
      const hasTick = Boolean(norm.segTickLookup.get(`${pm.p1}::${pm.p2}`));
      const baseShift = hasTick ? Math.min(4.2, u.len * 0.16) : 0;
      const spacing = 1.9;
      const startOff = baseShift - ((pm.count - 1) * spacing) / 2;
      const wing = 1.65;

      for (let k = 0; k < pm.count; k++) {
        const off = startOff + k * spacing;
        const tipX = (a.x + b.x) / 2 + (off + 0.8) * u.ux;
        const tipY = (a.y + b.y) / 2 + (off + 0.8) * u.uy;
        const backX = tipX - 1.7 * u.ux;
        const backY = tipY - 1.7 * u.uy;
        const lX = backX + wing * nx;
        const lY = backY + wing * ny;
        const rX = backX - wing * nx;
        const rY = backY - wing * ny;
        parGroup.appendChild(svgEl(doc, 'polyline', {
          points: `${fmt(lX)},${fmt(lY)} ${fmt(tipX)},${fmt(tipY)} ${fmt(rX)},${fmt(rY)}`,
          fill: 'none',
          stroke: palette.accent,
          'stroke-width': '0.78',
          'stroke-linecap': 'round',
          'stroke-linejoin': 'round',
        }));
      }
    });
    svg.appendChild(parGroup);

    // 7) Points + legible halo vertex labels
    const ptGroup = svgEl(doc, 'g', { 'data-layer': 'points' });
    let cxSum = 0;
    let cySum = 0;
    norm.points.forEach((p) => { cxSum += p.x; cySum += p.y; });
    const centroidX = norm.points.length ? cxSum / norm.points.length : 50;
    const centroidY = norm.points.length ? cySum / norm.points.length : 50;

    norm.points.forEach((p) => {
      ptGroup.appendChild(svgEl(doc, 'circle', {
        cx: fmt(p.x),
        cy: fmt(p.y),
        r: '1.35',
        fill: palette.pointFill,
        stroke: palette.pointStroke,
        'stroke-width': '0.45',
      }));

      let dx = p.label_dx;
      let dy = p.label_dy;
      if (Math.abs(dx) < 0.1 && Math.abs(dy) < 0.1) {
        const out = unitVec(centroidX, centroidY, p.x, p.y);
        dx = out.len > 0.5 ? out.ux * 4.4 : 0;
        dy = out.len > 0.5 ? out.uy * 4.4 : -4.4;
      }

      addHaloText(doc, ptGroup, p.x + dx, p.y + dy, p.id, {
        fill: palette.label,
        halo: palette.halo,
        fontSize: 4.3,
        fontWeight: '800',
        haloWidth: 2.1,
      });
    });
    svg.appendChild(ptGroup);

    return svg;
  }

  function serializePrintSvg(spec, exportSize) {
    const svg = renderGeometrySvg(spec, { mode: 'print', exportSize: exportSize || 800 });
    let xml = '';
    if (typeof XMLSerializer !== 'undefined') {
      xml = new XMLSerializer().serializeToString(svg);
    } else if (typeof svg.outerHTML === 'string') {
      xml = svg.outerHTML;
    }
    if (!xml.includes('xmlns=')) {
      xml = xml.replace('<svg', `<svg xmlns="${SVG_NS}"`);
    }
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml;
  }

  function exportGeometryPngBlob(spec, exportSize) {
    const size = Number(exportSize) || 800;
    const svgText = serializePrintSvg(spec, size);
    const svgBlob = new Blob([svgText], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(svgBlob);

    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => {
        try {
          const canvas = document.createElement('canvas');
          canvas.width = size;
          canvas.height = size;
          const ctx = canvas.getContext('2d');
          if (!ctx) {
            URL.revokeObjectURL(url);
            reject(new Error('Không thể khởi tạo Canvas xuất PNG.'));
            return;
          }
          ctx.fillStyle = '#FFFFFF';
          ctx.fillRect(0, 0, size, size);
          ctx.drawImage(img, 0, 0, size, size);
          canvas.toBlob((pngBlob) => {
            try { canvas.width = 0; canvas.height = 0; } catch (_) {}
            try { URL.revokeObjectURL(url); } catch (_) {}
            if (!pngBlob) {
              reject(new Error('Không thể xuất ảnh PNG từ hình vẽ.'));
              return;
            }
            resolve(pngBlob);
          }, 'image/png');
        } catch (err) {
          try { URL.revokeObjectURL(url); } catch (_) {}
          reject(err);
        }
      };
      img.onerror = () => {
        try { URL.revokeObjectURL(url); } catch (_) {}
        reject(new Error('Trình duyệt không giải mã được SVG khi xuất PNG.'));
      };
      img.src = url;
    });
  }

  function renderIntoContainer(containerEl, spec, opts) {
    if (!containerEl) return null;
    while (containerEl.firstChild) {
      containerEl.removeChild(containerEl.firstChild);
    }
    const svg = renderGeometrySvg(spec, opts || { mode: 'theme' });
    containerEl.appendChild(svg);
    containerEl.__emGeomSpec = spec;
    containerEl.setAttribute('data-em-geom-host', '1');
    return svg;
  }

  function refreshAllThemeSvgs() {
    if (typeof document === 'undefined' || !document.querySelectorAll) return;
    const hosts = document.querySelectorAll('[data-em-geom-host="1"]');
    hosts.forEach((host) => {
      if (host && host.__emGeomSpec) {
        renderIntoContainer(host, host.__emGeomSpec, { mode: 'theme' });
      }
    });
  }

  window.EduMarkGeometryRenderer = {
    SVG_NS,
    coerceStyle,
    normalizeSpec,
    renderGeometrySvg,
    serializePrintSvg,
    exportGeometryPngBlob,
    renderIntoContainer,
    refreshAllThemeSvgs,
  };
})();
