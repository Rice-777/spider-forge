/* ==========================================================================
   SpiderForge · 详情页配置
   - 一个地址一条记录：整页 XPath，不锚定容器、不翻页
   - 「加载页面」走 /api/preview（真跑一遍只采集的生成代码），点选在 iframe 里做
   - 代码实时生成：/api/generate 带 kind=detail
   ========================================================================== */
(function () {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  // 属性也是用它拼的（value="${esc(f.expr)}"），引号必须转义：
  // 默认字段 //h1[@class="article-title"] 里的双引号会把 value 截断成 //h1[@class=
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const debounce = (fn, ms = 350) => {
    let timer;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), ms);
    };
  };
  const highlight = (code) => window.PyHighlight.python(code);
  const highlightHtml = (source) => window.PyHighlight.html(source);
  const BODY_METHODS = ['POST', 'PUT', 'PATCH', 'DELETE'];

  function toast(msg) {
    const el = $('#toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(el.__t);
    el.__t = setTimeout(() => el.classList.remove('show'), 1800);
  }

  /* ------------------------------ 状态 ------------------------------ */
  // 详情页默认只有一个字段：正文。标题/时间这些列表里已经有了，
  // 详情要的通常就是正文（要别的自己点选加，别默认塞一堆没取到的字段）。
  const DEFAULT_FIELDS = [
    { label: '正文', name: 'content', expr: '//div[@class="article-body"]', kind: 'html', attr: '', many: false },
  ];

  const state = {
    url: '/story/1024',
    method: 'GET',
    fakeUa: false,
    dataAsJson: true,
    lib: 'requests',
    asyncMode: false,
    impersonate: 'chrome',
    renderMode: 0,
    fields: DEFAULT_FIELDS.map((f) => ({ ...f })),
    activeField: 0,
    response: null,
  };

  let currentCode = '';
  let currentName = 'detail.py';

  /* ------------------------------ 请求配置 ------------------------------ */
  function parseJsonInput(id, allowString) {
    const raw = $(id).value.trim();
    if (!raw) return { value: null, label: '空', ok: true };
    try {
      const value = JSON.parse(raw);
      if (allowString && typeof value === 'string') {
        return { value, label: `${value.length} 字符`, ok: true };
      }
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('需要 JSON 对象');
      const count = Object.keys(value).length;
      return { value, label: count ? `${count} 项` : '空', ok: true };
    } catch (err) {
      return { value: null, label: 'JSON 有误', ok: false };
    }
  }

  const JSON_FIELDS = [
    ['#headersJson', '#headersTip', false],
    ['#paramsJson', '#paramsTip', false],
    ['#dataJson', '#dataTip', true],
  ];

  function requestFields() {
    return {
      headers: parseJsonInput('#headersJson').value || {},
      params: parseJsonInput('#paramsJson').value || {},
      data: parseJsonInput('#dataJson', true).value,
    };
  }

  function refreshJsonTips() {
    JSON_FIELDS.forEach(([id, tipId, allowString]) => {
      const result = parseJsonInput(id, allowString);
      const tip = $(tipId);
      const extra = id === '#headersJson' && state.fakeUa && result.ok ? ' · 随机 UA' : '';
      tip.textContent = result.label + extra;
      tip.className = result.ok ? (result.value ? 'tri-tip ok' : 'tri-tip') : 'tri-tip bad';
    });
  }

  function syncMethod() {
    const hasBody = BODY_METHODS.includes(state.method);
    $('#dataCol').hidden = !hasBody;
    $('#reqGrid').classList.toggle('no-data', !hasBody);
  }

  $('#url').addEventListener('input', (e) => {
    state.url = e.target.value;
    syncMethod();
    scheduleGenerate();
  });
  $('#method').addEventListener('change', (e) => {
    state.method = e.target.value;
    syncMethod();
    scheduleGenerate();
  });
  ['#headersJson', '#paramsJson', '#dataJson'].forEach((id) => {
    $(id).addEventListener('input', () => { refreshJsonTips(); scheduleGenerate(); });
    $(id).addEventListener('paste', () => setTimeout(refreshJsonTips, 0));
  });
  $('#dataAsJson').addEventListener('change', (e) => {
    state.dataAsJson = e.target.checked;
    scheduleGenerate();
  });
  $('#fakeUa').addEventListener('change', (e) => {
    state.fakeUa = e.target.checked;
    refreshJsonTips();
    scheduleGenerate();
  });

  /* ------------------------------ 采集引擎 ------------------------------ */
  $('#libCards').addEventListener('click', (e) => {
    const card = e.target.closest('.card');
    if (!card) return;
    state.lib = card.dataset.lib;
    $$('#libCards .card').forEach((c) => c.classList.toggle('active', c === card));
    syncLib();
    scheduleGenerate();
  });
  $('#asyncSeg').addEventListener('click', (e) => {
    const btn = e.target.closest('.seg-item');
    if (!btn) return;
    state.asyncMode = btn.dataset.async === '1';
    $$('#asyncSeg .seg-item').forEach((b) => b.classList.toggle('active', b === btn));
    syncLib();
    scheduleGenerate();
  });
  $('#impersonate').addEventListener('change', (e) => {
    state.impersonate = e.target.value;
    scheduleGenerate();
  });
  $('#renderMode').addEventListener('change', (e) => {
    state.renderMode = Number(e.target.value) || 0;
    scheduleGenerate();
  });

  function syncLib() {
    const isPwr = state.lib === 'pwr_render';
    if (isPwr && state.asyncMode) {
      state.asyncMode = false;
      $$('#asyncSeg .seg-item').forEach((b) => b.classList.toggle('active', b.dataset.async === '0'));
    }
    $('#asyncSeg').hidden = isPwr;
    $('#impersonateWrap').hidden = state.lib !== 'curl_cffi';
    $('#renderModeWrap').hidden = !isPwr;
    $('#engineLabel').textContent = isPwr
      ? 'pwr_render · 同步'
      : `${state.lib} · ${state.asyncMode ? '异步' : '同步'}`;
  }

  /* ------------------------------ 解析字段 ------------------------------ */
  function renderFields() {
    $('#fieldList').innerHTML = state.fields.map((f, i) => `
      <div class="field-item ${i === state.activeField ? 'active' : ''}" data-index="${i}">
        <div class="fi-top">
          <input class="input fi-name" data-k="label" value="${esc(f.label)}" placeholder="字段名">
          <select class="input fi-kind" data-k="kind">
            ${[
              ['text', '取文本'],
              ['html', '取 HTML'],
              ['attr', '取属性'],
              ['many', '取全部'],
            ].map(([v, t]) => `<option value="${v}" ${f.kind === v || (v === 'many' && f.many) ? 'selected' : ''}>${t}</option>`).join('')}
          </select>
          <input class="input fi-attr" data-k="attr" value="${esc(f.attr)}" placeholder="href"
                 ${f.kind === 'attr' ? '' : 'hidden'}>
          <button class="kv-del" data-del="${i}" title="删除">×</button>
        </div>
        <input class="input mono fi-expr" data-k="expr" value="${esc(f.expr)}" spellcheck="false"
               title="${esc(f.expr)}" placeholder="整页 XPath，如 //h1/text()">
        <div class="fi-preview" data-i="${i}"></div>
      </div>
    `).join('');
  }

  $('#fieldList').addEventListener('input', (e) => {
    const row = e.target.closest('.field-item');
    if (!row) return;
    const index = Number(row.dataset.index);
    const key = e.target.dataset.k;
    if (!key) return;
    state.fields[index][key] = e.target.value;
    if (key === 'label') state.fields[index].name = nameOf(e.target.value, index);
    state.activeField = index;
    scheduleGenerate();
  });

  $('#fieldList').addEventListener('change', (e) => {
    const row = e.target.closest('.field-item');
    if (!row || e.target.dataset.k !== 'kind') return;
    const index = Number(row.dataset.index);
    const value = e.target.value;
    state.fields[index].many = value === 'many';
    state.fields[index].kind = value === 'many' ? 'text' : value;
    renderFields();
    scheduleGenerate();
  });

  $('#fieldList').addEventListener('click', (e) => {
    const del = e.target.closest('[data-del]');
    if (del) {
      state.fields.splice(Number(del.dataset.del), 1);
      state.activeField = Math.max(0, Math.min(state.activeField, state.fields.length - 1));
      renderFields();
      scheduleGenerate();
      return;
    }
    const row = e.target.closest('.field-item');
    if (row && !e.target.closest('input, select, button')) {
      state.activeField = Number(row.dataset.index);
      renderFields();
      updatePickHint();
    }
  });

  $('#btnAddField').addEventListener('click', () => {
    const index = state.fields.length + 1;
    state.fields.push({ label: `字段${index}`, name: `field_${index}`, expr: '', kind: 'text', attr: '', many: false });
    state.activeField = state.fields.length - 1;
    renderFields();
    scheduleGenerate();
  });

  const CN_NAMES = { 标题: 'title', 发布时间: 'date', 正文: 'content', 附件: 'attachment', 作者: 'author', 来源: 'source' };

  function nameOf(label, index) {
    const text = String(label || '').trim();
    if (CN_NAMES[text]) return CN_NAMES[text];
    const ascii = text.toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '');
    return ascii || `field_${index + 1}`;
  }

  function updatePickHint() {
    const field = state.fields[state.activeField];
    $('#pickHint').textContent = field
      ? `点页面元素填入「${field.label || field.name}」`
      : '点页面元素填入字段';
  }

  /* ------------------------------ 加载页面 / 点选 ------------------------------ */
  const frame = $('#frame');
  let pageLoaded = false;
  let ignoreFrameSize = false;   // 换页期间忽略旧页面迟到的宽度上报

  function buildDoc(html, baseUrl) {
    const origin = /^https?:/i.test(baseUrl || '') ? new URL(baseUrl).origin + '/' : location.origin + '/';
    const head = `<base href="${origin}"><style>html{cursor:crosshair!important}</style>`;
    const script = '<scr' + 'ipt>(' + window.ForgePicker.runtime.toString() + ')({container:false});</scr' + 'ipt>';
    let out = html;
    if (/<head[^>]*>/i.test(out)) out = out.replace(/<head[^>]*>/i, (m) => m + head);
    else if (/<html[^>]*>/i.test(out)) out = out.replace(/<html[^>]*>/i, (m) => `${m}<head>${head}</head>`);
    else out = head + out;
    if (/<\/body>/i.test(out)) out = out.replace(/<\/body>/i, script + '</body>');
    else out = out + script;
    return out;
  }

  window.addEventListener('message', (e) => {
    const data = e.data || {};
    if (!data.__picker) return;
    if (data.type === 'ready') {
      pageLoaded = true;
      ignoreFrameSize = false;
      const fs = document.getElementById('frameScroll');
      if (fs) fs.style.removeProperty('--frame-min');
      schedulePreview();
      return;
    }
    if (data.type === 'preview-result') {
      const fn = previewWaiters.get(data.id);
      if (fn) { previewWaiters.delete(data.id); fn(data); }
      return;
    }
    if (data.type === 'size') {
      if (ignoreFrameSize) return;
    // iframe 里的页面比视口宽：撑开 iframe，让外层 .frame-scroll 出横向滚动条
    const box = document.getElementById('frameScroll');
    const w = Math.max(320, Math.min(4000, Number(data.width) || 0));
    const cur = parseFloat(box.style.getPropertyValue('--frame-min')) || 0;
    if (w > cur) box.style.setProperty('--frame-min', w + 'px');   // 只增不减，避免来回抖
    return;
  }

  if (data.type === 'select') {
      applyPicked(data);
    }
  });

  function applyPicked(data) {
    if (!state.fields.length) {
      toast('先加一个字段');
      return;
    }
    const index = Math.min(state.activeField, state.fields.length - 1);
    const field = state.fields[index];
    field.expr = data.xpath;
    if (field.kind === 'attr') {
      const attrs = data.attrs || {};
      field.attr = ['href', 'src', 'data-src', 'content', 'alt', 'title'].find((k) => k in attrs) || 'href';
    }
    if (!field.name || /^field_\d+$/.test(field.name)) {
      field.name = nameOf(field.label, index);
    }
    // 填完自动跳到下一个还空着的字段，点选能连着点
    const nextEmpty = state.fields.findIndex((f, i) => i > index && !f.expr);
    if (nextEmpty >= 0) state.activeField = nextEmpty;
    renderFields();
    updatePickHint();
    scheduleGenerate();
    $('#stageStatus').textContent = `已填入「${field.label || field.name}」：命中 ${data.matches} 处`;
  }

  async function loadPage() {
    const url = state.url.trim();
    if (!url) return toast('先填详情页地址');
    const status = $('#stageStatus');
    status.textContent = '加载中…';
    $('#btnLoad').disabled = true;
    try {
      const req = requestFields();
      const res = await fetch('/api/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          kind: 'detail',
          url,
          method: state.method,
          headers: req.headers,
          params: req.params,
          data: req.data === null ? {} : req.data,
          data_as_json: state.dataAsJson,
          fake_useragent: state.fakeUa,
          fetch: { lib: state.lib, async_mode: state.asyncMode, impersonate: state.impersonate, render_mode: state.renderMode },
        }),
      });
      if (!res.ok) {
        const detail = await res.json().catch(() => ({}));
        throw new Error(detail.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      state.response = data;
      const html = String(data.html || '');
      pageLoaded = false;
      $('#stageEmpty').classList.add('hide');
      ignoreFrameSize = true;
      const fs = document.getElementById('frameScroll');
      if (fs) fs.style.removeProperty('--frame-min');
      frame.srcdoc = buildDoc(html, data.url || url);   // base 用服务端 resolve 过的请求地址
      $('#sourceOut').innerHTML = highlightHtml(html);
      switchView('pick');
      unlockParse();
      const kb = (Number(data.bytes) / 1024).toFixed(1);
      status.textContent = `${data.content_type.split(';')[0]} · ${kb} KB · ${data.elapsed_ms} ms`;
    } catch (err) {
      status.textContent = `加载失败：${err.message}`;
      toast(`加载失败：${err.message}`);
    } finally {
      $('#btnLoad').disabled = false;
    }
  }

  $('#btnLoad').addEventListener('click', loadPage);

  function unlockParse() {
    $('#parseLock').hidden = true;
    $('#fieldEditor').hidden = false;
    $('#fieldHint').textContent = '点页面元素填入选中字段';
  }

  /* 舞台视图 */
  function switchView(view) {
    $$('#stageTabs .tab').forEach((t) => t.classList.toggle('active', t.dataset.view === view));
    $$('.view').forEach((v) => v.classList.toggle('active', v.dataset.view === view));
  }
  $('#stageTabs').addEventListener('click', (e) => {
    const tab = e.target.closest('.tab');
    if (!tab) return;
    if (tab.dataset.view === 'pick' && !pageLoaded) {
      toast('先加载页面才能点选');
      return;
    }
    switchView(tab.dataset.view);
  });

  /* 内置示例：/story/1024 是一条现成的详情页 */
  function applyDemo() {
    state.url = '/story/1024';
    state.method = 'GET';
    state.lib = 'requests';
    state.asyncMode = false;
    state.renderMode = 0;
    state.fields = DEFAULT_FIELDS.map((f) => ({ ...f }));
    state.activeField = 0;
    $('#url').value = state.url;
    $('#method').value = 'GET';
    $('#renderMode').value = '0';
    $('#headersJson').value = '{}';
    $('#paramsJson').value = '{}';
    $('#dataJson').value = '{}';
    $('#fakeUa').checked = false;
    $$('#libCards .card').forEach((c) => c.classList.toggle('active', c.dataset.lib === 'requests'));
    $$('#asyncSeg .seg-item').forEach((b) => b.classList.toggle('active', b.dataset.async === '0'));
    syncLib();
    syncMethod();
    renderFields();
    updatePickHint();
    loadPage();
    window.clearableSync && window.clearableSync();
    toast('已载入详情页示例');
  }
  $('#btnDemoInline').addEventListener('click', applyDemo);

  /* ------------------------------ 生成代码 ------------------------------ */
  function payload() {
    const req = requestFields();
    return {
      kind: 'detail',
      url: state.url.trim(),
      method: state.method,
      headers: req.headers,
      params: req.params,
      data: req.data === null ? {} : req.data,
      data_as_json: state.dataAsJson,
      fake_useragent: state.fakeUa,
      fetch: { lib: state.lib, async_mode: state.asyncMode, impersonate: state.impersonate, render_mode: state.renderMode },
      parse: {
        mode: 'lxml',
        item_xpath: '',
        abs_url: true,
        fields: state.fields.map((f) => ({
          name: f.name,
          label: f.label || '',
          expr: f.expr,
          kind: f.many ? 'text' : f.kind,
          attr: f.attr || '',
          many: !!f.many,
        })),
      },
    };
  }

  /** CONFIG 是否写全量（勾上「完整配置」）。只影响生成的文本，不影响运行。 */
  function isFullConfig() {
    const box = document.getElementById('cfgFull');
    return !!(box && box.checked);
  }

  /** 是否保留注释（勾上「保留注释」）。不勾时生成的代码里没有 # 注释。 */
  function keepComments() {
    const box = document.getElementById('cfgComments');
    return !!(box && box.checked);
  }

  // 连改字段会并发多个 /api/generate，旧响应回来得晚会把新代码盖掉
  let genSeq = 0;

  async function generate() {
    const seq = ++genSeq;
    try {
      const res = await fetch('/api/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...payload(), full: isFullConfig(), comments: keepComments() }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (seq !== genSeq) return;          // 已经有更新的请求在跑，这份结果作废
      currentCode = data.code;
      currentName = data.filename;
      $('#codeOut').innerHTML = highlight(currentCode);
      $('#cpTitle').textContent = currentName;
      const lines = currentCode.split('\n').length;
      const kb = (new Blob([currentCode]).size / 1024).toFixed(1);
      $('#cpMeta').textContent = `${lines} 行 · ${kb} KB`;
      renderChips(data);
      schedulePreview();
    } catch (err) {
      if (seq !== genSeq) return;
      $('#codeOut').textContent = `生成失败：${err.message}`;
    }
  }

  function renderChips(data) {
    const chips = [];
    chips.push('<span class="mode-chip">详情页 · 一个地址一条记录</span>');
    const filled = state.fields.filter((f) => f.expr.trim()).length;
    chips.push(`<span class="mode-chip">字段 ${filled} 个</span>`);
    chips.push('<span class="mode-chip">导入 forge_core</span>');
    if (isFullConfig()) chips.push('<span class="mode-chip">完整配置</span>');
    if (!data.warnings.length) chips.push('<span class="ok-chip">✓ 代码可直接运行</span>');
    else data.warnings.forEach((w) => chips.push(`<span class="warn-chip">! ${esc(w)}</span>`));
    $('#cpChips').innerHTML = chips.join('');
  }

  const scheduleGenerate = debounce(generate, 320);

  /* 字段下的「真实值」：把规则丢给 iframe 在整页上算一次（纯前端） */
  let previewSeq = 0;
  const previewWaiters = new Map();

  function runPreview() {
    const box = $('#fieldList');
    const cells = box.querySelectorAll('.fi-preview');
    if (!pageLoaded) {
      cells.forEach((el) => { el.textContent = ''; el.className = 'fi-preview'; });
      return;
    }
    const rows = state.fields
      .map((f, i) => ({ i, expr: (f.expr || '').trim(), kind: f.many ? 'text' : f.kind, attr: f.attr || '' }))
      .filter((r) => r.expr);
    cells.forEach((el) => { el.textContent = ''; el.className = 'fi-preview'; });
    if (!rows.length) return;

    const id = ++previewSeq;
    previewWaiters.set(id, (data) => {
      (data.values || []).forEach((v, k) => {
        const row = rows[k];
        if (!row) return;
        const cell = box.querySelector('.fi-preview[data-i="' + row.i + '"]');
        if (!cell) return;
        if (v.error) {
          cell.textContent = '取值出错：' + v.error;
          cell.classList.add('bad');
        } else if (!v.value) {
          const tail = (row.expr || '').replace(/\/+$/, '').split('/').pop() || '';
          cell.textContent = /^[A-Za-z][\w-]*$/.test(tail)
            ? `取不到值：/${tail} 若是属性名，要写成 /@${tail}，或把类型改成「取属性」`
            : '取不到值（检查路径或属性名）';
          cell.classList.add('bad');
        } else {
          cell.textContent = '→ ' + v.value + (v.count > 1 ? ' …等 ' + v.count + ' 条' : '');
        }
      });
    });
    frame.contentWindow?.postMessage({ __picker: true, type: 'preview', id, fields: rows }, '*');
    setTimeout(() => { previewWaiters.delete(id); }, 5000);
  }

  const schedulePreview = debounce(runPreview, 450);

  /* ------------------------------ 代码面板 ------------------------------ */
  const panel = $('#codePanel');
  const cpHead = $('#cpHead');
  let dragging = false;
  let offsetX = 0;
  let offsetY = 0;

  cpHead.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button')) return;
    const rect = panel.getBoundingClientRect();
    panel.style.left = `${rect.left}px`;
    panel.style.top = `${rect.top}px`;
    panel.style.right = 'auto';
    panel.style.bottom = 'auto';
    offsetX = e.clientX - rect.left;
    offsetY = e.clientY - rect.top;
    dragging = true;
    cpHead.setPointerCapture(e.pointerId);
  });
  cpHead.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    const x = Math.min(Math.max(-panel.offsetWidth + 120, e.clientX - offsetX), window.innerWidth - 120);
    const y = Math.min(Math.max(0, e.clientY - offsetY), window.innerHeight - 60);
    panel.style.left = `${x}px`;
    panel.style.top = `${y}px`;
  });
  cpHead.addEventListener('pointerup', (e) => {
    dragging = false;
    try { cpHead.releasePointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  });

  $('#btnCollapse').addEventListener('click', () => panel.classList.toggle('collapsed'));
  $('#btnPanel').addEventListener('click', () => {
    panel.classList.toggle('hidden');
    if (!panel.classList.contains('hidden')) panel.classList.remove('collapsed');
  });

  /* 右下角自绘缩放柄 */
  const cpResize = $('#cpResize');
  let resizing = false;
  let sizeBase = null;
  cpResize.addEventListener('pointerdown', (e) => {
    if (panel.classList.contains('collapsed')) return;
    e.preventDefault();
    e.stopPropagation();
    const rect = panel.getBoundingClientRect();
    panel.style.left = `${rect.left}px`;
    panel.style.top = `${rect.top}px`;
    panel.style.right = 'auto';
    panel.style.bottom = 'auto';
    panel.style.width = `${rect.width}px`;
    panel.style.height = `${rect.height}px`;
    sizeBase = { w: rect.width, h: rect.height, x: e.clientX, y: e.clientY };
    resizing = true;
    cpResize.setPointerCapture(e.pointerId);
  });
  cpResize.addEventListener('pointermove', (e) => {
    if (!resizing || !sizeBase) return;
    const w = Math.min(Math.max(340, sizeBase.w + (e.clientX - sizeBase.x)), window.innerWidth - 40);
    const h = Math.min(Math.max(180, sizeBase.h + (e.clientY - sizeBase.y)), window.innerHeight - 40);
    panel.style.width = `${w}px`;
    panel.style.height = `${h}px`;
  });
  const endResize = (e) => {
    if (!resizing) return;
    resizing = false;
    try { cpResize.releasePointerCapture(e.pointerId); } catch (err) { /* ignore */ }
  };
  cpResize.addEventListener('pointerup', endResize);
  cpResize.addEventListener('pointercancel', endResize);

  $('#btnCopy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(currentCode);
      toast('代码已复制');
    } catch (err) {
      toast('复制失败，请手动选择');
    }
  });

  $('#btnDownload').addEventListener('click', () => {
    const blob = new Blob([currentCode], { type: 'text/x-python;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = currentName;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    toast(`已下载 ${currentName}`);
  });

  const cfgFullBox = document.getElementById('cfgFull');
  if (cfgFullBox) cfgFullBox.addEventListener('change', () => generate());
  const cfgCmtBox = document.getElementById('cfgComments');
  if (cfgCmtBox) cfgCmtBox.addEventListener('change', () => generate());

  $('#btnRunTest').addEventListener('click', () => {
  if (!currentCode.trim()) return toast('还没有可运行的代码');
  const target = state.url.startsWith('/') ? `${location.origin}${state.url}` : state.url;
  const meta = {
    url: target,
    engine: `${state.lib} · ${state.lib === 'pwr_render' ? '同步' : (state.asyncMode ? '异步' : '同步')}`,
    parse: 'lxml + XPath · 详情页',
    filename: currentName,
    timeout: 120,
    type: 'detail',
  };
  try {
    localStorage.setItem('forge.run.code', currentCode);
    localStorage.setItem('forge.run.meta', JSON.stringify(meta));
    // 配置一起带过去：仅作编辑页详情地址兜底提示；保存时由后端从代码 CONFIG 提取快照
    localStorage.setItem('forge.run.config', JSON.stringify(payload()));
  } catch (err) {
    toast('代码太大，无法带到编辑运行页');
    return;
  }
  window.open('/editor?type=detail&test=1', '_blank');
});

/* ------------------------------ 初始化 ------------------------------ */
  function init() {
    $('#url').value = state.url;
    $('#method').value = state.method;
    $('#renderMode').value = String(state.renderMode || 0);
    refreshJsonTips();
    syncLib();
    syncMethod();
    renderFields();
    updatePickHint();
    generate();
  }

  init();
})();
