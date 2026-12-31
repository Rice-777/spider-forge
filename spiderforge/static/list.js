/* ==========================================================================
   SpiderForge · 可视化配置生成（列表页）
   ========================================================================== */

/* ------------------------------ 基础工具 ------------------------------ */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const debounce = (fn, ms = 350) => {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
};

function toast(msg) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el.__t);
  el.__t = setTimeout(() => el.classList.remove('show'), 1800);
}

/* ------------------------------ 状态 ------------------------------ */
// 翻页默认值：结束页 5（翻到空页会自动停）；offset 模式下 offset = (页码 - 1) × count
const DEFAULT_PAGE = {
  mode: 'none', start: 1, end: 5, step: 1, key: 'page', sample: '',
  where: 'params', offsetKey: 'offset', countKey: 'count', count: 20,
};

const state = {
  url: '/demo',
  method: 'GET',
  // 请求头 / 参数 / 请求体都是 JSON 编辑框里的文本，这里只存开关
  dataAsJson: true,
  fakeUa: false,        // headers 列的「随机 UA」开关
  lib: 'requests',
  asyncMode: false,
  impersonate: 'chrome',
  renderMode: 0,
  parseMode: 'lxml',
  modeTouched: false,
  jsonRoot: '',
  itemXpath: '',
  itemCount: 0,
  absUrl: true,
  pickTarget: 'field',   // field | container
  page: { ...DEFAULT_PAGE },
  fields: [],
  // 第一步拿到的响应：null = 还没加载过，解析方式全部锁着
  response: null,
};

// 默认三件套：标题 / URL / 发布时间（拿到响应后才出现）
const DEFAULT_FIELDS = [
  { label: '标题', name: 'title', expr: '', kind: 'text', attr: '', many: false },
  { label: 'URL', name: 'url', expr: '', kind: 'attr', attr: 'href', many: false },
  { label: '发布时间', name: 'date', expr: '', kind: 'text', attr: '', many: false },
];

let currentCode = '';
let currentName = 'spider.py';
let pageLoaded = false;
let pending = null;     // 最近一次点选的元素信息
let ignoreFrameSize = false;   // 换页期间忽略旧页面迟到的宽度上报

/* ------------------------------ 请求配置（三个 JSON） ------------------------------ */
// 这些方法才有请求体：data 列跟着方法显隐
const BODY_METHODS = ['POST', 'PUT', 'PATCH', 'DELETE'];

/** 解析一个 JSON 输入框，只返回结果，不碰界面。 */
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

/** 给生成器用的配置：非法 JSON 一律当空对象，前端只负责出 demo */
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

/* ------------------------------ 基础配置 ------------------------------ */
function syncMethod() {
  const hasBody = BODY_METHODS.includes(state.method);
  $('#dataCol').hidden = !hasBody;
  $('#reqGrid').classList.toggle('no-data', !hasBody);
  renumberGroups();
  // 切方法以后原来的响应可能对不上了，提示重新加载
  syncParseMode();
}

/** 隐藏的分组不占编号，重排一下免得序号跳号 */
function renumberGroups() {
  let n = 0;
  $$('.side .group').forEach((group) => {
    if (group.hidden) return;
    n += 1;
    const idx = $('.idx', group);
    if (idx) idx.textContent = String(n);
  });
}

