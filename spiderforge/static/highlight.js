/* ==========================================================================
   共用的语法高亮：生成器页面和执行测试页都用这一份
   window.PyHighlight = { python(code), html(source) }
   ========================================================================== */
(function () {
  'use strict';

  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  const PY_KEYWORDS = new Set((
    'False None True and as assert async await break class continue def del elif else except ' +
    'finally for from global if import in is lambda nonlocal not or pass raise return try while with yield'
  ).split(' '));

  const PY_TOKEN =
    /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*')|(@[\w.]+)|\b(\d+(?:\.\d+)?)\b|([A-Za-z_]\w*)/g;

  function python(code) {
    let out = '';
    let last = 0;
    let m;
    PY_TOKEN.lastIndex = 0;
    while ((m = PY_TOKEN.exec(code))) {
      out += esc(code.slice(last, m.index));
      const [, comment, str, dec, num, ident] = m;
      if (comment) {
        out += `<span class="tok-com">${esc(comment)}</span>`;
      } else if (str) {
        out += `<span class="tok-str">${esc(str)}</span>`;
      } else if (dec) {
        out += `<span class="tok-dec">${esc(dec)}</span>`;
      } else if (num) {
        out += `<span class="tok-num">${esc(num)}</span>`;
      } else if (ident) {
        const before = code.slice(Math.max(0, m.index - 14), m.index);
        const afterDef = /\bdef\s+$/.test(before);
        const afterClass = /\bclass\s+$/.test(before);
        const isCall = /^\s*\(/.test(code.slice(PY_TOKEN.lastIndex));
        if (PY_KEYWORDS.has(ident)) {
          out += `<span class="tok-kw">${esc(ident)}</span>`;
        } else if (ident === 'self' || ident === 'cls') {
          out += `<span class="tok-self">${esc(ident)}</span>`;
        } else if (afterDef || afterClass) {
          out += `<span class="tok-def">${esc(ident)}</span>`;
        } else if (isCall) {
          out += `<span class="tok-fn">${esc(ident)}</span>`;
        } else {
          out += esc(ident);
        }
      }
      last = PY_TOKEN.lastIndex;
    }
    out += esc(code.slice(last));
    return out;
  }

  const HTML_TOKEN = /(<!--[\s\S]*?-->)|(<\/?)([A-Za-z][\w:-]*)|([\w:-]+)=("[^"]*"|'[^']*')|(<!DOCTYPE[^>]*>)/g;

  function html(source) {
    if (source.length > 220000) return esc(source);
    let out = '';
    let last = 0;
    let m;
    HTML_TOKEN.lastIndex = 0;
    while ((m = HTML_TOKEN.exec(source))) {
      out += esc(source.slice(last, m.index));
      const [, comment, open, tag, attr, value, doctype] = m;
      if (comment) out += `<span class="tok-com">${esc(comment)}</span>`;
      else if (doctype) out += `<span class="tok-dec">${esc(doctype)}</span>`;
      else if (tag) out += `${esc(open)}<span class="tok-kw">${esc(tag)}</span>`;
      else if (attr) out += `<span class="tok-fn">${esc(attr)}</span>=<span class="tok-str">${esc(value)}</span>`;
      last = HTML_TOKEN.lastIndex;
    }
    out += esc(source.slice(last));
    return out;
  }

  window.PyHighlight = { python, html };
})();
