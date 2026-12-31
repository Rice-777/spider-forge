/* ==========================================================================
   生成页（/list、/detail）共用的 iframe 点选运行时。

   父页面不会直接调用它：把 `ForgePicker.runtime.toString()` 拼进 srcdoc 的
   <script> 里执行 —— 所以这里**不能引用外部变量**，所有东西都得自包含。

   参数 cfg：
     container: true  → 列表页：先锚定数据容器，字段给「容器内相对 XPath」
     container: false → 详情页：没有容器概念，直接给整页 XPath
   ========================================================================== */
(function (global) {
  function runtime(cfg) {
    const CONTAINER = !!(cfg && cfg.container);
    const HL_FIELD = 'outline:2px solid #7aa2ff !important;outline-offset:1px !important;background:rgba(122,162,255,.16) !important;';
    const HL_BOX = 'outline:2px dashed #37d6c0 !important;outline-offset:-2px !important;background:rgba(55,214,192,.07) !important;';

    let target = 'field';       // 点选目标：field | container（只有列表页用得上）
    let containerXp = '';       // 已锚定的容器 XPath
    let marked = null;
    let markedOld = '';
    let flashNodes = [];
    let configSeen = 0;
    let clickSeen = 0;
    let postSeen = 0;

    function nodes(xp, ctx) {
      try {
        const result = document.evaluate(xp, ctx || document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
        const out = [];
        for (let i = 0; i < result.snapshotLength; i += 1) out.push(result.snapshotItem(i));
        return out;
      } catch (err) {
        return null;
      }
    }

    function countIn(ctx, xp) {
      const list = nodes(xp, ctx);
      return list === null ? -1 : list.length;
    }

    function count(xp) {
      return countIn(document, xp);
    }

    function absPath(el) {
      const parts = [];
      let node = el;
      while (node && node.nodeType === 1) {
        const tag = node.tagName.toLowerCase();
        if (tag === 'html') { parts.unshift('html'); break; }
        let i = 1;
        let sib = node;
        while ((sib = sib.previousElementSibling)) {
          if (sib.tagName === node.tagName) i += 1;
        }
        parts.unshift(tag + '[' + i + ']');
        node = node.parentElement;
      }
      return '/' + parts.join('/');
    }

    function classesOf(el) {
      return (el.getAttribute('class') || '').trim().split(/\s+/).filter(function (c) {
        return /^[A-Za-z][\w-]*$/.test(c);
      });
    }

    function classSel(el, cls) {
      return '//' + el.tagName.toLowerCase() + '[contains(concat(" ", normalize-space(@class), " "), " ' + cls + ' ")]';
    }

    /** 整页唯一的选择器：id → class → 绝对路径 */
    function uniqueSel(el) {
      if (el.id && /^[A-Za-z][\w-]*$/.test(el.id)) {
        const xp = '//*[@id="' + el.id + '"]';
        if (count(xp) === 1) return xp;
      }
      const cls = classesOf(el);
      for (let i = 0; i < cls.length; i += 1) {
        const xp = classSel(el, cls[i]);
        if (count(xp) === 1) return xp;
      }
      return null;
    }

    /* ---------------- 容器（只有列表页） ---------------- */
    function containerSelector(el) {
      if (el.id && /^[A-Za-z][\w-]*$/.test(el.id)) {
        return '//*[@id="' + el.id + '"]';
      }
      const cls = classesOf(el);
      for (let i = 0; i < cls.length; i += 1) {
        const xp = classSel(el, cls[i]);
        if (count(xp) > 1) return xp;   // 容器要点是能命中多条
      }
      // 没 class：用最近的有 id/class 的祖先 + 当前标签（不带下标，正好选中一批）
      const tag = el.tagName.toLowerCase();
      let node = el.parentElement;
      const tail = [tag];
      while (node && node.nodeType === 1) {
        if (node.id && /^[A-Za-z][\w-]*$/.test(node.id)) {
          return '//*[@id="' + node.id + '"]/' + tail.join('/');
        }
        const c = classesOf(node)[0];
        if (c) return classSel(node, c) + '/' + tail.join('/');
        tail.unshift(node.tagName.toLowerCase());
        node = node.parentElement;
      }
      return absPath(el);
    }

    /** 容器内的结构路径：./h2[1]/a[1]（智能写法找不到唯一 class 时的回退） */
    function relStruct(box, el) {
      const steps = [];
      let node = el;
      while (node && node !== box) {
        const tag = node.tagName.toLowerCase();
        let i = 1;
        let sib = node;
        while ((sib = sib.previousElementSibling)) {
          if (sib.tagName === node.tagName) i += 1;
        }
        steps.unshift(tag + '[' + i + ']');
        node = node.parentElement;
      }
      if (node !== box) return null;
      return './' + steps.join('/');
    }

    /** 容器内按 class 找唯一命中：.//a[contains(@class,"title")] */
    function relSmart(box, el) {
      const tag = el.tagName.toLowerCase();
      const cls = classesOf(el);
      for (let i = 0; i < cls.length; i += 1) {
        const xp = './/' + tag + '[contains(concat(" ", normalize-space(@class), " "), " ' + cls[i] + ' ")]';
        if (countIn(box, xp) === 1) return xp;
      }
      return null;
    }

    function findBox(el) {
      const list = containerXp ? nodes(containerXp, document) : null;
      if (!list || !list.length) return null;
      let best = null;
      for (let i = 0; i < list.length; i += 1) {
        const node = list[i];
        if (node === el) continue;
        if (node.contains(el) && (!best || best.contains(node))) best = node;
      }
      return best;
    }

    /* ---------------- 高亮 ---------------- */
    function restore(el, old) {
      try {
        if (old) el.setAttribute('style', old);
        else el.removeAttribute('style');
      } catch (err) { /* ignore */ }
    }

    function unmark() {
      for (let i = 0; i < flashNodes.length; i += 1) restore(flashNodes[i].el, flashNodes[i].old);
      flashNodes = [];
      if (!marked) return;
      restore(marked, markedOld);
      marked = null;
      markedOld = '';
    }

    function mark(el, style) {
      if (marked === el) return;
      if (marked) restore(marked, markedOld);
      if (!el || el.nodeType !== 1 || el === document.documentElement || el === document.body) {
        marked = null;
        return;
      }
      marked = el;
      markedOld = el.getAttribute('style') || '';
      el.setAttribute('style', markedOld + ';' + style);
    }

    function flash(xp, style, keep) {
      unmark();
      const list = nodes(xp, document) || [];
      flashNodes = list.slice(0, 60).map(function (el) {
        const old = el.getAttribute('style') || '';
        el.setAttribute('style', old + ';' + style);
        return { el: el, old: old };
      });
      setTimeout(unmark, keep || 1400);
    }

    function post(msg) {
      msg.__picker = true;
      postSeen += 1;
      parent.postMessage(msg, '*');
    }

    function attrsOf(el) {
      const attrs = {};
      for (let i = 0; i < el.attributes.length; i += 1) attrs[el.attributes[i].name] = el.attributes[i].value;
      return attrs;
    }

    function textOf(el) {
      return (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 180);
    }

    /* ---------------- 交互 ---------------- */
    document.addEventListener('mouseover', function (e) {
      mark(e.target, CONTAINER && target === 'container' ? HL_BOX : HL_FIELD);
    }, true);

    document.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      clickSeen += 1;
      const el = e.target;
      if (!el || el.nodeType !== 1) return;

      /* 详情页：没有容器，直接给整页 XPath */
      if (!CONTAINER) {
        const xpath = uniqueSel(el) || absPath(el);
        post({
          type: 'select',
          xpath: xpath,
          tag: el.tagName.toLowerCase(),
          text: textOf(el),
          attrs: attrsOf(el),
          matches: count(xpath),
        });
        return;
      }

      /* 列表页 A：正在选容器 */
      if (target === 'container') {
        // 点到没有子元素的叶子（标题、时间、链接）时，自动上浮一层当容器
        let box = el;
        while (box && box.children.length === 0 && box.parentElement && box.parentElement !== document.body) {
          box = box.parentElement;
        }
        const xp = containerSelector(box);
        flash(xp, HL_BOX, 1500);
        post({
          type: 'container-select',
          xpath: xp,
          matches: count(xp),
          tag: box.tagName.toLowerCase(),
          floated: box !== el,
        });
        return;
      }

      /* 列表页 B：选字段（容器内相对路径） */
      if (!containerXp) {
        post({ type: 'no-container' });
        return;
      }
      const box = findBox(el);
      if (!box) {
        post({ type: 'outside' });
        return;
      }
      if (el === box) {
        post({ type: 'on-container' });
        return;
      }

      const xpath = relSmart(box, el) || relStruct(box, el);
      if (!xpath) {
        post({ type: 'outside' });
        return;
      }
      // 有多少条记录里能取到这个字段（判断规则是否对整页都成立）
      const all = nodes(containerXp, document) || [];
      let hits = 0;
      for (let i = 0; i < all.length; i += 1) {
        if (countIn(all[i], xpath) > 0) hits += 1;
      }
      post({
        type: 'select',
        xpath: xpath,
        tag: el.tagName.toLowerCase(),
        text: textOf(el),
        attrs: attrsOf(el),
        matches: countIn(box, xpath),
        containers: all.length,
        hits: hits,
      });
    }, true);

    document.addEventListener('submit', function (e) { e.preventDefault(); }, true);

    window.addEventListener('message', function (e) {
      const data = e.data || {};
      if (!data.__picker) return;

      if (data.type === 'config') {
        configSeen += 1;
        target = data.target === 'container' ? 'container' : 'field';
        containerXp = data.container || '';
        return;
      }

      if (data.type === 'test') {
        const list = nodes(data.xpath, document);
        if (list === null) {
          post({ type: 'test-result', id: data.id, count: -1, error: 'XPath 语法有误' });
          return;
        }
        const samples = list.slice(0, 3).map(function (node) {
          const text = (node.nodeType === 1 ? node.textContent : node.nodeValue) || '';
          return text.replace(/\s+/g, ' ').trim().slice(0, 120);
        });
        post({ type: 'test-result', id: data.id, count: list.length, samples: samples });
        return;
      }

      if (data.type === 'preview') {
        // 按「第一条记录 + 每个字段的规则」取一次真实值（纯前端，不请求后端）
        const boxes = (data.item ? nodes(data.item, document) : null) || [];
        const first = boxes.length ? boxes[0] : null;
        const values = (data.fields || []).map(function (f) {
          try {
            const ctx = first && !/^\//.test(f.expr) ? first : document;
            const res = document.evaluate(f.expr, ctx, null, XPathResult.ANY_TYPE, null);
            if (res.resultType === XPathResult.STRING_TYPE) {
              return { value: String(res.stringValue).slice(0, 160), count: 1 };
            }
            if (res.resultType === XPathResult.NUMBER_TYPE) {
              return { value: String(res.numberValue), count: 1 };
            }
            if (res.resultType === XPathResult.BOOLEAN_TYPE) {
              return { value: String(res.booleanValue), count: 1 };
            }
            const list = [];
            let node = res.iterateNext();
            while (node && list.length < 3) { list.push(node); node = res.iterateNext(); }
            if (!list.length) return { value: '', count: 0 };
            const el = list[0];
            let value = '';
            if (f.kind === 'attr') {
              const name = String(f.attr || 'href').replace(/^@/, '');
              value = el.getAttribute ? (el.getAttribute(name) || '') : '';
              // 链接/图片按 base 补成绝对地址：预览要和入库后看到的一致
              if (value && (name === 'href' || name === 'src') && !/^[a-z][a-z0-9+.-]*:/i.test(value) && value[0] !== '#') {
                try { value = new URL(value, document.baseURI).href; } catch (err) { /* 保持原值 */ }
              }
            } else if (f.kind === 'html') {
              value = el.innerHTML || '';
            } else {
              value = (el.textContent || '').replace(/\s+/g, ' ').trim();
            }
            return { value: value.slice(0, 160), count: list.length };
          } catch (err) {
            return { value: '', error: String((err && err.message) || err).slice(0, 80) };
          }
        });
        post({ type: 'preview-result', id: data.id, values: values, hasItem: !!first });
        return;
      }

      if (data.type === 'flash-container') {
        flash(containerXp, HL_BOX, 1600);
        return;
      }
      if (data.type === 'flash') {
        flash(data.xpath, HL_FIELD, 1500);
      }
    });

    // 调试/测试用的探针
    window.__pyhPicker = function () {
      return { ready: true, target: target, container: containerXp,
               mode: CONTAINER ? 'container' : 'page',
               containerMode: CONTAINER, configSeen: configSeen, clickSeen: clickSeen, postSeen: postSeen };
    };

    /** 内容比视口宽时上报，父页面据此给 iframe 设 min-width、出横向滚动条 */
    function reportWidth() {
      const d = document.documentElement;
      const width = Math.ceil(d.scrollWidth);
      if (width > d.clientWidth + 8) {
        post({ type: 'size', width: width, height: Math.ceil(d.scrollHeight) });
      }
    }

    post({ type: 'ready' });
    // 内容宽度可能过一会儿才稳定（图片、字体、懒加载的表格），多测几次
    setTimeout(reportWidth, 100);
    setTimeout(reportWidth, 800);
    window.addEventListener('load', reportWidth);
    window.addEventListener('resize', function () { setTimeout(reportWidth, 250); });
    if (window.ResizeObserver && document.body) {
      let first = true;
      new ResizeObserver(function () {
        if (first) { first = false; return; }
        reportWidth();
      }).observe(document.body);
    }
  }

  global.ForgePicker = { runtime: runtime };
})(window);