$('#url').addEventListener('input', (e) => {
  state.url = e.target.value;
  syncMethod();
  if (state.page.mode === 'url') $('#pagePreview').textContent = pagePreviewText();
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

/* ------------------------------ 翻页 ------------------------------ */
function pagePreviewText() {
  const { mode, start, end, step, key, sample, where, offsetKey, countKey, count } = state.page;
  if (mode === 'none') return '—';
  const pages = [];
  for (let n = start; n <= end && pages.length < 6; n += Math.max(step, 1)) pages.push(n);
  if (mode === 'url') {
    if (!sample.trim()) return '填「第 2 页地址」后，会反推第 3、4… 页的地址';
    return `第 1 页 ${state.url.trim()} → 第 2 页 ${sample.trim()}`;
  }
  if (mode === 'offset') {
    if (where === 'data' && !BODY_METHODS.includes(state.method)) {
      return '请求体只对 POST / PUT / PATCH / DELETE 生效，GET 请选「查询参数」';
    }
    const size = Math.max(1, Number(count) || 20);
    const offsets = pages.map((n) => (n - 1) * size);
    const moreOffset = end - start + 1 > pages.length ? ' …' : '';
    return `${where === 'data' ? '请求体' : 'params'}：${offsetKey || 'offset'}=${offsets.join(', ')}${moreOffset}（${countKey || 'count'}=${size}）`;
  }
  const more = end - start + 1 > pages.length ? ' …' : '';
  return `${mode === 'data' ? '请求体' : 'params'}：${key}=${pages.join(', ')}${more}`;
}

function syncPage() {
  const mode = state.page.mode;
  const on = mode !== 'none';
  const multi = state.page.end > state.page.start;
  $('#pageOpts').hidden = !on;
  $('#pageSampleWrap').hidden = mode !== 'url';
  $('#pageKeyWrap').hidden = mode !== 'params' && mode !== 'data';
  $('#pageOffsetWrap').hidden = mode !== 'offset';
  $('#pageOffsetKeyWrap').hidden = mode !== 'offset';
  $$('#pageMode .seg-item').forEach((b) => b.classList.toggle('active', b.dataset.page === mode));
  $('#pageHint').textContent = !on ? '不翻页' : (multi ? `第 ${state.page.start} → ${state.page.end} 页` : '结束页要大于起始页');
  $('#pagePreview').textContent = pagePreviewText();
  renumberGroups();
}

/** 把 state 写回输入框（初始化 / 载入示例时用） */
function renderPage() {
  $('#pageStart').value = state.page.start;
  $('#pageEnd').value = state.page.end;
  $('#pageStep').value = state.page.step;
  $('#pageKey').value = state.page.key;
  $('#pageSample').value = state.page.sample;
  $('#pageWhere').value = state.page.where;
  $('#pageOffsetKey').value = state.page.offsetKey;
  $('#pageCountKey').value = state.page.countKey;
  $('#pageCount').value = state.page.count;
  syncPage();
}

$('#pageMode').addEventListener('click', (e) => {
  const btn = e.target.closest('.seg-item');
  if (!btn) return;
  state.page.mode = btn.dataset.page;
  if (state.page.mode === 'params' && !state.page.key) state.page.key = 'page';
  syncPage();
  scheduleGenerate();
});
$('#pageSample').addEventListener('input', (e) => { state.page.sample = e.target.value; syncPage(); scheduleGenerate(); });
$('#pageKey').addEventListener('input', (e) => { state.page.key = e.target.value; syncPage(); scheduleGenerate(); });
$('#pageWhere').addEventListener('change', (e) => {
  state.page.where = e.target.value;
  if (state.page.where === 'data' && !BODY_METHODS.includes(state.method)) {
    $('#method').value = 'POST';
    state.method = 'POST';
    syncMethod();
  }
  syncPage();
  scheduleGenerate();
});
$('#pageOffsetKey').addEventListener('input', (e) => { state.page.offsetKey = e.target.value; syncPage(); scheduleGenerate(); });
$('#pageCountKey').addEventListener('input', (e) => { state.page.countKey = e.target.value; syncPage(); scheduleGenerate(); });
$('#pageCount').addEventListener('input', (e) => {
  state.page.count = Math.max(1, Number(e.target.value) || 20);
  $('#pagePreview').textContent = pagePreviewText();
  scheduleGenerate();
});
[['#pageStart', 'start'], ['#pageEnd', 'end'], ['#pageStep', 'step']].forEach(([id, key]) => {
  $(id).addEventListener('input', (e) => {
    state.page[key] = Math.max(1, Number(e.target.value) || 1);
    $('#pagePreview').textContent = pagePreviewText();
    $('#pageHint').textContent = state.page.end > state.page.start ? `第 ${state.page.start} → ${state.page.end} 页` : '结束页要大于起始页';
    scheduleGenerate();
  });
});

/* ------------------------------ 引擎 / 解析方式 ------------------------------ */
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

$('#parseCards').addEventListener('click', (e) => {
  const card = e.target.closest('.card');
  if (!card) return;
  if (!state.response) {
    toast('先在右侧「加载页面」拿到响应');
    return;
  }
  state.parseMode = card.dataset.parse;
  state.modeTouched = true;
  $$('#parseCards .card').forEach((c) => c.classList.toggle('active', c === card));
  syncParseMode();
  scheduleGenerate();
});

function syncParseMode() {
  const ready = !!state.response;
  const kind = ready ? state.response.kind : '';

  // 锁：没拿到响应之前，解析方式和字段都不参与生成
  $('#parseLock').hidden = ready;
  $('#parseCards').classList.toggle('locked', !ready);
  $('#fieldsGroup').classList.toggle('locked', !ready);
  const stale = ready && state.response.requestedUrl && state.response.requestedUrl !== state.url.trim();
  $('#parseHint').textContent = !ready
    ? '等待响应'
    : stale ? '地址已改，建议重新加载' : (kind === 'json' ? 'JSON 响应' : 'HTML 响应');
  $('#parseHint').style.color = stale ? 'var(--warn)' : '';

  $('#jsonRootWrap').hidden = !ready || state.parseMode !== 'json';
  $('#itemBlock').hidden = !ready || state.parseMode !== 'lxml';
  const needContainer = ready && state.parseMode === 'lxml' && !state.itemXpath;
  $('#fieldsGroup').classList.toggle('locked', !ready || needContainer);
  $('#fieldsGroup').hidden = ready && state.parseMode === 'none';
  // 翻页只对「要解析」的脚本有意义，和字段区一起锁
  $('#pageGroup').classList.toggle('locked', !ready);
  $('#pageGroup').hidden = ready && state.parseMode === 'none';
  $('#fieldHint').textContent = !ready
    ? '先加载响应'
    : state.parseMode === 'json'
      ? '填写 JSON 取值路径'
      : (state.itemXpath ? '在容器内点选元素（相对路径）' : '先锚定数据容器');

  syncItemBlock();
  renderFields();
  renumberGroups();
  if (!ready) return;
  if (state.parseMode === 'json') switchView('json');
  else if (state.parseMode === 'lxml' && pageLoaded) switchView('pick');
}

/** 拿到响应后：按响应类型自动选解析方式（用户手动选过就不覆盖），并种下默认字段 */
function initParseFromResponse(kind) {
  const prevKind = state.prevKind || '';
  if (!state.modeTouched || prevKind !== kind) {
    state.parseMode = kind === 'json' ? 'json' : 'lxml';
  }
  state.prevKind = kind;
  if (!state.fields.length) {
    state.fields = DEFAULT_FIELDS.map((f) => ({ ...f }));
  }
}

/* ------------------------------ 数据容器 ------------------------------ */
function syncItemBlock() {
  $('#itemXpath').value = state.itemXpath;
  const badge = $('#itemCount');
  const anchored = !!state.itemXpath;
  const broken = anchored && state.itemCount < 0;
  badge.textContent = anchored
    ? (broken ? '没匹配到' : (state.itemCount > 0 ? `${state.itemCount} 条` : '待校验'))
    : '未锚定';
  badge.classList.toggle('ok', anchored && !broken);
  badge.style.color = broken ? 'var(--warn)' : '';
  $('#absUrl').checked = state.absUrl;
}

function setPickTarget(target) {
  if (target === 'container') {
    if (!state.response) return toast('先加载页面拿到响应');
    if (state.parseMode !== 'lxml') return toast('只有 lxml 解析需要锚定容器');
  }
  state.pickTarget = target;
  const picking = target === 'container';
  $('#containerBar').hidden = !picking;
  $('#btnPickContainer').classList.toggle('active', picking);
  $('#btnPickContainerText').textContent = picking ? '取消点选' : '点选容器';
  if (picking) {
    $('#cbXpath').value = state.itemXpath || '';
    $('#cbCount').textContent = state.itemCount > 0 ? `命中 ${state.itemCount} 个` : '—';
    $('#selection').hidden = true;
    switchView('pick');
  }
  pushPickerConfig();
}

function pushPickerConfig() {
  const win = frame.contentWindow;
  if (!win) return;
  win.postMessage({
    __picker: true,
    type: 'config',
    target: state.pickTarget,
    container: state.itemXpath,
  }, '*');
}

async function validateContainer() {
  if (!state.itemXpath) return;
  const result = await testXpath(state.itemXpath);
  if (!result) return;
  state.itemCount = result.count > 0 ? result.count : -1;
  syncItemBlock();
}

async function anchorContainer() {
  const xpath = $('#cbXpath').value.trim();
  if (!xpath) return toast('容器 XPath 为空，先点页面上的列表项');
  const result = await testXpath(xpath);
  if (!result) return toast('页面还没准备好，稍后再试');
  if (result.count <= 0) return toast('这个 XPath 没匹配到元素，换个外层标签试试');

  state.itemXpath = xpath;
  state.itemCount = result.count;
  setPickTarget('field');
  syncParseMode();
  generate();
  frame.contentWindow?.postMessage({ __picker: true, type: 'flash-container' }, '*');
  toast(result.count === 1
    ? '容器只命中 1 个，确认它是列表项吗？'
    : `已锚定容器：${result.count} 条记录`);
}

$('#btnPickContainer').addEventListener('click', () => {
  setPickTarget(state.pickTarget === 'container' ? 'field' : 'container');
});
$('#cbCancel').addEventListener('click', () => setPickTarget('field'));
$('#cbSet').addEventListener('click', anchorContainer);
$('#cbXpath').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); anchorContainer(); }
});
$('#cbXpath').addEventListener('input', debounce(async (e) => {
  const result = await testXpath(e.target.value.trim());
  if (!result) return;
  $('#cbCount').textContent = result.count >= 0 ? `命中 ${result.count} 个` : '表达式有误';
}, 320));

