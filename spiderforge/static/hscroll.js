/* ==========================================================================
   预览区底部的横向滑条（列表页 / 详情页共用）

   目标页比视口宽时，iframe 会被撑到内容宽度（picker 上报），外层 .frame-scroll 负责滚动。
   原生滚动条在 overlay 环境（headless / 新版 Chromium）里根本不画，所以这里自己画一条：
   拖动 thumb 或点轨道都能左右移动，位置和 .frame-scroll 的 scrollLeft 双向同步。
   ========================================================================== */
(function () {
  'use strict';
  var box = document.getElementById('frameScroll');
  var bar = document.getElementById('hscroll');
  var thumb = document.getElementById('hscrollThumb');
  if (!box || !bar || !thumb) return;

  function maxScroll() {
    return box.scrollWidth - box.clientWidth;
  }

  /** 让开右下角的代码面板（它 fixed 悬浮，会盖住滑条右半截）；面板折叠时占满整行 */
  function layout() {
    var panel = document.querySelector('.code-panel');
    var gap = 0;
    if (panel && !panel.classList.contains('collapsed')) {
      var rect = panel.getBoundingClientRect();
      if (rect.width > 0) gap = Math.round(rect.width) + 24;
    }
    bar.style.marginRight = gap + 'px';
  }

  function sync() {
    layout();
    var max = maxScroll();
    if (max <= 2) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    var track = bar.clientWidth;
    var w = Math.max(40, Math.round(track * box.clientWidth / box.scrollWidth));
    thumb.style.width = w + 'px';
    var left = Math.round((box.scrollLeft / max) * (track - w));
    thumb.style.left = Math.max(0, Math.min(track - w, left)) + 'px';
  }

  function jumpTo(clientX) {
    var max = maxScroll();
    var track = bar.clientWidth - thumb.offsetWidth;
    if (max <= 0 || track <= 0) return;
    var rect = bar.getBoundingClientRect();
    var pos = clientX - rect.left - thumb.offsetWidth / 2;
    box.scrollLeft = (Math.max(0, Math.min(track, pos)) / track) * max;
  }

  var drag = null;
  thumb.addEventListener('mousedown', function (e) {
    drag = { x: e.clientX, left: box.scrollLeft };
    thumb.classList.add('dragging');
    e.preventDefault();
  });
  bar.addEventListener('mousedown', function (e) {
    if (e.target !== thumb) jumpTo(e.clientX);
  });
  document.addEventListener('mousemove', function (e) {
    if (!drag) return;
    var max = maxScroll();
    var track = bar.clientWidth - thumb.offsetWidth;
    if (track <= 0) return;
    box.scrollLeft = drag.left + (e.clientX - drag.x) * (max / track);
  });
  document.addEventListener('mouseup', function () {
    if (!drag) return;
    drag = null;
    thumb.classList.remove('dragging');
  });

  box.addEventListener('scroll', sync);
  window.addEventListener('resize', sync);
  if (window.MutationObserver) {
    // iframe 被撑宽（--frame-min 变化）时重算
    new MutationObserver(sync).observe(box, { attributes: true, attributeFilter: ['style'] });
    // 代码面板折叠 / 拖宽 / 收起时，滑条跟着让位
    var panel = document.querySelector('.code-panel');
    if (panel) new MutationObserver(sync).observe(panel, { attributes: true, attributeFilter: ['class', 'style'] });
  }
  // iframe 内部布局变化父页面感知不到，低频兜底
  setInterval(sync, 900);
  sync();

  window.__hscrollSync = sync;   // 测试用
  window.__hscrollJump = jumpTo;
})();
