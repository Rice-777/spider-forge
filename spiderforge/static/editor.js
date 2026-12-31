/* ==========================================================================
   SpiderForge Editor · 编辑运行页逻辑
   - 代码区用 CodeMirror 5（本地 vendor，离线可用），选中/复制/粘贴/撤销都是原生体验
   - 代码来源：?id=N 读数据库 ｜ ?test=1 读 localStorage（生成页「运行测试」带过来）
   - 勾选「入库」运行：先 compose 注入 save_rows，再交给 /api/codes/{id}/run
   - 停止 = abort 请求，服务端 is_disconnected() 立刻杀进程树
   ========================================================================== */
(function () {
  'use strict';

  const $ = (sel) => document.querySelector(sel);
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const STORE_CODE = 'forge.run.code';
  const STORE_META = 'forge.run.meta';
  const STORE_CONFIG = 'forge.run.config';   // 生成页连同代码一起带过来的配置（存库时按类型写进 config_list / config_detail）
  // 名称是配置的主键（sha256(名称)），规则与后端 codes/codes_class.py 保持一致
  const NAME_RE = /^[\u4e00-\u9fa5A-Za-z0-9_.\-]{1,64}$/;
  const NAME_RULE = '名称只能用中文、字母、数字、下划线、短横线、点（1~64 字符），不能有空格或其它特殊字符';

  const codeEl = $('#code');
  const logEl = $('#log');
  const btnRun = $('#btnRun');
  const stateEl = $('#state');
  const footState = $('#footState');
  const elapsedEl = $('#elapsed');
  const lineCountEl = $('#lineCount');
  const itemCountEl = $('#itemCount');
  const logStat = $('#logStat');
  const codeStat = $('#codeStat');
  const cursorPos = $('#cursorPos');
  const selInfo = $('#selInfo');

  const params = new URLSearchParams(location.search);
  // codeId / mode 会变：测试页点「保存到配置」后就地转成 saved 模式
  // codeId 是配置的 sha256（字符串），不是数字
  const fromTest = params.get('test') === '1';
  const pType = params.get('type') === 'detail' ? 'detail' : 'list';   // 保存时选「详情」会就地改写
  const pCodeId = params.get('code_id') || '';
  const pId = params.get('id') || '';
  const pListId = params.get('list_id') || '';
  // 链接形态（统一用 id，含义由 type 决定）：
  //   列表：?type=list&id=<sf_codes._id>            （配置 id，即 code_id）
  //   详情：?type=detail&id=<sf_data_raw._id>       （数据行 id；配置 id 从数据行查）
  //   兼容：?type=detail&code_id=<配置 id>[&id=<数据行 id>]（无数据行的配置级详情页）
  //   老：  ?id=<配置 id>&type=detail&list_id=<数据行 id>
  // 所以 `id` 的含义：type=detail 且没有 code_id/list_id 时是数据行 id，
  // 其余情况同老规则（有 code_id → 数据行 id；没有 code_id → 配置 id）。
  const dataOnlyLink = pType === 'detail' && !pCodeId && !pListId && !!pId && !fromTest;
  let codeId = pCodeId || (dataOnlyLink ? '' : pId);
  let dataId = (pCodeId || dataOnlyLink) ? pId : pListId;   // 这一行在 sf_data_raw 里的 _id
  // 三种来源：saved = 已保存代码跳转(?id=) / generated = 代码生成跳转(?test=1) / direct = 直接访问
  let mode = (codeId || dataOnlyLink) ? 'saved' : (fromTest ? 'generated' : 'direct');
  // 代码类型：list = 列表页 / detail = 详情页（?type=detail）
  let codeType = pType;

  /** 当前页面类型对应的那份配置快照（列表 / 详情各一份，**不跨类型取**） */
  function taskConfig(task) {
    if (!task) return '';
    return (codeType === 'detail' ? task.config_detail : task.config_list) || '';
  }

  let task = null;          // 数据库里的代码行（saved 模式）
  let genCode = '';         // 生成页带来的原始代码（generated 模式，重置用）
  let genMeta = {};         // 生成页带来的元信息（目标/引擎/解析/文件名）
  let genConfig = '';       // 生成页带来的配置 JSON（只作详情地址兜底提示；存库时由后端从代码 CONFIG 提取）
  let loadedCode = '';      // 加载进来的原始代码（手动模式从里面兜底取 url）
  let lastComposed = null;  // peek 弹窗的全文（复制用）
  let cm = null;
  let controller = null;
  let running = false;
  let startAt = 0;
  let timer = null;
  let shownLines = 0;
  let itemCount = 0;
  let liveRow = { stdout: null, stderr: null };

  async function api(path, opt) {
    const r = await fetch(path, opt);
    if (!r.ok) {
      let msg = 'HTTP ' + r.status;
      try { const j = await r.json(); msg = j.detail || msg; } catch (e) {}
      throw new Error(msg);
    }
    return r.json();
  }

  /* ------------------------------ 代码编辑器 ------------------------------ */
  const INDENT = '    ';

  function initEditor(value) {
    cm = CodeMirror.fromTextArea(codeEl, {
      mode: 'python',
      theme: 'pyh',
      lineNumbers: true,
      lineWrapping: false,
      indentUnit: 4,
      tabSize: 4,
      indentWithTabs: false,
      smartIndent: true,
      electricChars: true,
      autoCloseBrackets: true,
      matchBrackets: true,
      styleActiveLine: true,
      viewportMargin: 10,
      extraKeys: {
        Tab: (editor) => {
          if (editor.somethingSelected()) editor.indentSelection('add');
          else editor.replaceSelection(INDENT, 'end');
        },
        'Shift-Tab': (editor) => editor.indentSelection('subtract'),
        'Ctrl-/': 'toggleComment',
        'Cmd-/': 'toggleComment',
        'Ctrl-Enter': () => (running ? stop() : run()),
        'Cmd-Enter': () => (running ? stop() : run()),
        // 自己接管查找：默认的 Ctrl-F 打开 CM 自带对话框，那个不会自动聚焦
        'Ctrl-F': () => openFind(),
        'Cmd-F': () => openFind(),
        'Ctrl-G': () => (findBar.hidden ? openFind() : stepFind(1)),
        'Shift-Ctrl-G': () => stepFind(-1),
        F3: () => (findBar.hidden ? openFind() : stepFind(1)),
        'Shift-F3': () => stepFind(-1),
        Esc: () => {
          if (!findBar.hidden) closeFind();
          else if (running) stop();
        },
      },
    });

    cm.setValue(value);
    cm.clearHistory();   // 初始内容不进撤销栈，Ctrl+Z 不会把整个文件撤没

    cm.on('change', () => {
      updateCodeStat();
      saveCode();
      syncSaveLib();
      scheduleDiff();
      if (mode === 'saved') scheduleMeta();
      // 查找条开着时改了代码：命中数要跟着变（保持当前那条）
      if (!findBar.hidden) {
        clearTimeout(findTimer);
        findTimer = setTimeout(() => runFind(true), 220);
      }
    });
    cm.on('cursorActivity', updateCursorPos);
    // 焦点离开编辑器时收起「选中 N 字」，点回来再显示（选区还在）
    cm.on('blur', () => { selInfo.hidden = true; });
    cm.on('focus', updateCursorPos);

    // 代码里的 URL：Ctrl（Mac 为 Cmd）+ 点击，在新标签页打开
    cm.getWrapperElement().addEventListener('mousedown', (e) => {
      if (e.button !== 0 || !(e.ctrlKey || e.metaKey)) return;
      let url = '';
      const hitEl = e.target.closest ? e.target.closest('.cm-url') : null;
      if (hitEl) url = hitEl.getAttribute('data-url') || '';
      if (!url) {
        // 兜底：按坐标找落在哪个 URL 区间里（省得依赖 mark 上的 data 属性）
        const pos = cm.coordsChar({ left: e.clientX, top: e.clientY }, 'window');
        const hit = urlRanges.find((r) => cmpPos(r.from, pos) <= 0 && cmpPos(r.to, pos) >= 0);
        if (hit) url = hit.url;
      }
      if (!url) return;
      e.preventDefault();
      e.stopPropagation();
      window.open(url, '_blank', 'noopener');
    }, true);
    cm.on('change', scheduleUrlScan);
    scanCodeUrls();

    updateCodeStat();
    updateCursorPos();
    requestAnimationFrame(() => cm.refresh());
    paintDiff();          // 首屏就把「和库不一致的行」标出来
  }

  /* ------------------------------ 设置：开灯 / 自动折行 ------------------------------ */
  const btnSettings = $('#btnSettings');
  const settingsMenu = $('#settingsMenu');
  const setLightState = $('#setLightState');
  const setWrapState = $('#setWrapState');
  const setDiffState = $('#setDiffState');
  const setLightIcon = $('#setLightIcon');

  const readFlag = (key, fallback) => {
    try {
      const raw = localStorage.getItem(key);
      return raw === null ? fallback : raw === '1';
    } catch (e) { return fallback; }
  };
  const writeFlag = (key, on) => {
    try { localStorage.setItem(key, on ? '1' : '0'); } catch (e) { /* ignore */ }
  };

  let wrapped = readFlag('forge.run.wrap', false);
  let light = readFlag('forge.run.light', false);

  function syncSettings() {
    setLightIcon.textContent = light ? '🌙' : '💡';
    setLightState.textContent = light ? '开' : '关';
    setLightState.classList.toggle('on', light);
    setWrapState.textContent = wrapped ? '开' : '关';
    setWrapState.classList.toggle('on', wrapped);
    if (setDiffState) {
      setDiffState.textContent = diffOn ? '开' : '关';
      setDiffState.classList.toggle('on', diffOn);
    }
  }

  function applyLight(on) {
    light = !!on;
    document.body.classList.toggle('light', light);
    // 首帧兜底用的底色也跟着换，免得 overscroll 时露出另一种颜色的边
    document.documentElement.style.background = light ? '#f1f5fb' : '#0a0d14';
    writeFlag('forge.run.light', light);
    syncSettings();
    if (cm) cm.refresh();
  }

  function applyWrap(on = wrapped, persist = true) {
    wrapped = !!on;
    if (cm) {
      cm.setOption('lineWrapping', wrapped);
      cm.refresh();
    }
    logEl.classList.toggle('nowrap', !wrapped);
    if (persist) writeFlag('forge.run.wrap', wrapped);
    syncSettings();
  }

  function closeSettings() {
    settingsMenu.hidden = true;
    btnSettings.setAttribute('aria-expanded', 'false');
  }

  btnSettings.addEventListener('click', (e) => {
    e.stopPropagation();
    const willOpen = settingsMenu.hidden;
    settingsMenu.hidden = !willOpen;
    btnSettings.setAttribute('aria-expanded', String(willOpen));
  });
  document.addEventListener('click', (e) => {
    if (settingsMenu.hidden) return;
    if (settingsMenu.contains(e.target) || btnSettings.contains(e.target)) return;
    closeSettings();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !settingsMenu.hidden) closeSettings();
    if (e.key === 'Escape') { closePeek(); closeSaveLib(); closeDiff(); }
  });
  $('#setLight').addEventListener('click', () => applyLight(!light));
  $('#setWrap').addEventListener('click', () => applyWrap(!wrapped));
  $('#setDiff').addEventListener('click', () => setDiffOn(!diffOn));
  $('#diffStat').addEventListener('click', () => {
    if (!diffRows.length) return;
    nextDiff();
  });

  /* ------------------------------ 左右宽度：比例 / 拖动 ------------------------------ */
  const mainEl = $('#main');
  const paneCode = $('#paneCode');
  const ratioBox = $('#ratioBox');

  function markRatio(label) {
    ratioBox.querySelectorAll('.rt').forEach((b) => b.classList.toggle('on', b.dataset.ratio === label));
  }

  function setSplitPercent(percent) {
    paneCode.style.setProperty('--split', `${percent}%`);
    try { localStorage.setItem('forge.run.split', String(percent)); } catch (e) { /* ignore */ }
  }

  function setRatio(a, b) {
    setSplitPercent((a / (a + b)) * 100);
    markRatio(`${a}:${b}`);
    if (cm) cm.refresh();
  }

  ratioBox.addEventListener('click', (e) => {
    const btn = e.target.closest('.rt');
    if (!btn) return;
    const [a, b] = btn.dataset.ratio.split(':').map(Number);
    setRatio(a, b);
  });

  (function initSplitter() {
    const sp = $('#splitter');
    const MIN = 240;
    let dragging = false;

    const onMove = (e) => {
      if (!dragging) return;
      const box = mainEl.getBoundingClientRect();
      const width = Math.max(MIN, Math.min(box.width - MIN - 14, e.clientX - box.left));
      paneCode.style.setProperty('--split', `${width}px`);
      try {
        localStorage.setItem('forge.run.split', String(Math.round((width / box.width) * 1000) / 10));
      } catch (err) { /* ignore */ }
      markRatio('');
    };
    const onUp = () => {
      if (!dragging) return;
      dragging = false;
      document.body.classList.remove('dragging');
      if (cm) cm.refresh();
    };

    sp.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      dragging = true;
      document.body.classList.add('dragging');
      if (sp.setPointerCapture) sp.setPointerCapture(e.pointerId);
    });
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  })();

  /* Ctrl + 滚轮缩放字号 */
  let fontSize = 12.4;
  try {
    const saved = Number(localStorage.getItem('forge.run.font'));
    if (saved >= 10 && saved <= 22) fontSize = saved;
  } catch (e) { /* ignore */ }

  function applyFont() {
    cm.getWrapperElement().style.fontSize = `${fontSize}px`;
    cm.refresh();
  }

  window.addEventListener('wheel', (e) => {
    if (!e.ctrlKey || !cm) return;
    const box = cm.getWrapperElement().getBoundingClientRect();
    if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom) return;
    e.preventDefault();
    fontSize = Math.min(22, Math.max(10, fontSize + (e.deltaY < 0 ? 1 : -1)));
    try { localStorage.setItem('forge.run.font', String(fontSize)); } catch (err) { /* ignore */ }
    applyFont();
  }, { passive: false });

  function updateCodeStat() {
    const text = cm.getValue();
    const lines = text.split('\n').length;
    const size = new Blob([text]).size;
    codeStat.textContent = `${lines} 行 · ${(size / 1024).toFixed(1)} KB`;
  }

  function updateCursorPos() {
    if (!cm) return;
    const pos = cm.getCursor();
    cursorPos.textContent = `行 ${pos.line + 1}, 列 ${pos.ch + 1}`;
    // 选中字数不放进顶栏（会把后面的按钮挤走），浮在代码区右下角
    const len = cm.somethingSelected() ? cm.getSelection().length : 0;
    selInfo.hidden = !len;
    if (len) selInfo.textContent = `选中 ${len} 字`;
  }

  /* ------------------------------ 查找（Ctrl+F） ------------------------------ */
  // 不用 CodeMirror 自带的 Search 对话框：它打开后不抢焦点，也没有命中计数和上下跳转。
  const findBar = $('#findBar');
  const findInput = $('#findInput');
  const findCount = $('#findCount');
  const findPrevBtn = $('#findPrev');
  const findNextBtn = $('#findNext');
  const FIND_MAX_MARKS = 500;      // 命中太多时只高亮前 500 处，计数仍是全量

  let findMarks = [];
  let findHits = [];               // [{from, to}]
  let findAt = -1;
  let findTimer = null;

  function clearFindMarks() {
    for (const mark of findMarks) {
      try { mark.clear(); } catch (e) { /* ignore */ }
    }
    findMarks = [];
  }

  function searchAll(query) {
    const out = [];
    if (!query) return out;
    let cur;
    try {
      cur = cm.getSearchCursor(query, { line: 0, ch: 0 }, { caseFold: true });
    } catch (e) {
      return out;
    }
    while (cur.findNext()) {
      out.push({ from: cur.from(), to: cur.to() });
      if (out.length >= 5000) break;      // 极端情况别把页面拖死
    }
    return out;
  }

  function paintFindMarks() {
    clearFindMarks();
    findHits.slice(0, FIND_MAX_MARKS).forEach((hit, i) => {
      findMarks.push(cm.markText(hit.from, hit.to, {
        className: i === findAt ? 'cm-find-current' : 'cm-find-hit',
      }));
    });
  }

  function updateFindCount() {
    const hasQuery = !!findInput.value;
    if (!hasQuery) {
      findCount.textContent = '0/0';
      findCount.classList.remove('none');
      findPrevBtn.disabled = true;
      findNextBtn.disabled = true;
      return;
    }
    if (!findHits.length) {
      findCount.textContent = '无结果';
      findCount.classList.add('none');
      findPrevBtn.disabled = true;
      findNextBtn.disabled = true;
      return;
    }
    findCount.classList.remove('none');
    findCount.textContent = `${findAt + 1}/${findHits.length}`;
    findPrevBtn.disabled = false;
    findNextBtn.disabled = false;
  }

  /** 当前光标之后的第一条命中（没有就绕回第一条） */
  function pickFindStart() {
    const pos = cm.getCursor('from');
    for (let i = 0; i < findHits.length; i += 1) {
      const from = findHits[i].from;
      if (from.line > pos.line || (from.line === pos.line && from.ch >= pos.ch)) return i;
    }
    return 0;
  }

  function goFind(index) {
    if (!findHits.length) return;
    findAt = (index + findHits.length) % findHits.length;
    const hit = findHits[findAt];
    paintFindMarks();
    updateFindCount();
    cm.setSelection(hit.from, hit.to, { scroll: false });
    cm.scrollIntoView({ from: hit.from, to: hit.to }, 80);
  }

  function runFind(keepAt) {
    findHits = searchAll(findInput.value);
    if (!findHits.length) {
      findAt = -1;
      clearFindMarks();
      updateFindCount();
      return;
    }
    if (keepAt && findAt >= 0) {
      findAt = Math.min(findAt, findHits.length - 1);
      paintFindMarks();
      updateFindCount();
    } else {
      goFind(pickFindStart());
    }
  }

  function stepFind(dir) {
    if (!findHits.length) return;
    goFind(findAt + dir);
  }

  function openFind() {
    if (!cm) return;
    findBar.hidden = false;
    const sel = cm.getSelection();
    // 选中一小段文字时带进输入框（和 VS Code 一样）
    if (sel && !/\n/.test(sel) && sel.length <= 80) findInput.value = sel;
    findInput.focus();
    findInput.select();
    runFind(false);
  }

  function closeFind() {
    if (findBar.hidden) return;
    findBar.hidden = true;
    clearFindMarks();
    findHits = [];
    findAt = -1;
    findCount.textContent = '0/0';
    findCount.classList.remove('none');
    if (cm) cm.focus();
  }

  findInput.addEventListener('input', () => {
    clearTimeout(findTimer);
    findTimer = setTimeout(() => runFind(false), 90);
  });
  findInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      stepFind(e.shiftKey ? -1 : 1);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeFind();
    }
  });
  findNextBtn.addEventListener('click', () => stepFind(1));
  findPrevBtn.addEventListener('click', () => stepFind(-1));
  $('#findClose').addEventListener('click', closeFind);

  /* ------------------------------ 代码里的链接（Ctrl + 点击） ------------------------------ */
  // 代码里出现的 http(s) 地址：平时是点线下划，按住 Ctrl / Cmd 时变蓝，点一下在新标签页打开。
  // 不改变文档内容（只 markText），所以不影响撤销、光标和搜索。
  const CODE_URL_RE = /https?:\/\/[^\s"'<>`\\]+/g;
  const URL_MAX_MARKS = 300;
  let urlMarks = [];
  let urlRanges = [];        // [{ from, to, url }]
  let urlTimer = null;

  function cmpPos(a, b) {
    return a.line !== b.line ? a.line - b.line : a.ch - b.ch;
  }

  function clearUrlMarks() {
    for (const mk of urlMarks) {
      try { mk.clear(); } catch (e) { /* ignore */ }
    }
    urlMarks = [];
    urlRanges = [];
  }

  function scanCodeUrls() {
    if (!cm) return;
    clearUrlMarks();
    const total = cm.lineCount();
    let count = 0;
    for (let i = 0; i < total && count < URL_MAX_MARKS; i += 1) {
      const text = cm.getLine(i);
      if (text.indexOf('http') < 0) continue;
      CODE_URL_RE.lastIndex = 0;
      let m;
      while ((m = CODE_URL_RE.exec(text))) {
        const raw = m[0].replace(URL_TAIL, '');
        if (!raw || raw.length < 8) continue;
        const from = { line: i, ch: m.index };
        const to = { line: i, ch: m.index + raw.length };
        urlRanges.push({ from: from, to: to, url: raw });
        urlMarks.push(cm.markText(from, to, {
          className: 'cm-url',
          attributes: { 'data-url': raw },
          title: 'Ctrl + 点击打开：' + raw,
        }));
        count += 1;
        if (count >= URL_MAX_MARKS) break;
      }
    }
  }

  function scheduleUrlScan() {
    clearTimeout(urlTimer);
    urlTimer = setTimeout(scanCodeUrls, 300);
  }

  function setLinkMode(on) {
    document.body.classList.toggle('link-mode', !!on);
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Control' || e.key === 'Meta') setLinkMode(true);
  });
  document.addEventListener('keyup', (e) => {
    if (e.key === 'Control' || e.key === 'Meta') setLinkMode(false);
  });
  window.addEventListener('blur', () => setLinkMode(false));

  /* ------------------------------ 日志区 ------------------------------ */
  function clearLog() {
    logEl.innerHTML = '';
    liveRow = { stdout: null, stderr: null };
    shownLines = 0;
    itemCount = 0;
    itemCountEl.textContent = '0';
    lineCountEl.textContent = '0';
    logStat.textContent = '空';
  }

  function scrollLog() {
    if ($('#autoScroll').checked) logEl.scrollTop = logEl.scrollHeight;
  }

  const URL_RE = /https?:\/\/[^\s"'<>`\\]+/g;
  const URL_TAIL = /[.,;:!?)\]}>]+$/;

  /** 把文本里的 http(s) 链接做成可点的新标签页链接（用 DOM 拼，天然不担心注入） */
  function linkifyInto(el, text) {
    el.textContent = '';
    const src = String(text || '');
    let last = 0;
    let m;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(src))) {
      const raw = m[0].replace(URL_TAIL, '');
      if (!raw || raw.length < 8) continue;
      if (m.index > last) el.appendChild(document.createTextNode(src.slice(last, m.index)));
      const a = document.createElement('a');
      a.className = 'log-link';
      a.href = raw;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = raw;
      a.title = '在新标签页打开：' + raw;
      el.appendChild(a);
      last = m.index + raw.length;
      URL_RE.lastIndex = last;
    }
    if (last < src.length) el.appendChild(document.createTextNode(src.slice(last)));
    if (!el.childNodes.length) el.textContent = src;
  }

  function addRow(kind, text, index) {
    const row = document.createElement('div');
    row.className = `row ${kind}`;
    const gut = document.createElement('span');
    gut.className = 'gut';
    gut.textContent = index ? String(index) : '';
    const txt = document.createElement('span');
    txt.className = 'txt';
    linkifyInto(txt, text === '' ? '\u00a0' : text);
    row.appendChild(gut);
    row.appendChild(txt);
    logEl.appendChild(row);
    shownLines += 1;
    lineCountEl.textContent = String(shownLines);
    if (kind !== 'meta' && kind !== 'sys') logStat.textContent = `${shownLines} 行`;
    scrollLog();
    return row;
  }

  function pushOutput(line, partial) {
    const kind = line.startsWith('[runner]') ? 'meta'
      : (line.startsWith('[error]') || line.startsWith('[stop]') || line.startsWith('[timeout]')) ? 'err' : 'out';
    const stream = 'stdout';
    if (partial) {
      if (!liveRow[stream]) liveRow[stream] = addRow(kind, line, shownLines + 1);
      // 流式过程中只追加纯文本，别把已生成的 <a> 冲掉
      else liveRow[stream].querySelector('.txt').appendChild(document.createTextNode(line));
      scrollLog();
      return;
    }
    if (liveRow[stream]) {
      const txt = liveRow[stream].querySelector('.txt');
      txt.appendChild(document.createTextNode(line));
      // 一整行拼完了：整体重排一次，把流式过程中漏掉的 URL 也变成链接
      linkifyInto(txt, txt.textContent || '');
      liveRow[stream] = null;
      scrollLog();
      return;
    }
    addRow(kind, line, shownLines + 1);
  }

  function setState(text, cls) {
    stateEl.className = `state ${cls || ''}`.trim();
    stateEl.innerHTML = `<i></i>${esc(text)}`;
    footState.textContent = text;
  }

  const ICON_RUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4v16l13-8z"/></svg>';
  const ICON_STOP = '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1.5"/></svg>';

  function setRunning(on) {
    running = on;
    btnRun.innerHTML = on
      ? `${ICON_STOP}<span id="btnRunText">停止</span>`
      : `${ICON_RUN}<span id="btnRunText">运行</span>`;
    btnRun.classList.toggle('stop', on);
    btnRun.title = on ? '停止（断开 SSE，服务端杀掉进程树）' : '运行（Ctrl+Enter）';
  }

  function tick() {
    elapsedEl.textContent = `${((performance.now() - startAt) / 1000).toFixed(2)}s`;
  }

  /* ------------------------------ 元信息条（目标/引擎/解析） ------------------------------ */
  const PARSE_LABEL = { lxml: 'lxml + XPath', json: 'json', none: '仅采集' };

  /**
   * 元信息从哪来：**先读代码里的 CONFIG**，读不到（手写脚本没有 CONFIG）才退回配置快照。
   *
   * 不能反过来。配置快照是「生成那一刻」的记录，存了之后用户在编辑器里把
   * `"engine"` 改成 curl_cffi、或把解析方式改成 json，它不会跟着变，展示就会过期。
   * 代码才是唯一事实来源；配置快照只当兜底（旧配置 / 手写脚本没有 CONFIG 时）。
   */
  function extractMeta(code, configJson) {
    const text = String(code || '');
    const url = (text.match(/"url":\s*"([^"]+)"/) || [])[1];
    const lib = (text.match(/"engine":\s*"([^"]+)"/) || [])[1];
    const parseMode = (text.match(/"parse":\s*\{[^}]*"mode":\s*"(\w+)"/) || [])[1];
    // CONFIG 现在是精简的：等于默认值的键**不会写出来**（engine=requests、parse.mode=lxml）。
    // 所以取不到就当默认值显示，而不是显示 '-'（那会让人以为配置坏了）。
    const isAsync = /"async_mode":\s*True/.test(text) || /asyncio\.run\(/.test(text);
    if (url || lib || parseMode) {
      const engine = lib || 'requests';
      return {
        url: url || '-',
        engine: `${engine} · ${isAsync ? '异步' : '同步'}`,
        parse: PARSE_LABEL[parseMode] || parseMode || PARSE_LABEL.lxml,
      };
    }
    try {
      // 配置快照在 ES 里是**对象**（不是 JSON 文本）；老数据/外部传的仍可能是字符串
      const cfg = (configJson && typeof configJson === 'object')
        ? configJson : JSON.parse(configJson || '');
      const fetch = cfg.fetch || {};
      const parse = cfg.parse || {};
      const cfgLib = fetch.lib || cfg.lib || 'requests';
      const cfgAsync = fetch.async_mode !== undefined ? fetch.async_mode : cfg.asyncMode;
      const mode = parse.mode || cfg.parseMode || 'lxml';
      return {
        url: cfg.url || '-',
        engine: `${cfgLib} · ${cfgAsync ? '异步' : '同步'}`,
        parse: PARSE_LABEL[mode] || mode,
      };
    } catch (e) {
      return { url: '-', engine: 'requests · 同步', parse: PARSE_LABEL.lxml };
    }
  }

  function applyMeta(code, configJson) {
    const m = extractMeta(code, configJson);
    // 顶部不再显示「目标地址」（详情页的地址本来就在下面输入框里），改成这一页是干嘛的；
    // 目标地址降级成悬浮提示，想核对还是能看到。
    // 类型现在是可选的：它决定「额外操作」有哪些、运行方式、文件名，
    // 以及注入规则存进 compose_list 还是 compose_detail。目标地址降级成悬浮提示。
    const sel = $('#typeSel');
    if (sel) sel.value = codeType;
    const tag = $('#typeTag');
    if (tag) {
      const tip = '页面类型：决定「额外操作」有哪些、运行方式、文件名，以及注入规则存进哪个字段';
      tag.title = m.url && m.url !== '-' ? `${m.url} · ${tip}` : tip;
    }
    $('#metaEngine').textContent = m.engine;
    $('#metaParse').textContent = m.parse;
  }

  // 编辑中改 CONFIG（引擎 / 解析方式）时跟着刷新，别让顶栏一直显示旧值
  let metaTimer = null;
  function scheduleMeta() {
    clearTimeout(metaTimer);
    metaTimer = setTimeout(() => applyMeta(cm.getValue(), taskConfig(task)), 300);
  }

  /* ------------------------------ 与数据库版本对比 ------------------------------ */
  /**
   * 行级 diff：先剥掉公共前后缀，中间不一样的那段分别当「删除」和「新增」。
   * 不追求最小编辑序列（不引 LCS），够看清「改了哪几行」，而且是 O(n)。
   */
  function lineDiff(oldText, newText) {
    const a = String(oldText || '').split('\n');
    const b = String(newText || '').split('\n');
    let head = 0;
    while (head < a.length && head < b.length && a[head] === b[head]) head += 1;
    let tailA = a.length - 1;
    let tailB = b.length - 1;
    while (tailA >= head && tailB >= head && a[tailA] === b[tailB]) { tailA -= 1; tailB -= 1; }
    return {
      head,                                   // 从第 head+1 行开始不一样
      removed: a.slice(head, tailA + 1),
      added: b.slice(head, tailB + 1),
    };
  }

  /* ------------------------------ 实时改动标记（对比数据库版本） ------------------------------ */
  /**
   * 左侧标出「相对数据库版本改了哪些行」：绿 + 新增、黄 ~ 修改、红 - 删除。
   *
   * 只往行上挂 class / 自定义 gutter marker，**不动文档内容** —— 所以不污染撤销栈，
   * 也不影响光标、搜索和滚动位置。删除的行在编辑器里已经不存在，只能标在它原来的位置那一行。
   *
   * 基准是「打开页面时数据库里那一版」，不是「上次本地保存」：刷新后照样能看出改了哪些行。
   * 保存 / 重置 / 切换列表↔详情后由 syncDiffBase() 换基准。
   */
  const DIFF_CELLS_MAX = 4e6;          // 约 2000 行 × 2000 行；再大只做首尾粗略对比
  const DIFF_FLAG = 'forge.run.diff';
  const DIFF_CLASSES = ['cm-diff-add', 'cm-diff-mod', 'cm-diff-del'];
  let diffBase = null;                  // 基准文本；null = 没得比（非 saved 模式）
  let diffOn = readFlag(DIFF_FLAG, true);   // 嫌花可以关掉，偏好在 localStorage
  let diffTally = { mod: 0, add: 0, del: 0 };
  let diffRows = [];                    // 有标记的行号（升序），点统计时按它循环跳
  let diffAt = -1;
  let diffTimer = null;
  let diffFlashTimer = null;

  function lineHash(s) {
    let x = 2166136261;
    for (let i = 0; i < s.length; i++) { x ^= s.charCodeAt(i); x = Math.imul(x, 16777619); }
    return x >>> 0;
  }

  /**
   * 行级 LCS。返回 { mods, adds, delAt }：
   *   mods  = 改过的行（同一段里既有删又有增）
   *   adds  = 纯新增的行
   *   delAt = { 新文本行号: 删掉的行数 }，纯删除只能挂在相邻行上
   */
  function diffByLine(a, b) {
    const n = a.length;
    const m = b.length;
    const mods = new Set();
    const adds = new Set();
    const delAt = new Map();
    const addDel = (at, count) => {
      if (!count) return;
      const key = Math.max(0, Math.min(at, b.length - 1));
      delAt.set(key, (delAt.get(key) || 0) + count);
    };

    // 文件特别大时别开 DP 表（3000×3000 的方向表就是 9MB），退回「只比首尾」
    if (n * m > DIFF_CELLS_MAX) {
      let head = 0;
      while (head < n && head < m && a[head] === b[head]) head += 1;
      let ta = n - 1;
      let tb = m - 1;
      while (ta >= head && tb >= head && a[ta] === b[tb]) { ta -= 1; tb -= 1; }
      for (let i = head; i <= tb; i++) mods.add(i);
      addDel(tb, ta - head + 1);
      return { mods, adds, delAt, coarse: true };
    }

    const ha = new Uint32Array(n);
    const hb = new Uint32Array(m);
    for (let i = 0; i < n; i++) ha[i] = lineHash(a[i]);
    for (let j = 0; j < m; j++) hb[j] = lineHash(b[j]);
    const dir = new Uint8Array(n * m);
    let prev = new Uint16Array(m + 1);
    let cur = new Uint16Array(m + 1);
    for (let i = 1; i <= n; i++) {
      for (let j = 1; j <= m; j++) {
        const k = (i - 1) * m + (j - 1);
        if (ha[i - 1] === hb[j - 1]) { cur[j] = prev[j - 1] + 1; dir[k] = 0; }
        else if (prev[j] >= cur[j - 1]) { cur[j] = prev[j]; dir[k] = 1; }
        else { cur[j] = cur[j - 1]; dir[k] = 2; }
      }
      const t = prev; prev = cur; cur = t; cur[0] = 0;
    }

    let i = n;
    let j = m;
    const delSet = new Set();
    const addSet = new Set();
    while (i > 0 && j > 0) {
      const d = dir[(i - 1) * m + (j - 1)];
      if (d === 0) { i -= 1; j -= 1; }
      else if (d === 1) { delSet.add(i - 1); i -= 1; }
      else { addSet.add(j - 1); j -= 1; }
    }
    while (i > 0) { i -= 1; delSet.add(i); }
    while (j > 0) { j -= 1; addSet.add(j); }

    // 相邻的「删 + 增」合成一处修改，剩下的才是纯新增 / 纯删除
    i = 0;
    j = 0;
    while (i < n || j < m) {
      if (i < n && j < m && !delSet.has(i) && !addSet.has(j)) { i += 1; j += 1; continue; }
      const ds = [];
      while (i < n && delSet.has(i)) { ds.push(i); i += 1; }
      const as = [];
      while (j < m && addSet.has(j)) { as.push(j); j += 1; }
      if (!ds.length && !as.length) { i += 1; j += 1; continue; }
      const k = Math.min(ds.length, as.length);
      for (let x = 0; x < k; x++) mods.add(as[x]);
      for (let x = k; x < as.length; x++) adds.add(as[x]);
      addDel(j - 1, ds.length - k);
    }
    return { mods, adds, delAt, coarse: false };
  }

  function clearDiffMarks() {
    if (!cm) return;
    const n = cm.lineCount();
    for (let i = 0; i < n; i++) {
      for (const cls of DIFF_CLASSES) cm.removeLineClass(i, 'background', cls);
      cm.removeLineClass(i, 'background', 'cm-diff-flash');   // 关掉时正在闪的那行也清掉
    }
    cm.clearGutter('diff-gutter');
    diffRows = [];
    diffAt = -1;
  }

  function renderDiffStat(coarse) {
    const el = $('#diffStat');
    const { mod, add, del } = diffTally;
    el.hidden = false;
    if (!mod && !add && !del) {
      el.className = 'pill-mini diffstat clean';
      el.textContent = '与库一致';
      el.title = coarse ? '文件较大，只做了粗略对比' : '和数据库里的版本完全一致';
      return;
    }
    const parts = [];
    if (mod) parts.push(`<span class="dm">~${mod}</span>`);
    if (add) parts.push(`<span class="da">+${add}</span>`);
    if (del) parts.push(`<span class="dd">−${del}</span>`);
    el.className = 'pill-mini diffstat';
    el.innerHTML = parts.join('<span class="sep">·</span>');
    el.title = (coarse ? '文件较大，只做了粗略对比；' : '相对数据库版本：')
      + '点一下跳到下一处改动';
  }

  function paintDiff() {
    if (!cm) return;
    const stat = $('#diffStat');
    if (!diffOn || diffBase === null) {
      clearDiffMarks();
      stat.hidden = true;
      return;
    }
    const a = String(diffBase).replace(/\r\n/g, '\n').replace(/\n+$/, '').split('\n');
    const b = cm.getValue().replace(/\r\n/g, '\n').replace(/\n+$/, '').split('\n');
    const r = diffByLine(a, b);
    let del = 0;
    r.delAt.forEach((count) => { del += count; });
    diffTally = { mod: r.mods.size, add: r.adds.size, del };

    const gutters = cm.getOption('gutters') || [];
    if (gutters.indexOf('diff-gutter') < 0) {
      // 注意必须带上 CodeMirror-linenumbers，否则行号列会消失
      cm.setOption('gutters', ['CodeMirror-linenumbers', 'diff-gutter']);
    }

    cm.operation(() => {
      clearDiffMarks();
      const mark = (line, cls, text, title) => {
        if (line < 0 || line >= cm.lineCount()) return;
        const el = document.createElement('div');
        el.className = 'dg ' + cls;
        el.textContent = text;
        if (title) el.title = title;
        cm.setGutterMarker(line, 'diff-gutter', el);
      };
      r.adds.forEach((line) => {
        cm.addLineClass(line, 'background', 'cm-diff-add');
        mark(line, 'add', '+', '新增的行');
      });
      r.mods.forEach((line) => {
        cm.addLineClass(line, 'background', 'cm-diff-mod');
        mark(line, 'mod', '~', '这一行改过');
      });
      r.delAt.forEach((count, line) => {
        cm.addLineClass(line, 'background', 'cm-diff-del');
        mark(line, 'del', count > 1 ? `-${count}` : '-', `这里删掉了 ${count} 行`);
      });
      diffRows = [...new Set([...r.adds, ...r.mods, ...r.delAt.keys()])].sort((x, y) => x - y);
    });

    renderDiffStat(r.coarse);
  }

  function scheduleDiff() {
    clearTimeout(diffTimer);
    diffTimer = setTimeout(paintDiff, 220);
  }

  /** 基准换成「当前类型（列表 / 详情）在数据库里的那一版」 */
  function syncDiffBase() {
    if (mode !== 'saved' || !task) {
      diffBase = null;
    } else {
      const base = codeType === 'detail' ? task.code_detail : task.code_list;
      // 库里这一栏是空的（比如新配置还没写详情代码）：没有可比的版本，
      // 不把编辑器里的提示注释标成「新增」
      diffBase = base || null;
    }
    paintDiff();
  }

  /** 跳到下一处改动（循环），闪过一行 */
  function nextDiff() {
    if (!diffRows.length) return false;
    diffAt = (diffAt + 1) % diffRows.length;
    const line = diffRows[diffAt];
    cm.setCursor({ line, ch: 0 });
    cm.scrollIntoView({ line, ch: 0 }, 120);
    cm.addLineClass(line, 'background', 'cm-diff-flash');
    clearTimeout(diffFlashTimer);
    diffFlashTimer = setTimeout(() => cm.removeLineClass(line, 'background', 'cm-diff-flash'), 780);
    return true;
  }

  function setDiffOn(on) {
    diffOn = !!on;
    writeFlag(DIFF_FLAG, diffOn);
    syncSettings();
    if (!diffOn && cm) {
      const gutters = cm.getOption('gutters') || [];
      if (gutters.indexOf('diff-gutter') >= 0) cm.setOption('gutters', ['CodeMirror-linenumbers']);
    }
    paintDiff();
  }

  let diffOnOk = null;


  /** 打开 diff 弹窗；onOk 是「确定」之后要做的事。 */
  function openDiff(title, diff, okText, onOk) {
    const body = $('#diffBody');
    const rows = [];
    const LIMIT = 200;
    const startLine = diff.head + 1;
    diff.removed.slice(0, LIMIT).forEach((text, i) => {
      rows.push(`<div class="cl del"><span class="ln">-${startLine + i}</span>`
        + `<span class="tx">${esc(text) || ' '}</span><span class="src">数据库</span></div>`);
    });
    diff.added.slice(0, LIMIT).forEach((text, i) => {
      rows.push(`<div class="cl add"><span class="ln">+${startLine + i}</span>`
        + `<span class="tx">${esc(text) || ' '}</span><span class="src">编辑框</span></div>`);
    });
    if (diff.removed.length > LIMIT || diff.added.length > LIMIT) {
      rows.push('<div class="cl"><span class="ln">…</span>'
        + `<span class="tx">差异太多，只显示前 ${LIMIT} 行</span></div>`);
    }
    body.innerHTML = rows.join('') || '<div class="cl"><span class="tx">没有差异</span></div>';
    $('#diffTitle').textContent = title;
    $('#diffStatText').textContent = `第 ${startLine} 行起 · 新增 ${diff.added.length} 行 · 删除 ${diff.removed.length} 行`;
    $('#btnDiffGo').textContent = okText || '确定';
    diffOnOk = onOk || null;
    $('#mDiff').classList.add('on');
  }

  function closeDiff() {
    $('#mDiff').classList.remove('on');
    diffOnOk = null;
  }

  /* ------------------------------ 保存 / 重置 ------------------------------ */
  /**
   * 测试页拿到数据库身份：把当前代码存进代码库，就地转成 saved 模式。
   * 生成页只负责生成和测试，「能不能存」由这里决定 —— 试跑没问题再存。
   */
  /** 打开「保存到配置信息」弹窗（替代 window.prompt）。 */
  function openSaveLib() {
    if (!cm.getValue().trim()) return addRow('err', '[save] 没有代码可保存', 0);
    const fallback = String(genMeta.filename || (codeType === 'detail' ? 'detail.py' : 'spider.py'))
      .replace(/\.py$/, '').replace(/_(spider|detail)$/, '') || '未命名配置';
    saveLibSetKind(codeType);         // 默认按当前页面的类型，可在这里改
    $('#saveLibName').value = fallback;
    $('#saveLibTip').textContent = '';
    $('#saveLibTip').className = 'name-tip';
    $('#btnSaveLibGo').textContent = '保存';
    $('#mSaveLib').classList.add('on');
    setTimeout(() => { $('#saveLibName').focus(); $('#saveLibName').select(); }, 50);
    checkSaveLibName();
  }

  function closeSaveLib() { $('#mSaveLib').classList.remove('on'); }

  /** 弹窗里选的是「列表代码」还是「详情代码」 */
  function saveLibKind() {
    const on = $('#saveLibKindSeg .mini-btn.on');
    return on ? on.dataset.kind : codeType;
  }

  /** 同步分段按钮 + 标题/提示里的叫法 */
  function saveLibSetKind(kind) {
    document.querySelectorAll('#saveLibKindSeg .mini-btn').forEach((b) => {
      b.classList.toggle('on', b.dataset.kind === kind);
    });
    $('#saveLibKind').textContent = kind === 'detail' ? '详情代码' : '列表代码';
    $('#saveLibPart').textContent = kind === 'detail' ? '详情代码' : '列表代码';
  }

  let saveLibTimer = null;

  /** 名称规则 + 是否已有同名配置（名称的 sha256 就是它的 id）。 */
  async function checkSaveLibName() {
    const tip = $('#saveLibTip');
    const go = $('#btnSaveLibGo');
    const name = $('#saveLibName').value.trim();
    tip.className = 'name-tip';
    go.textContent = '保存';
    if (!name) { tip.textContent = '名称同时是唯一标识，只能用中文、字母、数字、_ - .'; return; }
    if (!NAME_RE.test(name)) { tip.textContent = NAME_RULE; tip.classList.add('bad'); return; }

    tip.textContent = '名称可用，正在查重…';
    clearTimeout(saveLibTimer);
    saveLibTimer = setTimeout(async () => {
      try {
        const hit = await api('/api/codes/exists?name=' + encodeURIComponent(name));
        if ($('#saveLibName').value.trim() !== name) return;   // 期间又改了
        if (hit.exists) {
          const hasList = !!hit.has_list;
          const hasDetail = !!hit.has_detail;
          const kind = saveLibKind();
          const part = kind === 'detail' ? '详情代码' : '列表代码';
          const targetHas = kind === 'detail' ? hasDetail : hasList;
          const stateText = `列表页代码：${hasList ? '有' : '无'}，详情页代码：${hasDetail ? '有' : '无'}`;
          if (targetHas) {
            tip.textContent = `已存在同名配置（更新于 ${hit.updated_at || '-'}）｜${stateText}；`
              + `保存会覆盖它的${part}`;
            tip.className = 'name-tip warn';
            go.textContent = '覆盖保存';
          } else {
            tip.textContent = `已存在同名配置（更新于 ${hit.updated_at || '-'}）｜${stateText}；`
              + `本次会补上它的${part}，不覆盖已有代码`;
            tip.className = 'name-tip ok';
          }
        } else {
          tip.textContent = '名称可用（新配置）';
          tip.className = 'name-tip ok';
        }
      } catch (e) { tip.textContent = ''; }
    }, 250);
  }

  /** 弹窗里点「保存 / 覆盖保存」：真正写库，成功后就地转成 saved。 */
  async function doSaveLib(allowNoConfig = false) {
    const name = $('#saveLibName').value.trim();
    if (!NAME_RE.test(name)) {
      $('#saveLibTip').textContent = name ? NAME_RULE : '请填写名称';
      $('#saveLibTip').className = 'name-tip bad';
      $('#saveLibName').focus();
      return;
    }
    // 原样保存（不 trim）：trim 会和编辑框内容对不上，之后「保存」会算出假差异
    const code = cm.getValue();
    if (!code.trim()) return addRow('err', '[save] 没有代码可保存', 0);

    // 「额外操作」就在这个弹窗里，选了什么一眼能看见；选「无」保存前再确认一次
    const go = $('#btnSaveLibGo');
    go.disabled = true;
    let composeRule = null;     // 这次要存的注入规则（null = 不上报）
    let opLabel = '无';
    try {
      const kind = saveLibKind();
      const payload = { name };
      if (allowNoConfig) payload.allow_no_config = true;
      if (kind === 'detail') payload.code_detail = code;
      else payload.code_list = code;

      // 把当前「额外操作」的注入规则也存一份（存**模板**：占位符不渲染，
      // 参数等真正运行时再由调用方给）。这样代码 + 注入逻辑就是一个自足的单元，
      // 外部程序读库就能原样复现，不依赖平台当时选了什么。
      const op = saveLibOp();
      opLabel = (op && (op.logLabel || op.label)) || '无';
      composeRule = composeOf(op);
      if (!composeRule && !allowNoConfig) {
        const ok = window.confirm('当前未选择额外操作，确认要继续进行吗？');
        if (!ok) return;
      }
      if (composeRule) {
        // 存**对象**（ES 里 compose_* 就是 object），不是 JSON.stringify 后的字符串
        if (kind === 'detail') payload.compose_detail = composeRule;
        else payload.compose_list = composeRule;
      }

      const data = await api('/api/codes', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      closeSaveLib();

      codeId = data.id;
      mode = 'saved';
      task = data.item;
      opTouched = false;
      // 这次选的是详情，就把页面切到详情模式（运行 / 入库 / 文件名都跟着变）
      if (kind !== codeType) {
        addRow('sys', `[save] 已按「${kind === 'detail' ? '详情代码' : '列表代码'}」保存，页面切成${kind === 'detail' ? '详情' : '列表'}模式`, 0);
        await setCodeType(kind);
      }
      history.replaceState(null, '', codeType === 'detail' && dataId
        ? `/editor?type=detail&id=${encodeURIComponent(dataId)}`
        : (codeType === 'detail'
          ? `/editor?type=detail&code_id=${encodeURIComponent(codeId)}`
          : `/editor?type=list&id=${encodeURIComponent(codeId)}`));
      setFileName(task.name);
      applyMeta(cm.getValue(), taskConfig(task));
      applyMode();
      addRow('sys', `[save] ${data.created ? '已新建' : '已更新同名'}配置「${task.name}」`, 0);
      // 存没存注入规则，必须说清楚：空串很常见（选的是「无」），不说的话下次看库会以为是 bug
      if (composeRule) {
        addRow('sys', `[save] 同时存下了注入规则（「${opLabel}」，${JSON.stringify(composeRule).length} 字符）`
          + `，以后运行会用库里这份`, 0);
      } else {
        addRow('sys', '[save] 未存注入规则：「额外操作」当前是「无」。'
          + '要让这份代码连入库规则一起存，选好操作再保存一次', 0);
      }
      setState('已保存', 'done');
    } catch (e) {
      if (!allowNoConfig && e.message.includes('无法自动提取')) {
        const ok = window.confirm('无法自动提取 CONFIG 配置快照（含变量或函数调用）。\n\n'
          + '是否仅保存代码？保存后配置页的「按 URL 搜索 / 配置快照」可能为空，采集运行不受影响。');
        if (ok) return await doSaveLib(true);
      }
      addRow('err', `[save] 保存失败：${e.message}`, 0);
      setState('保存失败', 'fail');
    } finally {
      go.disabled = false;
    }
  }

  /** 当前选中的「额外操作」→ 要存的 JSON 文本（选「无」返回空串） */
  function composeOf(op) {
    const cfg = (op && op.config) || {};
    return Object.keys(cfg).length ? cfg : null;
  }

  function currentCompose() {
    return composeOf(currentOp());
  }

  async function saveCodeDb() {
    if (!codeId) return;
    const field = codeType === 'detail' ? 'code_detail' : 'code_list';
    const composeField = codeType === 'detail' ? 'compose_detail' : 'compose_list';
    const oldText = (task && task[field]) || '';
    const newText = cm.getValue();
    // 注入规则也要一起存：保存过之后「保存到配置」就隐藏了，
    // 只存代码的话，库里那份规则永远改不了。
    const oldCompose = asConfig(task && task[composeField]);
    const newCompose = currentCompose();
    const ruleChanged = JSON.stringify(oldCompose || {}) !== JSON.stringify(newCompose || {});

    if (oldText === newText && !ruleChanged) {
      setState('已是数据库中的代码', '');
      return addRow('sys', '[save] 代码和注入规则都跟数据库一致，没有要保存的改动', 0);
    }
    if (oldText === newText) {
      // 只改了规则：没有代码 diff 可看，单独确认一次
      const cur2 = currentOp();
      const label = (cur2 && (cur2.logLabel || cur2.label)) || '无';
      if (!window.confirm(`代码没有改动，但注入规则要换成「${label}」。\n\n`
        + '保存后，以后运行都用这份新规则。继续吗？')) return;
      return doSaveCodeDb(field, newText, composeField, newCompose, true);
    }
    const diff = lineDiff(oldText, newText);
    openDiff('保存前确认：和数据库版本不一致', diff, '保存',
      () => doSaveCodeDb(field, newText, composeField, newCompose, ruleChanged));
  }

  async function doSaveCodeDb(field, newText, composeField, newCompose, ruleChanged) {
    try {
      await api(`/api/codes/${codeId}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ [field]: newText, [composeField]: newCompose || {} }),
      });
      if (task) { task[field] = newText; task[composeField] = newCompose; }
      applyMeta(cm.getValue(), taskConfig(task));
      setState('已保存', 'done');
      syncDiffBase();          // 刚写回去的这版就是新基准，标记应该全部消失
      if (ruleChanged) {
        const cur = currentOp();
        const label = (cur && (cur.logLabel || cur.label)) || '无';
        addRow('sys', `[save] 注入规则已同步为「${label}」`, 0);
      }
    } catch (e) {
      addRow('err', `[save] 保存失败：${e.message}`, 0);
      setState('保存失败', 'fail');
    }
  }

  function resetCode() {
    if (mode === 'saved') {
      if (!task) return;
      const field = codeType === 'detail' ? 'code_detail' : 'code_list';
      const dbText = task[field] || '';
      if (cm.getValue() === dbText) { setState('已是数据库中的代码', ''); return; }
      const diff = lineDiff(dbText, cm.getValue());
      openDiff('重置前确认：这些改动会丢失', diff, '丢弃改动并恢复',
        () => {
          const pos = cm.getCursor();
          cm.setValue(dbText);
          cm.clearHistory();
          cm.setCursor(pos);
          // 「额外操作」也回到库里存的那份（没有就是「无」）——
          // 只重置代码、把规则留在手动选的那项上，等于"看起来重置了其实没有"
          opTouched = false;
          renderOpSelect();
          setState('已重置为数据库中的代码', '');
          addRow('sys', '[reset] 已恢复成数据库里的版本', 0);
        });
    } else if (mode === 'generated') {
      if (cm.getValue() === genCode) { setState('已是生成页带来的代码', ''); return; }
      const pos = cm.getCursor();
      cm.setValue(genCode);
      cm.clearHistory();
      cm.setCursor(pos);
      opTouched = false;
      renderOpSelect();          // 同样把「额外操作」复位（没有库里身份 → 回到「无」）
      setState('已重置为生成页带来的代码', '');
    }
  }

  /* ------------------------------ 详情 URL ------------------------------ */
  /** 站内相对地址（/story/1）补成绝对地址，否则子进程里 requests 会报 MissingSchema */
  /** 写文件名：头栏窄的时候会省略号，title 让悬停能看到全名 */
  function setFileName(name) {
    const el = $('#fileLabel');
    el.textContent = name;
    el.title = name;
  }

  const absUrl = (u) => {
    const s = String(u || '').trim();
    return s.startsWith('/') ? location.origin + s : s;
  };

  const shortId = (id) => {
    const s = String(id || '');
    return s.length > 24 ? s.slice(0, 8) + '…' + s.slice(-6) : s;
  };

  /** 手动模式没有现成地址时，先从配置、再从代码里的 "url" 兜一个，省得自己敲 */
  function guessDetailUrl() {
    const box = $('#detailUrl');
    if ((box.value || '').trim()) return;
    let url = '';
    try {
      const raw = taskConfig(task);
      const cfg = (raw && typeof raw === 'object') ? raw : JSON.parse(raw || genConfig || '{}');
      url = cfg.url || '';
    } catch (e) { /* 配置不是 JSON 就算了 */ }
    if (!url) {
      const m = /"url"\s*:\s*"([^"]+)"/.exec(loadedCode || cm.getValue() || '');
      if (m) url = m[1];
    }
    if (url) {
      box.value = absUrl(url);
      window.clearableSync && window.clearableSync(box);
    }
  }

  /** 详情地址一直可编辑；取不到列表记录时留空，就用代码里的 CONFIG.url */
  function applyDetailUrlMode() {
    const box = $('#detailUrl');
    box.readOnly = false;
    window.clearableSync && window.clearableSync(box);
  }

  /** 从数据行点进来时按 id 取一次地址（没有刷新按钮，取不到就让人手填） */
  async function loadDetailUrl() {
    if (!dataId) { guessDetailUrl(); return false; }
    try {
      const row = await api('/api/data/' + encodeURIComponent(dataId));
      const box = $('#detailUrl');
      box.value = row.url || '';
      window.clearableSync && window.clearableSync(box);
      return true;
    } catch (e) {
      // 取不到记录（配置被删会级联删列表数据、旧链接里的 id 也可能对不上）：
      // 不打断流程，退回「用代码里的地址」，人也可以直接填
      addRow('sys', `[live] 取不到这条数据 #${shortId(dataId)}：${e.message}；改为手填 URL`, 0);
      guessDetailUrl();
      return false;
    }
  }

  /* -------------------- 额外操作：选项全部来自后端 compose_ops.py -------------------- */
  // 前端不认识任何具体操作，也不提供任何参数输入框：要调 strict / repeat / overwrite，
  // 改 compose_ops.py 里那行代码。下拉里选什么，就把那个操作的 config 原样发给后端。
  let presetOps = [];               // 后端给的预设，**原样不动**（[{id, label, kind, note, config, needs}]）
  let composeOps = [];              // 下拉里实际显示的（预设副本 + 可能的「库里已存规则」）
  let opTouched = false;            // 用户手动改过下拉吗（没改过就优先选库里存的那条）

  /** 切换页面类型。**所有改类型的地方都必须走这里** ——
   *  之前只有初始化拉一次 ops，切类型后下拉还停在旧类型上，
   *  保存到配置时就会把列表的注入规则写进 compose_detail（详情脚本没有那个锚点，注入是空的）。
   */
  async function setCodeType(kind) {
    const next = kind === 'detail' ? 'detail' : 'list';
    const changed = next !== codeType;
    codeType = next;
    const sel = $('#typeSel');
    if (sel) sel.value = next;
    // 已入库页面：统一写成 type + id 的链接（列表 id=配置 id，详情 id=数据行 id）；
    // 详情没有数据行时保留 code_id 兼容形态。测试/直接访问页面保留 test=1 等原有参数。
    if (mode === 'saved' && codeId) {
      const href = next === 'list'
        ? `/editor?type=list&id=${encodeURIComponent(codeId)}`
        : (dataId
          ? `/editor?type=detail&id=${encodeURIComponent(dataId)}`
          : `/editor?type=detail&code_id=${encodeURIComponent(codeId)}`);
      history.replaceState(null, '', href);
    } else {
      const url = new URL(location.href);
      url.searchParams.set('type', next);
      history.replaceState(null, '', url.pathname + url.search);
    }
    if (cm) applyMeta(cm.getValue(), taskConfig(task));
    applyMode();
    if (changed) {
      opTouched = false;              // 换了类型，之前的选择没有意义
      await loadComposeOps();         // 重拉 + 复位到第一个（无）
    } else {
      renderOpHint();
    }
  }

  async function loadComposeOps() {
    try {
      const data = await api('/api/compose/ops?kind=' + encodeURIComponent(codeType));
      presetOps = (data && data.ops) || [];
    } catch (e) {
      presetOps = [];
      addRow('sys', `[op] 取不到可选操作：${e.message}；本次按原文执行`, 0);
    }
    renderOpSelect();
  }

  function opAt(index) {
    const i = Number(index);
    return Number.isInteger(i) ? (composeOps[i] || null) : null;
  }

  /** 顶栏下拉里选中的操作（有数据库身份时用：它决定这次运行要不要入库） */
  function currentOp() {
    return opAt($('#opSelect').value);
  }

  /** 保存弹窗里选中的操作（没有数据库身份时用：决定这次存哪份注入规则） */
  function saveLibOp() {
    const el = $('#saveLibOp');
    return el ? opAt(el.value) : currentOp();
  }

  /** 当前页面类型对应的注入规则字段名（列表 / 详情各一个） */
  function composeField() {
    return codeType === 'detail' ? 'compose_detail' : 'compose_list';
  }

  /** 这份配置（当前 codeType）保存时存下的注入规则原文 */
  function storedCompose() {
    return asConfig(task && task[composeField()]);
  }

  /** 一段 CstComposer 配置里用了哪些运行时占位符（和 compose_ops.RUNTIME_KEYS 一致） */
  function needsOf(config) {
    const text = JSON.stringify(config || {});
    return ['detail_url', 'list_id', 'code_id', 'name']
      .filter((k) => text.includes('{' + k + '}'));
  }

  /** 「保存后生效」这句话太虚：说清楚这条规则会落进哪个字段，下次去 ES 里能对得上 */
  function opHintText(op) {
    const field = codeType === 'detail' ? 'compose_detail' : 'compose_list';
    const label = (op && (op.logLabel || op.label)) || '';
    return label && label !== '无' ? `存入 ${field}` : '不存规则';
  }

  function renderOpHint() {
    // 只更新保存弹窗里那份。顶栏不再挂提示：saved 模式下这个下拉是「这次运行要不要入库」，
    // 下拉本身的文案已经说明了，再贴一个「存入 compose_list」是噪音。
    const dlg = $('#saveLibOpHint');
    if (dlg) dlg.textContent = opHintText(saveLibOp());
  }

  /** 保存弹窗里的「额外操作」下拉：和顶栏共用同一份 composeOps，按类型自动换 */
  function renderSaveLibOps() {
    const sel = $('#saveLibOp');
    if (!sel) return;
    const keep = Number(sel.value);
    sel.innerHTML = composeOps
      .map((op, i) => `<option value="${i}">${esc(op.label)}</option>`)
      .join('');
    if (Number.isInteger(keep) && composeOps[keep]) sel.value = String(keep);
    else if (composeOps.length) sel.value = '0';
    const dlgHint = $('#saveLibOpHint');
    if (dlgHint) dlgHint.textContent = opHintText(saveLibOp());
  }

  /** 下拉里有什么、默认选哪个，全看后端返回的顺序；前端不认识任何具体操作 */
  function renderOpSelect() {
    const sel = $('#opSelect');
    const keep = Number(sel.value);

    // 下拉 = 预设（compose_ops.py 里的 OPS，原样、按后端给的顺序）
    //      + 库里存的那份（单独一个 optgroup，和预设**视觉上分开**）
    // 库里那份即使和某个预设一模一样也照样列出来：它是"实际会跑的东西"，
    // 和"平台提供的选项"是两回事，混成一个反而看不出库里到底存了什么。
    composeOps = presetOps.map((op) => ({ ...op }));
    const stored = storedCompose();          // 空对象 / 空串 / null 都算「没规则」
    let storedIndex = -1;
    if (stored) {
      const hit = presetOps.findIndex((op) => sameConfig(op.config, stored));
      // 选项名直接用**字段名**：一眼看出这条规则是从 ES 的哪个字段来的，
      // 比「入库（库里已存）」这种话更准 —— 它可能和某个预设一致，也可能不是。
      composeOps.push({
        label: composeField(),                      // 下拉里显示：ES 的字段名
        logLabel: hit >= 0 ? presetOps[hit].label : '自定义规则',   // 日志里说人话
        synthetic: true,
        note: `ES 里 ${composeField()} 存的注入规则`
          + (hit >= 0 ? `（内容和预设「${presetOps[hit].label}」一致）` : '（自定义，不对应任何预设）'),
        config: stored,
        needs: needsOf(stored),
      });
      storedIndex = composeOps.length - 1;
    }

    // 两个分组：预设 = 默认（平台给的），库里那份 = es_hook（这个配置自己存的）
    const presetHtml = presetOps.length
      ? '<optgroup label="默认">'
        + composeOps.slice(0, presetOps.length)
          .map((op, i) => `<option value="${i}">${esc(op.label)}</option>`)
          .join('')
        + '</optgroup>'
      : '';
    const storedHtml = storedIndex >= 0
      ? '<optgroup label="es_hook">'
        + composeOps.slice(presetOps.length)
          .map((op, i) => `<option value="${presetOps.length + i}">${esc(op.label)}</option>`)
          .join('')
        + '</optgroup>'
      : '';
    sel.innerHTML = presetHtml + storedHtml;
    // 配置级详情页（type=detail 但没有数据行 id）：没有数据行可写，额外操作固定为「无」且禁用下拉
    const lockOp = codeType === 'detail' && !dataId;
    if (lockOp) {
      const noneIdx = composeOps.findIndex((op) => !Object.keys(op.config || {}).length);
      sel.value = String(noneIdx >= 0 ? noneIdx : 0);
    } else if (opTouched && composeOps[keep]) sel.value = String(keep);
    else if (storedIndex >= 0) sel.value = String(storedIndex);
    else if (composeOps.length) sel.value = '0';
    sel.disabled = lockOp;
    const op = currentOp();
    $('#opWrap').title = lockOp
      ? '配置级详情页没有数据行：额外操作固定为「无」（要入库请从首页数据行的「运行」进入）'
      : ((op && op.note) || '拼装时额外做什么（选项来自后端 compose_ops.py）');
    sel.title = $('#opWrap').title;
    applyOpNeeds();
    renderOpHint();
    renderSaveLibOps();
  }

  /** 这个操作要哪些运行时参数，就露哪个输入框（现在只有「详情 URL」有输入框） */
  function applyOpNeeds() {
    const op = currentOp();
    const wantUrl = ((op && op.needs) || []).includes('detail_url');
    $('#argDetail').hidden = !wantUrl;
    if (wantUrl && !dataId && !($('#detailUrl').value || '').trim()) guessDetailUrl();
  }

  /** 运行时参数的取值来源：前端只负责「有就交」，用不用由 op.needs 决定 */
  function runtimeValues() {
    return {
      detail_url: absUrl($('#detailUrl').value),
      data_id: dataId || '',
      code_id: codeId || '',
      name: (task && task.name) || '',
    };
  }

  const PARAM_LABEL = {
    detail_url: '详情 URL', data_id: '数据行 id', code_id: '配置 id', name: '配置名称',
  };

  /** 选中的操作和库里存的那份是不是同一份（比规范化后的 JSON，键序无关） */
  /** 把「对象 / JSON 文本 / 空」统一成对象（拿不到就 null）。库里现在存的是对象，老的可能是文本 */
  function asConfig(value) {
    if (!value) return null;
    let obj = value;
    if (typeof value === 'string') {
      try { obj = JSON.parse(value); } catch (e) { return null; }
    }
    // **空对象算「没有规则」**：ES 里 compose_list 空着就是 {}，JS 里 {} 是真值，
    // 不特判的话详情页会凭空多出一条「库里已存规则」（内容是空的），选了等于存个寂寞。
    if (!obj || typeof obj !== 'object' || !Object.keys(obj).length) return null;
    return obj;
  }

  /** 选中的操作和库里那份是不是同一份（比规范化后的 JSON） */
  function sameConfig(config, raw) {
    return JSON.stringify(asConfig(config) || {}) === JSON.stringify(asConfig(raw) || {});
  }

  /** 选中操作 → 请求体的 {config, params}；没选返回空 config（后端原样返回） */
  function composePayload() {
    const op = currentOp();
    if (!op) return { config: {}, params: {} };
    const config = JSON.parse(JSON.stringify(op.config || {}));
    const values = runtimeValues();
    const params = {};
    const missing = [];
    (op.needs || []).forEach((key) => {
      const value = values[key];
      if (value === undefined || value === null || value === '') missing.push(PARAM_LABEL[key] || key);
      else params[key] = value;
    });
    if (missing.length) {
      throw new Error(`「${op.label}」需要 ${missing.join('、')}，请先补上`);
    }
    return { config, params };
  }

  /* ------------------------------ 查看将要执行的代码（</>） ------------------------------ */
  async function peek() {
    if (mode !== 'saved') return;
    try {
      const { config, params } = composePayload();
      const c = await api(`/api/codes/${codeId}/compose`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: cm.getValue(), config, params }),
      });
      lastComposed = c;
      $('#peekStat').textContent = `共 ${c.stats.total} 行 · 平台新增 ${c.stats.added} 行`
        + (c.stats.modified ? ` · 改写 ${c.stats.modified} 行` : '')
        + (!config.hooks ? ' · 无额外操作，执行编辑框原文' : '')
        + ((c.warnings || []).length ? ` · ${c.warnings.length} 条提示` : '');
      $('#peekBody').innerHTML = c.lines.map((l, i) =>
        `<div class="cl ${l.kind}"><span class="ln">${i + 1}</span>`
        + `<span class="tx">${esc(l.text) || ' '}</span>`
        + (l.source ? `<span class="src">${esc(l.source)}</span>` : '')
        + '</div>').join('');
      $('#mPeek').classList.add('on');
      // 注入规则没命中时后端会回 warnings，直接摊在日志区，别让人以为注入成功了
      (c.warnings || []).forEach((w) => addRow('sys', `[compose] ${w}`, 0));
    } catch (e) {
      addRow('err', `[peek] ${e.message}`, 0);
    }
  }
  function closePeek() { $('#mPeek').classList.remove('on'); }

  /* ------------------------------ 按来源启用 / 置灰按钮 ------------------------------ */

  /** 「保存到配置」只在「有东西可存」时出现：
   *  - generated（生成页带来的代码）：可以存
   *  - direct（直接开 /editor，加载的是演示代码）：改了代码才出现，别让人把 demo 存进库
   *  - saved（已入库）：不需要
   */
  function syncSaveLib() {
    const btn = $('#btnSaveLib');
    const edited = !!(cm && cm.getValue().trim() !== DEMO_CODE.trim());
    const show = mode === 'generated' || (mode === 'direct' && edited);
    btn.hidden = !show;
    btn.disabled = !show;
  }

  function applyMode() {
    const saved = mode === 'saved';
    const generated = mode === 'generated';
    const set = (id, on, title) => {
      const el = $(id);
      el.hidden = false;
      el.disabled = !on;
      if (title) el.title = title;
    };
    // 没有数据库身份（生成页跳来 / 直接打开）时，重置、保存、入库、预览源码、改什么说明
    // 全都做不到实际效果，直接不显示，省得点了没反应或只会报错
    const hide = (id) => {
      const el = $(id);
      el.hidden = true;
      el.disabled = true;
    };
    if (saved) {
      set('#btnReset', true, '丢弃编辑，恢复数据库里的代码（会先对比差异）');
      set('#btnSave', true, '把当前代码写回数据库（会先对比差异）');
      set('#btnPeek', true, '查看将要执行的代码');
      const opWrap = $('#opWrap');
      opWrap.hidden = false;
      opWrap.classList.remove('off');
      // 配置级详情页没有数据行，下拉固定「无」不可操作（loadComposeOps 后 renderOpSelect 会再确认）
      $('#opSelect').disabled = codeType === 'detail' && !dataId;
    } else {
      hide('#btnReset');
      hide('#btnSave');
      hide('#btnPeek');
      // 没有数据库身份时，顶栏不显示「额外操作」：这份规则此刻唯一的用途是
      // 「保存到配置时带哪份注入规则」，跟着保存动作一起放到弹窗里更合理。
      // 入库要等保存之后才可能发生（运行测试不注入），所以这里没有它的用武之地。
      const opWrap = $('#opWrap');
      opWrap.hidden = true;
      $('#opSelect').disabled = true;
    }
    // 「保存到配置」反过来：只在还没身份、且确实有代码可存时出现
    syncSaveLib();

    // 详情模式：先把「地址」准备好（有列表记录就取，没有再兜 CONFIG.url）。
    // 这一行显不显示由「选中的操作需不需要 detail_url」决定，见 applyOpNeeds()
    const isDetail = saved && codeType === 'detail';
    if (isDetail) {
      applyDetailUrlMode();
      loadDetailUrl();
    }

    if (mode === 'saved') {
      $('#brandSub').textContent = `${task ? (task.name || '#' + String(codeId).slice(0, 8)) : '#' + String(codeId).slice(0, 8)} · 数据库`;
    } else if (mode === 'generated') {
      $('#brandSub').textContent = `${genMeta.filename || '快速测试'} · 生成页`;
    } else {
      $('#brandSub').textContent = '直接访问 · 演示代码';
    }

    // 身份 / 类型变了，diff 的基准跟着换（列表↔详情、测试页存成配置之后）
    syncDiffBase();
    // 可选操作也按当前页面类型重新问一次后端（列表/详情能用的操作不一样）
    loadComposeOps();
  }

  /* ------------------------------ 运行 / 停止 ------------------------------ */
  async function run() {
    if (running) return;
    // saved 模式还在 await 拉代码时 cm 是 null，这里点运行不能炸成静默的 unhandled rejection
    if (!cm) return addRow('sys', '[wait] 代码还在加载，稍等一下再点运行', 0);
    let code = cm.getValue().trim();
    if (!code) {
      addRow('err', '没有可执行代码', 0);
      return;
    }

    clearLog();
    setRunning(true);
    setState('运行中…', 'running');
    document.body.classList.add('running');
    startAt = performance.now();
    timer = setInterval(tick, 100);
    elapsedEl.textContent = '0.00s';

    controller = new AbortController();
    let exited = false;

    try {
      let url;
      let useStore = false;        // 由服务端按库里存的规则注入
      let runParams = {};
      if (!codeId) {
        // 测试模式没有数据库身份，注入没有任何意义（save_rows 也会因为缺 code_id 跳过）
        const probeOp = currentOp();
        if (probeOp && Object.keys(probeOp.config || {}).length) {
          addRow('sys', `[op] 当前选中「${probeOp.label}」，但这是测试模式，不会注入；`
            + '点「保存到配置」后再运行才会生效', 0);
        }
      }
      if (codeId) {
        // 选了额外操作：先让平台拼装，再执行临时代码
        let payload;
        try { payload = composePayload(); } catch (e) {
          addRow('err', '[error] ' + e.message, 0);
          setRunning(false); setState('就绪', '');
          document.body.classList.remove('running');
          return;
        }
        runParams = payload.params || {};
        const composeField = codeType === 'detail' ? 'compose_detail' : 'compose_list';
        const stored = (task && task[composeField]) || '';
        const sameAsStored = sameConfig(payload.config, stored);

        if (stored && sameAsStored) {
          // 选中的就是库里存的那份 → 交给服务端注入（前端不再拼，避免注入两次）
          useStore = true;
          addRow('sys', '[compose] 按库里保存的注入规则执行（服务端注入）', 0);
        } else if (payload.config && Object.keys(payload.config).length) {
          const c = await api(`/api/codes/${codeId}/compose`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code, config: payload.config, params: payload.params }),
          });
          code = c.code;
          addRow('sys', `[compose] 注入完成：平台新增 ${c.stats.added} 行`
            + (c.stats.modified ? ` · 改写 ${c.stats.modified} 行` : ''), 0);
          // 规则没命中时说清楚，否则「一条没插进去」和「插好了」在日志里长得一样
          (c.warnings || []).forEach((w) => addRow('sys', `[compose] ${w}`, 0));
        }
        url = `/api/codes/${codeId}/run`;
      } else {
        url = '/api/run/test';
      }

      const body = { code, timeout: Number($('#timeout').value) || 120 };
      if (codeId) {
        body.type = codeType;
        if (dataId) body.data_id = dataId;
        if (useStore) {                       // 服务端注入：代码传原文，规则从库里取
          body.apply_store_compose = true;
          body.params = runParams;
        }
      }

      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: controller.signal,
      });

      if (!res.ok) {
        let detail = await res.text();
        try { detail = JSON.parse(detail).detail || detail; } catch (e) { /* 保持原文 */ }
        addRow('err', `HTTP ${res.status} · ${detail}`, 0);
        setState('请求失败', 'fail');
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buf = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        let cut;
        while ((cut = buf.search(/\r?\n\r?\n/)) !== -1) {
          const raw = buf.slice(0, cut);
          buf = buf.slice(cut + (buf[cut] === '\r' ? 4 : 2));
          if (!raw.trim() || raw.startsWith(':')) continue;   // 注释帧（ping）
          let event = 'message';
          let data = '';
          for (const line of raw.split(/\r?\n/)) {
            if (line.startsWith('event: ')) event = line.slice(7);
            else if (line.startsWith('data: ')) data += line.slice(6);
          }
          let payload = {};
          try { payload = JSON.parse(data); } catch (e) { /* 忽略坏帧 */ }
          handle(event, payload);
          if (event === 'done') exited = true;
        }
      }
      if (!exited) setState('已结束', 'done');
    } catch (err) {
      if (err.name === 'AbortError') {
        addRow('sys', '[stop] 已断开 SSE，服务端正在终止进程树', 0);
        setState('已停止', 'fail');
      } else {
        addRow('err', `[error] ${err && err.message ? err.message : err}`, 0);
        setState('出错', 'fail');
      }
    } finally {
      setRunning(false);
      controller = null;
      clearInterval(timer);
      document.body.classList.remove('running');
      if (footState.textContent === '运行中…') setState('已结束', 'done');
    }
  }

  function handle(event, d) {
    if (event === 'start') {
      addRow('sys', `[start] run_id=${d.run_id} · 超时 ${d.timeout}s`, 0);
      return;
    }
    if (event === 'log') {
      pushOutput(d.line, !!d.partial);
      return;
    }
    if (event === 'item') {
      itemCount += 1;
      itemCountEl.textContent = String(itemCount);
      return;
    }
    if (event === 'error') {
      addRow('err', `[error] ${d.message || ''}`, 0);
      if (d.traceback) d.traceback.split('\n').forEach((l) => l && addRow('err', l, 0));
      return;
    }
    if (event === 'done') {
      elapsedEl.textContent = `${(d.duration || 0).toFixed(2)}s`;
      clearInterval(timer);
      const ok = d.status === 'done';
      const statusText = { done: '执行成功', error: '执行异常', timeout: '已超时', stopped: '已停止' }[d.status] || d.status;
      addRow(ok ? 'ok' : 'err',
        `[exit] ${statusText} · 耗时 ${(d.duration || 0).toFixed(2)}s`
        + (itemCount ? ` · 采集 ${itemCount} 条` : ''),
        0);
      setState(ok ? '执行成功' : statusText, ok ? 'done' : 'fail');
      if (d.error) addRow('err', `[error] ${d.error}`, 0);
    }
  }

  function stop() {
    if (controller) controller.abort();
  }

  /* ------------------------------ 事件绑定 ------------------------------ */
  const DEMO_CODE = [
    '# 直接访问演示：一段循环打印的 demo',
    'import sys, time',
    '',
    'print("python", sys.version.split()[0])',
    'for i in range(3):',
    '    print(f"step {i + 1}/3")',
    '    time.sleep(0.4)',
    'print("done")',
  ].join('\n');

  btnRun.addEventListener('click', () => (running ? stop() : run()));
  $('#typeSel').addEventListener('change', (e) => setCodeType(e.target.value));
  $('#btnSaveLib').addEventListener('click', openSaveLib);
  $('#saveLibOp').addEventListener('change', () => {
    const el = $('#saveLibOpHint');
    if (el) el.textContent = opHintText(saveLibOp());
  });
  $('#saveLibName').addEventListener('input', checkSaveLibName);
  $('#saveLibName').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); doSaveLib(); }
  });
  $('#btnSaveLibGo').addEventListener('click', () => doSaveLib());
  $('#saveLibKindSeg').addEventListener('click', async (e) => {
    const btn = e.target.closest('.mini-btn');
    if (!btn) return;
    saveLibSetKind(btn.dataset.kind);
    // 类型是全局的：这里切了就把页面类型一起换掉，否则下拉还是旧类型的操作，
    // 保存时会把「入库」（列表版）写进 compose_detail
    await setCodeType(btn.dataset.kind);
    checkSaveLibName();          // 「会覆盖它的列表/详情代码」跟着改
  });
  $('#btnDiffGo').addEventListener('click', () => {
    const fn = diffOnOk;
    closeDiff();            // 先关弹窗，回调里可能再开别的
    if (fn) fn();
  });
  $('#btnSave').addEventListener('click', saveCodeDb);
  $('#btnReset').addEventListener('click', resetCode);
  $('#btnPeek').addEventListener('click', peek);
  $('#btnPeekCopy').addEventListener('click', () => {
    if (!lastComposed) return;
    navigator.clipboard.writeText(lastComposed.code)
      .then(() => addRow('sys', '[copy] 临时代码已复制', 0), () => addRow('err', '[copy] 复制失败', 0));
  });
  // 换操作只影响提示语；真正拼装发生在点「运行」/「</>」的时候
  $('#opSelect').addEventListener('change', () => { opTouched = true; renderOpSelect(); });
  // 这几个是只读的，点空白处关掉无所谓
  ['mPeek', 'mDiff'].forEach((id) => {
    $('#' + id).addEventListener('click', (e) => {
      if (e.target === $('#' + id)) $('#' + id).classList.remove('on');
    });
  });
  // 「保存到配置信息」有意不绑遮罩关闭：里面填了名称和代码类型，点空白误关会白填一次，
  // 只能点「关闭」/「取消」/「保存」这些显式按钮（祥哥 11-18 要求）

  $('#btnClear').addEventListener('click', () => {
    clearLog();
    logEl.innerHTML = '<div class="empty"><p>点击「运行」，日志会逐行流式输出</p><p class="sub">stdout 正常输出 · stderr 异常堆栈 · 断连即杀进程树</p></div>';
    setState('就绪', '');
    elapsedEl.textContent = '0.00s';
  });

  $('#btnCopy').addEventListener('click', async () => {
    const text = [...logEl.querySelectorAll('.row')]
      .map((row) => row.querySelector('.txt').textContent)
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      addRow('sys', '[copy] 日志已复制到剪贴板', 0);
    } catch (e) {
      addRow('err', '[copy] 复制失败，请手动选择文本', 0);
    }
  });

  /* ------------------------------ 初始化 ------------------------------ */
  const saveCode = (() => {
    let t = null;
    return () => {
      clearTimeout(t);
      t = setTimeout(() => {
        try { localStorage.setItem(STORE_CODE, cm.getValue()); } catch (e) { /* 存不下就算了 */ }
      }, 300);
    };
  })();

  /** 新详情链接只带数据行 id（?type=detail&id=…）：先从数据行查归属配置 code_id。
   *  查不到时按老链接语义兜底（id 当配置 id），最终仍失败由 load() 统一报错。 */
  async function resolveDetailCodeId() {
    if (codeId || !dataId) return;
    try {
      const row = await api('/api/data/' + encodeURIComponent(dataId));
      if (row && row.code_id) {
        codeId = row.code_id;
        return;
      }
    } catch (e) { /* 数据行不存在：按老链接兜底 */ }
    codeId = dataId;
    dataId = '';
  }

  async function load() {
    let code = '';
    let meta = {};

    if (mode === 'saved') {
      try {
        await resolveDetailCodeId();
        task = await api(`/api/codes/${codeId}`);
        opTouched = false;      // 换了一份配置：重新按库里存的规则选
        code = codeType === 'detail' ? (task.code_detail || '') : (task.code_list || '');
        if (!code && codeType === 'detail') {
          code = '# 这个任务还没有详情页代码：去 /detail 配置生成 → 测试页「保存到配置」，'
            + '\n# 或者直接在下方粘贴，再点右上角「保存」';
        }
      } catch (e) {
        code = `# 加载代码失败：${e.message}`;
      }
      setFileName((task && task.name) || '未命名配置');
      applyMeta(code, taskConfig(task));
    } else if (mode === 'generated') {
      try {
        code = localStorage.getItem(STORE_CODE) || '';
        meta = JSON.parse(localStorage.getItem(STORE_META) || '{}');
        genConfig = localStorage.getItem(STORE_CONFIG) || '';
      } catch (e) { /* ignore */ }
      if (!code) {
        // 生成页没带代码过来，退化成演示代码
        code = DEMO_CODE;
      }
      genCode = code;
      genMeta = meta || {};
      // 顶部显示「任务名称」而不是文件名：生成页带来的 demo_list.py → demo
      setFileName((genMeta.filename || '未命名配置')
        .replace(/\.py$/, '').replace(/_(spider|list|detail)$/, '') || '未命名配置');
      if ($('#typeSel')) $('#typeSel').value = codeType;
      if ($('#typeTag')) {
        const tip = '页面类型：决定「额外操作」有哪些、运行方式、文件名，以及注入规则存进哪个字段';
        $('#typeTag').title = genMeta.url ? `${genMeta.url} · ${tip}` : tip;
      }
      $('#metaEngine').textContent = genMeta.engine || '-';
      $('#metaParse').textContent = genMeta.parse || '-';
      if (genMeta.timeout) $('#timeout').value = String(genMeta.timeout);
    } else {
      code = DEMO_CODE;
      setFileName('示例代码');
    }

    loadedCode = code;
    applyMode();
    initEditor(code);
    applyWrap(wrapped, false);
    applyFont();
    applyLight(light);
    try {
      const saved = Number(localStorage.getItem('forge.run.split'));
      if (saved >= 20 && saved <= 80) {
        paneCode.style.setProperty('--split', `${saved}%`);
        markRatio('');
      }
    } catch (e) { /* ignore */ }
  }

  load();

  // 从生成器页面切回来时同步最新代码（仅测试模式）
  window.addEventListener('storage', (e) => {
    if (e.key === STORE_CODE && !codeId && !running && e.newValue && e.newValue !== cm.getValue()) {
      const pos = cm.getCursor();
      cm.setValue(e.newValue);
      cm.setCursor(pos);
    }
  });

  // 给测试脚本 / 外部调用留的口子（弹窗关闭函数要给 HTML 里的 onclick 用）
  window.closePeek = closePeek;
  window.closeSaveLib = closeSaveLib;   // 弹窗头部的「关闭 / 取消」是 inline onclick，必须挂到 window
  window.closeDiff = closeDiff;
  window.forgeEditor = {
    setCode(text) { cm.setValue(text); },
    getCode() { return cm.getValue(); },
    setWrap: applyWrap,
    setLight: applyLight,
    setRatio,
    isLight: () => light,
    run,
    stop,
    cm: () => cm,
    // 给测试用：diff 的开关 / 跳转 / 当前统计
    diff: {
      on: setDiffOn,
      jump: nextDiff,
      tally: () => Object.assign({}, diffTally),
      rows: () => diffRows.slice(),
      base: () => diffBase,
    },
  };
})();