$('#itemXpath').addEventListener('input', (e) => {
  state.itemXpath = e.target.value.trim();
  state.itemCount = 0;
  syncItemBlock();
  syncParseMode();
  scheduleGenerate();
});

$('#absUrl').addEventListener('change', (e) => {
  state.absUrl = e.target.checked;
  scheduleGenerate();
});

/* ------------------------------ 字段列表 ------------------------------ */
const fieldList = $('#fieldList');

function renderFields() {
  if (state.parseMode === 'lxml' && state.response && !state.itemXpath) {
    fieldList.innerHTML =
      '<div class="field-empty">还没锚定数据容器<br><span>先在「解析方式」里点「点选容器」，选一条记录的外层标签</span></div>';
    return;
  }
  if (!state.response) {
    fieldList.innerHTML = '<div class="field-empty">还没有响应<br><span>先在右侧「加载页面」，字段才能开始配置</span></div>';
    return;
  }
  if (!state.fields.length) {
    fieldList.innerHTML =
      '<div class="field-empty">还没有字段<br><span>在右侧页面点击元素，或点下方按钮手动添加</span></div>' +
      '<button class="add-btn" id="fieldAdd">＋ 手动添加字段</button>';
    $('#fieldAdd').addEventListener('click', addEmptyField);
    return;
  }

  fieldList.innerHTML = '';
  state.fields.forEach((field, index) => {
    const el = document.createElement('div');
    el.className = 'field-item';
    el.innerHTML =
      '<div class="fi-top">' +
        (field.label ? '<span class="fi-label"></span>' : '') +
        '<input class="input fi-name" placeholder="字段名" spellcheck="false">' +
        '<select class="input fi-kind">' +
          '<option value="text">取文本</option><option value="attr">取属性</option>' +
          '<option value="html">取 HTML</option><option value="many">取全部</option>' +
        '</select>' +
        '<input class="input fi-attr" placeholder="href" spellcheck="false"' +
          (field.kind === 'attr' ? '' : ' hidden') + '>' +
        '<button class="kv-del" title="删除">×</button>' +
      '</div>' +
      '<input class="input mono fi-expr" spellcheck="false" placeholder="' +
        (state.parseMode === 'json' ? 'title 或 tags[0]' : "//div[@class='item']") + '">' +
      '<div class="fi-preview" data-i="' + index + '"></div>';

    const labelEl = $('.fi-label', el);
    if (labelEl) labelEl.textContent = field.label;
    const nameInput = $('.fi-name', el);
    const exprInput = $('.fi-expr', el);
    const kindSelect = $('.fi-kind', el);
    nameInput.value = field.name;
    exprInput.value = field.expr;
    kindSelect.value = field.many ? 'many' : field.kind;
    kindSelect.hidden = state.parseMode === 'json';

    const attrInput = $('.fi-attr', el);
    if (attrInput) {
      attrInput.value = field.attr || '';
      attrInput.addEventListener('input', () => {
        field.attr = attrInput.value.trim();
        field.attrManual = true;      // 手动改过就别再自动覆盖
        scheduleGenerate();
      });
    }

    nameInput.addEventListener('input', () => { field.name = nameInput.value; scheduleGenerate(); });
    exprInput.addEventListener('input', () => { field.expr = exprInput.value; scheduleGenerate(); });
    kindSelect.addEventListener('change', () => {
      const value = kindSelect.value;
      field.many = value === 'many';
      field.kind = value === 'many' ? 'text' : value;
      if (attrInput) {
        attrInput.hidden = field.kind !== 'attr';
        // 切到「属性」：按字段名和元素推断（标题 -> title，其它 -> href/src），不再一律 href
        // 没填过、或之前是自动推断出来的，就按当前字段重新推（旧值 href 能被纠正成 title）
        if (field.kind === 'attr' && (!field.attr || !field.attrManual)) {
          field.attr = defaultAttrFor(field, pending);
          attrInput.value = field.attr;
        }
      }
      scheduleGenerate();
    });
    $('.kv-del', el).addEventListener('click', () => {
      state.fields.splice(index, 1);
      renderFields();
      scheduleGenerate();
    });
    fieldList.appendChild(el);
  });

  const addBtn = document.createElement('button');
  addBtn.className = 'add-btn';
  addBtn.textContent = '＋ 手动添加字段';
  addBtn.addEventListener('click', addEmptyField);
  fieldList.appendChild(addBtn);
}

