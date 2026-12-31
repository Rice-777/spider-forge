/* ==========================================================================
   输入框「清空 ×」—— 四页共用（index / config / detail / editor）
   --------------------------------------------------------------------------
   约定：所有文本、多行输入框默认带一个清空按钮，**新加输入框不用再单独写**。
   本文件扫一遍页面里符合条件且还没挂过的输入框，包一层 .clr-wrap 并插入 ×。

   自动跳过：readonly / disabled / [hidden] / checkbox / radio / file / select
            以及显式标了 data-no-clear 的（如编辑页 CodeMirror 的 #code）。

   页面里以代码方式改 value（如「载入内置示例页」回填 URL）之后，
   想立刻让 × 出现，调一句 window.clearableSync() 即可。
   ========================================================================== */
(function () {
  'use strict';

  var PICK = [
    'input:not([type])',
    'input[type="text"]',
    'input[type="search"]',
    'input[type="number"]',
    'input[type="url"]',
    'input[type="email"]',
    'input[type="tel"]',
    'input[type="password"]',
    'textarea'
  ].join(',');

  var ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" ' +
             'stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';

  function eligible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (!el.matches || !el.matches(PICK)) return false;
    if (el.closest('.clr-wrap')) return false;              // 已经挂过
    if (el.readOnly || el.disabled) return false;
    if (el.hasAttribute('data-no-clear')) return false;
    if (el.classList.contains('clr-x')) return false;
    if (el.closest('[data-no-clear]')) return false;
    return true;
  }

  function sync(el) {
    var wrap = el.closest('.clr-wrap');
    if (!wrap) return;
    wrap.classList.toggle('has-val', !!el.value);
    if (wrap.hidden !== el.hidden) wrap.hidden = el.hidden;
  }

  function attach(el) {
    if (!eligible(el)) return;
    var cs = window.getComputedStyle(el);
    var wrap = document.createElement('span');
    wrap.className = 'clr-wrap';
    if (el.hidden) wrap.hidden = true;
    // 把输入框原来的 flex / min-width 搬到包裹层，再让输入框填满包裹层 —— 布局和原来一致
    wrap.style.flex = cs.flex;
    if (cs.minWidth && cs.minWidth !== 'auto') wrap.style.minWidth = cs.minWidth;

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'clr-x';
    btn.tabIndex = -1;
    btn.title = '清空';
    btn.setAttribute('aria-label', '清空');
    btn.innerHTML = ICON;

    // 按下时别抢焦点，否则输入框失焦、弹窗可能跟着关
    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });
    btn.addEventListener('click', function () {
      if (!el.value) return;
      el.value = '';
      // 派发 input / change，页面自己的防抖搜索、生成逻辑照旧会跑
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      try { el.focus(); } catch (e) { /* 忽略 */ }
      sync(el);
    });

    el.parentNode.insertBefore(wrap, el);
    wrap.appendChild(el);
    wrap.appendChild(btn);

    el.style.flex = '1 1 auto';
    el.style.minWidth = '0';

    ['input', 'change', 'keyup', 'focus', 'click', 'paste', 'cut'].forEach(function (ev) {
      el.addEventListener(ev, function () { sync(el); });
    });
    // 有些值是页面代码直接写进去的（载入示例、点选回填），鼠标移上来时补一次同步
    wrap.addEventListener('mouseenter', function () { sync(el); });
    el.dataset.clrMounted = '1';
    sync(el);
  }

  function mount(root) {
    var scope = root || document;
    if (scope.nodeType === 1 && eligible(scope)) attach(scope);
    var list = scope.querySelectorAll ? scope.querySelectorAll(PICK) : [];
    for (var i = 0; i < list.length; i++) attach(list[i]);
  }

  // 页面里以代码改 value 之后调它，× 会立刻同步
  window.clearableSync = function (el) {
    if (el) return sync(el);
    var wraps = document.querySelectorAll('.clr-wrap');
    for (var i = 0; i < wraps.length; i++) {
      var input = wraps[i].querySelector('input, textarea');
      if (input) sync(input);
    }
  };
  window.clearableMount = mount;

  function boot() {
    mount(document);
    // 动态新增的输入框（字段行、KV 行等）自动挂上；hidden 变化同步到包裹层
    new MutationObserver(function (records) {
      for (var i = 0; i < records.length; i++) {
        var rec = records[i];
        if (rec.type === 'attributes') {
          if (rec.target.closest) sync(rec.target);
          continue;
        }
        for (var j = 0; j < rec.addedNodes.length; j++) {
          var node = rec.addedNodes[j];
          if (node.nodeType === 1) mount(node);
        }
      }
    }).observe(document.documentElement, {
      childList: true, subtree: true, attributes: true, attributeFilter: ['hidden']
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
