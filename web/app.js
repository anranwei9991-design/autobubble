/* 创园机械 · 孔位装配助手 — 诊断中心同款交互引擎 */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ==================== GLOBAL STATE ====================
  const state = {
    page: 'sw', // 'sw' | 'cad' | 'lib'
    rules: [],
    settings: { rule: '全部孔型', side: '两侧', orientation: '按孔位记忆', rail_series: 'HGH20', auto_discover: true },
    // SW Workbench
    sw: {
      busy: false,
      connected: false,
      path: '',
      name: '',
      config: '',
      rows: [],
      bounds: null,
      guides: [],
      sided: true,
      elapsed_ms: 0,
      chosen: new Set(),
      overrides: {}, // key -> { orientation, rail_series }
      focusKey: null,
      filterPlate: null, // null = all plates
      filterState: '全部',
      viewMode: 'list', // 'list' | '3d'
      yaw: 0.62, pitch: 0.28, zoom: 1.0, panX: 0, panY: 0,
      hits3d: [],
    },
    // CAD Multi-Plate
    cad: {
      busy: false,
      docs: [],
      plates: [],
      activeDocId: null,
      activePlateId: null,
      activeHitId: null,
      selected: new Set(),
      plateFilter: 'with_hits', // 'with_hits' | 'all'
      rightScope: 'plate', // 'plate' | 'selected'
      showContours: true,
      showLabels: true,
      cx: 0, cy: 0, ex: 1000, ey: 600, zoom: 1.0,
      // Add modal
      addMode: 'mate',
      matchReport: null,
      planChecked: new Set(),
      planFocusKey: null,
      planMap: {},
      modalBusy: false,
    },
    // Library
    lib: {
      activeRule: null,
      teachMode: 'learn',
    },
  };

  let toastTimer = null;
  function toast(msg, ms = 3200) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.remove('out');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('out'), ms);
  }

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  // Called by Python bridge for live progress & native file drop
  window.__cyProgress = ({ channel, text }) => {
    if (channel === 'sw') {
      $('sw-sub').textContent = text;
      $('sw-pill-text').textContent = text.slice(0, 20);
    } else if (channel === 'cad') {
      $('cad-sub').textContent = text;
    } else if (channel === 'cad_sw') {
      $('m-add-status').textContent = text;
    }
  };
  window.__cyEvent = (name, data) => {
    if (name === 'drop_files' && Array.isArray(data) && data.length) {
      $('drop-overlay').classList.add('hidden');
      switchPage('cad');
      cadLoadFiles(data, state.cad.docs.length > 0);
    }
  };

  // ==================== VECTOR SVG BLUEPRINT SCHEMATICS ====================
  function renderBlueprintSVG(ruleName, railInfo, summary = '') {
    if (!ruleName) {
      return `<svg viewBox="0 0 280 110"><text x="140" y="60" text-anchor="middle" fill="#94a3b8" font-size="12">点击孔位查看孔型蓝图示意</text></svg>`;
    }
    const cx = 140, cy = 48;
    const grid = `<line x1="20" y1="${cy}" x2="260" y2="${cy}" stroke="#cbd5e1" stroke-dasharray="4 3" stroke-width="1"/>
                  <line x1="${cx}" y1="10" x2="${cx}" y2="84" stroke="#cbd5e1" stroke-dasharray="4 3" stroke-width="1"/>`;
    let body = '', cap = summary || ruleName;
    if (railInfo || ruleName === 'HGH20' || ruleName === 'HGH25') {
      const cnt = railInfo?.count || 6;
      const len = railInfo?.length || (cnt - 1) * 60 + 40;
      const dots = Math.min(cnt, 9);
      let circles = '';
      for (let i = 0; i < dots; i++) {
        const px = 52 + (176 * i) / Math.max(1, dots - 1);
        circles += `<circle cx="${px}" cy="${cy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`;
      }
      body = `<rect x="34" y="${cy - 12}" width="212" height="24" rx="4" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>${circles}`;
      cap = `${ruleName} 直线导轨 · ${cnt} 孔 @ 60 mm · L = ${len} mm`;
    } else if (ruleName.includes('RV50')) {
      const bolts = [[-23, -23], [-23, 23], [23, -23], [23, 23]].map(([dx, dy]) =>
        `<circle cx="${cx + dx}" cy="${cy + dy}" r="4.3" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`).join('');
      body = `<path d="M ${cx - 38} ${cy - 12} L ${cx - 19} ${cy - 12} A 22 22 0 1 1 ${cx - 19} ${cy + 12} L ${cx - 38} ${cy + 12}" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>
              <circle cx="${cx}" cy="${cy}" r="32.5" fill="none" stroke="#94a3b8" stroke-dasharray="3 2" stroke-width="1.2"/>${bolts}`;
      cap = `RV50 · Ø72 定位孔/U槽 + 4×Ø8.2 (PCD Ø85)`;
    } else if (ruleName.includes('开口') || ruleName.includes('U槽')) {
      const bolts = [[0, -31], [31, 0], [0, 31]].map(([dx, dy]) =>
        `<circle cx="${cx + dx}" cy="${cy + dy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`).join('');
      body = `<path d="M ${cx - 36} ${cy - 14} L ${cx - 15} ${cy - 14} A 21 21 0 1 1 ${cx - 15} ${cy + 14} L ${cx - 36} ${cy + 14}" fill="#fef3c7" stroke="#d97706" stroke-width="2"/>
              <circle cx="${cx}" cy="${cy}" r="31" fill="none" stroke="#94a3b8" stroke-dasharray="3 2" stroke-width="1.2"/>${bolts}`;
      cap = `${ruleName} · Ø54 开口U槽 + 3×Ø6.8 (PCD Ø72)`;
    } else if (ruleName.includes('槽')) {
      body = `<rect x="${cx - 22}" y="${cy - 12}" width="44" height="24" rx="12" fill="#fef3c7" stroke="#d97706" stroke-width="2"/>`
        + [[-42, -13], [-42, 13], [42, -13], [42, 13]].map(([dx, dy]) =>
          `<rect x="${cx + dx - 8}" y="${cy + dy - 4.5}" width="16" height="9" rx="4.5" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`).join('');
      cap = `${ruleName} · 调节槽 Ø28 + 4×长圆槽`;
    } else if (ruleName.includes('CFC6005')) {
      const bolts = [0, 90, 180, 270].map((a) => {
        const rad = a * Math.PI / 180;
        return `<circle cx="${cx + 31 * Math.cos(rad)}" cy="${cy + 31 * Math.sin(rad)}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`;
      }).join('');
      body = `<circle cx="${cx}" cy="${cy}" r="31" fill="none" stroke="#94a3b8" stroke-dasharray="3 2" stroke-width="1.2"/>
              <circle cx="${cx}" cy="${cy}" r="21" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>${bolts}`;
      cap = `CFC6005 · Ø54 定位孔 + 4×Ø6.8 (PCD Ø72)`;
    } else if (ruleName.includes('CHC6904')) {
      const bolts = [[-15, -24], [-15, 24], [15, -24], [15, 24]].map(([dx, dy]) =>
        `<circle cx="${cx + dx}" cy="${cy + dy}" r="3.8" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`).join('');
      body = `<circle cx="${cx}" cy="${cy}" r="18" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>${bolts}`;
      cap = `CHC6904 · Ø45 定位孔 + 4×Ø5.1 (24×51 mm)`;
    } else if (ruleName.includes('SHF30')) {
      body = `<circle cx="${cx}" cy="${cy}" r="16" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>
              <circle cx="${cx - 44}" cy="${cy}" r="5" fill="#fff" stroke="#16171b" stroke-width="1.7"/>
              <circle cx="${cx + 44}" cy="${cy}" r="5" fill="#fff" stroke="#16171b" stroke-width="1.7"/>`;
      cap = `SHF30 · 定位孔 + 2×Ø6.8 (孔距 64 mm)`;
    } else if (ruleName.includes('SHF20')) {
      body = `<circle cx="${cx}" cy="${cy}" r="13" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>
              <circle cx="${cx - 38}" cy="${cy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.7"/>
              <circle cx="${cx + 38}" cy="${cy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.7"/>`;
      cap = `SHF20 · Ø21 定位孔 + 2×Ø5.1 (孔距 48 mm)`;
    } else {
      body = `<circle cx="${cx}" cy="${cy}" r="16" fill="#dbeafe" stroke="#2563eb" stroke-width="2"/>
              <circle cx="${cx - 38}" cy="${cy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.6"/>
              <circle cx="${cx + 38}" cy="${cy}" r="4.2" fill="#fff" stroke="#16171b" stroke-width="1.6"/>`;
    }
    return `<svg viewBox="0 0 280 110">${grid}${body}<text x="140" y="102" text-anchor="middle" fill="#334155" font-size="11" font-weight="600">${esc(cap)}</text></svg>`;
  }

  function checkSvg(cls) {
    if (cls === 'checked') return `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
    if (cls === 'partial') return `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><line x1="5" y1="12" x2="19" y2="12"/></svg>`;
    return '';
  }

  // ==================== NAVIGATION & TOP CENTER STRIP ====================
  function renderTopStrip() {
    const strip = $('top-strip');
    if (state.page === 'cad') {
      strip.innerHTML = `
        <button data-sub="cad-all" aria-pressed="${state.cad.rightScope === 'plate'}">多板识别</button>
        <button data-sub="cad-sel" aria-pressed="${state.cad.rightScope === 'selected'}">已选清单 (${state.cad.selected.size})</button>`;
      $('top-quick-label').textContent = '导入 CAD 图纸';
    } else if (state.page === 'sw') {
      strip.innerHTML = `
        <button data-sub="sw-list" aria-pressed="${state.sw.viewMode === 'list'}">按板孔位清单</button>
        <button data-sub="sw-3d" aria-pressed="${state.sw.viewMode === '3d'}">三维机架选位</button>`;
      $('top-quick-label').textContent = '导入 CAD 图纸';
    } else if (state.page === 'parts') {
      strip.innerHTML = '';
      $('top-quick-label').textContent = '选择配件目录';
    } else {
      strip.innerHTML = `
        <button data-sub="lib-rules" aria-pressed="true">孔型规则库 (${state.rules.length})</button>`;
      $('top-quick-label').textContent = '记住新样件';
    }
    strip.querySelectorAll('button').forEach((b) => {
      b.onclick = () => {
        const sub = b.dataset.sub;
        if (sub === 'sw-list') setSwViewMode('list');
        else if (sub === 'sw-3d') setSwViewMode('3d');
        else if (sub === 'cad-all') { state.cad.rightScope = 'plate'; renderCadRight(); renderTopStrip(); }
        else if (sub === 'cad-sel') { state.cad.rightScope = 'selected'; renderCadRight(); renderTopStrip(); }
      };
    });
  }

  function switchPage(page) {
    state.page = page;
    ['cad', 'sw', 'lib', 'parts'].forEach((p) => {
      $(`view-${p}`).classList.toggle('hidden', p !== page);
    });
    document.querySelectorAll('[data-nav]').forEach((b) => {
      if (b.dataset.nav === page) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    renderTopStrip();
    if (page === 'cad') requestAnimationFrame(() => drawCadCanvas());
    if (page === 'sw' && state.sw.viewMode === '3d') requestAnimationFrame(() => drawSw3d());
    if (page === 'lib') renderLibrary();
    if (page === 'parts') refreshLocalParts();
  }

  // ==================== SOLIDWORKS WORKBENCH ====================
  function effectiveSwRow(raw) {
    const x = { ...raw, rail: raw.rail && raw.rail.count ? { ...raw.rail } : null };
    const ov = state.sw.overrides[x.key] || {};
    if (x.rail && x.state === '待添加') {
      const fam = ov.rail_series || (['HGH20', 'HGH25'].includes(state.settings.rule) ? state.settings.rule : state.settings.rail_series);
      x.rule = fam;
      x.rail.series = fam;
    }
    if (x.state === '待添加') {
      const targetOri = ov.orientation || (state.settings.orientation !== '按孔位记忆' ? state.settings.orientation : null);
      if (targetOri && targetOri !== x.orientation) {
        x.orientation = targetOri;
        if (!x.alternative) {
          x.state = '待核对';
          x.note = x.blocked;
        }
      }
    }
    return x;
  }

  function getFilteredSwRows() {
    const q = $('sw-search').value.trim().toLowerCase();
    const base = [];
    for (const raw of state.sw.rows) {
      const r = effectiveSwRow(raw);
      if (state.settings.rule !== '全部孔型' && r.rule !== state.settings.rule) continue;
      if (state.settings.side !== '两侧' && r.side !== state.settings.side) continue;
      if (q) {
        const hay = `${r.rule} ${r.plate_label} ${r.plate} ${r.side} ${r.state} ${r.loc} ${r.note}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      base.push(r);
    }
    const counts = { 待添加: 0, 已装: 0, 保留: 0, 待核对: 0 };
    base.forEach((r) => { if (counts[r.state] !== undefined) counts[r.state]++; });
    const byState = state.sw.filterState === '全部' ? base : base.filter((r) => r.state === state.sw.filterState);
    const visible = state.sw.filterPlate ? byState.filter((r) => r.plate === state.sw.filterPlate) : byState;
    return { base, byState, visible, counts };
  }

  function renderSw() {
    const { base, byState, visible, counts } = getFilteredSwRows();
    // Prune chosen to pending rows in base
    const validPending = new Set(base.filter((r) => r.state === '待添加' && r.xyz).map((r) => r.key));
    for (const k of [...state.sw.chosen]) if (!validPending.has(k)) state.sw.chosen.delete(k);

    // KPIs & Nav badge
    $('kpi-todo').textContent = counts['待添加'];
    $('kpi-done').textContent = counts['已装'];
    $('kpi-keep').textContent = counts['保留'];
    $('kpi-check').textContent = counts['待核对'];
    document.querySelectorAll('.kpi-chip').forEach((el) => {
      el.classList.toggle('active', state.sw.filterState === el.dataset.kpi);
    });
    const navB = $('nav-sw-badge');
    navB.textContent = counts['待添加'];
    navB.classList.toggle('hidden', counts['待添加'] === 0);

    // Group by plate for left panel
    const plateMap = new Map();
    for (const r of byState) {
      if (!plateMap.has(r.plate)) plateMap.set(r.plate, []);
      plateMap.get(r.plate).push(r);
    }
    $('sw-plate-cnt').textContent = plateMap.size;
    const pList = $('sw-plate-list');
    if (plateMap.size === 0) {
      pList.innerHTML = `<div style="padding:32px 12px;text-align:center;color:var(--muted);font-size:12.5px">${
        state.sw.connected ? '当前筛选条件下没有匹配的板件孔位' : '请先在 SOLIDWORKS 中打开已保存的 SLDASM 装配体'
      }</div>`;
    } else {
      let html = '';
      for (const [plateRaw, items] of plateMap.entries()) {
        const todo = items.filter((i) => i.state === '待添加');
        const done = items.filter((i) => i.state === '已装').length;
        const selN = todo.filter((i) => state.sw.chosen.has(i.key)).length;
        const chkCls = todo.length === 0 ? 'disabled' : (selN === todo.length ? 'checked' : selN > 0 ? 'partial' : '');
        const stCls = todo.length > 0 ? 'st-pending' : (items.some((i) => i.state === '待核对') ? 'st-check' : 'st-done');
        const isAct = state.sw.filterPlate === plateRaw;
        const sides = [...new Set(items.map((i) => i.side).filter((s) => s !== '未登记'))].join('/');
        const ruleCnts = {};
        items.forEach((i) => { ruleCnts[i.rule] = (ruleCnts[i.rule] || 0) + 1; });
        const summary = Object.entries(ruleCnts).map(([k, v]) => `${k}×${v}`).join(' · ');
        html += `<div class="q-card ${stCls} ${isAct ? 'active' : ''}" data-sw-plate="${esc(plateRaw)}">
          <div class="q-check ${chkCls}" data-sw-pchk="${esc(plateRaw)}">${checkSvg(chkCls)}</div>
          <div class="q-main">
            <div class="q-title">${esc(items[0].plate_label || plateRaw)}</div>
            <div class="q-meta"><span>${esc(sides || '—')}</span><span class="mono">${esc(summary)}</span></div>
          </div>
          <div class="q-right">
            <span class="q-stat ${todo.length > 0 ? 'blue' : 'green'}">${todo.length > 0 ? `缺 ${todo.length}` : '已装齐'}</span>
            <span style="font-size:11px;color:var(--muted)">装 ${done}/${items.length}</span>
          </div>
        </div>`;
      }
      pList.innerHTML = html;
      pList.querySelectorAll('[data-sw-plate]').forEach((card) => {
        card.onclick = (e) => {
          const pr = card.dataset.swPlate;
          if (e.target.closest('[data-sw-pchk]')) {
            const todoKeys = (plateMap.get(pr) || []).filter((i) => i.state === '待添加' && i.xyz).map((i) => i.key);
            if (!todoKeys.length) return;
            const allIn = todoKeys.every((k) => state.sw.chosen.has(k));
            todoKeys.forEach((k) => allIn ? state.sw.chosen.delete(k) : state.sw.chosen.add(k));
            renderSw();
            return;
          }
          state.sw.filterPlate = state.sw.filterPlate === pr ? null : pr;
          renderSw();
        };
      });
    }

    // Center Table
    const tbody = $('sw-tbody');
    if (visible.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;padding:42px;color:var(--muted)">暂无孔位记录</td></tr>`;
    } else {
      const pillMap = { 待添加: 'pill-blue', 已装: 'pill-green', 保留: 'pill-amber', 待核对: 'pill-red' };
      tbody.innerHTML = visible.map((r) => {
        const isPending = r.state === '待添加' && r.xyz;
        const chkCls = !isPending ? 'disabled' : (state.sw.chosen.has(r.key) ? 'checked' : '');
        const spec = r.rail ? `${r.rule} · ${r.rail.length}mm` : r.rule;
        return `<tr data-sw-row="${esc(r.key)}" class="${state.sw.focusKey === r.key ? 'active-row' : ''}" style="cursor:pointer">
          <td><div class="q-check ${chkCls}" data-sw-rchk="${esc(r.key)}">${checkSvg(chkCls)}</div></td>
          <td><span class="pill ${pillMap[r.state] || 'pill-muted'}">${esc(r.state)}</span></td>
          <td><strong>${esc(spec)}</strong> ${r.auto ? '<span class="pill pill-muted" style="font-size:10px;padding:1px 5px">自动</span>' : ''}</td>
          <td>${esc(r.side)} / ${esc(r.orientation)}</td>
          <td class="ellip" style="color:#475569" title="${esc(r.plate)}">${esc(r.plate_label)}</td>
          <td class="mono" style="font-size:12px;color:#334155">${esc(r.loc)}</td>
        </tr>`;
      }).join('');
      tbody.querySelectorAll('[data-sw-row]').forEach((tr) => {
        tr.onclick = (e) => {
          const k = tr.dataset.swRow;
          const row = visible.find((r) => r.key === k);
          if (!row) return;
          state.sw.focusKey = k;
          if (e.target.closest('[data-sw-rchk]') && row.state === '待添加' && row.xyz) {
            if (state.sw.chosen.has(k)) state.sw.chosen.delete(k);
            else state.sw.chosen.add(k);
          }
          renderSw();
        };
        tr.ondblclick = () => {
          const k = tr.dataset.swRow;
          const row = visible.find((r) => r.key === k);
          if (row && row.state === '待添加' && row.xyz) {
            if (state.sw.chosen.has(k)) state.sw.chosen.delete(k);
            else state.sw.chosen.add(k);
            renderSw();
          }
        };
      });
    }

    // Telemetry strip & CTA buttons
    $('sw-st-cfg').textContent = state.sw.config || '—';
    $('sw-st-plates').textContent = `${new Set(state.sw.rows.map((r) => r.plate)).size} 块`;
    $('sw-st-ratio').textContent = `${counts['待添加']} 缺 / ${counts['已装']} 已装`;
    $('sw-st-ms').textContent = state.sw.elapsed_ms ? `${(state.sw.elapsed_ms / 1000).toFixed(2)} s` : '—';
    const selN = state.sw.chosen.size;
    $('sw-btn-apply').textContent = `添加选中（${selN}）`;
    $('sw-btn-apply').disabled = selN === 0 || state.sw.busy;
    $('sw-foot-apply').textContent = `添加选中（${selN}）→`;
    $('sw-foot-apply').disabled = selN === 0 || state.sw.busy;

    // Right Inspector
    const focus = visible.find((r) => r.key === state.sw.focusKey) || base.find((r) => r.key === state.sw.focusKey);
    if (!focus) {
      $('sw-insp-src').textContent = '等待选择';
      $('sw-insp-title').textContent = '点击左侧孔位查看详情';
      $('sw-insp-pills').innerHTML = '';
      $('sw-blueprint').innerHTML = renderBlueprintSVG('');
      $('sw-i-plate').textContent = '—';
      $('sw-i-raw').textContent = '—';
      $('sw-i-xyz').textContent = '—';
      $('sw-i-note').textContent = '—';
      $('sw-adjust-card').classList.add('hidden');
      $('sw-btn-keep').classList.add('hidden');
      $('sw-btn-hi').disabled = true;
    } else {
      $('sw-insp-src').textContent = focus.auto ? '全装配自动识别' : '已记忆板面';
      $('sw-insp-title').textContent = focus.rail ? `${focus.rule} · L=${focus.rail.length} mm` : focus.rule;
      const pCls = { 待添加: 'pill-blue', 已装: 'pill-green', 保留: 'pill-amber', 待核对: 'pill-red' }[focus.state] || 'pill-muted';
      $('sw-insp-pills').innerHTML = `<span class="pill ${pCls}">${esc(focus.state)}</span>
        <span class="pill pill-muted">${esc(focus.side)}</span>
        <span class="pill pill-muted">${esc(focus.orientation)}</span>`;
      $('sw-blueprint').innerHTML = renderBlueprintSVG(focus.rule, focus.rail);
      $('sw-i-plate').textContent = focus.plate_label;
      $('sw-i-raw').textContent = focus.plate;
      $('sw-i-xyz').textContent = `${focus.loc} mm`;
      $('sw-i-note').textContent = focus.note || (focus.state === '待添加' ? '可勾选并一键安装（贴面重合 + 孔位同心）' : '正常');
      $('sw-btn-hi').disabled = state.sw.busy;
      $('sw-btn-keep').classList.toggle('hidden', !focus.center);
      $('sw-btn-keep').textContent = focus.state === '保留' ? '取消保留（恢复补装）' : '设为保留（跳过此孔）';

      const canAdj = focus.state === '待添加' && (focus.alternative || focus.rail);
      $('sw-adjust-card').classList.toggle('hidden', !canAdj);
      if (canAdj) {
        $('sw-ori-fwd').setAttribute('aria-pressed', focus.orientation === '正装');
        $('sw-ori-rev').setAttribute('aria-pressed', focus.orientation === '反装');
        $('sw-ori-fwd').disabled = !focus.alternative;
        $('sw-ori-rev').disabled = !focus.alternative;
        $('sw-rail-adj-row').classList.toggle('hidden', !focus.rail);
        if (focus.rail) {
          $('sw-rail-20').setAttribute('aria-pressed', focus.rule === 'HGH20');
          $('sw-rail-25').setAttribute('aria-pressed', focus.rule === 'HGH25');
        }
      }
    }

    if (state.sw.viewMode === '3d') drawSw3d(visible);
  }

  function setSwViewMode(mode) {
    state.sw.viewMode = mode;
    $('sw-mode-list').setAttribute('aria-pressed', mode === 'list');
    $('sw-mode-3d').setAttribute('aria-pressed', mode === '3d');
    $('sw-table-wrap').classList.toggle('hidden', mode !== 'list');
    $('sw-canvas').classList.toggle('hidden', mode !== '3d');
    $('sw-3d-presets').classList.toggle('hidden', mode !== '3d');
    renderTopStrip();
    if (mode === '3d') requestAnimationFrame(() => drawSw3d());
  }

  async function runSwScan() {
    if (state.sw.busy || !api()) return;
    state.sw.busy = true;
    $('sw-busy').classList.remove('hidden');
    $('sw-pill').className = 'cy-scope busy';
    $('sw-pill-text').textContent = '正在扫描 SOLIDWORKS…';
    $('sw-btn-scan').disabled = true;
    try {
      const res = await api().sw_scan(state.settings);
      if (!res.ok) {
        state.sw.connected = false;
        $('sw-pill').className = 'cy-scope';
        $('sw-pill-text').textContent = 'SOLIDWORKS 未连接';
        $('sw-title').textContent = '等待连接 SOLIDWORKS';
        $('sw-sub').textContent = res.error || '请打开已保存的 SLDASM 装配体';
        toast(res.error || '无法连接 SOLIDWORKS');
      } else {
        if (state.sw.path !== res.path || state.sw.config !== res.config) {
          state.sw.chosen.clear();
          state.sw.overrides = {};
          state.sw.filterPlate = null;
          state.sw.focusKey = null;
        }
        state.sw.connected = true;
        state.sw.path = res.path;
        state.sw.name = res.name;
        state.sw.config = res.config;
        state.sw.rows = res.rows || [];
        state.sw.bounds = res.bounds;
        state.sw.guides = res.guides || [];
        state.sw.sided = res.sided;
        state.sw.elapsed_ms = res.elapsed_ms || 0;
        if (res.rules) updateRulesState(res.rules);
        $('sw-pill').className = 'cy-scope online';
        $('sw-pill-text').textContent = 'SOLIDWORKS 已连接';
        $('sw-title').textContent = res.name;
        const pCnt = new Set(state.sw.rows.map((r) => r.plate)).size;
        $('sw-sub').textContent = `配置 [${res.config}] · 识别 ${pCnt} 块板件 / ${state.sw.rows.length} 处孔位`;
        if (!state.sw.focusKey && state.sw.rows.length) state.sw.focusKey = state.sw.rows[0].key;
        toast(res.summary || `扫描完成 · ${pCnt} 块板件 · ${state.sw.rows.length} 处孔位`);
      }
    } finally {
      state.sw.busy = false;
      $('sw-busy').classList.add('hidden');
      $('sw-btn-scan').disabled = false;
      renderSw();
    }
  }

  async function runSwApply() {
    if (state.sw.busy || !state.sw.chosen.size || !api()) return;
    const { base } = getFilteredSwRows();
    const picks = {};
    for (const r of base) {
      if (state.sw.chosen.has(r.key) && r.state === '待添加' && r.xyz) {
        picks[r.key] = { xyz: r.xyz, orientation: r.orientation, rail_series: r.rail ? r.rail.series : null };
      }
    }
    if (!Object.keys(picks).length) return;
    state.sw.busy = true;
    $('sw-busy').classList.remove('hidden');
    $('sw-btn-apply').disabled = true;
    $('sw-foot-apply').disabled = true;
    try {
      const res = await api().sw_apply(picks, [state.sw.path, state.sw.config], state.settings);
      if (!res.ok) {
        toast('添加失败：' + res.error, 4500);
      } else {
        state.sw.rows = res.rows || [];
        state.sw.bounds = res.bounds;
        state.sw.guides = res.guides || [];
        state.sw.chosen.clear();
        toast(res.summary, 4000);
      }
    } finally {
      state.sw.busy = false;
      $('sw-busy').classList.add('hidden');
      renderSw();
    }
  }

  // ==================== 60 FPS INTERACTIVE 3D VIEWPORT ====================
  function drawSw3d(overrideRows) {
    const canvas = $('sw-canvas');
    if (canvas.classList.contains('hidden')) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    const w = rect.width, h = rect.height;
    ctx.clearRect(0, 0, w, h);

    const rows = overrideRows || getFilteredSwRows().visible;
    const bounds = state.sw.bounds;
    state.sw.hits3d = [];
    if (!bounds) {
      ctx.fillStyle = '#64748b';
      ctx.font = '500 13px "Microsoft YaHei UI"';
      ctx.textAlign = 'center';
      ctx.fillText('扫描装配体后显示三维机架与孔位分布', w / 2, h / 2);
      return;
    }
    const [lo, hi] = bounds;
    const mid = [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
    const cy = Math.cos(state.sw.yaw), sy = Math.sin(state.sw.yaw);
    const cp = Math.cos(state.sw.pitch), sp = Math.sin(state.sw.pitch);
    const proj = (p) => {
      const x = p[0] - mid[0], y = p[1] - mid[1], z = p[2] - mid[2];
      const depth = x * sy + z * cy;
      const u = x * cy - z * sy;
      const v = y * cp - depth * sp;
      return [u, -v, depth * cp + y * sp];
    };
    const corners = [];
    for (const x of [lo[0], hi[0]]) for (const y of [lo[1], hi[1]]) for (const z of [lo[2], hi[2]]) corners.push([x, y, z]);
    const pc = corners.map(proj);
    const spanU = Math.max(1, Math.max(...pc.map((p) => p[0])) - Math.min(...pc.map((p) => p[0])));
    const spanV = Math.max(1, Math.max(...pc.map((p) => p[1])) - Math.min(...pc.map((p) => p[1])));
    const scale = Math.min((w - 90) / spanU, (h - 90) / spanV) * state.sw.zoom;
    const scr = (p) => {
      const [u, v, d] = proj(p);
      return [w / 2 + state.sw.panX + scale * u, h / 2 + state.sw.panY + scale * v, d];
    };

    // Bounding wireframe
    ctx.strokeStyle = '#cbd5e1';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    for (let i = 0; i < corners.length; i++) {
      for (let j = i + 1; j < corners.length; j++) {
        let diff = 0;
        for (let k = 0; k < 3; k++) if (corners[i][k] !== corners[j][k]) diff++;
        if (diff === 1) {
          const a = scr(corners[i]), b = scr(corners[j]);
          ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
        }
      }
    }
    ctx.setLineDash([]);

    // Dynamic plate guides
    const sortedGuides = [...(state.sw.guides || [])].sort((g1, g2) => {
      const d1 = g1.reduce((s, p) => s + scr(p)[2], 0) / g1.length;
      const d2 = g2.reduce((s, p) => s + scr(p)[2], 0) / g2.length;
      return d1 - d2;
    });
    for (const g of sortedGuides) {
      if (g.length < 3) continue;
      const pts = g.map(scr);
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.closePath();
      ctx.fillStyle = 'rgba(226, 232, 240, 0.42)';
      ctx.fill();
      ctx.strokeStyle = '#94a3b8';
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }

    // Markers & Rails
    const colors = { 待添加: '#2563eb', 已装: '#059669', 保留: '#d97706', 待核对: '#e11d48' };
    const pts = rows.filter((r) => r.xyz).map((r) => ({ r, s: scr(r.xyz) })).sort((a, b) => a.s[2] - b.s[2]);
    for (const { r, s } of pts) {
      const col = colors[r.state] || '#64748b';
      const isSel = state.sw.chosen.has(r.key);
      const isFoc = state.sw.focusKey === r.key;
      if (r.rail && r.rail.segment) {
        const a = scr(r.rail.segment[0]), b = scr(r.rail.segment[1]);
        ctx.strokeStyle = col;
        ctx.lineWidth = isSel ? 6 : 4;
        ctx.lineCap = 'round';
        ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
      }
      if (isFoc) {
        ctx.beginPath(); ctx.arc(s[0], s[1], 13, 0, Math.PI * 2);
        ctx.strokeStyle = '#ea580c'; ctx.lineWidth = 2.5; ctx.stroke();
      }
      if (isSel) {
        ctx.beginPath(); ctx.arc(s[0], s[1], 10, 0, Math.PI * 2);
        ctx.strokeStyle = '#16171b'; ctx.lineWidth = 2; ctx.stroke();
      }
      ctx.beginPath(); ctx.arc(s[0], s[1], isSel ? 6.5 : 5.5, 0, Math.PI * 2);
      ctx.fillStyle = col; ctx.fill();
      ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2; ctx.stroke();
      state.sw.hits3d.push({ x: s[0], y: s[1], d: s[2], r });
    }
  }

  // ==================== CAD MULTI-PLATE RECOGNITION ====================
  function getActiveCadDoc() {
    return state.cad.docs.find((d) => d.fid === state.cad.activeDocId) || state.cad.docs[0] || null;
  }
  function getActiveCadPlate() {
    return state.cad.plates.find((p) => p.plate_id === state.cad.activePlateId) || null;
  }
  function findCadHit(hid) {
    for (const p of state.cad.plates) {
      for (const h of p.hits) if (h.id === hid) return { p, h };
    }
    return null;
  }

  function applyCadState(res, resetSelection = false) {
    state.cad.docs = res.docs || [];
    state.cad.plates = res.plates || [];
    if (res.id_remap) {
      for (const [oldId, newId] of Object.entries(res.id_remap)) {
        if (state.cad.selected.has(oldId)) { state.cad.selected.delete(oldId); state.cad.selected.add(newId); }
        if (state.cad.activeHitId === oldId) state.cad.activeHitId = newId;
      }
    }
    if (resetSelection && Array.isArray(res.default_selected)) {
      res.default_selected.forEach((id) => state.cad.selected.add(id));
    }
    const validIds = new Set(state.cad.plates.flatMap((p) => p.hits.map((h) => h.id)));
    for (const id of [...state.cad.selected]) if (!validIds.has(id)) state.cad.selected.delete(id);

    if (!state.cad.docs.some((d) => d.fid === state.cad.activeDocId)) {
      state.cad.activeDocId = state.cad.docs.length ? state.cad.docs[state.cad.docs.length - 1].fid : null;
    }
    if (!state.cad.plates.some((p) => p.plate_id === state.cad.activePlateId)) {
      const firstHitPlate = state.cad.plates.find((p) => p.hits.length > 0) || state.cad.plates[0] || null;
      state.cad.activePlateId = firstHitPlate ? firstHitPlate.plate_id : null;
      if (firstHitPlate) state.cad.activeDocId = firstHitPlate.doc_id;
    }
    const doc = getActiveCadDoc();
    if (doc) $('cad-view-sel').value = doc.active_view;
    renderCadAll();
  }

  async function cadBrowse(append) {
    if (state.cad.busy || !api()) return;
    state.cad.busy = true;
    $('cad-busy').classList.remove('hidden');
    try {
      const res = await api().cad_browse_files(append, $('cad-rail-sel').value);
      if (res.cancelled) return;
      if (!res.ok) { toast('导入失败：' + res.error, 4500); return; }
      if (!append) state.cad.selected.clear();
      applyCadState(res, true);
      cadFitAll();
      toast(`识别完成 · ${state.cad.plates.length} 块板件 · ${state.cad.plates.reduce((s, p) => s + p.hits.length, 0)} 处孔位`);
    } finally {
      state.cad.busy = false;
      $('cad-busy').classList.add('hidden');
    }
  }

  async function cadLoadFiles(paths, append) {
    if (state.cad.busy || !api()) return;
    state.cad.busy = true;
    $('cad-busy').classList.remove('hidden');
    try {
      const res = await api().cad_load_files(paths, append, $('cad-rail-sel').value);
      if (!res.ok) { toast('导入失败：' + res.error, 4500); return; }
      if (!append) state.cad.selected.clear();
      applyCadState(res, true);
      cadFitAll();
      toast(`识别完成 · ${state.cad.plates.length} 块板件 · ${state.cad.plates.reduce((s, p) => s + p.hits.length, 0)} 处孔位`);
    } finally {
      state.cad.busy = false;
      $('cad-busy').classList.add('hidden');
    }
  }

  function renderCadAll() {
    const nDocs = state.cad.docs.length;
    const nPlates = state.cad.plates.length;
    const nWith = state.cad.plates.filter((p) => p.hits.length > 0).length;
    const nHits = state.cad.plates.reduce((s, p) => s + p.hits.length, 0);
    const nSel = state.cad.selected.size;

    const navB = $('nav-cad-badge');
    navB.textContent = nPlates;
    navB.classList.toggle('hidden', nPlates === 0);

    $('cad-plate-cnt').textContent = nPlates;
    $('cad-st-docs').textContent = nDocs ? (nDocs === 1 ? state.cad.docs[0].name : `${nDocs} 份图纸`) : '未导入';
    $('cad-st-plates').textContent = `${nPlates} 块（含孔 ${nWith}）`;
    $('cad-st-hits').textContent = `${nHits} 处`;
    $('cad-st-sel').textContent = `${nSel} 处`;

    $('cad-badge').textContent = nSel > 0 ? `步骤 2/2 · 可添加 ${nSel} 处` : (nPlates > 0 ? `已识别 ${nPlates} 块板` : '步骤 1/2 · 识别板件');
    $('cad-title').textContent = nDocs ? (nDocs === 1 ? state.cad.docs[0].name : `多图识别（共 ${nDocs} 份图纸）`) : 'CAD 多板孔位识别';
    $('cad-sub').textContent = nDocs
      ? `已自动切分 ${nPlates} 块板件，识别 ${nHits} 处标准配件 · 勾选板件或孔位后点击右侧「添加到 SOLIDWORKS」`
      : '拖入 DWG/DXF 下料图或一次多选多份图纸，自动切分所有板件后再批量添加';

    $('cad-btn-add').textContent = `添加到 SOLIDWORKS（${nSel}）`;
    $('cad-btn-add').disabled = nSel === 0;
    $('cad-foot-add').textContent = `添加到 SOLIDWORKS（${nSel}）→`;
    $('cad-foot-add').disabled = nSel === 0;
    $('cad-btn-bom').disabled = nSel === 0;
    $('cad-foot-bom').disabled = nSel === 0;
    $('cad-empty').classList.toggle('hidden', nDocs > 0);
    $('cad-hud').classList.toggle('hidden', nDocs === 0);

    renderCadPlateList();
    renderCadRight();
    renderTopStrip();
    requestAnimationFrame(() => drawCadCanvas());
  }

  function renderCadPlateList() {
    const q = $('cad-search').value.trim().toLowerCase();
    const list = $('cad-plate-list');
    const filtered = state.cad.plates.filter((p) => {
      if (state.cad.plateFilter === 'with_hits' && p.hits.length === 0) return false;
      if (q) {
        const hay = `${p.display_name} ${p.width}x${p.height} ${p.hits.map((h) => h.rule).join(' ')}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (!filtered.length) {
      list.innerHTML = `<div style="padding:36px 12px;text-align:center;color:var(--muted);font-size:12.5px">${
        state.cad.docs.length ? '当前筛选下没有板件，可切换至「全部板」查看' : '导入或拖入 DWG / DXF 图纸后，自动在此列出所有识别出的板件'
      }</div>`;
      return;
    }
    list.innerHTML = filtered.map((p) => {
      const total = p.hits.length;
      const selN = p.hits.filter((h) => state.cad.selected.has(h.id)).length;
      const chkCls = total === 0 ? 'disabled' : (selN === total ? 'checked' : selN > 0 ? 'partial' : '');
      const stCls = total === 0 ? '' : (selN > 0 ? 'st-selected' : 'st-pending');
      const isAct = state.cad.activePlateId === p.plate_id;
      const rMap = {};
      p.hits.forEach((h) => { rMap[h.rule] = (rMap[h.rule] || 0) + 1; });
      const sumTxt = Object.entries(rMap).map(([k, v]) => `${k}×${v}`).join(' · ') || `${p.hole_count} 个普通孔`;
      return `<div class="q-card ${stCls} ${isAct ? 'active' : ''}" data-cplate="${esc(p.plate_id)}">
        <div class="q-check ${chkCls}" data-cpchk="${esc(p.plate_id)}">${checkSvg(chkCls)}</div>
        <div class="q-main">
          <div class="q-title">${esc(p.display_name)}</div>
          <div class="q-meta"><span class="mono">${p.width.toFixed(0)}×${p.height.toFixed(0)} mm</span><span>${esc(sumTxt)}</span></div>
        </div>
        <div class="q-right">
          <span class="q-stat ${selN > 0 ? 'green' : (total > 0 ? 'blue' : '')}">${total > 0 ? `${selN}/${total}` : '无配'}</span>
        </div>
      </div>`;
    }).join('');
    list.querySelectorAll('[data-cplate]').forEach((el) => {
      el.onclick = (e) => {
        const pid = el.dataset.cplate;
        const p = state.cad.plates.find((x) => x.plate_id === pid);
        if (!p) return;
        if (e.target.closest('[data-cpchk]') && p.hits.length) {
          const allIn = p.hits.every((h) => state.cad.selected.has(h.id));
          p.hits.forEach((h) => allIn ? state.cad.selected.delete(h.id) : state.cad.selected.add(h.id));
          api()?.cad_save_selection([...state.cad.selected]);
          state.cad.activePlateId = pid;
          state.cad.activeDocId = p.doc_id;
          renderCadAll();
          return;
        }
        state.cad.activePlateId = pid;
        state.cad.activeDocId = p.doc_id;
        state.cad.activeHitId = p.hits.length ? p.hits[0].id : null;
        const doc = getActiveCadDoc();
        if (doc) $('cad-view-sel').value = doc.active_view;
        renderCadAll();
        cadFitPlate(p);
      };
    });
  }

  function renderCadRight() {
    $('cad-r-plate').setAttribute('aria-pressed', state.cad.rightScope === 'plate');
    $('cad-r-sel').setAttribute('aria-pressed', state.cad.rightScope === 'selected');
    const p = getActiveCadPlate();
    const found = state.cad.activeHitId ? findCadHit(state.cad.activeHitId) : null;
    const hit = found ? found.h : (p && p.hits.length ? p.hits[0] : null);

    if (!p && state.cad.rightScope === 'plate') {
      $('cad-insp-over').textContent = '当前板件';
      $('cad-insp-title').textContent = '请先导入图纸';
      $('cad-insp-pills').innerHTML = '';
      $('cad-blueprint').innerHTML = renderBlueprintSVG('');
      $('cad-hit-adjust').classList.add('hidden');
      $('cad-hit-list').innerHTML = '';
      return;
    }

    if (hit) {
      $('cad-insp-over').textContent = `${hit.plate_name} · 板内 (${hit.lx}, ${hit.ly}) mm`;
      $('cad-insp-title').textContent = hit.rail_length ? `${hit.rule} · L=${hit.rail_length} mm` : hit.rule;
      $('cad-insp-pills').innerHTML = `
        <span class="pill ${state.cad.selected.has(hit.id) ? 'pill-green' : 'pill-blue'}">${state.cad.selected.has(hit.id) ? '已勾选' : '未勾选'}</span>
        <span class="pill pill-muted">${esc(hit.orientation)}</span>
        <span class="pill pill-muted mono">${esc(hit.part_name.slice(0, 22))}</span>`;
      $('cad-blueprint').innerHTML = renderBlueprintSVG(hit.rule, hit.rail_count ? { count: hit.rail_count, length: hit.rail_length } : null);
      $('cad-hit-adjust').classList.remove('hidden');
      $('cad-ori-fwd').setAttribute('aria-pressed', hit.orientation === '正装');
      $('cad-ori-rev').setAttribute('aria-pressed', hit.orientation === '反装');
      $('cad-ori-fwd').disabled = !hit.has_reverse;
      $('cad-ori-rev').disabled = !hit.has_reverse;
      $('cad-rail-row').classList.toggle('hidden', !hit.rail_count);
      if (hit.rail_count) {
        $('cad-rail-20').setAttribute('aria-pressed', hit.rule === 'HGH20');
        $('cad-rail-25').setAttribute('aria-pressed', hit.rule === 'HGH25');
      }
      state.cad.activeHitId = hit.id;
    } else if (p) {
      $('cad-insp-over').textContent = `${p.width.toFixed(1)} × ${p.height.toFixed(1)} mm · ${p.hole_count} 个圆孔`;
      $('cad-insp-title').textContent = p.display_name;
      $('cad-insp-pills').innerHTML = `<span class="pill pill-muted">未匹配已知孔型</span>`;
      $('cad-blueprint').innerHTML = renderBlueprintSVG('');
      $('cad-hit-adjust').classList.add('hidden');
    }

    const items = state.cad.rightScope === 'selected'
      ? state.cad.plates.flatMap((pl) => pl.hits.filter((h) => state.cad.selected.has(h.id)).map((h) => ({ pl, h })))
      : (p ? p.hits.map((h) => ({ pl: p, h })) : []);
    $('cad-list-hdr').textContent = state.cad.rightScope === 'selected' ? `全部已选孔位 (${items.length})` : `${p?.name || '本板'} 匹配孔位 (${items.length})`;
    const hl = $('cad-hit-list');
    hl.innerHTML = items.map(({ pl, h }) => {
      const sel = state.cad.selected.has(h.id);
      const spec = h.rail_length ? `${h.rule} · ${h.rail_length}mm` : h.rule;
      const prefix = state.cad.rightScope === 'selected' ? `[${pl.name}] ` : '';
      return `<div class="mini-hit ${state.cad.activeHitId === h.id ? 'active' : ''}" data-chit="${esc(h.id)}">
        <div class="q-check ${sel ? 'checked' : ''}" data-chchk="${esc(h.id)}">${checkSvg(sel ? 'checked' : '')}</div>
        <div style="min-width:0">
          <div style="font-size:12.5px;font-weight:650;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(prefix + spec)}</div>
          <div class="mono" style="font-size:11px;color:var(--muted)">(${h.lx}, ${h.ly}) mm</div>
        </div>
        <span class="pill pill-muted" style="font-size:11px">${esc(h.orientation)}</span>
      </div>`;
    }).join('') || `<div style="padding:18px;text-align:center;color:var(--muted);font-size:12px">暂无孔位</div>`;

    hl.querySelectorAll('[data-chit]').forEach((el) => {
      el.onclick = (e) => {
        const hid = el.dataset.chit;
        if (e.target.closest('[data-chchk]')) {
          if (state.cad.selected.has(hid)) state.cad.selected.delete(hid);
          else state.cad.selected.add(hid);
          api()?.cad_save_selection([...state.cad.selected]);
        }
        state.cad.activeHitId = hid;
        const found = findCadHit(hid);
        if (found) { state.cad.activePlateId = found.p.plate_id; state.cad.activeDocId = found.p.doc_id; }
        renderCadAll();
      };
    });
  }

  // ==================== 60 FPS RETINA CAD MULTI-PLATE CANVAS ====================
  function cadScale() {
    const c = $('cad-canvas');
    const r = c.getBoundingClientRect();
    const w = Math.max(40, r.width - 48), h = Math.max(40, r.height - 64);
    return Math.max(0.0005, Math.min(w / state.cad.ex, h / state.cad.ey) * state.cad.zoom);
  }
  function cadFitBBox(bb, pad = 1.12) {
    state.cad.cx = (bb[0] + bb[2]) / 2;
    state.cad.cy = (bb[1] + bb[3]) / 2;
    state.cad.ex = Math.max(10, (bb[2] - bb[0]) * pad);
    state.cad.ey = Math.max(10, (bb[3] - bb[1]) * pad);
    state.cad.zoom = 1.0;
    $('cad-stage-all').setAttribute('aria-pressed', pad <= 1.1);
    $('cad-stage-one').setAttribute('aria-pressed', pad > 1.1);
    drawCadCanvas();
  }
  function cadFitAll() {
    const doc = getActiveCadDoc();
    if (!doc || !doc.strokes.length) { drawCadCanvas(); return; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const s of doc.strokes) for (const [x, y] of s) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
    cadFitBBox([x0, y0, x1, y1], 1.08);
  }
  function cadFitPlate(p) {
    if (p && p.bbox) cadFitBBox(p.bbox, 1.24);
    else cadFitAll();
  }

  function drawCadCanvas() {
    const canvas = $('cad-canvas');
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    const w = rect.width, h = rect.height;
    ctx.clearRect(0, 0, w, h);

    const doc = getActiveCadDoc();
    if (!doc) return;
    const scale = cadScale();
    $('cad-z-val').textContent = `${Math.round(state.cad.zoom * 100)}%`;
    const toPx = (x, y) => [w / 2 + (x - state.cad.cx) * scale, h / 2 - (y - state.cad.cy) * scale];
    const docPlates = state.cad.plates.filter((p) => p.doc_id === doc.fid);

    // 1. Plate shaded fills & cutouts
    if (state.cad.showContours) {
      for (const p of docPlates) {
        if (p.contour.length < 3) continue;
        const isAct = p.plate_id === state.cad.activePlateId;
        const hasSel = p.hits.some((hit) => state.cad.selected.has(hit.id));
        ctx.beginPath();
        p.contour.forEach(([x, y], i) => { const [px, py] = toPx(x, y); i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py); });
        ctx.closePath();
        ctx.fillStyle = isAct ? 'rgba(219, 234, 254, 0.58)' : (hasSel ? 'rgba(209, 250, 229, 0.52)' : 'rgba(255, 255, 255, 0.84)');
        ctx.fill();
        for (const cut of (p.cutouts || [])) {
          if (cut.length < 3) continue;
          ctx.beginPath();
          cut.forEach(([x, y], i) => { const [px, py] = toPx(x, y); i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py); });
          ctx.closePath();
          ctx.fillStyle = '#f6f7f9';
          ctx.fill();
        }
        ctx.beginPath();
        p.contour.forEach(([x, y], i) => { const [px, py] = toPx(x, y); i === 0 ? ctx.moveTo(px, py) : ctx.lineTo(px, py); });
        ctx.closePath();
        ctx.strokeStyle = isAct ? '#16171b' : (hasSel ? '#059669' : '#cbd5e1');
        ctx.lineWidth = isAct ? 2.2 : 1.2;
        ctx.stroke();
      }
    }

    // 2. Crisp CAD linework
    ctx.strokeStyle = '#334155';
    ctx.lineWidth = 1.05;
    ctx.beginPath();
    for (const s of doc.strokes) {
      if (s.length < 2) continue;
      const [x0, y0] = toPx(s[0][0], s[0][1]);
      ctx.moveTo(x0, y0);
      for (let i = 1; i < s.length; i++) {
        const [xi, yi] = toPx(s[i][0], s[i][1]);
        ctx.lineTo(xi, yi);
      }
    }
    ctx.stroke();

    // 3. Plate corner pill tags
    if (state.cad.showContours) {
      ctx.font = '600 11px "Microsoft YaHei UI"';
      for (const p of docPlates) {
        const [tx, ty] = toPx(p.bbox[0], p.bbox[3]);
        if (tx < -100 || tx > w + 100 || ty < -40 || ty > h + 40) continue;
        const isAct = p.plate_id === state.cad.activePlateId;
        const txt = p.hits.length ? `${p.name} (${p.hits.length})` : p.name;
        const tw = ctx.measureText(txt).width + 14;
        const bx = tx, by = ty - 24;
        ctx.fillStyle = isAct ? '#16171b' : '#475569';
        ctx.beginPath(); ctx.roundRect(bx, by, tw, 20, 6); ctx.fill();
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
        ctx.fillText(txt, bx + 7, by + 10);
      }
    }

    // 4. Holes, Rails & Collision-free Labels
    const placed = [];
    ctx.font = '600 10.5px "JetBrains Mono", "Microsoft YaHei UI"';
    for (const p of docPlates) {
      const pAct = p.plate_id === state.cad.activePlateId;
      for (const hit of p.hits) {
        const [x, y] = toPx(hit.x, hit.y);
        if (x < -40 || x > w + 40 || y < -40 || y > h + 40) continue;
        const isSel = state.cad.selected.has(hit.id);
        const isAct = state.cad.activeHitId === hit.id;
        const col = isSel ? '#059669' : '#2563eb';
        if (hit.segment) {
          const a = toPx(hit.segment[0][0], hit.segment[0][1]);
          const b = toPx(hit.segment[1][0], hit.segment[1][1]);
          ctx.strokeStyle = col;
          ctx.lineWidth = isSel ? 5 : 3.2;
          ctx.lineCap = 'round';
          ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
        }
        ctx.beginPath(); ctx.arc(x, y, isSel ? 7 : 6, 0, Math.PI * 2);
        ctx.fillStyle = isSel ? '#ecfdf5' : '#eff6ff'; ctx.fill();
        ctx.strokeStyle = col; ctx.lineWidth = 2; ctx.stroke();
        if (isSel) { ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI * 2); ctx.fillStyle = col; ctx.fill(); }
        if (isAct) { ctx.beginPath(); ctx.arc(x, y, 12, 0, Math.PI * 2); ctx.strokeStyle = '#ea580c'; ctx.lineWidth = 2.6; ctx.stroke(); }

        if (state.cad.showLabels && (isAct || scale > 0.42 || (pAct && scale > 0.25))) {
          const lbl = hit.rail_length ? `${hit.rule}·${hit.rail_length}` : hit.rule;
          const tw = ctx.measureText(lbl).width + 10;
          const th = 18;
          for (const [ox, oy] of [[11, -9], [11, 10], [-tw - 11, -9], [11, -28], [-tw - 11, 10]]) {
            const box = [x + ox, y + oy, x + ox + tw, y + oy + th];
            const clash = !isAct && placed.some((ob) => !(box[2] < ob[0] || box[0] > ob[2] || box[3] < ob[1] || box[1] > ob[3]));
            if (!clash) {
              placed.push(box);
              ctx.fillStyle = 'rgba(255,255,255,0.95)';
              ctx.strokeStyle = isAct ? '#ea580c' : col;
              ctx.lineWidth = 1.1;
              ctx.beginPath(); ctx.roundRect(box[0], box[1], tw, th, 5); ctx.fill(); ctx.stroke();
              ctx.fillStyle = '#0f172a';
              ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
              ctx.fillText(lbl, box[0] + 5, box[1] + th / 2);
              break;
            }
          }
        }
      }
    }
  }

  function pointInPoly(x, y, poly) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const [xi, yi] = poly[i], [xj, yj] = poly[j];
      if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi + 1e-18) + xi)) inside = !inside;
    }
    return inside;
  }

  // ==================== CAD ADD TO SOLIDWORKS MODAL ====================
  async function openCadAddModal() {
    if (!state.cad.selected.size || !api()) return;
    $('modal-cad-add').classList.remove('hidden');
    state.cad.addMode = 'mate';
    updateAddModeUI();
    const selPlates = state.cad.plates.filter((p) => p.hits.some((h) => state.cad.selected.has(h.id)));
    $('m-add-sub').textContent = `已选 ${selPlates.length} 块板件 · 共 ${state.cad.selected.size} 处孔位配件`;
    await runCadMatchSw();
  }

  function updateAddModeUI() {
    document.querySelectorAll('[data-addmode]').forEach((b) => {
      b.classList.toggle('selected', b.dataset.addmode === state.cad.addMode);
    });
    $('m-add-match-box').classList.toggle('hidden', state.cad.addMode !== 'mate');
    updateModalGoBtn();
  }

  function updateModalGoBtn() {
    const btn = $('m-add-go');
    if (state.cad.modalBusy) { btn.disabled = true; return; }
    if (state.cad.addMode === 'mate') {
      let todo = 0;
      for (const k of state.cad.planChecked) {
        const it = state.cad.planMap[k];
        if (it && it.sw_plate) todo += it.pending;
      }
      btn.textContent = `开始装配并孔位配合（${todo} 件）→`;
      btn.disabled = todo === 0;
    } else {
      btn.textContent = `按 CAD 坐标排布（${state.cad.selected.size} 件）→`;
      btn.disabled = state.cad.selected.size === 0;
    }
  }

  async function runCadMatchSw() {
    if (state.cad.modalBusy || !api()) return;
    state.cad.modalBusy = true;
    $('m-add-busy').classList.remove('hidden');
    $('m-add-sw-doc').textContent = '正在读取 SOLIDWORKS 装配板件并进行 2D 孔群几何配准…';
    $('m-add-status').textContent = '自动匹配中…';
    updateModalGoBtn();
    try {
      const res = await api().cad_match_sw([...state.cad.selected]);
      if (!res.ok) {
        state.cad.matchReport = null;
        $('m-add-sw-doc').textContent = '未连接装配体：' + res.error;
        $('m-add-tbody').innerHTML = `<tr><td colspan="6" style="text-align:center;padding:24px;color:var(--muted)">可切换至「新建装配按图纸坐标排布」直接生成</td></tr>`;
        $('m-add-status').textContent = res.error;
      } else {
        state.cad.matchReport = res;
        state.cad.planChecked.clear();
        paintCadMatchTable(true);
      }
    } finally {
      state.cad.modalBusy = false;
      $('m-add-busy').classList.add('hidden');
      updateModalGoBtn();
    }
  }

  function paintCadMatchTable(autoCheck = false) {
    const rep = state.cad.matchReport;
    if (!rep) return;
    const asmName = rep.assembly ? rep.assembly.split(/[\\/]/).pop() : '当前装配';
    $('m-add-sw-doc').textContent = `当前装配：${asmName}（配置：${rep.config}）`;
    state.cad.planMap = {};
    const rowsHtml = [];
    let matchedCount = 0;
    for (const p of rep.plates) {
      if (!p.instances || !p.instances.length) {
        const k = `unmatched|${p.plate_id}`;
        state.cad.planMap[k] = { plate_id: p.plate_id, sw_plate: null, pending: 0 };
        rowsHtml.push(`<tr data-pk="${esc(k)}" class="${state.cad.planFocusKey === k ? 'active-row' : ''}" style="cursor:pointer">
          <td>—</td>
          <td><strong>${esc(p.plate_name)}</strong> <span class="mono" style="font-size:11px;color:var(--muted)">${esc(p.size)}</span></td>
          <td><span class="pill pill-amber">未自动匹配（可手动指定 SW 板面）</span></td>
          <td>—</td><td>—</td><td class="mono">选 ${p.selected_hits} 处</td>
        </tr>`);
        continue;
      }
      for (const inst of p.instances) {
        matchedCount++;
        const k = `${p.plate_id}|${inst.plate_name}`;
        state.cad.planMap[k] = { plate_id: p.plate_id, sw_plate: inst.plate_name, reg: inst.reg, face: inst.face, pending: inst.pending, installed: inst.installed };
        if (autoCheck && inst.pending > 0) state.cad.planChecked.add(k);
        const chk = state.cad.planChecked.has(k);
        rowsHtml.push(`<tr data-pk="${esc(k)}" class="${state.cad.planFocusKey === k ? 'active-row' : ''}" style="cursor:pointer">
          <td><div class="q-check ${chk ? 'checked' : ''}" data-pchk="${esc(k)}">${checkSvg(chk ? 'checked' : '')}</div></td>
          <td><strong>${esc(p.plate_name)}</strong> <span class="mono" style="font-size:11px;color:var(--muted)">${esc(p.size)}</span></td>
          <td>${esc(inst.plate_label)}</td>
          <td>${esc(inst.side)}</td>
          <td class="mono" style="font-size:12px">${inst.inliers}/${inst.total_holes} 孔 · ${inst.err.toFixed(2)}mm</td>
          <td><span class="pill ${inst.pending > 0 ? 'pill-green' : 'pill-muted'}">待装 ${inst.pending} / 已装 ${inst.installed}</span></td>
        </tr>`);
      }
    }
    $('m-add-tbody').innerHTML = rowsHtml.join('') || `<tr><td colspan="6" style="text-align:center;padding:24px;color:var(--muted)">无选中板件</td></tr>`;
    $('m-add-status').textContent = matchedCount ? `自动匹配到 ${matchedCount} 个板件实例，确认勾选后即可开始装配` : '未自动匹配到对应板件，可手动对齐板面或选择「按图纸坐标排布」';
    $('m-add-tbody').querySelectorAll('[data-pk]').forEach((tr) => {
      tr.onclick = (e) => {
        const k = tr.dataset.pk;
        state.cad.planFocusKey = k;
        if (e.target.closest('[data-pchk]') && state.cad.planMap[k]?.sw_plate) {
          if (state.cad.planChecked.has(k)) state.cad.planChecked.delete(k);
          else state.cad.planChecked.add(k);
        }
        paintCadMatchTable(false);
        updateModalGoBtn();
      };
    });
  }

  // ==================== LIBRARY PAGE ====================
  function updateRulesState(rules) {
    state.rules = rules || [];
    $('nav-lib-badge').textContent = state.rules.length;
    $('rail-rule-count').textContent = `${state.rules.length} 种`;
    $('lib-badge').textContent = `${state.rules.length} 个孔型`;
    const sel = $('sw-rule-sel');
    const cur = sel.value || state.settings.rule;
    sel.innerHTML = `<option value="全部孔型">全部孔型</option>` + state.rules.map((r) => `<option value="${esc(r.name)}">${esc(r.name)}</option>`).join('');
    sel.value = [...sel.options].some((o) => o.value === cur) ? cur : '全部孔型';
    if (!state.lib.activeRule && state.rules.length) state.lib.activeRule = state.rules[0].name;
  }

  function renderLibrary() {
    const box = $('lib-list');
    box.innerHTML = state.rules.map((r) => `
      <div class="lib-row ${state.lib.activeRule === r.name ? 'active' : ''}" data-rule="${esc(r.name)}">
        <div class="lib-ico">${r.rail ? 'RAIL' : 'HOLE'}</div>
        <div>
          <strong style="font-size:14px">${esc(r.name)}</strong>
          <div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(r.summary)}</div>
        </div>
        <span class="pill pill-muted">${r.binding_count} 板面</span>
        <span class="pill ${r.exists ? 'pill-green' : 'pill-red'}">${r.exists ? '✓ 库件正常' : '⚠ 缺失'}</span>
        <span class="mono" style="font-size:11.5px;color:#475569;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.part_name)}</span>
      </div>`).join('');
    box.querySelectorAll('[data-rule]').forEach((el) => {
      el.onclick = () => { state.lib.activeRule = el.dataset.rule; renderLibrary(); };
    });
    const r = state.rules.find((x) => x.name === state.lib.activeRule) || state.rules[0];
    if (r) {
      state.lib.activeRule = r.name;
      $('lib-d-name').textContent = r.name;
      $('lib-d-pills').innerHTML = `
        <span class="pill ${r.exists ? 'pill-green' : 'pill-red'}">${r.exists ? '标准库可用' : '文件缺失'}</span>
        <span class="pill pill-muted">${r.has_reverse ? '支持正/反装' : '单向 / 对称'}</span>`;
      $('lib-blueprint').innerHTML = renderBlueprintSVG(r.name, null, r.summary);
      $('lib-d-sum').textContent = r.summary;
      $('lib-d-cfg').textContent = r.config;
      $('lib-d-cnt').textContent = `${r.binding_count} 处`;
      $('lib-d-path').textContent = r.part;
    }
  }

  // ==================== WIRE EVENTS & INTERACTIONS ====================
  function bindEvents() {
    $('parts-pick-folder').onclick = changePartsFolder;
    $('parts-refresh').onclick = refreshLocalParts;
    $('parts-open-folder').onclick = async () => {
      try {
        const result = await api().open_folder('library');
        if (!result.ok) toast(result.error);
      } catch (error) { toast(String(error)); }
    };
    $('parts-search').oninput = renderLocalParts;
    $('parts-category').onchange = renderLocalParts;
    // Sidebar nav & collapse
    document.querySelectorAll('[data-nav]').forEach((b) => { b.onclick = () => switchPage(b.dataset.nav); });
    $('btn-collapse').onclick = () => {
      document.documentElement.classList.toggle('narrow');
      setTimeout(() => { drawCadCanvas(); drawSw3d(); }, 220);
    };
    $('rail-open-data').onclick = async () => { const r = await api().open_folder('data'); if (!r.ok) toast(r.error); };
    $('sw-pill').onclick = () => { switchPage('sw'); runSwScan(); };
    $('top-quick-btn').onclick = () => {
      if (state.page === 'lib') openTeachModal('learn');
      else if (state.page === 'parts') changePartsFolder();
      else { switchPage('cad'); cadBrowse(state.cad.docs.length > 0); }
    };

    // CAD page buttons
    $('cad-btn-import').onclick = () => cadBrowse(false);
    $('cad-empty-import').onclick = () => cadBrowse(false);
    $('cad-btn-append').onclick = () => cadBrowse(true);
    $('cad-clear-docs').onclick = async () => {
      const res = await api().cad_clear();
      state.cad.selected.clear();
      state.cad.activeHitId = null;
      applyCadState(res, false);
      toast('已清空当前图纸列表');
    };
    $('cad-f-hits').onclick = () => { state.cad.plateFilter = 'with_hits'; $('cad-f-hits').setAttribute('aria-pressed', 'true'); $('cad-f-all').setAttribute('aria-pressed', 'false'); renderCadPlateList(); };
    $('cad-f-all').onclick = () => { state.cad.plateFilter = 'all'; $('cad-f-hits').setAttribute('aria-pressed', 'false'); $('cad-f-all').setAttribute('aria-pressed', 'true'); renderCadPlateList(); };
    $('cad-search').oninput = renderCadPlateList;
    $('cad-sel-all').onclick = () => {
      state.cad.plates.forEach((p) => p.hits.forEach((h) => state.cad.selected.add(h.id)));
      api()?.cad_save_selection([...state.cad.selected]);
      renderCadAll();
    };
    $('cad-sel-none').onclick = () => { state.cad.selected.clear(); api()?.cad_save_selection([]); renderCadAll(); };
    $('cad-plate-all').onclick = () => {
      const p = getActiveCadPlate(); if (!p) return;
      p.hits.forEach((h) => state.cad.selected.add(h.id));
      api()?.cad_save_selection([...state.cad.selected]); renderCadAll();
    };
    $('cad-plate-none').onclick = () => {
      const p = getActiveCadPlate(); if (!p) return;
      p.hits.forEach((h) => state.cad.selected.delete(h.id));
      api()?.cad_save_selection([...state.cad.selected]); renderCadAll();
    };
    $('cad-r-plate').onclick = () => { state.cad.rightScope = 'plate'; renderCadRight(); renderTopStrip(); };
    $('cad-r-sel').onclick = () => { state.cad.rightScope = 'selected'; renderCadRight(); renderTopStrip(); };
    $('cad-stage-all').onclick = cadFitAll;
    $('cad-stage-one').onclick = () => cadFitPlate(getActiveCadPlate());
    $('cad-z-in').onclick = () => { state.cad.zoom = Math.min(120, state.cad.zoom * 1.3); drawCadCanvas(); };
    $('cad-z-out').onclick = () => { state.cad.zoom = Math.max(0.12, state.cad.zoom / 1.3); drawCadCanvas(); };
    $('cad-z-fit').onclick = cadFitAll;
    $('cad-z-plate').onclick = () => cadFitPlate(getActiveCadPlate());
    $('cad-tog-contour').onclick = () => { state.cad.showContours = !state.cad.showContours; $('cad-tog-contour').classList.toggle('on', state.cad.showContours); drawCadCanvas(); };
    $('cad-tog-label').onclick = () => { state.cad.showLabels = !state.cad.showLabels; $('cad-tog-label').classList.toggle('on', state.cad.showLabels); drawCadCanvas(); };
    $('cad-view-sel').onchange = async () => {
      const doc = getActiveCadDoc(); if (!doc) return;
      const res = await api().cad_set_view(doc.fid, $('cad-view-sel').value);
      if (res.ok) { applyCadState(res, true); cadFitAll(); }
    };
    $('cad-rail-sel').onchange = async () => {
      const ns = $('cad-rail-sel').value;
      const upd = {};
      state.cad.plates.forEach((p) => p.hits.forEach((h) => { if (h.rail_count) upd[h.id] = { rail_series: ns }; }));
      if (Object.keys(upd).length) {
        const res = await api().cad_update_hits(upd);
        if (res.ok) applyCadState(res, false);
      }
    };
    $('cad-ori-fwd').onclick = () => updateActiveCadHit({ orientation: '正装' });
    $('cad-ori-rev').onclick = () => updateActiveCadHit({ orientation: '反装' });
    $('cad-rail-20').onclick = () => updateActiveCadHit({ rail_series: 'HGH20' });
    $('cad-rail-25').onclick = () => updateActiveCadHit({ rail_series: 'HGH25' });
    async function updateActiveCadHit(patch) {
      if (!state.cad.activeHitId) return;
      const res = await api().cad_update_hits({ [state.cad.activeHitId]: patch });
      if (res.ok) applyCadState(res, false);
    }
    const doBom = async () => {
      const res = await api().cad_export_bom([...state.cad.selected]);
      if (res.cancelled) return;
      toast(res.ok ? res.summary : ('导出失败：' + res.error), 4000);
    };
    $('cad-btn-bom').onclick = doBom;
    $('cad-foot-bom').onclick = doBom;
    $('cad-btn-add').onclick = openCadAddModal;
    $('cad-foot-add').onclick = openCadAddModal;

    // CAD Canvas mouse interactions
    const cc = $('cad-canvas');
    let cDrag = null;
    cc.addEventListener('wheel', (e) => {
      e.preventDefault();
      if (!getActiveCadDoc()) return;
      const r = cc.getBoundingClientRect();
      const mx = e.clientX - r.left, my = e.clientY - r.top;
      const a = cadScale();
      state.cad.zoom = Math.max(0.12, Math.min(120, state.cad.zoom * (e.deltaY < 0 ? 1.22 : 1 / 1.22)));
      const b = cadScale();
      state.cad.cx += (mx - r.width / 2) * (1 / a - 1 / b);
      state.cad.cy -= (my - r.height / 2) * (1 / a - 1 / b);
      drawCadCanvas();
    }, { passive: false });
    cc.addEventListener('mousedown', (e) => {
      if (e.button === 0 && getActiveCadDoc()) cDrag = { x: e.clientX, y: e.clientY, cx: state.cad.cx, cy: state.cad.cy, moved: false };
    });
    window.addEventListener('mousemove', (e) => {
      if (cDrag) {
        const dx = e.clientX - cDrag.x, dy = e.clientY - cDrag.y;
        if (Math.abs(dx) + Math.abs(dy) > 4) cDrag.moved = true;
        const s = cadScale();
        state.cad.cx = cDrag.cx - dx / s;
        state.cad.cy = cDrag.cy + dy / s;
        drawCadCanvas();
      }
    });
    window.addEventListener('mouseup', (e) => {
      if (!cDrag) return;
      const moved = cDrag.moved;
      cDrag = null;
      if (moved) return;
      const doc = getActiveCadDoc(); if (!doc) return;
      const r = cc.getBoundingClientRect();
      const sx = e.clientX - r.left, sy = e.clientY - r.top;
      if (sx < 0 || sy < 0 || sx > r.width || sy > r.height) return;
      const s = cadScale();
      const toPx = (x, y) => [r.width / 2 + (x - state.cad.cx) * s, r.height / 2 - (y - state.cad.cy) * s];
      const docPlates = state.cad.plates.filter((p) => p.doc_id === doc.fid);
      // 1) Hit marker click -> immediate toggle!
      let best = null;
      for (const p of docPlates) {
        for (const hit of p.hits) {
          const [hx, hy] = toPx(hit.x, hit.y);
          const d = Math.hypot(hx - sx, hy - sy);
          if (d < 14 && (!best || d < best.d)) best = { d, p, hit };
        }
      }
      if (best) {
        const hid = best.hit.id;
        if (state.cad.selected.has(hid)) state.cad.selected.delete(hid);
        else state.cad.selected.add(hid);
        state.cad.activeHitId = hid;
        state.cad.activePlateId = best.p.plate_id;
        api()?.cad_save_selection([...state.cad.selected]);
        renderCadAll();
        return;
      }
      // 2) Plate click -> select plate
      const wx = state.cad.cx + (sx - r.width / 2) / s, wy = state.cad.cy - (sy - r.height / 2) / s;
      const pl = docPlates.find((p) => wx >= p.bbox[0] && wx <= p.bbox[2] && wy >= p.bbox[1] && wy <= p.bbox[3] && pointInPoly(wx, wy, p.contour));
      if (pl) { state.cad.activePlateId = pl.plate_id; state.cad.activeHitId = pl.hits.length ? pl.hits[0].id : null; renderCadAll(); }
    });
    cc.addEventListener('dblclick', (e) => {
      const doc = getActiveCadDoc(); if (!doc) return;
      const r = cc.getBoundingClientRect();
      const sx = e.clientX - r.left, sy = e.clientY - r.top;
      const s = cadScale();
      const wx = state.cad.cx + (sx - r.width / 2) / s, wy = state.cad.cy - (sy - r.height / 2) / s;
      const pl = state.cad.plates.find((p) => p.doc_id === doc.fid && wx >= p.bbox[0] && wx <= p.bbox[2] && wy >= p.bbox[1] && wy <= p.bbox[3] && pointInPoly(wx, wy, p.contour));
      if (pl) { state.cad.activePlateId = pl.plate_id; renderCadAll(); cadFitPlate(pl); } else cadFitAll();
    });
    cc.addEventListener('mousemove', (e) => {
      if (cDrag) { $('cad-tip').classList.add('hidden'); return; }
      const doc = getActiveCadDoc(); if (!doc) return;
      const r = cc.getBoundingClientRect();
      const sx = e.clientX - r.left, sy = e.clientY - r.top;
      const s = cadScale();
      const toPx = (x, y) => [r.width / 2 + (x - state.cad.cx) * s, r.height / 2 - (y - state.cad.cy) * s];
      let best = null;
      for (const p of state.cad.plates.filter((pl) => pl.doc_id === doc.fid)) {
        for (const hit of p.hits) {
          const [hx, hy] = toPx(hit.x, hit.y);
          const d = Math.hypot(hx - sx, hy - sy);
          if (d < 14 && (!best || d < best.d)) best = { d, p, hit };
        }
      }
      const tip = $('cad-tip');
      if (best) {
        const h = best.hit;
        const spec = h.rail_length ? `${h.rule} · L=${h.rail_length}mm (${h.rail_count}孔)` : h.rule;
        tip.innerHTML = `<strong>${esc(best.p.name)} · ${esc(spec)}</strong><br/>${state.cad.selected.has(h.id) ? '已勾选（点击取消）' : '未勾选（点击选中）'} · ${esc(h.orientation)}`;
        tip.style.left = `${Math.min(sx + 14, r.width - 220)}px`;
        tip.style.top = `${Math.max(10, sy - 44)}px`;
        tip.classList.remove('hidden');
      } else tip.classList.add('hidden');
    });

    // CAD Add modal controls
    const closeAdd = () => { if (!state.cad.applyingSw) $('modal-cad-add').classList.add('hidden'); };
    $('m-add-close').onclick = closeAdd;
    $('m-add-cancel').onclick = closeAdd;
    document.querySelectorAll('[data-addmode]').forEach((b) => {
      b.onclick = () => { state.cad.addMode = b.dataset.addmode; updateAddModeUI(); };
    });
    $('m-add-rescan').onclick = runCadMatchSw;
    $('m-add-manual').onclick = async () => {
      const k = state.cad.planFocusKey;
      const it = k && state.cad.planMap[k];
      if (!it) { toast('请先点击表格中要对齐的 CAD 板件行'); return; }
      state.cad.modalBusy = true;
      $('m-add-busy').classList.remove('hidden');
      try {
        const res = await api().cad_manual_align_face(it.plate_id, [...state.cad.selected]);
        if (!res.ok) { toast('对齐失败：' + res.error, 4500); return; }
        if (!state.cad.matchReport) state.cad.matchReport = { assembly: '当前装配', config: '默认', plates: [] };
        const pRec = state.cad.matchReport.plates.find((p) => p.plate_id === res.plate_id);
        if (pRec) {
          pRec.instances = pRec.instances.filter((x) => x.plate_name !== res.instance.plate_name).concat([res.instance]);
        }
        state.cad.planChecked.add(`${res.plate_id}|${res.instance.plate_name}`);
        paintCadMatchTable(false);
        toast('已成功对齐到 SOLIDWORKS 选中板面');
      } finally {
        state.cad.modalBusy = false;
        $('m-add-busy').classList.add('hidden');
        updateModalGoBtn();
      }
    };
    $('m-add-go').onclick = async () => {
      if (state.cad.modalBusy) return;
      const items = [...state.cad.planChecked].map((k) => state.cad.planMap[k]).filter((x) => x && x.sw_plate);
      state.cad.modalBusy = true;
      state.cad.applyingSw = true;
      $('m-add-busy').classList.remove('hidden');
      updateModalGoBtn();
      try {
        const res = await api().cad_apply_sw([...state.cad.selected], items, state.cad.addMode);
        if (!res.ok) { toast('添加失败：' + res.error, 5000); return; }
        $('modal-cad-add').classList.add('hidden');
        toast(res.summary, 4500);
        if (state.cad.addMode !== 'layout_new') runSwScan();
      } finally {
        state.cad.modalBusy = false;
        state.cad.applyingSw = false;
        $('m-add-busy').classList.add('hidden');
        updateModalGoBtn();
      }
    };

    // SW Workbench buttons & filters
    $('sw-btn-scan').onclick = runSwScan;
    $('sw-btn-apply').onclick = runSwApply;
    $('sw-foot-apply').onclick = runSwApply;
    $('sw-auto-btn').onclick = () => {
      state.settings.auto_discover = !state.settings.auto_discover;
      $('sw-auto-btn').classList.toggle('on', state.settings.auto_discover);
      api()?.save_settings(state.settings);
      runSwScan();
    };
    $('sw-rule-sel').onchange = () => { state.settings.rule = $('sw-rule-sel').value; if (['HGH20', 'HGH25'].includes(state.settings.rule)) { state.settings.rail_series = state.settings.rule; $('sw-rail-sel').value = state.settings.rule; } api()?.save_settings(state.settings); renderSw(); };
    $('sw-side-sel').onchange = () => { state.settings.side = $('sw-side-sel').value; api()?.save_settings(state.settings); renderSw(); };
    $('sw-rail-sel').onchange = () => { state.settings.rail_series = $('sw-rail-sel').value; api()?.save_settings(state.settings); renderSw(); };
    $('sw-search').oninput = renderSw;
    document.querySelectorAll('.kpi-chip').forEach((el) => {
      el.onclick = () => {
        state.sw.filterState = state.sw.filterState === el.dataset.kpi ? '全部' : el.dataset.kpi;
        renderSw();
      };
    });
    const selAllTodo = () => {
      const { visible } = getFilteredSwRows();
      const todos = visible.filter((r) => r.state === '待添加' && r.xyz);
      if (!todos.length) { toast('当前条件下没有待添加的缺件'); return; }
      todos.forEach((r) => state.sw.chosen.add(r.key));
      renderSw();
    };
    $('sw-sel-todo').onclick = selAllTodo;
    $('sw-sel-all-btn').onclick = selAllTodo;
    $('sw-sel-clear').onclick = () => { state.sw.chosen.clear(); renderSw(); };
    $('sw-show-all-plates').onclick = () => { state.sw.filterPlate = null; state.sw.filterState = '全部'; renderSw(); };
    $('sw-mode-list').onclick = () => setSwViewMode('list');
    $('sw-mode-3d').onclick = () => setSwViewMode('3d');
    document.querySelectorAll('[data-preset]').forEach((b) => {
      b.onclick = () => {
        const map = { iso: [0.62, 0.28], front: [0, 0], side: [Math.PI / 2, 0], top: [0, 1.38] };
        const [y, p] = map[b.dataset.preset];
        state.sw.yaw = y; state.sw.pitch = p; state.sw.panX = 0; state.sw.panY = 0; state.sw.zoom = 1;
        drawSw3d();
      };
    });
    $('sw-btn-hi').onclick = async () => {
      const r = state.sw.rows.find((x) => x.key === state.sw.focusKey);
      if (!r) return;
      const res = await api().sw_highlight(r.plate);
      toast(res.ok ? res.summary : res.error);
    };
    $('sw-ori-fwd').onclick = () => { if (!state.sw.focusKey) return; (state.sw.overrides[state.sw.focusKey] ||= {}).orientation = '正装'; renderSw(); };
    $('sw-ori-rev').onclick = () => { if (!state.sw.focusKey) return; (state.sw.overrides[state.sw.focusKey] ||= {}).orientation = '反装'; renderSw(); };
    $('sw-rail-20').onclick = () => { if (!state.sw.focusKey) return; (state.sw.overrides[state.sw.focusKey] ||= {}).rail_series = 'HGH20'; renderSw(); };
    $('sw-rail-25').onclick = () => { if (!state.sw.focusKey) return; (state.sw.overrides[state.sw.focusKey] ||= {}).rail_series = 'HGH25'; renderSw(); };
    $('sw-btn-keep').onclick = async () => {
      const r = state.sw.rows.find((x) => x.key === state.sw.focusKey);
      if (!r) return;
      let reason = '';
      if (r.state !== '保留') {
        reason = window.prompt('填写保留原因（如：暂不安装 / 留作穿线孔）：', '暂不安装');
        if (!reason) return;
      }
      const res = await api().sw_exclude(r.key, reason, state.settings);
      if (res.ok) { state.sw.rows = res.rows; renderSw(); toast(res.summary); }
      else toast(res.error);
    };

    // 3D canvas interactions
    const sc = $('sw-canvas');
    let d3 = null;
    sc.addEventListener('contextmenu', (e) => e.preventDefault());
    sc.addEventListener('wheel', (e) => {
      e.preventDefault();
      state.sw.zoom = Math.max(0.45, Math.min(4.5, state.sw.zoom * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
      drawSw3d();
    }, { passive: false });
    sc.addEventListener('mousedown', (e) => {
      d3 = { btn: e.button, x: e.clientX, y: e.clientY, yaw: state.sw.yaw, pitch: state.sw.pitch, px: state.sw.panX, py: state.sw.panY, moved: false };
    });
    window.addEventListener('mousemove', (e) => {
      if (!d3) return;
      const dx = e.clientX - d3.x, dy = e.clientY - d3.y;
      if (Math.abs(dx) + Math.abs(dy) > 4) d3.moved = true;
      if (d3.btn === 2) { state.sw.panX = d3.px + dx; state.sw.panY = d3.py + dy; }
      else { state.sw.yaw = d3.yaw + dx * 0.009; state.sw.pitch = Math.max(-1.45, Math.min(1.45, d3.pitch + dy * 0.009)); }
      drawSw3d();
    });
    window.addEventListener('mouseup', (e) => {
      if (!d3) return;
      const moved = d3.moved, btn = d3.btn;
      d3 = null;
      if (moved || btn !== 0) return;
      const r = sc.getBoundingClientRect();
      const sx = e.clientX - r.left, sy = e.clientY - r.top;
      const hit = state.sw.hits3d.find((h) => Math.hypot(h.x - sx, h.y - sy) < 12);
      if (hit) {
        state.sw.focusKey = hit.r.key;
        if (hit.r.state === '待添加') {
          if (state.sw.chosen.has(hit.r.key)) state.sw.chosen.delete(hit.r.key);
          else state.sw.chosen.add(hit.r.key);
        }
        renderSw();
      }
    });

    // Library & Teach modal
    $('lib-btn-refresh').onclick = async () => { const res = await api().get_library(); if (res.ok) { updateRulesState(res.rules); renderLibrary(); toast('孔位库状态已刷新'); } };
    $('lib-btn-folder').onclick = () => api().open_folder('library');
    $('lib-btn-learn').onclick = () => openTeachModal('learn');
    $('lib-btn-assoc').onclick = () => openTeachModal('associate');
    $('lib-btn-del').onclick = async () => {
      if (!state.lib.activeRule) return;
      if (!window.confirm(`确定要从本地孔位库中删除「${state.lib.activeRule}」及其板面记忆吗？\n（不会删除标准配件库中的三维模型文件）`)) return;
      const res = await api().rule_delete(state.lib.activeRule);
      if (res.ok) { state.lib.activeRule = null; updateRulesState(res.rules); renderLibrary(); toast(res.summary); }
      else toast(res.error);
    };
    const closeTeach = () => $('modal-teach').classList.add('hidden');
    $('m-teach-close').onclick = closeTeach;
    $('m-teach-cancel').onclick = closeTeach;
    $('m-teach-go').onclick = async () => {
      const name = state.lib.teachMode === 'learn' ? $('m-teach-name').value.trim() : state.lib.activeRule;
      if (!name) { toast('请先填写孔型名称'); return; }
      $('m-teach-go').disabled = true;
      try {
        const res = await api().sw_teach(
          state.lib.teachMode, name, $('m-teach-side').value, $('m-teach-ori').value, $('m-teach-all').checked, state.settings
        );
        if (!res.ok) { toast(res.error, 4500); return; }
        closeTeach();
        if (res.rules) updateRulesState(res.rules);
        state.sw.rows = res.rows || state.sw.rows;
        renderLibrary(); renderSw();
        toast(res.summary);
      } finally { $('m-teach-go').disabled = false; }
    };

    // Drag visual overlay
    let dragDepth = 0;
    window.addEventListener('dragenter', (e) => { e.preventDefault(); dragDepth++; $('drop-overlay').classList.remove('hidden'); });
    window.addEventListener('dragover', (e) => e.preventDefault());
    window.addEventListener('dragleave', () => { dragDepth = Math.max(0, dragDepth - 1); if (dragDepth === 0) $('drop-overlay').classList.add('hidden'); });
    window.addEventListener('drop', (e) => { e.preventDefault(); dragDepth = 0; $('drop-overlay').classList.add('hidden'); });

    window.addEventListener('resize', () => { drawCadCanvas(); drawSw3d(); });
  }


  let localParts = { root: '', available: false, items: [] };

  async function loadLocalParts(method) {
    try {
      const result = await api()[method]();
      if (result.cancelled) return;
      if (!result.ok) { toast(result.error); return; }
      localParts = result;
      const category = $('parts-category');
      const selected = category.value;
      const names = [...new Set(result.items.map((part) => part.category))].sort();
      category.replaceChildren(new Option('全部分类', ''), ...names.map((name) => new Option(name, name)));
      if (names.includes(selected)) category.value = selected;
      renderLocalParts();
    } catch (error) { toast(String(error)); }
  }

  function refreshLocalParts() { return loadLocalParts('parts_list'); }
  function changePartsFolder() { return loadLocalParts('parts_choose_folder'); }

  function renderLocalParts() {
    const query = $('parts-search').value.trim().toLowerCase();
    const category = $('parts-category').value;
    const shown = localParts.items.filter((part) =>
      (!category || part.category === category) &&
      [part.name, part.model, part.spec, part.rule].some((text) => String(text || '').toLowerCase().includes(query))
    );
    $('parts-path').textContent = localParts.root || '请选择本地标准配件目录';
    const empty = localParts.available ? '没有符合条件的配件' : '请选择一个可用的标准配件目录';
    $('parts-list').innerHTML = shown.length ? shown.map((part, index) => `
      <tr>
        <td><strong>${esc(part.name)}</strong><br><small>${esc(part.model)}</small></td>
        <td>${esc(part.category)}</td>
        <td>${esc(part.rule || part.spec || part.kind)}</td>
        <td><button type="button" class="btn-ghost btn-sm" data-part-row="${index}" data-part-action="parts_open">打开</button>
        <button type="button" class="btn-secondary btn-sm" data-part-row="${index}" data-part-action="parts_insert"
          ${part.kind === 'SLDASM' || part.kind === 'SLDPRT' ? '' : 'disabled'}>插入 SW</button></td>
      </tr>`).join('') : `<tr><td colspan="4">${empty}</td></tr>`;
    $('parts-list').querySelectorAll('[data-part-row]').forEach((button) => {
      button.onclick = async () => {
        button.disabled = true;
        try {
          const result = await api()[button.dataset.partAction](shown[Number(button.dataset.partRow)].id);
          toast(result.ok ? result.summary : result.error);
        } catch (error) { toast(String(error)); }
        finally { button.disabled = false; }
      };
    });
  }

  function openTeachModal(mode) {
    if (mode === 'associate' && !state.lib.activeRule) { toast('请先在左侧选中一个已有孔型'); return; }
    state.lib.teachMode = mode;
    $('m-teach-title').textContent = mode === 'learn' ? '记住新样件' : `关联新板面 · ${state.lib.activeRule}`;
    $('m-teach-desc').innerHTML = mode === 'learn'
      ? '在 SOLIDWORKS 装配体中按住 <b>Ctrl</b>，依次选择：<br/>1. 特征树中已装好的样件（零件或子装配）<br/>2. 板件的安装平面<br/>3. 定位孔圆边，再依次选同组辅助螺孔圆边。'
      : `使用规则 <b>${esc(state.lib.activeRule)}</b>。在 SOLIDWORKS 装配体中按住 <b>Ctrl</b>，依次选择：<br/>1. 新板件的安装平面<br/>2. 定位孔圆边<br/>3. 若规则含辅助孔，再选择第一个辅助孔圆边。`;
    $('m-teach-name-wrap').classList.toggle('hidden', mode !== 'learn');
    $('m-teach-ori-wrap').classList.toggle('hidden', mode !== 'learn');
    $('m-teach-name').value = '';
    $('modal-teach').classList.remove('hidden');
  }

  // ==================== BOOTSTRAP ====================
  async function boot() {
    bindEvents();
    const res = await api().get_bootstrap();
    if (res.ok) {
      state.settings = res.settings;
      updateRulesState(res.rules);
      $('sw-rule-sel').value = state.settings.rule;
      $('sw-side-sel').value = state.settings.side;
      $('sw-rail-sel').value = state.settings.rail_series;
      $('sw-auto-btn').classList.toggle('on', !!state.settings.auto_discover);
    }
    switchPage('cad');
    $('sw-3d-presets').classList.add('hidden');
    // Start initial SW auto-scan quietly in background!
    setTimeout(() => runSwScan(), 250);
  }

  if (window.pywebview) boot();
  else window.addEventListener('pywebviewready', boot);
})();