function addEmptyField() {
  state.fields.push({ label: '', name: `field_${state.fields.length + 1}`, expr: '', kind: 'text', attr: '', many: false });
  renderFields();
  const rows = $$('.field-item', fieldList);
  $('.fi-expr', rows[rows.length - 1])?.focus();
  scheduleGenerate();
}

/* ------------------------------ 语法高亮 ------------------------------ */
/* 实现放在 highlight.js，两个页面共用 */
const highlight = (code) => window.PyHighlight.python(code);
const highlightHtml = (source) => window.PyHighlight.html(source);

/* ------------------------------ 生成代码 ------------------------------ */
let genSeq = 0;

/** 把界面状态收成一个整体 config 对象，接口和生成器都只认这一个结构。 */
function collectConfig() {
  const req = requestFields();
  return {
    url: state.url.trim(),
    method: state.method,
    // headers / params / data 都是 JSON 框里的内容；Cookie 写进 headers 即可
    headers: req.headers,
    params: req.params,
    cookies: {},
    data: req.data === null ? {} : req.data,
    data_as_json: state.dataAsJson,
    fake_useragent: state.fakeUa,
    page: {
      enabled: state.page.mode !== 'none',
      mode: state.page.mode === 'none' ? 'params' : state.page.mode,
      start: state.page.start,
      end: state.page.end,
      step: state.page.step,
      key: state.page.key,
      sample: state.page.sample,
      where: state.page.where,
      offset_key: state.page.offsetKey,
      count_key: state.page.countKey,
      count: state.page.count,
    },
    fetch: { lib: state.lib, async_mode: state.asyncMode, impersonate: state.impersonate, render_mode: state.renderMode },
    parse: {
      // 还没拿到响应时解析不参与生成，只出纯采集代码
      mode: state.response ? state.parseMode : 'none',
      item_xpath: state.itemXpath,
      abs_url: state.absUrl,
      fields: state.fields.map((f) => ({
        name: f.name,
        label: f.label || '',
        expr: f.expr,
        kind: f.many ? 'text' : f.kind,
        attr: f.attr || '',
        many: !!f.many,
      })),
      json_root: state.jsonRoot,
    },
  };
}

