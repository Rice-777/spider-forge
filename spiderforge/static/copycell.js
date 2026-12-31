/* ==========================================================================
   表格单元格悬停复制（index.html 专用）
   --------------------------------------------------------------------------
   只扫描标了 `.cp-allow` 的单元格，给「有内容、没按钮」的挂一个悬停出现的复制按钮。
   默认只开放纯展示文本列：配置信息里的「名称 / 备注」、采集数据里的「标题 / 所属配置」；
   数字、标签、操作列等不再出现复制按钮（新增可复制列时给对应 td 加 class="cp-allow"）。

   跳过这些：
     - 序号列（第一列纯数字）
     - 操作列 / 含 .ops 的单元格
     - 已经有按钮、标签（已存/失败）、复制按钮的单元格
     - 空单元格 / 只显示 "-" 的

   复制内容取单元格的文本（URL 列取到的就是链接本身）。
   点击时 stopPropagation，避免连带触发整行的跳转 / 打开链接。
   ========================================================================== */
(function () {
  'use strict';

  function shouldSkip(td) {
    if (!td.classList.contains('cp-allow')) return true;   // 只开放指定文本列
    if (td.dataset.cp) return true;
    if (td.querySelector('button, .cell-copy')) return true;
    if (td.classList.contains('td-ops') || td.querySelector('.ops')) return true;
    if (td.querySelector('.tag-ok, .tag-fail')) return true;   // 「已存 / 失败」这类标签不复制
    return false;
  }

  function attach(td) {
    if (shouldSkip(td)) return;
    var text = (td.textContent || '').trim();
    if (!text || text === '-') return;
    if (td.cellIndex === 0 && /^\d+$/.test(text)) return;      // 序号列

    td.dataset.cp = '1';
    td.dataset.copy = text;
    td.classList.add('cp-cell');

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'cell-copy';
    btn.textContent = '⧉';
    btn.title = '复制「' + (text.length > 24 ? text.slice(0, 24) + '…' : text) + '」';
    btn.addEventListener('click', function (e) {
      e.stopPropagation();                                     // 别触发整行的跳转
      if (window.copyText) window.copyText(td.dataset.copy);
    });
    td.appendChild(btn);
  }

  function scan() {
    var cells = document.querySelectorAll('table tbody td.cp-allow');
    for (var i = 0; i < cells.length; i++) attach(cells[i]);
  }

  function init() {
    scan();
    // 表格是 innerHTML 重渲染的（翻页、搜索、切 tab），渲染完重新扫一遍
    var mo = new MutationObserver(function (records) {
      for (var i = 0; i < records.length; i++) {
        if (records[i].addedNodes && records[i].addedNodes.length) { scan(); return; }
      }
    });
    var bodies = document.querySelectorAll('table tbody');
    for (var j = 0; j < bodies.length; j++) mo.observe(bodies[j], { childList: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