async function generate() {
  const seq = ++genSeq;
  try {
    const res = await fetch('/api/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...collectConfig(), full: isFullConfig(), comments: keepComments() }),
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const data = await res.json();
    if (seq !== genSeq) return;
    currentCode = data.code;
    currentName = data.filename || 'spider.py';
    paintCode(data);
    schedulePreview();
  } catch (err) {
    toast(`生成失败：${err.message}`);
  }
}

const scheduleGenerate = debounce(generate, 320);

/** CONFIG 是否写全量（勾上「完整配置」）。只影响生成的文本，不影响运行。 */
function isFullConfig() {
  const box = $('#cfgFull');
  return !!(box && box.checked);
}

/** 是否保留注释（勾上「保留注释」）。不勾时生成的代码里没有 # 注释。 */
function keepComments() {
  const box = $('#cfgComments');
  return !!(box && box.checked);
}

$('#cfgFull').addEventListener('change', () => scheduleGenerate());
$('#cfgComments').addEventListener('change', () => scheduleGenerate());

function paintCode(data) {
  const code = data.code;
  const lines = code.split('\n').length;
  const size = new Blob([code]).size;
  $('#codeOut').innerHTML = highlight(code);
  $('#cpTitle').textContent = currentName;
  $('#cpMeta').textContent = `${lines} 行 · ${(size / 1024).toFixed(1)} KB`;

  const chips = [];
  chips.push('<span class="mode-chip">导入 forge_core</span>');
  if (isFullConfig()) chips.push('<span class="mode-chip">完整配置</span>');
  if (!data.warnings.length) {
    chips.push('<span class="ok-chip">✓ 代码可直接运行</span>');
  } else {
    data.warnings.forEach((w) => chips.push(`<span class="warn-chip">! ${esc(w)}</span>`));
  }
  $('#cpChips').innerHTML = chips.join('');
}

/* ------------------------------ 舞台视图 ------------------------------ */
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

/* ------------------------------ 页面加载与点选 ------------------------------ */
const frame = $('#frame');

function buildDoc(html, baseUrl) {
  const origin = /^https?:/i.test(baseUrl || '') ? new URL(baseUrl).origin + '/' : location.origin + '/';
  const head = `<base href="${origin}"><style>html{cursor:crosshair!important}</style>`;
  const script = '<scr' + 'ipt>(' + window.ForgePicker.runtime.toString() + ')({container:true});</scr' + 'ipt>';

  let out = html;
  if (/<head[^>]*>/i.test(out)) out = out.replace(/<head[^>]*>/i, (m) => m + head);
  else if (/<html[^>]*>/i.test(out)) out = out.replace(/<html[^>]*>/i, (m) => `${m}<head>${head}</head>`);
  else out = head + out;

  if (/<\/body>/i.test(out)) out = out.replace(/<\/body>/i, script + '</body>');
  else out = out + script;
  return out;
}

let testSeq = 0;
const testWaiters = new Map();

let previewSeq = 0;
const previewWaiters = new Map();

/** 让 iframe 按当前字段规则取第一条记录的值，填到每个字段下面 */
function runPreview() {
  const cells = $$('.fi-preview', fieldList);
  if (!pageLoaded || !state.itemXpath) {
    cells.forEach((el) => {
      el.textContent = state.response ? '先锚定数据容器' : '';
      el.className = 'fi-preview';
    });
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
      const cell = fieldList.querySelector('.fi-preview[data-i="' + row.i + '"]');
      if (!cell) return;
      if (v.error) {
        cell.textContent = '取值出错：' + v.error;
        cell.classList.add('bad');
      } else if (!v.value) {
        // 常见的写错：把属性当子元素（/title、/href），提示要说清楚怎么改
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
  frame.contentWindow?.postMessage({
    __picker: true, type: 'preview', id, item: state.itemXpath, fields: rows,
  }, '*');
  setTimeout(() => { previewWaiters.delete(id); }, 5000);
}

const schedulePreview = debounce(runPreview, 450);

function testXpath(xpath) {
  return new Promise((resolve) => {
    if (!pageLoaded || !xpath.trim()) return resolve(null);
    const id = ++testSeq;
    testWaiters.set(id, resolve);
    frame.contentWindow.postMessage({ __picker: true, type: 'test', id, xpath }, '*');
    setTimeout(() => {
      if (testWaiters.has(id)) {
        testWaiters.delete(id);
        resolve(null);
      }
    }, 1200);
  });
}

window.addEventListener('message', (e) => {
  const data = e.data || {};
  if (!data.__picker) return;

  if (data.type === 'ready') {
    pageLoaded = true;
    ignoreFrameSize = false;
    const fs = document.getElementById('frameScroll');
    if (fs) fs.style.removeProperty('--frame-min');
    pushPickerConfig();
    validateContainer();
    schedulePreview();
    return;
  }

  if (data.type === 'container-select') {
    $('#cbXpath').value = data.xpath;
    $('#cbCount').textContent = data.matches > 0 ? `命中 ${data.matches} 个` : '没匹配到元素';
    return;
  }

  if (data.type === 'outside') return toast('点在容器外面了，请点容器内部的具体元素');
  if (data.type === 'on-container') return toast('这正好是容器本身，请点它里面的元素');
  if (data.type === 'no-container') return toast('先锚定数据容器');

  if (data.type === 'preview-result') {
    const fn = previewWaiters.get(data.id);
    if (fn) { previewWaiters.delete(data.id); fn(data); }
    return;
  }

  if (data.type === 'test-result') {
    const waiter = testWaiters.get(data.id);
    if (waiter) {
      testWaiters.delete(data.id);
      waiter(data);
    }
    return;
  }

  if (data.type === 'size') {
    if (ignoreFrameSize) return;   // 旧页面缩回去时会补发一次，别让它把新页面又撑开
    // iframe 里的页面比视口宽：撑开 iframe，让外层 .frame-scroll 出横向滚动条
    const box = document.getElementById('frameScroll');
    const w = Math.max(320, Math.min(4000, Number(data.width) || 0));
    const cur = parseFloat(box.style.getPropertyValue('--frame-min')) || 0;
    if (w > cur) box.style.setProperty('--frame-min', w + 'px');   // 只增不减，避免来回抖
    return;
  }

  if (data.type === 'select') {
    pending = data;
    showSelection(data);
  }
});

function showSelection(data) {
  const box = $('#selection');
  box.hidden = false;
  $('#selXpath').value = data.xpath;
  updateSelectionCount(data.matches, data);

  // 目标字段：优先第一个还没填的字段，全填过就停在「标题」上
  buildTargetOptions();
  const emptyIndex = state.fields.findIndex((f) => !f.expr);
  const fallback = state.fields.findIndex((f) => f.name === 'title' || f.label === '标题');
  $('#selTarget').value = String(emptyIndex >= 0 ? emptyIndex : (fallback >= 0 ? fallback : (state.fields.length ? 0 : '__new')));
  applyTargetDefaults(data);
}

function buildTargetOptions() {
  const sel = $('#selTarget');
  const current = sel.value;
  sel.innerHTML = state.fields
    .map((f, i) => `<option value="${i}">${esc(f.label || f.name)}</option>`)
    .join('') + '<option value="__new">＋ 新字段</option>';
  if (current && [...sel.options].some((o) => o.value === current)) sel.value = current;
}

/** 切到 URL 字段时默认取属性 href；其余按命中数量猜文本 / 全部 */
function applyTargetDefaults(data) {
  const target = $('#selTarget').value;
  const field = target === '__new' ? null : state.fields[Number(target)];
  // 属性名候选：就是这个元素上真实有的属性，点开能直接选，不用手打
  $('#selAttrList').innerHTML = Object.keys((data && data.attrs) || {})
    .map((k) => `<option value="${esc(k)}"></option>`).join('');
  $('#selName').hidden = target !== '__new';
  if (target === '__new') {
    $('#selName').value = suggestName(data || { tag: 'field', attrs: {} });
    $('#selKind').value = data && data.matches > 1 ? 'many' : 'text';
    $('#selHint').textContent = '新字段会加在列表末尾，可再改名';
  } else if (field && field.kind === 'attr') {
    $('#selKind').value = 'attr';
    $('#selAttr').value = (field.attr && field.attrManual) ? field.attr : defaultAttrFor(field, data);
    $('#selHint').textContent = '该字段取属性值，生成时会拼成 /@属性名';
  } else {
    $('#selKind').value = data && data.matches > 1 ? 'many' : 'text';
    $('#selHint').textContent = '选中 a 标签填入「标题」时，URL 会自动取该标签的 href';
  }
  const kind = $('#selKind').value;
  $('#selAttr').hidden = kind !== 'attr';
  if (kind === 'attr' && !$('#selAttr').value.trim()) {
    $('#selAttr').value = defaultAttrFor(field, data);
  }
  if (kind === 'attr') $('#selHint').textContent = '该字段取属性值，生成时会拼成 /@属性名';
}

function updateSelectionCount(n, data) {
  const el = $('#selCount');
  if (data && data.containers) {
    el.textContent = `命中 ${data.hits}/${data.containers} 条`;
    el.style.color = data.hits > 0 && data.hits < data.containers ? 'var(--warn)' : '';
    return;
  }
  el.textContent = n >= 0 ? `命中 ${n} 个` : '表达式有误';
  el.style.color = '';
}

const TAG_NAMES = {
  a: 'link', h1: 'title', h2: 'title', h3: 'title', h4: 'heading', h5: 'heading',
  p: 'text', span: 'text', li: 'item', td: 'cell', th: 'header', img: 'image',
  time: 'date', strong: 'label', em: 'label', button: 'button', dt: 'term',
  dd: 'desc', blockquote: 'quote', code: 'code', figcaption: 'caption',
};

function suggestName(data) {
  const attrs = data.attrs || {};
  const cls = (attrs.class || '').split(/\s+/).filter(Boolean)[0] || '';
  const base = attrs.id || attrs.name || cls || TAG_NAMES[data.tag] || data.tag || 'field';
  let name = base
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[^A-Za-z0-9_]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .toLowerCase() || 'field';
  if (state.fields.some((f) => f.name === name)) {
    let i = 2;
    while (state.fields.some((f) => f.name === `${name}_${i}`)) i += 1;
    name = `${name}_${i}`;
  }
  return name;
}

/** 元素上最可能想取的属性：href > src > data-src > title > 第一个属性 */
function guessAttr(data) {
  const keys = Object.keys((data && data.attrs) || {});
  for (const want of ['href', 'src', 'data-src', 'title']) {
    const hit = keys.find((k) => k.toLowerCase() === want);
    if (hit) return hit;
  }
  return keys[0] || 'href';
}

/** 标题类字段 + 元素带 title 属性 -> 默认取 title，别默认成 href（标题会变成链接） */
function defaultAttrFor(field, data) {
  const name = (field && (field.name || field.label)) || '';
  const keys = Object.keys((data && data.attrs) || {}).map((k) => k.toLowerCase());
  if (/title|标题/i.test(name) && keys.includes('title')) return 'title';
  return guessAttr(data);
}

/** 选中卡当前指向哪个字段；指向「新字段」时返回 null */
function targetField() {
  const value = $('#selTarget').value;
  return value === '__new' ? null : state.fields[Number(value)];
}

async function loadPage() {
  // 预览不是第二套请求实现：后端拿「只采集不解析」的生成代码真跑一遍，
  // 所以方法 / 请求头 / 请求体 / 引擎 / 重试都和脚本完全一致。
  const url = state.url.trim();
  if (!url) return toast('请先填写 URL');

  const statusEl = $('#stageStatus');
  statusEl.textContent = '执行生成的代码…';
  try {
    const res = await fetch('/api/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(collectConfig()),   // 预览不生成代码，不需要 full
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);

    // 第一步的成果：响应本身就是后面「点选 / 规则配置」的原料
    const isJson = /json/i.test(data.content_type || '');
    state.response = {
      url: data.url || url,
      requestedUrl: url,
      kind: isJson ? 'json' : 'html',
      contentType: data.content_type || '',
      bytes: data.bytes || 0,
      local: !!data.local,
      loadedAt: Date.now(),
    };

    const src = $('#sourceOut');
    src.innerHTML = highlightHtml(data.html);
    $('#stageEmpty').classList.add('hide');
    pageLoaded = false;

    if (isJson) {
      $('#jsonInput').value = data.html;
      pageLoaded = true;
      frame.removeAttribute('srcdoc');
    } else {
      // 换页面了：清掉上一页的宽度，并在新页面 ready 之前忽略旧页面的迟到上报
      ignoreFrameSize = true;
      const fs = document.getElementById('frameScroll');
      if (fs) fs.style.removeProperty('--frame-min');
      // 相对链接按请求地址补全（服务端 resolve 过的那个）
      frame.srcdoc = buildDoc(data.html, data.url || url);   // base 用服务端 resolve 过的请求地址
    }

    state.pickTarget = 'field';
    initParseFromResponse(state.response.kind);
    syncParseMode();
    if (isJson) runJsonTest();

    statusEl.textContent = `${data.status} · ${(data.bytes / 1024).toFixed(1)} KB · ${data.elapsed_ms} ms`;
    statusEl.style.color = '';
  } catch (err) {
    statusEl.textContent = `加载失败：${err.message}`;
    statusEl.style.color = 'var(--danger)';
  } finally {
    syncParseMode();
    generate();
  }
}

$('#btnLoad').addEventListener('click', loadPage);

/* ------------------------------ 选中卡交互 ------------------------------ */
$('#selTarget').addEventListener('change', () => applyTargetDefaults(pending));

$('#selKind').addEventListener('change', (e) => {
  const isAttr = e.target.value === 'attr';
  $('#selAttr').hidden = !isAttr;
  if (isAttr) {
    const field = targetField();
    if (!field || !field.attrManual || !$('#selAttr').value.trim()) {
      $('#selAttr').value = defaultAttrFor(field, pending);
    }
    const attr = $('#selAttr').value.trim() || 'href';
    const has = Object.keys((pending && pending.attrs) || {})
      .some((k) => k.toLowerCase() === attr.toLowerCase());
    $('#selHint').textContent = has
      ? `取属性 ${attr}，生成时会拼成 /@${attr}`
      : `元素上没有 ${attr} 属性，生成后多半取不到值`;
    $('#selAttr').focus();
  }
});

$('#selAttr').addEventListener('input', () => {
  const field = targetField();
  if (field) field.attrManual = true;
  // 只记「属性名是手填的」，不用重测 XPath：命中数只看元素路径，跟属性名无关
});

$('#selXpath').addEventListener('input', debounce(async (e) => {
  const result = await testXpath(e.target.value.trim());
  if (!result) return;
  updateSelectionCount(result.count);
}, 300));


$('#selAdd').addEventListener('click', () => {
  const expr = $('#selXpath').value.trim();
  if (!expr) return toast('XPath 为空');

  const targetValue = $('#selTarget').value;
  const kindValue = $('#selKind').value;
  const isNew = targetValue === '__new';
  const field = isNew
    ? {
        label: '',
        name: $('#selName').value.trim() || `field_${state.fields.length + 1}`,
        expr: '',
        kind: 'text',
        attr: '',
        many: false,
      }
    : state.fields[Number(targetValue)];

  if (!field) return;

  field.expr = expr;
  field.many = kindValue === 'many';
  field.kind = kindValue === 'many' ? 'text' : kindValue;
  const typedAttr = $('#selAttr').value.trim();
  const autoAttr = defaultAttrFor(field, pending);
  field.attr = kindValue === 'attr' ? (typedAttr || autoAttr) : '';
  field.attrManual = kindValue === 'attr' && !!typedAttr && typedAttr !== autoAttr;
  if (isNew) state.fields.push(field);

  // ★ 标题选中的是 a 标签时，URL 直接取这个 a 的 href
  let autoUrl = false;
  const isTitle = field.name === 'title' || field.label === '标题';
  if (isTitle && pending && pending.tag === 'a') {
    const urlField = state.fields.find((f) => f.name === 'url' || f.label === 'URL');
    if (urlField) {
      urlField.expr = expr;
      urlField.kind = 'attr';
      urlField.attr = 'href';
      urlField.many = false;
      autoUrl = true;
    }
  }

  renderFields();
  generate();
  $('#fieldsGroup').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  toast(autoUrl ? `已填入「${field.label || field.name}」，URL 自动取该 a 标签的 href` : `已填入「${field.label || field.name}」`);
  pending = null;
  $('#selection').hidden = true;
});

/* ------------------------------ JSON 视图 ------------------------------ */
const jsonStepRe = () => /([^.[\]]+)|\[(\d+|\*)\]/g;

function jsonQuery(data, path) {
  const re = jsonStepRe();
  const steps = [];
  let m;
  while ((m = re.exec(path || ''))) steps.push([m[1], m[2]]);
  let current = [data];
  for (const [name, index] of steps) {
    const next = [];
    for (const node of current) {
      if (name) {
        if (node && typeof node === 'object' && !Array.isArray(node) && name in node) next.push(node[name]);
      } else if (index === '*') {
        if (Array.isArray(node)) next.push(...node);
      } else if (index !== undefined && index !== '') {
        if (Array.isArray(node) && node[Number(index)] !== undefined) next.push(node[Number(index)]);
      }
    }
    current = next;
  }
  return current;
}

function runJsonTest() {
  const box = $('#jsonResult');
  const text = $('#jsonInput').value.trim();
  if (!text) {
    box.textContent = '—';
    box.classList.remove('err');
    return;
  }
  let data;
  try {
    data = JSON.parse(text);
  } catch (err) {
    box.textContent = `JSON 解析失败：${err.message}`;
    box.classList.add('err');
    return;
  }
  const root = $('#jsonRootInline').value.trim() || state.jsonRoot;
  const rows = jsonQuery(data, root);
  const lines = [`根路径命中 ${rows.length} 条记录`];
  if (rows.length && rows[0] && typeof rows[0] === 'object') {
    const keys = Object.keys(rows[0]).slice(0, 8);
    lines.push(`首条可用字段: ${keys.join(', ')}`);
    const preview = {};
    keys.slice(0, 4).forEach((k) => { preview[k] = rows[0][k]; });
    lines.push(JSON.stringify(preview, null, 0).slice(0, 220));
  }
  box.textContent = lines.join('\n');
  box.classList.remove('err');
}

$('#jsonInput').addEventListener('input', debounce(() => {
  runJsonTest();
  const val = $('#jsonInput').value.trim();
  if (!val) return;
  try {
    JSON.parse(val);
  } catch (err) {
    return; // 不是合法 JSON 就当没喂原料
  }
  // 手动粘贴的 JSON 同样算「拿到了响应」，用它解锁解析配置
  if (!state.response || state.response.kind !== 'json') {
    state.response = {
      url: '(手动粘贴的 JSON)',
      requestedUrl: state.url.trim(),
      kind: 'json',
      contentType: 'application/json',
      bytes: val.length,
      synthetic: true,
    };
    initParseFromResponse('json');
    $$('.card', $('#parseCards')).forEach((c) => c.classList.toggle(
      'active', c.dataset.parse === state.parseMode));
    syncParseMode();
    scheduleGenerate();
  }
}, 250));

$('#jsonRootInline').addEventListener('input', (e) => {
  state.jsonRoot = e.target.value;
  $('#jsonRoot').value = e.target.value;
  runJsonTest();
  scheduleGenerate();
});

$('#jsonRoot').addEventListener('input', (e) => {
  state.jsonRoot = e.target.value;
  $('#jsonRootInline').value = e.target.value;
  streamJsonTest();
  scheduleGenerate();
});

const streamJsonTest = debounce(runJsonTest, 250);

$('#jsonSample').addEventListener('click', () => {
  $('#jsonInput').value = JSON.stringify({
    code: 0,
    data: {
      items: [
        { id: 1024, title: '国产大模型推理成本一年下降八成', author: '林知远', tags: ['人工智能', '算力'] },
        { id: 1023, title: '边缘计算盒子进入千元时代', author: '周未明', tags: ['硬件'] },
        { id: 1022, title: '开源爬虫框架迎来异步重构', author: '陈可', tags: ['开源'] },
      ],
    },
  }, null, 2);
  $('#jsonRootInline').value = 'data.items[*]';
  state.jsonRoot = 'data.items[*]';
  $('#jsonRoot').value = state.jsonRoot;

  // 示例 JSON 本身就是一份响应原料
  if (!state.response || state.response.kind !== 'json') {
    state.response = {
      url: '(示例 JSON)',
      requestedUrl: state.url.trim(),
      kind: 'json',
      contentType: 'application/json',
      bytes: $('#jsonInput').value.length,
      synthetic: true,
    };
  }
  state.parseMode = 'json';
  state.modeTouched = true;
  $$('#parseCards .card').forEach((c) => c.classList.toggle('active', c.dataset.parse === 'json'));
  syncParseMode();
  if (!state.fields.length) {
    state.fields = DEFAULT_FIELDS.map((f) => ({ ...f }));
  }
  const jsonPaths = { title: 'title', url: 'url', date: 'published_at' };
  state.fields.forEach((f) => {
    const path = jsonPaths[f.name];
    if (!path) return;
    // 空值、或是上一步留下的 XPath（绝对 / 容器内相对）都替换成 JSON 路径
    const current = f.expr.trim();
    if (!current || current.startsWith('/') || current.startsWith('./')) f.expr = path;
  });
  renderFields();
  runJsonTest();
  generate();
});

/* ------------------------------ 悬浮窗：拖拽 / 折叠 / 复制 / 下载 ------------------------------ */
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
  const maxX = window.innerWidth - 120;
  const maxY = window.innerHeight - 60;
  const x = Math.min(Math.max(-panel.offsetWidth + 120, e.clientX - offsetX), maxX);
  const y = Math.min(Math.max(0, e.clientY - offsetY), maxY);
  panel.style.left = `${x}px`;
  panel.style.top = `${y}px`;
});

cpHead.addEventListener('pointerup', (e) => {
  dragging = false;
  try { cpHead.releasePointerCapture(e.pointerId); } catch (err) { /* ignore */ }
});

$('#btnCollapse').addEventListener('click', () => panel.classList.toggle('collapsed'));

/* 右下角自己画的缩放柄：原生 resize 手柄是浏览器画的白色小方块，盖不住也改不了色 */
const cpResize = $('#cpResize');
let resizing = false;
let sizeBase = null;

cpResize.addEventListener('pointerdown', (e) => {
  if (panel.classList.contains('collapsed')) return;
  e.preventDefault();
  e.stopPropagation();
  const rect = panel.getBoundingClientRect();
  // 缩放期间必须用 left/top 定位，否则右下角一拉面板会往左上跑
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

$('#btnPanel').addEventListener('click', () => {
  panel.classList.toggle('hidden');
  if (!panel.classList.contains('hidden')) panel.classList.remove('collapsed');
});

$('#btnCopy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(currentCode);
    toast('代码已复制');
  } catch (err) {
    const area = document.createElement('textarea');
    area.value = currentCode;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
    toast('代码已复制');
  }
});

$('#btnRunTest').addEventListener('click', () => {
  if (!currentCode.trim()) return toast('还没有可运行的代码');
  const meta = {
    url: state.url.startsWith('/') ? `${location.origin}${state.url}` : state.url,
    engine: `${state.lib} · ${state.lib === 'pwr_render' ? '同步' : (state.asyncMode ? '异步' : '同步')}`,
    parse: { lxml: 'lxml + XPath', json: 'json', none: '仅采集' }[state.parseMode] || state.parseMode,
    filename: currentName,
  };
  try {
    localStorage.setItem('forge.run.code', currentCode);
    localStorage.setItem('forge.run.meta', JSON.stringify(meta));
    // 配置一起带过去：仅作编辑页详情地址兜底提示；保存时由后端从代码 CONFIG 提取快照
    localStorage.setItem('forge.run.config', JSON.stringify(collectConfig()));
  } catch (e) {
    toast('代码太大，无法带到编辑运行页');
    return;
  }
  const win = window.open('/editor?type=list&test=1', '_blank');
  if (!win) toast('新窗口被浏览器拦截，请允许弹窗');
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

/* ------------------------------ 示例配置 ------------------------------ */
function applyDemo(silent) {
  state.url = '/demo';
  state.method = 'GET';
  // 请求配置留空；示例页用不到请求头和请求体
  $('#headersJson').value = '{}';
  $('#paramsJson').value = '{}';
  $('#dataJson').value = '{}';
  state.dataAsJson = true;
  state.fakeUa = false;
  // 示例页自带翻页（/demo?page=N，一页 6 条，18 条共 3 页，第 4 页空页就停）
  state.page = { ...DEFAULT_PAGE, mode: 'params', key: 'page' };
  state.lib = 'requests';
  state.asyncMode = false;
  state.renderMode = 0;
  state.parseMode = 'lxml';
  state.modeTouched = false;
  state.jsonRoot = '';
  state.pickTarget = 'field';
  // 先锚定容器：每个 article 就是一条记录，字段都用容器内的相对路径
  state.itemXpath = '//*[@id="feed"]/article';
  state.itemCount = 0;
  state.absUrl = true;
  state.fields = [
    { label: '标题', name: 'title', expr: './h2[1]/a', kind: 'text', attr: '', many: false },
    { label: 'URL', name: 'url', expr: './h2[1]/a', kind: 'attr', attr: 'href', many: false },
    { label: '发布时间', name: 'date', expr: './/time[1]', kind: 'text', attr: '', many: false },
  ];
  syncAll();
  loadPage();
  window.clearableSync && window.clearableSync();
  if (!silent) toast('已载入示例配置');
}

// 只在「页面点选」那一块留一个入口；顶栏不再重复放
$('#btnDemoInline').addEventListener('click', () => applyDemo());

/* ------------------------------ 初始化 ------------------------------ */
function syncAll() {
  $('#url').value = state.url;
  $('#method').value = state.method;
  $('#jsonRoot').value = state.jsonRoot;
  $('#impersonate').value = state.impersonate;
  $('#renderMode').value = String(state.renderMode || 0);
  $$('#libCards .card').forEach((c) => c.classList.toggle('active', c.dataset.lib === state.lib));
  $$('#parseCards .card').forEach((c) => c.classList.toggle('active', c.dataset.parse === state.parseMode));
  $$('#asyncSeg .seg-item').forEach((b) => b.classList.toggle('active', (b.dataset.async === '1') === state.asyncMode));
  $('#dataAsJson').checked = state.dataAsJson;
  $('#fakeUa').checked = state.fakeUa;
  refreshJsonTips();
  renderPage();
  syncLib();
  syncMethod();
  syncParseMode();
}

// 首屏不自动加载：解析方式默认锁着，等第一步真的拿到响应再解锁
/* 服务端默认值：只在界面上说明，不提供编辑 */
async function loadServerDefaults() {
  try {
    const res = await fetch('/api/config');
    if (!res.ok) return;
    const data = await res.json();
    const d = data.defaults || {};
    const parts = [
      `${Number(d.timeout) || 15}s 超时`,
      `失败重试 ${d.retries ?? 0} 次`,
      `请求间隔 ${Number(d.delay) || 0}s`,
      '默认浏览器 UA',
    ];
    $('#reqHint').textContent = `默认：${parts.join(' · ')}（请求头留空即生效）`;
  } catch (err) { /* 拿不到就保留原文案 */ }
}

// 三个 JSON 框默认空对象，省得用户先想格式
$('#headersJson').value = '{}';
$('#paramsJson').value = '{}';
$('#dataJson').value = '{}';

syncAll();
loadServerDefaults();
generate();
